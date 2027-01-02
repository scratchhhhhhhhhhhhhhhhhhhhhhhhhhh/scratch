"""Read-only bounded graphics and contention observations from a guest snapshot.

A retained dump is a past sample, not evidence of current presentation, a
complete desktop, or the cause of any timeout. No image is mounted.
"""
import argparse
import gzip
import hashlib
import json
import struct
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


def display_clock_excerpt(text):
    """Preserve timed dump results independently from the potentially noisy logcat."""
    before, marker, after = text.partition('NEXUS_CLOCK_LOG_BEGIN')
    state = excerpt(before, r'NEXUS_CLOCK|vsync|disp.?sync|period|phase|power.?mode|mPowerState|'
                    r'mScreenState|mDisplayState|mWakefulness|Virtual-1', limit=6500)
    logs = excerpt(after, r'NEXUS_CLOCK_LOG_END|vsync|RenderEngine|SwiftShader|EGL-SW|'
                   r'power.?mode|present|composer', limit=2500) if marker else 'logcat not captured'
    return state + '\nCLOCK_LOG:\n' + logs


def display_power_excerpt(text):
    """Extract display and power fields without truncating long display records."""
    out = []
    fields = re.compile(r'\b(?:powerMode|mPowerState|mScreenState|mWakefulness|'
                        r'mScreenOnEarly|mScreenOnFully)\s*[=:]\s*[^,} ]+', re.I)
    for line in text.splitlines():
        if 'NEXUS_CLOCK_SERVICE_' in line or 'NEXUS_WAKE_SERVICE_' in line:
            out.append(line[:400])
        label = re.search(r'DisplayDeviceInfo\{[^,]+|DisplayInfo\{[^,]+', line)
        matches = fields.findall(line)
        if label:
            matches += re.findall(r'\bstate(?:\s*[=:]\s*|\s+)(?:ON|OFF|DOZE|DOZE_SUSPEND|UNKNOWN)\b', line, re.I)
        if matches:
            out.append((label.group(0) + ': ' if label else '') + ', '.join(matches))
    return '\n'.join(out[:100])[:6500] or 'display power state not captured'


def focus_command_excerpt(text):
    """Preserve command output and status, including failed or incomplete calls."""
    out = []
    inside = False
    for line in text.splitlines():
        if line.startswith('NEXUS_FOCUS_COMMAND_BEGIN '):
            inside = True
        if inside:
            out.append(line[:500])
        if line.startswith('NEXUS_FOCUS_COMMAND_END '):
            inside = False
    return '\n'.join(out)[:5000] or 'focus commands not captured'


def animation_excerpt(text):
    """Keep bounded before/write/after output and return codes."""
    out = []
    active = False
    for line in text.splitlines():
        if line.startswith('NEXUS_ANIMATION_BEGIN '):
            active = True
        if active:
            out.append(line[:400])
        if line.startswith('NEXUS_ANIMATION_END '):
            active = False
    return '\n'.join(out)[:4000] or 'animation diagnostic not captured'


def focus_phase(text, phase):
    """Isolate a dump phase rather than mix layers across time."""
    start = text.find('NEXUS_FOCUS_PHASE ' + phase + ' ')
    if start < 0:
        return ''
    end = text.find('NEXUS_FOCUS_COMMAND_BEGIN ', start)
    if phase == 'after':
        end = text.find('NEXUS_FOCUS_DRAW_END ', start)
    return text[start:] if end < 0 else text[start:end]


