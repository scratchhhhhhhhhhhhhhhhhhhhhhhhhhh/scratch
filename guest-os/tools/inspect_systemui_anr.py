"""Inspect retained SystemUI ANR evidence without modifying the guest snapshot.

A trace may be a SIGQUIT sample or belong to another incident; correlation with
an event and time is required before identifying an ANR cause.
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


def related_system_server_threads(text, pattern=None):
    """Select server-side calls and same-process, same-dump lock owners."""
    out = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        cmd = re.search(r'^Cmd line: ([^\r\n]+)', process, re.M)
        if not re.match(r'^----- pid \d+ at ', process) or not cmd or cmd.group(1).strip() != 'system_server':
            continue
        process = re.split(r'(?m)^----- end ', process, maxsplit=1)[0]
        threads = re.findall(r'(?ms)^"[^"\n]+"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        selected = [thread for thread in threads if re.search(
            pattern or (r'registerReceiverWithFeature|registerReceiverInternal|BroadcastQueue|'
                        r'ActivityManagerService[.]registerReceiver|ContentService[.]registerContentObserver|'
                        r'ContentResolver[.]registerContentObserver|ObserverNode[.]addObserver'), thread)]
        if not selected:
            continue
        out.append(process.splitlines()[0] + '\nCmd line: system_server')
        pending = selected[:4]
        seen = set()
        while pending and len(seen) < 8:
            thread = pending.pop(0)
            if thread in seen:
                continue
            seen.add(thread)
            out.append(thread[:3000])
            for lock in re.findall(r'- waiting to lock <(0x[0-9a-fA-F]+)>', thread):
                owners = [t for t in threads if re.search(r'- locked <' + re.escape(lock) + r'>', t)]
                if not owners:
                    out.append('No owning thread recorded for ' + lock)
                pending.extend(owners)
    return '\n--- THREAD ---\n'.join(out)[:9000]


def task_global_lock_threads(text):
    """Report ATMS/WMS global-lock holders and waiters within each server dump."""
    out = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        cmd = re.search(r'^Cmd line: ([^\r\n]+)', process, re.M)
        if not re.match(r'^----- pid \d+ at ', process) or not cmd or cmd.group(1).strip() != 'system_server':
            continue
        process = re.split(r'(?m)^----- end ', process, maxsplit=1)[0]
        threads = re.findall(r'(?ms)^"[^"\n]+"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        chosen = [thread for thread in threads if re.search(
            r'(?:locked|waiting to lock) <0x[0-9a-fA-F]+> \(a com[.]android[.]server[.]wm[.](?:WindowManagerGlobalLock|ActivityTaskManagerGlobalLock)\)', thread)]
        if chosen:
            out.append(process.splitlines()[0] + '\nCmd line: system_server')
            out.extend(thread[:2200] for thread in chosen[:6])
    return '\n--- THREAD ---\n'.join(out)[:9000]


def binder_pool_samples(text):
    """Summarize captured Java Binder threads, not the configured pool capacity."""
    results = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        cmd = re.search(r'^Cmd line: ([^\r\n]+)', process, re.M)
        if not re.match(r'^----- pid \d+ at ', process) or not cmd or cmd.group(1).strip() != 'system_server':
            continue
        process = re.split(r'(?m)^----- end ', process, maxsplit=1)[0]
        threads = re.findall(r'(?ms)^"[^"\n]+"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        workers = [t for t in threads if re.match(r'^"(?:Binder|binder):', t)]
        blocked = [t for t in workers if re.search(r'- waiting to lock <0x[0-9a-fA-F]+>', t)]
        idle = [t for t in workers if re.search(r'IPCThreadState::(?:getAndExecuteCommand|joinThreadPool)', t) and
                not re.search(r'- waiting to lock <0x[0-9a-fA-F]+>', t)]
        results.append(f'{process.splitlines()[0]} captured_binder_threads={len(workers)} '
                       f'java_monitor_waiters={len(blocked)} apparent_idle={len(idle)} '
                       'capacity_and_exhaustion=unknown')
        for thread in blocked[:8]:
            header = thread.splitlines()[0]
            waiting = next((line.strip() for line in thread.splitlines() if '- waiting to lock ' in line), '')
            frame = next((line.strip() for line in thread.splitlines() if line.lstrip().startswith('at ')), '')
            results.append(f'{header} | {waiting} | {frame}')
    return '\n'.join(results)[:7000]


def inspect(snapshot):
    with tempfile.TemporaryDirectory(prefix='systemui-anr-') as directory:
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
        tombs.replay_journal(image)
        listing = tombs.command(image, 'ls -p /anr').stdout
        tombs.emit_notice('SYSTEMUI_TRACE_LISTING', listing[-2000:] or 'not captured')
        count = 0
        for line in sorted(listing.splitlines(), reverse=True):
            parts = line.split('/')
            if len(parts) < 7 or not re.fullmatch(r'100[0-7]{3}', parts[2]):
                continue
            name, size = parts[5], parts[6]
            if not re.fullmatch(r'(?:anr_[A-Za-z0-9_.-]+|traces[.]txt|trace_[0-9]+)', name):
                continue
            if not size.isdigit() or int(size) > tombs.MAX_FILE:
                continue
            dest = tmp / name
            tombs.command(image, f'dump /anr/{name} {dest}')
            if dest.is_file():
                text = dest.read_text(encoding='utf-8', errors='replace')
                pool = binder_pool_samples(text)
                if pool:
                    tombs.emit_notice('SYSTEMUI_TRACE_BINDER_POOL_' + name.replace('.', '_'), pool)
                locks = task_global_lock_threads(text)
                if locks:
                    tombs.emit_notice('SYSTEMUI_TRACE_TASK_LOCKS_' + name.replace('.', '_'), locks[:5000])
                summary = tombs.extract_systemui_anr_main(text)
                if summary:
                    tombs.emit_notice('SYSTEMUI_TRACE_' + name.replace('.', '_'), summary[:3500])
                    count += 1
                server = related_system_server_threads(text)
                if server:
                    tombs.emit_notice('SYSTEMUI_TRACE_SERVER_' + name.replace('.', '_'), server[:3500])
                pm_server = related_system_server_threads(
                    text, r'ComponentResolver[.]queryProviders|PermissionManagerService[.]checkUidPermission')
                if pm_server:
                    tombs.emit_notice('SYSTEMUI_TRACE_PM_SERVER_' + name.replace('.', '_'), pm_server[:7000])
                task_server = related_system_server_threads(
                    text, r'registerTaskStackListener|TaskChangeNotificationController[.]registerTaskStackListener')
                if task_server:
                    tombs.emit_notice('SYSTEMUI_TRACE_TASK_SERVER_' + name.replace('.', '_'), task_server[:5000])
        if not count:
            tombs.emit_notice('SYSTEMUI_TRACE', 'no SystemUI main stack captured')
        for name in ('nexus-events.buf', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                     'nexus-sysserver3.log', 'nexus-graphics-diag.log', 'nexus-home-trigger.log'):
            dest = tmp / name
            tombs.command(image, f'dump /{name} {dest}')
            if not dest.is_file() or dest.stat().st_size > tombs.MAX_FILE:
                continue
            text = dest.read_text(encoding='utf-8', errors='replace')
            chosen = tombs.extract_anr_events(text)
            if chosen:
                tombs.emit_notice('SYSTEMUI_ANR_EVENTS_' + name.replace('.', '_'), chosen[-3500:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    inspect(parser.parse_args().snapshot)


if __name__ == '__main__':
    main()
