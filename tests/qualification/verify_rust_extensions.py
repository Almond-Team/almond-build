"""Use Xmake, Bazel and Conan hooks from a managed Lua workspace."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from cli_support import ROOT, call


def verify(args):
    work = args.work.resolve()
    root = work / "w"
    root.mkdir(parents=True, exist_ok=False)
    shutil.copytree(ROOT / "examples/qualification/managed-almond-math/extensions", root / "extensions")
    (root / "extensions/value.cpp.in").write_text("int extension_value() { return 42; }\n", encoding="utf-8")
    (root / "extensions/report.py").write_text('''def emit(context):
    text, = context["inputs"]
    path, = context["outputs"]
    (context["output"] / path).write_text(context["profile"] + ":" + text.read_text())
''', encoding="utf-8")
    (root / "main.cpp").write_text("int extension_value();\nint main() { return extension_value() != 42; }\n", encoding="utf-8")
    (root / "almond.lua").write_text('''workspace "managed-extensions"
    backend "xmake"
    backends { "xmake", "bazel" }
profile "debug"
profile "release"
project "math"
    kind "static"
project "probe"
    kind "executable"
    files { "main.cpp" }
    targetdeps { "math" }
extension("math-codegen", {
    backend = "xmake", path = "extensions/xmake_codegen.lua", symbol = "almond.math_codegen",
    inputs = { "extensions/value.cpp.in" }, outputs = { "value.cpp" }, targets = { "math" },
})
extension("bazel-codegen", {
    backend = "bazel", path = "extensions/bazel_codegen.bzl", symbol = "math_codegen",
    inputs = { "extensions/value.cpp.in", "extensions/notes.txt" }, targets = { "math" },
    sources = { "//:value.cpp" }, resources = { "//extensions:notes.txt" },
})
extension("report", {
    backend = "conan", stage = "generate", path = "extensions/report.py", symbol = "emit",
    inputs = { "extensions/notes.txt" }, outputs = { "note.txt" },
})
''', encoding="utf-8")
    env = {**os.environ, "CONAN_HOME": str(work / "h"), "ALMOND_CONAN_PATH": str(args.conan.resolve()),
           "ALMOND_XMAKE_PATH": str(args.xmake.resolve()), "PYTHONUTF8": "1",
           "ALMOND_BAZEL_OUTPUT_ROOT": str(work / "bazel-cache")}
    base = [args.almond.resolve(), "--workspace", root, "--bazel-path", args.bazel.resolve()]

    def almond(label, *arguments):
        return json.loads(call([*base, *arguments], root, env, work / f"{label}.log"))

    xmake = almond("xmake", "build", "run", "--profile", "debug", "--target", "probe", "--offline")
    stage = root / "build/almond/xmake/profile-debug"
    xmake_env = {**env, "XMAKE_CONFIGDIR": str(stage / "xmake-config"),
                 "XMAKE_GLOBALDIR": str(root / "build/xmake-global")}
    direct_xmake = call([args.xmake.resolve(), "build", "-P", stage, "-y", "probe"], root, xmake_env,
                        work / "xmake-direct.log")
    assert "project.generate" in direct_xmake and "ready: true" in direct_xmake
    output = stage / "conan-extensions/report/note.txt"
    assert output.read_text().startswith("debug:")
    assert (stage / "artifacts/gen/math/math-codegen/value.cpp").is_file()
    first = almond("ide", "ide", "generate", "visual-studio", "--profile", "debug", "--offline")
    assert "value.cpp" in Path(first["project_files"]["math"]).read_text(encoding="utf-8-sig")
    warm = almond("xmake-reused", "build", "run", "--profile", "debug", "--target", "probe", "--offline")
    assert warm["conan"]["reused"]
    notes = root / "extensions/notes.txt"
    notes.write_text("updated\n", encoding="utf-8")
    changed = almond("different-hook-input", "build", "run", "--profile", "debug", "--target", "probe", "--offline")
    assert not changed["conan"]["reused"] and output.read_text() == "debug:updated\n"

    bazel = almond("bazel", "build", "run", "--profile", "release", "--target", "probe", "--backend", "bazel")
    assert (root / "build/almond/bazel/release/conan-extensions/report/note.txt").read_text() == "release:updated\n"
    export = almond("bazel-ide", "ide", "generate", "visual-studio", "--profile", "release", "--backend", "bazel",
                    "--database", "bazel_compile_commands.json")
    bridge = json.loads(Path(export["compilation_database"]).read_text(encoding="utf-8"))
    assert any(Path(row["file"]).name == "value.cpp" for row in bridge)
    assert "value.cpp" in Path(export["project_files"]["math"]).read_text(encoding="utf-8-sig")
    selection, = (root / "build/almond/bazel/release").glob("project-*/almond-selection.json")
    module = selection.parent
    toolchain = almond("bazel-toolchain", "env", "doctor", "--profile", "release", "--backend", "bazel")
    pins = json.loads((ROOT / "resources/config/windows-tools.json").read_text(encoding="utf-8"))
    bazel_env = {**env, "BAZEL_VC": str(Path(toolchain["windows"]["visual_studio"]) / "VC"),
                 "BAZEL_VC_FULL_VERSION": pins["msvc_toolset"], "BAZEL_WINSDK_FULL_VERSION": pins["sdk_version"],
                 "USE_BAZEL_VERSION": pins["tools"]["bazel"]["version"],
                 "BAZELISK_VERIFY_SHA256": pins["tools"]["bazel"]["sha256"], "BAZELISK_SKIP_WRAPPER": "true",
                 "ALMOND_BAZEL_SELECTION": str(selection), "ALMOND_BAZEL_COMPONENTS": str(module / "almond-components.json")}
    cache = Path(bridge[0]["directory"]).parents[2]
    call([args.bazel.resolve(), "--batch", f"--output_user_root={cache}", "build", "--lockfile_mode=error",
          "--repo_contents_cache=", "--symlink_prefix=/", "--compilation_mode=opt", "--platforms=//:msvc",
          "--features=-default_cpp_std", "--cxxopt=/std:c++20", "--copt=/MD", "//:probe"],
         module, bazel_env, work / "bazel-direct.log")

    rule = root / "extensions/xmake_codegen.lua"
    rule.write_text(rule.read_text(encoding="utf-8") + '''
    on_config(function (target) target:set("kind", "shared") end)
''', encoding="utf-8")
    committed = (stage / "managed-inputs.blake3").read_bytes()
    failed = subprocess.run([*base, "build", "configure", "--profile", "debug", "--offline"],
                            cwd=root, env=env, capture_output=True, check=False)
    (work / "xmake-conflict.log").write_bytes(failed.stdout + failed.stderr)
    assert failed.returncode == 1 and (stage / "managed-inputs.blake3").read_bytes() == committed
    result = work / "contract.json"
    result.write_text(json.dumps({"xmake": xmake, "bazel": bazel, "xmake_ide": first, "bazel_ide": export}, indent=2) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--xmake", required=True, type=Path)
    parser.add_argument("--bazel", required=True, type=Path)
    parser.add_argument("--conan", type=Path, default=ROOT / ".venv/Scripts/conan.exe")
    parser.add_argument("--almond", type=Path, default=ROOT / "target/debug/almond.exe")
    print(verify(parser.parse_args()))
