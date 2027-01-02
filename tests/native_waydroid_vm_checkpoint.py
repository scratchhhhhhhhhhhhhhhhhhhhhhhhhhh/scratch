"""WHP Android candidate diagnostics. Fail unless Android second stage is observed.

Not usable-Home, renderer, input, branding or release certification. With
NEXUS_LIVE_WINDOW=1 the live player is opened and synthesiser-confirmed
virtio-input keys are sent through real Win32 messages; that still proves only
host-to-device delivery, not guest input handling or a usable launcher.
"""
import contextlib
import hashlib
import json
import os
import re
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import time


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for data in iter(lambda:f.read(4194304),b''):h.update(data)
    return h.hexdigest()


def copy_requested_cow(source, destination):
    """Verify a retained diagnostic overlay before copying; never fall back cold."""
    source, destination = Path(source), Path(destination)
    checksum = Path(str(source) + '.sha256')
    if not source.is_file() or not checksum.is_file():
        raise ValueError('Requested diagnostic COW or its checksum is missing')
    expected = checksum.read_text().strip()
    if len(expected) != 64 or any(c not in '0123456789abcdef' for c in expected):
        raise ValueError('Invalid diagnostic COW checksum')
    if sha(source) != expected:
        raise ValueError('Diagnostic COW checksum mismatch')
    if destination.exists():
        raise FileExistsError(destination)
    shutil.copyfile(source, destination)
    if sha(destination) != expected:
        raise ValueError('Diagnostic COW copy checksum mismatch')
    return expected


def emit(label,text):
    print('::notice::'+label+'='+text[-3000:].replace('%','%25').replace('\r','%0D').replace('\n','%0A'),flush=True)


WINDOW_TITLE = 'Nexus'
# VK codes the synth checkpoint already proves reach the guest through the real
# player message loop: DPAD_DOWN arrow, Enter and Escape.
LIVE_KEYS = (0x28, 0x0D, 0x1B)

# Linux 6.6 virtio-gpu exposes a DRM_MODE_CONNECTOR_VIRTUAL connector, named
# Virtual-1 for the first device. Ask DRM for the engine's 800x600 advertised
# mode; this is a preference, not evidence that HWC selected or presented it.
# Do not force the connector connected or change the mount-only probe.
HANDOFF_DRM_MODE = 'video=Virtual-1:800x600@60 drm.modeset=1 virtio-gpu.modeset=1'


def handoff_drm_mode(mode):
    """A bounded disposable mode request, not evidence of KMS selection."""
    if mode == '800x600':
        return HANDOFF_DRM_MODE
    if mode == '1024x768':
        return 'video=Virtual-1:1024x768@60 drm.modeset=1 virtio-gpu.modeset=1'
    raise ValueError('unsupported diagnostic DRM mode')


def verify_diagnostic_mode_inventory(inventory, mode):
    """Require matching image manifests for a non-default mode experiment."""
    handoff_drm_mode(mode)
    if mode == '800x600':
        return
    vendor = list(inventory.rglob('derived-vendor.json'))
    system = list(inventory.rglob('zygote64.json'))
    if len(vendor) != 1 or len(system) != 1:
        raise ValueError('non-default mode requires matching system and vendor build evidence')
    value = mode + '@60'
    v = json.loads(vendor[0].read_text())
    s = json.loads(system[0].read_text())
    if (v.get('properties', {}).get('debug.drm.mode.force') != value or
            'debug.drm.mode.force=' + value not in s.get('set_properties', [])):
        raise ValueError('requested diagnostic mode does not match disk manifests')


def ppm_facts(path):
    """Validate a bounded P6 capture and measure RGB, not padding or alpha.

    These pixel metrics do not establish that the image contains a desktop.
    """
    if not path.is_file():
        return {'exists': False}
    size = path.stat().st_size
    invalid = {'exists': True, 'valid': False, 'bytes': size, 'non_black_pixels': 0}
    if size > 1920 * 1080 * 3 + 4096:
        return {**invalid, 'reason': 'capture exceeds bound'}
    data = path.read_bytes()
    tokens, index = [], 0
    whitespace = b' \t\r\n'
    while len(tokens) < 4:
        while index < len(data) and data[index] in whitespace:
            index += 1
        if index < len(data) and data[index] == 35:
            while index < len(data) and data[index] not in b'\r\n':
                index += 1
            continue
        start = index
        while index < len(data) and data[index] not in whitespace:
            index += 1
        if index == start or index >= len(data):
            return {**invalid, 'reason': 'incomplete PPM header'}
        tokens.append(data[start:index].decode('ascii', 'replace'))
    try:
        width, height, maximum = map(int, tokens[1:])
    except ValueError:
        return {**invalid, 'header': tokens, 'reason': 'invalid PPM dimensions'}
    if tokens[0] != 'P6' or maximum != 255 or not (1 <= width <= 1920 and 1 <= height <= 1080):
        return {**invalid, 'header': tokens, 'reason': 'unsupported PPM format or dimensions'}
    # One separator follows maxval. Treat CRLF as one line ending, but never
    # strip further whitespace: an RGB pixel may itself begin with such bytes.
    index += 2 if data[index:index + 2] == b'\r\n' else 1
    pixels = data[index:]
    if len(pixels) != width * height * 3:
        return {**invalid, 'header': tokens, 'reason': 'incorrect PPM pixel length'}
    non_black = 0
    luminance = 0
    for offset in range(0, len(pixels), 3):
        r, g, b = pixels[offset:offset + 3]
        non_black += bool(r or g or b)
        luminance += 2126 * r + 7152 * g + 722 * b
    # Structure: the share of pixels equal to their right-hand neighbour and
    # to the one below. Random noise is near 0; a misaligned, banded frame sits
    # near 0.5; colour bars, a photo wallpaper and real UI are 0.7 and up.
    equal_right = 0
    equal_below = 0
    row_bytes = width * 3
    for row in range(height):
        start = row * row_bytes
        for offset in range(start, start + row_bytes - 3, 3):
            equal_right += pixels[offset:offset + 3] == pixels[offset + 3:offset + 6]
        if row + 1 < height:
            below = start + row_bytes
            for offset in range(start, start + row_bytes, 3):
                equal_below += pixels[offset:offset + 3] == pixels[below + offset - start:below + offset - start + 3]
    maximum_luminance = width * height * 255 * 10000
    return {'exists': True, 'valid': True, 'header': tokens, 'bytes': size,
            'non_black_pixels': non_black,
            'non_black_fraction': non_black / (width * height),
            'mean_luminance_fraction': luminance / maximum_luminance,
            'above_10_percent_mean_luminance': luminance * 10 > maximum_luminance,
            # The weaker axis decides. A one-pixel-wide frame is never structured.
            'uniform_neighbour_fraction': min(equal_right / (height * (width - 1)),
                                              equal_below / ((height - 1) * width)) if width > 1 and height > 1 else 0.0,
            'sampled_distinct_rgb': len({pixels[o:o + 3] for o in range(0, min(len(pixels), 300000), 3)})}


