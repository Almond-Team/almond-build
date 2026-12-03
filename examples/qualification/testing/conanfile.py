from conan import ConanFile


class AlmondTestingQualification(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "gtest/1.17.0", "eigen/5.0.1"
    default_options = {"gtest/*:shared": False, "gtest/*:build_gmock": True, "gtest/*:no_main": True}
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)
        # The staged Bazel workspace and Xmake project share the Conan generation directory.
        self.folders.generators = "build/conan"

    def generate(self):
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("gtest::gmock", "eigen::eigen3")).generate()
        integration.AlmondBazelDeps(self).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()
