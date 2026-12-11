import re
from hashlib import file_digest
from pathlib import Path

from conan import ConanFile
from conan.errors import ConanInvalidConfiguration
from conan.tools.files import copy


class AlmondVendorBlasQualification(ConanFile):
    name = "almond-qualification-vendor-blas"
    version = "0.1.0"
    package_type = "shared-library"
    settings = "os", "arch", "compiler", "build_type"
    options = {
        "provider": ["onemkl", "blis"], "version_tag": ["ANY"], "index_abi": ["lp64", "ilp64"], "origin": ["ANY"],
    }
    default_options = {"index_abi": "lp64"}

    def validate(self):
        if self.settings.os != "Windows" or self.settings.arch != "x86_64":
            raise ConanInvalidConfiguration("The vendor fixture packages Windows x64 only.")
        if not re.fullmatch(r"[a-f0-9]{64}", str(self.options.origin)):
            raise ConanInvalidConfiguration("The origin option must hash the selected SDK artifact manifest.")

    def package(self):
        import json

        source = Path(self.conf.get("user.almond:vendor_root", check_type=str)).resolve()
        manifest = source / "origin.json"
        with manifest.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != str(self.options.origin):
                raise ConanInvalidConfiguration("The SDK origin manifest changed before packaging.")
        for name, digest in json.loads(manifest.read_text(encoding="utf-8"))["files"].items():
            path = (source / name).resolve()
            if not path.is_relative_to(source):
                raise ConanInvalidConfiguration(f"Invalid origin path: {name}")
            with path.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != digest:
                    raise ConanInvalidConfiguration(f"The vendor SDK input changed: {name}")
            copy(self, path.name, path.parent, Path(self.package_folder) / Path(name).parent)
        copy(self, "origin.json", source, self.package_folder)

    def package_info(self):
        if self.options.provider == "onemkl":
            self.cpp_info.libs = [f"mkl_intel_{self.options.index_abi}_dll", "mkl_sequential_dll", "mkl_core_dll"]
        else:
            self.cpp_info.libs = ["blis"]
