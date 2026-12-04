"""WHP Android candidate diagnostics. Fail unless Android second stage is observed.

Not usable-Home, renderer, input, branding or release certification.
"""
import hashlib
import json
import os
import importlib.util
from pathlib import Path
import subprocess
import sys


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for data in iter(lambda:f.read(4194304),b''):h.update(data)
    return h.hexdigest()


def emit(label,text):
    print('::notice::'+label+'='+text[-3000:].replace('%','%25').replace('\r','%0D').replace('\n','%0A'),flush=True)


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
    cmd=('console=ttyS0,115200 earlyprintk=serial,ttyS0,115200 nokaslr '
         'acpi=off pci=off maxcpus=2 nmi_watchdog=0 panic=-1 printk.devkmsg=on '
         'virtio_mmio.device=4K@0xd0000000:5 '
         'androidboot.hardware=waydroid androidboot.selinux=permissive rdinit=/init')
    results=[]
    for stage in ('mount','handoff'):
        prefix='waydroid-'+stage
        log=Path(prefix+'.log');out=Path(prefix+'.stdout');err=Path(prefix+'.stderr')
        command=[str(exe),'boot-kernel-disk-create' if stage=='mount' else 'probe-android-observe-create',
                 str(kernel),str(log.resolve()),cmd+(' nexus.handoff=1 virtio_mmio.device=4K@0xd0006000:7 virtio_mmio.device=4K@0xd0007000:9' if stage=='handoff' else ''),
                 str(ramdisk),str(base),str(Path(prefix+'.cow').resolve()),'--apic-probe','--cpus=2','--ram-mib=2048']
        if stage=='handoff':command+=['--gpu-probe','--input-probe',f'--framebuffer={prefix}.ppm']
        try:
            with out.open('wb') as o,err.open('wb') as e:
                p=subprocess.run(command,stdout=o,stderr=e,timeout=230)
            code=p.returncode
        except subprocess.TimeoutExpired:
            code=None
        serial=log.read_text(errors='replace') if log.exists() else ''
        stderr=err.read_text(errors='replace') if err.exists() else ''
        checks={name:token in serial for name,token in {
            'mount_system':'NEXUS_VM_INIT_MOUNT_OK target=/newroot source=/dev/vda1',
            'mount_vendor':'NEXUS_VM_INIT_MOUNT_OK target=/newroot/vendor source=/dev/vda2',
            'mount_data':'NEXUS_VM_INIT_MOUNT_OK target=/newroot/data source=/dev/vda3',
            'mounts_complete':'NEXUS_VM_MOUNTS_COMPLETE',
            'handoff_exec':'NEXUS_VM_ANDROID_INIT_EXEC',
            'android_second_stage':'init: init second stage started!',
            'surfaceflinger_started':"starting service 'surfaceflinger'",
        }.items()}
        sample={'stage':stage,'returncode':code,'checks':checks,'serial_tail':serial[-12000:],'stderr_tail':stderr[-12000:]}
        results.append(sample)
        Path('waydroid-checkpoint.json').write_text(json.dumps({'verified':False,'samples':results},indent=2))
        emit('WAYDROID_'+stage.upper()+'_CHECKS',json.dumps(checks));emit('WAYDROID_'+stage.upper()+'_SERIAL',serial)
        emit('WAYDROID_'+stage.upper()+'_ERROR',stderr)
    if sha(base)!=before: raise ValueError('Read-only ZLAG base changed')
    if os.environ.get('NEXUS_COLLECT_DATA') == '1' and Path('waydroid-handoff.cow').is_file():
        try:
            spec=importlib.util.spec_from_file_location('cow_export','guest-os/tools/export_cow_partition.py')
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
            info=module.export_partition(base,Path('waydroid-handoff.cow'),Path('waydroid-data.img.gz'),before)
            emit('WAYDROID_DATA_SNAPSHOT',json.dumps(info))
        except Exception as error:
            emit('WAYDROID_DATA_SNAPSHOT_FAILURE',str(error))
    if not all(results[0]['checks'][k] for k in ('mount_system','mount_vendor','mount_data','mounts_complete')) or results[0]['returncode']!=0:
        raise RuntimeError('Partition mount checkpoint failed')
    if not results[1]['checks']['android_second_stage']:
        raise RuntimeError('Android second-stage init not observed; not a boot success')
    raise RuntimeError('Android second-stage marker observed only; experimental observe is not a successful boot or Home certification')


if __name__=='__main__':
    try: main()
    except Exception as error:
        emit('WAYDROID_CHECKPOINT_FAILURE',str(error));sys.exit(1)
