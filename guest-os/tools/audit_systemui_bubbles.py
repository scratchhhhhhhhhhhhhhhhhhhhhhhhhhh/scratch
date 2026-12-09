"""Read-only audit of SystemUI bubble configuration and DEX in a guest image.

This records exact image artifacts, not runtime causation. It never modifies the
image or the APK, and a missing resource or class is not a successful bypass.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

TARGETS = {
    'Lcom/android/systemui/keyguard/KeyguardService;': {'<init>', 'onCreate'},
    'Lcom/android/systemui/keyguard/KeyguardViewMediator;': {'onSystemReady'},
    'Lcom/android/systemui/keyguard/KeyguardService$1;': {'onSystemReady'},
    'Lcom/android/systemui/SystemUIApplication;': {'startServicesIfNeeded'},
    'Lcom/android/systemui/SystemUIFactory;': {'getSystemUIServiceComponents'},
    'Lcom/android/systemui/ImageWallpaper;': {'onCreate', 'onCreateEngine'},
    'Lcom/android/systemui/util/magnetictarget/MagnetizedObject$Companion;': {'initHapticSettingObserver'},
    'Lcom/android/systemui/statusbar/policy/BatteryControllerImpl;': {'init'},
    'Lcom/android/systemui/bubbles/BubbleDataRepository;': {'<init>'},
    'Lcom/android/systemui/bubbles/dagger/BubbleModule;': {'newBubbleController'},
    'Lcom/android/systemui/bubbles/dagger/BubbleModule_NewBubbleControllerFactory;': {'get', 'provideInstance', 'newBubbleController'},
}
APK_DIRECTORIES = ('/priv-app/SystemUI', '/system/priv-app/SystemUI',
                   '/system_ext/priv-app/SystemUI', '/system/system_ext/priv-app/SystemUI')


def select_methods(lines):
    """Extract only target method blocks; ignore arbitrary APK or log text."""
    current_class = None
    current_method = None
    method = []
    result = []
    def finish():
        nonlocal method
        if current_class in TARGETS and current_method in TARGETS[current_class]:
            text = ''.join(method)
            result.append({'class': current_class, 'method': current_method,
                           'disassembly': text[:14000], 'truncated': len(text) > 14000})
        method = []
    for line in lines:
        if re.match(r'^Class #\d+\s*-', line):
            finish()
            current_class, current_method = None, None
        match = re.search(r"Class descriptor\s*:\s*'([^']+)'", line)
        if match:
            current_class = match.group(1)
        match = re.match(r"\s*name\s*:\s*'([^']+)'", line)
        if match:
            finish()
            current_method = match.group(1)
        if current_class in TARGETS and current_method in TARGETS[current_class]:
            if sum(map(len, method)) < 15000:
                method.append(line)
    finish()
    return result


def select_bubble_resources(text):
    lines = text.splitlines()
    chosen = set()
    for i, line in enumerate(lines):
        if re.search(r'(?i)config_[A-Za-z0-9_]*bubbles?|bubbles?_enabled', line):
            chosen.update(range(i, min(len(lines), i + 3)))
    return '\n'.join(lines[i][:400] for i in sorted(chosen))[:12000]


def select_startup_resources(text):
    """Retain complete resource blocks, not adjacent unrelated entries."""
    lines = text.splitlines()
    selected = []
    header = re.compile(r'^\s*resource\s+0x[0-9a-f]+\s+', re.I)
    relevant = re.compile(r'(?:array/config_systemUIServiceComponents(?:PerUser)?|'
                          r'bool/config_enableKeyguardService|'
                          r'bool/config_[A-Za-z0-9_]*(?:bluetooth|carrier|mobile|network|cast))\b', re.I)
    starts = [i for i, line in enumerate(lines) if header.search(line)]
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        if relevant.search(lines[start]):
            selected.extend(line[:400] for line in lines[start:min(end, start + 60)])
    return '\n'.join(selected)[:16000]


def find_apk(image, directory):
    for guest_dir in APK_DIRECTORIES:
        listing = subprocess.run(['debugfs', '-R', f'ls -p {guest_dir}', str(image)],
                                 capture_output=True, text=True, timeout=30, check=True).stdout
        for line in listing.splitlines():
            parts = line.split('/')
            if len(parts) < 7 or not re.fullmatch(r'100[0-7]{3}', parts[2]):
                continue
            name, size = parts[5], parts[6]
            if not re.fullmatch(r'[A-Za-z0-9_.-]+[.]apk', name) or not size.isdigit() or int(size) > 256 * 1024 * 1024:
                continue
            apk = directory / 'systemui.apk'
            subprocess.run(['debugfs', '-R', f'dump {guest_dir}/{name} {apk}', str(image)],
                           capture_output=True, text=True, timeout=120, check=True)
            if apk.is_file() and apk.stat().st_size == int(size):
                return guest_dir + '/' + name, apk
    return None, None


def audit(image, dexdump, aapt):
    with tempfile.TemporaryDirectory(prefix='systemui-audit-') as directory:
        tmp = Path(directory)
        guest, apk = find_apk(image, tmp)
        if apk is None:
            return {'status': 'SystemUI APK not found', 'methods': [], 'bubble_resources': ''}
        report = {'status': 'ok', 'apk': guest, 'apk_sha256': hashlib.sha256(apk.read_bytes()).hexdigest(),
                  'methods': [], 'bubble_resources': '', 'dex_files': []}
        resources = subprocess.run([str(aapt), 'dump', '--values', 'resources', str(apk)],
                                   capture_output=True, text=True, errors='replace', timeout=180, check=True)
        report['bubble_resources'] = select_bubble_resources(resources.stdout)
        report['startup_resources'] = select_startup_resources(resources.stdout)
        report['framework_bubble_resources'] = None
        for guest_framework in ('/framework/framework-res.apk', '/system/framework/framework-res.apk'):
            framework = tmp / 'framework-res.apk'
            subprocess.run(['debugfs', '-R', f'dump {guest_framework} {framework}', str(image)],
                           capture_output=True, text=True, timeout=120, check=True)
            if framework.is_file() and framework.stat().st_size:
                data = subprocess.run([str(aapt), 'dump', 'resources', str(framework)],
                                      capture_output=True, text=True, errors='replace', timeout=180, check=True)
                report['framework_bubble_resources'] = select_bubble_resources(data.stdout)
                break
        with zipfile.ZipFile(apk) as archive:
            for entry in archive.infolist():
                if not re.fullmatch(r'classes(?:\d+)?[.]dex', entry.filename):
                    continue
                if entry.file_size > 128 * 1024 * 1024:
                    raise ValueError('SystemUI DEX exceeds audit bound')
                report['dex_files'].append(entry.filename)
                dex = tmp / entry.filename
                dex.write_bytes(archive.read(entry))
                output = tmp / 'disassembly.txt'
                with output.open('w', encoding='utf-8') as stream:
                    subprocess.run([str(dexdump), '-d', str(dex)], stdout=stream,
                                   stderr=subprocess.PIPE, timeout=300, check=True)
                with output.open(encoding='utf-8', errors='replace') as stream:
                    for method in select_methods(stream):
                        report['methods'].append({'dex': entry.filename, **method})
    report['missing_classes'] = sorted(set(TARGETS) - {entry['class'] for entry in report['methods']})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, type=Path)
    parser.add_argument('--dexdump', required=True, type=Path)
    parser.add_argument('--aapt', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    report = audit(args.image, args.dexdump, args.aapt)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print('::notice::SYSTEMUI_AUDIT_STATUS=' + report['status'], flush=True)
    print('::notice::SYSTEMUI_AUDIT_APK_SHA256=' + report.get('apk_sha256', 'unavailable'), flush=True)
    print('::notice::SYSTEMUI_AUDIT_CLASSES=' + ','.join(sorted({entry['class'] for entry in report['methods']})), flush=True)


if __name__ == '__main__':
    main()
