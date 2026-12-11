from conan import ConanFile


class InstrumentationQualification(ConanFile):
    name = "almond-qual-diagnostics"
    version = "0.1"
    package_type = "static-library"
    settings = "os", "arch", "compiler", "build_type"
    exports_sources = "include/*", "src/*", "xmake.lua"
    requires = "almond-qual-external/0.1"
    python_requires = "almond-build/0.1.0"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-qual-external",)).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build(verbose=True)

    def package(self):
        self.python_requires["almond-build"].module.Xmake(self).install()

    def package_info(self):
        self.cpp_info.libs = ["diagnostic_probe"]
        self.cpp_info.requires = ["almond-qual-external::almond-qual-external"]
