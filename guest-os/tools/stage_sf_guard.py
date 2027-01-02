"""Install an opt-in SurfaceFlinger master-drop diagnostic into a disposable image."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'

SF_WAIT_SH = b'''#!/system/bin/sh
# SurfaceFlinger start gate. Rewritten after boot 53269579210: the previous gate
# counted 600 iterations and forked grep (twice) and sleep in each one. Its one
# D-state sample was a forked child still inside exec at 1317 s, and the wrapper
# was alive at 3372 s with no outcome line, so the budget was never reached.
# The deadline is now wall-clock uptime and the loop forks nothing.
#
# The display composer attaches its pipeline late (DRM probe and master claim
# take ~60 s on a cold boot); SurfaceFlinger starting before that misses the
# initial hotplug. The signals are the pipeline marker and a composer row with
# master=y in the debugfs clients table (drm_clients_info prints
# "command tgid dev master a uid magic", so master is field 4).
#
# Structure:
#  - A ticker subshell writes one line a second to a FIFO. The loop blocks on
#    that FIFO and reads /proc/uptime and a state file with builtins only.
#  - A probe subshell reads the clients table with builtins and writes its state
#    to /dev/nexus-sf-gate.state. drm_clients_info holds filelist_mutex while it
#    prints, so a wedged read stays in the probe and cannot hold the gate. At the
#    deadline the probe writes a kick line so the loop wakes even if the ticker
#    is late.
#  - The deadline is 60 s of uptime. Whatever the outcome, the gate then execs
#    surfaceflinger.
#  - /data/nexus-sf-gate.log gets every tick and the outcome. The console gets one
#    token, NEXUS_DIAG_SF_GATE.
fifo=/dev/nexus-sf-gate.fifo
state=/dev/nexus-sf-gate.state
log=/data/nexus-sf-gate.log
deadline_s=60
read -r up _ < /proc/uptime
deadline=$(( ${up%.*} + deadline_s ))
rm -f "$fifo" "$state"
echo "NEXUS_SF_GATE_BEGIN uptime=$up deadline=$deadline" >> "$log" 2>/dev/null
if [ ! -x /system/bin/sleep ] || ! mkfifo "$fifo" 2>/dev/null; then
  echo "<6>NEXUS_DIAG_SF_GATE outcome=no_pacing" > /dev/kmsg 2>/dev/null
  echo "NEXUS_SF_GATE_OUTCOME outcome=no_pacing" >> "$log" 2>/dev/null
  exec /system/bin/surfaceflinger
fi
exec 9<>"$fifo"
( while :; do echo t; /system/bin/sleep 1; done ) >&9 2>/dev/null &
ticker=$!
probe() {
  mounted=0
  n=0
  while :; do
    n=$(( n + 1 ))
    read -r pu _ < /proc/uptime
    if [ "$mounted" = 0 ]; then
      if [ ! -r /sys/kernel/debug/dri/0/clients ]; then
        mkdir -p /sys/kernel/debug 2>/dev/null
        mount -t debugfs debugfs /sys/kernel/debug 2>/dev/null
      fi
      if [ -r /sys/kernel/debug/dri/0/clients ]; then mounted=1; fi
    fi
    st=absent
    if [ "$mounted" = 1 ]; then
      st=no_master
      while read -r comm tgid dev master auth uid magic; do
        case "$comm" in
          composer*) if [ "$master" = y ]; then st=master; fi ;;
        esac
      done < /sys/kernel/debug/dri/0/clients
    fi
    echo "n=$n up=$pu state=$st" > "$state"
    if [ "$(( ${pu%.*} ))" -ge $(( deadline + 5 )) ]; then
      echo kick > "$fifo"
      break
    fi
    /system/bin/sleep 1
  done
}
( probe ) >/dev/null 2>&1 &
probe_pid=$!
count=0
outcome=deadline
while :; do
  read -r _line <&9 || { outcome=fifo_error; break; }
  count=$(( count + 1 ))
  read -r up _ < /proc/uptime
  probe_state=none
  if [ -r "$state" ]; then read -r probe_state < "$state"; fi
  echo "TICK n=$count up=$up probe=[$probe_state]" >> "$log" 2>/dev/null
  case "$probe_state" in
    *state=master) outcome=composer_master; break ;;
  esac
  if [ -f /data/local/tmp/nexus-pipeline-ready ]; then outcome=pipeline_ready; break; fi
  if [ "$(( ${up%.*} ))" -ge "$deadline" ]; then break; fi
done
kill "$ticker" "$probe_pid" 2>/dev/null
exec 9<&-
read -r up _ < /proc/uptime
echo "NEXUS_SF_GATE_OUTCOME outcome=$outcome ticks=$count up=$up" >> "$log" 2>/dev/null
echo "<6>NEXUS_DIAG_SF_GATE outcome=$outcome ticks=$count" > /dev/kmsg 2>/dev/null
exec /system/bin/surfaceflinger
'''


def inject(data, jit_keep=False):
    pattern = rb'(?m)^service[ \t]+surfaceflinger[ \t]+/system/bin/surfaceflinger[ \t]*$'
    matches = list(re.finditer(pattern, data))
    if len(matches) != 1 or b'LD_PRELOAD' in data:
        raise ValueError('unexpected surfaceflinger service or existing preload')
    i = matches[0].end()
    # Trace mode stays off for SurfaceFlinger: the per-call readlink/log
    # machinery runs on every close under fd churn, and the post-boot crash
    # (SIGSEGV with pc inside heap memory in an SF worker thread, boots
    # BB/BD) points at corruption in exactly that path. Drop-at-open alone
    # is what the composer's win requires.
    preload = b'/system/lib64/libnexus_sf_guard.so'
    if jit_keep:
        # SwiftShader's Reactor jitcache munmaps routine pages on eviction
        # while another thread still executes them (SIGSEGV SEGV_MAPERR with
        # the faulting PC itself inside a malloc-backed executable page at a
        # constant offset, boots DY34-DY42 at the boot-animation to launcher
        # transition, 378 frames of boot animation presented clean first).
        # MALLOC_CONF cannot stop that unmap: the jitcache owns its pages
        # through direct mmap/munmap, outside jemalloc. The jit-keep
        # interposer blocks only executable-page unmaps, leaving stale
        # routines validly mapped for any thread still running them.
        preload += b':/system/lib64/libnexus_jit_keep.so'
    data = data[:i] + b'\n    setenv LD_PRELOAD ' + preload + b'\n    setenv MALLOC_CONF retain:true,dirty_decay_ms:-1,muzzy_decay_ms:-1' + data[i:]
    # Boot DY3's traces showed the terminal wedge: the composer attaches the
    # display pipeline ~60 s into a cold boot, after surfaceflinger already
    # registered ("Ignoring VSYNC request while display is disconnected" 100
    # ms after "Attaching pipeline"), so the initial hotplug is lost and every
    # framework boot wedges in DisplayManagerService.onBootPhase waiting on
    # setDisplayPowerMode until the Watchdog kills system_server and init
    # sweeps the zygote group. Gate the SF start on the pipeline-ready marker
    # the DIAG watcher touches, so the hotplug lands on a listening client.
    data = re.compile(pattern).sub(b'service surfaceflinger /system/bin/nexus-sf-wait.sh', data, count=1)
    # The tombstone of the surviving SIGSEGV (boot 50996940584,
    # tombstone_01) is SwiftShader's Reactor JIT crashing on an unmapped
    # page at SurfaceFlinger's first real composition. One crash must not
    # reset the whole framework: the service's onrestart carries
    # `restart zygote`, whose cascade restarts zygote and every child HAL,
    # erasing the completed boot each time. Init restarts SurfaceFlinger by
    # itself, so dropping the cascade line turns a composition crash into a
    # bounded retry instead of a framework reset.
    stripped, hits = re.subn(rb'(?m)^\s*onrestart\s+restart\s+zygote\s*\n', b'', data)
    if hits != 1:
        raise ValueError('expected exactly one onrestart restart zygote, got %d' % hits)
    return stripped


ZYGOTE_RC_CANDIDATES = (
    '/system/etc/init/hw/init.zygote64_32.rc',
    '/system/etc/init/hw/init.zygote64.rc',
    '/system/etc/init/init.zygote64_32.rc',
    '/system/etc/init/init.zygote64.rc',
    '/init.zygote64_32.rc', '/init.zygote64.rc'
)

# Which shims the 64-bit zygote preloads. Every app forks from it, so each one
# lands in every app. Boot 52689360372: with the guard and jit-keep both live,
# the zygote finished preloadResources and then stopped logging at 84% CPU,
# before preloadOpenGL's SwiftShader/EGL init. The guard is the one of the two
# whose free() path is heavy, so the zygote is first tested with jit-keep alone.
ZYGOTE_PRELOAD_GUARD = False


def zygote_with_preload(z_original, jit_keep, guard=ZYGOTE_PRELOAD_GUARD):
    """Return an rc whose 64-bit zygote service preloads the requested shims.

    Raises ValueError when the rc has no app_process64 zygote block, when the
    block already preloads one of them, or when the result would not carry
    exactly one preload line for each.
    """
    libs = []
    if guard:
        libs.append(b'/system/lib64/libnexus_sf_guard.so')
    if jit_keep:
        # The launcher's RenderThread died in the freed-routine race in apps.
        libs.append(b'/system/lib64/libnexus_jit_keep.so')
    if not libs:
        raise ValueError('nothing to preload into the zygote')
    preload_value = b':'.join(libs)
    marker = b'libnexus_sf_guard.so' if guard else b'libnexus_jit_keep.so'
    block = re.search(rb'(?ms)^service[ \t]+zygote[ \t]+/system/bin/app_process64\b.*?(?=^service |\Z)',
                      z_original)
    if not block:
        raise ValueError('no app_process64 zygote service block')
    zy_text = block.group(0)
    preload_line = re.search(rb'(?m)^([ \t]*setenv LD_PRELOAD[ \t]+)([^\n]*)$', zy_text)
    if preload_line:
        if marker in preload_line.group(2):
            raise ValueError('zygote already preloads ' + marker.decode())
        zy_payload = zy_text[:preload_line.start()] + preload_line.group(1) + \
            preload_line.group(2) + b':' + preload_value + \
            zy_text[preload_line.end():] + \
            b'\n    setenv MALLOC_CONF retain:true,dirty_decay_ms:-1,muzzy_decay_ms:-1'
    else:
        header = re.search(rb'(?m)^service[ \t]+zygote[ \t]+/system/bin/app_process64\b[^\n]*$', zy_text)
        zy_payload = zy_text[:header.end()] + \
            b'\n    setenv LD_PRELOAD ' + preload_value + \
            b'\n    setenv MALLOC_CONF retain:true,dirty_decay_ms:-1,muzzy_decay_ms:-1' + \
            zy_text[header.end():]
    zy_modified = z_original[:block.start()] + zy_payload + z_original[block.end():]
    if zy_modified.count(marker) != 1:
        raise ValueError('expected exactly one zygote preload line')
    return zy_modified


def stage(image, guard, expected, manifest, jit_keep=None, jit_keep_hash=None):
    image, guard = Path(image), Path(guard)
    if jit_keep is not None:
        jit_keep = Path(jit_keep)
    if not image.is_file() or image.is_symlink() or not guard.is_file() or guard.is_symlink():
        raise ValueError('expected regular disposable image and guard')
    if hashlib.sha256(guard.read_bytes()).hexdigest() != expected:
        raise ValueError('guard fingerprint mismatch')
    if (jit_keep is None) != (jit_keep_hash is None):
        raise ValueError('jit-keep library and its fingerprint must be given together')
    jit_keep_payload = jit_keep.read_bytes() if jit_keep is not None else None
    if jit_keep_payload is not None and hashlib.sha256(jit_keep_payload).hexdigest() != jit_keep_hash:
        raise ValueError('jit-keep fingerprint mismatch')
    with tempfile.TemporaryDirectory(prefix='nexus-sf-') as directory:
        tmp = Path(directory)
        def run(command, write=False):
            proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', command, str(image)],
                                  capture_output=True, text=True, check=True, timeout=120)
            err = proc.stderr.lower()
            if write and any(x in err for x in ('error', 'not found', 'no such', 'failed')):
                raise ValueError(proc.stderr)
            return proc.stdout
        def exists(path):
            return 'Inode:' in run('stat ' + path)
        # The ACTIVE surfaceflinger service in this image is the block init
        # actually parses. The stock AOSP rc also defines the service, but
        # init logs "ignored duplicate definition" for it and uses the
        # Waydroid rc — boot 50624972250's snapshot showed zero guard lines
        # from SF because the preload landed on the ignored duplicate. Each
        # candidate is inspected and the first one that actually contains
        # the service line wins. Boot DY's serial then showed the guest
        # parsing /init.waydroid.rc, /vendor/etc/init/hw/init.waydroid.rc,
        # /system/etc/init/init.waydroid.rc and finally
        # /system/etc/init/surfaceflinger.rc, whose definition wins because
        # init keeps the LAST parsed one (the DU allocator lesson again); in
        # the system image the guest /system/etc/init/X spellings are
        # /etc/init/X, so the active file comes first here and the earlier,
        # superseded definitions only serve as fallbacks.
        pattern = re.compile(rb'(?m)^service[ \t]+surfaceflinger[ \t]+/system/bin/surfaceflinger\b')
        rc = None
        original = None
        for candidate in ('/etc/init/surfaceflinger.rc', '/etc/init/init.waydroid.rc',
                          '/init.waydroid.rc'):
            if not exists(candidate):
                continue
            probe = tmp / ('probe-' + candidate.strip('/').replace('/', '_'))
            run(f'dump {candidate} {probe}')
            content = probe.read_bytes()
            if len(pattern.findall(content)) == 1:
                rc = candidate
                original = probe
                break
        libdir = next((p for p in ('/system/lib64', '/lib64') if exists(p)), None)
        if not rc or not libdir:
            raise ValueError('missing surfaceflinger rc or system library directory')
        lib = libdir + '/libnexus_sf_guard.so'
        if exists(lib):
            raise ValueError('guard already exists')
        # The candidate dump already holds the unmodified rc bytes.
        payload = inject(original.read_bytes(), jit_keep=jit_keep_payload is not None)
        label = tmp / 'rc-label'
        run(f'ea_get -f {label} {rc} security.selinux')
        lib_label = tmp / 'lib-label'
        run(f'ea_get -f {lib_label} {libdir}/libc.so security.selinux')
        if not label.is_file() or not lib_label.is_file() or not label.stat().st_size or not lib_label.stat().st_size:
            raise ValueError('missing existing system labels')
        modified = tmp / 'modified.rc'; modified.write_bytes(payload)
        run('rm ' + rc, True)
        run(f'write {modified} {rc}', True)
        run(f'set_inode_field {rc} mode 0100644', True)
        run(f'ea_set -f {label} {rc} security.selinux', True)
        # The wrapper that gates the SF start on the pipeline-ready marker
        # (boot DY3's lost initial hotplug). Its label comes from the binary
        # it replaces, so the system domain can run it unchanged.
        sf_label = tmp / 'sfbin-label'
        run(f'ea_get -f {sf_label} /system/bin/surfaceflinger security.selinux')
        wait = tmp / 'nexus-sf-wait.sh'; wait.write_bytes(SF_WAIT_SH)
        if exists('/system/bin/nexus-sf-wait.sh'):
            run('rm /system/bin/nexus-sf-wait.sh', True)
        run(f'write {wait} /system/bin/nexus-sf-wait.sh', True)
        run('set_inode_field /system/bin/nexus-sf-wait.sh mode 0100755', True)
        run(f'ea_set -f {sf_label} /system/bin/nexus-sf-wait.sh security.selinux', True)
        run(f'write {guard.resolve()} {lib}', True)
        run(f'set_inode_field {lib} mode 0100644', True)
        run(f'ea_set -f {lib_label} {lib} security.selinux', True)
        expected_files = [(rc, payload), (lib, guard.read_bytes())]
        if jit_keep_payload is not None:
            # The preload path in the rc is /system/lib64; refuse a library
            # directory that would silently diverge from it.
            if libdir != '/system/lib64':
                raise ValueError('jit-keep preload expects /system/lib64, got ' + libdir)
            keep_lib = libdir + '/libnexus_jit_keep.so'
            if exists(keep_lib):
                raise ValueError('jit-keep library already exists')
            run(f'write {jit_keep.resolve()} {keep_lib}', True)
            run(f'set_inode_field {keep_lib} mode 0100644', True)
            run(f'ea_set -f {lib_label} {keep_lib} security.selinux', True)
            expected_files.append((keep_lib, jit_keep_payload))
        for guest, expected_bytes in expected_files:
            check = tmp / ('check-' + str(len(expected_bytes)))
            run(f'dump {guest} {check}')
            if check.read_bytes() != expected_bytes:
                raise ValueError('image readback mismatch: ' + guest)
        # lmkd silently SIGKILLs the biggest task — zygote — under post-boot
        # PSI spikes, and its kills are invisible on serial (boots BF/BD/BR
        # swept services with signal 9 and reset the completed boot). The
        # staged ro.lmk properties race lmkd's on-init start; making the
        # daemon a no-op removes the ordering race entirely. The kernel OOM
        # path stays as the true last resort.
        lmkd_rc = '/system/etc/init/lmkd.rc'
        if exists(lmkd_rc):
            lmkd_probe = tmp / 'lmkd-rc'
            run(f'dump {lmkd_rc} {lmkd_probe}')
            lmkd_payload, hits = re.subn(rb'(?m)^service lmkd /system/bin/lmkd\s*$',
                                         b'service lmkd /system/bin/true\n    oneshot',
                                         lmkd_probe.read_bytes())
            if hits != 1:
                raise ValueError('expected exactly one lmkd service line, got %d' % hits)
            lmkd_label = tmp / 'lmkd-label'
            run(f'ea_get -f {lmkd_label} {lmkd_rc} security.selinux')
            lmkd_modified = tmp / 'lmkd-modified.rc'; lmkd_modified.write_bytes(lmkd_payload)
            run('rm ' + lmkd_rc, True)
            run(f'write {lmkd_modified} {lmkd_rc}', True)
            run(f'set_inode_field {lmkd_rc} mode 0100644', True)
            run(f'ea_set -f {lmkd_label} {lmkd_rc} security.selinux', True)
            lmkd_check = tmp / 'lmkd-check'
            run(f'dump {lmkd_rc} {lmkd_check}')
            if lmkd_check.read_bytes() != lmkd_payload:
                raise ValueError('image readback mismatch: ' + lmkd_rc)
        # SwiftShader 4.1's multithreaded rasterizer races its own routine
        # and constants teardown: every boot that reaches real app rendering
        # loses a RenderThread to SIGSEGV in JIT'd shader code reading an
        # unmapped page just past a one-page constants block (boots BT/BU/
        # BZ/CB: com.android.launcher3 tid RenderThread pc 0x395
        # [anon:libc_malloc], fault addr = rcx + rax*4, consecutive SIMD
        # lanes). SwiftShader reads SwiftShader.ini from the process working
        # directory, which init leaves at /, so serializing the workers and
        # enlarging the routine caches removes both the cross-thread use
        # after free and the eviction path. Unknown keys are ignored, so the
        # cache keys degrade harmlessly on any other build.
        ini_payload = (b'[Renderer]\nThreadCount=1\n[Caches]\n'
                       b'VertexRoutineCacheSize=16384\nPixelRoutineCacheSize=16384\n')
        ini_paths = []
        for ini_path in ('/SwiftShader.ini', '/system/SwiftShader.ini'):
            if exists(ini_path):
                raise ValueError('swiftshader ini already exists: ' + ini_path)
            ini_source = tmp / 'swiftshader-ini'
            ini_source.write_bytes(ini_payload)
            run(f'write {ini_source} {ini_path}', True)
            run(f'set_inode_field {ini_path} mode 0100644', True)
            run(f'ea_set -f {label} {ini_path} security.selinux', True)
            ini_check = tmp / 'swiftshader-check'
            run(f'dump {ini_path} {ini_check}')
            if ini_check.read_bytes() != ini_payload:
                raise ValueError('image readback mismatch: ' + ini_path)
            ini_paths.append(ini_path)
        # jemalloc (apps and most services on this release) munmaps freed
        # large chunks by default; SwiftShader's JIT'd routine keeps reading
        # its constants across the free, so the unmap is the SIGSEGV
        # (page-aligned faults = freed mmap'd buffers). bionic's mallopt
        # cannot stop jemalloc from returning pages, but MALLOC_CONF can:
        # retain the address space and never decay dirty pages.
        # The same race crashes app processes: the launcher's RenderThread
        # died in the identical JIT'd shader read (boot CB, dropbox
        # system_app_native_crash) and the desktop can only freeze scanout if
        # the launcher draws. The primary zygote is preloaded so every 64-bit
        # app inherits the no-trim mallopt. The 32-bit zygote_secondary must
        # NOT preload a 64-bit library, so only the app_process64 service
        # block is touched.
        # Every app is forked from this zygote, so a shim missing here leaves
        # the launcher on the freed-routine crash regardless of SurfaceFlinger
        # (boot 52555028988: launcher RenderThread SIGSEGV at pc 0x395 in a
        # malloc page). The candidate that actually holds the 64-bit zygote
        # block wins; when the shim is requested, finding none is fatal.
        # Every candidate that holds the 64-bit zygote block is patched, not
        # just the first. Init imports ONE of these files (chosen by the
        # ro.zygote property), and on this image the first match was
        # init.zygote64_32.rc while init read init.zygote64.rc. Boot 52658019320
        # shows the consequence: the zygote's environment had no LD_PRELOAD and
        # it mapped no shim, so every app forked from it, including the
        # launcher, ran without the freed-routine guard. A patch to an unread
        # copy is harmless, so patching all of them removes the guess.
        zygote_rc_paths = []
        for zn, p in enumerate(ZYGOTE_RC_CANDIDATES):
            if not exists(p):
                continue
            probe_check = tmp / ('zygote-probe-' + str(zn))
            run(f'dump {p} {probe_check}')
            if re.search(rb'(?ms)^service[ \t]+zygote[ \t]+/system/bin/app_process64\b', probe_check.read_bytes()):
                zygote_rc_paths.append(p)
        if jit_keep_payload is not None and not zygote_rc_paths:
            raise ValueError('jit-keep requires the 64-bit zygote preload, but no zygote rc holds app_process64')
        zygote_preload = False
        for zn, zygote_rc_path in enumerate(zygote_rc_paths):
            z_probe = tmp / ('zygote-rc-' + str(zn))
            run(f'dump {zygote_rc_path} {z_probe}')
            z_original = z_probe.read_bytes()
            zy_modified = zygote_with_preload(z_original, jit_keep=jit_keep_payload is not None)
            z_label = tmp / ('zygote-label-' + str(zn))
            run(f'ea_get -f {z_label} {zygote_rc_path} security.selinux')
            z_file = tmp / ('zygote-modified-' + str(zn) + '.rc'); z_file.write_bytes(zy_modified)
            run('rm ' + zygote_rc_path, True)
            run(f'write {z_file} {zygote_rc_path}', True)
            run(f'set_inode_field {zygote_rc_path} mode 0100644', True)
            run(f'ea_set -f {z_label} {zygote_rc_path} security.selinux', True)
            z_check = tmp / ('zygote-check-' + str(zn))
            run(f'dump {zygote_rc_path} {z_check}')
            if z_check.read_bytes() != zy_modified:
                raise ValueError('image readback mismatch: ' + zygote_rc_path)
            zygote_preload = True
        # hwservicemanager's onrestart class-restarts main, hal and
        # early_hal; when the manager itself dies — boot CP caught it with
        # signal 13 (SIGPIPE) writing to the init ctl socket under load —
        # init SIGKILLs every service in those classes. That cascade is the
        # real source of the framework resets chased since boot BM: zygote,
        # netd, audioserver and every HAL swept with signal 9 in one go.
        # Strip the class restarts (the manager auto-restarts anyway) and
        # preload the guard so SIGPIPE is ignored, which removes the write
        # race that kills it. The 32-bit zygote never sees this library.
        hw_rc_path = '/system/etc/init/hwservicemanager.rc'
        if exists(hw_rc_path):
            hw_probe = tmp / 'hwservicemanager-rc'
            run(f'dump {hw_rc_path} {hw_probe}')
            hw_original = hw_probe.read_bytes()
            stripped, hits = re.subn(rb'(?m)^[ \t]*onrestart[ \t]+class_restart[ \t]+(?:main|hal|early_hal)[ \t]*\n',
                                     b'', hw_original)
            if hits != 3:
                raise ValueError('expected exactly three hwservicemanager class_restart lines, got %d' % hits)
            hw_service = re.search(rb'(?ms)^service[ \t]+hwservicemanager\b[^\n]*$',
                                   stripped)
            if not hw_service:
                raise ValueError('no hwservicemanager service line')
            if b'libnexus_sf_guard.so' in stripped:
                raise ValueError('hwservicemanager already preloads the guard')
            stripped = stripped[:hw_service.end()] + \
                b'\n    setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so' + \
                b'\n    setenv MALLOC_CONF retain:true,dirty_decay_ms:-1,muzzy_decay_ms:-1' + \
                stripped[hw_service.end():]
            hw_label = tmp / 'hwservicemanager-label'
            run(f'ea_get -f {hw_label} {hw_rc_path} security.selinux')
            hw_file = tmp / 'hwservicemanager-modified.rc'; hw_file.write_bytes(stripped)
            run('rm ' + hw_rc_path, True)
            run(f'write {hw_file} {hw_rc_path}', True)
            run(f'set_inode_field {hw_rc_path} mode 0100644', True)
            run(f'ea_set -f {hw_label} {hw_rc_path} security.selinux', True)
            hw_check = tmp / 'hwservicemanager-check'
            run(f'dump {hw_rc_path} {hw_check}')
            if hw_check.read_bytes() != stripped:
                raise ValueError('image readback mismatch: ' + hw_rc_path)
            hwservicemanager_cascade_stripped = True
        else:
            hwservicemanager_cascade_stripped = False
        Path(manifest).write_text(json.dumps({'rc': rc, 'library': lib, 'guard_sha256': expected,
                                              'jit_keep': jit_keep_payload is not None,
                                              'lmkd_neutralized': True,
                                              'swiftshader_ini': ini_paths,
                                              'zygote_preload': zygote_preload,
                                              'zygote_rc_paths': zygote_rc_paths,
                                              'hwservicemanager_cascade_stripped': hwservicemanager_cascade_stripped,
                                              'scope': 'disposable diagnostic, not certification'}, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--guard', required=True)
    parser.add_argument('--guard-sha256', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--jit-keep', required=False, default=None)
    parser.add_argument('--jit-keep-sha256', required=False, default=None)
    args = parser.parse_args()
    stage(args.image, args.guard, args.guard_sha256, args.manifest,
          jit_keep=args.jit_keep, jit_keep_hash=args.jit_keep_sha256)


if __name__ == '__main__':
    main()
