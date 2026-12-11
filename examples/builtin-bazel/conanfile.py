from conan import ConanFile


class ModuleFeatures(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self).generate()
        integration.AlmondBazelDeps(self).generate()

    def build(self):
        self.python_requires["almond-build"].module.Xmake(self).configure()
