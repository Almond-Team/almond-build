from conan import ConanFile


class DiagnosticsConsumer(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "almond-qual-diagnostics/0.1"
    python_requires = "almond-build/0.1.0"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)
        self.folders.generators = "build/conan"

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-qual-diagnostics",)).generate()
        integration.AlmondBazelDeps(self).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build(verbose=True)
