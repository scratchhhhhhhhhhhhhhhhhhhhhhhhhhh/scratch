"""Read-only DEX audit of the exact launcher dot-rendering implementation."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

spec = importlib.util.spec_from_file_location('systemui_audit', Path(__file__).with_name('audit_systemui_bubbles.py'))
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
TARGETS = {
    'Lcom/android/launcher3/icons/DotRenderer;': {'<init>', 'draw', 'getScale'},
    'Lcom/android/launcher3/icons/GraphicsUtils;': {'createHardwareBitmap'},
    'Lcom/android/launcher3/icons/BitmapRenderer;': {'<clinit>', 'createHardwareBitmap', 'createSoftwareBitmap'},
    'Lcom/android/launcher3/icons/ShadowGenerator;': {'createPill', 'createIconShadow'},
    'Lcom/android/launcher3/icons/ShadowGenerator$Builder;': {'createPill', 'createShadow'},
}


def selected_methods(lines):
    # The same bounded dexdump parser is used for the independent SystemUI audit.
    original = base.TARGETS
    try:
        base.TARGETS = TARGETS
        return base.select_methods(lines)
    finally:
        base.TARGETS = original


def audit(apk, dexdump):
    result = {'apk_sha256': hashlib.sha256(apk.read_bytes()).hexdigest(), 'methods': [], 'dex_files': [],
              'scope': 'Static disassembly; neither runtime behavior nor a valid fallback is verified.'}
    with tempfile.TemporaryDirectory(prefix='launcher-dots-') as directory, zipfile.ZipFile(apk) as archive:
        root = Path(directory)
        for entry in archive.infolist():
            if not re.fullmatch(r'classes(?:\d+)?[.]dex', entry.filename):
                continue
            if entry.file_size > 128 * 1024 * 1024:
                raise ValueError('launcher DEX exceeds audit bound')
            result['dex_files'].append(entry.filename)
            dex = root / entry.filename
            dex.write_bytes(archive.read(entry))
            output = root / 'dexdump.txt'
            with output.open('w', encoding='utf-8') as stream:
                subprocess.run([str(dexdump), '-d', str(dex)], stdout=stream, stderr=subprocess.PIPE,
                               timeout=300, check=True)
            with output.open(encoding='utf-8', errors='replace') as stream:
                result['methods'].extend({'dex': entry.filename, **method} for method in selected_methods(stream))
    result['missing_classes'] = sorted(set(TARGETS) - {method['class'] for method in result['methods']})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apk', required=True, type=Path)
    parser.add_argument('--dexdump', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = audit(args.apk, args.dexdump)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print('::notice::LAUNCHER_DOTS_AUDIT_SHA256=' + result['apk_sha256'], flush=True)


if __name__ == '__main__':
    main()
