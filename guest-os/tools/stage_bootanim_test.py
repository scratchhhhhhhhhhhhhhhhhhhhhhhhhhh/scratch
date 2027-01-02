"""Install a known test frame as the boot animation, for a disposable Android-path check.

The boot animation is drawn by SurfaceFlinger through the same gralloc and
composer path as the home screen. A correct frame on the capture therefore
means that path can carry pixels; noise means the bug is in that path.

Frame: the same pattern as the test-pattern PID 1 (eight colour bars, a grey
ramp in the bottom quarter, a two-pixel white border). The zip is stored, not
deflated, because bootanimation reads its parts without decompression.
Disposable diagnostic only; never certification.
"""
import argparse
import io
import json
import struct
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import patch_services_jar as ext4  # noqa: E402

W, H = 800, 600
BARS = [(255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0),
        (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0)]
TARGET = '/system/media/bootanimation.zip'


def pixel(x, y, width=W, height=H):
    if y < height * 3 // 4:
        r, g, b = BARS[min(x * 8 // width, 7)]
    else:
        v = x * 255 // (width - 1)
        r = g = b = v
    if x < 2 or y < 2 or x >= width - 2 or y >= height - 2:
        r = g = b = 255
    return r, g, b


def png(width=W, height=H):
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # filter type: none
        for x in range(width):
            rows.extend(pixel(x, y, width, height))

    def chunk(kind, data):
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) +
            chunk(b'IDAT', zlib.compress(bytes(rows), 9)) + chunk(b'IEND', b''))


DESC = b'800 600 1\np 0 0 part0\n'


def build_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_STORED) as z:
        z.writestr('desc.txt', DESC)
        z.writestr('part0/0000.png', png())
    return buffer.getvalue()


def install(image, zip_bytes):
    if ext4._kind(image, '/system/media') != 'directory':
        raise ValueError('/system/media is missing from the image')
    with tempfile.TemporaryDirectory(prefix='bootanim-test-') as td:
        td = Path(td)
        src = td / 'bootanimation.zip'
        src.write_bytes(zip_bytes)
        label = td / 'label'
        # Keep the SELinux label of the file it replaces, or of the directory.
        label_source = TARGET if ext4._kind(image, TARGET) == 'file' else '/system/media'
        ext4._run_debugfs(image, f'ea_get -f {label} {label_source} security.selinux')
        if ext4._kind(image, TARGET) != 'absent':
            ext4._run_debugfs(image, f'rm {TARGET}', write=True)
        ext4._run_debugfs(image, f'write {src} {TARGET}', write=True)
        ext4._run_debugfs(image, f'set_inode_field {TARGET} mode 0100644', write=True)
        ext4._run_debugfs(image, f'ea_set -f {label} {TARGET} security.selinux', write=True)
        check = td / 'check'
        ext4._run_debugfs(image, f'dump {TARGET} {check}')
        if check.read_bytes() != zip_bytes:
            raise ValueError('image readback mismatch: ' + TARGET)
    return {'installed': TARGET, 'bytes': len(zip_bytes)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--system', required=True, help='disposable system image to modify')
    p.add_argument('--output', required=True, help='evidence JSON')
    a = p.parse_args()
    zip_bytes = build_zip()
    result = install(Path(a.system), zip_bytes)
    Path(a.output).write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
