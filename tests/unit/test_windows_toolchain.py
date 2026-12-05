
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import doctor
from almond_build.integrations import windows


class WindowsToolchainTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.vs = root / "alternate Visual Studio"
        self.kits = root / "alternate Windows SDK"
        self.clang = root / "alternate LLVM" / "clang-cl.exe"
        self.version = "10.0.26100.0"
        self.toolset = "14.52.37025"
        vctools = self.vs / "VC" / "Tools" / "MSVC" / self.toolset
        for file in (
            vctools / "bin/Hostx64/x64/cl.exe",
            vctools / "bin/Hostx64/x64/link.exe",
            self.clang,
            self.kits / "Include" / self.version / "um/Windows.h",
            self.kits / "Include" / self.version / "shared/winapifamily.h",
            self.kits / "Include" / self.version / "ucrt/stdlib.h",
            self.kits / "Lib" / self.version / "um/x64/Kernel32.lib",
            self.kits / "Lib" / self.version / "ucrt/x64/ucrt.lib",
            self.kits / "bin" / self.version / "x64/rc.exe",
        ):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        headers = vctools / "include"
        headers.mkdir()
        (headers / "yvals_core.h").write_text(
            "#define _MSVC_STL_VERSION 145\n#define _MSVC_STL_UPDATE 202609L\n",
            encoding="utf-8",
        )
        self.args = [
            "--vs-root", str(self.vs), "--msvc-toolset", self.toolset,
            "--clang-cl", str(self.clang), "--sdk-root", str(self.kits),
            "--sdk-version", self.version,
        ]

    @staticmethod
    def fake_banner(arguments, *, expected_codes=(0,)):
        return {
            "cl.exe": "Microsoft C/C++ Compiler Version 19.52.37029 for x64\n",
            "link.exe": "Microsoft Incremental Linker Version 14.52.37029.0\n",
            "clang-cl.exe": "clang version 23.1.0 (fixture)\nTarget: x86_64-pc-windows-msvc\n",
        }[arguments[0].name]

    def test_doctor_uses_explicit_windows_paths(self):
        stdout = io.StringIO()
        with patch.object(windows, "run_tool", side_effect=self.fake_banner):
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(doctor.main([*self.args, "--toolchain-only"]), 0)
        found = json.loads(stdout.getvalue())
        self.assertEqual(found["msvc"]["installation"], str(self.vs.resolve()))
        self.assertEqual(found["msvc"]["version"], "19.52.37029")
        self.assertEqual(found["msvc"]["stl"]["update"], "202609")
        self.assertEqual(found["clang_cl"]["path"], str(self.clang.resolve()))
        self.assertEqual(found["clang_cl"]["version"], "23.1.0")
        self.assertEqual(found["sdk"]["root"], str(self.kits.resolve()))
        self.assertEqual(found["sdk"]["version"], self.version)
        for group in ("msvc", "clang_cl", "sdk"):
            self.assertEqual(found[group]["source"], "explicit")
            self.assertEqual(found[group]["architecture"], "x64")

    def test_reports_sdk_installation_and_runner_context(self):
        with patch.dict(windows.os.environ, {"ImageOS": "windows-test", "ImageVersion": "fixture"}):
            sdk = windows._sdk(self.kits, self.version)
        self.assertEqual(sdk["root"], str(self.kits.resolve()))
        self.assertEqual(sdk["source"], "explicit")
        self.assertEqual(sdk["runner_image"], {"name": "windows-test", "version": "fixture"})

    def test_rejects_incompatible_sdk_before_the_toolchain_is_used(self):
        stderr = io.StringIO()
        with patch.object(windows, "run_tool", side_effect=AssertionError("Compiler invoked")):
            with contextlib.redirect_stderr(stderr):
                result = doctor.main([*self.args[:-1], "10.0.99999.0", "--toolchain-only"])
        self.assertEqual(result, 1)
        self.assertIn("10.0.99999.0", stderr.getvalue())
        self.assertIn(self.version, stderr.getvalue())
