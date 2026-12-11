from conan import ConanFile


class AlmondOpenClQualification(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "clblast/1.7.0", "opencl-headers/2025.07.22", "opencl-icd-loader/2025.07.22"
