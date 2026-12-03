
import os

from conan import ConanFile
from conan.tools.files import save


class ContextConsumer(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "almond-minimal/1.0"
    tool_requires = "almond-qualification-stamp/0.1"

    def generate(self):
        tool = self.dependencies.build["almond-qualification-stamp"]
        host = self.dependencies.host["almond-minimal"]
        program = os.path.join(tool.cpp_info.bindirs[0], "stamp.cmd")
        stamp = os.path.join(self.generators_folder, "tool-context.txt")
        self.run(f'call "{program}" > "{stamp}"', env=None)
        save(self, os.path.join(self.generators_folder, "host-includes.txt"),
             "\n".join(host.cpp_info.includedirs) + "\n")
