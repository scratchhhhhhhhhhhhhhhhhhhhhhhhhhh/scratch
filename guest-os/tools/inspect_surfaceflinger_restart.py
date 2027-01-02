"""Inspect retained SurfaceFlinger death evidence without attributing its cause.

A PID change alone does not prove a crash. The snapshot and its log buffers are
bounded historical samples; absent records do not prove an event did not occur.
"""
import argparse
import base64
from collections import Counter
import gzip
import importlib.util
from pathlib import Path
import re
import tempfile

maps_spec = importlib.util.spec_from_file_location('sf_maps', Path(__file__).with_name('inspect_sf_map_history.py'))
sf_maps = importlib.util.module_from_spec(maps_spec)
maps_spec.loader.exec_module(sf_maps)

spec = importlib.util.spec_from_file_location('tombstones', Path(__file__).with_name('inspect_android_tombstones.py'))
tombs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tombs)


def surfaceflinger_tombstone(text):
    """Require the tombstone's own process identity, not a library map match."""
    headline = text[:5000]
    if not re.search(r'(?im)^(?:Cmdline:\s*(?:/system/bin/)?surfaceflinger(?:\s|$)|'
                     r'pid:.*>>>\s*(?:/system/bin/)?surfaceflinger\s*<<<)', headline):
        return ''
    return '\n'.join(text.splitlines()[:75])[:7500]


def fault_context(text):
    """Report mapping and instruction context without assigning JIT ownership."""
    lines = text.splitlines()
    match = re.search(r'\brip\s+([0-9a-f]{8,16})', text, re.I)
    fault = re.search(r'fault addr (?:0x)?([0-9a-f]{8,16})', text, re.I)
    addresses = [(name, int(value.group(1), 16)) for name, value in
                 (('rip', match), ('fault', fault)) if value]
    out = []
    for name, address in addresses:
        out.append(f'{name}=0x{address:x}')
        mappings = []
        for line in lines:
            m = re.search(r"\b([0-9a-f']{8,20})-([0-9a-f']{8,20})\b", line, re.I)
            if m and int(m.group(1).replace("'", ''), 16) <= address <= int(m.group(2).replace("'", ''), 16):
                mappings.append(line[:500])
        out.extend(mappings or ['no matching mapping retained'])
    for i, line in enumerate(lines):
        if re.match(r'^memory near (?:rip|pc)(?:\s|:|\()', line, re.I):
            out.append('\n'.join(lines[i:i + 20]))
    return '\n'.join(out)[:5000] or 'no register context retained'


def lifecycle_lines(text):
    """Keep only explicit SF lifecycle/crash and sampled PID lines."""
    pattern = re.compile(r'(?i)NEXUS_BOOT_PROGRESS|'
                         r'(?:surfaceflinger.*(?:died|death|killed|kill|signal|crash|abort|'
                         r'starting service|started service|restarting|restart|exited|exiting|'
                         r'watchdog|timed out|timeout)|'
                         r'(?:fatal signal|killing|killed|starting service|started service|'
                         r'restarting|signal|abort|death|died).*surfaceflinger)')
    return '\n'.join(line[:500] for line in text.splitlines() if pattern.search(line))[:8000]


def crash_blocks(text):
    """Keep explicit crash records naming SF with neighboring original lines."""
    lines = text.splitlines()
    selected = set()
    for i, line in enumerate(lines):
        if re.search(r'(?i)(?:surfaceflinger.*(?:signal|abort|crash|fatal)|'
                     r'(?:signal|abort|crash|fatal).*surfaceflinger|'
                     r'>>>\s*(?:/system/bin/)?surfaceflinger\s*<<<)', line):
            selected.update(range(max(0, i - 2), min(len(lines), i + 22)))
    return '\n'.join(lines[i][:500] for i in sorted(selected))[:8000]


def packed_tombstone(text, limit=30400):
    """Pack a full disposable crash record, or refuse rather than truncate it."""
    packed = base64.b64encode(gzip.compress(text.encode('utf-8'), mtime=0)).decode('ascii')
    return [packed[i:i + 3800] for i in range(0, len(packed), 3800)] if len(packed) <= limit else []


