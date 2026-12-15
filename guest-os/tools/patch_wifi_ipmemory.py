"""Diagnostic-only, narrowly scoped Wi-Fi IpMemoryStore callback mitigation.

A failed Binder call is logged and abandoned; this does not reconnect or
complete the callback. Smali and dexdump checks are offline, not ART verifier
or runtime evidence. The edit is only for disposable staged images.
"""
import argparse
import hashlib
import io
import json
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path

import patch_services_jar as services

TARGET = '/system/apex/com.android.wifi/javalib/service-wifi.jar'
CLASS = 'com/android/wifi/x/android/net/networkstack/NetworkStackClientBase'
CALLBACK = 'Lcom/android/wifi/x/android/net/IIpMemoryStoreCallbacks;'
CONNECTOR = 'Lcom/android/wifi/x/android/net/INetworkStackConnector;'
METHOD = 'lambda$fetchIpMemoryStore$3'
HEADER = '.method static synthetic ' + METHOD + '(' + CALLBACK + CONNECTOR + ')V'
WARNING = 'NexusIpMemoryStore: fetch failed; callback abandoned'
TOOLS = {'baksmali-2.5.2.jar': 'd3116248cce4f82ec5a31eb7f95ee75daff42ddf6eed0ab573973dc53fbad2e5',
         'smali-2.5.2.jar': '9544299578b16f771d8aa8eaefe0d3718ca03478c16f3c356f2fcf1366bfb116'}


def method_parts(text):
    pattern = re.compile(r'(?ms)^' + re.escape(HEADER) + r'\s*\n.*?^\.end method\s*$')
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ValueError('expected exactly one target callback; got ' + str(len(matches)))
    match = matches[0]
    return match, match.group()


def instructions(method):
    lines = []
    for line in method.splitlines():
        line = line.strip()
        if not line or line.startswith(('.', ':', '#')):
            continue
        lines.append(re.sub(r'\s+', ' ', line))
    return lines


def original_expected():
    return [f'invoke-interface {{p1, p0}}, {CONNECTOR}->fetchIpMemoryStore({CALLBACK})V',
            'return-void', 'move-exception p0',
            'new-instance p1, Ljava/lang/IllegalStateException;',
            'const-string v0, "Could not fetch IpMemoryStore"',
            'invoke-direct {p1, v0, p0}, Ljava/lang/IllegalStateException;-><init>(Ljava/lang/String;Ljava/lang/Throwable;)V',
            'throw p1']


def patched_expected():
    return [original_expected()[0], 'return-void', 'move-exception p0',
            'const-string v0, "NexusIpMemoryStore"',
            'const-string p1, "' + WARNING + '"',
            'invoke-static {v0, p1, p0}, Landroid/util/Log;->w(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I',
            'return-void']


def assert_shape(method, patched=False):
    expected = patched_expected() if patched else original_expected()
    allowed_directive = re.compile(r'^\.(?:method |end method$|registers |line |local |end local |restart local |catch )')
    for line in method.splitlines():
        stripped = line.strip()
        if stripped.startswith('.') and not allowed_directive.match(stripped):
            raise ValueError('unsupported callback metadata: ' + stripped)
    if instructions(method) != expected:
        raise ValueError('callback instructions differ from audited shape: ' + repr(instructions(method)))
    if not re.search(r'^\s*\.registers 3\s*$', method, re.M):
        raise ValueError('callback register frame differs from audited shape')
    catches = re.findall(r'(?m)^\s*\.catch\s+([^\n]+)', method)
    if len(catches) != 1 or not catches[0].startswith('Landroid/os/RemoteException; '):
        raise ValueError('callback catch handler differs from audited shape')
    # Exception range must cover only invoke-interface. Confirm label positions
    # against the method's instruction stream, not merely the catch type.
    m = re.fullmatch(r'Landroid/os/RemoteException; \{(:\w+) \.\. (:\w+)\} (:\w+)', catches[0])
    if not m:
        raise ValueError('unrecognized catch range: ' + catches[0])
    positions = []
    for label in m.groups():
        before, separator, _ = method.partition('\n    ' + label + '\n')
        if not separator or method.count('\n    ' + label + '\n') != 1:
            raise ValueError('missing or ambiguous catch label ' + label)
        positions.append(len(instructions(before)))
    if positions != [0, 1, 2]:
        raise ValueError('catch range/handler does not cover only the binder call')


