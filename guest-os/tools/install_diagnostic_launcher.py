"""Replace the launcher in a disposable ext4 image, preserving its SELinux label."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import tempfile

GUEST = '/system_ext/priv-app/TrebuchetQuickStep/TrebuchetQuickStep.apk'


def command(image, statement, write=False):
    result = subprocess.run(['debugfs', *(['-w'] if write else []), '-R', statement, str(image)],
                            capture_output=True, text=True, timeout=120, check=True)
    if re.search(r'(?i)(?:file not found|no such file|not enough space|filesystem full|allocation failed)', result.stderr + result.stdout):
        raise ValueError('debugfs operation failed: ' + statement)
    return result.stdout


def install(image, apk, guest):
    if not re.fullmatch(r'/system_ext/priv-app/TrebuchetQuickStep/[A-Za-z0-9_.-]+[.]apk', guest):
        raise ValueError('unexpected launcher path')
    with tempfile.TemporaryDirectory(prefix='launcher-install-') as directory:
        root = Path(directory)
        label, original, check, label_check = (root / n for n in ('label', 'original', 'check', 'label-check'))
        command(image, f'dump {guest} {original}')
        if hashlib.sha256(original.read_bytes()).hexdigest() != 'ae65e951077094e12b24346f18f7b867a3c3a1d0b281b5312cc91ac51a48fd14':
            raise ValueError('source APK does not match audited image')
        command(image, f'ea_get -f {label} {guest} security.selinux')
        if not label.is_file() or not label.read_bytes():
            raise ValueError('missing launcher SELinux label')
        command(image, f'rm {guest}', True)
        command(image, f'write {apk.resolve()} {guest}', True)
        command(image, f'set_inode_field {guest} mode 0100644', True)
        command(image, f'ea_set -f {label} {guest} security.selinux', True)
        command(image, f'dump {guest} {check}')
        command(image, f'ea_get -f {label_check} {guest} security.selinux')
        if check.read_bytes() != apk.read_bytes() or label.read_bytes() != label_check.read_bytes():
            raise ValueError('installed APK or label readback mismatch')
        stat = command(image, f'stat {guest}')
        if not re.search(r'Mode:\s*0?644\b', stat):
            raise ValueError('installed launcher mode mismatch')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, type=Path)
    parser.add_argument('--apk', required=True, type=Path)
    parser.add_argument('--guest', required=True)
    args = parser.parse_args()
    install(args.image, args.apk, args.guest)


if __name__ == '__main__':
    main()
