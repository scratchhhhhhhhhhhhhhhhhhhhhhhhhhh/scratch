"""Real Linux /dev/fb0 software scanout -> WHP surface -> exact host capture.
Checks native software window submission too; no virtual GPU, 3D, Android or timing certification.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zlib
sys.path.insert(0,str(Path(__file__).resolve().parent))
from native_initramfs import initramfs

# fb0 is the fixture's output surface, not a console. When fbcon takes it over,
# its blinking text cursor can overwrite the guest's pattern after it is drawn.
# With only fb0 present, mapping consoles to fb1 prevents fbcon takeover while
# leaving the simple framebuffer device available to /init.
DISPLAY_KERNEL_CMDLINE = ('earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 '
                          'nokaslr noapic nolapic acpi=off pci=off maxcpus=1 fbcon=map:1 panic=-1')


def pixel_mismatch_summary(actual, expected, width, height, limit=20):
    """Summarize RGB pixel mismatches by row, without assuming they are zero."""
    size=width*height*3
    if len(actual)!=size or len(expected)!=size:
        return [f'RGB data length mismatch: actual={len(actual)} expected={len(expected)} required={size}']
    rows=[]
    total=0
    for y in range(height):
        mismatches=[]
        for x in range(width):
            at=(y*width+x)*3
            if actual[at:at+3]!=expected[at:at+3]:
                mismatches.append(x)
        if mismatches:
            total+=len(mismatches)
            if len(rows)<limit:
                x=mismatches[0]
                at=(y*width+x)*3
                rows.append(f'row={y} count={len(mismatches)} first_x={x} last_x={mismatches[-1]} '
                            f'first_actual={actual[at:at+3].hex()} first_expected={expected[at:at+3].hex()}')
    return [f'mismatched_pixels={total}']+rows


def display_reference(sentinel_delta, xbyte):
    """Independent expected PPM and submitted BGRX for a fixture variant."""
    bgrx=bytearray(component for y in range(600) for x in range(800)
                   for component in ((x*3)%256,(x*5+y)%256,(x*7)%256,xbyte))
    if sentinel_delta is not None:
        pos=len(bgrx)-4+sentinel_delta
        if pos<len(bgrx):
            bgrx[pos:pos+4]=b'\xde\xad\xbe\xef'
    rgb=bytearray()
    for at in range(0,len(bgrx),4):
        rgb.extend([bgrx[at+2],bgrx[at+1],bgrx[at]])
    return b'P6\n800 600\n255\n'+rgb, bgrx


def main():
    config=Path('kernel-artifact/kernel.config').read_text()
    required=['FB','FB_SIMPLE','SYSFB_SIMPLEFB']
    if any(f'CONFIG_{name}=y' not in config for name in required):
        raise RuntimeError('Display acceptance requires the simplefb-enabled test kernel')
    exe=str(Path('rust/nexus-engine/target/release/nexus-engine.exe').resolve())
    kernel=Path('kernel-artifact/bzImage').resolve()
    expected=Path('kernel-artifact/SHA256SUMS.txt').read_text().split()[0]
    assert hashlib.sha256(kernel.read_bytes()).hexdigest()==expected
    rd=Path('display-initramfs.cpio')
    # Three normal repetitions plus sentinel-like data on either side of the
    # final pixel, and a frame with no sentinel and all X bytes zero.
    variants=[(0,255),(0,255),(0,255),(-4,255),(8,255),(None,0)]
    samples=[]
    for index,(sentinel_delta,xbyte) in enumerate(variants):
        rd.write_bytes(initramfs(display=True,display_sentinel_delta=sentinel_delta,display_x=xbyte))
        reference,bgrx=display_reference(sentinel_delta,xbyte)
        log=Path(f'display-serial-{index+1}.log');capture=Path(f'display-{index+1}.ppm')
        cmd=DISPLAY_KERNEL_CMDLINE
        p=subprocess.run([exe,'boot-kernel',str(kernel),str(log),cmd,str(rd),f'--framebuffer={capture}',
                          '--ram-mib=256','--window'],capture_output=True,text=True,timeout=45)
        serial=log.read_text(errors='replace') if log.exists() else ''
        pixels=capture.read_bytes() if capture.exists() else b''
        timing=Path(str(log)+'.timing.json')
        metrics=json.loads(timing.read_text()) if timing.exists() else {}
        sample={'sample':index+1,'sentinel_delta':sentinel_delta,'xbyte':xbyte,
                'engine_exit':p.returncode,'stderr':p.stderr,'serial_tail':serial[-3500:],
                'capture_sha256':hashlib.sha256(pixels).hexdigest(),
                'reference_sha256':hashlib.sha256(reference).hexdigest(),
                'exact_pixels':pixels==reference,'metrics':metrics,'stdout':p.stdout}
        samples.append(sample)
        Path('display-checkpoint.json').write_text(json.dumps({'verified':False,'samples':samples},indent=2))
        print(json.dumps(sample,indent=2),flush=True)
        assert p.returncode==0,(p.stderr,serial[-3500:])
        # Pixel-level diagnostics for CI debugging when exact_pixels is false.
        if pixels!=reference:
            diag=[]
            diag.append(f'capture_len={len(pixels)} ref_len={len(reference)}')
            diag.append(f'capture[:64]={pixels[:64]!r}')
            diag.append(f'ref    [:64]={reference[:64]!r}')
            for i in range(min(len(pixels),len(reference))):
                if pixels[i]!=reference[i]:
                    diag.append(f'first_diff_at={i} capture={pixels[i]:#04x} ref={reference[i]:#04x}')
                    break
            header=b'P6\n800 600\n255\n'
            if pixels.startswith(header):
                diag.extend(pixel_mismatch_summary(pixels[len(header):], reference[len(header):], 800, 600))
            Path('display-diag.txt').write_text('\n'.join(diag)+'\n')
        player=json.loads(next(line.split('=',1)[1] for line in p.stdout.splitlines() if line.startswith('NATIVE_PLAYER_JSON=')))
        # The expected BGRX also checks that presentation preserves X bytes.
        assert player['software_blits']>0
        assert player['last_submitted_bgrx_crc32']==zlib.crc32(bgrx),player

        assert 'NEXUS_FRAME_COMPLETE' in serial,('Frame-complete handshake not seen',serial[-3500:])
        assert 'NEXUS_FB0_PATTERN_WRITTEN' in serial,serial[-3500:]
        assert pixels==reference,('Guest/host framebuffer pixel mismatch',len(pixels))
        assert metrics.get('linux_userspace_ready_ms') is not None
        assert metrics['total_boot_verified'] is False and metrics['android_home_ready_ms'] is None
        if sentinel_delta is None:
            # No guest handshake or fixed X byte should add the two old 8 s waits.
            assert metrics['stopped_ms']-metrics['linux_userspace_ready_ms']<7000,metrics
        refusal=Path(f'display-refusal-{index+1}.log')
        Path('display-refusal-reached.txt').write_text(f'reached index={index} capture={capture} exists={capture.exists()}\n')
        try:
            blocked=subprocess.run([exe,'boot-kernel',str(kernel),str(refusal),cmd,str(rd),f'--framebuffer={capture}'],capture_output=True,text=True,timeout=15)
            exc_info='NO_EXCEPTION'
            rc=blocked.returncode; se=(blocked.stderr or '')[-2000:]; so=(blocked.stdout or '')[-2000:]
        except BaseException as exc:
            blocked=None
            exc_info=f'{type(exc).__name__}: {exc}'
            rc='N/A'; se='N/A'; so='N/A'
        _td=Path(str(refusal)+'.timing.json')
        try:
            Path('display-refusal-diag.txt').write_text(
                f'exception={exc_info}\n'
                f'returncode={rc}\n'
                f'stderr={se}\n'
                f'stdout={so}\n'
                f'refusal_exists={refusal.exists()} refusal_size={refusal.stat().st_size if refusal.exists() else -1}\n'
                f'timing_exists={_td.exists()}\n'
                f'timing_vcpu_run_requested_ms={json.loads(_td.read_text()).get("vcpu_run_requested_ms") if _td.exists() else "NO_FILE"}\n'
                f'capture_exists={capture.exists()} capture_size={capture.stat().st_size if capture.exists() else -1}\n'
                f'capture_sha={hashlib.sha256(capture.read_bytes()).hexdigest() if capture.exists() else "NO_FILE"}\n'
                f'ref_sha={hashlib.sha256(reference).hexdigest()}\n'
                f'capture_eq_ref={capture.read_bytes()==reference if capture.exists() else "NO_FILE"}\n')
        except BaseException as dex:
            Path('display-refusal-diag-error.txt').write_text(f'diag write raised: {type(dex).__name__}: {dex}\n')
        if blocked is None:
            raise RuntimeError(f'refusal run raised: {exc_info}')
        assert blocked.returncode!=0 and capture.read_bytes()==reference
        refused_metrics=json.loads(Path(str(refusal)+'.timing.json').read_text())
        assert refused_metrics['vcpu_run_requested_ms'] is None and refusal.read_bytes()==b''

    result={'verified':True,'scope':'800x600 XRGB8888 software scanout only; native Win32 software window; no accelerated GPU',
            'kernel_sha256':expected,'reference_sha256':samples[0]['reference_sha256'],'samples':samples}
    Path('display-checkpoint.json').write_text(json.dumps(result,indent=2))
    print('::notice::DISPLAY_ACCEPTANCE='+json.dumps({'guest_fbdev_mmap':True,'exact_host_pixels':True,'repetitions':3,
            'untrusted_pixel_patterns_verified':True,'arbitrary_x_without_handshake_verified':True,
            'existing_capture_refused_before_vcpu':True,'accelerated_gpu':False,'android_ready':False}),flush=True)


if __name__=='__main__':
    try:
        main()
    except Exception as error:
        try:
            Path('display-error.txt').write_text(f'ERROR: {error}\n')
        except Exception:
            pass
        print('::error::'+str(error)[-3000:].replace('%','%25').replace('\r','%0D').replace('\n','%0A'),flush=True)
        raise
