import ast
import builtins
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sims4foundry_cli import apex
from sims4foundry_cli.errors import FoundryError

SCRIPT = (b"\xef\xbb\xbf"
          b"raise RuntimeError('synthetic source must never execute')\r\n"
          b"game.add_argument('operation', choices=['launch', 'exit'])\r\n"
          b"cas.add_argument('operation', choices=('enter', 'accept'))\r\n")
PROFILE = b"synthetic profile source only\n"


class ApexSourceInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        tools = self.root / "tools"
        tools.mkdir()
        self.script = tools / "apex_cli.py"
        self.profile = tools / "reusable_profile.py"
        self.script.write_bytes(SCRIPT)
        self.profile.write_bytes(PROFILE)

    def test_exact_utf8_bom_crlf_inventory_and_hashes_without_execution(self):
        result = apex.inspect_source(self.root)
        self.assertTrue(result["ok"])
        self.assertFalse(result["source_executed"])
        self.assertFalse(result["game_contacted"])
        self.assertFalse(result["no_apex_equivalence"])
        self.assertEqual(result["cli_sha256"], hashlib.sha256(SCRIPT).hexdigest())
        self.assertEqual(result["profile_sha256"], hashlib.sha256(PROFILE).hexdigest())
        self.assertEqual(result["declared_apex_operations"],
                         {"game": ["launch", "exit"], "cas": ["enter", "accept"]})
        self.assertEqual(self.script.read_bytes(), SCRIPT)
        self.assertEqual(self.profile.read_bytes(), PROFILE)

    def test_replacement_after_ast_parse_cannot_inherit_parsed_metadata(self):
        real_parse = ast.parse
        replacement = self.script.with_name("replacement.py")
        revised = b"game.add_argument('operation', choices=['different'])\n"
        replacement.write_bytes(revised)

        def replace_after_parse(text):
            result = real_parse(text)
            replacement.replace(self.script)
            return result

        with patch.object(apex.ast, "parse", side_effect=replace_after_parse):
            with self.assertRaises(FoundryError) as failure:
                apex.inspect_source(self.root)
        self.assertEqual(failure.exception.code, "apex_source_changed")
        self.assertEqual(self.script.read_bytes(), revised)

    def test_profile_growth_after_source_capture_is_refused(self):
        real_parse = ast.parse

        def grow_after_parse(text):
            result = real_parse(text)
            with self.profile.open("ab") as writer:
                writer.write(b"#" * (1024 * 1024))
            return result

        with patch.object(apex.ast, "parse", side_effect=grow_after_parse):
            with self.assertRaises(FoundryError) as failure:
                apex.inspect_source(self.root)
        self.assertEqual(failure.exception.code, "apex_source_changed")
        self.assertGreater(self.profile.stat().st_size, 1024 * 1024)

    def test_growth_during_read_is_bounded_and_refused(self):
        raw_open = builtins.open
        requests = []
        script = self.script

        class GrowingStream:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                self.stream.__enter__()
                return self

            def __exit__(self, *args):
                return self.stream.__exit__(*args)

            def fileno(self):
                return self.stream.fileno()

            def read(self, size):
                requests.append(size)
                with raw_open(script, "ab") as writer:
                    writer.write(b"#" * (1024 * 1024))
                return self.stream.read(size)

        def growing_open(path, mode, *, opener):
            stream = raw_open(path, mode, opener=opener)
            return GrowingStream(stream) if path == script else stream

        with patch.object(apex, "open", side_effect=growing_open, create=True):
            with self.assertRaises(FoundryError) as failure:
                apex.inspect_source(self.root)
        self.assertEqual(failure.exception.code, "source_bound")
        self.assertEqual(requests, [1024 * 1024 + 1])

    def test_profile_bound_accepts_exact_limit_and_refuses_larger(self):
        raw = b"x" * (1024 * 1024)
        self.profile.write_bytes(raw)
        result = apex.inspect_source(self.root)
        self.assertEqual(result["profile_sha256"], hashlib.sha256(raw).hexdigest())
        self.profile.write_bytes(raw + b"x")
        with self.assertRaises(FoundryError) as failure:
            apex.inspect_source(self.root)
        self.assertEqual(failure.exception.code, "source_bound")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX named-pipe fixture")
    def test_nonregular_source_is_refused_before_open(self):
        self.script.unlink()
        os.mkfifo(self.script)
        with patch.object(apex, "open", side_effect=AssertionError("must not open FIFO"), create=True):
            with self.assertRaises(FoundryError) as failure:
                apex.inspect_source(self.root)
        self.assertEqual(failure.exception.code, "apex_source_invalid")


if __name__ == "__main__":
    unittest.main()
