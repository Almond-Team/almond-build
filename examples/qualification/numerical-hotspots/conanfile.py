from conan import ConanFile


class AlmondNumericalHotspotsQualification(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    requires = "sleef/3.9.0"
    default_options = {"sleef/*:shared": False}
