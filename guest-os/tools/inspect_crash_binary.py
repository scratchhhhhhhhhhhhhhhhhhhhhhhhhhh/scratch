"""Offline symbol lookup for the retained 49836268349 graphics crash.

Candidate stack words or object pointers are not an unwound stack, proof of JIT
ownership, or proof of why a memory address was invalid.
"""
import hashlib
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile

spec = importlib.util.spec_from_file_location('replay', Path(__file__).with_name('audit_permission_replay.py'))
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


def exactly_one(root, name):
    matches = list(Path(root).rglob(name))
    if len(matches) != 1:
        raise ValueError(f'expected one {name}, got {len(matches)}')
    return matches[0]


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, errors='replace', timeout=120).stdout


def emit(label, text):
    print('::notice::' + label + '=' + text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A'), flush=True)


def inspect(disk, evidence):
    disk = exactly_one(disk, 'phase3-guest.zlag')
    layout = exactly_one(evidence, 'disk-layout.json')
    with tempfile.TemporaryDirectory(prefix='sf-binary-') as directory:
        root = Path(directory)
        for partition, path in [('system', '/system/vendor/lib64/egl/libGLESv2_swiftshader.so'),
                                ('vendor', '/lib64/egl/libGLESv2_swiftshader.so')]:
            image = root / (partition + '.img')
            digest = replay.extract_partition(disk, layout, image, partition)
            if partition == 'system':
                probes = []
                for guest in ('/system/bin/strace', '/system/bin/simpleperf', '/system/bin/perf', '/system/bin/debuggerd', '/system/bin/toybox'):
                    stat = subprocess.run(['debugfs', '-R', 'stat ' + guest, str(image)], capture_output=True, text=True, errors='replace', timeout=30)
                    probes.append(guest + ': ' + ('present' if 'Inode:' in stat.stdout else 'not present or unavailable'))
                emit('CRASH_TOOL_INVENTORY', '; '.join(probes) + '; offline existence only, permissions and runtime support unverified')
                tracer = root / 'strace-bin'
                subprocess.run(['debugfs', '-R', f'dump /system/bin/strace {tracer}', str(image)], capture_output=True, timeout=120, check=True)
                if tracer.is_file() and tracer.stat().st_size:
                    strings = run('strings', str(tracer)).splitlines()
                    options = [line for line in strings if any(term in line.lower() for term in ('stack trace', 'stack-trace', 'stacktrace', 'decode-fds', 'print-path', '--help', 'mmap'))]
                    emit('CRASH_STRACE_STATIC', 'sha256=' + hashlib.sha256(tracer.read_bytes()).hexdigest() + '\n' + '\n'.join(options[:35]) + '\nStatic strings only; options and runtime support unverified')
            binary = root / (partition + '.so')
            subprocess.run(['debugfs', '-R', f'dump {path} {binary}', str(image)], capture_output=True, timeout=120, check=True)
            image.unlink()
            if not binary.is_file() or binary.stat().st_size == 0:
                emit('CRASH_BINARY_' + partition.upper(), f'{path} unavailable; partition sha256={digest}')
                continue
            notes = run('readelf', '-n', str(binary))
            build = re.search(r'Build ID: ([0-9a-f]+)', notes)
            if not build or build.group(1) != '16bca7672b54562ff62f18669fbaf9b8':
                emit('CRASH_BINARY_' + partition.upper(), f'build ID mismatch: {build.group(1) if build else "missing"}; partition sha256={digest}')
                continue
            # Object word at RBX points to this image; a raw stack word also
            # lands here. Mapping and load bias are from the retained tombstone.
            symbols = run('nm', '-D', '-n', '-C', str(binary))
            entries = []
            for line in symbols.splitlines():
                match = re.match(r'^([0-9a-fA-F]+)\s+\w\s+(.+)$', line)
                if match:
                    entries.append((int(match.group(1), 16), match.group(2)))
            findings = []
            for label, address in [('object_word', 0x128b070), ('stack_word', 0x5330f0)]:
                nearest = sorted((a, n) for a, n in entries if a <= address)[-3:]
                findings.append(f'{label} offset=0x{address:x}; nearest exported symbols=' + repr([(hex(a), n) for a, n in nearest]))
                findings.append('addr2line: ' + run('addr2line', '-C', '-f', '-e', str(binary), hex(address)).strip())
            # RBX's first word pointed into read-only SwiftShader data. ELF
            # relocation records and static symbols may identify that table;
            # this does not prove that the anonymous instruction belongs to it.
            try:
                all_symbols = run('nm', '-n', '-C', str(binary))
                static = []
                for line in all_symbols.splitlines():
                    match = re.match(r'^([0-9a-fA-F]+)\s+\w\s+(.+)$', line)
                    if match and abs(int(match.group(1), 16) - 0x128b070) <= 4096:
                        static.append(line)
                findings.append('nearby static symbols: ' + repr(static[:20]))
            except subprocess.CalledProcessError:
                findings.append('static symbols unavailable')
            relocs = run('readelf', '-rW', str(binary))
            nearby = []
            for line in relocs.splitlines():
                match = re.match(r'^\s*([0-9a-fA-F]{8,16})\s', line)
                if match and abs(int(match.group(1), 16) - 0x128b070) <= 128:
                    nearby.append(line[:300])
            findings.append('nearby relocations: ' + repr(nearby[:30]))
            sha = hashlib.sha256(binary.read_bytes()).hexdigest()
            emit('CRASH_BINARY_' + partition.upper(), f'{path}; build_id={build.group(1)}; sha256={sha}; partition sha256={digest}\n' + '\n'.join(findings) + '\nNearest symbols may be unrelated; raw stack values and object pointers do not establish code ownership.')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('usage: inspect_crash_binary.py DISK_DIR EVIDENCE_DIR')
    inspect(sys.argv[1], sys.argv[2])
