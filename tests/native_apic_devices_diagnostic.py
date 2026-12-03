"""Experimental APIC device bring-up with scripted input, NOT certification.

Exercises one guest with all device fragments; scripted input is not a player
window or an exact-event test and cannot certify the combined live-input gate.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_initramfs import initramfs
from native_apic_clock_checks import checks as clock_checks, interval_checks, timer_observation
from native_display_checkpoint import display_reference


def main():
    root = Path('apic-kernel-artifact')
    config = (root / 'kernel.config').read_text()
    for option in ('SMP', 'VIRTIO_BLK', 'VIRTIO_INPUT', 'INPUT_EVDEV',
                   'DRM_VIRTIO_GPU', 'EXT4_FS', 'FB_SIMPLE', 'ANDROID_BINDER_IPC', 'ASHMEM'):
        if f'CONFIG_{option}=y' not in config:
            raise RuntimeError(f'missing kernel option {option}')
    kernel = (root / 'bzImage').resolve()
    raw = (root / 'filesystem.ext4').resolve()
    sums = {row.split()[1]: row.split()[0] for row in (root / 'SHA256SUMS.txt').read_text().splitlines()}
    for path in (kernel, raw):
        if hashlib.sha256(path.read_bytes()).hexdigest() != sums[path.name]:
            raise RuntimeError(f'checksum mismatch: {path.name}')
    exe = str(Path('rust/nexus-engine/target/release/nexus-engine.exe').resolve())
    expected, _ = display_reference(0, 255)
    samples = []
    for cpus in (1, 2, 4):
        prefix = f'apic-devices-{cpus}'
        base, cow = Path(prefix+'.zlag').resolve(), Path(prefix+'.cow').resolve()
        subprocess.run([exe, 'import-raw', str(raw), str(base)], check=True, capture_output=True)
        before = hashlib.sha256(base.read_bytes()).hexdigest()
        rd = Path(prefix+'.cpio')
        rd.write_bytes(initramfs(disk_write=True, filesystem=True, display=True, gpu=True,
                                 binder_ashmem=True, virtio_input=True, bridge=True, expected_cpus=cpus))
        log, image = Path(prefix+'.log'), Path(prefix+'.ppm')
        cmd = ('earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 nokaslr acpi=off pci=off '
               'nmi_watchdog=0 panic=-1 apic=verbose printk.devkmsg=on fbcon=map:1 '
               f'maxcpus={cpus} virtio_mmio.device=4K@0xd0000000:5 '
               'virtio_mmio.device=4K@0xd0006000:7 virtio_mmio.device=4K@0xd0007000:9')
        proc = subprocess.run([exe, 'boot-kernel-disk-create', str(kernel), str(log), cmd, str(rd), str(base), str(cow),
                               '--apic-probe', f'--cpus={cpus}', '--ram-mib=512', '--bridge-probe',
                               '--gpu-probe', '--input-probe', f'--framebuffer={image}'],
                              capture_output=True, text=True, timeout=60)
        serial = log.read_text(errors='replace') if log.exists() else ''
        capture = image.read_bytes() if image.exists() else b''
        marks = ('NEXUS_EXT4_FILE_FSYNC_UNMOUNT_MATCH', 'NEXUS_FB0_PATTERN_WRITTEN',
                 'NEXUS_DRM_VIRTIO_GPU_VERSION_OK', 'NEXUS_BINDER_ASHMEM_DEVICES_OK',
                 'NEXUS_VIRTIO_INPUT_OPEN_OK', 'NEXUS_VIRTIO_INPUT_OK',
                 'NEXUS_PRIVATE_COM2_EXACT_QUERY_MATCH', 'NEXUS_USERSPACE_READY',
                 f'NEXUS_SMP_AFFINITY_OK cpus={cpus}', f'NEXUS_SMP_RDTSC_NONDECREASING cpus={cpus}')
        check = {name: name in serial for name in marks}
        check.update(clock_checks(serial)); check.update(interval_checks(serial, proc.stderr))
        check.update({'exit_success': proc.returncode == 0, 'framebuffer_exact': capture == expected,
                      'base_unchanged': hashlib.sha256(base.read_bytes()).hexdigest() == before,
                      'block_irq': 'NATIVE_APIC_DISK_OK' in proc.stdout,
                      'gpu_irq': 'NATIVE_APIC_GPU_TRANSPORT_DIAG' in proc.stdout,
                      'input_irq': 'NATIVE_APIC_INPUT_OK' in proc.stdout,
                      'bridge_irq': 'NATIVE_APIC_BRIDGE_OK' in proc.stdout,
                      'no_kernel_panic': 'Kernel panic' not in serial})
        samples.append({'cpus': cpus, 'checks': check, 'stdout': proc.stdout,
                        'stderr': proc.stderr, 'serial_tail': serial[-12000:],
                        'timer_observation': timer_observation(proc.stderr)})
        Path('apic-devices-checkpoint.json').write_text(json.dumps({'verified': False,
            'scope': 'scripted-input diagnostic only; NOT combined live-input certification', 'samples': samples}, indent=2))
        print('::notice::APIC_DEVICES_CHECKS='+json.dumps({'cpus': cpus, **check}), flush=True)
        if not all(check.values()):
            summary=json.dumps({'failed': [k for k,v in check.items() if not v],
                                'stdout': proc.stdout[-1200:], 'stderr': proc.stderr[-3500:],
                                'serial': serial[-3500:]}).replace('%','%25').replace('\r','%0D').replace('\n','%0A')
            print('::error::APIC_DEVICES_FAILURE='+summary, flush=True)
            raise AssertionError('scripted device diagnostic failed')
    print('::notice::Scripted device diagnostic passed; live input and AP-directed IRQs are not verified.', flush=True)


if __name__ == '__main__':
    main()
