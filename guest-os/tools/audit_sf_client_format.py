"""Offline identification of client-target format paths, never a binary patch."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import tempfile


def select_functions(text):
    """Keep matching disassembled function blocks, bounded; no runtime inference."""
    blocks = re.split(r'(?m)(?=^[0-9a-f]+ <[^\n]+>:$)', text)
    pattern = re.compile(r'RenderSurface::(?:initialize|setBufferPixelFormat)|getClientTargetSupport', re.I)
    found = [block[:10000] for block in blocks if pattern.search(block.split('\n', 1)[0])]
    return '\n'.join(found)[:20000] or 'No matching exported function body found; stripped or inlined code is unknown.'


def audit(image):
    with tempfile.TemporaryDirectory(prefix='sf-format-') as tmp:
        target = Path(tmp) / 'libsurfaceflinger.so'
        for path in ('/system/lib64/libsurfaceflinger.so', '/lib64/libsurfaceflinger.so'):
            subprocess.run(['debugfs', '-R', f'dump {path} {target}', str(image)], capture_output=True, timeout=60, check=False)
            if target.is_file() and target.stat().st_size:
                break
        if not target.is_file() or not target.stat().st_size:
            return 'libsurfaceflinger.so not extracted; format path unknown.'
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        result = subprocess.run(['objdump', '-d', '-C', str(target)], capture_output=True, text=True, check=True, timeout=180)
        return f'SF client format offline ELF SHA256={digest}; runtime use not established.\n' + select_functions(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(audit(args.image))


if __name__ == '__main__':
    main()