def patch_smali(text):
    match, method = method_parts(text)
    assert_shape(method)
    replacement = (HEADER + '\n    .registers 3\n\n'
                   '    :try_start_0\n    ' + patched_expected()[0] + '\n'
                   '    :try_end_0\n    .catch Landroid/os/RemoteException; {:try_start_0 .. :try_end_0} :catch_0\n\n'
                   '    return-void\n\n    :catch_0\n    ' + '\n\n    '.join(patched_expected()[2:]) + '\n.end method')
    assert_shape(replacement, patched=True)
    return text[:match.start()] + replacement + text[match.end():]


def run_smali(tools, command, src, out):
    name = 'baksmali-2.5.2.jar' if command == 'disassemble' else 'smali-2.5.2.jar'
    subprocess.run(['java', '-Xmx4g', '-jar', str(tools / name), command,
                    '--api', '30', '-o', str(out), str(src)], check=True, timeout=900)


def patch_jar(jar_bytes, tools, dexdump):
    tools = Path(tools)
    for name, digest in TOOLS.items():
        if hashlib.sha256((tools / name).read_bytes()).hexdigest() != digest:
            raise ValueError('smali tool hash mismatch: ' + name)
    with zipfile.ZipFile(io.BytesIO(jar_bytes)) as source:
        entries = source.infolist()
        names = [e.filename for e in entries]
        if len(set(names)) != len(names) or 'classes.dex' not in names:
            raise ValueError('duplicate entries or missing classes.dex')
        if any(re.match(r'META-INF/[^/]+\.(SF|RSA|DSA|EC)$', n, re.I) for n in names):
            raise ValueError('signed JAR cannot be modified without invalidating signatures')
        payloads = {e.filename: source.read(e) for e in entries}
        comment = source.comment
    dexes = [n for n in names if re.fullmatch(r'classes(?:\d+)?\.dex', n)]
    with tempfile.TemporaryDirectory(prefix='wifi-ipmemory-') as td:
        root = Path(td)
        matches = []
        for name in dexes:
            data = payloads[name]
            if data[12:32] != hashlib.sha1(data[32:]).digest() or data[8:12] != struct.pack('<I', zlib.adler32(data[12:])):
                raise ValueError('bad input DEX checksum: ' + name)
            _, types, count, offset, _ = services._load_dex(data, ())
            definitions = [types[cls[0]] for cls in services._class_defs(data, count, offset)]
            if ('L' + CLASS + ';').encode() in definitions:
                matches.append(name)
        if len(matches) != 1:
            raise ValueError('expected target class in exactly one DEX')
        name = matches[0]
        dex, out, directory, verify = root / 'input.dex', root / 'output.dex', root / 'smali', root / 'verify'
        dex.write_bytes(payloads[name])
        run_smali(tools, 'disassemble', dex, directory)
        target = directory / (CLASS + '.smali')
        before = target.read_text()
        target.write_text(patch_smali(before))
        run_smali(tools, 'assemble', directory, out)
        rebuilt = out.read_bytes()
        if rebuilt[12:32] != hashlib.sha1(rebuilt[32:]).digest() or rebuilt[8:12] != struct.pack('<I', zlib.adler32(rebuilt[12:])):
            raise ValueError('bad rebuilt DEX checksum')
        services._load_dex(rebuilt, ())
        run_smali(tools, 'disassemble', out, verify)
        _, verified = method_parts((verify / (CLASS + '.smali')).read_text())
        assert_shape(verified, patched=True)
        check = subprocess.run([str(dexdump), str(out)], capture_output=True, text=True, errors='replace', timeout=300)
        if check.returncode or ('L' + CLASS + ';') not in check.stdout:
            raise ValueError('dexdump failed to parse rebuilt callback DEX: ' + check.stderr[-2000:])
        payloads[name] = rebuilt
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as dest:
        dest.comment = comment
        for info in entries:
            # Copy metadata without mutating the source info. Re-align stored DEX.
            clone = zipfile.ZipInfo(info.filename, info.date_time)
            for attr in ('compress_type', 'create_system', 'create_version', 'extract_version',
                         'flag_bits', 'internal_attr', 'external_attr', 'extra', 'comment'):
                setattr(clone, attr, getattr(info, attr))
            if info.filename in dexes and clone.compress_type == zipfile.ZIP_STORED:
                base = buffer.tell() + 30 + len(info.filename.encode('utf-8')) + len(clone.extra)
                padding = (-base) % 4
                if padding:
                    clone.extra += struct.pack('<HH', 0xd935, padding) + bytes(padding)
            dest.writestr(clone, payloads[info.filename])
    result = buffer.getvalue()
    with zipfile.ZipFile(io.BytesIO(result)) as jar:
        if jar.testzip():
            raise ValueError('rebuilt JAR CRC check failed')
        for entry in jar.infolist():
            if entry.filename in dexes and entry.compress_type == zipfile.ZIP_STORED:
                offset = entry.header_offset
                nlen, elen = struct.unpack_from('<HH', result, offset + 26)
                if (offset + 30 + nlen + elen) % 4:
                    raise ValueError('unaligned stored DEX')
    return result, {'dex': name, 'roundtrip_smali': True, 'dexdump_parsed': True,
                    'art_verification': 'not established', 'binder_reconnection': False}


