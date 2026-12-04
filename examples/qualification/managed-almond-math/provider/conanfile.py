from pathlib import Path

from conan import ConanFile
from conan.tools.files import copy


class FixtureValues(ConanFile):
    name = "almond-manifest-values"
    version = "1.0"
    package_type = "header-library"
    exports_sources = "include/*"

    def package(self):
        copy(self, "*.hpp", src=Path(self.source_folder) / "include", dst=Path(self.package_folder) / "include")

    def package_info(self):
        self.cpp_info.components["constants"].includedirs = ["include/constants"]
        self.cpp_info.components["scale"].includedirs = ["include/scale"]
