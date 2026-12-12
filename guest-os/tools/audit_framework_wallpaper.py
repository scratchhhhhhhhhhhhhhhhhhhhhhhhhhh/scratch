"""Inspect named framework wallpaper assets; does not prove runtime selection."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

from PIL import Image

MAX_ASSET = 32 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 32 * 1024 * 1024


def inspect_apk(apk):
    result = []
    with zipfile.ZipFile(apk) as archive:
        for entry in archive.infolist():
            if not re.fullmatch(r'res/drawable[^/]*/default_wallpaper\.(?:png|jpg|jpeg|webp)', entry.filename, re.I):
                continue
            record = {'path': entry.filename, 'size_bytes': entry.file_size}
            if entry.file_size > MAX_ASSET:
                record['error'] = 'asset exceeds audit bound'
            else:
                data = archive.read(entry)
                record['sha256'] = hashlib.sha256(data).hexdigest()
                try:
                    with Image.open(io.BytesIO(data)) as image:
                        image.load()
                        record['dimensions'] = list(image.size)
                        rgb = image.convert('RGB')
                        # Count exact pixels, not a resampled approximation.
                        hist = rgb.histogram()
                        total = sum(i * hist[channel * 256 + i]
                                    for channel in range(3) for i in range(256))
                        record['mean_rgb_percent'] = 100 * total / (image.width * image.height * 3 * 255)
                        record['valid_image'] = True
                except (OSError, ValueError, Image.DecompressionBombError) as error:
                    record['valid_image'] = False
                    record['error'] = str(error)[:200]
            result.append(record)
    return result


def audit(image):
    with tempfile.TemporaryDirectory(prefix='wallpaper-audit-') as directory:
        output = Path(directory) / 'framework-res.apk'
        for guest in ('/framework/framework-res.apk', '/system/framework/framework-res.apk'):
            subprocess.run(['debugfs', '-R', f'dump {guest} {output}', str(image)],
                           capture_output=True, timeout=120, check=True)
            if output.is_file() and output.stat().st_size:
                return {'framework_apk': guest, 'assets': inspect_apk(output),
                        'note': 'Named packaged assets only; runtime resource selection and display are unverified.'}
            output.unlink(missing_ok=True)
        return {'framework_apk': None, 'assets': [], 'note': 'Framework APK not found.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.image)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print('::notice::FRAMEWORK_WALLPAPER_AUDIT=' + json.dumps(report)[:4000], flush=True)


if __name__ == '__main__':
    main()
