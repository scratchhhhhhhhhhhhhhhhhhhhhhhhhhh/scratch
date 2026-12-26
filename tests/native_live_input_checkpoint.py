"""Windows WHP diagnostic: real Win32 player messages -> virtio-input -> evdev.

Synthetic window messages, not a physical keyboard/mouse or Android test.
Guest PID1 independently compares every event and logs actual records.
"""
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_live_input_initramfs import initramfs

EVENTS = [
    (1, 30, 1), (0, 0, 0), (1, 30, 2), (0, 0, 0),
    (1, 30, 0), (0, 0, 0), (1, 30, 1), (0, 0, 0),
    (2, 0, 10), (2, 1, -5), (0, 0, 0),
    (1, 330, 1), (3, 57, 1), (3, 0, 4511), (3, 1, 3665),
    (3, 53, 4511), (3, 54, 3665), (1, 272, 1), (0, 0, 0),
    (2, 0, 10), (2, 1, 10), (0, 0, 0),
    (3, 0, 4921), (3, 1, 4212), (3, 53, 4921), (3, 54, 4212), (0, 0, 0),
    (2, 8, 1), (0, 0, 0), (3, 57, -1), (1, 30, 0),
    (1, 272, 0), (1, 330, 0), (0, 0, 0),
    (1, 330, 1), (3, 57, 1), (3, 0, 16424), (3, 1, 16438),
    (3, 53, 16424), (3, 54, 16438), (1, 272, 1), (0, 0, 0),
    (3, 57, -1), (1, 330, 0), (1, 272, 0), (0, 0, 0),
]


