import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from conan import ConanFile
from conan.errors import ConanException
from conan.tools.files import save


class AlmondGaQualificationConsumer(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    tool_requires = "almond-qualification-ga-generator/0.1.0"

    def generate(self):
        tool = self.dependencies.build["almond-qualification-ga-generator"]
        program = Path(tool.cpp_info.bindirs[0]) / "ga_stub.py"
        abi = {
            "os": str(self.settings.os),
            "arch": str(self.settings.arch),
            "compiler": str(self.settings.compiler),
            "compiler_version": str(self.settings.compiler.version),
            "compiler_build": self.conf.get("user.almond:compiler_build", check_type=str),
            "cppstd": str(self.settings.compiler.cppstd),
            "runtime": str(self.settings.compiler.runtime),
            "runtime_type": str(self.settings.compiler.runtime_type),
        }
        inputs = Path(self.recipe_folder) / "kernel.json"
        abi_file = Path(self.generators_folder) / "abi.json"
        output = Path(self.generators_folder) / "generated_ga.hpp"
        save(self, abi_file, json.dumps(abi, sort_keys=True) + "\n")
        command = [sys.executable, "-B", str(program)]
        version = subprocess.check_output([*command, "--version"], text=True).strip()
        if version != str(tool.ref.version):
            raise ConanException(f"Generator version {version} does not match {tool.ref}.")
        subprocess.run(
            [*command, "--input", str(inputs), "--target-abi", str(abi_file), "--output", str(output)],
            cwd=self.generators_folder, timeout=30, check=True,
        )
        files = {path.name: sha256(path.read_bytes()).hexdigest() for path in (inputs, abi_file, output, program)}
        save(self, os.path.join(self.generators_folder, "ga-generation.json"), json.dumps({
            "tool": {"reference": str(tool.ref), "version": version, "context": str(tool.context)},
            "target_abi": abi, "sha256": files,
        }, indent=2) + "\n")
