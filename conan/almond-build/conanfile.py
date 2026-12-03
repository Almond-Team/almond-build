from conan import ConanFile

from bazel_integration import AlmondBazelDeps
from deps import XmakeDeps
from toolchain import XmakeToolchain
from xmake import Xmake, xmake_layout


class AlmondBuild(ConanFile):
    name = "almond-build"
    version = "0.1.0"
    package_type = "python-require"
    exports = "deps.py", "toolchain.py", "xmake.py", "almond-conan.lua", "bazel_integration.py"
