"""Install and verify the components of a Conan-managed build."""

import hashlib
import json
import os
import runpy
import shutil
import subprocess
import tempfile
from pathlib import Path

from conan.errors import ConanException


def headers(target, source):
    imported = set()
    include = sorted((Path(path) for path in target["public_includes"]), key=lambda path: len(path.parts), reverse=True)
    for pattern in target["headers"]:
        for path in sorted(source.glob(pattern)):
            if not path.is_file() or path in imported:
                continue
            if not path.resolve().is_relative_to(source):
                raise ConanException(f"Public header escapes the source directory: {path}")
            imported.add(path)
            relative = path.relative_to(source)
            directory = next((base for base in include if relative.is_relative_to(base)), None)
            yield path, relative.relative_to(directory) if directory is not None else relative


def component_rows(selection):
    return [selection["targets"][key] for key in selection["components"]]


def add_runtime_imports(recipe, metadata):
    for selector, interface in metadata["components"].items():
        name, _, component = selector.partition("::")
        _, dependency = recipe.dependencies.direct_host.of(name)
        info = dependency.cpp_info
        components = [info.components[component]] if component in info.components else (
            list(info.components.values()) or [info]
        )
        imports = []
        for entry in components:
            for name in entry.get_property("almond_runtime_libraries") or ():
                binary = next((Path(directory) / f"{name}.dll" for directory in entry.bindirs
                               if (Path(directory) / f"{name}.dll").is_file()), None)
                archive = next((Path(directory) / f"{name}.lib" for directory in entry.libdirs
                                if (Path(directory) / f"{name}.lib").is_file()), None)
                if binary is None or archive is None:
                    raise ConanException(f"Missing runtime library {name} for Conan component {selector}.")
                imports.append(archive.as_posix())
                directory = binary.parent.as_posix()
                if directory not in interface["bindirs"]:
                    interface["bindirs"].append(directory)
        if imports:
            interface["runtime_imports"] = list(dict.fromkeys(imports))


def binary_outputs(target):
    name = target["name"]
    kind = target["kind"]
    if kind == "shared":
        return ((".dll", f"bin/{name}.dll", name + ".dll"),
                (".lib", f"lib/{name}.lib", name + "_import_library"))
    if kind == "static":
        return ((".lib", f"lib/{name}.lib", name),)
    if kind in {"executable", "test"}:
        return ((".exe", f"bin/{name}.exe", name),)
    return ()


def verify_package(source, package, selection):
    missing = []
    for target in component_rows(selection):
        names = [Path("include") / relative for _, relative in headers(target, source)]
        names.extend(Path(destination) for _, destination, _ in binary_outputs(target))
        missing.extend(str(path) for path in names if not (package / path).is_file())
    if missing:
        raise ConanException(f"Missing artifacts in the {selection['configuration']['backend']} package: {', '.join(missing)}")


