"""Locate the exact shaded Wi-Fi IpMemoryStore callback, without patching it.

The crash was in an asynchronous client callback, not necessarily in services
startup. This tool audits only the listed candidate containers in a disposable
image; missing or inaccessible candidates do not prove a class is absent.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

TARGET = 'Lcom/android/wifi/x/android/net/networkstack/NetworkStackClientBase;'
METHOD = re.compile(r"(?m)^\s*name\s*:\s*'([^']*fetchIpMemoryStore[^']*)'")
DEX = re.compile(r'classes(?:\d+)?\.dex\Z')
MAX_PAYLOAD = 1024 * 1024 * 1024
MAX_DEX = 256 * 1024 * 1024
SYSTEM_CANDIDATES = (
    '/system/framework/services.jar', '/framework/services.jar',
    '/system/framework/framework.jar', '/framework/framework.jar',
    '/system/framework/service-wifi.jar', '/framework/service-wifi.jar',
    '/system/apex/com.android.wifi/javalib/service-wifi.jar',
    '/apex/com.android.wifi/javalib/service-wifi.jar',
    '/system/apex/com.android.wifi/javalib/framework-wifi.jar',
    '/apex/com.android.wifi/javalib/framework-wifi.jar',
)
APEX_CANDIDATES = ('/system/apex/com.android.wifi.apex', '/apex/com.android.wifi.apex')
APEX_JARS = ('/javalib/service-wifi.jar', '/javalib/framework-wifi.jar',
             '/framework/service-wifi.jar', '/framework/framework-wifi.jar')


def extract_method(disassembly):
    """Select definitions of the exact shaded class and callback methods."""
    found = []
    for block in re.split(r'(?=^Class #\d+\s*-)', disassembly, flags=re.M):
        descriptor = re.search(r"Class descriptor\s*:\s*'([^']+)'", block)
        if not descriptor or descriptor.group(1) != TARGET:
            continue
        methods = []
        for match in METHOD.finditer(block):
            after = block[match.end():]
            next_method = re.search(r"(?m)^\s*name\s*:\s*'[^']+'", after)
            text = block[match.start():match.end() + (next_method.start() if next_method else len(after))]
            methods.append({'name': match.group(1), 'disassembly': text[:20000],
                            'truncated': len(text) > 20000})
        found.append({'class': TARGET, 'methods': methods})
    return found


def debugfs_dump(image, guest_path, output):
    result = subprocess.run(['debugfs', '-R', f'dump {guest_path} {output}', str(image)],
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
        output.unlink(missing_ok=True)
        return False
    return True


def audit_jar(jar, label, dexdump, tmp):
    result = {'container': label, 'sha256': hashlib.sha256(jar.read_bytes()).hexdigest(),
              'dex_files': [], 'classes': []}
    if not zipfile.is_zipfile(jar):
        result['error'] = 'not a ZIP/JAR'
        return result
    with zipfile.ZipFile(jar) as archive:
        for entry in archive.infolist():
            if not DEX.fullmatch(entry.filename):
                continue
            if entry.file_size > MAX_DEX:
                result['error'] = 'DEX exceeds audit size limit'
                continue
            dex = tmp / 'examined.dex'
            with archive.open(entry) as source, dex.open('wb') as dest:
                shutil.copyfileobj(source, dest)
            proc = subprocess.run([str(dexdump), '-d', str(dex)],
                                  capture_output=True, text=True, errors='replace',
                                  timeout=300)
            result['dex_files'].append({'name': entry.filename, 'dexdump_rc': proc.returncode})
            if proc.returncode == 0:
                result['classes'].extend({'dex': entry.filename, **item}
                                         for item in extract_method(proc.stdout))
    return result


def audit(image, dexdump):
    report = {'target': TARGET, 'containers': [], 'unavailable': [],
              'scope': 'Read-only candidate audit; no runtime or complete search claim.'}
    with tempfile.TemporaryDirectory(prefix='ipmemory-audit-') as directory:
        tmp = Path(directory)
        for guest in SYSTEM_CANDIDATES:
            path = tmp / 'candidate.jar'
            if debugfs_dump(image, guest, path):
                report['containers'].append(audit_jar(path, guest, dexdump, tmp))
                path.unlink()
            else:
                report['unavailable'].append(guest)
        for guest in APEX_CANDIDATES:
            apex = tmp / 'candidate.apex'
            if not debugfs_dump(image, guest, apex):
                report['unavailable'].append(guest)
                continue
            entry_report = {'container': guest, 'sha256': hashlib.sha256(apex.read_bytes()).hexdigest()}
            if not zipfile.is_zipfile(apex):
                entry_report['error'] = 'APEX is not ZIP'
                report['containers'].append(entry_report)
                apex.unlink()
                continue
            payload = tmp / 'payload.img'
            with zipfile.ZipFile(apex) as archive:
                try:
                    member = archive.getinfo('apex_payload.img')
                    if member.file_size > MAX_PAYLOAD:
                        raise ValueError('APEX payload exceeds audit size limit')
                    with archive.open(member) as source, payload.open('wb') as dest:
                        shutil.copyfileobj(source, dest)
                except (KeyError, ValueError) as error:
                    entry_report['error'] = str(error)
            report['containers'].append(entry_report)
            if payload.exists():
                for jar_path in APEX_JARS:
                    path = tmp / 'candidate.jar'
                    if debugfs_dump(payload, jar_path, path):
                        report['containers'].append(audit_jar(path, guest + ':' + jar_path, dexdump, tmp))
                        path.unlink()
                    else:
                        report['unavailable'].append(guest + ':' + jar_path)
                payload.unlink()
            apex.unlink()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, type=Path)
    parser.add_argument('--dexdump', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    report = audit(args.image, args.dexdump)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    hits = [(c, item) for c in report['containers'] for item in c.get('classes', [])]
    print('::notice::IPMEMORY_AUDIT_CONTAINERS=' + json.dumps(
        [{k: v for k, v in c.items() if k != 'classes'} for c in report['containers']]), flush=True)
    print('::notice::IPMEMORY_AUDIT_MISSING=' + json.dumps(report['unavailable']), flush=True)
    print('::notice::IPMEMORY_CALLBACK_DEFINITIONS=' + str(len(hits)), flush=True)
    for container, item in hits:
        for method in item['methods']:
            text = (container['container'] + ':' + item['dex'] + ':' + method['disassembly'])[:16000]
            text = text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
            print('::notice::IPMEMORY_CALLBACK=' + text, flush=True)


if __name__ == '__main__':
    main()
