"""Deliberately send a leading unexpected mouse event through the Win32 window.

The checkpoint passes only when the guest logs and flushes the exact mismatch,
then rejects the sequence. This is an automated negative test, not Android.
"""
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_live_input_initramfs import initramfs


def main():
    if sys.platform != 'win32':
        raise RuntimeError('Windows WHP required')
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.SendMessageW.restype = ctypes.c_ssize_t
    kernel = Path('kernel-artifact/bzImage').resolve()
    digest = Path('kernel-artifact/SHA256SUMS.txt').read_text().split()[0]
    if hashlib.sha256(kernel.read_bytes()).hexdigest() != digest:
        raise RuntimeError('kernel digest mismatch')
    rd = Path('negative-input-initramfs.cpio')
    rd.write_bytes(initramfs(Path('live-input-fixture/native-live-input-init').read_bytes()))
    log = Path('negative-input-serial.log')
    out = Path('negative-input-stdout.log')
    err = Path('negative-input-stderr.log')
    checkpoint = Path('negative-input-checkpoint.json')
    report = {'verified': False, 'expected_rejection': True, 'messages': []}
    def save(): checkpoint.write_text(json.dumps(report, indent=2), encoding='utf-8')
    def serial(): return log.read_text(errors='replace') if log.exists() else ''
    save()
    command = [str(Path('rust/nexus-engine/target/release/nexus-engine.exe').resolve()),
               'boot-kernel', str(kernel), str(log.resolve()),
               'earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 nokaslr noapic nolapic acpi=off pci=off maxcpus=1 fbcon=map:1 panic=-1',
               str(rd.resolve()), '--framebuffer=negative-input.ppm', '--ram-mib=256', '--window']
    proc = None
    with out.open('wb') as stdout, err.open('wb') as stderr:
        try:
            proc = subprocess.Popen(command, stdout=stdout, stderr=stderr)
            deadline = time.monotonic() + 27
            hwnd = None
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError('engine exited before guest opened evdev')
                candidate = user.FindWindowW('NexusNativeScanout', None)
                if candidate:
                    pid = wintypes.DWORD()
                    user.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
                    if pid.value == proc.pid: hwnd = candidate
                if hwnd and 'NEXUS_LIVE_INPUT_OPEN_OK' in serial(): break
                time.sleep(0.02)
            else:
                raise TimeoutError('player or guest evdev open not reached')
            def send(name, message, wparam, lparam):
                report['messages'].append({'name': name, 'message': message, 'wparam': wparam, 'lparam': lparam})
                save()
                user.SendMessageW(hwnd, message, wparam, lparam)
            send('focus reset', 0x0008, 0, 0)
            send('mouse baseline', 0x0200, 0, (100 << 16) | 400)
            send('unexpected x delta -300', 0x0200, 0, (100 << 16) | 100)
            proc.wait(timeout=40)
            text = serial()
            report['engine_exit'] = proc.returncode
            report['serial_tail'] = text[-12000:]
            event = 'NEXUS_LIVE_INPUT_EVENT index=0 type=2 code=0 value=-300'
            mismatch = 'NEXUS_LIVE_INPUT_MISMATCH event 0: got (2,0,-300), expected (1,30,1)'
            if proc.returncode == 0 or event not in text or mismatch not in text:
                raise AssertionError('guest did not reject and flush the exact leading mouse mismatch')
            if 'NEXUS_LIVE_INPUT_EXACT_OK' in text or 'NEXUS_USERSPACE_READY' in text:
                raise AssertionError('negative fixture incorrectly accepted the unexpected event')
            report['verified'] = True
            save()
            print('NEGATIVE_WINDOW_TO_GUEST_INPUT=' + json.dumps(report), flush=True)
        except BaseException as exc:
            report['error'] = repr(exc)
            report['serial_tail'] = serial()[-12000:]
            save()
            raise
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()


if __name__ == '__main__':
    main()