# The player window exists from process start, so readiness must mean real
# Android progress. NEXUS_VM_ANDROID_INIT_EXEC only proves the exec handoff.
BOOT_EVIDENCE = ('init: init second stage started!', "starting service 'zygote'",
                 'Executing service zygote', 'system_server')


def boot_evidence(serial_path, timing_path):
    """True once the guest has printed real boot progress, or the trace says so."""
    try:
        text = Path(serial_path).read_text(errors='replace')
    except OSError:
        text = ''
    if any(token in text for token in BOOT_EVIDENCE):
        return True
    try:
        trace = json.loads(Path(timing_path).read_text())
    except (OSError, ValueError):
        return False
    return trace.get('android_init_second_stage_ms') is not None


def fresh_boot_completed(serial):
    """A boot-complete observation must match this boot's diagnostic UUID."""
    uuid = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
    starts = list(re.finditer(r'NEXUS_DIAG_BOOT_ID=(' + uuid + r')(?=\s|$)', serial))
    if not starts:
        return False
    start = starts[-1]
    current = serial[start.end():]
    # The init property trigger has no PID claim. Scope it to this process's
    # latest diagnostic boot UUID; old logs and prior boots must not qualify.
    direct = '[NEXUS_BOOT_COMPLETED]' in current
    sampled = bool(re.search(r'NEXUS_FRESH_BOOT_COMPLETED boot_id=' + re.escape(start.group(1)) +
                             r' sys[.]boot_completed=1 system_server=[1-9][0-9]*(?=\s|$)', current))
    return direct or sampled


def fresh_user0_unlocked_uptime(serial):
    """Latest-boot, successful RUNNING_UNLOCKED observation, not a broadcast."""
    uuid = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
    starts = list(re.finditer(r'NEXUS_DIAG_BOOT_ID=(' + uuid + r')(?=\s|$)', serial))
    if not starts:
        return None
    start = starts[-1]
    match = re.search(r'NEXUS_USER0_UNLOCKED_STATE boot_id=' + re.escape(start.group(1)) +
                      r' uptime=([0-9]+(?:\.[0-9]+)?) system_server=[1-9][0-9]*(?=\s|$)',
                      serial[start.end():])
    return float(match.group(1)) if match else None


def fresh_home_requests_done(serial):
    """Bounded shell requests finished for this boot; not proof of success."""
    uuid = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
    starts = list(re.finditer(r'NEXUS_DIAG_BOOT_ID=(' + uuid + r')(?=\s|$)', serial))
    if not starts or not fresh_boot_completed(serial):
        return False
    start = starts[-1]
    return bool(re.search(r'NEXUS_EARLY_HOME_REQUESTS_DONE boot_id=' + re.escape(start.group(1)) +
                          r' home_rc=[0-9]+(?=\s|$)', serial[start.end():]))


def scanout_sample_path(base, index):
    return base if index == 0 else base.with_name(base.stem + f'-{index:02}.ppm')


# The engine's connector advertises exactly two modes: 800x600@60 and
# 4096x2160@60 (boot DY26), and the capture bound excludes 4K, so a real
# scanout at this engine carries an 800x600 header. The 1024x768 player era
# remains accepted for older artifacts. Either header must clear the same
# evidence bar: 10% of the mode's pixels non-black, or a 7% mean luminance.
SCANOUT_HEADERS = {('800', '600'), ('1024', '768')}


# Brightness and non-black counts alone accept noise: a frame of random pixels
# clears both thresholds. Real frames are made of uniform runs, so require that
# at least 60% of neighbours match on both axes. The field is mandatory.
STRUCTURE_MIN_UNIFORM = 0.6