def main():
    if sys.platform != 'win32':
        raise RuntimeError('Windows WHP required')
    user = ctypes.WinDLL('user32', use_last_error=True)
    # Match the native window's per-monitor-v2 coordinate space; client and
    # non-client metrics must not be DPI-virtualized between processes.
    user.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    if not user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        raise OSError(ctypes.get_last_error(), 'SetProcessDpiAwarenessContext failed')
    user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT]
    def resize_client(hwnd, width, height):
        client, outer = wintypes.RECT(), wintypes.RECT()
        if not user.GetClientRect(hwnd, ctypes.byref(client)) or not user.GetWindowRect(hwnd, ctypes.byref(outer)):
            raise OSError(ctypes.get_last_error(), 'get window geometry')
        dw = (outer.right-outer.left) - (client.right-client.left)
        dh = (outer.bottom-outer.top) - (client.bottom-client.top)
        if not user.SetWindowPos(hwnd, None, 0, 0, width+dw, height+dh, 0x0016):
            raise OSError(ctypes.get_last_error(), 'resize player')
        if not user.GetClientRect(hwnd, ctypes.byref(client)) or (client.right, client.bottom) != (width, height):
            raise AssertionError(f'client geometry is {client.right}x{client.bottom}, expected {width}x{height}')
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.SendMessageW.restype = ctypes.c_ssize_t
    qt_driver = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else None
    if len(sys.argv) > 2: raise ValueError('usage: native_live_input_checkpoint.py [qt_driver.exe]')
    prefix = 'qt-live-input' if qt_driver else 'live-input'
    kernel = Path('kernel-artifact/bzImage').resolve()
    digest = Path('kernel-artifact/SHA256SUMS.txt').read_text().split()[0]
    if hashlib.sha256(kernel.read_bytes()).hexdigest() != digest:
        raise RuntimeError('kernel digest mismatch')
    rd = Path(prefix + '-initramfs.cpio')
    rd.write_bytes(initramfs(Path('live-input-fixture/native-live-input-init').read_bytes()))
    log = Path(prefix + '-serial.log')
    out = Path(prefix + '-stdout.log')
    err = Path(prefix + '-stderr.log')
    report = {'verified': False, 'automated_window_messages': True, 'physical_input_tested': False,
              'kernel_sha256': digest, 'initramfs_sha256': hashlib.sha256(rd.read_bytes()).hexdigest(),
              'messages': []}
    result_path = Path(prefix + '-checkpoint.json')
    report['qt_mainwindow_launch'] = bool(qt_driver)
    cmdline = ('earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 nokaslr noapic '
               'nolapic acpi=off pci=off maxcpus=1 fbcon=map:1 panic=-1')
    command = [str(Path('rust/nexus-engine/target/release/nexus-engine.exe').resolve()),
               'boot-kernel', str(kernel), str(log.resolve()), cmdline, str(rd.resolve()),
               '--framebuffer=live-input.ppm', '--ram-mib=256', '--window']
    if qt_driver:
        if not qt_driver.is_file(): raise FileNotFoundError(qt_driver)
        root = qt_driver.parent
        (root / 'images').mkdir(exist_ok=True)
        shutil.copyfile(kernel, root / 'images' / 'kernel')
        shutil.copyfile(rd, root / 'images' / 'android-initramfs.cpio')
        shutil.copyfile(command[0], root / 'nexus-engine.exe')
        command = [str(qt_driver)]
    proc = None
    def serial():
        return log.read_text(errors='replace') if log.exists() else ''
    def save():
        result_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    save()
    with out.open('wb') as stdout, err.open('wb') as stderr:
        try:
            proc = subprocess.Popen(command, stdout=stdout, stderr=stderr)
            deadline = time.monotonic() + 27
            hwnd = None
            sized = False
            qt_info = None
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError('engine exited before guest opened evdev')
                if qt_driver:
                    match = re.search(r'^QT_NATIVE_LAUNCH=(\{[^\r\n]*\})',
                                      out.read_text(errors='replace'), re.MULTILINE)
                    if match and qt_info is None:
                        qt_info = json.loads(match.group(1))
                        if not qt_info['embedded']: raise AssertionError('Qt failed to embed guest')
                        log = Path(qt_info['serial'])
                        report['qt_launch'] = qt_info
                    candidate = qt_info['hwnd'] if qt_info else None
                    expected_pid = qt_info['pid'] if qt_info else None
                else:
                    candidate = user.FindWindowW('NexusNativeScanout', None)
                    expected_pid = proc.pid
                if candidate:
                    pid = wintypes.DWORD()
                    user.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
                    if pid.value == expected_pid:
                        hwnd = candidate
                        if not sized:
                            resize_client(hwnd, 800, 628)
                            report['initial_client_size'] = [800, 628]
                            sized = True
                if hwnd and 'NEXUS_LIVE_INPUT_OPEN_OK' in serial():
                    break
                time.sleep(0.02)
            else:
                raise TimeoutError('player or guest evdev open not reached')
            # Reset the pointer origin through the real focus-loss handler.
            # The desktop may already have delivered WM_MOUSEMOVE before the
            # guest opened, so a fixed test coordinate is not an origin yet.
            user.SendMessageW(hwnd, 0x0008, 0, 0)
            report['messages'].append({'name': 'initial focus reset', 'message': 0x0008, 'wparam': 0, 'lparam': 0})
            save()
            # A quiet period after guest open: no new device IRQ assertion or
            # guest event should occur without another window message.
            irq_log = err.read_text(errors='replace')
            transitions = re.findall(r'NEXUS_INPUT_IRQ high=(\d)', irq_log)
            if transitions and transitions[-1] == '1':
                raise AssertionError('input IRQ already asserted at start of idle interval')
            irq_before = irq_log.count('NEXUS_INPUT_IRQ high=1')
            time.sleep(0.4)
            if err.read_text(errors='replace').count('NEXUS_INPUT_IRQ high=1') != irq_before:
                raise AssertionError('input IRQ asserted during idle interval')
            if 'NEXUS_LIVE_INPUT_EVENT' in serial():
                raise AssertionError('unsolicited guest event before window input')
            report['idle_irq_assertions'] = 0
            def send(name, msg, wparam, lparam):
                report['messages'].append({'name': name, 'message': msg, 'wparam': wparam, 'lparam': lparam})
                save()
                user.SendMessageW(hwnd, msg, wparam, lparam)
            def point(x, y): return (y << 16) | x
            send('A down', 0x100, 0x41, 1 | (0x1e << 16))
            send('A repeat', 0x100, 0x41, 1 | (0x1e << 16) | (1 << 30))
            send('A up', 0x101, 0x41, 1 | (0x1e << 16) | (3 << 30))
            send('A down held', 0x100, 0x41, 1 | (0x1e << 16))
            send('mouse baseline', 0x200, 0, point(100, 100))
            send('mouse move', 0x200, 0, point(110, 95))
            send('left down held', 0x201, 1, point(110, 95))
            send('drag', 0x200, 1, point(120, 105))
            send('wheel up', 0x20a, 120 << 16, point(110, 95))
            send('focus lost', 0x0008, 0, 0)
            resize_client(hwnd, 600, 328)
            report['resized_client_size'] = [600, 328]
            # Reset relative origin after resizing; no guest keys remain held.
            send('post-resize focus reset', 0x0008, 0, 0)
            send('letterbox click ignored', 0x201, 1, point(10, 178))
            send('letterbox release ignored', 0x202, 0, point(10, 178))
            send('left down after resize', 0x201, 1, point(300, 178))
            send('left up after resize', 0x202, 0, point(300, 178))
            proc.wait(timeout=40)
            report['engine_exit'] = proc.returncode
            text = serial()
            if qt_driver: Path(prefix + '-serial.log').write_text(text, encoding='utf-8')
            report['serial_tail'] = text[-12000:]
            records = [tuple(map(int, m.groups())) for m in re.finditer(
                r'NEXUS_LIVE_INPUT_EVENT index=(\d+) type=(\d+) code=(\d+) value=(-?\d+)', text)]
            report['guest_events'] = records
            expected = [(i, *event) for i, event in enumerate(EVENTS)]
            if proc.returncode != 0 or records != expected:
                raise AssertionError(f'engine exit/events mismatch: {proc.returncode}, {records}')
            if 'NEXUS_LIVE_INPUT_DEVICE name=Nexus Input id=0006:5358:454e:0001' not in text:
                raise AssertionError('guest identity missing')
            if 'NEXUS_TOUCH_BOUNDS_OK min=0 max=32767' not in text:
                raise AssertionError('guest touch bounds missing')
            if 'NEXUS_LIVE_INPUT_EXACT_OK' not in text or 'NEXUS_USERSPACE_READY' not in text:
                raise AssertionError('guest did not finish exact comparison and idle check')
            report['verified'] = True
            save()
            print('WINDOW_TO_GUEST_INPUT=' + json.dumps(report), flush=True)
        except BaseException as exc:
            report['error'] = repr(exc)
            report['serial_tail'] = serial()[-12000:]
            if qt_driver and log.exists(): Path(prefix + '-serial.log').write_text(serial(), encoding='utf-8')
            save()
            raise
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()


if __name__ == '__main__':
    main()
