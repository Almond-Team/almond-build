import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from almond_build.integrations.spirv import slang_dependencies
from almond_build.integrations.windows import SetupError


class SlangDependencyTests(unittest.TestCase):
    def test_reads_escaped_make_paths_and_continuations(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            source = root / "shader sources" / "compute.slang"
            module = root / "shader sources" / "workload_math.slang"
            depfile = root / "output.d"

            def escaped(path):
                return str(path).replace("\\", r"\\").replace(":", r"\:").replace(" ", r"\ ")

            depfile.write_text(f"{escaped(root / 'output.spv')}: {escaped(source)} "
                               + "\\\n  " + escaped(module) + "\n", encoding="utf-8")
            self.assertEqual(slang_dependencies(depfile, root), {source, module})

    def test_rejects_a_depfile_without_prerequisites(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            depfile = root / "output.d"
            depfile.write_text("output.spv: \n", encoding="utf-8")
            with self.assertRaisesRegex(SetupError, "dependency output is incomplete"):
                slang_dependencies(depfile, root)
