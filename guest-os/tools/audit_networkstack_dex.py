"""Read-only audit of the exact diagnostic framework's NetworkStack DEX.

A disassembly or method name is not evidence of runtime reconnection. No bytecode
is modified, and a missing class is reported rather than guessed from AOSP.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

TARGETS = frozenset({
    'Landroid/net/ConnectivityModuleConnector;',
    'Landroid/net/ConnectivityModuleConnector$ModuleServiceConnection;',
    'Landroid/net/ConnectivityModuleConnector$NetworkStackCallback;',
    'Landroid/net/NetworkStackClient;',
    'Landroid/net/NetworkStackClient$NetworkStackConnection;',
    'Lcom/android/server/ConnectivityService$NetworkStackCallback;',
})


def selected_classes(disassembly):
    out = []
    for block in re.split(r'(?=^Class #\d+\s*-)', disassembly, flags=re.M):
        match = re.search(r"Class descriptor\s*:\s*'([^']+)'", block)
        if match and match.group(1) in TARGETS:
            out.append({'class': match.group(1), 'disassembly': block[:35000],
                        'truncated': len(block) > 35000})
    return out


def audit(image, dexdump):
    findings, jars = [], []
    with tempfile.TemporaryDirectory(prefix='networkstack-dex-') as directory:
        tmp = Path(directory)
        for basename in ('services.jar', 'framework.jar', 'framework-connectivity.jar'):
            jar = tmp / basename
            for guest in ('/system/framework/' + basename, '/framework/' + basename):
                subprocess.run(['debugfs', '-R', f'dump {guest} {jar}', str(image)],
                               capture_output=True, text=True, timeout=120, check=True)
                if jar.is_file() and jar.stat().st_size:
                    break
            if not jar.is_file() or not jar.stat().st_size:
                jars.append({'jar': basename, 'status': 'not found'})
                continue
            with zipfile.ZipFile(jar) as archive:
                names = [n for n in archive.namelist() if re.fullmatch(r'classes(?:\d+)?\.dex', n)]
                jars.append({'jar': basename, 'dex': names})
                for name in names:
                    dex = tmp / name
                    dex.write_bytes(archive.read(name))
                    result = subprocess.run([str(dexdump), '-d', str(dex)],
                                            capture_output=True, text=True, errors='replace',
                                            timeout=300, check=True)
                    for item in selected_classes(result.stdout):
                        findings.append({'jar': basename, 'dex': name, **item})
    return {'jars': jars, 'classes': findings,
            'missing_classes': sorted(TARGETS - {item['class'] for item in findings})}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, type=Path)
    parser.add_argument('--dexdump', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    report = audit(args.image, args.dexdump)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    for item in report['classes']:
        print('::notice::NETWORKSTACK_DEX_CLASS=' + item['jar'] + ':' + item['dex'] + ':' + item['class'])
        lines = item['disassembly'].splitlines()
        for i, line in enumerate(lines):
            if re.search(r"name\s*:\s*'(?:onServiceDisconnected|onServiceConnected|maybeCrashWithTerribleFailure|startModuleService|registerNetworkStackService)'", line):
                evidence = '\n'.join(lines[i:i + 36])[:2200]
                evidence = evidence.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
                print('::notice::NETWORKSTACK_DEX_METHOD=' + item['class'] + ':' + evidence)

    print('::notice::NETWORKSTACK_DEX_MISSING=' + ','.join(report['missing_classes']))


if __name__ == '__main__':
    main()
