from conan import ConanFile


class NativeFixture(ConanFile):
    name = "native-qualification"
    version = "0.1.0"
    settings = "os", "arch", "compiler", "build_type"
    python_requires = "almond-build/0.1.0"

    def requirements(self):
        self.requires("almond-cli-fixture/1.0")

    def build_requirements(self):
        self.tool_requires("almond-cli-generator/1.0")

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-cli-fixture::api",)).generate()
