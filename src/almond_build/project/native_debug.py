"""Launch a Windows executable with a literal environment before attaching its IDE."""

import base64
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

from almond_build.integrations.windows import SetupError
from almond_build.resources import resource_root


ATTACH_TIMEOUT = 90
CREATE_SUSPENDED = 0x00000004


def attach_command(ide, executable, solution, pid):
    if ide == "rider":
        return [executable, "attach-to-process", "native", str(pid), solution], None
    script = resource_root() / "scripts/ide_visual_studio_attach.ps1"
    command = base64.b64encode(script.read_text(encoding="utf-8").encode("utf-16-le")).decode("ascii")
    environment = {
        **os.environ,
        "ALMOND_ATTACH_IDE": str(executable),
        "ALMOND_ATTACH_SOLUTION": str(solution),
        "ALMOND_ATTACH_PID": str(pid),
    }
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", command], environment


def wait_for_attachment(check_debugger, process, adapter, ide, log):
    attached = wintypes.BOOL()
    deadline = time.monotonic() + ATTACH_TIMEOUT
    while True:
        if not check_debugger(process, ctypes.byref(attached)):
            raise ctypes.WinError(ctypes.get_last_error())
        if attached.value:
            return
        if (status := adapter.poll()) not in (0, None):
            raise SetupError(f"{ide} could not attach to the native program (exit {status}). See {log}.")
        if time.monotonic() >= deadline:
            raise SetupError(f"{ide} did not attach to the native program within {ATTACH_TIMEOUT} seconds. See {log}.")
        time.sleep(0.1)


def debug_native(command, environment, cwd, ide, executable, solution, log):
    if os.name != "nt":
        raise SetupError("Native IDE debugging is available on Windows.")
    import _winapi

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    check_debugger = kernel.CheckRemoteDebuggerPresent
    check_debugger.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
    check_debugger.restype = wintypes.BOOL
    resume = kernel.ResumeThread
    resume.argtypes = (wintypes.HANDLE,)
    resume.restype = wintypes.DWORD
    argv = [str(argument) for argument in command]
    # CPython's Windows process binding returns both handles, so the child can
    # remain suspended until the selected IDE attaches to it.
    process, thread, pid, _ = _winapi.CreateProcess(
        argv[0], subprocess.list2cmdline(argv), None, None, False, CREATE_SUSPENDED,
        environment, str(cwd), subprocess.STARTUPINFO(),
    )
    adapter = None
    try:
        print(f"Waiting for {ide} to attach to process {pid}: {argv[0]}", flush=True)
        arguments, adapter_environment = attach_command(ide, executable, solution, pid)
        log = log.with_name(f"{log.stem}-{pid}{log.suffix}")
        with log.open("wb") as transcript:
            adapter = subprocess.Popen([str(argument) for argument in arguments], cwd=solution.parent,
                                       env=adapter_environment, stdout=transcript, stderr=subprocess.STDOUT)
            wait_for_attachment(check_debugger, process, adapter, ide, log)
            if resume(thread) == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())
            while _winapi.WaitForSingleObject(process, 250) != _winapi.WAIT_OBJECT_0:
                pass
        return _winapi.GetExitCodeProcess(process)
    except KeyboardInterrupt:
        print(f"Native debug session cancelled for process {pid}.", file=sys.stderr)
        return 130
    finally:
        try:
            if _winapi.WaitForSingleObject(process, 0) != _winapi.WAIT_OBJECT_0:
                _winapi.TerminateProcess(process, 1)
        finally:
            _winapi.CloseHandle(thread)
            _winapi.CloseHandle(process)
            if adapter is not None and adapter.poll() is None and ide == "visual-studio":
                adapter.terminate()
