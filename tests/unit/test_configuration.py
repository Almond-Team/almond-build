
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from almond_build.integrations.configuration import configuration, write_profiles


WINDOWS = {
    "msvc": {
        "path": "C:/VS/VC/bin/cl.exe", "version": "19.52.37029", "toolset": "14.52.37025",
        "linker": "C:/VS/VC/bin/link.exe", "linker_version": "14.52.37029.0",
        "stl": {"version": "145", "update": "202609"}, "installation": "C:/VS",
    },
    "clang_cl": {"path": "C:/LLVM/bin/clang-cl.exe", "version": "23.1.0", "build": "fixture"},
    "sdk": {"version": "10.0.26100.0"},
}


class ConfigurationTests(unittest.TestCase):
    def test_abi_axes_use_separate_profile_directories(self):
        cases = [
            ("msvc", 20, "debug", "dynamic"),
            ("msvc", 23, "debug", "dynamic"),
            ("clang-cl", 20, "debug", "dynamic"),
            ("msvc", 20, "debug", "static"),
        ]
        with tempfile.TemporaryDirectory() as root:
            keys = []
            contents = []
            for case in cases:
                selected = configuration(WINDOWS, *case)
                profiles = write_profiles(Path(root), selected, WINDOWS)
                keys.append(profiles["directory"])
                contents.append(Path(profiles["host"]).read_text())
            self.assertEqual(len(set(keys)), len(cases))
            self.assertIn("compiler.cppstd=23", contents[1])
            self.assertIn("compiler=clang", contents[2])
            self.assertIn("compiler.runtime=static", contents[3])
            self.assertEqual(configuration(WINDOWS, *cases[0])["key"], Path(keys[0]).name)

    def test_modes_keep_compiler_linker_and_conan_settings_consistent(self):
        expected = {
            "debug": ("Debug", "Debug", "/MDd", "/Od", True, False),
            "release-debug-info": ("RelWithDebInfo", "Release", "/MD", "/O2", True, True),
            "release": ("Release", "Release", "/MD", "/O2", False, True),
        }
        for compiler in ("msvc", "clang-cl"):
            for mode, (build_type, runtime_type, crt, optimize, symbols, dead_code) in expected.items():
                with self.subTest(compiler=compiler, mode=mode):
                    config = configuration(WINDOWS, compiler, 23, mode, "dynamic")
                    self.assertEqual(config["build_type"], build_type)
                    self.assertEqual(config["runtime_type"], runtime_type)
                    self.assertIn(crt, config["compile_flags"])
                    self.assertIn(optimize, config["compile_flags"])
                    self.assertEqual("/Z7" in config["compile_flags"], symbols)
                    self.assertEqual("/DEBUG:FULL" in config["link_flags"], symbols)
                    self.assertEqual("/OPT:REF" in config["link_flags"], dead_code)
                    self.assertEqual("/OPT:ICF" in config["link_flags"], dead_code)
                    self.assertIn("/INCREMENTAL:NO", config["link_flags"])
