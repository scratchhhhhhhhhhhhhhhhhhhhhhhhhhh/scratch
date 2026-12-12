"""Inspect exact staged libdrm binaries; disassembly is not runtime proof."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile


def run(command):
    return subprocess.run(command, capture_output=True, text=True, errors='replace', timeout=60)


def audit(images):
    results = []
    with tempfile.TemporaryDirectory(prefix='drm-audit-') as directory:
        for label, image in images:
            for path in ('/lib64/libdrm.so', '/system/lib64/libdrm.so', '/system/vendor/lib64/libdrm.so'):
                output = Path(directory) / f'{label}-{len(results)}.so'
                dump = run(['debugfs', '-R', f'dump {path} {output}', str(image)])
                if not output.is_file() or not output.stat().st_size:
                    results.append(f'{label}:{path}: unavailable ({dump.stderr.strip()[:180]})')
                    continue
                digest = hashlib.sha256(output.read_bytes()).hexdigest()
                results.append(f'{label}:{path}: sha256={digest}')
                for args in (['readelf', '-d', str(output)],
                             ['readelf', '-Ws', str(output)],
                             ['objdump', '-d', '--disassemble=drmIsMaster', str(output)],
                             ['objdump', '-d', '--disassemble=drmSetMaster', str(output)],
                             ['objdump', '-d', '--disassemble=drmAuthMagic', str(output)]):
                    report = run(args)
                    text = report.stdout
                    if args[0] == 'readelf':
                        text = '\n'.join(line for line in text.splitlines() if any(x in line for x in
                            ('SYMBOLIC', 'FLAGS', 'drmIsMaster', 'drmSetMaster', 'drmAuthMagic', 'drmIoctl')))
                    results.append(' '.join(args[:-1]) + f' rc={report.returncode}\n' + text[:9000])
    return '\n'.join(results)[:35000] + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--system', type=Path, required=True)
    parser.add_argument('--vendor', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(audit([('system', args.system), ('vendor', args.vendor)]))


if __name__ == '__main__':
    main()
