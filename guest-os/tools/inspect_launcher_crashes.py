"""Inspect retained launcher crashes in a disposable Android data snapshot.

DropBox, tombstones, and log buffers can be incomplete or from different times.
Only records explicitly identifying the launcher are reported as its crashes.
"""
import argparse
import gzip
import importlib.util
from pathlib import Path
import re
import tempfile

spec = importlib.util.spec_from_file_location('tombstones', Path(__file__).with_name('inspect_android_tombstones.py'))
tombs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tombs)


def dropbox_files(listing):
    selected = []
    for line in listing.splitlines():
        parts = line.split('/')
        if len(parts) < 7:
            continue
        _, inode, mode, _, _, name, size = parts[:7]
        if (inode.isdigit() and re.fullmatch(r'100[0-7]{3}', mode)
                and re.fullmatch(r'(?:system_app|data_app|system_server)_(?:crash|native_crash)@[0-9]+\.txt(?:\.gz)?', name)
                and size.isdigit() and 0 < int(size) <= tombs.MAX_FILE):
            selected.append(name)
    return sorted(selected, reverse=True)[:64]


def launcher_blocks(text):
    blocks = []
    for block in re.split(r'(?=^FATAL EXCEPTION:|^Process: |^Cmdline: )', text, flags=re.M):
        if re.search(r'(?m)^(?:Process:|Cmdline:)\s*com[.]android[.]launcher3(?:\s|,|$)', block):
            blocks.append(block[:5000])
    return '\n---\n'.join(blocks)[:7000]


def launcher_main_stacks(text):
    """Select launcher main threads and same-process Java monitor owners."""
    output = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        if not re.match(r'^----- pid \d+ at ', process):
            continue
        cmd = re.search(r'^Cmd line: ([^\r\n]+)', process, re.M)
        if not cmd or cmd.group(1).strip() != 'com.android.launcher3':
            continue
        process = re.split(r'(?m)^----- end ', process, maxsplit=1)[0]
        threads = re.findall(r'(?ms)^"[^"\n]+"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        main = next((thread for thread in threads if thread.startswith('"main"')), None)
        if not main:
            continue
        output.append(process.splitlines()[0] + '\nCmd line: com.android.launcher3')
        output.append(main[:5000])
        render = next((thread for thread in threads if thread.startswith('"RenderThread"')), None)
        output.append(render[:3500] if render else 'RenderThread not captured in this process sample')
        for lock in re.findall(r'- waiting to lock <(0x[0-9a-fA-F]+)>', main):
            owners = [thread for thread in threads if re.search(r'- locked <' + re.escape(lock) + r'>', thread)]
            output.extend(owner[:2000] for owner in owners[:2])
            if not owners:
                output.append('No same-process owner recorded for ' + lock)
    return '\n--- THREAD ---\n'.join(output)[:12000]


def launcher_render_stacks(text):
    """Keep only RenderThread from launcher processes, never another PID."""
    output = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        if not re.match(r'^----- pid \d+ at ', process):
            continue
        cmd = re.search(r'^Cmd line: ([^\r\n]+)', process, re.M)
        if not cmd or cmd.group(1).strip() != 'com.android.launcher3':
            continue
        process = re.split(r'(?m)^----- end ', process, maxsplit=1)[0]
        render = re.search(r'(?ms)^"RenderThread"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        output.append(process.splitlines()[0] + '\n' + (render.group(0)[:3500] if render else 'RenderThread not captured'))
    return '\n---\n'.join(output)[:7000]


def anr_files(listing):
    files = []
    for line in listing.splitlines():
        parts = line.split('/')
        if len(parts) < 7:
            continue
        _, inode, mode, _, _, name, size = parts[:7]
        if (inode.isdigit() and re.fullmatch(r'100[0-7]{3}', mode)
                and re.fullmatch(r'(?:anr_[A-Za-z0-9_.-]+|traces[.]txt|trace_[0-9]+)', name)
                and size.isdigit() and 0 < int(size) <= tombs.MAX_FILE):
            files.append(name)
    return sorted(files, reverse=True)[:64]


def inspect(snapshot):
    with tempfile.TemporaryDirectory(prefix='launcher-crashes-') as directory:
        tmp = Path(directory)
        image = tmp / 'data.raw'
        with gzip.open(snapshot, 'rb') as source, image.open('xb') as target:
            size = 0
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > tombs.MAX_IMAGE:
                    raise ValueError('decompressed image exceeds bound')
                target.write(chunk)
        with image.open('rb') as file:
            file.seek(1080)
            if file.read(2) != b'\x53\xef':
                raise ValueError('snapshot is not ext filesystem')
        tombs.replay_journal(image)
        traces = anr_files(tombs.command(image, 'ls -p /anr').stdout)
        trace_count = 0
        for i, name in enumerate(traces):
            dest = tmp / f'trace-{i}'
            tombs.command(image, f'dump /anr/{name} {dest}')
            if not dest.is_file() or dest.stat().st_size > tombs.MAX_FILE:
                continue
            text = dest.read_text(encoding='utf-8', errors='replace')
            render = launcher_render_stacks(text)
            if render:
                tombs.emit_notice(f'LAUNCHER_RENDER_TRACE_{i}', name + '\n' + render)
            selected = launcher_main_stacks(text)
            if selected:
                trace_count += 1
                tombs.emit_notice(f'LAUNCHER_ANR_TRACE_{i}', name + '\n' + selected)
        tombs.emit_notice('LAUNCHER_ANR_TRACE_SCOPE', f'{trace_count} launcher main and RenderThread stack samples; incident correlation is not automatic')
        listing = tombs.command(image, 'ls -p /system/dropbox').stdout
        names = dropbox_files(listing)
        tombs.emit_notice('LAUNCHER_DROPBOX_LIST', '\n'.join(names) or 'no bounded crash entries found')
        found = 0
        for i, name in enumerate(names):
            dest = tmp / f'entry-{i}'
            tombs.command(image, f'dump /system/dropbox/{name} {dest}')
            if not dest.is_file() or dest.stat().st_size > tombs.MAX_FILE:
                continue
            if name.endswith('.gz'):
                with gzip.open(dest, 'rb') as source:
                    data = source.read(tombs.MAX_FILE + 1)
                if len(data) > tombs.MAX_FILE:
                    continue
            else:
                data = dest.read_bytes()
            evidence = launcher_blocks(data.decode('utf-8', errors='replace'))
            if evidence:
                found += 1
                tombs.emit_notice(f'LAUNCHER_DROPBOX_{i}', name + '\n' + evidence)
        tombs.emit_notice('LAUNCHER_DROPBOX_SCOPE', f'{found} explicitly identified launcher records; absence is not proof of no crash')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    inspect(parser.parse_args().snapshot)


if __name__ == '__main__':
    main()
