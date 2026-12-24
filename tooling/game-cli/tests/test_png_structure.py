"""Tiny CRC-valid fixtures, not real-game capture acceptance."""
from pathlib import Path
import hashlib
import os
import struct
import subprocess
import sys
import textwrap
import tempfile
import unittest
import zlib
from unittest.mock import patch
from types import SimpleNamespace
from sims4foundry_cli.errors import FoundryError
from sims4foundry_cli.png import inspect_png, inspect_png_evidence


def chunk(kind, payload=b''):
    return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)


class PngStructureTests(unittest.TestCase):
    def image(self, middle, color=6):
        return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, color, 0, 0, 0))
                + middle + chunk(b'IEND'))

    def inspect(self, raw):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'capture.png'
            path.write_bytes(raw)
            try:
                return inspect_png(path)
            finally:
                self.assertEqual(path.read_bytes(), raw)

    def test_reject_nonconsecutive_idat_with_valid_crc_and_pixels(self):
        data = zlib.compress(b'\0\xff\0\xff\xff')
        raw = self.image(chunk(b'IDAT', data[:4]) + chunk(b'tEXt', b'key\0value') + chunk(b'IDAT', data[4:]))
        with self.assertRaises(FoundryError):
            self.inspect(raw)

    def test_reject_invalid_palette_structure(self):
        data = chunk(b'IDAT', zlib.compress(b'\0\xff\0\xff\xff'))
        palette = chunk(b'PLTE', b'\0\0\0')
        cases = [palette + palette + data, data + palette,
                 chunk(b'PLTE') + data, chunk(b'PLTE', b'xx') + data,
                 chunk(b'PLTE', b'\0' * 771) + data]
        for middle in cases:
            with self.subTest(size=len(middle)), self.assertRaises(FoundryError):
                self.inspect(self.image(middle))

    def test_reject_palette_for_grayscale(self):
        for color, pixels in [(0, b'\0\xff'), (4, b'\0\xff\xff')]:
            with self.subTest(color=color), self.assertRaises(FoundryError):
                self.inspect(self.image(chunk(b'PLTE', b'\0\0\0') + chunk(b'IDAT', zlib.compress(pixels)), color))

    def test_accept_consecutive_idat_and_optional_truecolor_palette(self):
        data = zlib.compress(b'\0\xff\0\xff\xff')
        middle = (chunk(b'PLTE', b'\0\0\0') + chunk(b'IDAT', data[:4]) + chunk(b'IDAT')
                  + chunk(b'IDAT', data[4:]) + chunk(b'tEXt', b'key\0value'))
        self.assertEqual(self.inspect(self.image(middle)), (1, 1))

    def test_reject_nonletter_chunk_types_even_with_valid_crc(self):
        data = chunk(b'IDAT', zlib.compress(b'\0\xff\0\xff\xff'))
        for kind in (b't0Xt', b'tEX\0', b'\xffEXt', b't_Xt', b'1EXt'):
            with self.subTest(kind=kind), self.assertRaises(FoundryError):
                self.inspect(self.image(chunk(kind) + data))

    def test_accept_unknown_ancillary_ascii_letters(self):
        data = chunk(b'IDAT', zlib.compress(b'\0\xff\0\xff\xff'))
        self.assertEqual(self.inspect(self.image(chunk(b'vpAg', b'opaque') + data)), (1, 1))

    def test_selected_capture_rejects_substituted_regular_descriptor(self):
        raw = self.image(chunk(b'IDAT', zlib.compress(b'\0\xff\0\xff\xff')))
        with tempfile.TemporaryDirectory() as directory:
            chosen = Path(directory) / 'selected.png'
            stable = Path(directory) / 'stable.png'
            chosen.write_bytes(raw)
            stable.write_bytes(raw)
            # Same size, timestamps need not be unique: the opened file identity
            # must agree even when both files contain valid identical PNG bytes.
            with stable.open('rb') as substituted:
                with patch('builtins.open', return_value=substituted), patch('io.open', return_value=substituted):
                    with self.assertRaises(FoundryError) as denied:
                        inspect_png_evidence(chosen)
                self.assertEqual(denied.exception.code, 'capture_changed')
            self.assertEqual(chosen.read_bytes(), raw)
            self.assertEqual(inspect_png_evidence(stable)['sha256'], hashlib.sha256(raw).hexdigest())

    @unittest.skipUnless(hasattr(os, 'mkfifo') and hasattr(os, 'O_NONBLOCK'), 'POSIX FIFO required')
    def test_capture_replaced_by_fifo_is_refused_without_waiting(self):
        # A fresh child process makes the old blocking read a bounded test
        # failure. No actual game, capture helper, or desktop access.
        script = textwrap.dedent("""
            import hashlib, os, struct, tempfile, zlib
            from pathlib import Path
            from unittest.mock import patch
            from sims4foundry_cli.errors import FoundryError
            from sims4foundry_cli.png import inspect_png_evidence
            def chunk(kind, payload=b''):
                return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)
            raw = (b'\\x89PNG\\r\\n\\x1a\\n'
                   + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
                   + chunk(b'IDAT', zlib.compress(b'\\0\\xff\\0\\xff\\xff'))
                   + chunk(b'IEND'))
            with tempfile.TemporaryDirectory() as directory:
                chosen = Path(directory) / 'selected.png'
                stable = Path(directory) / 'stable.png'
                for path in (chosen, stable):
                    path.write_bytes(raw)
                real_open = open
                def substitute(path, *args, **kwargs):
                    if Path(path) == chosen:
                        chosen.unlink()
                        os.mkfifo(chosen)
                    return real_open(path, *args, **kwargs)
                with patch('builtins.open', side_effect=substitute), patch('io.open', side_effect=substitute):
                    try:
                        inspect_png_evidence(chosen)
                    except FoundryError as error:
                        assert error.code == 'capture_changed', error
                    else:
                        raise AssertionError('substituted FIFO accepted')
                assert stable.read_bytes() == raw
                assert inspect_png_evidence(stable)['sha256'] == hashlib.sha256(raw).hexdigest()
        """)
        result = subprocess.run([sys.executable, '-c', script], capture_output=True,
                                text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_descriptor_version_change_during_read_is_not_evidence(self):
        raw = self.image(chunk(b'IDAT', zlib.compress(b'\0\xff\0\xff\xff')))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'frame.png'
            path.write_bytes(raw)
            original_fstat = os.fstat
            reads = 0
            def changed(fd):
                nonlocal reads
                reads += 1
                observed = original_fstat(fd)
                if reads == 2:
                    attrs = {field: getattr(observed, field) for field in (
                        'st_mode', 'st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')}
                    attrs['st_ctime_ns'] += 1
                    attrs['st_file_attributes'] = getattr(observed, 'st_file_attributes', 0)
                    return SimpleNamespace(**attrs)
                return observed
            with patch('sims4foundry_cli.png.os.fstat', side_effect=changed):
                with self.assertRaises(FoundryError) as denied:
                    inspect_png_evidence(path)
                self.assertEqual(denied.exception.code, 'capture_changed')
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(inspect_png_evidence(path)['sha256'], hashlib.sha256(raw).hexdigest())
