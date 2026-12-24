"""Selected regular JSON/hash input must not switch to another file or pipe."""
import builtins
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sims4foundry_cli import io
from sims4foundry_cli.errors import FoundryError


class SelectedRegularInputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cases = ((io.read_json, "invalid_json_file"), (io.sha256, "invalid_hash_file"))

    def test_regular_replacement_after_selection_is_refused(self):
        raw_open = builtins.open
        for function, code in self.cases:
            with self.subTest(function=function.__name__):
                selected = self.root / (function.__name__ + ".json")
                replacement = self.root / (function.__name__ + "-replacement.json")
                selected.write_bytes(b'{"selected":true}')
                revised = b'{"replacement":true}'
                replacement.write_bytes(revised)

                def replace_before_open(path, mode, *, opener):
                    self.assertEqual(path, selected)
                    replacement.replace(path)
                    return raw_open(path, mode, opener=opener)

                with patch.object(io, "open", side_effect=replace_before_open, create=True):
                    with self.assertRaises(FoundryError) as error:
                        function(selected)
                self.assertEqual(error.exception.code, code)
                self.assertEqual(selected.read_bytes(), revised)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX named-pipe fixture")
    def test_fifo_substitution_opens_nonblocking_and_refuses_descriptor(self):
        raw_open = builtins.open
        raw_os_open = os.open
        for function, code in self.cases:
            with self.subTest(function=function.__name__):
                selected = self.root / (function.__name__ + "-fifo.json")
                selected.write_bytes(b'{"selected":true}')
                flags_seen = []

                def replace_before_open(path, mode, *, opener):
                    path.unlink()
                    os.mkfifo(path)
                    return raw_open(path, mode, opener=opener)

                def guarded_os_open(path, flags):
                    flags_seen.append(flags)
                    # Fail before entering a potentially blocking FIFO open if
                    # the required flag is ever accidentally removed.
                    self.assertTrue(flags & os.O_NONBLOCK)
                    if hasattr(os, "O_NOFOLLOW"):
                        self.assertTrue(flags & os.O_NOFOLLOW)
                    return raw_os_open(path, flags)

                with patch.object(io, "open", side_effect=replace_before_open, create=True), \
                        patch.object(io.os, "open", side_effect=guarded_os_open):
                    with self.assertRaises(FoundryError) as error:
                        function(selected)
                self.assertEqual(error.exception.code, code)
                self.assertEqual(len(flags_seen), 1)

    @unittest.skipUnless(os.name != "nt" and hasattr(os, "O_NOFOLLOW"), "POSIX symlink fixture")
    def test_symlink_substitution_never_reads_target(self):
        raw_open = builtins.open
        target = self.root / "target.json"
        data = b'{"target":true}'
        target.write_bytes(data)
        for function, code in self.cases:
            with self.subTest(function=function.__name__):
                selected = self.root / (function.__name__ + "-link.json")
                selected.write_bytes(b'{"selected":true}')

                def replace_before_open(path, mode, *, opener):
                    path.unlink()
                    path.symlink_to(target)
                    return raw_open(path, mode, opener=opener)

                with patch.object(io, "open", side_effect=replace_before_open, create=True):
                    with self.assertRaises(FoundryError) as error:
                        function(selected)
                self.assertEqual(error.exception.code, code)
                self.assertTrue(selected.is_symlink())
                self.assertEqual(target.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
