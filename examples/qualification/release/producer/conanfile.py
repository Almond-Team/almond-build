from pathlib import Path

from conan import ConanFile
from conan.tools.files import copy


class AlmondReleaseFixture(ConanFile):
    name = "almond-qual-release"
    version = "0.1.0"
    package_type = "shared-library"
    settings = "os", "arch", "compiler", "build_type"
    exports_sources = "include/*", "modules/*", "src/*", "xmake.lua", "README.md"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def requirements(self):
        self.requires("eigen/5.0.1", transitive_headers=False)
        self.requires("openblas/0.3.30", transitive_headers=False, transitive_libs=False)

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("eigen::eigen3", "openblas::openblas_component")).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()

    def package(self):
        self.python_requires["almond-build"].module.Xmake(self).install()
        package = Path(self.package_folder)
        copy(self, "README.md", self.source_folder, package / "docs", keep_path=False)
        for symbol in package.rglob("*.pdb"):
            symbol.unlink()

    def package_info(self):
        api = self.cpp_info.components["api"]
        api.libs = ["almond_release_fixture"]
        api.set_property("almond_module_sources", [str(Path(self.package_folder) / "modules/release_fixture.cppm")])
