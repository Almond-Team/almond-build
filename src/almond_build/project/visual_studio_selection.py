"""Set the starting configuration for a new Visual Studio solution session."""

import ctypes
import struct
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory

from almond_build.integrations.windows import SetupError


def _product_major(executable):
    # VS stores the solution options in a directory named for its product major version.
    version = ctypes.windll.version
    name = str(executable)
    size = version.GetFileVersionInfoSizeW(name, None)
    buffer = ctypes.create_string_buffer(size)
    info = ctypes.POINTER(wintypes.DWORD)()
    length = wintypes.UINT()
    if (not size or not version.GetFileVersionInfoW(name, 0, size, buffer)
            or not version.VerQueryValueW(buffer, "\\", ctypes.byref(info), ctypes.byref(length))
            or length.value < 24 or info[0] != 0xFEEF04BD):
        raise SetupError(f"Cannot identify the Visual Studio version at {executable}.")
    return info[4] >> 16


def _storage_method(pointer, slot, result, *parameters):
    vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *parameters)(vtable[slot])


def _write_solution_options(path, configuration):
    # VS stores ActiveCfg as a VT_BSTR property in the SolutionConfiguration stream.
    key = "ActiveCfg".encode("utf-16-le")
    value = f"{configuration}|x64".encode("utf-16-le")
    contents = (struct.pack("<I", len(key) // 2) + key + b"=\0"
                + struct.pack("<HI", 8, len(value) // 2) + value + b";\0")
    ole = ctypes.OleDLL("ole32")
    ole.StgCreateDocfile.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                    ctypes.POINTER(ctypes.c_void_p)]
    storage, stream = ctypes.c_void_p(), ctypes.c_void_p()
    # STGM_READWRITE | STGM_SHARE_EXCLUSIVE, plus STGM_CREATE for the stream.
    access = 0x12
    ole.CoInitialize(None)
    try:
        ole.StgCreateDocfile(str(path), access, 0, ctypes.byref(storage))
        try:
            create_stream = _storage_method(storage, 3, ctypes.HRESULT, wintypes.LPCWSTR, wintypes.DWORD,
                                            wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))
            create_stream(storage, "SolutionConfiguration", access | 0x1000, 0, 0, ctypes.byref(stream))
            try:
                write = _storage_method(stream, 4, ctypes.HRESULT, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p)
                write(stream, contents, len(contents), None)
            finally:
                _storage_method(stream, 2, wintypes.ULONG)(stream)
            _storage_method(storage, 9, ctypes.HRESULT, wintypes.DWORD)(storage, 0)
        finally:
            _storage_method(storage, 2, wintypes.ULONG)(storage)
    finally:
        ctypes.windll.ole32.CoUninitialize()


def initialize_selection(solution, executable, configuration):
    options = solution.parent / ".vs" / solution.stem / f"v{_product_major(executable)}" / ".suo"
    if options.exists():
        return
    if not options.resolve().is_relative_to(solution.parent.resolve()):
        raise SetupError(f"Visual Studio options must stay inside the solution directory: {options}")
    try:
        options.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="almond-", dir=options.parent) as staged:
            temporary = Path(staged) / ".suo"
            _write_solution_options(temporary, configuration)
            try:
                temporary.rename(options)
            except FileExistsError:
                # Another Visual Studio launch already saved its initial selection.
                pass
    except OSError as error:
        raise SetupError(f"Cannot initialize Visual Studio options at {options}: {error}") from error
