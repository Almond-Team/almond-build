from pathlib import Path

from conan import ConanFile
from conan.errors import ConanInvalidConfiguration
from conan.tools.files import copy


class AlmondBlasBridge(ConanFile):
    name = "almond-qualification-blas"
    version = "0.1.0"
    package_type = "header-library"
    settings = "os", "arch", "compiler", "build_type"
    options = {"backend": ["none", "openblas", "fixture-ilp64"]}
    default_options = {"backend": "none"}
    exports_sources = "include/*"

    def requirements(self):
        if self.options.backend == "openblas":
            self.requires("eigen/5.0.1", transitive_headers=True)
            self.requires("openblas/0.3.30", transitive_headers=True, transitive_libs=True)

    def validate(self):
        if self.options.backend == "openblas":
            blas = self.dependencies.host["openblas"]
            if not blas.options.build_lapack:
                raise ConanInvalidConfiguration(f"{blas.ref} needs build_lapack=True for LAPACKE.")

    def package(self):
        copy(self, "*.hpp", Path(self.source_folder) / "include", Path(self.package_folder) / "include")

    def package_info(self):
        backend = str(self.options.backend)
        index_bits = 64 if backend == "fixture-ilp64" else 32
        self.cpp_info.defines = [f"ALMOND_BLAS_INDEX_BITS={index_bits}", "EIGEN_MAX_ALIGN_BYTES=16"]
        if backend == "openblas":
            self.cpp_info.defines += [
                "ALMOND_USE_OPENBLAS", "EIGEN_USE_BLAS", "EIGEN_USE_LAPACKE", "HAVE_LAPACK_CONFIG_H",
                "_CRT_USE_C_COMPLEX_H",
            ]
            self.cpp_info.requires = ["eigen::eigen3", "openblas::openblas_component"]
