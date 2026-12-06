"""Verify tool configuration independently of the installed toolchain."""

import argparse
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from almond_build.commands import cli_quality
from almond_build.project.project_config import Project
from almond_build.project.tool_settings import ToolSettings, xmake_flags


NATIVE = """[project]
name = "settings-test"
backend = "xmake"

[profiles.debug]
mode = "debug"
"""


class ToolSettingsTest(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(work).resolve()

    def write_project(self, suffix=""):
        (self.root / "almond.toml").write_text(NATIVE + suffix, encoding="utf-8")

    def write_local(self, source):
        (self.root / "almond.local.toml").write_text(source, encoding="utf-8")

    def test_explicit_config_precedes_project_and_fallback(self):
        parser = argparse.ArgumentParser()
        cli_quality.register(parser.add_subparsers())
        explicit = parser.parse_args(["quality", "docs", "--config", "explicit.doxy"]).config
        self.write_project('\n[quality]\ndoxygen_config = "configs/project.doxy"\n')
        settings = Project.load(self.root).tools
        field = "quality.doxygen_config"
        fallback = self.root / "Doxyfile"
        self.assertEqual(settings.select(field, explicit=explicit, fallback=fallback), Path("explicit.doxy"))
        self.assertEqual(settings.select(field, fallback=fallback), self.root / "configs/project.doxy")
        self.write_project()
        self.assertEqual(Project.load(self.root).tools.select(field, fallback=fallback), fallback)

    def test_project_output_path_precedes_existing_environment_fallback(self):
        field = "bazel.output_root"
        with patch.dict(os.environ, {"ALMOND_BAZEL_OUTPUT_ROOT": "environment"}):
            fallback = Path(os.environ["ALMOND_BAZEL_OUTPUT_ROOT"])
            self.write_project('\n[bazel]\noutput_root = "project-output"\n')
            self.assertEqual(Project.load(self.root).tools.select(field, fallback=fallback),
                             self.root / "project-output")
            self.write_project()
            self.assertEqual(Project.load(self.root).tools.select(field, fallback=fallback), fallback)

    def test_checked_types_and_field_names(self):
        for document, field in (
            ({"xmake": {"jobs": True}}, "xmake.jobs"),
            ({"xmake": {"link_jobs": 0}}, "xmake.link_jobs"),
            ({"xmake": {"cache": {"enabled": "true"}}}, "xmake.cache.enabled"),
            ({"bazel": {"output_root": ["."]}}, "bazel.output_root"),
            ({"conan": {"default_remote": ""}}, "conan.default_remote"),
            ({"tools": {"unknown": {"path": "tool.exe"}}}, "tools.unknown"),
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError) as failure:
                    ToolSettings.from_document(self.root, document)
                self.assertIn(f"almond.toml: {field}:", str(failure.exception))

    def test_absence_and_explicit_false(self):
        settings = ToolSettings.from_document(self.root, {"xmake": {"cache": {"enabled": False}}})
        self.assertFalse(settings.select("xmake.cache.enabled", fallback=True))
        self.assertIsNone(settings.select("xmake.jobs"))

    def test_xmake_leaves_unspecified_cache_policy_to_the_tool(self):
        self.assertEqual(xmake_flags(ToolSettings(), "f"), [])
        configured = ToolSettings.from_document(self.root, {"xmake": {"cache": {"enabled": True}}})
        self.assertEqual(xmake_flags(configured, "f", cache_enabled=False), ["--ccache=n"])
        self.assertEqual(xmake_flags(configured, "clean"), [])

    def test_local_precedence_and_path_base(self):
        absolute = (self.root.parent / "tool cache").as_posix()
        self.write_project(f'\n[bazel]\noutput_root = "{absolute}"\nrepository_cache = "project/repos"\n')
        self.write_local(f'[bazel]\noutput_root = "relative/local"\nrepository_cache = "{absolute}"\n')
        child = self.root / "src"
        child.mkdir()
        settings = Project.load(child).tools
        self.assertEqual(settings.select("bazel.output_root", fallback=Path("environment")),
                         self.root / "relative/local")
        self.assertEqual(settings.select("bazel.repository_cache"), Path(absolute))
        self.assertEqual(settings.select("bazel.output_root", explicit=Path("override")), Path("override"))
        self.assertEqual(settings.sources["bazel.repository_cache"], "almond.local.toml")
        self.write_local("")
        settings = Project.load(child).tools
        self.assertEqual(settings.select("bazel.output_root"), Path(absolute))
        self.assertEqual(settings.select("bazel.repository_cache"), self.root / "project/repos")

    def test_rejects_build_fields_in_local_config(self):
        self.write_project()
        for text, key in (
            ("[profiles.release]", "profiles"),
            ("[bazel.modules]", "bazel.modules"),
            ("[xmake.extensions.codegen]", "xmake.extensions"),
            ("[conan]\ndefault_remote = false", "conan.default_remote"),
        ):
            with self.subTest(key=key):
                self.write_local(text)
                with self.assertRaises(ValueError) as failure:
                    Project.load(self.root)
                self.assertIn(f"almond.local.toml: {key}:", str(failure.exception))
