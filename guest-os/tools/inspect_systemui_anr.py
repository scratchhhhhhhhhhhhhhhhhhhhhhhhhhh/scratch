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
                summary = tombs.extract_systemui_anr_main(text)
                if summary:
                    tombs.emit_notice('SYSTEMUI_TRACE_' + name.replace('.', '_'), summary[:3500])
                    count += 1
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
