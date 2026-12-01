"""Verify guest binder and ashmem devices via the native engine.

NOT Android framework, NOT a full IPC benchmark. This checkpoint proves that
the backported ashmem driver and the built-in binder driver create their
misc device nodes and respond to ioctls in a real Linux 6.6 guest.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import traceback
import sys

def _pre_diag(text):
    Path('binder-ashmem-diag.txt').write_text(text,encoding='utf-8')

_pre_diag('step: module start')
sys.path.insert(0,str(Path(__file__).resolve().parent))
_pre_diag('step: sys.path set')
try:
    from native_initramfs import initramfs
    _pre_diag('step: import OK')
except Exception as _e:
    _pre_diag(f'step: IMPORT FAILED: {_e}')
    raise


def notice(text):
    print('::notice::'+text.replace('%','%25').replace('\r','%0D').replace('\n','%0A'),flush=True)


def diag(text):
    Path('binder-ashmem-diag.txt').write_text(text,encoding='utf-8')

def main():
    diag('step: start')
    exe=str(Path('rust/nexus-engine/target/release/nexus-engine.exe').resolve())
    diag(f'step: exe={exe} exists={Path(exe).exists()}')
    kernel=Path('kernel-artifact/bzImage').resolve()
    diag(f'step: kernel={kernel} exists={kernel.exists()}')
    expected=Path('kernel-artifact/SHA256SUMS.txt').read_text().split()[0]
    diag(f'step: expected_sha={expected}')
    assert hashlib.sha256(kernel.read_bytes()).hexdigest()==expected
    config=Path('kernel-artifact/kernel.config').read_text()
    diag(f'step: config checks')
    assert 'CONFIG_ANDROID_BINDER_IPC=y' in config,'Binder not in kernel config'
    assert '# CONFIG_ANDROID_BINDERFS is not set' in config,'Binderfs must be disabled so binder creates /dev/binder in devtmpfs'
    assert 'CONFIG_ASHMEM=y' in config,'Ashmem not in kernel config'
    cmd='earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 nokaslr noapic nolapic acpi=off pci=off maxcpus=1 panic=-1'
    rd=Path('binder-ashmem-initramfs.cpio')
    diag(f'step: generating initramfs')
    rd.write_bytes(initramfs(binder_ashmem=True))
    rd_sha=hashlib.sha256(rd.read_bytes()).hexdigest()
    diag(f'step: initramfs_sha={rd_sha} size={rd.stat().st_size}')
    samples=[]
    for index in range(3):
        log=Path(f'binder-ashmem-serial-{index+1}.log')
        diag(f'step: sample {index+1} starting engine')
        try:
            p=subprocess.run([exe,'boot-kernel',str(kernel),str(log),cmd,str(rd)],
                             capture_output=True,text=True,timeout=45)
        except subprocess.TimeoutExpired as exc:
            diag(f'step: sample {index+1} TIMEOUT after {exc.timeout}s')
            raw=log.read_bytes() if log.exists() else b''
            serial=raw.decode(errors='replace')
            sample={'sample':index+1,'engine_exit':-1,'timeout':True,
                'serial_tail':serial[-3000:],'stderr':str(exc)}
            samples.append(sample)
            Path('binder-ashmem-checkpoint.json').write_text(json.dumps({'verified':False,'samples':samples},indent=2))
            raise
        diag(f'step: sample {index+1} engine_exit={p.returncode}')
        raw=log.read_bytes() if log.exists() else b''
        diag(f'step: sample {index+1} log_exists={log.exists()} log_size={len(raw)}')
        serial=raw.decode(errors='replace')
        timing=Path(str(log)+'.timing.json')
        metrics=json.loads(timing.read_text()) if timing.exists() else {}
        sample={'sample':index+1,'engine_exit':p.returncode,
            'binder_open_seen':'NEXUS_BINDER_OPEN_OK' in serial,
            'binder_ioctl_seen':'NEXUS_BINDER_IOCTL_VERSION_OK' in serial,
            'ashmem_open_seen':'NEXUS_ASHMEM_OPEN_OK' in serial,
            'ashmem_set_size_seen':'NEXUS_ASHMEM_SET_SIZE_OK' in serial,
            'ashmem_get_size_seen':'NEXUS_ASHMEM_GET_SIZE_MATCH' in serial,
            'binder_ashmem_marker_seen':'NEXUS_BINDER_ASHMEM_DEVICES_OK' in serial,
            'initramfs_sha256':rd_sha,'serial_sha256':hashlib.sha256(raw).hexdigest(),
            'serial_bytes':len(raw),'stderr':p.stderr,'metrics':metrics}
        samples.append(sample)
        Path('binder-ashmem-checkpoint.json').write_text(json.dumps({'verified':False,'samples':samples},indent=2))
        assert p.returncode==0,(p.stderr,serial[-3000:])
        assert 'Linux version 6.6.0' in serial,('Linux banner not reached',p.stderr,serial[-1800:])
        assert sample['binder_open_seen'],('No binder device open',p.stderr,serial[-3000:])
        assert sample['binder_ioctl_seen'],('No binder ioctl response',p.stderr,serial[-3000:])
        assert sample['ashmem_open_seen'],('No ashmem device open',p.stderr,serial[-3000:])
        assert sample['ashmem_set_size_seen'],('No ashmem set_size',p.stderr,serial[-3000:])
        assert sample['ashmem_get_size_seen'],('No ashmem get_size match',p.stderr,serial[-3000:])
        assert sample['binder_ashmem_marker_seen'],('No binder+ashmem completion marker',p.stderr,serial[-3000:])
        assert metrics.get('linux_userspace_ready_ms') is not None,('Userspace not reached',p.stderr,serial[-2200:])
        assert metrics['total_boot_verified'] is False
        assert metrics['android_home_ready_ms'] is None
        notice(f'BINDER_ASHMEM_SAMPLE_{index+1}='+json.dumps({k:v for k,v in sample.items() if k!='stderr'}))
        notice(f'BINDER_ASHMEM_SERIAL_TAIL_{index+1}='+serial[-3000:])
    result={'schema':1,'verified':True,
        'scope':'Guest Linux 6.6 binder misc device open + BINDER_GET_PROTOCOL_VERSION ioctl, ashmem misc device open + SET_SIZE/GET_SIZE ioctl round-trip. NOT Android framework, NOT binder IPC benchmark, NOT ashmem eviction test.',
        'kernel_config':{'ANDROID_BINDER_IPC':'y','ANDROID_BINDERFS':'n','ASHMEM':'y'},
        'initramfs_sha256':rd_sha,'samples':samples}
    Path('binder-ashmem-checkpoint.json').write_text(json.dumps(result,indent=2))
    notice('BINDER_ASHMEM_ACCEPTANCE='+json.dumps({'verified':True,'binder_device':True,'binder_ioctl':True,'ashmem_device':True,'ashmem_set_size':True,'ashmem_get_size_match':True,'android_framework':False,'android_home':False}))


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        traceback.print_exc()
        print('::error::'+str(exc)[-3000:].replace('%','%25').replace('\r','%0D').replace('\n','%0A'),flush=True)
        raise SystemExit(1)
