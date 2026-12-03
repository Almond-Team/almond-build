
import os

from conan import ConanFile
from conan.tools.files import copy


class Stamp(ConanFile):
    name = "almond-qualification-stamp"
    version = "0.1"
    package_type = "application"
    settings = "os"
    exports_sources = "stamp.cmd"

    def package(self):
        copy(self, "stamp.cmd", src=self.source_folder, dst=os.path.join(self.package_folder, "bin"))

    def package_info(self):
        self.runenv_info.prepend_path("PATH", os.path.join(self.package_folder, "bin"))
