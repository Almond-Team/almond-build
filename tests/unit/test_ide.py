"""Exercise the local solution contract without Conan or installed build tools."""

import runpy
import sys
import tempfile
import unittest
import xml.etree.ElementTree as xml
from io import BytesIO, TextIOWrapper
from pathlib import Path
from unittest.mock import patch

from almond_build.integrations.windows import SetupError
from almond_build.project import ide_action
from almond_build.project.ide_profiles import IdeProfile, check_toolchain
from almond_build.project.ide_projects import Fragment, project_xml, tag
from almond_build.project.solutions import MSBUILD_NS

MANIFEST = '''schema = 2
[project]
backends = ["xmake", "bazel"]
default_profile = "linux"
[package]
name = "demo"
version = "0.1.0"
main_target = "program"
[profiles.linux]
mode = "debug"
platform = "linux"
[profiles.arm64]
mode = "debug"
arch = "armv8"
[targets.program]
kind = "executable"
sources = ["main.cpp"]
[targets.linux-only]
kind = "static"
sources = ["linux.cpp"]
when.platforms = ["linux"]
'''

class IdeExportTests(unittest.TestCase):
    def test_missing_toolchain_leaves_declared_profiles_visible(self):
        profiles = [IdeProfile("debug", {}, set()), IdeProfile("linux", {}, set(), "Linux is unavailable")]
        with patch("almond_build.project.ide_profiles.discover_profile_environment",
                   side_effect=SetupError("Missing compiler")):
            check_toolchain(None, profiles, offline=False)
        self.assertEqual([profile.unavailable for profile in profiles], ["Missing compiler", "Linux is unavailable"])

    def test_project_files_keep_their_identity_when_switching_profiles(self):
        profiles = [IdeProfile("release", {}, set(), default=True),
                    IdeProfile("ide", {"program": "program"}, {"program"})]
        native = xml.fromstring(f'''<Project xmlns="{MSBUILD_NS}">
          <ItemGroup Label="ProjectConfigurations"><ProjectConfiguration Include="old|x64"/></ItemGroup>
          <PropertyGroup Label="Globals"><XmakeProjectDir>..</XmakeProjectDir></PropertyGroup>
          <ItemGroup><ClCompile Include="$(XmakeProjectDir)/main.cpp"><CompileAs>CompileAsCpp</CompileAs></ClCompile></ItemGroup>
          <Import Project="Microsoft.Cpp.targets"/>
        </Project>''')
        fragment = Fragment(Path.cwd() / "generated/project.vcxproj", "guid", native)
        project = xml.fromstring(project_xml("guid", profiles, "program", {"ide": {"program": fragment}}, {}))
        files = [group for group in project.findall(tag("ItemGroup")) if group.find(tag("ClCompile")) is not None]
        self.assertEqual(len(files), 1)
        self.assertIsNone(files[0].get("Condition"))
        source = files[0].find(tag("ClCompile"))
        self.assertEqual(Path(source.get("Include")), Path.cwd() / "main.cpp")
        self.assertIn("Profile - ide|x64", source.find(tag("CompileAs")).get("Condition"))
        excluded = source.find(tag("ExcludedFromBuild"))
        self.assertEqual(excluded.text, "true")
        self.assertTrue(excluded.get("Condition").startswith("!("))
        self.assertIn("Profile - ide|x64", excluded.get("Condition"))

    def test_action_script_can_write_output_to_legacy_console(self):
        script = Path(__file__).resolve().parents[2] / "scripts/ide_action.py"
        with tempfile.TemporaryDirectory() as work, TextIOWrapper(BytesIO(), encoding="ascii") as output:
            (Path(work) / "almond.toml").write_text(MANIFEST, encoding="utf-8")
            arguments = [str(script), "--workspace", work, "--profile", "linux", "--expected", "prepared",
                         "xmake", "build", "program"]
            with (patch.object(sys, "argv", arguments), patch.object(sys, "stdout", output),
                  patch.object(sys, "stderr", output), patch.object(ide_action, "run_action", side_effect=lambda *_: print("Ω")),
                  self.assertRaises(SystemExit) as exit_status):
                runpy.run_path(str(script), run_name="__main__")
            self.assertIsNone(exit_status.exception.code)
            output.flush()
            self.assertIn(b"\\u03a9", output.buffer.getvalue())
