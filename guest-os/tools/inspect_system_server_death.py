"""Inspect retained disposable-guest server death evidence; never infer cause.

Snapshots may contain historical files from earlier warm boots. Journal replay is
on a temporary copy only; log ordering across files is not guaranteed.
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


def dropbox_names(listing):
    result = []
    for line in listing.splitlines():
        parts = line.split('/')
        if len(parts) < 7:
            continue
        _, inode, mode, _, _, name, size = parts[:7]
        if (inode.isdigit() and re.fullmatch(r'100[0-7]{3}', mode)
                and re.fullmatch(r'system_server_(?:crash|anr|watchdog|native_crash)@[0-9]+[.]txt(?:[.]gz)?', name)
                and size.isdigit() and 0 < int(size) <= tombs.MAX_FILE):
            result.append(name)
    return sorted(set(result), key=lambda name: int(name.split('@')[1].split('.')[0]), reverse=True)[:24]


def contexts(text):
    lines = text.splitlines()
    matches = []
    pattern = re.compile(r'(?i)WATCHDOG KILLING|system_server_watchdog|'
                         r'system_server.*(?:fatal|crash|died|dead|kill|sig(?:abrt|segv|bus)|exit)|'
                         r'(?:fatal|crash|died|dead|kill|sig(?:abrt|segv|bus)).{0,100}system_server|'
                         r'System zygote died|DeadSystemException|am_proc_died.*system|'
                         r'FATAL EXCEPTION IN SYSTEM PROCESS')
    for i, line in enumerate(lines):
        if pattern.search(line):
            matches.append('\n'.join(x[:500] for x in lines[max(0, i-5):min(len(lines), i+12)]))
    return '\n---\n'.join(matches[-4:])[-10000:] or 'no matching death context retained'


def primary_cause_context(text):
    """Prioritize explicit server/zygote failures before downstream client deaths."""
    lines = text.splitlines()
    cause = re.compile(r'(?i)WATCHDOG KILLING|FATAL EXCEPTION IN SYSTEM PROCESS|'
                       r'system.server.*(?:has terminated|has died|fatal|sig(?:abrt|segv)|killed)|'
                       r'Exit zygote because|system_server_watchdog')
    indices = [i for i, line in enumerate(lines) if cause.search(line)]
    if not indices:
        return contexts(text)
    return '\n---\n'.join('\n'.join(row[:500] for row in lines[max(0, i-5):i+12])
                          for i in indices[:4])[:10000]



def watchdog_log_context(text):
    """Return nearby Watchdog lines around a kill, retaining PID and timestamps."""
    lines = text.splitlines()
    indices = [i for i, line in enumerate(lines) if 'WATCHDOG KILLING SYSTEM PROCESS' in line]
    if not indices:
        return 'no watchdog kill in bounded transition log'
    selected = []
    for i in indices[:2]:
        selected.extend(line[:700] for line in lines[max(0, i - 150):min(len(lines), i + 100)]
                        if re.search(r'\bWatchdog:', line))
    return '\n'.join(selected)[-20000:] or 'watchdog context not captured'


def memory_context(text):
    """Keep memory readbacks and OOM/LMKD records, not an absence claim."""
    pattern = re.compile(r'(?i)NEXUS_MEMORY_|NEXUS_OOM_|NEXUS_LMKD_|'
                         r'^\s*(?:MemTotal|MemFree|MemAvailable|SwapTotal|SwapFree):|'
                         r'^\s*(?:oom|oom_kill|pgscan|pswp)\w*\s|'
                         r'out of memory|oom.kill|killed process|lowmemorykiller|lmkd|invoked oom|'
                         r'^some avg|^full avg')
    selected = [line[:500] for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(selected[-80:])[:7000] or 'no memory/OOM sample captured; absence is inconclusive'


def watchdog_ui_stacks(text):
    """Extract android.ui and monitor owners only from each system-server dump."""
    out = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        if not re.match(r'^----- pid \d+ at ', process):
            continue
        cmd = re.search(r'^Cmd line: ([^\r\n]+)', process, re.M)
        if not cmd or cmd.group(1).strip() != 'system_server':
            continue
        process = re.split(r'(?m)^----- end ', process, maxsplit=1)[0]
        threads = re.findall(r'(?ms)^"[^"\n]+"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        selected = [t for t in threads if t.startswith('"android.ui"')]
        if not selected:
            continue
        out.append(process.splitlines()[0])
        selected.extend(t for t in threads if t.startswith('"RenderThread"'))
        seen = set()
        while selected and len(seen) < 5:
            thread = selected.pop(0)
            if thread in seen:
                continue
            seen.add(thread)
            out.append(thread[:3500])
            for lock in re.findall(r'- waiting to lock <(0x[0-9a-fA-F]+)>', thread):
                owners = [t for t in threads if re.search(r'- locked <' + re.escape(lock) + r'>', t)]
                if owners:
                    selected.extend(owners[:2])
                else:
                    out.append('Owner not captured for ' + lock)
    return '\n--- THREAD ---\n'.join(out)[:9000] or 'android.ui thread not captured in system_server trace'



def watchdog_main_dependency(text):
    """Report main, UI and their monitor dependencies within each captured PID.

    A wait() releases its monitor; only '- waiting to lock' implies monitor
    contention. Handler.runWithScissors waits for work, not a lock owner.
    """
    out = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        if not re.match(r'^----- pid \d+ at ', process):
            continue
        cmd = re.search(r'^Cmd line: ([^\r\n]+)', process, re.M)
        if not cmd or cmd.group(1).strip() != 'system_server':
            continue
        process = re.split(r'(?m)^----- end ', process, maxsplit=1)[0]
        threads = re.findall(r'(?ms)^"[^"\n]+"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        selected = [t for t in threads if t.startswith(('"main"', '"android.ui"'))]
        if not selected:
            continue
        out.append(process.splitlines()[0])
        seen = set()
        while selected and len(seen) < 8:
            thread = selected.pop(0)
            if thread in seen:
                continue
            seen.add(thread)
            out.append(thread[:5000])
            for lock in re.findall(r'- waiting to lock <(0x[0-9a-fA-F]+)>', thread):
                owners = [t for t in threads if re.search(r'- locked <' + re.escape(lock) + r'>', t)]
                if owners:
                    selected.extend(owners[:2])
                else:
                    out.append('Monitor owner not captured for ' + lock)
        out.append('A waiting-on monitor is not evidence of its owner; correlate sample time and PID.')
    return '\n--- THREAD ---\n'.join(out)[:18000] or 'main/UI threads not captured in system_server trace'


def inspect_ui_traces(image, tmp):
    # Include bounded ANR/SIGQUIT trace files, but preserve their timestamps:
    # they are samples and may predate the watchdog or be from older boots.
    listing = tombs.command(image, 'ls -p /anr').stdout
    trace_names = []
    for line in listing.splitlines():
        parts = line.split('/')
        if len(parts) < 7:
            continue
        _, inode, mode, _, _, name, file_size = parts[:7]
        if (inode.isdigit() and re.fullmatch(r'100[0-7]{3}', mode)
                and re.fullmatch(r'(?:anr_[A-Za-z0-9_.-]+|traces[.]txt|trace_[0-9]+)', name)
                and file_size.isdigit() and 0 < int(file_size) <= tombs.MAX_FILE):
            trace_names.append(name)
    emitted = 0
    for index, name in enumerate(sorted(set(trace_names), reverse=True)[:32]):
        dest = tmp / f'trace-{index}'
        tombs.command(image, f'dump /anr/{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > tombs.MAX_FILE:
            continue
        text = dest.read_text(encoding='utf-8', errors='replace')
        dependency = watchdog_main_dependency(text)
        if dependency != 'main/UI threads not captured in system_server trace':
            for part in range(0, len(dependency), 3000):
                tombs.emit_notice(f'SERVER_MAIN_DEPENDENCY_{index}_{part // 3000}', name + '\n' + dependency[part:part+3000])
        ui = watchdog_ui_stacks(text)
        if ui == 'android.ui thread not captured in system_server trace':
            continue
        emitted += 1
        for part in range(0, len(ui), 3000):
            tombs.emit_notice(f'SERVER_DEATH_ANR_UI_{index}_{part // 3000}', name + '\n' + ui[part:part+3000])
        if emitted >= 8:
            break
    if not emitted:
        tombs.emit_notice('SERVER_DEATH_ANR_UI_NONE', 'No matching bounded samples captured')


def inspect(snapshot, trace_only=False):
    with tempfile.TemporaryDirectory(prefix='system-server-death-') as directory:
        tmp = Path(directory)
        image = tmp / 'data.raw'
        size = 0
        with gzip.open(snapshot, 'rb') as src, image.open('xb') as dst:
            while chunk := src.read(1024 * 1024):
                size += len(chunk)
                if size > tombs.MAX_IMAGE:
                    raise ValueError('decompressed image exceeds bound')
                dst.write(chunk)
        with image.open('rb') as f:
            f.seek(1080)
            if f.read(2) != b'\x53\xef':
                raise ValueError('snapshot is not ext filesystem')
        replay = tombs.replay_journal(image)
        if trace_only:
            inspect_ui_traces(image, tmp)
            return
        # Boot ID lives on the data snapshot; corroborate with current serial.
        # Transition captures retain epoch/PID and are not proof of causality.
        marker_file = tmp / 'current-boot-id'
        tombs.command(image, f'dump /nexus-current-boot.id {marker_file}')
        marker = marker_file.read_text(errors='replace').strip() if marker_file.is_file() else ''
        valid_marker = bool(re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', marker))
        trigger = tmp / 'watchdog-trigger'
        tombs.command(image, f'dump /nexus-watchdog-trigger.log {trigger}')
        trigger_text = trigger.read_text(errors='replace') if trigger.is_file() and trigger.stat().st_size <= tombs.MAX_FILE else ''
        if valid_marker and trigger_text.startswith(f'NEXUS_WATCHDOG_TRIGGER_BEGIN boot_id={marker} '):
            tombs.emit_notice('SERVER_WATCHDOG_TRIGGER', trigger_text[:7000])
        else:
            tombs.emit_notice('SERVER_WATCHDOG_TRIGGER', 'trigger not captured for this boot; watchdog-time stack unknown')
        for index, name in enumerate(('nexus-server-lifecycle.log', *(f'nexus-server-change-{i}.log' for i in range(1, 5)))):
            dest = tmp / f'lifecycle-{index}'
            tombs.command(image, f'dump /{name} {dest}')
            text = dest.read_text(errors='replace') if dest.is_file() and dest.stat().st_size <= tombs.MAX_FILE else ''
            first = text.splitlines()[0] if text else ''
            if not valid_marker or f'boot_id={marker}' not in first:
                tombs.emit_notice(f'SERVER_LIFECYCLE_{index}', name + ': boot ID missing or mismatched; not attributed')
                continue
            if index > 0:
                tombs.emit_notice(f'SERVER_MEMORY_{index}', first + '\n' + memory_context(text))
                watchdog = watchdog_log_context(text)
                for part in range(0, len(watchdog), 3000):
                    tombs.emit_notice(f'SERVER_WATCHDOG_LOG_{index}_{part // 3000}', first + '\n' + watchdog[part:part+3000])
            selected = text[:7000] if index == 0 else first + '\n' + primary_cause_context(text)
            for part in range(0, min(len(selected), 9000), 3000):
                tombs.emit_notice(f'SERVER_LIFECYCLE_{index}_{part // 3000}', name + '\n' + selected[part:part + 3000])
        listing = tombs.command(image, 'ls -p /system/dropbox').stdout
        names = dropbox_names(listing)
        tombs.emit_notice('SERVER_DEATH_DROPBOX_LIST', '\n'.join(names) or 'no matching bounded entries; absence is inconclusive')
        for index, name in enumerate(names):
            dest = tmp / f'entry-{index}'
            tombs.command(image, f'dump /system/dropbox/{name} {dest}')
            if not dest.is_file() or dest.stat().st_size > tombs.MAX_FILE:
                continue
            if name.endswith('.gz'):
                with gzip.open(dest, 'rb') as f:
                    data = f.read(tombs.MAX_FILE + 1)
            else:
                data = dest.read_bytes()
            if len(data) > tombs.MAX_FILE:
                continue
            text = data.decode('utf-8', errors='replace')
            if name.startswith('system_server_watchdog@'):
                dependency = watchdog_main_dependency(text)
                for part in range(0, len(dependency), 3000):
                    tombs.emit_notice(f'SERVER_WATCHDOG_MAIN_{index}_{part // 3000}', name + '\n' + dependency[part:part+3000])
                ui = watchdog_ui_stacks(text)
                for part in range(0, len(ui), 3000):
                    tombs.emit_notice(f'SERVER_DEATH_UI_{index}_{part // 3000}', name + '\n' + ui[part:part+3000])
            for part in range(0, min(len(text), 9000), 3000):
                tombs.emit_notice(f'SERVER_DEATH_DROPBOX_{index}_{part // 3000}', name + '\n' + text[part:part+3000])
        listing = tombs.command(image, 'ls -p /tombstones').stdout
        names = tombs.parse_listing(listing)
        tombs.emit_notice('SERVER_DEATH_TOMBSTONES', '\n'.join(names) or 'no bounded tombstones retained')
        for index, name in enumerate(names):
            dest = tmp / f'tomb-{index}'
            tombs.command(image, f'dump /tombstones/{name} {dest}')
            if dest.is_file() and dest.stat().st_size <= tombs.MAX_FILE:
                text = dest.read_text(encoding='utf-8', errors='replace')
                if re.search(r'(?im)^(?:Cmdline:|>>>|pid:).*\bsystem_server\b', text[:12000]):
                    tombs.emit_notice(f'SERVER_DEATH_TOMBSTONE_{index}', name + '\n' + text[:3500])
        logs = ('nexus-focus-draw.log', 'nexus-crash.buf', 'nexus-crash2.buf',
                'nexus-events.buf', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                'nexus-sysserver3.log', 'nexus-graphics-diag.log')
        for index, name in enumerate(logs):
            dest = tmp / f'log-{index}'
            tombs.command(image, f'dump /{name} {dest}')
            text = dest.read_text(encoding='utf-8', errors='replace') if dest.is_file() and dest.stat().st_size <= tombs.MAX_FILE else ''
            selected = contexts(text)
            for part in range(0, len(selected), 3000):
                tombs.emit_notice('SERVER_DEATH_LOG_' + str(index) + '_' + str(part // 3000), name + '\n' + selected[part:part+3000])
        tombs.emit_notice('SERVER_DEATH_SCOPE', 'Historical samples may span boots; no causal inference. journal replay: ' + replay[:300])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--trace-only', action='store_true')
    args = parser.parse_args()
    inspect(args.snapshot, trace_only=args.trace_only)


if __name__ == '__main__':
    main()
