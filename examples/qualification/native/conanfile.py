import os

from conan import ConanFile


def module_sources(directory):
    return [os.path.join(directory, "modules", name) for name in ("partition.cppm", "qualification.cppm")]


class AlmondNative(ConanFile):
    name = "almond-qual-native"
    version = "0.1"
    package_type = "static-library"
    settings = "os", "arch", "compiler", "build_type"
    exports_sources = "core/*", "extra/*", "modules/*", "src/*", "xmake.lua"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def requirements(self):
        self.requires("almond-qual-private/0.1", transitive_headers=False, transitive_libs=True)

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)
        for name in ("core", "extra"):
            self.cpp.source.components[name].includedirs = [f"{name}/include"]
            self.cpp.build.components[name].libdirs = self.cpp.build.libdirs
        self.cpp.source.components["core"].set_property("almond_module_sources", module_sources(self.recipe_folder))

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-qual-private::implementation",)).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()

    def package(self):
        self.python_requires["almond-build"].module.Xmake(self).install()

    def package_info(self):
        core = self.cpp_info.components["core"]
        core.libs = ["almond_qual_core"]
        core.includedirs = ["include/core"]
        core.defines = ["ALMOND_CORE_LEVEL=2"]
        core.requires = ["almond-qual-private::archive"]
        core.set_property("almond_module_sources", module_sources(self.package_folder))

        extra = self.cpp_info.components["extra"]
        extra.libs = ["almond_qual_extra"]
        extra.includedirs = ["include/extra"]
        extra.defines = ["ALMOND_EXTRA_LEVEL=7"]
