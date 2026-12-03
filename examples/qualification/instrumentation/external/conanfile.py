from conan import ConanFile


class ExternalQualification(ConanFile):
    name = "almond-qual-external"
    version = "0.1"
    package_type = "static-library"
    settings = "os", "arch", "compiler", "build_type"
    exports_sources = "include/*", "src/*", "xmake.lua"
    python_requires = "almond-build/0.1.0"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build(verbose=True)

    def package(self):
        self.python_requires["almond-build"].module.Xmake(self).install()

    def package_info(self):
        self.cpp_info.libs = ["external_probe"]
