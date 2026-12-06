"""Exercise the local solution contract without Conan or installed build tools."""

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as xml
from io import BytesIO, TextIOWrapper
from pathlib import Path
from unittest.mock import patch

from almond_build.integrations.windows import SetupError, visual_studio_installation
from almond_build.project import ide_action
from almond_build.project.ide_profiles import IdeProfile, check_labels, check_toolchain
from almond_build.project.ide_projects import Fragment, project_xml, read_projects, tag
from almond_build.project.managed_generate import generate
from almond_build.project.managed_guard import verify_generated
from almond_build.project.solutions import MSBUILD_NS
from almond_build.project.visual_studio_selection import initialize_selection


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
    def run_ide(self, root, *args, ide="visual-studio"):
        return subprocess.run([sys.executable, "-B", "-m", "almond_build.cli", "--workspace", str(root),
                               "ide", "generate", ide, *args],
                              capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})

    def test_solution_directory_root_with_trailing_slash(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            manifest = root / "almond.toml"
            manifest.write_text(MANIFEST, encoding="utf-8")
            (root / "main.cpp").touch()
            (root / "linux.cpp").touch()

            explicit = self.run_ide(root, "--solution-dir", "./", ide="rider")
            self.assertEqual(explicit.returncode, 0, explicit.stderr)
            solution = Path(json.loads(explicit.stdout)["solution"])
            self.assertEqual(solution.parent, root)
            original = solution.read_bytes()

            for directory in (".", "./"):
                with self.subTest(directory=directory):
                    manifest.write_text(MANIFEST + f'\n[ide]\nsolution_dir = "{directory}"\n', encoding="utf-8")
                    configured = self.run_ide(root, ide="rider")
                    self.assertEqual(configured.returncode, 0, configured.stderr)
                    self.assertEqual(Path(json.loads(configured.stdout)["solution"]), solution)
                    self.assertEqual(solution.read_bytes(), original)

    def test_all_unavailable_profiles_and_filtered_projects(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "almond.toml").write_text(MANIFEST, encoding="utf-8")
            (root / "main.cpp").touch()
            (root / "linux.cpp").touch()
            for backend in ("xmake", "bazel"):
                manifest = MANIFEST.replace('["xmake", "bazel"]', f'["{backend}"]')
                (root / "almond.toml").write_text(manifest, encoding="utf-8")
                result = self.run_ide(root, "--solution-dir", ".")
                self.assertEqual(result.returncode, 0, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["backend"], backend)
                self.assertEqual(report["default_profile"], "linux")
                self.assertEqual(set(report["profiles"]), {"linux", "arm64"})
                self.assertIn("linux/", report["profiles"]["linux"]["reason"])
                solution = Path(report["solution"])
                projects = read_projects(solution)
                self.assertEqual(set(projects), {"program", "linux-only"})
                original = solution.read_bytes()
                self.assertNotIn(b".Build.0", original)
                self.assertIn(b"Default - linux (unavailable)|x64", original)
                self.assertIn(b"Profile - arm64 (unavailable)|x64", original)
                program = projects["program"].project
                self.assertEqual(program.get("InitialTargets"), "AlmondCheckConfiguration")
                guard = program.find(f"{tag('Target')}[@Name='AlmondCheckConfiguration']")
                self.assertIn("'$(DesignTimeBuild)'!='true'", guard.get("Condition"))
                self.assertEqual(len(projects["program"].project.findall(f".//{tag('ProjectConfiguration')}")), 2)
                target = self.run_ide(root, "--targets", "linux-only", "linux-only", "--solution-dir", ".")
                self.assertEqual(target.returncode, 0, target.stderr)
                selected = Path(json.loads(target.stdout)["solution"])
                self.assertNotEqual(selected, solution)
                self.assertEqual(set(read_projects(selected)), {"linux-only"})
                failed = self.run_ide(root, "--targets", "missing")
                self.assertNotEqual(failed.returncode, 0)
                self.assertIn("missing", failed.stderr)
                self.assertEqual(solution.read_bytes(), original)
                self.assertFalse((root / "build/conan").exists())
                local_settings = projects["program"].path.with_suffix(".vcxproj.user")
                local_settings.write_text("user settings", encoding="utf-8")
                projects["program"].path.unlink()
                regenerated = self.run_ide(root, "--solution-dir", ".")
                self.assertEqual(regenerated.returncode, 0, regenerated.stderr)
                self.assertEqual(solution.read_bytes(), original)
                self.assertEqual(local_settings.read_text(encoding="utf-8"), "user settings")
                updated = manifest.replace('default_profile = "linux"', 'default_profile = "arm64"')
                updated += '\n[profiles.extra]\nplatform = "linux"\nmode = "release"\n'
                updated += '\n[targets.another]\nkind = "static"\nsources = ["main.cpp"]\n'
                (root / "almond.toml").write_text(updated, encoding="utf-8")
                with_profile = self.run_ide(root, "--solution-dir", ".")
                self.assertEqual(with_profile.returncode, 0, with_profile.stderr)
                self.assertEqual(Path(json.loads(with_profile.stdout)["solution"]), solution)
                self.assertEqual(read_projects(solution)["program"].guid, projects["program"].guid)
                self.assertIn(b"Profile - extra (unavailable)|x64", solution.read_bytes())
                self.assertEqual(local_settings.read_text(encoding="utf-8"), "user settings")
                solution.write_bytes(b"user-owned solution\r\n")
                refused = self.run_ide(root, "--solution-dir", ".")
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("user file already exists", refused.stderr)
                self.assertEqual(solution.read_bytes(), b"user-owned solution\r\n")

    def test_missing_toolchain_leaves_declared_profiles_visible(self):
        profiles = [IdeProfile("debug", {}, set()), IdeProfile("linux", {}, set(), "Linux is unavailable")]
        with patch("almond_build.project.ide_profiles.discover_profile_environment",
                   side_effect=SetupError("Missing compiler")):
            check_toolchain(None, profiles, offline=False)
        self.assertEqual([profile.unavailable for profile in profiles], ["Missing compiler", "Linux is unavailable"])

    def test_profile_label_changes_only_the_solution_configuration(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            manifest = root / "almond.toml"
            manifest.write_text(MANIFEST, encoding="utf-8")
            (root / "main.cpp").touch()
            (root / "linux.cpp").touch()
            generate(root)
            original_key = verify_generated(root)
            first = self.run_ide(root)
            self.assertEqual(first.returncode, 0, first.stderr)
            solution = Path(json.loads(first.stdout)["solution"])
            project = read_projects(solution)["program"].path
            original_project = project.read_bytes()
            named = MANIFEST.replace("[profiles.linux]", '[profiles.linux]\nide_name = "Linux (default)"')
            manifest.write_text(named, encoding="utf-8")
            self.assertEqual(verify_generated(root), original_key)
            self.assertEqual(generate(root, check=True)["changed"], [])
            second = self.run_ide(root)
            self.assertEqual(second.returncode, 0, second.stderr)
            report = json.loads(second.stdout)
            self.assertEqual(Path(report["solution"]), solution)
            self.assertEqual(report["profile"], "linux")
            self.assertEqual(report["default_profile"], "linux")
            self.assertEqual(report["profiles"]["linux"]["configuration"], "Linux (default) (unavailable)")
            self.assertEqual(report["profiles"]["arm64"]["configuration"], "Profile - arm64 (unavailable)")
            self.assertEqual(project.read_bytes(), original_project)
            self.assertIn(b"Linux (default) (unavailable)|x64.ActiveCfg = Default - linux (unavailable)|x64",
                          solution.read_bytes())
            manifest.write_text(named.replace('mode = "debug"', 'mode = "release"', 1), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Stale generated project: almond.toml"):
                verify_generated(root)

    def test_profile_labels_are_validated_before_export(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "main.cpp").touch()
            (root / "linux.cpp").touch()
            for name in ("", " Release", "Release|x64", "profile - ARM64"):
                manifest = MANIFEST.replace("[profiles.linux]", f'[profiles.linux]\nide_name = "{name}"')
                (root / "almond.toml").write_text(manifest, encoding="utf-8")
                result = self.run_ide(root)
                self.assertNotEqual(result.returncode, 0)
                self.assertRegex(result.stderr, "profiles.linux.ide_name|shared by profiles")
            self.assertFalse((root / "build/rider").exists())
        profiles = [IdeProfile("linux", {}, set(), "Unavailable", display_name="Custom"),
                    IdeProfile("windows", {}, set(), display_name="custom (unavailable)")]
        with self.assertRaisesRegex(SetupError, "shared by profiles 'linux' and 'windows'"):
            check_labels(profiles)

    @unittest.skipUnless(os.name == "nt", "Visual Studio options use Windows structured storage")
    def test_visual_studio_initializes_but_preserves_user_selection(self):
        with tempfile.TemporaryDirectory() as work, patch(
                "almond_build.project.visual_studio_selection._product_major", return_value=18):
            solution = Path(work) / "fixture.sln"
            initialize_selection(solution, Path("devenv.exe"), "Release (default)")
            options = solution.parent / ".vs/fixture/v18/.suo"
            original = options.read_bytes()
            self.assertIn("Release (default)|x64".encode("utf-16-le"), original)
            initialize_selection(solution, Path("devenv.exe"), "Another configuration")
            self.assertEqual(options.read_bytes(), original)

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

    def test_removed_ide_flags_do_not_match_as_abbreviations(self):
        with tempfile.TemporaryDirectory() as work:
            for flag in ("--target=program", "--target", "--profile=debug", "--backend=xmake"):
                result = self.run_ide(Path(work), flag)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("unrecognized arguments", result.stderr)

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

    @unittest.skipUnless(os.name == "nt", "MSBuild design-time regression test requires Windows")
    def test_disabled_project_allows_design_time_build(self):
        try:
            installation, _ = visual_studio_installation(None)
        except SetupError as error:
            self.skipTest(str(error))
        msbuild = installation / "MSBuild/Current/Bin/amd64/MSBuild.exe"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "almond.toml").write_text(MANIFEST, encoding="utf-8")
            (root / "main.cpp").touch()
            (root / "linux.cpp").touch()
            generated = self.run_ide(root, "--targets", "program")
            self.assertEqual(generated.returncode, 0, generated.stderr)
            report = json.loads(generated.stdout)
            project = read_projects(Path(report["solution"]))["program"].path
            configuration = report["profiles"]["linux"]["configuration"]
            # Use MSBuild's actual initial-target evaluation without requiring a Windows SDK.
            vc_targets = root / "vc-targets"
            vc_targets.mkdir()
            for name in ("Microsoft.Cpp.Default.props", "Microsoft.Cpp.props"):
                (vc_targets / name).write_text("<Project/>", encoding="utf-8")
            (vc_targets / "Microsoft.Cpp.targets").write_text(
                '<Project><Target Name="GetClCommandLines"/><Target Name="Build"/><Target Name="Clean"/>'
                '<Target Name="Rebuild"/></Project>', encoding="utf-8",
            )
            arguments = [msbuild, project, "/nologo", f"/p:Configuration={configuration}", "/p:Platform=x64",
                         f"/p:VCTargetsPath={vc_targets}", "/v:m"]
            design = subprocess.run([*arguments, "/p:DesignTimeBuild=true", "/t:GetClCommandLines"],
                                    capture_output=True, timeout=60)
            self.assertEqual(design.returncode, 0, design.stdout + design.stderr)
            for operation in ("Build", "Clean", "Rebuild"):
                with self.subTest(operation=operation):
                    result = subprocess.run([*arguments, f"/t:{operation}"], capture_output=True, timeout=60)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(b"No IDE toolchain for linux/x86_64", result.stdout + result.stderr)