def screencap_facts(data):
    """Validate Android raw screencap bytes; this is not hardware scanout."""
    invalid = {'valid': False}
    if len(data) < 16:
        return {**invalid, 'reason': 'missing or incomplete raw header'}
    width, height, pixel_format, dataspace = struct.unpack_from('<4I', data)
    if not (1 <= width <= 4096 and 1 <= height <= 4096):
        return {**invalid, 'reason': 'invalid dimensions'}
    if pixel_format not in (1, 2, 5):
        return {**invalid, 'reason': 'unsupported pixel format', 'format': pixel_format}
    if len(data) != 16 + width * height * 4:
        return {**invalid, 'reason': 'unexpected pixel length'}
    pixels = memoryview(data)[16:]
    nonblack = total = nonzero_alpha = 0
    for pos in range(0, len(pixels), 4):
        a, b, c, alpha = pixels[pos:pos + 4]
        nonblack += int(bool(a or b or c))
        total += a + b + c
        nonzero_alpha += int(alpha != 0)
    count = width * height
    return {'valid': True, 'width': width, 'height': height, 'format': pixel_format,
            'dataspace': dataspace, 'nonblack_pixels': nonblack, 'pixels': count,
            'mean_rgb_fraction': total / (count * 3 * 255),
            'nonzero_alpha_bytes': nonzero_alpha, 'sha256': hashlib.sha256(data).hexdigest(),
            'scope': 'SurfaceFlinger screenshot, not individual layers or DRM scanout'}


def render_log_excerpt(text):
    pattern = re.compile(r'(?i)NEXUS_RENDER_LOG|RenderEngine|SwiftShader|gralloc|hwcomposer|'
                         r'\bEGL\b|SurfaceFlinger.*(?:error|fail|denied|timeout|draw|composition|present)')
    return '\n'.join(line[:400] for line in text.splitlines() if pattern.search(line))[-2500:] or 'no matching render logs captured'


def force_client_excerpt(text):
    """Keep the call result and SF state; a request alone is not proof."""
    pattern = re.compile(r'NEXUS_FORCE_CLIENT|NEXUS_SF_CAPTURE|NEXUS_RENDER_LOG|h/w composer (?:enabled|disabled)|'
                         r'usesClientComposition|usesDeviceComposition|permission denial|'
                         r'permission denied|error', re.I)
    result = '\n'.join(line[:400] for line in text.splitlines() if pattern.search(line))
    return result[:2500] or 'no forced-client diagnostic evidence captured'


def window_excerpt(text, limit=2500):
    """Keep target WindowState fields together, without mixing windows."""
    lines = text.splitlines()
    important = re.compile(r'mCurrentFocus|mFocusedApp|mResumedActivity|mFrozen|mDisplayFrozen|'
                           r'mAppTransitionState|canReceiveKeys|mWallpaperTarget|NEXUS_USER_HOME_SAMPLE|'
                           r'NEXUS_DUMPSYS_END window windows', re.I)
    out = [line[:400] for line in lines if important.search(line)]
    headers = [i for i, line in enumerate(lines) if re.search(r'^\s*Window #\d+ Window\{', line)]
    fields = re.compile(r'mHasSurface|mDrawState|Surface:|mViewVisibility|isOnScreen|isVisible|'
                        r'isReadyForDisplay|canReceiveKeys|mAnimating|mAppDied|mObscured', re.I)
    for n, start in enumerate(headers):
        end = headers[n + 1] if n + 1 < len(headers) else len(lines)
        # Do not attribute later commands' fields to the final WindowState.
        for i in range(start + 1, end):
            if re.match(r'NEXUS_(?:(?:DUMPSYS|FOCUS_WALLPAPER|SF_DUMP|FOCUS_LOG)_(?:BEGIN|END)|FOCUS_PHASE)', lines[i]):
                end = i
                break
        if not re.search(r'QuickstepLauncher|FallbackHome|ImageWallpaper', lines[start], re.I):
            continue
        out.append(lines[start][:400])
        out.extend(line[:400] for line in lines[start + 1:end] if fields.search(line))
    return '\n'.join(out)[:limit] or 'no matching records in captured sample'


