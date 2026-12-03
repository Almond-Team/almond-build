import shlex
from pathlib import Path

from conan import ConanFile
from conan.errors import ConanInvalidConfiguration
from conan.tools.files import copy


class LinuxSanitizerFixture(ConanFile):
    name = "almond-qual-linux-sanitizer"
    version = "0.1.0"
    package_type = "application"
    settings = "os", "arch", "compiler", "build_type"
    options = {"instrumentation": ["none", "memory", "thread", "leak"]}
    default_options = {"instrumentation": "none"}
    exports_sources = "diagnostic.cpp", "main.cpp"

    def validate(self):
        if self.settings.os != "Linux" or self.settings.arch != "x86_64" or self.settings.compiler != "clang":
            raise ConanInvalidConfiguration("The sanitizer fixture targets Linux x86_64 Clang.")

    def build(self):
        driver = self.conf.get("tools.build:compiler_executables", check_type=dict)["cpp"]
        mode = str(self.options.instrumentation)
        optimization = "-O1" if mode == "thread" else "-O0"
        common = [driver, "-std=c++20", optimization, "-g", "-fno-omit-frame-pointer", "-pthread"]
        if mode != "none":
            common += [f"-fsanitize={mode}", f"-DALMOND_{mode.upper()}"]
        source = Path(self.source_folder)
        commands = (
            [*common, "-fPIC", "-shared", str(source / "diagnostic.cpp"), "-o", "libalmond_sanitizer.so"],
            [*common, "-fPIE", "-pie", str(source / "main.cpp"), "-L.", "-lalmond_sanitizer",
             "-Wl,-rpath,$ORIGIN/../lib", "-o", "almond_sanitizer"],
        )
        for command in commands:
            self.run(shlex.join(command), cwd=self.build_folder)

    def package(self):
        root = Path(self.package_folder)
        copy(self, "almond_sanitizer", self.build_folder, str(root / "bin"))
        copy(self, "libalmond_sanitizer.so", self.build_folder, str(root / "lib"))
