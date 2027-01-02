import io
import sys
import struct
import unittest
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import stage_bootanim_test as bt  # noqa: E402


def decode_png(data):
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    pos, chunks = 8, {}
    while pos < len(data):
        n = struct.unpack('>I', data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + n]
        crc = struct.unpack('>I', data[pos + 8 + n:pos + 12 + n])[0]
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF, 'bad CRC in ' + kind.decode()
        chunks.setdefault(kind, b'')
        chunks[kind] += body
        pos += 12 + n
    w, h, depth, ctype = struct.unpack('>IIBB', chunks[b'IHDR'][:10])
    raw = zlib.decompress(chunks[b'IDAT'])
    return w, h, depth, ctype, raw


class TestBootanimTestFrame(unittest.TestCase):
    def test_png_is_800x600_rgb_with_filter_none_rows(self):
        w, h, depth, ctype, raw = decode_png(bt.png())
        self.assertEqual((w, h, depth, ctype), (800, 600, 8, 2))
        self.assertEqual(len(raw), 600 * (1 + 800 * 3))
        for y in range(0, 600, 97):
            self.assertEqual(raw[y * (1 + 2400)], 0)

    def test_pattern_pixels_at_known_positions(self):
        _, _, _, _, raw = decode_png(bt.png())
        def px(x, y):
            off = y * (1 + 2400) + 1 + x * 3
            return tuple(raw[off:off + 3])
        self.assertEqual(px(50, 100), (255, 255, 255))   # first bar, white
        self.assertEqual(px(150, 100), (255, 255, 0))    # yellow
        self.assertEqual(px(750, 100), (0, 0, 0))        # last bar, black
        self.assertEqual(px(0, 300), (255, 255, 255))    # border
        self.assertEqual(px(400, 599), (255, 255, 255))  # bottom border
        self.assertEqual(px(10, 500), (3, 3, 3))         # ramp: 10*255//799 = 3
        self.assertEqual(px(790, 500), (252, 252, 252))  # ramp near right edge

    def test_zip_is_stored_with_bootanimation_layout(self):
        z = zipfile.ZipFile(io.BytesIO(bt.build_zip()))
        names = z.namelist()
        self.assertEqual(sorted(names), ['desc.txt', 'part0/0000.png'])
        for info in z.infolist():
            self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
        self.assertEqual(z.read('desc.txt'), b'800 600 1\np 0 0 part0\n')
        self.assertEqual(z.read('part0/0000.png')[:8], b'\x89PNG\r\n\x1a\n')

    def test_targets_the_system_boot_animation_path(self):
        self.assertEqual(bt.TARGET, '/system/media/bootanimation.zip')


if __name__ == '__main__':
    unittest.main()
