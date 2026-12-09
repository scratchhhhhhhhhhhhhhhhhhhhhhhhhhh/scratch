"""Read-only bounded graphics and contention observations from a guest snapshot.

A retained dump is a past sample, not evidence of current presentation, a
complete desktop, or the cause of any timeout. No image is mounted.
"""
import argparse
import gzip
import importlib.util
from pathlib import Path
import re
import tempfile

_spec = importlib.util.spec_from_file_location('tombstones', Path(__file__).with_name('inspect_android_tombstones.py'))
tombs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tombs)


def excerpt(text, pattern, limit=2500):
    regex = re.compile(pattern, re.I)
    lines = [line[:400] for line in text.splitlines() if regex.search(line)]
    return '\n'.join(lines[-80:])[-limit:] or 'no matching records in captured sample'


def window_excerpt(text, limit=2500):
    lines = text.splitlines()
    selected = set()
    for i, line in enumerate(lines):
        if re.search(r'(?i)mCurrentFocus|mFocusedApp|mResumedActivity|mFrozen|mDisplayFrozen', line):
            selected.add(i)
        if re.search(r'(?i)^\s*Window #\d+.*(?:QuickstepLauncher|FallbackHome|ImageWallpaper)', line):
            selected.update(range(i, min(len(lines), i + 35)))
    return '\n'.join(lines[i][:400] for i in sorted(selected))[-limit:] or 'no matching records in captured sample'


def sf_dump(text, limit=2500):
    lines = text.splitlines()
    sections = []
    capture = False
    for line in lines:
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_BEGIN', line):
            capture = True
        if capture:
            sections.append(line)
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_END', line):
            capture = False
    if not sections:
        return 'SurfaceFlinger dump not captured'
    return excerpt('\n'.join(sections),
                   r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)|power.?mode|\bDPMS\b|active.?buffer|'
                   r'alpha|QuickstepLauncher|ImageWallpaper|StatusBar|NavigationBar|'
                   r'client target|client composition|renderengine|display device|display state', limit)


def inspect(snapshot):
    with tempfile.TemporaryDirectory(prefix='graphics-snapshot-') as directory:
        tmp = Path(directory)
        image = tmp / 'data.raw'
        size = 0
        with gzip.open(snapshot, 'rb') as source, image.open('xb') as target:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > tombs.MAX_IMAGE:
                    raise ValueError('decompressed image exceeds bound')
                target.write(chunk)
        with image.open('rb') as file:
            file.seek(1080)
            if file.read(2) != b'\x53\xef':
                raise ValueError('snapshot is not ext filesystem')
        replay_note = tombs.replay_journal(image)
        texts = {}
        for name in ('nexus-hotplug.log', 'nexus-composition.log', 'nexus-user-home-0.log',
                     'nexus-user-home-30.log', 'nexus-graphics-diag.log', 'nexus-sysserver3.log',
                     'nexus-events.buf'):
            dest = tmp / name
            tombs.command(image, f'dump /{name} {dest}')
            if dest.is_file() and dest.stat().st_size <= tombs.MAX_FILE:
                texts[name] = dest.read_text(encoding='utf-8', errors='replace')
        return {
            'REPLAY': replay_note[:1000],
            'SF_HOTPLUG': sf_dump(texts.get('nexus-hotplug.log', '')),
            'SF_COMPOSITION': sf_dump(texts.get('nexus-composition.log', '')),
            'WINDOW_0': window_excerpt(texts.get('nexus-user-home-0.log', '')),
            'WINDOW_30': window_excerpt(texts.get('nexus-user-home-30.log', '')),
            'WALLPAPER': excerpt('\n'.join(texts.values()),
                r'ImageWallpaper|WallpaperManager|default.wallpaper|wallpaper.*(?:error|fail|bind|draw)'),
            'COMPOSITION': excerpt('\n'.join(texts.values()),
                r'client composition|client target|PresentDisplay|CommitFrame|atomic commit|'
                r'RenderEngine|EGL_BAD|failed to import|GRALLOC-GBM|NEXUS_(?:SF_DUMP|HOTPLUG_SF)_END'),
            'CONTENTION': excerpt('\n'.join(texts.values()),
                r'dex2oat|package.{0,25}(?:scan|verif)|broadcast.{0,25}(?:timeout|ANR)|'
                r'NEXUS_PROCS|NEXUS_DUMPSYS_END|NEXUS_LAUNCHER_GATE_RESULT'),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    for label, evidence in inspect(args.snapshot).items():
        tombs.emit_notice('GRAPHICS_' + label, evidence)


if __name__ == '__main__':
    main()
