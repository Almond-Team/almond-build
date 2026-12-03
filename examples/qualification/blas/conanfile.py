from conan import ConanFile
from conan.errors import ConanInvalidConfiguration


class AlmondBlasQualification(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    options = {"cpu_backend": ["none", "openblas", "onemkl", "fixture-ilp64"], "index_abi": ["lp64", "ilp64"]}
    default_options = {
        "cpu_backend": "none", "index_abi": "lp64", "openblas/*:shared": True,
        "openblas/*:build_lapack": True, "openblas/*:use_thread": True,
        "openblas/*:use_locking": True, "openblas/*:dynamic_arch": True,
    }
    requires = "almond-qualification-blas/0.1.0"
    python_requires = "almond-build/0.1.0#3754b58e39fba68c5f86be7eff381248"

    def validate_selection(self):
        bridge = self.dependencies.host["almond-qualification-blas"]
        backend = str(bridge.options.backend)
        selected = str(self.options.cpu_backend)
        if backend != selected:
            raise ConanInvalidConfiguration(
                f"CPU backend conflict: qualification consumer cpu_backend={selected}; "
                f"{bridge.ref} backend={backend} selects the Eigen BLAS interface."
            )
        abi = "ilp64" if backend == "fixture-ilp64" else "lp64"
        requested = str(self.options.index_abi)
        if abi != requested:
            raise ConanInvalidConfiguration(
                f"BLAS index ABI mismatch: consumer requires {requested.upper()}, "
                f"{bridge.ref} backend={backend} declares {abi.upper()}."
            )

    def layout(self):
        self.python_requires["almond-build"].module.xmake_layout(self)
        self.folders.generators = "build/conan"

    def generate(self):
        self.validate_selection()
        integration = self.python_requires["almond-build"].module
        integration.XmakeToolchain(self).generate()
        integration.XmakeDeps(self, ("almond-qualification-blas",)).generate()
        integration.AlmondBazelDeps(self).generate()

    def build(self):
        xmake = self.python_requires["almond-build"].module.Xmake(self)
        xmake.configure()
        xmake.build()
