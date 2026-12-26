"""Replace only the pinned reference vendor's Home trigger for a diagnostic."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

import patch_services_jar as ext4
import stage_drm_vendor

PATH = '/bin/nexus-home-trigger.sh'
OLD_SHA = 'c95c29ca72243ad4de12a69ed91b872f015112d05452316fa10a9cc6bfe9bbe7'


def update(image):
    image = Path(image)
    if image.is_symlink() or not image.is_file() or ext4._kind(image, PATH) != 'regular':
        raise ValueError('reference vendor or trigger is not a regular file')
    with tempfile.TemporaryDirectory(prefix='home-trigger-') as td:
        tmp = Path(td)
        old, label, payload, check, checklabel = (tmp / n for n in ('old', 'label', 'payload', 'check', 'checklabel'))
        ext4._run_debugfs(image, f'dump {PATH} {old}')
        ext4._run_debugfs(image, f'ea_get -f {label} {PATH} security.selinux')
        stat = ext4._run_debugfs(image, f'stat {PATH}')
        def metadata_ok(text):
            return all(re.search(pattern, text) for pattern in
                       (r'Mode:\s*0?755\b', r'User:\s*0\b', r'Group:\s*0\b'))
        if not old.exists() or not label.exists() or not label.read_bytes() or not metadata_ok(stat):
            raise ValueError('reference Home trigger bytes or metadata do not match expectations')
        staged_sha = hashlib.sha256(stage_drm_vendor.HOME_DIAG_SH).hexdigest()
        old_sha = hashlib.sha256(old.read_bytes()).hexdigest()
        if old_sha == staged_sha:
            # The extracted lineage vendor already carries the current staged
            # trigger; replacing it would change nothing. Record and skip.
            return {'path': PATH, 'old_sha256': old_sha,
                    'new_sha256': staged_sha, 'already_staged': True,
                    'scope': 'trigger already equals the current staged script; no bytes changed'}
        if old_sha != OLD_SHA:
            raise ValueError('reference Home trigger bytes or metadata do not match expectations')
        payload.write_bytes(stage_drm_vendor.HOME_DIAG_SH)
        for cmd in (f'rm {PATH}', f'write {payload} {PATH}',
                    f'set_inode_field {PATH} mode 0100755',
                    f'set_inode_field {PATH} uid 0', f'set_inode_field {PATH} gid 0',
                    f'ea_set -f {label} {PATH} security.selinux'):
            ext4._run_debugfs(image, cmd, True)
        ext4._run_debugfs(image, f'dump {PATH} {check}')
        ext4._run_debugfs(image, f'ea_get -f {checklabel} {PATH} security.selinux')
        if (not check.exists() or check.read_bytes() != payload.read_bytes() or
                not checklabel.exists() or checklabel.read_bytes() != label.read_bytes() or
                not metadata_ok(ext4._run_debugfs(image, f'stat {PATH}'))):
            raise ValueError('Home trigger replacement readback failed')
    return {'path': PATH, 'old_sha256': OLD_SHA,
            'new_sha256': hashlib.sha256(stage_drm_vendor.HOME_DIAG_SH).hexdigest(),
            'scope': 'only trigger file replaced after reference vendor hash verification; runtime behavior unverified'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(update(args.image), indent=2) + '\n')

if __name__ == '__main__':
    main()
