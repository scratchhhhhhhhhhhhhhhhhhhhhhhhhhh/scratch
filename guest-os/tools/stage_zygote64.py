"""Give a 64-bit-only Android image the zygote service init will look for.

Some x86_64 VM images ship only `init.zygote64_32.rc`, which defines
`zygote_secondary` but no plain `zygote` service. Once the runtime ABI list is
reduced to x86_64, init derives `ro.zygote=zygote64` and imports
`init.zygote64.rc` -- a file the image does not have -- so the `zygote-start`
action finds no service and `system_server` is never started.

This tool does not invent a service definition. It reads the image's own dual
runtime file, removes the `zygote_secondary` service and its socket, and
installs the remainder as `init.zygote64.rc` with the same owner, mode and
SELinux label the platform uses for init scripts. Every fact in the written file
therefore comes from the image. It still proves nothing about runtime behaviour.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'

# The source file init imports when ro.zygote is zygote64_32, in probe order.
SOURCES = ('/system/etc/init/hw/init.zygote64_32.rc', '/etc/init/hw/init.zygote64_32.rc')
# The file init imports when ro.zygote is zygote64.
TARGETS = {'/system/etc/init/hw/init.zygote64_32.rc': '/system/etc/init/hw/init.zygote64.rc',
           '/etc/init/hw/init.zygote64_32.rc': '/etc/init/hw/init.zygote64.rc'}

ZYGOTE32_ONLY = re.compile(rb'^[ \t]*service\s+zygote_secondary\b[^\n]*\n(?:[ \t]+[^\n]*\n)*', re.M)
ZYGOTE32_SOCKET = re.compile(rb'^[ \t]*socket\s+zygote_secondary\b[^\n]*\n', re.M)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def split_zygote64_rc(data):
    """Return the 64-bit-only form of an init.zygote64_32.rc.

    Only the `zygote_secondary` service block and its socket line are removed.
    The result must still define `zygote` on app_process64, must not mention the
    32-bit runtime, and must not leave one of the 64-bit service's arguments on
    a line of its own -- init would silently fold it into the next command.
    """
    if re.search(rb'^[ \t]*service\s+zygote64\b', data, re.M):
        raise ValueError('source already defines a zygote64 service')
    body = ZYGOTE32_SOCKET.sub(b'', ZYGOTE32_ONLY.sub(b'', data))
    if b'app_process64' not in body:
        raise ValueError('source does not define zygote on app_process64')
    if re.search(rb'^[ \t]*service\s+zygote\b', body, re.M) is None:
        raise ValueError('64-bit-only rewrite lost the zygote service')
    if b'app_process32' in body or b'zygote_secondary' in body:
        raise ValueError('64-bit-only rewrite still references the 32-bit runtime')
    previous = b''
    for line in body.splitlines():
        if line.strip().startswith(b'-') and not previous.rstrip().endswith(b'\\'):
            raise ValueError('zygote service argument without a line continuation: ' +
                             line.decode('utf-8', 'replace'))
        previous = line
    return body


def stage(source, output, manifest, source_hash):
    """Add the derived init.zygote64.rc to a copy of the system image."""
    source, output, manifest = Path(source), Path(output), Path(manifest)
    if source.is_symlink() or not source.is_file():
        raise ValueError('source must be a regular image file, not a symlink')
    if len({source.resolve(), output.resolve(), manifest.resolve()}) != 3:
        raise ValueError('inputs and outputs must be distinct')
    if sha(source) != source_hash:
        raise ValueError('source fingerprint mismatch')

    def run(command, write=False):
        # A missing path is an expected negative for a probe and must not fail,
        # so only write commands are treated as fallible here.
        proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', command, str(output)],
                              capture_output=True, text=True, timeout=300,
                              stdin=subprocess.DEVNULL)
        if write and proc.returncode != 0:
            raise ValueError(f'debugfs failed for {command!r}: ' + (proc.stdout + proc.stderr).strip())
        return proc.stdout

    def debug(command, write=False):
        text = run(command, write)
        if any(token in text.lower() for token in
               ('filesystem full', 'not enough space', 'allocation failed')):
            raise ValueError(f'debugfs failed for {command!r}: ' + text.strip())
        return text

    def kind(path):
        text = debug('stat ' + path)
        if 'Inode:' not in text:
            return 'absent'
        match = re.search(r'Type:\s*(\w+)', text)
        return match.group(1) if match else 'other'

    with source.open('rb') as src, output.open('xb') as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    with tempfile.TemporaryDirectory(prefix='nexus-zygote-') as directory:
        tmp = Path(directory)
        source_rc = next((path for path in SOURCES if kind(path) == 'regular'), None)
        if source_rc is None:
            raise ValueError('image has no init.zygote64_32.rc to derive from')
        target = TARGETS[source_rc]
        if kind(target) != 'absent':
            raise ValueError('init.zygote64.rc already exists; nothing to derive')
        dump = tmp / 'source.rc'
        debug(f'dump {source_rc} {dump}')
        if not dump.is_file() or not dump.read_bytes().strip():
            raise ValueError('cannot read ' + source_rc)
        payload = split_zygote64_rc(dump.read_bytes())
        # The label comes from the source script's own sibling, so the new file
        # lands under the policy init already expects for this directory.
        label = tmp / 'label'
        debug(f'ea_get -f {label} {source_rc} security.selinux')
        if not label.is_file() or not label.read_bytes():
            raise ValueError('missing SELinux label on ' + source_rc)
        payload_file = tmp / 'zygote64.rc'
        payload_file.write_bytes(payload)
        debug(f'write {payload_file} {target}', True)
        debug(f'set_inode_field {target} mode 0100644', True)
        debug(f'ea_set -f {label} {target} security.selinux', True)
        check = tmp / 'check'
        debug(f'dump {target} {check}')
        if check.read_bytes() != payload:
            raise ValueError('readback differs: ' + target)
        got = tmp / 'got-label'
        debug(f'ea_get -f {got} {target} security.selinux')
        if got.read_bytes() != label.read_bytes():
            raise ValueError('SELinux label readback differs: ' + target)
        if not re.search(r'Mode:\s*0?644\b', debug('stat ' + target)):
            raise ValueError('mode mismatch: ' + target)
    result = {'schema': 1, 'source_sha256': source_hash, 'derived_sha256': sha(output),
              'source_rc': source_rc, 'created': target,
              'created_sha256': hashlib.sha256(payload).hexdigest(),
              'mode': '0o644',
              'scope': 'offline filesystem edit; runtime zygote/SystemServer behaviour '
                       'is not established by this file'}
    with manifest.open('x') as f:
        json.dump(result, f, indent=2)
        f.write('\n')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('source', 'output', 'manifest', 'source-sha256'):
        parser.add_argument('--' + flag, required=True)
    args = parser.parse_args()
    try:
        result = stage(args.source, args.output, args.manifest, args.source_sha256)
    except Exception as error:  # checks carry the failure; job logs may be unavailable
        print(f'::error::ZYGOTE_STAGE_FAILURE={type(error).__name__}: {error}', flush=True)
        raise
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
