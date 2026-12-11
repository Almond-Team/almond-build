from conan import ConanFile


class Fixture(ConanFile):
    name = "native-bazel-fixture"
    version = "0.1.0"
    settings = "os", "arch", "compiler", "build_type"
    python_requires = "almond-build/0.1.0"
    requires = ("almond-cli-fixture/1.0",)

    def build_requirements(self):
        self.tool_requires("almond-cli-generator/1.0")

    def generate(self):
        self.python_requires["almond-build"].module.AlmondBazelDeps(self).generate()
