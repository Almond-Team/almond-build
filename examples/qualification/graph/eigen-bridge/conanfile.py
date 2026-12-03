
import os

from conan import ConanFile
from conan.tools.files import copy


class EigenBridge(ConanFile):
    name = "almond-eigen-bridge"
    version = "0.1"
    package_type = "header-library"
    options = {"alignment": [16, 32]}
    default_options = {"alignment": 16}
    exports_sources = "include/*"

    def requirements(self):
        self.requires("eigen/5.0.1", transitive_headers=True)

    def package(self):
        copy(self, "*.hpp", src=os.path.join(self.source_folder, "include"),
             dst=os.path.join(self.package_folder, "include"))

    def package_info(self):
        self.cpp_info.defines = [f"EIGEN_MAX_ALIGN_BYTES={self.options.alignment}"]
