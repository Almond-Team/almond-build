from conan import ConanFile


PROBES = {
    "none": None,
    "glm": "glm/1.0.3",
    "boost": "boost/1.91.0",
    "xtensor": "xtensor/0.27.1",
    "nlopt": "nlopt/2.11.0",
    "sundials": "sundials/7.5.0",
    "onetbb": "onetbb/2023.1.0",
    "taskflow": "taskflow/4.0.0",
    "mimalloc": "mimalloc/3.5.1",
    "jemalloc": "jemalloc/5.4.0",
}


class AlmondNumericalAddon(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    options = {"probe": list(PROBES)}
    default_options = {"probe": "none", "boost/*:header_only": True}

    def requirements(self):
        requirement = PROBES[str(self.options.probe)]
        if requirement:
            self.requires(requirement)
