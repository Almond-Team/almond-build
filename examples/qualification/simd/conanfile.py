from conan import ConanFile


class AlmondSimdQualification(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "highway/1.4.0", "xsimd/14.3.0"
    default_options = {"highway/*:shared": False}
