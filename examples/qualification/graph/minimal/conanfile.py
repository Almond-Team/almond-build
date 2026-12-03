
import os

from conan import ConanFile
from conan.tools.files import copy


class Minimal(ConanFile):
    name = "almond-minimal"
    package_type = "header-library"
    exports_sources = "include/*"

    def package_id(self):
        self.info.clear()

    def package(self):
        copy(self, "*.hpp", src=os.path.join(self.source_folder, "include"),
             dst=os.path.join(self.package_folder, "include"))