def scanout_ready_for_input(frame):
    """A pixel threshold enables a probe, never claims launcher or input proof."""
    header = frame.get('header', [None, None, None])[1:3]
    if not frame.get('valid') or tuple(header) not in SCANOUT_HEADERS:
        return False
    if frame.get('uniform_neighbour_fraction', 0) < STRUCTURE_MIN_UNIFORM:
        return False
    return bool(frame.get('mean_luminance_fraction', 0) >= 0.07 or
                frame.get('non_black_pixels', 0) >= int(header[0]) * int(header[1]) // 10)


def available_scanout_samples(base):
    """Discover completed atomic-renamed samples, including indices above 99."""
    pattern = re.compile(re.escape(base.stem) + r'-(\d{2,})[.]ppm\Z')
    found = []
    for path in base.parent.glob(base.stem + '*.ppm'):
        if path == base:
            found.append((0, path))
        else:
            match = pattern.fullmatch(path.name)
            if match:
                found.append((int(match.group(1)), path))
    return sorted(found)


def select_scanout_sample(samples):
    """Return the brightest valid host snapshot; never use the stopped fallback."""
    valid = [sample for sample in samples if sample.get('valid')]
    if not valid:
        return {'exists': False, 'valid': False, 'reason': 'no active scanout sample'}
    qualifying = [sample for sample in valid if scanout_ready_for_input(sample)]
    return max(qualifying or valid, key=lambda sample: sample.get('mean_luminance_fraction', 0))


def launcher_scanout_stop_ready(reached, threshold_met):
    """Certification evidence observed: the framework's own launcher display
    line on serial plus a live scanout frame that cleared the pixel bar.
    Stopping on this pair ends the run while the launcher is on screen; the
    threshold flag is latched, so a later blanked frame cannot un-see it."""
    return reached.get('launcher') is not None and bool(threshold_met)

def retain_selected_scanout(sample_path, frame, samples, destination, enabled=False):
    """Optionally retain the selected active image without changing selection."""
    if enabled and frame.get('valid') and select_scanout_sample(samples) is frame:
        shutil.copyfile(sample_path, destination)
        return True
    return False



def live_window(exe, command, serial_path, stdout_path=None, stderr_path=None,
                ready=None, ready_timeout=150, settle=float(os.environ.get('NEXUS_LIVE_SETTLE', '110'))):
    """Open the player, wait for boot evidence, drive keys, and close it cleanly.

    The player window exists from process start, long before the vCPU runs, so
    keys are only sent once the guest has actually booted; closing earlier would
    stop the VM before any of its output exists.

    Returns the observed window facts. Never asserts guest input handling.
    """
    if sys.platform != 'win32':
        return {'opened': False, 'reason': 'not Windows'}
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.SendMessageW.restype = ctypes.c_ssize_t
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.PostMessageW.restype = wintypes.BOOL
    user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetClientRect.restype = wintypes.BOOL
    user.IsWindow.argtypes = [wintypes.HWND]
    user.IsWindow.restype = wintypes.BOOL
    # Start polling with the VM, independently of guest boot markers. A bright
    # frame is not proof of unlock, focus, presentation, or input delivery.
    request = Path('waydroid-handoff-live.request').resolve()
    output = Path('waydroid-handoff-live.ppm').resolve()
    status = Path('waydroid-handoff-live.status').resolve()
    if request.exists() or status.exists() or available_scanout_samples(output):
        raise ValueError('live scanout capture paths already exist')
    child_env = os.environ.copy()
    child_env.update({'NEXUS_LIVE_SCANOUT_REQUEST': str(request),
                      'NEXUS_LIVE_SCANOUT_OUTPUT': str(output),
                      'NEXUS_LIVE_SCANOUT_STATUS': str(status)})
    facts = {'opened': False, 'keys_sent': 0, 'closed': False,
             'cpus': int(os.environ.get('NEXUS_CPUS', '2'))}
    # The engine opens the serial log with create_new, so this must never
    # pre-create it; only append when a previous stage already left one.
    serial = open(serial_path, 'ab', buffering=0) if Path(serial_path).exists() else None
    with contextlib.ExitStack() as stack:
        if serial is not None:
            stack.enter_context(serial)
        stdout = stack.enter_context(open(stdout_path, 'wb'))
        stderr = stack.enter_context(open(stderr_path, 'wb'))
        request.write_text('poll active host scanout continuously\n')
        scanout_requested_at = time.monotonic()
        process = subprocess.Popen(command, stdout=stdout, stderr=stderr, env=child_env)
        try:
            hwnd = None
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and process.poll() is None:
                hwnd = user.FindWindowW('NexusNativeScanout', None)
                if hwnd:
                    break
                time.sleep(0.25)
            if not hwnd:
                facts['reason'] = 'player window never appeared'
                return facts
            facts['opened'] = True
            ready_deadline = time.monotonic() + ready_timeout
            facts['boot_evidence'] = False
            while time.monotonic() < ready_deadline and process.poll() is None:
                if ready is None or ready():
                    facts['boot_evidence'] = True
                    break
                time.sleep(0.5)
            if not facts['boot_evidence']:
                facts['reason'] = 'no boot evidence before key injection'
            # Do not send the old pre-boot priming keys. Input probes below
            # wait for this boot's completion marker and launcher capture gate.
            # Keep the VM running after the keys so system_server and the
            # launcher have time to start; closing now would stop the guest.
            # Progress is sampled so the evidence says what was reached.
            # 'system_server' alone matched the zygote service line, so the
            # probe reported the framework started when only zygote had.
            advance = {
                'surfaceflinger': "starting service 'surfaceflinger'",
                'zygote': "starting service 'zygote'",
                'system_server': 'com.android.server.SystemServer',
                'system_server_enter': 'SystemServer: Enter',
                # The scan is the longest phase of this boot, so the report has
                # to say whether the framework reached it and passed it.
                'package_manager': 'StartPackageManagerService',
                'boot_phase_500': 'OnBootPhase_500',
                'boot_phase_1000': 'OnBootPhase_1000',
                # A bare substring 'Launcher' is not evidence of Home: the
                # system image has /system/product/overlay/IconPackSamLauncher,
                # and the package scan logs that path while it is still
                # collecting certs. That matched at 164 s, the window closed,
                # and a boot that was still inside its package scan was
                # reported as having reached the launcher. The evidence that
                # Home is up is the framework saying so -- Home is the
                # activity the framework starts once systemReady has finished.
                # `Making services ready` is where systemReady begins; phase
                # 1000 is the framework's own last boot phase, and Home is
                # started immediately after it. Both are single lines the
                # framework writes itself, with no path or class name that can
                # collide with an overlay.
                'system_ready': 'Making services ready',
                'boot_phase_1000_reached': 'Starting phase 1000',
                'boot_completed': 'NEXUS_FRESH_BOOT_COMPLETED boot_id=',
                # Tokens are plain substrings, so these are the two literal
                # forms the framework uses: the activity task manager's
                # `Displayed <component>` and the process start line's
                # `... <pid>:com.android.launcher3/<user>` field. Both contain
                # the trailing slash, which no package-scan line does.
                'launcher': ('Displayed com.android.launcher3/',
                             ':com.android.launcher3/'),
            }
            reached = {}
            facts['launcher_input_capture_ready'] = False
            facts['launcher_input_capture_done'] = False
            facts['post_boot_key_sent'] = False
            facts['post_boot_tap_sent'] = False
            post_boot_injected_at = None
            capture_ready_at = None
            home_requests_done_at = None
            facts['live_scanout_requested'] = True
            facts['live_scanout_samples'] = []
            facts['live_scanout_threshold_met'] = False
            latest_scanout = None
            latest_scanout_index = -1
            settle_start = time.monotonic()
            settle_deadline = settle_start + settle
            while time.monotonic() < settle_deadline and process.poll() is None:
                try:
                    text = Path(serial_path).read_text(errors='replace')
                except OSError:
                    text = ''
                for name, token in advance.items():
                    if name in reached:
                        continue
                    tokens = token if isinstance(token, tuple) else (token,)
                    matched = fresh_boot_completed(text) if name == 'boot_completed' else any(each in text for each in tokens)
                    if matched:
                        # Time since the window opened: the remaining-settle
                        # figure read like a boot duration and was misread once.
                        reached[name] = round(time.monotonic() - settle_start, 1)
                if 'user0_unlocked_guest_uptime_seconds' not in facts:
                    unlocked_uptime = fresh_user0_unlocked_uptime(text)
                    if unlocked_uptime is not None:
                        facts['user0_unlocked_guest_uptime_seconds'] = unlocked_uptime
                        facts['user0_unlocked_host_seconds_after_scanout_request'] = round(
                            time.monotonic() - scanout_requested_at, 3)
                if fresh_home_requests_done(text) and home_requests_done_at is None:
                    home_requests_done_at = time.monotonic()
                    facts['home_requests_done'] = True
                for index, sample_path in available_scanout_samples(output):
                    frame = ppm_facts(sample_path)
                    frame.update({'index': index, 'path': sample_path.name,
                                  'observed_seconds_after_request': round(time.monotonic() - scanout_requested_at, 3),
                                  'host_file_modified_unix_seconds': sample_path.stat().st_mtime,
                                  'host_observed_unix_seconds': time.time()})
                    facts['live_scanout_samples'].append(frame)
                    # Retain only the same selected sample as the metrics, and
                    # only for an explicit disposable diagnostic. This is a
                    # host snapshot, not proof of a usable desktop.
                    retain_selected_scanout(sample_path, frame, facts['live_scanout_samples'],
                                            'waydroid-observed-best.ppm',
                                            enabled=os.environ.get('NEXUS_RETAIN_SCANOUT_DIAGNOSTIC') == '1')
                    # Retain metadata for every sample; bounded capture keeps at
                    # most one additional PPM, never the whole sample sequence.
                    sample_path.unlink()
                    print('NEXUS_LIVE_SCANOUT_METRICS ' + json.dumps(frame), flush=True)
                    latest_scanout, latest_scanout_index = frame, index
                    if scanout_ready_for_input(frame) and not facts['live_scanout_threshold_met']:
                        facts['live_scanout_threshold_met'] = True
                        facts['live_scanout_threshold_sample'] = frame
                # A disabled scanout must not leave an earlier bright frame
                # eligible for injection. Do not treat the status as pixels.
                if status.is_file():
                    status_text = status.read_text(errors='replace')
                    unavailable = re.match(r'unavailable index=(\d+)', status_text)
                    if unavailable and int(unavailable.group(1)) > latest_scanout_index:
                        latest_scanout, latest_scanout_index = None, int(unavailable.group(1))
                # Diagnostic host messages after boot; only guest-side evdev
                # and Android observations can prove delivery. A resumed app or
                # SendMessage return code alone is not input verification.
                if fresh_boot_completed(text) and 'NEXUS_LAUNCHER_INPUT_CAPTURE_READY' in text and capture_ready_at is None:
                    capture_ready_at = time.monotonic()
                    facts['launcher_input_capture_ready'] = True
                if 'NEXUS_LAUNCHER_INPUT_CAPTURE_DONE' in text:
                    facts['launcher_input_capture_done'] = True
                if (home_requests_done_at is not None and time.monotonic()-home_requests_done_at >= 6 and
                        capture_ready_at is not None and not facts['launcher_input_capture_done'] and
                        facts['live_scanout_threshold_met'] and not facts['post_boot_key_sent'] and latest_scanout is not None and
                        scanout_ready_for_input(latest_scanout) and
                        time.time() - latest_scanout['host_file_modified_unix_seconds'] < 5):
                    facts['input_probe_host_unix_seconds'] = time.time()
                    facts['input_probe_capture_ready'] = capture_ready_at is not None and not facts['launcher_input_capture_done']
                    user.SendMessageW(hwnd, 0x100, 0xac, 0x000F0001)  # KEY_HOMEPAGE
                    user.SendMessageW(hwnd, 0x101, 0xac, 0xC00F0001)
                    facts['post_boot_key_sent'] = True
                    post_boot_injected_at = time.monotonic()
                    rect = wintypes.RECT()
                    if user.GetClientRect(hwnd, ctypes.byref(rect)):
                        x = max(0, (rect.right-rect.left)//2)
                        y = max(28, 28+(rect.bottom-rect.top-28)//2)
                        pos = (y << 16) | (x & 0xffff)
                        user.SendMessageW(hwnd, 0x201, 1, pos)
                        user.SendMessageW(hwnd, 0x202, 0, pos)
                        facts['post_boot_tap_sent'] = True
                if launcher_scanout_stop_ready(reached, facts['live_scanout_threshold_met']):
                    # Read-only early stop on the certification evidence pair;
                    # it never forces the display or injects input. Idling to
                    # the full budget only let the display blank (boots
                    # DY22/DY24 finished fresh but captured black because the
                    # window ran the whole run and the panel idle-blanked).
                    facts['launcher_scanout_stop'] = True
                    facts['launcher_scanout_stop_seconds'] = round(
                        time.monotonic() - settle_start, 1)
                    break
                if (post_boot_injected_at is not None and
                        facts['launcher_input_capture_done'] and
                        time.monotonic()-post_boot_injected_at >= 10):
                    break
                time.sleep(0.5)
            facts['reached'] = reached
            facts['still_running'] = process.poll() is None
            if user.IsWindow(hwnd):
                user.PostMessageW(hwnd, 0x10, 0, 0)
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    facts['reason'] = 'player did not close after WM_CLOSE'
            else:
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
            facts['live_scanout_status'] = status.read_text(errors='replace').strip() if status.is_file() else 'not captured'
            facts['closed'] = process.returncode is not None
            facts['returncode'] = process.returncode
            # The engine's own bound is the authority on why the guest stopped;
            # without it a truncated boot looks like a guest fault.
            for path in (stderr_path, stdout_path):
                try:
                    tail = Path(path).read_text(errors='replace')[-4000:]
                except OSError:
                    continue
                for line in tail.splitlines():
                    if 'deadline' in line.lower() or 'budget' in line.lower():
                        facts.setdefault('engine_notes', []).append(line.strip()[:300])
        finally:
            if process.poll() is None:
                process.kill()
    return facts


def timing_json(path):
    """Read the engine's host-monotonic boot trace; never invent values."""
    if not path.is_file():
        return {'available': False}
    try:
        trace = json.loads(path.read_text())
    except ValueError as error:
        return {'available': False, 'reason': 'unparseable: ' + str(error)}
    keys = ('header_validated_ms', 'vm_ready_ms', 'vcpu_run_requested_ms', 'linux_banner_ms',
            'linux_userspace_ready_ms', 'android_init_second_stage_ms', 'android_home_ready_ms',
            'stopped_ms', 'target_met', 'android_home_target_ms', 'total_boot_verified',
            # When console output crossed each megabyte, on the same clock as
            # the stage timings above.
            'serial_mb_timeline_ms')
    return {'available': True, 'clock': trace.get('clock'), **{k: trace.get(k) for k in keys}}


def data_mount_mode(value):
    """Select only an explicitly requested disposable, non-certifying mount."""
    if value == '0':
        return ''
    if value == '1':
        return ' nexus.data_mount=unsafe_diagnostic'
    raise ValueError('invalid disposable data mount mode')


def client_composition_mode(value):
    """Select a disposable SurfaceFlinger diagnostic, never a certification."""
    if value == '0':
        return ''
    if value == '1':
        return ' nexus.force_client_diagnostic=1'
    raise ValueError('invalid client composition diagnostic mode')


def drm_owner_mode(value):
    """Select a disposable DRM ownership diagnostic, never certification."""
    if value == '0':
        return ''
    if value == '1':
        return ' nexus.drm_owner_diagnostic=1'
    raise ValueError('invalid DRM ownership diagnostic mode')


def display_preactivate_mode(value):
    """Select the disposable crtc pre-activation diagnostic, never certification."""
    if value == '0':
        return ''
    if value == '1':
        return ' nexus.display_preactivate=1'
    raise ValueError('invalid display pre-activation diagnostic mode')


def force_first_present_mode(value):
    """Select the disposable forced-first-present diagnostic, never certification."""
    if value == '0':
        return ''
    if value == '1':
        return ' nexus.force_first_present=1'
    raise ValueError('invalid forced first present diagnostic mode')


def subprocess_timeout(stage, run_seconds):
    """Allow the engine deadline plus bounded process startup and shutdown time."""
    if stage == 'mount':
        return 230
    if stage != 'handoff':
        raise ValueError('unknown VM stage')
    # Match the Rust engine's unsigned parsing, default and clamp. The host
    # watchdog is not the guest run budget; it only catches a stuck engine.
    value = str(run_seconds).strip()
    digits = value[1:] if value.startswith('+') else value
    significant = digits.lstrip('0') or '0'
    if not digits or not digits.isascii() or not digits.isdecimal() or len(significant) > 20:
        seconds = 600
    else:
        parsed = int(significant)
        seconds = min(max(parsed, 600), 3600) if parsed <= 2**64 - 1 else 600
    return seconds + 120


def main():
    kernel=Path('apic-kernel/bzImage').resolve();base=Path('android-disk/phase3-guest.zlag').resolve()
    ramdisk=Path('vm-init/phase3-vm-init.cpio').resolve()
    exe=Path('rust/nexus-engine/target/release/nexus-engine.exe').resolve()
    reports=list(Path('inventory').rglob('zlag-sha256.txt'))
    if len(reports)!=1: raise ValueError('Missing/ambiguous ZLAG checksum')
    expected=dict(line.split(maxsplit=1) for line in reports[0].read_text().splitlines())
    checksums={parts[1]:parts[0] for line in Path('apic-kernel/SHA256SUMS.txt').read_text().splitlines() if len(parts:=line.split())==2}
    if sha(kernel)!=checksums.get('bzImage'): raise ValueError('kernel checksum mismatch')
    # sha256sum output is '<digest> <filename>'.
    target=next(iter(expected))
    before=sha(base)
    if before!=target: raise ValueError('ZLAG checksum mismatch')
    # Two vCPUs are requested; engine and kernel use the same knob. No boot
    # performance or stability improvement is inferred from the setting.
    cpus=int(os.environ.get('NEXUS_CPUS', '2'))
    # 3072 MiB is the engine's own ceiling (kernel::parse_ram_mib accepts
    # 128..=3072), so 4 GiB is not reachable without changing the contract. A
    # measured boot had 2.0 GiB with ~1.5 GiB available, so memory was not the
    # constraint, but the guest reports this value at boot and it is worth
    # ruling out under the full framework load.
    ram_mib=int(os.environ.get('NEXUS_RAM_MIB', '3072'))
    # Emulated SMP livelocks the scheduler under RCU load: three separate runs
    # logged `rcu_sched detected expedited stalls ... Sending NMI from CPU 1 to
    # CPUs 0` with the faulting frame inside load_balance(), and those runs died
    # hundreds of seconds before reaching the framework. Expedited grace periods
    # are the trigger -- they interrupt a vCPU that is already spinning in
    # load_balance() -- so normal grace periods are requested instead, and the
    # dynticks-idle state that leaves a vCPU's clock off is disabled. The two
    # stall knobs then stop a detection from being reported and set its window
    # well outside a healthy boot. Verified present in this 6.6 kernel:
    # rcu_expedited, rcu_cpu_stall_suppress and rcu_cpu_stall_timeout are
    # module_params in kernel/rcu/update.c and nohz is an early_param.
    cmd=(f'console=ttyS0,115200 earlyprintk=serial,ttyS0,115200 nokaslr '
         f'acpi=off pci=off maxcpus={cpus} nmi_watchdog=0 panic=-1 printk.devkmsg=on '
         # kernel/rcu/update.c sets MODULE_PARAM_PREFIX "rcupdate.", so the
         # variable `rcu_expedited` is only settable at boot as
         # rcupdate.rcu_expedited. Passing it bare left it in the kernel's
         # "Unknown kernel command line parameters" list, i.e. it did nothing.
         'rcupdate.rcu_expedited=0 rcupdate.rcu_cpu_stall_suppress=1 '
         'rcupdate.rcu_cpu_stall_timeout=120 nohz=off '
         'virtio_mmio.device=4K@0xd0000000:5 '
         # drm.fbdev_emulation=0 was set to stop the kernel's virtio_gpudrmfb
         # client from taking DRM master at probe time: on the pinned kernel
         # (50302560421) the composer logged "DRM/KMS master access required"
         # and fell back to a headless null-display (boots 50359800215,
         # 50421167754). That experiment predated every guard now in the
         # image. Boot DY17 proved the alternative dead end: with fbdev off
         # the crtc only activates through the composer's own first commit,
         # which never happens because the composer applies power mode only
         # inside its next present and that present needs the vsync of an
         # active crtc (boots DY6/DY8: pipeline bound, crtc active=0, zero
         # frames). The kernel fbcon client activates the crtc with a real
         # framebuffer at probe time — the exact state a real device's
         # composer takes over on every boot — so the composer is given that
         # state instead: fbdev on, vsync from boot, display pre-activated
         # with genuine scanout memory. The parameter is real only because
         # the kernel build enables DRM_FBDEV_EMULATION and the framebuffer
         # console; on the earlier kernel where the config disabled the
         # client this parameter was a silent no-op and every boot stayed
         # scanout-dark (boots DY29-DY35: pipeline bound, set=0). If the
         # handoff still refuses, the composer-master gate and the
         # master-transition watcher now on the console name the failing
         # step.
         'drm.fbdev_emulation=1 '
         'androidboot.hardware=waydroid androidboot.selinux=permissive rdinit=/init '
         # `androidboot.` prefixes become the `ro.boot.*` properties, which are
         # set before init runs and cannot be rewritten by a later build.prop.
         # The keyguard property LockSettingsService reads is therefore also
         # supplied here, so a lock screen cannot survive an image whose
         # property file is missed: ro.boot.lockscreen_disable_default becomes
         # nothing on its own, but init's property override for a `ro.` value
         # already set is harmless, and the image-side property is the one that
         # takes effect. This is belt and braces, not the mechanism.
         'androidboot.keyguard_disable_default=1 '
         'androidboot.setupwizard_mode=DISABLED')
    results=[]
    unsafe_mount = data_mount_mode(os.environ.get('NEXUS_UNSAFE_DATA_MOUNT', '0'))
    force_client = client_composition_mode(os.environ.get('NEXUS_FORCE_CLIENT_DIAGNOSTIC', '0'))
    drm_owner = drm_owner_mode(os.environ.get('NEXUS_DRM_OWNER_DIAGNOSTIC', '0'))
    display_preactivate = display_preactivate_mode(os.environ.get('NEXUS_DISPLAY_PREACTIVATE', '0'))
    force_first_present = force_first_present_mode(os.environ.get('NEXUS_FORCE_FIRST_PRESENT', '0'))
    focus_draw = os.environ.get('NEXUS_FOCUS_DRAW_DIAGNOSTIC', '0')
    if focus_draw not in ('0', '1'):
        raise ValueError('Invalid focus draw diagnostic')
    no_animation = os.environ.get('NEXUS_NO_ANIMATION_DIAGNOSTIC', '0')
    if no_animation not in ('0', '1') or (no_animation == '1' and focus_draw != '1'):
        raise ValueError('Animation diagnostic requires focus draw diagnostic')
    watchdog_stack = os.environ.get('NEXUS_WATCHDOG_STACK_DIAGNOSTIC', '0')
    # The task sampler is armed with the data-collection boots only: its delay
    # fallback can busy-wait, which cert runs must never carry.
    task_sampler = os.environ.get('NEXUS_TASK_SAMPLER', '0')
    if watchdog_stack not in ('0', '1'):
        raise ValueError('Invalid watchdog stack diagnostic')
    emit('WAYDROID_DRM_OWNER_REQUEST', 'diagnostic_not_certifiable' if drm_owner else 'standard')
    emit('WAYDROID_CLIENT_COMPOSITION_REQUEST', 'forced_diagnostic_not_certifiable' if force_client else 'standard')
    emit('WAYDROID_DATA_MOUNT_REQUEST', 'unsafe_diagnostic_not_certifiable' if unsafe_mount else 'standard')
    requested_mode = os.environ.get('NEXUS_DRM_MODE', '800x600')
    verify_diagnostic_mode_inventory(Path('inventory'), requested_mode)
    HANDOFF_DRM_MODE = handoff_drm_mode(requested_mode)
    emit('WAYDROID_REQUESTED_DRM_MODE', HANDOFF_DRM_MODE)
    live=os.environ.get('NEXUS_LIVE_WINDOW') == '1'
    for stage in ('mount','handoff'):
        prefix='waydroid-'+stage
        log=Path(prefix+'.log');out=Path(prefix+'.stdout');err=Path(prefix+'.stderr')
        command=[str(exe),'boot-kernel-disk-create' if stage=='mount' else 'probe-android-observe-create',
                 str(kernel),str(log.resolve()),cmd+(' nexus.handoff=1 virtio_mmio.device=4K@0xd0006000:7 virtio_mmio.device=4K@0xd0007000:9 '+HANDOFF_DRM_MODE if stage=='handoff' else ''),
                 str(ramdisk),str(base),str(Path(prefix+'.cow').resolve()),'--apic-probe',f'--cpus={cpus}',f'--ram-mib={ram_mib}']
        if stage=='handoff':
            # Argument 4 is the guest command line; argument 3 is the serial path.
            command[4] += unsafe_mount
            command[4] += force_client
            command[4] += drm_owner
            command[4] += display_preactivate
            command[4] += force_first_present
            if focus_draw == '1': command[4] += ' nexus.focus_draw_diagnostic=1'
            if no_animation == '1': command[4] += ' nexus.no_animation_diagnostic=1'
            if watchdog_stack == '1': command[4] += ' nexus.watchdog_stack_diagnostic=1'
            if task_sampler == '1': command[4] += ' nexus.task_sampler=1'
            command+=['--gpu-probe',f'--framebuffer={prefix}.ppm']
            # A live player already installs its own virtio-input device; the
            # scripted probe backend cannot be combined with it.
            if not live:command.append('--input-probe')
        # A previously kept overlay is fed back in as this stage's overlay, which
        # is how a diagnostic run resumes compiling where the last one stopped.
        start_cow=os.environ.get('NEXUS_COW_IN','')
        if stage=='handoff' and start_cow:
            cow_hash=copy_requested_cow(start_cow, prefix+'.cow')
            command[1]='probe-android-observe-open'
            emit('WAYDROID_COW_RESUMED',json.dumps({'from':start_cow,
                 'sha256':cow_hash, 'non_certifying_diagnostic':True, 'clean_shutdown_verified':False,
                 'bytes':Path(prefix+'.cow').stat().st_size}))
        window=None
        host_timeout=None
        host_timed_out=False
        started=time.monotonic()
        if stage=='handoff' and live:
            command.append('--window')
            window=live_window(exe,command,log,out,err,
                               ready=lambda: boot_evidence(log,Path(str(log)+'.timing.json')))
            code=window.get('returncode')
        else:
            host_timeout = subprocess_timeout(stage, os.environ.get('NEXUS_ANDROID_RUN_SECONDS', '600'))
            host_timed_out = False
            try:
                with out.open('wb') as o,err.open('wb') as e:
                    p=subprocess.run(command,stdout=o,stderr=e,timeout=host_timeout)
                code=p.returncode
            except subprocess.TimeoutExpired:
                host_timed_out = True
                code=None
        elapsed_ms=int((time.monotonic()-started)*1000)
        # A diagnostic run may hand its overlay back, so the next run starts
        # with whatever the last one compiled already on disk. The Android
        # first boot pays a one-time dexopt of every system app, and on two
        # emulated vCPUs that cost is larger than any single run budget. This is
        # still a disposable overlay, re-derived from the untouched base image
        # every time; keeping it only carries forward compilation output, and
        # only when a workflow asks to carry it.
        if stage=='handoff' and os.environ.get('NEXUS_KEEP_COW') == '1' and Path(prefix+'.cow').is_file():
            stamp=sha(Path(prefix+'.cow'))
            Path('waydroid-handoff.cow.sha256').write_text(stamp)
            emit('WAYDROID_COW_KEPT',json.dumps({'bytes':Path(prefix+'.cow').stat().st_size,'sha256':stamp}))
        serial=log.read_text(errors='replace') if log.exists() else ''
        stderr=err.read_text(errors='replace') if err.exists() else ''
        for line in stderr.splitlines():
            if line.startswith('NATIVE_GPU_SNAPSHOT '): emit('WAYDROID_GPU_SNAPSHOT', line)
            if line.startswith('NATIVE_BLOCK_SYNC_SNAPSHOT '): emit('WAYDROID_BLOCK_SYNC_SNAPSHOT', line)
        # RenderEngine's report is the gralloc-ready signal. AOSP names it
        # "EGL information", but this image's RenderEngine (LineageOS-era)
        # prints "OpenGL ES informations" after SwiftShader initializes —
        # boot 50421167754 shows that line with a working allocator, and the
        # historical display-success run 49247325894 failed this same gate
        # only because the AOSP string never existed here. Accept both
        # spellings so the gate measures render-engine readiness, not the
        # vendor's phrasing.
        checks={name:token in serial for name,token in {
            'mount_system':'NEXUS_VM_INIT_MOUNT_OK target=/newroot source=/dev/vda1',
            'mount_vendor':'NEXUS_VM_INIT_MOUNT_OK target=/newroot/vendor source=/dev/vda2',
            'mount_data':'NEXUS_VM_INIT_MOUNT_OK target=/newroot/data source=/dev/vda3',
            'mounts_complete':'NEXUS_VM_MOUNTS_COMPLETE',
            'handoff_exec':'NEXUS_VM_ANDROID_INIT_EXEC',
            'android_second_stage':'init: init second stage started!',
            'surfaceflinger_started':"starting service 'surfaceflinger'",
        }.items()}
        checks['gralloc_ready'] = ('EGL information' in serial) or ('OpenGL ES informations' in serial)
        if stage == 'handoff':
            checks['fresh_boot_completed'] = fresh_boot_completed(serial)
        timings=timing_json(Path(str(log.resolve())+'.timing.json'))
        # The engine's deadline and the observe window are two separate
        # stopwatches, and only the engine's stops the guest. Saying which one
        # ended the run is the difference between "the boot stalled" and "the
        # harness was free to wait longer".
        emit('WAYDROID_'+stage.upper()+'_CLOCK',json.dumps({
            'wall_ms':elapsed_ms,
            'host_timeout_s':host_timeout,
            'host_timed_out':host_timed_out,
            'engine_deadline_s':os.environ.get('NEXUS_ANDROID_RUN_SECONDS','600'),
            'observe_window_s':os.environ.get('NEXUS_LIVE_SETTLE','110'),
            'engine_notes':[line for line in stderr.splitlines()
                            if 'deadline' in line.lower() or 'budget' in line.lower()][-4:],
        }))
        frame=ppm_facts(Path(prefix+'.ppm')) if stage=='handoff' else {'exists':False}
        live_frame=select_scanout_sample(window.get('live_scanout_samples', [])) if stage=='handoff' and live and window else {'exists':False}
        # The engine's serial timeline is the only clock shared with the stage
        # timings, so it is carried into the report instead of being inferred.
        sample={'stage':stage,'returncode':code,'host_timeout_s':host_timeout,
                'host_timed_out':host_timed_out,'checks':checks,'wall_ms':elapsed_ms,
                'host_timings':timings,'framebuffer':frame,'live_framebuffer':live_frame,'live_window':window,
                'serial_tail':serial[-12000:],'stderr_tail':stderr[-12000:]}
        results.append(sample)
        Path('waydroid-checkpoint.json').write_text(json.dumps({'verified':False,'samples':results},indent=2))
        emit('WAYDROID_'+stage.upper()+'_CHECKS',json.dumps(checks));emit('WAYDROID_'+stage.upper()+'_SERIAL',serial)
        # A stage that never reached its own milestone must say so, otherwise a
        # truncated run looks like a failing subsystem.
        emit('WAYDROID_'+stage.upper()+'_MISSING',json.dumps([k for k,v in checks.items() if not v]))
        emit('WAYDROID_'+stage.upper()+'_ERROR',stderr)
        emit('WAYDROID_'+stage.upper()+'_TIMING',json.dumps({'wall_ms':elapsed_ms,'host':timings}))
        if stage=='handoff':
            emit('WAYDROID_HANDOFF_FRAMEBUFFER',json.dumps(frame))
            emit('WAYDROID_HANDOFF_LIVE_FRAMEBUFFER',json.dumps(live_frame))
    if sha(base)!=before: raise ValueError('Read-only ZLAG base changed')
    if os.environ.get('NEXUS_COLLECT_DATA') == '1' and Path('waydroid-handoff.cow').is_file():
        try:
            spec=importlib.util.spec_from_file_location('cow_export','guest-os/tools/export_cow_partition.py')
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
            info=module.export_partition(base,Path('waydroid-handoff.cow'),Path('waydroid-data.img.gz'),before)
            emit('WAYDROID_DATA_SNAPSHOT',json.dumps(info))
        except Exception as error:
            emit('WAYDROID_DATA_SNAPSHOT_FAILURE',str(error))
    # The mount stage is deliberately bounded and is cut short when a VM runs
    # slowly, so the partition mounts are read from the handoff log, which holds
    # the whole boot; the mount stage only has to have produced evidence.
    mounts = results[1]['checks']
    if not all(mounts[k] for k in ('mount_system','mount_vendor','mount_data','mounts_complete')):
        raise RuntimeError('Partition mounts were not observed in the boot log')
    if not results[1]['checks']['android_second_stage']:
        raise RuntimeError('Android second-stage init not observed; not a boot success')
    handoff=results[1]
    frame=handoff['live_framebuffer'] if live else handoff['framebuffer']
    target_met=bool(handoff['host_timings'].get('target_met'))
    summary={'android_second_stage':True,
             'surfaceflinger_started':handoff['checks']['surfaceflinger_started'],
             'gralloc_ready':handoff['checks']['gralloc_ready'],
             'non_black_pixels':frame.get('non_black_pixels',0),
             'home_ready_ms':handoff['host_timings'].get('android_home_ready_ms'),
             'target_met':target_met,
             'live_window':handoff['live_window'],
             'branding_verified':False, 'unsafe_data_mount':bool(unsafe_mount),
             'force_client_diagnostic':bool(force_client), 'drm_owner_diagnostic':bool(drm_owner),
             'display_preactivate_diagnostic':bool(display_preactivate),
             'force_first_present_diagnostic':bool(force_first_present)}
    emit('WAYDROID_HANDOFF_SUMMARY',json.dumps(summary))
    if not handoff['checks']['fresh_boot_completed']:
        raise RuntimeError('Fresh boot-completed marker not observed; desktop is unverified')
    if not handoff['checks']['surfaceflinger_started']:
        raise RuntimeError('SurfaceFlinger never started; no graphics evidence beyond second stage')
    if not frame.get('valid') or not frame.get('non_black_pixels'):
        raise RuntimeError('virtio-gpu capture is invalid or black; desktop is unverified')
    if not scanout_ready_for_input(frame):
        raise RuntimeError('No qualifying scanout threshold; desktop is unverified')
    if focus_draw == '1':
        raise RuntimeError('Focus and draw diagnostic cannot certify a release')
    if unsafe_mount:
        raise RuntimeError('Unsafe disposable data mount cannot certify a release')
    if force_client:
        raise RuntimeError('Forced client composition diagnostic cannot certify a release')
    if drm_owner:
        raise RuntimeError('DRM ownership diagnostic cannot certify a release')
    if display_preactivate:
        raise RuntimeError('Display pre-activation diagnostic cannot certify a release')
    if force_first_present:
        raise RuntimeError('Forced first present diagnostic cannot certify a release')
    raise RuntimeError('Experimental observe reached a non-black scanout only; Home, launcher input and '
                       'branding remain unverified and this is not a release certification')


if __name__=='__main__':
    try: main()
    except Exception as error:
        emit('WAYDROID_CHECKPOINT_FAILURE',str(error));sys.exit(1)