def install(image, tools, dexdump):
    image = Path(image)
    if services._kind(image, TARGET) != 'regular':
        raise ValueError('audited flattened APEX JAR is not a regular file: ' + TARGET)
    with tempfile.TemporaryDirectory(prefix='wifi-image-') as td:
        tmp = Path(td)
        original, label, payload = tmp / 'original.jar', tmp / 'label', tmp / 'patched.jar'
        services._run_debugfs(image, f'dump {TARGET} {original}')
        old = original.read_bytes()
        new, report = patch_jar(old, tools, dexdump)
        services._run_debugfs(image, f'ea_get -f {label} {TARGET} security.selinux')
        if not label.is_file() or not label.read_bytes():
            raise ValueError('missing Wi-Fi JAR SELinux label')
        payload.write_bytes(new)
        for cmd in (f'rm {TARGET}', f'write {payload} {TARGET}',
                    f'set_inode_field {TARGET} mode 0100644', f'set_inode_field {TARGET} uid 0',
                    f'set_inode_field {TARGET} gid 0', f'ea_set -f {label} {TARGET} security.selinux'):
            services._run_debugfs(image, cmd, True)
        readback, readlabel = tmp / 'readback.jar', tmp / 'readback.label'
        services._run_debugfs(image, f'dump {TARGET} {readback}')
        services._run_debugfs(image, f'ea_get -f {readlabel} {TARGET} security.selinux')
        stat = services._run_debugfs(image, 'stat ' + TARGET)
        if (readback.read_bytes() != new or readlabel.read_bytes() != label.read_bytes() or
                not re.search(r'Mode:\s*0?644\b', stat) or
                not re.search(r'User:\s*0\b', stat) or not re.search(r'Group:\s*0\b', stat)):
            raise ValueError('Wi-Fi JAR or metadata readback differs')
        # Refuse stale preoptimized code instead of silently claiming this JAR will load.
        for prefix in ('/system/apex/com.android.wifi/javalib/oat/x86_64/service-wifi',
                       '/system/apex/com.android.wifi/javalib/oat/x86/service-wifi'):
            for ext in ('.odex', '.vdex', '.art'):
                if services._kind(image, prefix + ext) != 'absent':
                    raise ValueError('Wi-Fi preoptimized code needs independent handling: ' + prefix + ext)
        report.update({'target': TARGET, 'original_sha256': hashlib.sha256(old).hexdigest(),
                       'patched_sha256': hashlib.sha256(new).hexdigest(), 'readback_verified': True})
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--smali-dir', type=Path, required=True)
    parser.add_argument('--dexdump', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(install(args.image, args.smali_dir, args.dexdump), indent=2) + '\n')


if __name__ == '__main__':
    main()
