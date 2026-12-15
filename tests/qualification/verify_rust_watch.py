"""Exercise IDE refresh after saves, rename, and deletion on a Windows workspace."""

import argparse
import json
import os
import queue
import signal
import subprocess
import threading
import time
from pathlib import Path

from cli_support import ROOT, call


def atomic_save(path, contents):
    temporary = path.with_suffix(".save-tmp")
    temporary.write_bytes(contents)
    temporary.replace(path)


def verify(args):
    work = args.work.resolve()
    root = work / "w"
    source = root / "src"
    source.mkdir(parents=True, exist_ok=False)
    (source / "main.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
    manifest = root / "almond.lua"
    declaration = b'''workspace "watch-fixture"
    backend "xmake"
profile "debug"
project "app"
    kind "executable"
    files { "src/*.cpp" }
'''
    manifest.write_bytes(declaration)
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_CONAN_PATH": str(args.conan.resolve()),
           "ALMOND_XMAKE_PATH": str(args.xmake.resolve()), "PYTHONUTF8": "1"}
    base = [args.almond.resolve(), "--workspace", root]
    first = json.loads(call([*base, "ide", "generate", "visual-studio", "--offline", "--solution-dir", "Custom IDE",
                             "--database", "Custom IDE/compile_commands.json"], root, env, work / "generate.log"))
    generated = Path(first["project_files"]["app"])
    database = Path(first["compilation_database"])
    revisions = []
    events = queue.Queue()
    with (work / "watch.stderr.log").open("wb") as stderr:
        watcher = subprocess.Popen([*base, "--format", "ndjson", "ide", "watch", "--request", first["request"]],
                                   cwd=root, env=env, stdout=subprocess.PIPE, stderr=stderr, encoding="utf-8",
                                   creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)

        def capture():
            for line in watcher.stdout:
                events.put(json.loads(line))
            events.put(None)

        reader = threading.Thread(target=capture, daemon=True)
        reader.start()

        def await_event(kind):
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                received = events.get(timeout=max(0.01, deadline - time.monotonic()))
                assert received is not None, f"watcher exited before {kind}"
                revisions.append(received)
                if received["event"] == kind:
                    return received
            raise RuntimeError(f"missing {kind}")

        try:
            await_event("watch_started")
            switched = json.loads(call([*base, "ide", "refresh", "--request", first["request"],
                                        "--builtin-msbuild"], root, env, work / "switch-msbuild.log"))
            assert switched["msbuild_mode"] == "builtin"
            assert switched["solution"] == first["solution"]
            generated = Path(switched["project_files"]["app"])
            assert generated != Path(first["project_files"]["app"])
            before = generated.read_bytes(), database.read_bytes(), generated.stat().st_mtime_ns
            atomic_save(manifest, declaration + b"\n-- Save a comment only.\n")
            time.sleep(0.8)
            assert (generated.read_bytes(), database.read_bytes(), generated.stat().st_mtime_ns) == before
            atomic_save(manifest, declaration + b'project "unterminated\n')
            await_event("watch_rejected_inputs")
            assert (generated.read_bytes(), database.read_bytes(), generated.stat().st_mtime_ns) == before
            for index in range(500):
                scratch = source / f"{index}.unrelated"
                scratch.write_bytes(b"workspace save burst\n")
                scratch.unlink()
            atomic_save(source / "added.cpp", b"int added() { return 0; }\n")
            atomic_save(manifest, declaration)
            await_event("solution_updated")
            assert "added.cpp" in generated.read_text(encoding="utf-8-sig")
            assert "added.cpp" in database.read_text(encoding="utf-8-sig")
            request = root / "build/rider/almond/requests" / f'{first["request"]}.json'
            assert json.loads(request.read_text(encoding="utf-8"))["msbuild_mode"] == "builtin"
            (source / "added.cpp").rename(source / "renamed.cpp")
            await_event("solution_updated")
            assert "renamed.cpp" in generated.read_text(encoding="utf-8-sig")
            assert "added.cpp" not in generated.read_text(encoding="utf-8-sig")
            (source / "renamed.cpp").unlink()
            await_event("solution_updated")
            assert "renamed.cpp" not in database.read_text(encoding="utf-8-sig")
            watcher.send_signal(signal.CTRL_BREAK_EVENT)
            stopped = await_event("operation_finished")["result"]
            assert watcher.wait(10) == 0 and stopped["updates"] == 3 and stopped["rejected_inputs"] >= 1
            assert stopped["rescans"] >= 3
        finally:
            if watcher.poll() is None:
                watcher.kill()
                watcher.wait(10)
            reader.join(2)
    receipt = work / "contract.json"
    receipt.write_text(json.dumps({"solution": switched, "events": revisions}, indent=2) + "\n", encoding="utf-8")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--xmake", required=True, type=Path)
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    print(verify(parser.parse_args()))
