from conan import ConanFile


class ReleaseConsumer(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "almond-qual-release/0.1.0"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)
        self.folders.generators = "build/conan"

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-qual-release::api",)).generate()
        integration.AlmondBazelDeps(self).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()