def launcher_window_excerpt(text):
    """Report launcher WindowState and its own fields, retaining dump status."""
    lines = text.splitlines()
    headers = [i for i, line in enumerate(lines) if re.search(r'^\s*Window #\d+ Window\{', line)]
    fields = re.compile(r'mHasSurface|mDrawState|mViewVisibility|isOnScreen|isVisible|'
                        r'isReadyForDisplay|canReceiveKeys|mAnimating|mAppDied|mObscured|mSurface=', re.I)
    result = [line[:400] for line in lines if re.match(r'NEXUS_(?:USER_HOME_SAMPLE|DUMPSYS_(?:BEGIN|END) window windows)', line)]
    found = False
    for n, start in enumerate(headers):
        if not re.search(r'com[.]android[.]launcher3/.*QuickstepLauncher', lines[start]):
            continue
        found = True
        end = headers[n + 1] if n + 1 < len(headers) else len(lines)
        for i in range(start + 1, end):
            if re.match(r'NEXUS_(?:(?:DUMPSYS|FOCUS_WALLPAPER|SF_DUMP|FOCUS_LOG)_(?:BEGIN|END)|FOCUS_PHASE)', lines[i]):
                end = i
                break
        result.append(lines[start][:400])
        result.extend(line[:400] for line in lines[start + 1:end] if fields.search(line))
    if not found:
        result.append('QuickstepLauncher window not captured in this sample')
    return '\n'.join(result)[:7000]