def unmap_length_summary(text):
    """Count complete explicit munmap entries, not ownership or full coverage."""
    counts = Counter()
    for line in text.splitlines():
        match = re.search(r'\bmunmap\(0x[0-9a-fA-F]+,\s*(\d+)\)\s*=\s*(-?\d+)', line)
        if match:
            counts[(int(match.group(1)), int(match.group(2)))] += 1
    if not counts:
        return 'No completed explicit munmap entries; unfinished calls and missing trace are not counted'
    return ('Completed explicit entries (thread/child identity and coverage not resolved): ' +
            ', '.join(f'length={length} rc={rc} count={count}' for (length, rc), count in counts.most_common(30)))


def inspect(snapshot, emit_packed=False, map_history_out=None):
    # GitHub keeps at most 10 notice annotations per step; every surplus
    # notice is dropped silently. Buffer all findings and emit at most ten
    # packed notices so later evidence cannot be lost.
    pending = []

    def notice(label, text):
        pending.append((label, str(text)))

    def flush_notices():
        # Tombstone evidence outranks the never-present shim probes: the
        # post-boot SIGSEGV/SIGABRT pair needs its backtrace and abort
        # message above the annotation budget, and the shim/mapcache
        # notices are 'absent' in every current boot.
        priority = {
            'SF_DRM_EARLY': 0, 'SF_GRAPHICS_LOGCAT': 0, 'SF_BOOT_PROGRESS': 0,
            'SF_PRIMARY_ORDER': 0,
            'SF_RESTART_TOMBSTONES': 0, 'SF_RESTART_FAULT_CONTEXT': 0,
            'SF_TOMBSTONE_FULL_ANY': 0,
            'SF_TOMBSTONE_HEADERS': 1, 'SF_RESTART_TOMBSTONE_LIST': 1,
            'SF_PRELOAD_PROBE': 2, 'SF_MAPCACHE_LOG_FILES': 2,
            'SF_RC_BLOCK': 2, 'SF_SF_ENV': 2, 'SF_CRASH_RECORDER': 2,
            'SF_SHIM_FILE': 8, 'SF_MINIMAL_CTOR_TEST': 8, 'SF_MINIMAL_CTOR_TEST_LATE': 8,
            'SF_WORKER_STARTED': 8, 'SF_STACK_GROWTH': 8, 'SF_LINKER_MAPS': 8,
            'SF_SHIM_CTOR_TEST': 8, 'SF_SHIM_CTOR_TEST_LATE': 8,
            'SF_SF_ENV': 2, 'SF_SHIM_MAPPED': 8,
            'SF_MAPCACHE_SHIM_LOG': 8,
            'SF_STACK_NEIGHBORS': 8, 'SF_LINKER_STACK_NEIGHBORS': 8,
            'SF_MAPCACHE_RECORDS': 8, 'SF_CTOR_MAPS_TAIL': 8,
            'SF_UNMAP_LOG_FILES': 7, 'SF_STRACE_SUMMARY': 8,
        }
        order = sorted(range(len(pending)), key=lambda i: (priority.get(pending[i][0], 90), i))
        budget = 16
        kept = order[:budget]
        dropped_labels = [pending[i][0] for i in order[budget:]]
        for position, index in enumerate(kept):
            label, text = pending[index]
            if position == len(kept) - 1 and dropped_labels:
                text = text[:3300] + '\n[notices dropped by annotation budget: ' + ', '.join(dropped_labels)[:300] + ']'
            tombs.emit_notice(label, text)
    with tempfile.TemporaryDirectory(prefix='sf-restart-') as directory:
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
        listing = tombs.command(image, 'ls -p /tombstones').stdout
        notice('SF_RESTART_TOMBSTONE_LIST', listing[-1800:] or 'not captured')
        matches = []
        contexts = []
        packed_emitted = False
        first_full_tombstone = ''
        for name in tombs.parse_listing(listing):
            dest = tmp / name
            tombs.command(image, f'dump /tombstones/{name} {dest}')
            if dest.is_file() and dest.stat().st_size <= tombs.MAX_FILE:
                full = dest.read_text(encoding='utf-8', errors='replace')
                text = surfaceflinger_tombstone(full)
                if text:
                    if not first_full_tombstone:
                        first_full_tombstone = full
                    matches.append(name + '\n' + text)
                    contexts.append(name + '\n' + fault_context(full))
                    if emit_packed and not packed_emitted:
                        parts = packed_tombstone(full)
                        notice('SF_TOMBSTONE_PACKED_PARTS', str(len(parts)))
                        for part_index, part in enumerate(parts):
                            notice('SF_TOMBSTONE_PACKED_' + str(part_index), part)
                        packed_emitted = True
        notice('SF_RESTART_TOMBSTONES', '\n---\n'.join(matches)[:7500] or
                          'No matching SurfaceFlinger tombstone in bounded retained files')
        notice('SF_RESTART_FAULT_CONTEXT', '\n---\n'.join(contexts)[:5000] or 'no matching tombstone')
        # Identity-agnostic fallback: every crash in the boot matters when the
        # restarting cascade hides which process faulted first.
        notice('SF_TOMBSTONE_FULL_ANY', first_full_tombstone[:7500] or 'no retained tombstone body')
        headers = []
        for name in tombs.parse_listing(listing):
            dest = tmp / name
            if dest.is_file() and dest.stat().st_size <= tombs.MAX_FILE:
                for line in dest.read_text(encoding='utf-8', errors='replace').splitlines()[:14]:
                    if re.match(r'(?i)^(pid:|Cmdline:|signal |Abort message:|>>> )', line):
                        headers.append(name + ' ' + line[:220])
        notice('SF_TOMBSTONE_HEADERS', '\n'.join(headers)[:4000] or
                          'no retained tombstone files carried parseable headers')
        if not first_full_tombstone:
            crash_log = tmp / 'sf-crash-fallback.log'
            tombs.command(image, f'dump /nexus-crash.buf {crash_log}')
            if crash_log.is_file() and crash_log.stat().st_size <= tombs.MAX_FILE:
                first_full_tombstone = crash_log.read_text(encoding='utf-8', errors='replace')
        map_log = tmp / 'sf-map-history.log'
        tombs.command(image, f'dump /nexus-sf-map-history.log {map_log}')
        if map_log.is_file() and map_log.stat().st_size <= 16 * 1024 * 1024:
            history = map_log.read_text(encoding='utf-8', errors='replace')
            mapped = [line[:400] for line in history.splitlines() if 'libnexus_unmap_caller.so' in line]
            notice('SF_UNMAP_LIBRARY_MAPS', f'matching_lines={len(mapped)}; ' + ('\n'.join(mapped[-4:]) if mapped else 'No matching sampled maps; load/interception not established'))
            if map_history_out is not None:
                map_history_out.parent.mkdir(parents=True, exist_ok=True)
                map_history_out.write_text(history, encoding='utf-8')
            notice('SF_MAP_HISTORY', sf_maps.summarize(history, first_full_tombstone)[:6000])
        else:
            notice('SF_MAP_HISTORY', 'not captured or exceeded size bound')
        fd_log = tmp / 'sf-fd-history.log'
        tombs.command(image, f'dump /nexus-sf-fd-history.log {fd_log}')
        if fd_log.is_file() and fd_log.stat().st_size <= tombs.MAX_FILE:
            fd_data = fd_log.read_text(encoding='utf-8', errors='replace')
            if map_history_out is not None:
                map_history_out.parent.mkdir(parents=True, exist_ok=True)
                map_history_out.with_name('sf-fd-history.log').write_text(fd_data, encoding='utf-8')
            notice('SF_FD_HISTORY', f'bytes={fd_log.stat().st_size} samples={fd_data.count("NEXUS_SF_FD_SAMPLE")} end={"NEXUS_SF_FD_END" in fd_data}; sampled only, descriptor reuse possible')
        else:
            notice('SF_FD_HISTORY', 'not captured or exceeded size bound')
        trace_log = tmp / 'sf-strace.log'
        tombs.command(image, f'dump /nexus-sf-strace.log {trace_log}')
        if trace_log.is_file() and trace_log.stat().st_size <= tombs.MAX_FILE:
            trace_data = trace_log.read_text(encoding='utf-8', errors='replace')
            trace_lines = trace_data.splitlines()
            if map_history_out is not None:
                map_history_out.parent.mkdir(parents=True, exist_ok=True)
                map_history_out.with_name('sf-strace.log').write_text(trace_data, encoding='utf-8')
            markers = [line for line in trace_lines if line.startswith('NEXUS_SF_STRACE_')]
            summary = (f'bytes={trace_log.stat().st_size} lines={len(trace_lines)}\n' +
                       '\n'.join(markers[:20]) + '\n...first lines...\n' + '\n'.join(trace_lines[:8]) +
                       '\n...last lines...\n' + '\n'.join(trace_lines[-12:]))
            notice('SF_STRACE_UNMAP_LENGTHS', unmap_length_summary(trace_data))
            notice('SF_STRACE_SUMMARY', summary[:5000])
        else:
            notice('SF_STRACE_SUMMARY', 'not captured or exceeded size bound')
        caller_context = []
        caller_files = []
        for index, name in enumerate(('nexus-unmap-caller.log.2', 'nexus-unmap-caller.log.1', 'nexus-unmap-caller.log', 'nexus-unmap-caller-status.log', 'nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-graphics-diag.log', 'nexus-frame-trace.log.2', 'nexus-frame-trace.log.1', 'nexus-frame-trace.log')):
            path = tmp / f'unmap-caller-{index}'
            tombs.command(image, f'dump /{name} {path}')
            if name.startswith('nexus-unmap-caller'):
                caller_files.append(f'{name}:bytes={path.stat().st_size}' if path.is_file() else f'{name}:absent')
            if path.is_file() and path.stat().st_size <= tombs.MAX_FILE:
                lines = [line[:500] for line in path.read_text(encoding='utf-8', errors='replace').splitlines() if 'NexusUnmapCaller' in line or name.startswith('nexus-unmap-caller')]
                if lines:
                    caller_context.append(name + ':\n' + '\n'.join(lines[-25:]))
        notice('SF_UNMAP_LOG_FILES', '; '.join(caller_files))
        notice('SF_UNMAP_CALLERS', '\n---\n'.join(caller_context)[-6000:] or 'No interposed caller records in bounded retained logs; interception and recording are not guaranteed')
        mapcache_files = []
        mapcache_context = []
        for index, name in enumerate(('nexus-mapcache.log.2', 'nexus-mapcache.log.1', 'nexus-mapcache.log', 'nexus-mapcache-status.log')):
            path = tmp / f'mapcache-{index}'
            tombs.command(image, f'dump /{name} {path}')
            mapcache_files.append(f'{name}:bytes={path.stat().st_size}' if path.is_file() else f'{name}:absent')
            if path.is_file() and path.stat().st_size <= tombs.MAX_FILE:
                lines = [line[:500] for line in path.read_text(encoding='utf-8', errors='replace').splitlines()
                         if 'NexusMapCache' in line]
                if lines:
                    mapcache_context.append(name + ':\n' + '\n'.join(lines[-40:]))
        notice('SF_MAPCACHE_LOG_FILES', '; '.join(mapcache_files))
        crash_log = tmp / 'mapcache-sf-crash'
        try:
            tombs.command(image, f'dump /nexus-sf-crash.log {crash_log}')
            if not crash_log.is_file() or crash_log.stat().st_size == 0:
                tombs.command(image, f'dump /anr/nexus-sf-crash.log {crash_log}')
        except Exception:
            crash_log = None
        if crash_log is not None and crash_log.is_file() and crash_log.stat().st_size > 0:
            text = crash_log.read_text(encoding='utf-8', errors='replace')
            if crash_log.stat().st_size > tombs.MAX_FILE:
                markers = [line for line in text.splitlines() if 'faulting-rip' in line or 'fatal-signal' in line]
                notice('SF_CRASH_RECORDER', 'recorder log exceeds bound; head + markers:\n' + text[:1100] + '\n' + '\n'.join(markers[-6:])[:800])
            else:
                notice('SF_CRASH_RECORDER', 'shim fatal-signal recorder:\n' + text[:2300])
        try:
            shim_log = tmp / 'mapcache-shim-direct'
            # The shim's DIRECT_LOG_DEFAULT is /data/anr/nexus-mapcache-shim.log;
            # earlier inspections only read the data-partition root and reported
            # 'absent' while evidence sat unread. Read every candidate path.
            for candidate in ('/anr/nexus-mapcache-shim.log',
                              '/data/anr/nexus-mapcache-shim.log',
                              '/data/nexus-mapcache-shim.log',
                              '/nexus-mapcache-shim.log'):
                tombs.command(image, f'dump {candidate} {shim_log}')
                if shim_log.is_file() and shim_log.stat().st_size > 0:
                    break
            env_log = tmp / 'mapcache-sf-env'
            tombs.command(image, f'dump /nexus-sf-env.log {env_log}')
            if env_log.is_file() and env_log.stat().st_size > 0 and env_log.stat().st_size <= tombs.MAX_FILE:
                notice('SF_PRELOAD_PROBE', env_log.read_text(encoding='utf-8', errors='replace')[-3500:])
            elif env_log.is_file():
                notice('SF_PRELOAD_PROBE', 'retained probe log exceeds bound')
            if shim_log.is_file() and shim_log.stat().st_size > 0 and shim_log.stat().st_size <= tombs.MAX_FILE:
                shim_tail = shim_log.read_text(encoding='utf-8', errors='replace').splitlines()
                notice('SF_MAPCACHE_SHIM_LOG',
                                  'direct shim evidence (constructor ran):\n' + '\n'.join(shim_tail[-30:])[-3000:])
            elif shim_log.is_file() and shim_log.stat().st_size > tombs.MAX_FILE:
                notice('SF_MAPCACHE_SHIM_LOG', 'direct shim log retained but exceeds bound')
            else:
                notice('SF_MAPCACHE_SHIM_LOG',
                                  'absent: the shim constructor never executed in any process of this boot')
        except Exception as error:
            notice('SF_MAPCACHE_SHIM_LOG',
                              'shim evidence read failed: ' + type(error).__name__ + ': ' + str(error)[:300])
        # The shim's first interposed mmap call captures /proc/self/maps before
        # any constructor runs; the analysis below answers three questions at
        # once: how far dynamic linking had progressed, whether the shim (or
        # the minimal discriminator) was mapped at that point, and what sits
        # directly below the main-stack VMA.
        linker_maps = tmp / 'linker-maps'
        try:
            tombs.command(image, f'dump /nexus-linker-maps.log {linker_maps}')
        except Exception:
            linker_maps = None
        if linker_maps is not None and linker_maps.is_file() and linker_maps.stat().st_size > 0:
            lmap_lines = linker_maps.read_text(encoding='utf-8', errors='replace').splitlines()
            mapcache_lines = [line for line in lmap_lines if 'mapcache' in line or 'minimal' in line]
            lstack_index = next((i for i, l in enumerate(lmap_lines) if l.rstrip().endswith('[stack]')), None)
            lparts = ['total lines=%d' % len(lmap_lines)]
            lparts.append('mapcache/minimal mappings:\n' +
                          ('\n'.join(mapcache_lines[:12]) if mapcache_lines else 'NONE (shim not mapped when the hook fired)'))
            if lstack_index is not None:
                lparts.append('[stack]: ' + lmap_lines[lstack_index])
                below = lmap_lines[max(0, lstack_index - 6):lstack_index]
                lparts.append('six mappings below [stack]:\n' + ('\n'.join(below) if below else 'NONE (nothing below the stack VMA)'))
            else:
                lparts.append('no [stack] line in the capture')
            lparts.append('tail:\n' + '\n'.join(lmap_lines[-6:]))
            notice('SF_LINKER_MAPS', '\n---\n'.join(lparts)[:3200])
        elif linker_maps is not None and linker_maps.is_file():
            notice('SF_LINKER_MAPS', '/nexus-linker-maps.log is empty')
        else:
            notice('SF_LINKER_MAPS', 'absent: no shim-loaded process ever reached the first interposed mmap')
        # The diary's second drain is an unfiltered logcat tail; it is the only
        # place RenderEngine/SwiftShader/gralloc/hwcomposer lines survive, and
        # RenderEngine's 'EGL information' line is exactly what the
        # gralloc_ready gate greps for in the serial. Extract every graphics
        # line here so the gate's absence can be split into "EGL never
        # initialized" versus "the line exists but no mirror carries it".
        try:
            sys2 = tmp / 'sysserver2'
            tombs.command(image, f'dump /nexus-sysserver2.log {sys2}')
            if sys2.is_file() and sys2.stat().st_size > 0 and sys2.stat().st_size <= tombs.MAX_FILE * 4:
                pattern = re.compile(
                    r'RenderEngine|SwiftShader|gralloc|Gralloc|GRALLOC|hwcomposer|HWC|'
                    r'hwc-drm|EGL|allocator|Allocator|mapper|Mapper|gbm|GLES|EGL-SW',
                    re.IGNORECASE)
                graphics_lines = [line[:150] for line in
                                  sys2.read_text(encoding='utf-8', errors='replace').splitlines()
                                  if pattern.search(line)]
                heads = graphics_lines[:6]
                tails = graphics_lines[-26:]
                summary = 'graphics logcat lines=%d of %s total' % (
                    len(graphics_lines),
                    str(sys2.stat().st_size) + ' bytes')
                notice('SF_GRAPHICS_LOGCAT', summary + '\n--- head ---\n' +
                       ('\n'.join(heads) if heads else 'NONE') +
                       '\n--- tail ---\n' + ('\n'.join(tails) if tails else 'NONE'))
            elif sys2.is_file():
                notice('SF_GRAPHICS_LOGCAT', 'nexus-sysserver2.log exceeds the read bound: bytes=%d' % sys2.stat().st_size)
            else:
                notice('SF_GRAPHICS_LOGCAT', 'absent: the diary drain never ran')
        except Exception as error:
            notice('SF_GRAPHICS_LOGCAT', 'read failed: ' + type(error).__name__ + ': ' + str(error)[:200])
        # The staged probe worker writes per-facet sinks beside the probe log;
        # each answers one staging question. The LD_PRELOAD discriminators come
        # first: a minimal constructor-only .so, both libraries together, and
        # the full shim alone — together they separate "guest LD_PRELOAD is
        # broken" from "this ELF kills the loader" and from "the hook fires
        # but the constructor never does".
        # The snapshot root IS the data partition root: a guest /data/... file
        # appears at /... here (the /data/... spellings below are the guest-side
        # paths kept for reference in the notice text).
        for candidate, label in (
            ('/nexus-minimal-ctor-test.log', 'SF_MINIMAL_CTOR_TEST'),
            ('/nexus-minimal-ctor-test-late.log', 'SF_MINIMAL_CTOR_TEST_LATE'),
            ('/nexus-worker-started.log', 'SF_WORKER_STARTED'),
            ('/local/tmp/nexus-boot-progress.log', 'SF_BOOT_PROGRESS'),
            # The allocator wrapper's master-gate decisions: when the wrapper
            # released the allocator, and against which proof. This is the
            # only record of whether the master ordering held.
            ('/local/tmp/nexus-primary-order.log', 'SF_PRIMARY_ORDER'),
            ('/nexus-stack-growth.log', 'SF_STACK_GROWTH'),
            ('/nexus-shim-file.log', 'SF_SHIM_FILE'),
            ('/nexus-sf-rc.log', 'SF_RC_BLOCK'),
            ('/nexus-sf-env.txt', 'SF_SF_ENV'),
            ('/nexus-sf-shim-maps.log', 'SF_SHIM_MAPPED'),
            ('/nexus-logcat-tail.log', 'SF_LOGCAT_TAIL'),
            ('/nexus-drm-early.log', 'SF_DRM_EARLY'),
        ):
            try:
                sink = tmp / ('sink-' + label.lower())
                tombs.command(image, f'dump {candidate} {sink}')
                if sink.is_file() and sink.stat().st_size > 0 and sink.stat().st_size <= tombs.MAX_FILE:
                    text = sink.read_text(encoding='utf-8', errors='replace')
                    if label == 'SF_DRM_EARLY':
                        # The master matrix verdicts are the whole point of
                        # this file, and they sit at its tail where the
                        # notice budget truncated them twice. Emit them
                        # first, whole, then the head for context.
                        matrix = [l for l in text.splitlines()
                                  if 'MATRIX' in l or 'SET_MASTER' in l or 'DROP_MASTER' in l]
                        head = text.splitlines()[:14]
                        text = '\n'.join(matrix + ['--- head ---'] + head)
                    notice(label, candidate + ':\n' + text[:2200])
                elif sink.is_file():
                    notice(label, candidate + ' is empty (the source read or grep produced nothing)')
                else:
                    notice(label, 'absent (probe never captured it, or the source read failed)')
            except Exception as error:
                notice(label, 'read failed: ' + type(error).__name__ + ': ' + str(error)[:200])
        try:
            full_maps = tmp / 'sf-full-maps'
            tombs.command(image, f'dump /nexus-sf-full-maps.log {full_maps}')
            if full_maps.is_file() and full_maps.stat().st_size > 0 and full_maps.stat().st_size <= tombs.MAX_FILE:
                lines = full_maps.read_text(encoding='utf-8', errors='replace').splitlines()
                stack_index = next((i for i, l in enumerate(lines) if l.rstrip().endswith('[stack]')), None)
                if stack_index is not None:
                    window = lines[max(0, stack_index - 6):stack_index + 8]
                    notice('SF_STACK_NEIGHBORS', 'stack VMA at line %d of %d; six mappings before and seven after:\n'
                           % (stack_index + 1, len(lines)) + '\n'.join(window)[:2600])
                else:
                    notice('SF_STACK_NEIGHBORS', 'no [stack] line among %d maps lines; tail:\n' % len(lines)
                           + '\n'.join(lines[-12:])[:1300])
            elif full_maps.is_file():
                notice('SF_STACK_NEIGHBORS', 'full maps retained but exceeds bound; bytes=%d' % full_maps.stat().st_size)
            else:
                notice('SF_STACK_NEIGHBORS', 'full maps capture absent (probe died before cp, or /data unwritable)')
        except Exception as error:
            notice('SF_STACK_NEIGHBORS', 'full maps read failed: ' + type(error).__name__ + ': ' + str(error)[:200])
        try:
            linker_maps = tmp / 'linker-maps'
            tombs.command(image, f'dump /data/nexus-linker-maps.log {linker_maps}')
            if linker_maps.is_file() and linker_maps.stat().st_size > 0 and linker_maps.stat().st_size <= tombs.MAX_FILE:
                lines = linker_maps.read_text(encoding='utf-8', errors='replace').splitlines()
                stack_index = next((i for i, l in enumerate(lines) if l.rstrip().endswith('[stack]')), None)
                if stack_index is not None:
                    window = lines[max(0, stack_index - 8):stack_index + 10]
                    notice('SF_LINKER_STACK_NEIGHBORS', 'linker-time maps, [stack] at line %d of %d; eight mappings before and nine after:\n'
                           % (stack_index + 1, len(lines)) + '\n'.join(window)[:2800])
                else:
                    notice('SF_LINKER_STACK_NEIGHBORS', 'no [stack] line among %d linker-time maps lines; tail:\n' % len(lines)
                           + '\n'.join(lines[-14:])[:1500])
            elif linker_maps.is_file():
                notice('SF_LINKER_STACK_NEIGHBORS', 'linker-time maps retained but exceeds bound; bytes=%d' % linker_maps.stat().st_size)
            else:
                notice('SF_LINKER_STACK_NEIGHBORS', 'linker-time maps absent (hook never fired or /data unwritable)')
        except Exception as error:
            notice('SF_LINKER_STACK_NEIGHBORS', 'linker maps read failed: ' + type(error).__name__ + ': ' + str(error)[:200])
        try:
            ctor_maps = tmp / 'ctor-maps'
            tombs.command(image, f'dump /data/nexus-ctor-maps.log {ctor_maps}')
            if ctor_maps.is_file() and ctor_maps.stat().st_size > 0 and ctor_maps.stat().st_size <= tombs.MAX_FILE:
                lines = ctor_maps.read_text(encoding='utf-8', errors='replace').splitlines()
                notice('SF_CTOR_MAPS', '%d captured lines; last 24:\n' % len(lines) + '\n'.join(lines[-24:])[:2600])
        except Exception:
            pass
        try:
            ctor_test = tmp / 'shim-ctor-test'
            tombs.command(image, f'dump /data/nexus-shim-ctor-test.log {ctor_test}')
            if ctor_test.is_file() and ctor_test.stat().st_size > 0:
                notice('SF_SHIM_CTOR_TEST', ctor_test.read_text(encoding='utf-8', errors='replace')[-700:])
        except Exception:
            pass
        try:
            notice('SF_MAPCACHE_RECORDS', '\n---\n'.join(mapcache_context)[-6000:] or
                          ('No NexusMapCache-tag lines matched; raw retained tails:\n' +
                           '\n---\n'.join(
                               (name + ':\n' + '\n'.join(
                                   (tmp / f'mapcache-{index}').read_text(encoding='utf-8', errors='replace').splitlines()[-8:]))
                               for index, name in enumerate(('nexus-mapcache.log.2', 'nexus-mapcache.log.1', 'nexus-mapcache.log', 'nexus-mapcache-status.log'))
                               if (tmp / f'mapcache-{index}').is_file() and (tmp / f'mapcache-{index}').stat().st_size > 0)
                           or 'No persistent DRM-mapping shim records retained in bounded logs'))
        except Exception as error:
            notice('SF_MAPCACHE_RECORDS', 'mapcache record read failed: ' + type(error).__name__ + ': ' + str(error)[:300])
        service_context = []
        for index, name in enumerate(('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-graphics-diag.log')):
            log = tmp / f'map-service-{index}'
            tombs.command(image, f'dump /{name} {log}')
            if log.is_file() and log.stat().st_size <= tombs.MAX_FILE:
                lines = [line[:500] for line in log.read_text(encoding='utf-8', errors='replace').splitlines()
                         if re.search(r'(?i)nexus[-_]sf[-_]map|nexus[-_]graphics[-_]diag|nexus[-_]diag[-_]boot', line)]
                if lines:
                    service_context.append(name + ':\n' + '\n'.join(lines[-20:]))
        listing_data = tombs.command(image, 'ls -p /').stdout
        relevant = [line for line in listing_data.splitlines() if 'map' in line.lower()]
        notice('SF_MAP_SERVICE_CONTEXT', ('\n---\n'.join(service_context) + '\nroot entries: ' + repr(relevant))[:6000])
        lifecycle = []
        crashes = []
        files = ('local/tmp/nexus-boot-progress.log', 'nexus-crash.buf', 'nexus-crash2.buf',
                 'nexus-events.buf', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                 'nexus-sysserver3.log', 'nexus-graphics-diag.log', 'nexus-drm-logcat.tmp',
                 'nexus-render-logcat.log', 'nexus-home-trigger.log')
        for index, name in enumerate(files):
            dest = tmp / f'log-{index}'
            tombs.command(image, f'dump /{name} {dest}')
            if not dest.is_file() or dest.stat().st_size > tombs.MAX_FILE:
                continue
            text = dest.read_text(encoding='utf-8', errors='replace')
            life = lifecycle_lines(text)
            crash = crash_blocks(text)
            if life:
                lifecycle.append(name + ':\n' + life[:2000])
            if crash:
                crashes.append(name + ':\n' + crash[:3500])
        notice('SF_RESTART_LIFECYCLE', '\n---\n'.join(lifecycle)[:7500] or 'no matching lifecycle records retained')
        notice('SF_RESTART_CRASH_LOGS', '\n---\n'.join(crashes)[:7500] or 'no explicitly matching crash records retained')
        notice('SF_RESTART_SCOPE', 'Retained logs and tombstones only; missing evidence does not exclude a crash. Journal replay: ' + replay[:300])
    flush_notices()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--emit-packed', action='store_true', help='Publish the first bounded crash record for diagnostic analysis')
    parser.add_argument('--map-history-out', type=Path, help='Save the bounded filtered mapping history if present')
    args = parser.parse_args()
    inspect(args.snapshot, emit_packed=args.emit_packed, map_history_out=args.map_history_out)


if __name__ == '__main__':
    main()
