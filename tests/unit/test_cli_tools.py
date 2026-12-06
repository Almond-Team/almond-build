"""Verify that native Bazel arguments keep their order and use the selected metadata."""

import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch

from almond_build.commands import cli_tools
from almond_build.project.tool_settings import ToolSettings


class BazelToolRunTest(unittest.TestCase):
    def test_build_uses_backend_metadata_and_preserves_native_arguments(self):
        root = Path("workspace")
        metadata = root / "metadata"
        arguments = ["--bazelrc", "run", "--batch", "build", "--define=A=B", "//:probe", "--jobs=2"]
        args = Namespace(action="run", name="bazel", arguments=["--", *arguments],
                         workspace=root, profile="release", offline=True)
        for managed, variable, file in (
            (True, "ALMOND_MANAGED_SELECTION", "almond-managed.json"),
            (False, "ALMOND_BAZEL_PACKAGES", "almond-bazel-packages.json"),
        ):
            with self.subTest(managed=managed):
                initial = Mock(root=root, backend="xmake" if managed else "bazel",
                               manifest={"schema": 2} if managed else None, tools=ToolSettings())
                project = Mock(root=root, backend="bazel", manifest=initial.manifest, tools=initial.tools) if managed else initial
                initial.for_backend.return_value = project
                environment = {"ALMOND_MANAGED_SELECTION": "old", "ALMOND_BAZEL_PACKAGES": "old"}
                with (
                    patch.object(cli_tools.Project, "load", return_value=initial),
                    patch.object(cli_tools, "bazel_invocation", return_value=(
                        ["bazel", "--output_user_root=prepared"], ["--repo_contents_cache="], environment,
                    )),
                    patch.object(cli_tools, "dependency_metadata", return_value=metadata) as dependency,
                    patch.object(cli_tools, "native_call", return_value=0) as call,
                ):
                    self.assertEqual(cli_tools.tool_command(args), 0)
                if managed:
                    initial.for_backend.assert_called_once_with("bazel")
                project.prepare.assert_called_once_with("release")
                dependency.assert_called_once_with(project, project.prepare.return_value)
                call.assert_called_once_with(
                    ["bazel", "--output_user_root=prepared", *arguments[:4], "--lockfile_mode=error",
                     "--repo_contents_cache=", *arguments[4:]],
                    root, {variable: str(metadata / file)},
                )