def traversal_log(text):
    """Keep direct draw-traversal observations and errors, not inferred events."""
    pattern = re.compile(r'(?i)ViewRootImpl|Choreographer|OpenGLRenderer|HWUI|'
                         r'performTraversals|performDraw|eglSwapBuffers|'
                         r'SurfaceFlinger.*(?:vsync|present|failed)|'
                         r'BufferQueueProducer.*(?:fail|error)|'
                         r'GRALLOC-GBM.*fail|GraphicBufferAllocator.*fail')
    lines = [line[:450] for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(lines[-60:])[-7000:] or 'no matching traversal records retained'


def focus_wallpaper_excerpt(text, limit=2500):
    """Preserve command status with selected fields, without inferring state."""
    pattern = (r'NEXUS_FOCUS_WALLPAPER_(?:BEGIN|END)|NEXUS_IMAGEWALLPAPER_PROCESSES|'
               r'mCurrentFocus|mFocusedApp|mAppTransitionState|mWallpaperTarget|'
               r'mPrevWallpaperTarget|ImageWallpaper|canReceiveKeys|Unknown command|'
               r'Unknown option|usage:|not found')
    return excerpt(text, pattern, limit=limit)


def target_layers(text, limit=2500, target_pattern=None):
    """Extract matching BufferLayer blocks and their own buffer metadata."""
    sections = []
    capture = False
    for line in text.splitlines():
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_BEGIN', line):
            capture = True
        if capture:
            sections.append(line)
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_END', line):
            capture = False
    if not sections:
        return 'SurfaceFlinger dump not captured'
    header = re.compile(r'^\s*\+\s*[A-Za-z]+Layer\s*\(')
    target = re.compile(target_pattern or r'QuickstepLauncher|ImageWallpaper|FallbackHome|StatusBar|NavigationBar', re.I)
    fields = re.compile(r'activeBuffer|layerStack|alpha|color=|flags=|visibleRegion|'
                        r'queued-frames|sourceCrop|z=', re.I)
    starts = [i for i, line in enumerate(sections) if header.search(line)]
    blocks = []
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(sections)
        if target.search(sections[start]):
            block = [sections[start][:400]]
            block.extend(line[:400] for line in sections[start + 1:end] if fields.search(line))
            # A matching container is not the content buffer. Prefer actual
            # buffer-backed layers before annotation limits truncate the output.
            priority = 0 if re.match(r'^\s*\+\s*Buffer[A-Za-z]*Layer\b', sections[start]) else 1
            blocks.append((priority, start, '\n'.join(block)))
    out = '\n'.join(block for _, _, block in sorted(blocks))
    return out[:limit] or 'target layers not found in captured dump'



def layer_hierarchy(text, limit=24000):
    """List SF hierarchy records in dump order; do not infer occlusion or pixels."""
    lines = text.splitlines()
    inside = False
    in_layer = False
    out = []
    for line in lines:
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_BEGIN', line):
            inside = True
            out.append(line)
            continue
        if not inside:
            continue
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_END', line):
            out.append(line)
            inside = False
            in_layer = False
            continue
        if re.match(r'^\s*\+\s*[A-Za-z]+Layer\s*\(', line):
            in_layer = True
            out.append(line[:500])
        elif in_layer and re.search(r'layerStack=|alpha=|visibleRegion|activeBuffer=', line, re.I):
            out.append(line[:500])
    if not out:
        return 'SurfaceFlinger dump not captured'
    result = '\n'.join(out)
    return result if len(result) <= limit else result[:limit] + '\n[truncated]'


def focus_hwc_dump(text, phase):
    """Extract the HWC subsection of a boot-scoped focus SF sample."""
    sample = focus_phase(text, phase)
    match = re.search(r'(?ms)^-- drm_hwcomposer --\s*$.*?(?=^-- .+ --\s*$|^GraphicBufferAllocator buffers:|^NEXUS_SF_DUMP_END|\Z)', sample)
    if not match:
        return 'HWC subsection not captured; presentation and atomic commits unknown'
    return match.group(0)[:7000]


def hwc_table(text, limit=12000):
    """Keep HWC composition table rows and target names from a recorded dump."""
    inside = False
    out = []
    for line in text.splitlines():
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_BEGIN', line):
            inside = True
            out.append(line)
        elif re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_END', line):
            if inside:
                out.append(line)
            inside = False
        elif inside and (re.search(r'\b(?:DEVICE|CLIENT|SOLID_COLOR|CURSOR|SIDEBAND)\b', line)
                         or re.search(r'usesClientComposition|usesDeviceComposition|hwcId=', line)
                         or re.search(r'^\s*(?:com[.]android[.]systemui[.]ImageWallpaper|.*QuickstepLauncher)#\d+\s*$', line)):
            out.append(line[:500])
    if not out:
        return 'SurfaceFlinger dump not captured'
    result = '\n'.join(out)
    return result if len(result) <= limit else result[:limit] + '\n[truncated]'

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
    selected = set()
    # Power/display lines and their own context precede layer evidence. Never
    # assign an unrelated layer's activeBuffer to a target component.
    power = re.compile(r'power.?mode|\bDPMS\b|display device|display state', re.I)
    layer = re.compile(r'QuickstepLauncher|ImageWallpaper|FallbackHome|StatusBar|NavigationBar', re.I)
    for i, line in enumerate(sections):
        if power.search(line):
            selected.update(range(i, min(len(sections), i + 3)))
        if layer.search(line):
            selected.add(i)
            for j in range(i + 1, min(len(sections), i + 6)):
                if re.match(r'^\s*\+\s*(?:Buffer|Container|Effect|Color|Dim)Layer\b', sections[j]):
                    break
                selected.add(j)
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_(?:BEGIN|END)', line):
            selected.add(i)
    evidence = '\n'.join(sections[i][:400] for i in sorted(selected))
    return evidence[:limit] or 'captured dump has no matching display or layer records'


def boot_scoped_sample(text, marker, tag):
    """Reject absent or mismatched boot IDs; disk marker alone is not live proof."""
    uid = marker.strip()
    if not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', uid):
        return '', 'current boot marker missing or invalid; cannot establish freshness'
    found = re.search(r'^' + re.escape(tag) + r'\b[^\n]*\bboot_id=([0-9a-f-]+)', text, re.M)
    if not found:
        return '', 'sample boot ID absent; cannot establish freshness'
    if found.group(1) != uid:
        return '', 'sample boot ID differs from on-disk boot marker; stale sample rejected'
    return text, 'matching on-disk boot IDs; corroborate current boot against serial marker'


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
                     'nexus-user-home-30.log', 'nexus-graphics-diag.log', 'nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log',
                     'nexus-events.buf', 'nexus-current-boot.id', 'nexus-focus-draw.log', 'nexus-unlock-home.log', 'nexus-post-unlock-home.log', 'nexus-postboot-monitor.log', 'nexus-postboot-settings.log', 'nexus-launch-lifecycle.log', 'nexus-home-trigger.log', 'nexus-early-home.log', 'nexus-wake-request.log', 'nexus-display-clock.log', 'nexus-force-client.log', 'nexus-render-logcat.log', 'nexus-drm-logcat.tmp', 'local/tmp/nexus-boot-progress.log'):
            dest = tmp / Path(name).name
            tombs.command(image, f'dump /{name} {dest}')
            if dest.is_file() and dest.stat().st_size <= tombs.MAX_FILE:
                texts[name] = dest.read_text(encoding='utf-8', errors='replace')
        freshness = {}
        marker = texts.get('nexus-current-boot.id', '')
        for name, tag in (('nexus-focus-draw.log', 'NEXUS_FOCUS_DRAW_BEGIN'),
                          ('nexus-postboot-monitor.log', 'NEXUS_POSTBOOT_BEGIN'),
                          ('nexus-postboot-settings.log', 'NEXUS_POSTBOOT_SETTINGS_BEGIN'),
                          ('nexus-unlock-home.log', 'NEXUS_UNLOCK_HOME_BEGIN'),
                          ('nexus-post-unlock-home.log', 'NEXUS_POST_UNLOCK_HOME_BEGIN'),
                          ('nexus-launch-lifecycle.log', 'NEXUS_LAUNCH_TRACE_BEGIN'),
                          ('nexus-user-home-0.log', 'NEXUS_USER_HOME_SAMPLE'),
                          ('nexus-user-home-30.log', 'NEXUS_USER_HOME_SAMPLE')):
            texts[name], freshness[name] = boot_scoped_sample(texts.get(name, ''), marker, tag)
        captures = {}
        listing = tombs.command(image, 'ls -p /').stdout
        for delay in (0, 90):
            name = f'nexus-sf-capture-{delay}.raw'
            if not re.search(rf'^NEXUS_SF_CAPTURE_END delay={delay} rc=0(?: |$)',
                             texts.get('nexus-force-client.log', ''), re.M):
                captures[delay] = {'valid': False, 'reason': 'capture success not recorded'}
                continue
            # Bound extraction using directory metadata before asking debugfs to dump.
            entries = [line.split('/') for line in listing.splitlines()]
            entries = [entry for entry in entries if len(entry) >= 7 and entry[5] == name
                       and entry[6].isdigit() and 0 < int(entry[6]) <= tombs.MAX_FILE]
            if not entries:
                captures[delay] = {'valid': False, 'reason': 'capture missing or exceeds bound'}
                continue
            dest = tmp / name
            tombs.command(image, f'dump /{name} {dest}')
            captures[delay] = screencap_facts(dest.read_bytes()) if dest.is_file() else {'valid': False, 'reason': 'capture extraction failed'}
        return {
            'BOOT_SAMPLE_FRESHNESS': json.dumps(freshness),
            'POSTBOOT_MONITOR': excerpt(texts.get('nexus-postboot-monitor.log', ''), r'NEXUS_POSTBOOT_', limit=10000),
            'POSTBOOT_SETTINGS': excerpt(texts.get('nexus-postboot-settings.log', ''), r'NEXUS_POSTBOOT_', limit=2000),
            'UNLOCK_HOME': excerpt(texts.get('nexus-unlock-home.log', ''), r'NEXUS_UNLOCK_HOME_|Starting:|Warning:|Error:', limit=4000),
            'POST_UNLOCK_HOME': excerpt(texts.get('nexus-post-unlock-home.log', ''), r'NEXUS_BOOTANIM_POSTBOOT_SAMPLE|bootanim|NEXUS_POST_UNLOCK_(?:HOME_|SETTING|PROPERTY|KEYGUARD|DATA_MOUNT)|Starting:|Warning:|Error:|keyguard|mShowingLockscreen|QuickstepLauncher|mCurrentFocus|mFocusedApp|mResumedActivity|topResumedActivity|mHasSurface|isVisible', limit=7000),
            'FOCUS_HWC_BEFORE': focus_hwc_dump(texts.get('nexus-focus-draw.log', ''), 'before'),
            'FOCUS_HWC_AFTER': focus_hwc_dump(texts.get('nexus-focus-draw.log', ''), 'after'),
            'LAUNCH_LIFECYCLE': excerpt(texts.get('nexus-launch-lifecycle.log', ''),
                r'NEXUS_LAUNCH_|com[.]android[.]launcher3|QuickstepLauncher|AndroidRuntime|FATAL EXCEPTION|VerifyError|ClassNotFoundException|signature|Caused by:', limit=10000),
            'PROVISIONING': excerpt(texts.get('nexus-focus-draw.log', ''), r'NEXUS_PROVISION_|NEXUS_LOCKSCREEN_|^1$', limit=3000),
            'FOCUS_DRAW_PROPERTIES': excerpt(texts.get('nexus-focus-draw.log', ''), r'NEXUS_FOCUS_PROPERTY|NEXUS_FOCUS_DRAW_BEGIN', limit=3000),
            'ANIMATION_DIAGNOSTIC': animation_excerpt(texts.get('nexus-focus-draw.log', '')),
            'FOCUS_DRAW_TRANSITIONS': excerpt(texts.get('nexus-focus-draw.log', ''), r'NEXUS_FOCUS_PHASE|mAppTransition|mOpeningApps|mClosingApps|allDrawn|mDrawn|mLastHidden|mStartingDisplayed|mWaitingToShow', limit=5000),
            'FOCUS_DRAW_COMMANDS': focus_command_excerpt(texts.get('nexus-focus-draw.log', '')),
            'FOCUS_DRAW_ACTIVITY': excerpt(texts.get('nexus-focus-draw.log', ''),
                r'NEXUS_FOCUS_PHASE|mCurrentFocus|mFocusedApp|mResumedActivity|mHasSurface|mDrawState|mViewVisibility|QuickstepLauncher|FallbackHome|mUserId|RUNNING_LOCKED', limit=6500),
            'FOCUS_DRAW_LAYERS_BEFORE': target_layers(focus_phase(texts.get('nexus-focus-draw.log', ''), 'before'), limit=4000),
            'FOCUS_DRAW_LAYERS_AFTER': target_layers(focus_phase(texts.get('nexus-focus-draw.log', ''), 'after'), limit=4000),
            'FOCUS_DRAW_STATUS': excerpt(texts.get('nexus-focus-draw.log', ''),
                r'NEXUS_FOCUS_(?:DRAW|COMMAND|PHASE|LOG)|NEXUS_DUMPSYS_(?:BEGIN|END)|NEXUS_SF_DUMP_(?:BEGIN|END)|bootanim|Exception|Error:', limit=6000),
            'FOCUS_DRAW_WINDOWS': launcher_window_excerpt(texts.get('nexus-focus-draw.log', '')),
            'FOCUS_DRAW_LAYERS': target_layers(texts.get('nexus-focus-draw.log', ''), limit=6000),
            'FOCUS_DRAW_RENDER': traversal_log(texts.get('nexus-focus-draw.log', '')),
            'DISPLAY_CLOCK': display_clock_excerpt(texts.get('nexus-display-clock.log', '')),
            'DISPLAY_POWER': display_power_excerpt(texts.get('nexus-display-clock.log', '') + '\n' + texts.get('nexus-wake-request.log', '')),
            'WAKE_REQUEST': excerpt(texts.get('nexus-wake-request.log', ''),
                r'NEXUS_WAKE|NEXUS_HOME|error|exception|denied', limit=3000),
            'LAUNCHER_WINDOW_0': launcher_window_excerpt(texts.get('nexus-user-home-0.log', '')),
            'LAUNCHER_WINDOW_30': launcher_window_excerpt(texts.get('nexus-user-home-30.log', '')),
            'LAUNCHER_LAYERS_COMPOSITION': target_layers(texts.get('nexus-composition.log', ''), limit=5000, target_pattern=r'QuickstepLauncher'),
            'LAUNCHER_LAYERS_HOTPLUG': target_layers(texts.get('nexus-hotplug.log', ''), limit=5000, target_pattern=r'QuickstepLauncher'),
            'TRAVERSAL_LOG': traversal_log('\n'.join(texts.get(n, '') for n in ('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-render-logcat.log'))),
            'SF_SCREENSHOT_0': json.dumps(captures[0]),
            'SF_SCREENSHOT_90': json.dumps(captures[90]),
            'RENDER_LOG': render_log_excerpt(texts.get('nexus-render-logcat.log', '') or texts.get('nexus-drm-logcat.tmp', '')),
            'FORCE_CLIENT': force_client_excerpt(texts.get('nexus-force-client.log', '')),
            'DIM_LAYERS_COMPOSITION': target_layers(texts.get('nexus-composition.log', ''), target_pattern=r'Dim|Color'),
            'HWC_TABLE_COMPOSITION': hwc_table(texts.get('nexus-composition.log', ''), limit=2500),
            'REPLAY': replay_note[:1000],
            'BOOT_PROGRESS': excerpt(texts.get('local/tmp/nexus-boot-progress.log', ''), r'NEXUS_BOOT_PROGRESS'),
            'SF_HOTPLUG': sf_dump(texts.get('nexus-hotplug.log', '')),
            'SF_COMPOSITION': sf_dump(texts.get('nexus-composition.log', '')),
            'TARGET_LAYERS': target_layers(texts.get('nexus-composition.log', '') + '\n' + texts.get('nexus-hotplug.log', '')),
            'WALLPAPER_LAYER_COMPOSITION': target_layers(texts.get('nexus-composition.log', ''), target_pattern=r'ImageWallpaper'),
            'LAUNCHER_LAYER_COMPOSITION': target_layers(texts.get('nexus-composition.log', ''), target_pattern=r'QuickstepLauncher'),
            'WALLPAPER_LAYER_HOTPLUG': target_layers(texts.get('nexus-hotplug.log', ''), target_pattern=r'ImageWallpaper'),
            'LAUNCHER_LAYER_HOTPLUG': target_layers(texts.get('nexus-hotplug.log', ''), target_pattern=r'QuickstepLauncher'),
            'WINDOW_0': window_excerpt(texts.get('nexus-user-home-0.log', '')),
            'WINDOW_30': window_excerpt(texts.get('nexus-user-home-30.log', '')),
            'FOCUS_WALLPAPER_0': focus_wallpaper_excerpt(texts.get('nexus-user-home-0.log', '')),
            'FOCUS_WALLPAPER_30': focus_wallpaper_excerpt(texts.get('nexus-user-home-30.log', '')),
            'KMS': excerpt(texts.get('nexus-hotplug.log', ''),
                r'NEXUS_DRM_PROBE_(?:CAP|RESOURCES|CRTC|ACTIVE_MODE|ACTIVE_FB|CONNECTOR|PLANE_TYPE|PLANE id)'),
            'WALLPAPER': excerpt('\n'.join(texts.values()),
                r'ImageWallpaper|WallpaperManager|default.wallpaper|NEXUS_WALLPAPER_FILES|framework-res[.]apk|wallpaper.*(?:error|fail|bind|draw)'),
            'COMPOSITION': excerpt('\n'.join(texts.values()),
                r'EGL_BAD|EGL.{0,40}(?:error|fail)|RenderEngine.{0,40}(?:error|fail)|'
                r'(?:error|fail).{0,60}(?:egl|composer|commit|present|gralloc|swiftshader)|'
                r'(?:composer|commit|present|gralloc|swiftshader).{0,60}(?:error|fail)|'
                r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_END'),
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
