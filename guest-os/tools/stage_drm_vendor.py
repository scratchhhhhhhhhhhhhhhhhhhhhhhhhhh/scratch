"""Create a disposable vendor image for a DRM HAL compatibility experiment.

This cross-vendor experiment is NOT an ABI, graphics, SELinux, license or boot
certification. The supplied HAL is not bundled or redistributed by this tool.
Inputs are never modified; failures leave an explicitly named partial output.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

PROPERTIES = {'ro.hardware.hwcomposer': 'drm', 'ro.hardware.gralloc': 'gbm',
              'ro.hardware.egl': 'swiftshader', 'ro.sf.lcd_density': '160'}
# Reported, never rewritten here: they are set explicitly by the installer.
ABI_PROPERTIES = {'ro.product.cpu.abilist', 'ro.product.cpu.abilist32',
                  'ro.product.cpu.abilist64', 'ro.zygote'}
# Waydroid's surfaceflinger patch resolves V1_0::IWaydroidDisplay during
# Composer::registerCallback(). Leaving vendor.waydroid.* declared in the vendor
# VINTF manifest makes that blocking getService() wait forever for a HAL that
# this experiment replaced, so the framework never reaches the boot animation.
WAYDROID_HAL = re.compile(rb'<hal\b[^>]*>.*?</hal>', re.S)
HAL_NAME = re.compile(rb'<name>\s*vendor\.waydroid\.[A-Za-z0-9_.]*\s*</name>')
# AOSP composer service identity: no Waydroid desktop hint, no host user.
COMPOSER_SERVICE = (
    b'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service\n'
    b'    override\n    class hal animation\n    user system\n    group graphics drmrpc\n'
    b'    capabilities SYS_NICE\n    onrestart restart surfaceflinger\n'
    b'    writepid /dev/cpuset/system-background/tasks\n')
SERVICE = re.compile(rb'^service\s+vendor\.hwcomposer-2-1\s.*$', re.M)
UEVENTD = b'''# Experimental VM device permissions; not a production SELinux policy.\n/dev/dri/card0 0660 system graphics\n/dev/dri/renderD128 0666 system graphics\n/dev/ashmem 0666 root root\n/dev/binder 0666 root root\n/dev/hwbinder 0666 root root\n/dev/vndbinder 0666 root root\n/dev/input/event* 0660 system input\n'''
# Some x86_64 VM images ship only init.zygote64_32, which defines no plain
# `zygote` service. A 64-bit-only ABI list then leaves init with nothing to
# start, so the same file is reduced to its 64-bit half instead of inventing a
# service definition: the source file is the authority for socket names, paths
# and properties.
ZYGOTE32_ONLY = re.compile(rb'^\s*service\s+zygote_secondary\b[^\n]*\n(?:[ \t]+[^\n]*\n)*', re.M)
ZYGOTE32_SOCKET = re.compile(rb'^[ \t]*socket\s+zygote_secondary\b[^\n]*\n', re.M)


def split_zygote64_rc(data):
    """Return the 64-bit-only form of an init.zygote64_32.rc.

    Only the `zygote_secondary` service block and its matching socket line are
    removed, plus the `socket` line's surrounding indentation is preserved for
    everything else. The result must still define `zygote` on app_process64.
    """
    if b'service zygote64 ' in data or b'service zygote\n' in data:
        raise ValueError('source already defines a zygote service')
    body = ZYGOTE32_ONLY.sub(b'', data)
    body = ZYGOTE32_SOCKET.sub(b'', body)
    if b'app_process64' not in body or re.search(rb'app_process32', body):
        raise ValueError('64-bit-only rewrite still references app_process32')
    if re.search(rb'^\s*service\s+zygote\b', body, re.M) is None:
        raise ValueError('64-bit-only rewrite lost the zygote service')
    # A missing line continuation silently turns the command and its first
    # argument into the service's argv, so the rewrite is refused instead.
    previous = b''
    for line in body.splitlines():
        if line.strip().startswith(b'-') and not previous.rstrip().endswith(b'\\'):
            raise ValueError('zygote service argument without a line continuation: ' +
                             line.decode('utf-8', 'replace'))
        previous = line
    if b'zygote_secondary' in body:
        raise ValueError('64-bit-only rewrite still references zygote_secondary')
    return body


DIAG_RC = b'''# Bounded diagnostic logcat collection on a disposable guest.\nservice nexus-graphics-diag /system/bin/sh /vendor/bin/nexus-graphics-diag.sh\n    class late_start\n    user root\n    group root system log graphics input\n    disabled\n    oneshot\n\non post-fs-data\n    start nexus-graphics-diag\n'''
DIAG_SH = b'''#!/system/bin/sh
# The full capture goes to /data, which the tombstone workflow exports and reads.
# Only a few high-signal records are mirrored to the kernel console, because the
# VM harness reads that channel and a notice-based report has a small budget.
LOG=/data/nexus-graphics-diag.log
kmsg() {
    echo "$@" >>$LOG
    echo "NEXUS_LOG $@" >/dev/kmsg
}
exec >/data/nexus-graphics-diag.log 2>&1
echo NEXUS_GRAPHICS_DIAG_BEGIN
for i in 1 2 3 4 5 6 7 8 9 10 11 12; do
    sleep 10
    for p in ro.hardware.hwcomposer ro.hardware.gralloc ro.hardware.egl; do
        echo NEXUS_PROPERTY $p=$(getprop $p)
        echo "NEXUS_PROPERTY $p=$(getprop $p)" >/dev/kmsg
    done
    ls -lZ /dev/dri /dev/input /dev/binder /dev/hwbinder /dev/vndbinder /dev/ashmem
    echo NEXUS_SAMPLE $i
    echo "NEXUS_SAMPLE $i" >/dev/kmsg
    timeout 15 logcat -b crash -d -v brief 2>&1 | tail -40
    timeout 15 logcat -d -v brief '*:F' '*:E' 'art:*' 'Zygote:*' 'zygote:*' \
        'SystemServer:*' 'AndroidRuntime:*' 'SurfaceFlinger:*' 'Composer:*' \
        'libEGL:*' 'gralloc:*' 'DEBUG:*' 2>&1 | tail -150
    # Mirror libc's fatal signal line and ART's own abort reason, deduplicated:
    # ART reports the actual invariant it tripped, libc only the signal.
    timeout 10 logcat -d -v brief 2>&1 | grep -E 'Fatal signal|Abort message|ART *\(|Runtime aborting|CheckJNI' | sort -u | while IFS= read -r line; do
        echo "NEXUS_FATAL $line" >/dev/kmsg
    done
done
echo NEXUS_GRAPHICS_DIAG_END
'''


DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'
TYPE = re.compile(r'Type:\s*(\w+)')
LINK = re.compile(r'Fast link dest:\s*"([^"]+)"')


def kind(image, guest):
    proc = subprocess.run([DEBUGFS, '-R', 'stat ' + guest, str(image)], capture_output=True,
                          text=True, timeout=300, stdin=subprocess.DEVNULL, check=True)
    if 'Inode:' not in proc.stdout:
        return 'absent'
    match = TYPE.search(proc.stdout)
    if not match:
        return 'other'
    if match.group(1) == 'symlink':
        link = LINK.search(proc.stdout)
        return 'symlink:' + (link.group(1) if link else '')
    return match.group(1)


def resolve(image, guest, mapping=None):
    """Map a guest path onto where the image actually stores it.

    Returns (path, via_symlink) for a regular file, or None. Optional mappings
    are tried in order; one in-image symlink hop is followed, never guessed.
    """
    for candidate in (mapping or (guest,)):
        found = kind(image, candidate)
        if found == 'regular':
            return (candidate, None)
        if found.startswith('symlink:') and found[len('symlink:'):]:
            dest = found[len('symlink:'):]
            if not dest.startswith('/'):
                dest = str(Path(candidate).parent / dest)
            if kind(image, dest) == 'regular':
                return (dest, candidate)
    return None


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda: f.read(1024*1024), b''): h.update(b)
    return h.hexdigest()


def properties(data):
    text=data.decode('utf-8')
    if '\0' in text: raise ValueError('invalid property file')
    lines=text.splitlines(); found=set(); result=[]
    for line in lines:
        key=line.split('=',1)[0].strip() if '=' in line and not line.lstrip().startswith('#') else ''
        if key in PROPERTIES:
            if key in found: raise ValueError('duplicate graphics property: '+key)
            found.add(key); result.append(key+'='+PROPERTIES[key])
        else: result.append(line)
    for key,value in PROPERTIES.items():
        if key not in found: result.append(key+'='+value)
    # The runtime ABI properties decide which zygote init starts; if the vendor
    # file names a 32-bit ABI it is loaded after system and wins, so report the
    # effective values instead of assuming the framework file decides.
    abi={}
    for line in result:
        key=line.split('=',1)[0].strip()
        if key in ABI_PROPERTIES: abi[key]=line.split('=',1)[1] if '=' in line else ''
    # The ABI report goes to the build log: comment lines in a property file are
    # read as comments, so the file itself stays exactly as Android expects.
    for key,value in abi.items(): print(f'NEXUS_VENDOR_ABI {key}={value}')
    return ('\n'.join(result)+'\n').encode()


def strip_waydroid_hals(data, removed=None):
    """Remove every vendor.waydroid.* <hal> entry from a VINTF device manifest.

    The exact set differs between builds (this candidate declares three of the
    four), so the count is reported rather than assumed.
    """
    if b'vendor.waydroid.' not in data:
        raise ValueError('manifest declares no vendor.waydroid HAL')
    found=[]
    def drop(match):
        block=match.group(0)
        name=HAL_NAME.search(block)
        if not name: return block
        found.append(name.group(0).decode('utf-8','replace'))
        return b''
    result=WAYDROID_HAL.sub(drop,data)
    if not found: raise ValueError('no vendor.waydroid <hal> block matched')
    if b'vendor.waydroid.' in result:
        raise ValueError('vendor.waydroid HAL declaration survived stripping')
    if removed is not None: removed.extend(found)
    return result


def rewrite_composer_service(data):
    """Normalise the Waydroid composer service block for an AOSP composer HAL."""
    if b'--desktop_file_hint' not in data: raise ValueError('init.waydroid.rc already normalised or unexpected')
    if b'user host' not in data: raise ValueError('init.waydroid.rc does not use the Waydroid host user')
    lines=data.split(b'\n'); start=None
    for index,line in enumerate(lines):
        if SERVICE.fullmatch(line):
            start=index; break
    if start is None: raise ValueError('missing vendor.hwcomposer-2-1 service in init.waydroid.rc')
    end=start+1
    while end<len(lines) and lines[end][:1] in (b' ',b'\t') and lines[end].strip():
        end+=1
    result=b'\n'.join(lines[:start]+COMPOSER_SERVICE.rstrip(b'\n').split(b'\n')+lines[end:])
    if b'--desktop_file_hint' in result or b'user host\n    group system graphics' in result:
        raise ValueError('composer service rewrite incomplete')
    return result


def check_hal(path):
    """A replacement HAL must be a 64-bit little-endian x86-64 shared object."""
    with Path(path).open('rb') as f: head=f.read(20)
    if len(head)<20 or head[:5]!=b'\x7fELF\x02' or head[5]!=1 or head[18:20]!=b'\x3e\0':
        raise ValueError(f'{Path(path).name} must be a 64-bit little-endian x86-64 ELF')


def stage(source, composer, output, manifest, source_hash, composer_hash,
          gralloc=None, gralloc_hash=None):
    source,composer,output,manifest=map(Path,(source,composer,output,manifest))
    # Paths arrive from argparse as strings.
    gralloc=Path(gralloc) if gralloc is not None else None
    inputs=[source,composer]+([gralloc] if gralloc is not None else [])
    if any(p.is_symlink() or not p.is_file() for p in inputs):
        raise ValueError('source, composer and gralloc must be regular files, not symlinks')
    if len({p.resolve() for p in inputs}|{output.resolve(),manifest.resolve()})!=len(inputs)+2:
        raise ValueError('inputs and outputs must be distinct')
    if sha(source)!=source_hash or sha(composer)!=composer_hash:
        raise ValueError('input fingerprint mismatch')
    if gralloc is not None:
        if not gralloc_hash or sha(gralloc)!=gralloc_hash:
            raise ValueError('gralloc fingerprint mismatch')
    check_hal(composer)
    if gralloc is not None: check_hal(gralloc)
    with source.open('rb') as src, output.open('xb') as dst: shutil.copyfileobj(src,dst,1024*1024)
    def debug(cmd,write=False):
        p=subprocess.run([DEBUGFS,*(['-w'] if write else []),'-R',cmd,str(output)],capture_output=True,text=True,timeout=300,stdin=subprocess.DEVNULL,check=True)
        if any(x in p.stderr.lower() for x in ('file not found','no such file','error','filesystem full','not enough space')):
            raise ValueError('debugfs failed: '+p.stderr.strip())
        return p.stdout
    with tempfile.TemporaryDirectory(prefix='nexus-drm-') as td:
        tmp=Path(td)
        def exists(path):
            return kind(output,path)!='absent'
        def get_label(path,name):
            dest=tmp/name
            p=subprocess.run([DEBUGFS,'-R',f'ea_get -f {dest} {path} security.selinux',str(output)],capture_output=True,text=True,timeout=300,stdin=subprocess.DEVNULL,check=True)
            if not dest.is_file() or not dest.read_bytes(): raise ValueError('missing source SELinux label for '+path+': '+p.stderr)
            return dest
        def install(payload,target,mode,label,replace=False):
            # A replaced HAL keeps the label taken from the image, which is what
            # makes the pairing verifiable: same module name, same policy.
            if exists(target) and not replace:
                raise ValueError('refusing existing path: '+target)
            if exists(target):
                debug('rm '+target,True)
            input_file=tmp/('payload'+str(len(files)));input_file.write_bytes(payload)
            debug(f'write {input_file} {target}',True)
            debug(f'set_inode_field {target} mode 0{0o100000|mode:o}',True)
            debug(f'ea_set -f {label} {target} security.selinux',True)
            verify=tmp/('check'+str(len(files)))
            debug(f'dump {target} {verify}')
            if verify.read_bytes()!=payload: raise ValueError('readback differs: '+target)
            check=get_label(target,'label'+str(len(files)))
            if check.read_bytes()!=label.read_bytes(): raise ValueError('label readback differs: '+target)
            info=debug('stat '+target)
            if not re.search(r'Mode:\s*0?'+format(mode,'o')+r'\b',info): raise ValueError('mode mismatch: '+target)
            files.append({'target':target,'sha256':hashlib.sha256(payload).hexdigest(),'mode':oct(mode)})
        files=[];skipped=[];removed_hals=[]
        label_hal=get_label('/lib64/hw/hwcomposer.waydroid.so','hal-label')
        label_rc=get_label('/etc/init/android.hardware.graphics.composer@2.1-service.rc','rc-label')
        label_script=get_label('/bin/sh','script-label')
        label_vintf=get_label('/etc/vintf/manifest.xml','vintf-label')
        # init.waydroid.rc is often a symlink into /vendor/etc/init/hw; the
        # override has to be rewritten at its target or it silently survives.
        waydroid_rc=resolve(output,'/etc/init/init.waydroid.rc',
                            ('/etc/init/init.waydroid.rc','/vendor/etc/init/hw/init.waydroid.rc',
                             '/system/etc/init/hw/init.waydroid.rc'))
        waydroid_rc_path=waydroid_rc[0] if waydroid_rc else None
        label_waydroid_rc=None
        if waydroid_rc_path:
            label_waydroid_rc=get_label(waydroid_rc_path,'waydroid-rc-label')
        # The graphics properties belong in the image's own property file. When
        # /build.prop is an Android compatibility symlink (e.g. -> /system/build.prop)
        # it is followed, not replaced, so the image keeps its original layout.
        prop=resolve(output,'/build.prop',('/build.prop','/system/build.prop','/vendor/build.prop'))
        if prop is None: raise ValueError('no property file at /build.prop, /system/build.prop or /vendor/build.prop')
        prop_path,prop_via=prop
        label_prop=get_label(prop_path,'prop-label')
        for replaced in (prop_path,'/etc/vintf/manifest.xml',waydroid_rc_path):
            if replaced is None:
                continue
            found=kind(output,replaced)
            if found=='absent':
                if replaced=='/etc/vintf/manifest.xml':
                    raise ValueError('vendor VINTF manifest is required to remove the Waydroid HAL declarations')
                skipped.append({'path':replaced,'reason':'absent in this image'})
                continue
            if found!='regular':
                raise ValueError('unexpected file type for '+replaced+': '+found)
            original=tmp/('original'+replaced.replace('/','_'));debug(f'dump {replaced} {original}')
            if not original.is_file() or not original.read_bytes():
                raise ValueError('cannot read guest file for in-place update: '+replaced)
            if replaced==prop_path: updated=properties(original.read_bytes())
            elif replaced=='/etc/vintf/manifest.xml':
                updated=strip_waydroid_hals(original.read_bytes(),removed_hals)
            else: updated=rewrite_composer_service(original.read_bytes())
            debug('rm '+replaced,True)
            install(updated,replaced,0o600 if replaced==prop_path else 0o644,
                    {prop_path:label_prop,'/etc/vintf/manifest.xml':label_vintf,
                     waydroid_rc_path:label_waydroid_rc}[replaced])
        if waydroid_rc_path is None:
            skipped.append({'path':'/etc/init/init.waydroid.rc','reason':'absent in this image'})
        elif waydroid_rc[1] and waydroid_rc[1]!=waydroid_rc_path:
            skipped.append({'path':waydroid_rc[1],'reason':'symlink kept; rewritten at '+waydroid_rc_path})
        if prop_via and prop_via!=prop_path:
            skipped.append({'path':prop_via,'reason':'symlink kept; properties written to '+prop_path})
        install(composer.read_bytes(),'/lib64/hw/hwcomposer.drm.so',0o644,label_hal)
        # The foreign composer imports client handles through the gralloc module
        # the *same* build ships: pairing it with Waydroid's gralloc.gbm segfaults
        # at 0x0 inside the HAL, so the collaborator is staged with it.
        if gralloc is not None:
            # The pairing replaces the image's own gralloc.gbm; its label is the
            # one the composer's gralloc module is expected under.
            label_gralloc=get_label('/lib64/hw/gralloc.gbm.so','gralloc-label')
            install(gralloc.read_bytes(),'/lib64/hw/gralloc.gbm.so',0o644,label_gralloc,replace=True)
        # Keep init's import list consistent with the runtime init is told to
        # use. Both forms are advertised; only one can exist, so the one that
        # does exist for the effective ro.zygote is ensured here.
        for absent_import, wanted_source in (
                ('/system/etc/init/hw/init.zygote64.rc', '/system/etc/init/hw/init.zygote64_32.rc'),
                ('/etc/init/hw/init.zygote64.rc', '/system/etc/init/hw/init.zygote64_32.rc')):
            if kind(output, absent_import) != 'absent':
                continue
            if kind(output, wanted_source) != 'regular':
                continue
            original = tmp / 'zygote64-32.rc'
            debug(f'dump {wanted_source} {original}')
            install(split_zygote64_rc(original.read_bytes()), absent_import, 0o644, label_rc)
            zygote_fixup = {'created': absent_import, 'from': wanted_source}
            break
        else:
            zygote_fixup = {'created': None, 'from': None}
        install(UEVENTD,'/ueventd.rc',0o644,label_rc)
        install(DIAG_RC,'/etc/init/nexus-graphics-diag.rc',0o644,label_rc)
        install(DIAG_SH,'/bin/nexus-graphics-diag.sh',0o755,label_script)
    if sha(source)!=source_hash or sha(composer)!=composer_hash or (
            gralloc is not None and sha(gralloc)!=gralloc_hash):
        raise ValueError('input changed during staging')
    result={'schema':1,'source_vendor_sha256':source_hash,'foreign_hal_sha256':composer_hash,
            'foreign_gralloc_sha256':gralloc_hash if gralloc is not None else None,
            'derived_vendor_sha256':sha(output),'files':files,'skipped':skipped,'removed_vintf_hals':removed_hals,'properties':PROPERTIES,
            'zygote64_rc':zygote_fixup,
            'scope':'isolated CI experiment; HAL ABI and gralloc/EGL/DRM compatibility unverified; not redistributable or boot certified'}
    with manifest.open('x') as f: json.dump(result,f,indent=2); f.write('\n')
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for flag in ('source','composer','output','manifest','source-sha256','composer-sha256'): p.add_argument('--'+flag,required=True)
    p.add_argument('--gralloc',help='optional matching gralloc HAL to stage with the composer')
    p.add_argument('--gralloc-sha256')
    a=p.parse_args()
    if bool(a.gralloc)!=bool(a.gralloc_sha256):
        p.error('--gralloc and --gralloc-sha256 must be given together')
    try:
        result=stage(a.source,a.composer,a.output,a.manifest,a.source_sha256,a.composer_sha256,
                     a.gralloc,a.gralloc_sha256)
    except Exception as error:  # checks annotate stderr-less failures; job logs may be unavailable
        print(f'::error::DRM_STAGE_FAILURE={type(error).__name__}: {error}',flush=True)
        raise
    print(json.dumps(result,indent=2),flush=True)


if __name__=='__main__': main()
