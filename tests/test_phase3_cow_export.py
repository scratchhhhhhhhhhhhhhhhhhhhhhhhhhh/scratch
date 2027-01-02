import gzip
import hashlib
import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('cow_export', Path(__file__).resolve().parents[1] / 'guest-os/tools/export_cow_partition.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def fixture(root):
    disk = bytearray(32*512)
    disk[510:512] = b'\x55\xaa'
    struct.pack_into('<B3sB3sII', disk, 478, 0, b'\0'*3, 0x83, b'\0'*3, 16, 8)
    disk[16*512:24*512] = b'A'*(8*512)
    h = bytearray(64)
    h[:8] = b'ZLAGIMG\0'
    struct.pack_into('<III', h, 8, 1, 64, 512)
    struct.pack_into('<Q', h, 24, len(disk))
    struct.pack_into('<I', h, 32, mod.checksum(disk))
    struct.pack_into('<I', h, 60, mod.checksum(h[:60]))
    base = root/'base'; base.write_bytes(h+disk)
    c = bytearray(64)
    c[:8] = b'NXCOW001'
    struct.pack_into('<IIQI', c, 8, 1, 512, len(disk), mod.checksum(disk))
    struct.pack_into('<I', c, 60, mod.checksum(c[:60]))
    for seq, lba, val in [(1, 18, b'B'), (2, 18, b'C'), (3, 2, b'D')]:
        r = bytearray(536)
        struct.pack_into('<QQ', r, 0, seq, lba)
        r[16:528] = val*512
        struct.pack_into('<I', r, 528, mod.checksum(r[:528]))
        r[532:] = b'CMIT'
        c.extend(r)
    cow = root/'cow'; cow.write_bytes(c)
    return base, cow, hashlib.sha256(base.read_bytes()).hexdigest()


class ExportTests(unittest.TestCase):
    def test_latest_write_partition_only_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); base, cow, sha = fixture(root)
            before = (base.read_bytes(), cow.read_bytes())
            out = root/'part.gz'
            report = mod.export_partition(base, cow, out, sha)
            result = gzip.decompress(out.read_bytes())
            self.assertEqual(result, b'A'*1024+b'C'*512+b'A'*(5*512))
            self.assertEqual(report['overlay_records'], 3)
            self.assertEqual(report['changed_partition_sectors'], 1)
            self.assertEqual(before, (base.read_bytes(), cow.read_bytes()))
            with self.assertRaises(FileExistsError): mod.export_partition(base, cow, out, sha)

    def test_refuse_bad_base_cow_and_torn_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); base, cow, sha = fixture(root)
            with self.assertRaises(ValueError): mod.export_partition(base, cow, root/'bad.gz', '0'*64)
            original = cow.read_bytes()
            cow.write_bytes(original + b'x')
            with self.assertRaises(ValueError): mod.export_partition(base, cow, root/'bad.gz', sha)
            damaged = bytearray(original); damaged[64+100] ^= 1; cow.write_bytes(damaged)
            with self.assertRaises(ValueError): mod.export_partition(base, cow, root/'bad.gz', sha)
            self.assertFalse((root/'bad.gz').exists())
            damaged = bytearray(original); damaged[24] ^= 1; cow.write_bytes(damaged)
            with self.assertRaises(ValueError): mod.export_partition(base, cow, root/'bad.gz', sha)


if __name__ == '__main__': unittest.main()
