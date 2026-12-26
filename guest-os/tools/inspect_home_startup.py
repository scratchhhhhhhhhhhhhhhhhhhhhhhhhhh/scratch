"""Inspect retained cold-boot Home and package-manager observations.

Log entries are samples, not a measure of lock duration or proof that a
particular request blocked another. Snapshot files may be from different times.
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


def home_records(text):
    pattern = re.compile(r'(?i)(?:ActivityTaskManager|ActivityManager|WindowManager|'
                         r'SystemServerTiming|ActivityManagerTiming|am_(?:proc_start|activity_launch_time|'
                         r'focused|resume_activity|anr)).{0,220}(?:home|fallbackhome|launcher3|'
                         r'startOtherServices|systemReady|bootPhase|Starting phase 1000)|'
                         r'(?:FallbackHome|QuickstepLauncher).{0,180}(?:displayed|start|resum|timeout|anr)')
    return '\n'.join(line[:500] for line in text.splitlines() if pattern.search(line))[-7000:]


def package_records(text):
    pattern = re.compile(r'(?i)(?:PackageManager|dex2oat|dexopt|package.verif|'
                         r'PackageWatchdog|installd).{0,200}(?:home|launcher|lock|contention|'
                         r'timeout|dexopt|verif|scan|compil|sync|optim|slow)')
    return '\n'.join(line[:500] for line in text.splitlines() if pattern.search(line))[-7000:]



def dex2oat_invocations(text):
    """Return positive log evidence only; logs do not prove absence of execs."""
    pattern = re.compile(r'(?i)\bdex2oat(?:32|64)?\s*:\s*/[^\s]*/dex2oat(?:32|64)?(?:\s|$)')
    return [line[:1000] for line in text.splitlines() if pattern.search(line)][:50]


def dex2oat_failure_context(text):
    """Keep bounded error context, not the dex2oat usage banner itself."""
    lines = text.splitlines()
    pattern = re.compile(r'(?i)(?:(?:\b[EF]\s+dex2oat[^:]*:|[EF]/dex2oat[^:]*:).*'
                         r'(?:error|unknown|unrecognized|invalid|failed|usage:)|'
                         r'dex2oat invocation.*failed|dex2oat[^\n]{0,200}(?:signal|timed? out|abort))')
    indices = [i for i, line in enumerate(lines) if pattern.search(line)]
    out = []
    last = -1
    for i in indices[:20]:
        start = max(last + 1, i - 4, 0)
        end = min(len(lines), i + 3)
        out.extend(line[:500] for line in lines[start:end])
        last = end - 1
    return '\n'.join(out)[:10000]


def timing_records(text):
    pattern = re.compile(r'(?i)Long monitor contention|am_anr|WATCHDOG KILLING|'
                         r'(?:ActivityTaskManager|WindowManager|PackageManager|SystemServerTiming).{0,180}'
                         r'(?:timed? out|took [0-9]+ ?ms|slow|waited|contention|ANR)')
    return '\n'.join(line[:500] for line in text.splitlines() if pattern.search(line))[-7000:]


def unlock_records(text):
    pattern = re.compile(r'(?i)user[_ .-]?(?:0|unlock|unlocked|unlocking)|'
                         r'ACTION_USER_UNLOCKED|prepareUserStorage|unlockUserKey|'
                         r'credential.encrypted|FallbackHome|user_state_changed|'
                         r'vold.{0,100}(?:unlock|storage|user)')
    return '\n'.join(line[:700] for line in text.splitlines() if pattern.search(line))[-7000:]


def unlock_milestones(text):
    """Retain explicit milestones; a send event does not establish delivery."""
    pattern = re.compile(r'(?i)uc_finish_user_unlock(?:ing|ed)|uc_send_user_broadcast|'
                         r'am_user_state_changed|wm_(?:finish|destroy)_activity.*FallbackHome|'
                         r'fscrypt_(?:init_user0|unlock_user_key|prepare_user_storage)|'
                         r'Preparing: /data/user/0|ACTION_USER_UNLOCKED')
    lines = [line[:700] for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(lines[:40] + (['... additional milestones omitted ...'] if len(lines) > 80 else []) + lines[max(40, len(lines)-40):])


def inspect(snapshot):
    with tempfile.TemporaryDirectory(prefix='home-startup-') as directory:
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
        replay = tombs.replay_journal(image)
        summaries = {'DEX2OAT_FAILURE': [], 'HOME': [], 'PACKAGE': [], 'TIMING': [], 'UNLOCK': [], 'UNLOCK_MILESTONES': []}
        invocations = []
        files = ('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log',
                 'nexus-events.buf', 'nexus-home-trigger.log', 'nexus-graphics-diag.log')
        for i, name in enumerate(files):
            dest = tmp / f'log-{i}'
            tombs.command(image, f'dump /{name} {dest}')
            if not dest.is_file() or dest.stat().st_size > tombs.MAX_FILE:
                continue
            text = dest.read_text(encoding='utf-8', errors='replace')
            invocations.extend((name, line) for line in dex2oat_invocations(text))
            for key, selector in (('DEX2OAT_FAILURE', dex2oat_failure_context), ('HOME', home_records), ('PACKAGE', package_records), ('TIMING', timing_records), ('UNLOCK', unlock_records),
                                  ('UNLOCK_MILESTONES', unlock_milestones)):
                selected = selector(text)
                if selected:
                    summaries[key].append(name + ':\n' + (selected if key == 'UNLOCK_MILESTONES' else selected[-2500:]))
        for key, values in summaries.items():
            tombs.emit_notice('HOME_STARTUP_' + key, '\n---\n'.join(values)[-7000:] or 'no matching records retained')
        if invocations:
            records = '\n'.join(name + ': ' + line for name, line in invocations[:40])
            tombs.emit_notice('DEX2OAT_EXEC_OBSERVATION', 'positive invocation log lines=' + str(len(invocations)) +
                              '; repeated log entries may refer to the same process; partial samples only; zero-exec gate failed.\n' + records[:7000])
        else:
            tombs.emit_notice('DEX2OAT_EXEC_OBSERVATION', 'no invocation lines retained; zero process starts NOT VERIFIED: these logs are incomplete and not an exec trace')
        tombs.emit_notice('HOME_STARTUP_SCOPE', 'Historical, separately captured log samples; no causal or lock-duration inference. ' + replay[:300])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    inspect(parser.parse_args().snapshot)


if __name__ == '__main__':
    main()