def bazel_run(recipe, source, selection, toolchain, link_flags, execution_flags, *, packaging, cache_root=None):
    executable = (recipe.conf.get("user.almond:bazel") or os.environ.get("ALMOND_BAZEL_PATH") or
                  shutil.which("bazel") or shutil.which("bazelisk"))
    if not executable:
        raise ConanException("Bazel is missing. Run almond env setup or set user.almond:bazel for native packaging.")
    native = runpy.run_path(str(source / ".almond/bazel_native.py"))
    offline = recipe.conf.get("user.almond:bazel_offline", default=False, check_type=bool)
    fallback = os.environ.get("ALMOND_BAZEL_PACKAGE_CACHE", str(Path(tempfile.gettempdir()) / "almond-conan-bazel"))
    base = Path(cache_root or fallback)
    key = hashlib.sha256((os.path.normcase(str(source)) + json.dumps(selection["configuration"],
                         sort_keys=True)).encode()).hexdigest()[:16]
    output = base / "workspaces" / key
    expected = (source / ".bazelversion").read_text(encoding="utf-8").strip()
    environment = native["bazel_environment"](
        toolchain["toolchain"], toolchain["driver"], toolchain["linker"], toolchain["toolset"], toolchain["sdk"],
        selection["python"], source / ".almond/msvc_bazel_driver.py", toolchain.get("runtime_dirs", ()),
    )
    environment["ALMOND_MANAGED_SELECTION"] = str(Path(recipe.generators_folder) / "almond-managed.json")
    environment = {**os.environ, **environment}

    def run(arguments):
        try:
            result = subprocess.run([executable, *map(str, arguments)], cwd=source, env=environment,
                                    encoding="utf-8", errors="replace", capture_output=True, check=False)
        except OSError as error:
            raise ConanException(f"Cannot run Bazel at {executable}: {error}") from error
        if result.returncode:
            raise ConanException(f"Bazel exited with {result.returncode}: {result.stderr or result.stdout}")
        return result.stdout.strip(), result.stderr

    def configured_flags(action):
        explicit = execution_flags.get(action, ())
        if not any(value.startswith("--repository_cache=") for value in explicit):
            if cache := os.environ.get("ALMOND_BAZEL_REPOSITORY_CACHE"):
                return [f"--repository_cache={Path(cache).resolve()}", *explicit]
        return explicit

    actual, _ = run(["--version"])
    if actual != f"bazel {expected}":
        raise ConanException(f"Expected Bazel {expected}, found {actual}.")
    crt = toolchain["crt"]
    compiler = toolchain["toolchain"]
    language = toolchain["language"]
    cpp_flag = f"/std:{language}" if compiler == "msvc" else f"/clang:-std={language}"
    configuration = toolchain.get("diagnostic_flags", {})
    options = [
        "--lockfile_mode=error", "--repo_contents_cache=", "--noshow_progress",
        *native["bazel_flags"](
            compiler, key, str(recipe.settings.build_type), cpp_flag, crt,
            list(dict.fromkeys([*link_flags, *configuration.get("exelinkflags", [])])),
            configuration.get("cxxflags", ()),
        ),
    ]
    if offline:
        options.append("--repository_disable_download")
    startup = [f"--output_user_root={base.resolve()}", f"--output_base={output.resolve()}"]
    targets = {
        f"//{target['bazel_package']}:{label}": (suffix, destination)
        for target in component_rows(selection) for suffix, destination, label in binary_outputs(target)
    }
    labels = list(targets) if packaging else ["//..."]
    if not labels:
        return {}
    recipe.output.info(f"Bazel host configuration {toolchain['key']}")
    build_flags = configured_flags("build")
    if build_flags:
        recipe.output.info("Bazel build options " + json.dumps(build_flags))
    _, log = run([*startup, "build", *options, *build_flags, *labels])
    recipe.output.info(log)
    if not packaging:
        return {}
    execution_root, _ = run([*startup, "info", *options, *configured_flags("info"), "execution_root"])
    artifacts = {}
    for label, (suffix, destination) in targets.items():
        files, _ = run([*startup, "cquery", *options, *configured_flags("cquery"), "--output=files", label])
        paths = [Path(execution_root) / line for line in files.splitlines() if Path(line).suffix.lower() == suffix]
        if len(paths) != 1 or not paths[0].is_file():
            raise ConanException(f"Expected one built {suffix} for {label}. Found {files!r}.")
        artifacts[destination] = paths[0].as_posix()
    return artifacts


def install_bazel(source, package, selection, artifacts):
    expected = {destination for target in component_rows(selection) for _, destination, _ in binary_outputs(target)}
    if artifacts.keys() != expected:
        raise ConanException("The prepared Bazel artifact list no longer matches the selected package components.")
    files = {destination: Path(path) for destination, path in artifacts.items()}
    for target in component_rows(selection):
        for path, relative in headers(target, source):
            name = (Path("include") / relative).as_posix()
            if name in files and files[name] != path:
                raise ConanException(f"Conflicting package headers installed at {name}: {files[name]} and {path}.")
            files[name] = path
    for destination, path in files.items():
        target = package / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def configured_xmake(recipe, flags):
    xmake = recipe.python_requires["almond-build"].module.Xmake
    if not any(flags.values()):
        return xmake(recipe)

    class ConfiguredXmake(xmake):
        def _run(self, task, *arguments):
            super()._run(task, *flags.get(task, ()), *arguments)

    return ConfiguredXmake(recipe)
