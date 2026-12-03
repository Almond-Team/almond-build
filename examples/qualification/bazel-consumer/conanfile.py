from conan import ConanFile


class BazelConsumer(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "almond-qual-native/0.1"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.folders.generators = "build/conan"

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.AlmondBazelDeps(self, ("almond-qual-native::core",)).generate()
