"""Configure, build, and install one Conan-generated Xmake configuration."""

import json
import os
import shutil
from pathlib import Path
from subprocess import list2cmdline

from conan.errors import ConanException
from conan.tools.env import Environment
from conan.tools.layout import basic_layout

from toolchain import configuration, xmake_build_subdir


def xmake_layout(recipe):
    basic_layout(recipe)
    settings = configuration(recipe)
    recipe.folders.generators = f"build/conan/{settings['key']}"
    recipe.cpp.build.libdirs = [xmake_build_subdir(settings).as_posix()]


class Xmake:
    def __init__(self, recipe):
        self.recipe = recipe
        self.directory = Path(recipe.generators_folder).resolve()
        self.settings = configuration(recipe)
        self.project = Path(recipe.source_folder).resolve()
        self.executable = recipe.conf.get("user.almond:xmake") or shutil.which("xmake")
        if not self.executable:
            raise ConanException("Xmake is missing. Run the Windows bootstrap or set user.almond:xmake.")

    def _run(self, task, *arguments):
        # A checkout can contain other xmake.lua files above an editable submodule.
        command = list2cmdline([str(self.executable), task, "-P", str(self.project), *map(str, arguments)])
        self.recipe.output.info(f"Xmake host configuration {self.settings['key']}")
        environment = Environment()
        environment.define("XMAKE_CONFIGDIR", (self.directory / "xmake-config").as_posix())
        environment.prepend_path("PATH", str(Path(self.settings["driver"]).parent))
        with environment.vars(self.recipe).apply():
            self.recipe.run(command, cwd=str(self.project), env="conanbuild")

    def configure(self):
        path = self.directory / "almond-toolchain.json"
        if not path.is_file():
            raise ConanException(f"Missing {path}. Run conan install with the selected host/build profiles.")
        prepared = json.loads(path.read_text())
        if prepared["key"] != self.settings["key"]:
            raise ConanException(f"Stale Xmake configuration {prepared['key']} at {path}, "
                                 f"expected {self.settings['key']}. Run conan install again.")
        options = {
            "plat": prepared["platform"], "arch": prepared["arch"], "toolchain": prepared["toolchain"],
            "mode": prepared["mode"], "runtimes": prepared["crt"], "builddir": prepared["builddir"],
            "cc": prepared["driver"], "cxx": prepared["driver"], "ld": prepared["linker"],
            "vs_toolset": prepared["toolset"], "vs_sdkver": prepared["sdk"],
            "almond_conan_dir": self.directory.as_posix(),
        }
        self._run("f", "-y", *(f"--{name}={value}" for name, value in options.items()))

    def build(self, target=None, *, verbose=False):
        self._run("build", "-y", *(["-v"] if verbose else []), *([target] if target else []))

    def install(self):
        if not self.recipe.package_folder:
            raise ConanException("Xmake install requires a package folder.")
        self._run("install", "-o", self.recipe.package_folder)
