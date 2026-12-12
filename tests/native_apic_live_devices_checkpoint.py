"""WHP combined-device live-player checkpoint (test kernel, not Android).

Drives synthetic Win32 messages through the real player and verifies exact
Linux evdev records; this is not a physical input-device test.
"""
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_initramfs import initramfs
from native_apic_clock_checks import checks as clock_checks, interval_checks, timer_observation
from native_live_input_checkpoint import EVENTS


def irq_route_checks(cpus, text, stdout, stderr):
    checks={'legacy_pic_masked':f'NEXUS_PIC_MASKED master=ff slave=ff cpus={cpus}' in text}
    target_match=re.search(r'NATIVE_APIC_BLOCK_MASKED_PIC_TARGETS counts=([0-9,]+)',stdout)
    target_counts=[int(v) for v in target_match.group(1).split(',')] if target_match else []
    checks['all_target_queues_masked_pic']=len(target_counts)==cpus and all(count>0 for count in target_counts)
    for cpu in range(cpus):
        pattern=rf'NEXUS_CPU_BLOCK_IRQ_OK irq=5 cpu={cpu} before=(\d+) after=(\d+) pic=ffff'
        found=re.findall(pattern,text)
        checks[f'cpu{cpu}_guest_block_irq']=len(found)==1 and int(found[0][1])>=int(found[0][0])+2
        checks[f'cpu{cpu}_effective_affinity']=text.count(f'NEXUS_IRQ_AFFINITY_EFFECTIVE irq=5 cpu={cpu}\n')==1
        pattern=(rf'NATIVE_MASKED_PIC_BLOCK_ROUTE cpu={cpu} gsi=5 route=0x([0-9a-f]+) '
                 rf'lapic_id=(\d+) ldr=(\d+) svr=0x([0-9a-f]+) master=ff slave=ff')
        routes=re.findall(pattern,stderr)
        valid=False
        for route_hex,id_text,ldr_text,svr_hex in routes:
            route=int(route_hex,16);lapic_id=int(id_text);ldr=int(ldr_text);svr=int(svr_hex,16)
            destination=(route>>56)&255
            selected=(destination & ldr)!=0 if route&(1<<11) else destination==lapic_id
            valid |= selected and lapic_id==cpu and svr&0x100!=0 and route&(1<<16)==0 and (route&255)>=16
        checks[f'cpu{cpu}_ioapic_destination']=valid
        # These snapshots expose IF/shadow/notification state, but do not
        # assert that an IF-blocked window was observed or prove continuity.
        checks[f'cpu{cpu}_window_observed']=bool(re.search(
            rf'NATIVE_BLOCK_IRQ_WINDOW cpu={cpu} vector=0x[0-9a-f]+ flags=0x[0-9a-f]+ '
            rf'shadow=0x[0-9a-f]+ pending=0x[0-9a-f]+ exception=0x[0-9a-f]+ '
            rf'notification=0x[0-9a-f]+ halted=(?:true|false)',stderr))
    return checks


