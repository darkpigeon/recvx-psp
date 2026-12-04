"""Checks for data_builder.py using synthetic disc images (no game data needed).

Runs against the source checkout, or against a packaged copy when
DATA_BUILDER_DIR points at its app folder (the Windows bundle).
"""
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

APP = Path(os.environ.get('DATA_BUILDER_DIR', Path(__file__).resolve().parents[1])).resolve()
sys.path.insert(0, str(APP))
import data_builder as db  # noqa: E402

SECTOR = 2048


def record(name, lba, size, flags=0):
    ident = name if isinstance(name, bytes) else (name + ';1').encode()
    length = 33 + len(ident)
    length += length % 2
    body = struct.pack('<BB', length, 0) + struct.pack('<I', lba) + struct.pack('>I', lba)
    body += struct.pack('<I', size) + struct.pack('>I', size) + bytes(7)
    body += struct.pack('<BBB', flags, 0, 0) + struct.pack('<H', 1) + struct.pack('>H', 1)
    body += struct.pack('<B', len(ident)) + ident
    return body.ljust(length, b'\0')


def write_iso(path, files):
    """Minimal single-layer ISO-9660 image holding the given (name, bytes) files."""
    root_lba, lba = 18, 19
    entries = [record(b'\0', root_lba, SECTOR, 2), record(b'\1', root_lba, SECTOR, 2)]
    blobs = []
    for name, data in files:
        entries.append(record(name, lba, len(data)))
        blobs.append((lba, data))
        lba += max(1, (len(data) + SECTOR - 1) // SECTOR)
    image = bytearray(lba * SECTOR)
    image[16 * SECTOR:16 * SECTOR + 6] = b'\x01CD001'
    image[16 * SECTOR + 0x50:16 * SECTOR + 0x54] = struct.pack('<I', lba)
    image[16 * SECTOR + 0x9C:16 * SECTOR + 0x9C + 34] = record(b'\0', root_lba, SECTOR, 2)
    image[17 * SECTOR:17 * SECTOR + 6] = b'\xffCD001'
    root = b''.join(entries)
    image[root_lba * SECTOR:root_lba * SECTOR + len(root)] = root
    for at, data in blobs:
        image[at * SECTOR:at * SECTOR + len(data)] = data
    Path(path).write_bytes(image)


USA_FILES = [('SYSTEM.CNF', b'BOOT2 = cdrom0:\\SLUS_201.84;1\r\n'), ('SLUS_201.84', b'\x7fELF' + bytes(60)),
             ('MV_000.PSS', bytes(4096)), ('MV_001.PSS', bytes(4096))]


class DataBuilderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def assertBuildError(self, text, function, *args):
        with self.assertRaises(db.BuildError) as caught:
            function(*args)
        self.assertIn(text, str(caught.exception))

    def test_usa_image_accepted(self):
        write_iso(self.dir / 'usa.iso', USA_FILES)
        self.assertEqual(db.inspect_iso(self.dir / 'usa.iso'), 2)

    def test_rejected_images(self):
        write_iso(self.dir / 'other.iso', [f for f in USA_FILES if f[0] != 'SLUS_201.84'])
        self.assertBuildError('Only the USA disc', db.inspect_iso, self.dir / 'other.iso')
        (self.dir / 'junk.iso').write_bytes(os.urandom(100000))
        self.assertBuildError('not an ISO-9660', db.inspect_iso, self.dir / 'junk.iso')
        (self.dir / 'tiny.iso').write_bytes(b'\0' * 100)
        self.assertBuildError('Could not read', db.inspect_iso, self.dir / 'tiny.iso')
        write_iso(self.dir / 'cut.iso', USA_FILES)
        with open(self.dir / 'cut.iso', 'r+b') as stream:
            stream.truncate(stream.seek(0, 2) - SECTOR)
        self.assertBuildError('incomplete', db.inspect_iso, self.dir / 'cut.iso')
        self.assertBuildError('not found', db.inspect_iso, self.dir / 'missing.iso')

    def test_output_folder(self):
        self.assertEqual(db.check_output(self.dir / 'stick'), (self.dir / 'stick/data').resolve())
        self.assertEqual(db.check_output(self.dir / 'data'), (self.dir / 'data').resolve())
        self.assertTrue((self.dir / 'stick/data').is_dir())

    def test_bundle_complete(self):
        if not db.BUNDLED:
            self.skipTest('source checkout')
        self.assertEqual(db.check_host(), (None, None))
        self.assertTrue(db.room_selection())

    def test_pipeline_starts(self):
        """Checks pass and real movie conversion starts; the fake movie data then fails."""
        try:
            db.find_ffmpeg()
        except db.BuildError:
            self.skipTest('no FFmpeg with libx264')
        write_iso(self.dir / 'usa.iso', USA_FILES)
        result = subprocess.run([sys.executable, str(APP / 'data_builder.py'), '--iso', str(self.dir / 'usa.iso'),
                                 '--output', str(self.dir / 'with space')], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('Disc OK: USA SLUS-20184, 2 movies', result.stdout)
        self.assertIn('ERROR: Movie conversion failed', result.stdout)
        self.assertIn('Error opening input', result.stdout)  # FFmpeg itself ran


if __name__ == '__main__':
    unittest.main(verbosity=2)
