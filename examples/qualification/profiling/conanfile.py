import json
from pathlib import Path

from conan import ConanFile
from conan.tools.files import copy


class AlmondProfilingQualification(ConanFile):
    name = "almond-profile-qualification"
    version = "0.1.0"
    package_type = "application"
    settings = "os", "arch", "compiler", "build_type"
    options = {"tracy": [True, False]}
    default_options = {
        "tracy": False,
        "tracy/*:enable": True,
        "tracy/*:on_demand": True,
        "tracy/*:only_localhost": True,
        "tracy/*:no_broadcast": True,
        "tracy/*:shared": False,
    }
    exports_sources = "tracy_workload.cpp", "xmake.lua"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def requirements(self):
        if self.options.tracy:
            self.requires("tracy/0.14.1")

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("tracy::tracyclient",) if self.options.tracy else ()).generate()
        marker = Path(self.generators_folder, "tracy.enabled")
        if self.options.tracy:
            marker.touch()
        else:
            marker.unlink(missing_ok=True)

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()

    def package(self):
        metadata = Path(self.generators_folder, "almond-toolchain.json")
        builddir = json.loads(metadata.read_text(encoding="utf-8"))["builddir"]
        for name in ("almond-tracy-probe.exe", "almond-tracy-probe.pdb"):
            copy(self, name, src=builddir, dst=str(Path(self.package_folder) / "bin"))
