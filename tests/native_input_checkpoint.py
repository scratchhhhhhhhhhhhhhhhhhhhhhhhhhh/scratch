"""Real Linux virtio-input evdev device open and event round trip.
Boots the test kernel with --input-probe, opens /dev/input/event0, reads
8-byte input_event records, and verifies the virtio-input driver delivered
EV_KEY, EV_REL, and EV_ABS event types. No X11, no libinput, no Android.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from native_initramfs import initramfs


def main():
    config=Path('kernel-artifact/kernel.config').read_text()
    required=['VIRTIO_INPUT','INPUT','INPUT_EVDEV']
    missing=[name for name in required if f'CONFIG_{name}=y' not in config]
    if missing:
        raise RuntimeError(f'Input acceptance requires the virtio-input kernel: missing {missing}')
    exe=str(Path('rust/nexus-engine/target/release/nexus-engine.exe').resolve())
    kernel=Path('kernel-artifact/bzImage').resolve()
    expected=Path('kernel-artifact/SHA256SUMS.txt').read_text().split()[0]
    assert hashlib.sha256(kernel.read_bytes()).hexdigest()==expected
    rd=Path('input-initramfs.cpio')
    rd.write_bytes(initramfs(virtio_input=True))
    rd_sha=hashlib.sha256(rd.read_bytes()).hexdigest()
    # Register the virtio-input MMIO slot at 0xd0007000 with IRQ 9 so the
    # virtio_input driver binds and creates /dev/input/event0 via devtmpfs.
    cmd='earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 nokaslr noapic nolapic acpi=off pci=off maxcpus=1 panic=-1 virtio_mmio.device=4K@0xd0007000:9'
    samples=[]
    for index in range(3):
        log=Path(f'input-serial-{index+1}.log')
        try:
            p=subprocess.run([exe,'boot-kernel',str(kernel),str(log),cmd,str(rd),
                              '--input-probe','--ram-mib=256'],
                             capture_output=True,text=True,timeout=60)
            returncode=p.returncode
            stderr=p.stderr
            stdout=p.stdout
        except subprocess.TimeoutExpired as exc:
            returncode=-1
            stderr=exc.stderr.decode(errors='replace') if exc.stderr else ''
            stdout=exc.stdout.decode(errors='replace') if exc.stdout else ''
            stderr+=f'\n[TIMEOUT after 60s — engine did not exit]'
        serial=log.read_text(errors='replace') if log.exists() else ''
        timing=Path(str(log)+'.timing.json')
        metrics=json.loads(timing.read_text()) if timing.exists() else {}
        sample={'sample':index+1,'engine_exit':returncode,'stderr':stderr,
                'serial_tail':serial[-3500:],'metrics':metrics,'stdout':stdout}
        samples.append(sample)
        Path('input-checkpoint.json').write_text(json.dumps({'verified':False,'samples':samples},indent=2))
        print(json.dumps(sample,indent=2),flush=True)
        assert returncode==0,(stderr,serial[-3500:])
        assert 'NEXUS_VIRTIO_INPUT_OPEN_OK' in serial,serial[-3500:]
        assert 'NEXUS_VIRTIO_INPUT_OK' in serial,serial[-3500:]
        assert metrics.get('linux_userspace_ready_ms') is not None
        assert metrics['total_boot_verified'] is False and metrics['android_home_ready_ms'] is None

    result={'verified':True,
            'scope':'virtio-input evdev device open and EV_KEY/EV_REL/EV_ABS event round trip; no X11, no libinput, no Android',
            'kernel_sha256':expected,'initramfs_sha256':rd_sha,'samples':samples}
    Path('input-checkpoint.json').write_text(json.dumps(result,indent=2))
    print('::notice::INPUT_ACCEPTANCE='+json.dumps({'virtio_input_open':True,'ev_key':True,'ev_rel':True,'ev_abs':True,
            'repetitions':3,'x11':False,'libinput':False,'android_ready':False}),flush=True)


if __name__=='__main__':
    try:
        main()
    except Exception as error:
        print('::error::'+str(error)[-3000:].replace('%','%25').replace('\\r','%0D').replace('\\n','%0A'),flush=True)
        raise
