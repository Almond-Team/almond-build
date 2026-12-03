"""Resolve supported Windows instrumentation against the selected compiler runtimes."""

import subprocess
from pathlib import Path

from .windows import SetupError

DIAGNOSTIC_MODES = {
    "asan": ("address",),
    "ubsan": ("undefined",),
    "asan-ubsan": ("address", "undefined"),
    "coverage": (),
}

UNSUPPORTED = {
    "msan": "MSan", "tsan": "TSan", "lsan": "LSan", "hwasan": "HWASan",
    "dfsan": "DFSan", "tysan": "TySan",
}

ASAN_DLL = "clang_rt.asan_dynamic-x86_64.dll"
PROFILE_LIB = "clang_rt.profile-x86_64.lib"
UBSAN_LIBS = ("clang_rt.ubsan_standalone-x86_64.lib", "clang_rt.ubsan_standalone_cxx-x86_64.lib")


def require_files(directory, names, label):
    missing = [name for name in names if not (directory / name).is_file()]
    if missing:
        raise SetupError(f"{label} requires {', '.join(missing)} in {directory}.")


def clang_runtime_directory(driver):
    result = subprocess.run([driver, "-print-resource-dir"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", check=False, timeout=15)
    root = result.stdout.strip()
    if result.returncode or not root or not Path(root).is_absolute():
        raise SetupError(f"Cannot locate the clang-cl runtime directory for {driver}: {result.stderr.strip()}")
    return Path(root) / "lib/windows"


def instrumentation(windows, compiler, mode, runtime):
    driver = windows["msvc" if compiler == "msvc" else "clang_cl"]
    label = f"{compiler} {driver['version']} on Windows x64"
    if mode in UNSUPPORTED:
        raise SetupError(f"{UNSUPPORTED[mode]} is unsupported for {label}: no qualified runtime for this target.")
    if mode not in DIAGNOSTIC_MODES:
        return None
    if compiler == "msvc" and mode != "asan":
        raise SetupError(f"{mode} requires the clang-cl runtime; selected {label}.")
    if mode == "ubsan" and runtime != "static":
        raise SetupError(f"Standalone UBSan for {label} requires --runtime static (/MT) "
                         "for its compiler-rt C++ library.")

    sanitizers = DIAGNOSTIC_MODES[mode]
    link_flags = ["/INCREMENTAL:NO"]
    runtime_dirs = []
    if compiler == "msvc":
        # MSVC supplies the selected CRT's ASan import library itself.
        msvc_bin = Path(driver["linker"]).parent
        require_files(msvc_bin, (ASAN_DLL,), f"ASan for {label}")
        runtime_dirs.append(msvc_bin.as_posix())
        compile_flags = ["/fsanitize=address"]
    else:
        directory = clang_runtime_directory(driver["path"])
        link_flags.append(f"/LIBPATH:{directory.as_posix()}")
        if mode == "coverage":
            require_files(directory, (PROFILE_LIB,), f"LLVM coverage for {label}")
            compile_flags = ["/clang:-fprofile-instr-generate", "/clang:-fcoverage-mapping"]
        else:
            compile_flags = [f"/clang:-fsanitize={','.join(sanitizers)}", "/clang:-fno-omit-frame-pointer"]
        if "undefined" in sanitizers:
            require_files(directory, UBSAN_LIBS, f"UBSan for {label}")
            compile_flags.append("/clang:-fno-sanitize-recover=undefined")
        if "address" in sanitizers:
            import_library = ASAN_DLL.removesuffix(".dll") + ".lib"
            thunk = f"clang_rt.asan_{runtime}_runtime_thunk-x86_64.lib"
            require_files(directory, (ASAN_DLL, import_library, thunk), f"ASan for {label}")
            link_flags.extend(["/INFERASANLIBS:NO", import_library, f"/WHOLEARCHIVE:{thunk}"])
            if runtime == "dynamic":
                link_flags.append("/INCLUDE:__asan_seh_interceptor")
            runtime_dirs.append(directory.as_posix())
    return {"sanitizers": list(sanitizers), "compile_flags": compile_flags, "link_flags": link_flags,
            "runtime_dirs": runtime_dirs}
