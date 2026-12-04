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

The file may be written into `--publish-image`, a second image whose copy of
the script is used only to hand the init script to the diagnostic collector
(`grep ^service`); init itself still reads the script on `--source`.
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


def stage(source, output, manifest, source_hash, publish_image=None):
    """Add the derived init.zygote64.rc to a copy of the system image.

    `publish_image`, when given, is an already-built vendor image that receives
    the same script. It exists only so the guest's diagnostic collector can read
    the init script off the partition it has mounted; init still starts zygote
    from the script on `source`.
    """
    source, output, manifest = Path(source), Path(output), Path(manifest)
    publish = Path(publish_image) if publish_image is not None else None
    if source.is_symlink() or not source.is_file():
        raise ValueError('source must be a regular image file, not a symlink')
    distinct = {source.resolve(), output.resolve(), manifest.resolve()}
    if publish is not None:
        distinct.add(publish.resolve())
    if len(distinct) != (4 if publish is not None else 3):
        raise ValueError('inputs and outputs must be distinct')
    if sha(source) != source_hash:
        raise ValueError('source fingerprint mismatch')

    def on(image):
        """Return debug/kind helpers bound to one image."""
        def run(command, write=False):
            proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', command,
                                   str(image)], capture_output=True, text=True,
                                  timeout=300, stdin=subprocess.DEVNULL)
            if write and proc.returncode != 0:
                raise ValueError(f'debugfs failed for {command!r}: ' +
                                 (proc.stdout + proc.stderr).strip())
            text = proc.stdout
            if any(token in text.lower() for token in
                   ('filesystem full', 'not enough space', 'allocation failed')):
                raise ValueError(f'debugfs failed for {command!r}: ' + text.strip())
            return text

        def kind(path):
            text = run('stat ' + path)
            if 'Inode:' not in text:
                return 'absent'
            match = re.search(r'Type:\s*(\w+)', text)
            return match.group(1) if match else 'other'

        return run, kind

    with source.open('rb') as src, output.open('xb') as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    with tempfile.TemporaryDirectory(prefix='nexus-zygote-') as directory:
        tmp = Path(directory)
        run, kind = on(output)
        source_rc = next((path for path in SOURCES if kind(path) == 'regular'), None)
        if source_rc is None:
            raise ValueError('image has no init.zygote64_32.rc to derive from')
        target = TARGETS[source_rc]
        if kind(target) != 'absent':
            raise ValueError('init.zygote64.rc already exists; nothing to derive')
        staged = tmp / 'source.rc'
        run(f'dump {source_rc} {staged}')
        if not staged.is_file() or not staged.read_bytes().strip():
            raise ValueError('cannot read ' + source_rc)
        payload = split_zygote64_rc(staged.read_bytes())
        # The label comes from the source script itself, so the new file lands
        # under the policy init already expects for that directory.
        label = tmp / 'label'
        run(f'ea_get -f {label} {source_rc} security.selinux')
        if not label.is_file() or not label.read_bytes():
            raise ValueError('missing SELinux label on ' + source_rc)
        payload_file = tmp / 'zygote64.rc'
        payload_file.write_bytes(payload)

        def install(image, guest):
            write, stat_kind = on(image)
            if stat_kind(guest) != 'absent':
                raise ValueError('refusing to overwrite: ' + guest)
            write(f'write {payload_file} {guest}', True)
            write(f'set_inode_field {guest} mode 0100644', True)
            write(f'ea_set -f {label} {guest} security.selinux', True)
            check = tmp / 'check'
            write(f'dump {guest} {check}')
            if check.read_bytes() != payload:
                raise ValueError('readback differs: ' + guest)
            got = tmp / 'got-label'
            write(f'ea_get -f {got} {guest} security.selinux')
            if got.read_bytes() != label.read_bytes():
                raise ValueError('SELinux label readback differs: ' + guest)
            if not re.search(r'Mode:\s*0?644\b', write('stat ' + guest)):
                raise ValueError('mode mismatch: ' + guest)

        install(output, target)
        published = None
        if publish is not None:
            published = target
            install(publish, target)
    result = {'schema': 1, 'source_sha256': source_hash, 'derived_sha256': sha(output),
              'source_rc': source_rc, 'created': target,
              'created_sha256': hashlib.sha256(payload).hexdigest(),
              'mode': '0o644',
              'published_to': str(publish) if published else None,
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
    parser.add_argument('--publish-image',
                        help='second image that also receives the script for diagnostics')
    args = parser.parse_args()
    try:
        result = stage(args.source, args.output, args.manifest, args.source_sha256,
                       args.publish_image)
    except Exception as error:  # checks carry the failure; job logs may be unavailable
        print(f'::error::ZYGOTE_STAGE_FAILURE={type(error).__name__}: {error}', flush=True)
        raise
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
