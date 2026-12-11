import os
import re
from hashlib import sha256
from pathlib import Path

from conan import ConanFile
from conan.errors import ConanInvalidConfiguration
from conan.tools.files import copy


class AlmondPgoArchiveQualification(ConanFile):
    name = "almond-qualification-pgo"
    version = "0.1.0"
    package_type = "static-library"
    settings = "os", "arch", "compiler", "build_type"
    options = {"profile_sha256": ["ANY"]}

    def validate(self):
        if (str(self.settings.os), str(self.settings.arch), str(self.settings.compiler)) != (
                "Windows", "x86_64", "clang"):
            raise ConanInvalidConfiguration("This fixture archives clang-cl ThinLTO/PGO bitcode for Windows x64.")
        if not re.fullmatch(r"[a-f0-9]{64}", str(self.options.profile_sha256)):
            raise ConanInvalidConfiguration("profile_sha256 must identify the merged LLVM profile.")

    def package(self):
        archive = Path(self.conf.get("user.almond:fixture_archive", check_type=str))
        expected = self.conf.get("user.almond:fixture_archive_sha256", check_type=str)
        if archive.name != "kernel.lib" or sha256(archive.read_bytes()).hexdigest() != expected:
            raise ConanInvalidConfiguration("The prepared ThinLTO/PGO archive does not match the fixture receipt.")
        copy(self, archive.name, str(archive.parent), os.path.join(self.package_folder, "lib"))

    def package_info(self):
        self.cpp_info.libs = ["kernel"]
        self.cpp_info.includedirs = []
