from conan import ConanFile
from conan.errors import ConanException


class MacroConsumers(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "almond-eigen-bridge/0.1", "eigen/5.0.1"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)

    def generate(self):
        bridge = self.dependencies.host["almond-eigen-bridge"]
        alignment = bridge.options.get_safe("alignment")
        if str(alignment) != "16" or "EIGEN_MAX_ALIGN_BYTES=16" not in bridge.cpp_info.defines:
            raise ConanException(
                "EIGEN_MAX_ALIGN_BYTES conflict: both consumers require 16, "
                f"almond-eigen-bridge/0.1 exports {alignment}."
            )
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-eigen-bridge",)).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()
