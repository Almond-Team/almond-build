import os

from conan import ConanFile
from conan.tools.files import copy


class AlmondQualificationGaGenerator(ConanFile):
    name = "almond-qualification-ga-generator"
    version = "0.1.0"
    package_type = "application"
    settings = "os", "arch"
    exports_sources = "ga_stub.py"

    def package(self):
        copy(self, "ga_stub.py", self.source_folder, os.path.join(self.package_folder, "bin"))

    def package_info(self):
        self.cpp_info.includedirs = []
        self.cpp_info.libdirs = []
