"""Keep every public command's help available without native tools."""

import argparse
import contextlib
import io
import os
import tempfile
import unittest
from unittest.mock import patch

from almond_build import cli


class ParserCaptured(Exception):
    pass


def capture_parser(parser, *args, **kwargs):
    raise ParserCaptured(parser)


def command_tree(parser, path=()):
    yield path, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from command_tree(child, (*path, name))
        elif action.help != argparse.SUPPRESS and not action.help:
            raise AssertionError(f"Missing help for {parser.prog}: {action.dest}")


class HelpTests(unittest.TestCase):
    def test_every_public_help_page_runs_outside_a_project(self):
        with patch.object(argparse.ArgumentParser, "parse_args", capture_parser):
            with self.assertRaises(ParserCaptured) as captured:
                cli.main([])
        tree = list(command_tree(captured.exception.args[0]))
        original_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                for path, parser in tree:
                    with self.subTest(command=path):
                        self.assertTrue(parser.description)
                        output, error = io.StringIO(), io.StringIO()
                        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                            with self.assertRaises(SystemExit) as result:
                                cli.main([*path, "--help"])
                        self.assertEqual(result.exception.code, 0)
                        self.assertEqual(error.getvalue(), "")
                        self.assertTrue(output.getvalue().startswith("usage: almond"))
                self.assertEqual(os.listdir(directory), [])
            finally:
                os.chdir(original_directory)