def main():
    if sys.platform != 'win32':
        raise RuntimeError('Windows WHP required')
    root = Path('apic-kernel-artifact')
    config = (root/'kernel.config').read_text()
    for option in ('SMP', 'X86_IOPL_IOPERM', 'PROC_FS', 'VIRTIO_BLK', 'VIRTIO_INPUT', 'INPUT_EVDEV', 'DRM_VIRTIO_GPU',
                   'EXT4_FS', 'FB_SIMPLE', 'ANDROID_BINDER_IPC', 'ASHMEM'):
        if f'CONFIG_{option}=y' not in config:
            raise RuntimeError(f'missing kernel option {option}')
    kernel, raw = (root/'bzImage').resolve(), (root/'filesystem.ext4').resolve()
    sums = {x.split()[1]: x.split()[0] for x in (root/'SHA256SUMS.txt').read_text().splitlines()}
    for path in (kernel, raw):
        if hashlib.sha256(path.read_bytes()).hexdigest() != sums[path.name]:
            raise RuntimeError(f'checksum mismatch: {path.name}')
    helper = Path('apic-live-helper/native-input-helper')
    digest = Path('apic-live-helper/SHA256SUMS.txt').read_text().split()[0]
    helper_bytes = helper.read_bytes()
    if hashlib.sha256(helper_bytes).hexdigest() != digest:
        raise RuntimeError('helper digest mismatch')
    exe = str(Path('rust/nexus-engine/target/release/nexus-engine.exe').resolve())
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    if not user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        raise OSError(ctypes.get_last_error(), 'SetProcessDpiAwarenessContext')
    user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.SendMessageW.restype = ctypes.c_ssize_t
    user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user.ClientToScreen.restype = wintypes.BOOL
    user.SetCursorPos.argtypes = [ctypes.c_int,ctypes.c_int]
    user.SetCursorPos.restype = wintypes.BOOL
    def park_cursor(hwnd,x,y):
        # SetCapture can synthesize a mouse move at the actual desktop cursor
        # position. Match it to the upcoming synthetic button-down, then settle
        # before resetting focus; never filter unexpected guest evdev data.
        point=wintypes.POINT(x,y)
        if not user.ClientToScreen(hwnd,ctypes.byref(point)) or not user.SetCursorPos(point.x,point.y):
            raise OSError(ctypes.get_last_error(),'position test cursor')
        time.sleep(0.2)
    def resize(hwnd, width, height):
        client, outer = wintypes.RECT(), wintypes.RECT()
        if not user.GetClientRect(hwnd, ctypes.byref(client)) or not user.GetWindowRect(hwnd, ctypes.byref(outer)):
            raise OSError(ctypes.get_last_error(), 'window geometry')
        dw = (outer.right-outer.left)-(client.right-client.left)
        dh = (outer.bottom-outer.top)-(client.bottom-client.top)
        if not user.SetWindowPos(hwnd, None, 0, 0, width+dw, height+dh, 0x0016):
            raise OSError(ctypes.get_last_error(), 'resize player')
        if not user.GetClientRect(hwnd, ctypes.byref(client)) or (client.right, client.bottom)!=(width,height):
            raise AssertionError('unexpected client size')
    # Intentionally unlike the earlier simplefb pattern: matching this capture
    # requires the guest KMS resource transfer/flush, not the fb0 write.
    bgrx=bytearray(component for y in range(600) for x in range(800)
                   for component in ((x*11+y*3)%256,(x*17+y*7)%256,(x*23+y*13)%256,0x47))
    bgrx[-4:]=b'\xde\xad\xbe\xef'
    rgb=bytearray()
    for i in range(0,len(bgrx),4): rgb.extend((bgrx[i+2],bgrx[i+1],bgrx[i]))
    reference=b'P6\n800 600\n255\n'+rgb
    report={'verified':False, 'scope':'Linux test kernel, DRM 2D KMS, synthetic Win32 input, masked-PIC block IRQ targeting; not Android, 3D or physical input',
            'kernel_sha256':sums['bzImage'], 'helper_sha256':digest, 'samples':[]}
    def save():
        Path('apic-live-devices-checkpoint.json').write_text(json.dumps(report, indent=2))
    save()
    for cpus in (1,2,4):
        prefix=f'apic-live-{cpus}'
        base,cow=Path(prefix+'.zlag').resolve(),Path(prefix+'.cow').resolve()
        subprocess.run([exe,'import-raw',str(raw),str(base)],check=True,capture_output=True)
        base_sha=hashlib.sha256(base.read_bytes()).hexdigest()
        rd=Path(prefix+'.cpio')
        rd.write_bytes(initramfs(disk_write=True,filesystem=True,display=True,gpu=True,binder_ashmem=True,
                                  virtio_input=True,bridge=True,expected_cpus=cpus,live_input_elf=helper_bytes))
        log,out,err,image=[Path(prefix+suffix) for suffix in ('.log','.stdout.log','.stderr.log','.ppm')]
        commandline=('earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 nokaslr acpi=off pci=off '
                     'nmi_watchdog=0 panic=-1 apic=verbose printk.devkmsg=on fbcon=map:9 '
                     f'maxcpus={cpus} virtio_mmio.device=4K@0xd0000000:5 '
                     'virtio_mmio.device=4K@0xd0006000:7')
        command=[exe,'boot-kernel-disk-create',str(kernel),str(log.resolve()),commandline,str(rd.resolve()),str(base),str(cow),
                 '--apic-probe',f'--cpus={cpus}','--ram-mib=512','--bridge-probe','--gpu-probe',
                 f'--framebuffer={image}','--window']
        sample={'cpus':cpus,'checks':{},'messages':[]}
        report['samples'].append(sample);save()
        def serial(): return log.read_text(errors='replace') if log.exists() else ''
        proc=None
        try:
            with out.open('wb') as stdout,err.open('wb') as stderr:
                proc=subprocess.Popen(command,stdout=stdout,stderr=stderr)
                deadline=time.monotonic()+28
                hwnd=None
                while time.monotonic()<deadline:
                    if proc.poll() is not None: raise RuntimeError('engine exited before guest input open')
                    candidate=user.FindWindowW('NexusNativeScanout',None)
                    if candidate:
                        pid=wintypes.DWORD();user.GetWindowThreadProcessId(candidate,ctypes.byref(pid))
                        if pid.value==proc.pid and hwnd is None:
                            hwnd=candidate;resize(hwnd,800,628);park_cursor(hwnd,110,95)
                    if hwnd and 'NEXUS_LIVE_INPUT_OPEN_OK' in serial(): break
                    time.sleep(0.02)
                else: raise TimeoutError('player or guest evdev open not reached')
                def send(name,msg,wparam,lparam):
                    sample['messages'].append([name,msg,wparam,lparam]);save()
                    user.SendMessageW(hwnd,msg,wparam,lparam)
                def point(x,y):return (y<<16)|x
                send('initial focus reset',0x0008,0,0)
                time.sleep(0.4)
                if 'NEXUS_LIVE_INPUT_EVENT' in serial(): raise AssertionError('unsolicited input before window messages')
                send('A down',0x100,0x41,1|(0x1e<<16))
                send('A repeat',0x100,0x41,1|(0x1e<<16)|(1<<30))
                send('A up',0x101,0x41,1|(0x1e<<16)|(3<<30))
                send('A down held',0x100,0x41,1|(0x1e<<16))
                send('mouse baseline',0x200,0,point(100,100))
                send('mouse move',0x200,0,point(110,95))
                send('left down held',0x201,1,point(110,95))
                send('drag',0x200,1,point(120,105))
                send('wheel up',0x20a,120<<16,point(110,95))
                send('focus lost',0x0008,0,0)
                resize(hwnd,600,328)
                # Let ReleaseCapture/window-move messages settle, then clear
                # the pointer baseline before moving the real desktop cursor.
                time.sleep(0.2)
                send('pre-park focus reset',0x0008,0,0)
                park_cursor(hwnd,300,178)
                send('post-resize focus reset',0x0008,0,0)
                send('letterbox click ignored',0x201,1,point(10,178))
                send('letterbox release ignored',0x202,0,point(10,178))
                send('left down after resize',0x201,1,point(300,178))
                send('left up after resize',0x202,0,point(300,178))
                proc.wait(timeout=40)
            text=serial();so=out.read_text(errors='replace');se=err.read_text(errors='replace')
            records=[tuple(map(int,m.groups())) for m in re.finditer(r'NEXUS_LIVE_INPUT_EVENT index=(\d+) type=(\d+) code=(\d+) value=(-?\d+)',text)]
            markers=('NEXUS_EXT4_FILE_FSYNC_UNMOUNT_MATCH','NEXUS_FRAME_COMPLETE','NEXUS_FB0_PATTERN_WRITTEN',
                     'NEXUS_DRM_VIRTIO_GPU_VERSION_OK','NEXUS_DRM_KMS_PATTERN_SUBMITTED','NEXUS_BINDER_ASHMEM_DEVICES_OK',
                     'NEXUS_PRIVATE_COM2_EXACT_QUERY_MATCH','NEXUS_USERSPACE_READY',
                     'NEXUS_LIVE_INPUT_DEVICE name=Nexus Input id=0006:5358:454e:0001',
                     'NEXUS_TOUCH_BOUNDS_OK min=0 max=32767','NEXUS_LIVE_INPUT_EXACT_OK',
                     f'NEXUS_SMP_AFFINITY_OK cpus={cpus}',f'NEXUS_SMP_RDTSC_NONDECREASING cpus={cpus}')
            checks={marker: marker in text for marker in markers}
            checks.update(clock_checks(text));checks.update(interval_checks(text,se))
            checks.update(irq_route_checks(cpus,text,so,se))
            player_lines=[line.split('=',1)[1] for line in so.splitlines() if line.startswith('NATIVE_PLAYER_JSON=')]
            player=json.loads(player_lines[0]) if len(player_lines)==1 else {}
            checks.update({'exit_success':proc.returncode==0,'exact_events':records==[(i,*e) for i,e in enumerate(EVENTS)],
                'framebuffer_exact':image.exists() and image.read_bytes()==reference,
                'player_presented':player.get('software_blits',0)>0 and player.get('last_submitted_bgrx_crc32')==zlib.crc32(bgrx),
                'base_unchanged':hashlib.sha256(base.read_bytes()).hexdigest()==base_sha,
                'block_irq':'NATIVE_APIC_DISK_OK' in so,'gpu_irq':'NATIVE_APIC_GPU_TRANSPORT_DIAG' in so,
                'gpu_standard_scanout_committed':'NATIVE_APIC_GPU_SCANOUT_COMMITTED' in so,
                'input_irq':'NATIVE_APIC_INPUT_OK' in so,'bridge_irq':'NATIVE_APIC_BRIDGE_OK' in so,
                'no_gpu_compatibility_ack':'acked success' not in se,
                'no_kernel_panic':'Kernel panic' not in text})
            sample.update({'checks':checks,'guest_events':records,'stdout':so,'stderr':se,'serial_tail':text[-12000:],
                           'timer_observation':timer_observation(se)})
            save()
            print('::notice::APIC_LIVE_CHECKS='+json.dumps({'cpus':cpus,**checks}),flush=True)
            if not all(checks.values()): raise AssertionError('combined live checks failed: '+str([k for k,v in checks.items() if not v]))
        except BaseException as exc:
            sample.update({'error':repr(exc),'serial_tail':serial()[-12000:],
                           'stdout_tail':out.read_text(errors='replace')[-4000:] if out.exists() else '',
                           'stderr_tail':err.read_text(errors='replace')[-5000:] if err.exists() else ''})
            save()
            summary=json.dumps(sample).replace('%','%25').replace('\r','%0D').replace('\n','%0A')
            print('::error::APIC_LIVE_FAILURE='+summary[-9000:],flush=True)
            raise
        finally:
            if proc is not None and proc.poll() is None: proc.kill();proc.wait()
    # One green matrix cannot establish the required three-run certification.
    print('::notice::Combined live-device and targeted block IRQ matrix passed; three-run certification remains separate.',flush=True)


if __name__=='__main__':
    main()
