"""Inspect the exact watchdog instruction sites in the staged diagnostic image.

This is an offline audit, not a timeout patch or proof of runtime behavior.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile


def audit(image, dexdump):
    with tempfile.TemporaryDirectory(prefix='watchdog-audit-') as td:
        tmp = Path(td)
        jar = tmp / 'services.jar'
        for path in ('/system/framework/services.jar', '/framework/services.jar'):
            subprocess.run(['debugfs', '-R', f'dump {path} {jar}', str(image)],
                           capture_output=True, text=True, timeout=120, check=True)
            if jar.is_file() and jar.stat().st_size:
                break
        if not jar.is_file() or not jar.stat().st_size:
            raise ValueError('services.jar not found')
        classes = []
        handler_classes = []
        with zipfile.ZipFile(jar) as archive:
            for name in archive.namelist():
                if not re.fullmatch(r'classes(?:\d+)?\.dex', name):
                    continue
                dex = tmp / name
                dex.write_bytes(archive.read(name))
                p = subprocess.run([str(dexdump), '-d', str(dex)], capture_output=True,
                                   text=True, errors='replace', timeout=300, check=True)
                for section in re.split(r'(?=^Class #\d+\s*-)', p.stdout, flags=re.M):
                    if "Class descriptor  : 'Lcom/android/server/Watchdog$HandlerChecker;'" in section:
                        current = ''
                        handler_lines = []
                        supplementary = []
                        for line in section.splitlines():
                            match = re.search(r"name\s*:\s*'([^']+)'", line)
                            if match:
                                current = match.group(1)
                            if current == 'getCompletionStateLocked' and ('|' in line or 'registers' in line or 'ins' in line or 'outs' in line):
                                handler_lines.append(line)
                            if current in ('<init>', 'isOverdueLocked') and ('|' in line or 'registers' in line or 'ins' in line or 'outs' in line):
                                supplementary.append(current + ': ' + line)
                        handler_classes.append({'dex': name, 'methods': handler_lines, 'supplementary': supplementary})
                    if "Class descriptor  : 'Lcom/android/server/Watchdog;'" not in section:
                        continue
                    matches = []
                    run_lines = []
                    current_method = ''
                    for line in section.splitlines():
                        m = re.search(r"name\s*:\s*'([^']+)'", line)
                        if m:
                            current_method = m.group(1)
                        if current_method == 'run' and re.search(r'\|[0-9a-f]+:', line):
                            run_lines.append(line.strip())
                        if ('const-wide' in line or re.search(r'(?i)ea60|7530|60000|30000', line)):
                            matches.append(current_method + ': ' + line.strip())
                    classes.append({'dex': name, 'literal_sites': matches[:45], 'run_instructions': run_lines,
                                    'class_size': len(section)})
        if len(classes) != 1:
            raise ValueError('expected one Watchdog class; found ' + str(len(classes)))
        if len(handler_classes) != 1:
            raise ValueError('expected one Watchdog HandlerChecker class; found ' + str(len(handler_classes)))
        classes[0]['handler_checker'] = handler_classes[0]
        return classes[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--dexdump', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--require-patched', action='store_true')
    args = parser.parse_args()
    report = audit(args.image, args.dexdump)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    if args.require_patched:
        sites = report['literal_sites']
        checker = report['handler_checker']['methods']
        for value in ('493e0', '249f0'):
            if sum('const-wide/32' in line and bool(re.search(r'(?i)#0*' + value + r'\b', line))
                   for line in checker) != 1:
                raise ValueError('dexdump did not confirm HandlerChecker timeout ' + value)
        if any('mWaitMax' in line for line in checker):
            raise ValueError('HandlerChecker completion still reads mWaitMax')
        constructor = [line for line in report['handler_checker']['supplementary']
                       if line.startswith('<init>:') and '|' in line and ' // ' in line]
        stores = [i for i, line in enumerate(constructor) if 'iput-wide' in line and 'mWaitMax' in line]
        if len(stores) != 1 or stores[0] == 0:
            raise ValueError('HandlerChecker constructor mWaitMax store missing')
        store = constructor[stores[0]]
        previous = constructor[stores[0] - 1]
        src = re.search(r'iput-wide\s+(v\d+)', store)
        const = re.search(r'const-wide/32\s+(v\d+).*#0*493e0\b', previous, re.I)
        if not src or not const or src.group(1) != const.group(1):
            raise ValueError('HandlerChecker constructor does not store 300000ms')
        overdue = [line for line in report['handler_checker']['supplementary']
                   if line.startswith('isOverdueLocked:')]
        instructions = [line for line in overdue if re.search(r'\|[0-9a-f]+:', line)]
        if (len(instructions) != 2 or
                not re.search(r'const/4\s+(v\d+),\s*#(?:int )?0\b', instructions[0]) or
                not re.search(r'return\s+v0\b', instructions[1]) or
                not re.search(r'const/4\s+v0,', instructions[0])):
            raise ValueError('dexdump did not confirm overdue always returns false')
        run = report['run_instructions']
        if not run or any(re.search(r'invoke-.*(?:killProcess|(?:java/lang/)?System[;.>:-]+exit)', line) for line in run):
            raise ValueError('Watchdog.run termination invocation remains or method is absent')
        for method in ('<init>', 'addThread'):
            if sum(line.startswith(method + ':') and re.search(r'(?i)#0*493e0\b', line)
                   and 'const-wide/32' in line for line in sites) != 1:
                raise ValueError('dexdump did not confirm 300000ms timeout in ' + method)
        if not any(line.startswith('run:') and 'const-wide/16' in line and
                   re.search(r'(?i)#(?:int )?30000\b|#0*7530\b', line) for line in sites):
            raise ValueError('dexdump did not confirm unchanged 30000ms check interval')


if __name__ == '__main__':
    main()
