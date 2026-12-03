from conan import ConanFile


class AlmondConsumer(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "almond-qual-native/0.1"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-qual-native::core", "almond-qual-native::extra")).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()
