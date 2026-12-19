"""Build an opt-in disposable launcher APK using its existing software bitmap path.

This experiment changes the launcher signer to the supplied public platform test
key and switches all BitmapRenderer hardware-bitmap calls to software, not just
dots. It is not a release or security-compatible package; the original image and
APK are never modified. Signature permissions and runtime behavior require tests.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import zipfile

spec = importlib.util.spec_from_file_location('patch_services', Path(__file__).with_name('patch_services_jar.py'))
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)
ORIGINAL_SHA256 = 'ae65e951077094e12b24346f18f7b867a3c3a1d0b281b5312cc91ac51a48fd14'
TARGET = ('Lcom/android/launcher3/icons/BitmapRenderer;', 'createHardwareBitmap',
          '(IILcom/android/launcher3/icons/BitmapRenderer;)Landroid/graphics/Bitmap;')
EXPECTED = bytes.fromhex('63004c4a3900070071309a2421030c011101')
REPLACEMENT = bytes.fromhex('12000000')  # const/4 v0, 0; nop; existing branch uses v0


def patch_dex(data):
    wanted = patch._target_keys((TARGET,))
    _, types, count, class_off, ids = patch._load_dex(data, wanted)
    indexes = ids.get(wanted[0], [])
    offsets = []
    for cls in patch._class_defs(data, count, class_off):
        if cls[0] < len(types) and types[cls[0]] == wanted[0][0]:
            offsets.extend(off for mid, off in patch._class_methods(data, cls, count, class_off) if mid in indexes)
    if len(offsets) != 1:
        raise ValueError('expected one exact BitmapRenderer method')
    off = offsets[0]
    if not off or off + 16 + len(EXPECTED) > len(data):
        raise ValueError('invalid method code offset')
    regs, ins, outs, tries, _, units = struct.unpack_from('<HHHHII', data, off)
    if (regs, ins, outs, tries, units) != (4, 3, 3, 0, 32):
        raise ValueError('unexpected method code shape')
    start = off + 16
    if data[start:start + len(EXPECTED)] != EXPECTED:
        raise ValueError('unexpected bitmap method instruction prefix')
    out = bytearray(data)
    out[start:start + len(REPLACEMENT)] = REPLACEMENT
    return patch._fix_dex_checksum(bytes(out))


def build(apk, output, zipalign, apksigner, key, cert, dexdump):
    original = apk.read_bytes()
    if hashlib.sha256(original).hexdigest() != ORIGINAL_SHA256:
        raise ValueError('launcher APK fingerprint mismatch')
    with tempfile.TemporaryDirectory(prefix='launcher-software-') as directory:
        root = Path(directory)
        unsigned, aligned = root / 'unsigned.apk', root / 'aligned.apk'
        with zipfile.ZipFile(apk) as source, zipfile.ZipFile(unsigned, 'w') as dest:
            names = source.namelist()
            if len(names) != len(set(names)) or names.count('classes2.dex') != 1:
                raise ValueError('unexpected APK entries')
            for entry in source.infolist():
                if re.fullmatch(r'META-INF/(?:MANIFEST[.]MF|[^/]+[.](?:SF|RSA|DSA|EC))', entry.filename, re.I):
                    continue
                data = source.read(entry)
                if entry.filename == 'classes2.dex':
                    data = patch_dex(data)
                    dex = root / 'patched.dex'
                    dex.write_bytes(data)
                    subprocess.run([str(dexdump), '-d', str(dex)], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, check=True, timeout=300)
                dest.writestr(entry, data)
        subprocess.run([str(zipalign), '-p', '4', str(unsigned), str(aligned)], check=True, timeout=120)
        subprocess.run([str(apksigner), 'sign', '--key', str(key), '--cert', str(cert),
                        '--v2-signing-enabled', 'true', '--v3-signing-enabled', 'true',
                        '--out', str(output), str(aligned)], check=True, timeout=120)
        subprocess.run([str(zipalign), '-c', '-p', '4', str(output)], check=True, timeout=120)
        report = subprocess.run([str(apksigner), 'verify', '--min-sdk-version', '24', '--verbose', '--print-certs', str(output)],
                                check=True, capture_output=True, text=True, timeout=120).stdout
        if ('Verified using v2 scheme (APK Signature Scheme v2): true' not in report or
            'Verified using v3 scheme (APK Signature Scheme v3): true' not in report or
            'c8a2e9bccf597c2fb6dc66bee293fc13f2fc47ec77bc6b2b0d52c11f51192ab8' not in report.lower()):
            raise ValueError('unexpected platform signature: ' + report[:3000])
        with zipfile.ZipFile(output) as signed:
            if signed.read('classes2.dex') != dex.read_bytes():
                raise ValueError('signed APK DEX readback mismatch')
        return {'source_sha256': ORIGINAL_SHA256, 'output_sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
                'signer_sha256': 'c8a2e9bccf597c2fb6dc66bee293fc13f2fc47ec77bc6b2b0d52c11f51192ab8',
                'scope': 'Disposable diagnostic only; all launcher BitmapRenderer bitmap calls use software; signer changes.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('apk', 'output', 'zipalign', 'apksigner', 'key', 'cert', 'dexdump', 'manifest'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    args.manifest.write_text(json.dumps(build(args.apk, args.output, args.zipalign, args.apksigner,
                                              args.key, args.cert, args.dexdump), indent=2) + '\n')


if __name__ == '__main__':
    main()
