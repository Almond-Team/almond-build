from conan import ConanFile


class AlmondPrivate(ConanFile):
    name = "almond-qual-private"
    version = "0.1"
    package_type = "static-library"
    settings = "os", "arch", "compiler", "build_type"
    exports_sources = "include/*", "src/*", "xmake.lua"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)
        self.cpp.source.components["implementation"].includedirs = ["include"]
        self.cpp.build.components["archive"].libdirs = self.cpp.build.libdirs

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()

    def package(self):
        self.python_requires["almond-build"].module.Xmake(self).install()

    def package_info(self):
        archive = self.cpp_info.components["archive"]
        archive.libs = ["almond_qual_private"]
        archive.includedirs = []
        implementation = self.cpp_info.components["implementation"]
        implementation.defines = ["ALMOND_PRIVATE_INTERFACE=1"]
        implementation.requires = ["archive"]
