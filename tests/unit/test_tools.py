
import hashlib
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from almond_build.integrations import tools


class ToolSelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.content = b"approved executable fixture"
        self.entry = {"version": "3.1.2", "sha256": hashlib.sha256(self.content).hexdigest()}

    def test_wrong_path_version_diagnosed_and_pinned_cache_selected(self):
        wrong = self.root / "PATH" / "xmake.exe"
        wrong.parent.mkdir()
        wrong.write_bytes(b"another installation")
        cached = tools.cached_tool(self.root / "cache", "xmake", self.entry)
        cached.parent.mkdir(parents=True)
        cached.write_bytes(self.content)

        with patch.object(tools.shutil, "which", return_value=str(wrong)), \
             patch.object(tools, "run_tool", return_value="xmake v3.0.0, a build utility"):
            row = tools.resolve_tool("xmake", self.entry, self.root / "cache")
        self.assertEqual(row["source"], "cache")
        self.assertEqual(row["version"], "3.1.2")
        self.assertEqual(row["path"], str(cached))
        self.assertIn("found xmake 3.0.0, expected 3.1.2", row["diagnostics"][0])

    def test_resolves_pinned_bazel_launchers_without_invoking_them(self):
        for name in ("bazelisk", "bazel"):
            path = self.root / f"{name}.exe"
            path.write_bytes(self.content)
            with patch.object(tools, "run_tool", side_effect=AssertionError("Executing launcher")):
                row = tools.resolve_tool(name, self.entry, self.root, path)
            self.assertEqual(row["version"], self.entry["version"])
            self.assertEqual(row["source"], "explicit")

    def test_does_not_fall_back_from_unavailable_explicit_path(self):
        with patch.object(tools.shutil, "which", side_effect=AssertionError("Searching PATH")):
            row = tools.resolve_tool("xmake", self.entry, self.root, self.root / "not-there.exe")
        self.assertIsNone(row["path"])
        self.assertIn("Executable not found", row["diagnostics"][0])

    def test_corrupt_update_keeps_verified_binary_and_reuses_cache(self):
        cache = self.root / "cache"
        old = {**self.entry, "url": "https://example.invalid/old.exe"}
        new = {**old, "version": "3.1.3", "url": "https://example.invalid/new.exe"}
        with patch.object(tools.shutil, "which", return_value=None), \
             patch.object(tools, "urlopen", side_effect=[
                 io.BytesIO(self.content), io.BytesIO(b"corrupted official-download fixture"),
             ]) as download:
            first = tools.prepare_tools({"xmake": old}, cache, {}, offline=False)["xmake"]
            self.assertEqual(first["source"], "cache")
            previous = Path(first["path"])
            timestamp = previous.stat().st_mtime_ns
            second = tools.prepare_tools({"xmake": old}, cache, {}, offline=False)["xmake"]
            self.assertEqual(second, first)
            self.assertEqual(previous.stat().st_mtime_ns, timestamp)
            failed = tools.prepare_tools({"xmake": new}, cache, {}, offline=False)["xmake"]
        self.assertIsNone(failed["path"])
        self.assertIn("failed SHA-256", failed["diagnostics"][-1])
        self.assertEqual(previous.read_bytes(), self.content)
        self.assertFalse(tools.cached_tool(cache, "xmake", new).exists())
        self.assertEqual(download.call_count, 2)

    def test_does_not_reuse_damaged_cached_executable_offline(self):
        cache = self.root / "cache"
        entry = {**self.entry, "url": "https://example.invalid/tool.exe"}
        executable = tools.cached_tool(cache, "xmake", entry)
        executable.parent.mkdir(parents=True)
        executable.write_bytes(self.content)
        with patch.object(tools.shutil, "which", return_value=None), \
             patch.object(tools, "urlopen", side_effect=AssertionError("Opening network connection")):
            ready = tools.prepare_tools({"xmake": entry}, cache, {}, offline=True)["xmake"]
            self.assertEqual(ready["source"], "cache")
            executable.write_bytes(b"modified cached executable")
            missing = tools.prepare_tools({"xmake": entry}, cache, {}, offline=True)["xmake"]
        self.assertIsNone(missing["path"])
        self.assertIn("SHA-256 mismatch", missing["diagnostics"][0])
        self.assertIn("Offline: cache does not contain xmake 3.1.2.", missing["diagnostics"])

    def test_verifies_all_files_in_a_managed_bundle(self):
        runtime = b"approved adjacent DLL"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("doxygen.exe", self.content)
            archive.writestr("libclang.dll", runtime)
        entry = {
            "version": "1.18.0",
            "url": "https://example.invalid/doxygen.zip",
            "sha256": hashlib.sha256(buffer.getvalue()).hexdigest(),
            "archive_member": "doxygen.exe",
            "executable_sha256": self.entry["sha256"],
            "companion_files": {"libclang.dll": hashlib.sha256(runtime).hexdigest()},
        }
        cache = self.root / "bundle"
        buffer.seek(0)
        with patch.object(tools.shutil, "which", return_value=None), \
             patch.object(tools, "urlopen", return_value=buffer):
            prepared = tools.prepare_tools({"doxygen": entry}, cache, {}, offline=False)["doxygen"]
            self.assertEqual(prepared["source"], "cache")
            dll = Path(prepared["path"]).with_name("libclang.dll")
            self.assertEqual(dll.read_bytes(), runtime)
            dll.write_bytes(b"stale DLL")
            self.assertIsNone(tools.resolve_tool("doxygen", entry, cache)["path"])

    def test_bazel_is_prepared_by_bazelisk_and_reused_offline(self):
        cache = self.root / "cache"
        launcher = self.root / "bazelisk.exe"
        launcher.write_bytes(self.content)
        launcher_path = str(launcher.resolve())
        entry = {**self.entry, "url": "https://example.invalid/bazel.exe"}
        home = self.root / "bazelisk-home"

        def fake_bazelisk(arguments, *, environment, timeout):
            self.assertEqual(arguments, [launcher_path, "--version"])
            self.assertEqual(environment["USE_BAZEL_VERSION"], entry["version"])
            self.assertEqual(environment["BAZELISK_VERIFY_SHA256"], entry["sha256"])
            for destination, content in (
                (tools.cached_tool(cache, "bazel", entry), self.content),
                (tools.bazelisk_mapping(cache, entry), entry["sha256"].encode("ascii")),
            ):
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)

        with patch.dict(tools.os.environ, {"BAZELISK_HOME_WINDOWS": str(home)}), \
             patch.object(tools.shutil, "which", return_value=None), \
             patch.object(tools, "urlopen", side_effect=AssertionError("Parallel Bazel downloader")), \
             patch.object(tools, "run_tool", side_effect=fake_bazelisk) as launch:
            entries = {"bazel": entry, "bazelisk": entry}
            overrides = {"bazelisk": launcher}
            online = tools.prepare_tools(entries, cache, overrides, offline=False)
            offline = tools.prepare_tools(entries, cache, overrides, offline=True)
        self.assertEqual(online["bazel"]["source"], "Bazelisk cache")
        self.assertEqual(offline["bazel"], online["bazel"])
        command = tools.bazel_command(offline, cache, entry)
        self.assertEqual(command["kind"], "bazelisk")
        self.assertEqual(command["path"], launcher_path)
        launch.assert_called_once()

    def test_installed_bazel_runs_directly_without_preparing_bazelisk(self):
        cache = self.root / "empty-cache"
        executable = self.root / "bazel.exe"
        executable.write_bytes(self.content)
        entry = {**self.entry, "url": "https://example.invalid/bazel.exe"}
        entries = {"bazel": entry, "bazelisk": {**entry, "sha256": "0" * 64}}
        with patch.object(tools.shutil, "which", return_value=str(executable)) as locate, \
             patch.object(tools, "download_tool", side_effect=AssertionError("Downloading launcher")), \
             patch.object(tools, "prepare_bazel", side_effect=AssertionError("Downloading Bazel")):
            for offline in (False, True):
                selected = tools.prepare_tools(entries, cache, {}, offline=offline)
                self.assertEqual(tools.bazel_command(selected, cache, entry), {
                    "kind": "bazel", "path": str(executable.resolve()), "environment": {},
                })
                self.assertEqual(selected["bazel"]["source"], "PATH")
                self.assertNotIn("bazelisk", selected)
        self.assertEqual([call.args for call in locate.call_args_list], [("bazel",), ("bazel",)])
        self.assertFalse(cache.exists())

    def test_recognizes_bazelisk_installed_under_bazel_name(self):
        executable = self.root / "bazel.exe"
        executable.write_bytes(self.content)
        entries = {"bazel": {**self.entry, "sha256": "0" * 64}, "bazelisk": self.entry}
        with patch.object(tools.shutil, "which",
                          side_effect=lambda name: str(executable) if name == "bazel" else None), \
             patch.object(tools, "run_tool", side_effect=AssertionError("Running a discovery candidate")):
            selected = tools.discover_tools(entries, self.root / "cache", {})
        self.assertEqual(selected["bazelisk"]["path"], str(executable.resolve()))
        self.assertIsNone(selected["bazel"]["path"])
