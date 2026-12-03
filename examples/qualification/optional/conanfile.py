from pathlib import Path

from conan import ConanFile
from conan.tools.files import save


PROBES = {
    "base": (None, None),
    "rapidcheck": ("rapidcheck/cci.20231215", "rapidcheck::rapidcheck_rapidcheck"),
    "catch2": ("catch2/3.16.1", "catch2::_catch2"),
    "snitch": ("snitch/1.2.3", "snitch::_snitch"),
    "trompeloeil": ("trompeloeil/49", "trompeloeil"),
    "fakeit": ("fakeit/2.5.0", "fakeit"),
    "nanobench": ("nanobench/4.6.0", "nanobench"),
    "catch2_benchmark": ("catch2/3.16.1", "catch2::_catch2"),
    "celero": ("celero/2.9.0", "celero"),
}


class AlmondOptionalQualification(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    options = {"probe": list(PROBES)}
    default_options = {"probe": "base", "fakeit/*:integration": "standalone"}
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def requirements(self):
        requirement, _ = PROBES[str(self.options.probe)]
        if requirement:
            self.requires(requirement)

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)
        self.folders.generators = "build/conan"

    def generate(self):
        integration = self.python_requires["almond-build"].module
        probe = str(self.options.probe)
        _, component = PROBES[probe]
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, (component,) if component else ()).generate()
        target = ['target("optional_probe")', 'set_kind("binary")', 'add_rules("almond.conan")',
                  f'add_files(path.join(os.projectdir(), "{probe}.cpp"))']
        if component:
            target.append(f'set_values("almond.conan.components", "{component}")')
        if probe == "snitch":
            target.append('add_ldflags("/INCLUDE:main", {force = true})')
        save(self, str(Path(self.generators_folder) / "probe.lua"), "\n".join(target) + "\n")

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()
