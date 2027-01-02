"""Create a disposable vendor image for a DRM HAL compatibility experiment.

This cross-vendor experiment is NOT an ABI, graphics, SELinux, license or boot
certification. The supplied HAL is not bundled or redistributed by this tool.
Inputs are never modified; failures leave an explicitly named partial output.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
PROPERTIES = {'ro.hardware.hwcomposer': 'drm', 'ro.hardware.gralloc': 'gbm',
              'ro.hardware.egl': 'swiftshader', 'ro.sf.lcd_density': '160',
              # The allocator stays on the primary node (minigbm default
              # card0): boot 50472263962 proved this pinned build cannot
              # allocate on the render node at all ("GRALLOC-GBM: failed to
              # create BO"). Its master claim is instead ordered behind the
              # composer's by the wrapper below, because the debugfs clients
              # table in boot 50469950939 (ticks 12 and 24) showed the
              # allocator holding DRM master while the composer held none,
              # which is exactly the black-scanout blocker.
              # Diagnostic mode filter: string found in the exact hashed HAL;
              # runtime selection and KMS commit must still be observed.
              'debug.drm.mode.force': '800x600@60',
              # User-requested connector hint: exact HAL support is unverified.
              'drm.hwc.display_primary': 'Virtual-1',
              'debug.sf.hw': '1',
              'debug.sf.enable_hwc_vds': '0',
              # GL backpressure stays on: SurfaceFlinger must wait for GL
              # fences so SwiftShader's worker threads never render into a
              # buffer whose mapping is being torn down (boots BT/BU: SIGSEGV
              # in JIT'd shader code reading an unmapped page).
              'debug.sf.enable_gl_backpressure': '1',
              # The disable-backpressure and latch_unsignaled fence
              # diagnostics are retired: latching an unfinished buffer let
              # the previous frame's mapping be released mid-render.
              'debug.sf.disable_backpressure': '0',
              'debug.sf.latch_unsignaled': '0',
              # Baseline diagnostic only; Android may compile dispatch tracing out.
              'log.tag.InputDispatcher': 'VERBOSE',
              'vendor.hwc.drm.device': '/dev/dri/card0',
              'hwc.drm.device': '/dev/dri/card0',
              # Request deferred Zygote driver loading; timing is unverified.
              'ro.zygote.disable_gl_preload': 'true',
              # Post-boot churn (verification, dex2oat residue) spikes PSI on
              # two-to-four vCPUs, and lmkd's kill of the biggest task —
              # zygote — is invisible on serial: boots BF/BD/BM lost the
              # completed boot to an unlogged SIGKILL. Zero minfree levels
              # leave lmkd alive but idle for the observe window; the kernel
              # OOM path stays as the true last resort.
              'ro.lmk.use_psi': 'false',
              'ro.lmk.minfree_levels': '0:0',
              # Requested extract-only diagnostic configuration. Properties
              # do not prove that dex2oat will avoid crashes or that Home renders.
              'dalvik.vm.dex2oat-filter': 'extract',
              'dalvik.vm.image-dex2oat-filter': 'extract',
              'dalvik.vm.usejit': 'true',
              'dalvik.vm.usejitprofiles': 'false',
              'dalvik.vm.systemservercompilerfilter': 'extract',
              'pm.dexopt.boot': 'extract', 'pm.dexopt.install': 'extract',
              'pm.dexopt.bg-dexopt': 'extract', 'pm.dexopt.first-boot': 'extract',
              'pm.dexopt.core-app': 'extract', 'pm.dexopt.inactive': 'extract',
              'pm.dexopt.cmdline': 'extract', 'pm.dexopt.shared': 'extract', 'pm.dexopt.ab-ota': 'extract',
              # The requested normal dex2oat flag replaces --no-watch-dog for
              # that path; previous slow runs saw SIGALRM. Image/boot retain it.
              'dalvik.vm.dex2oat-flags': '--compiler-filter=extract',
              'dalvik.vm.image-dex2oat-flags': '--no-watch-dog',
              'dalvik.vm.boot-dex2oat-flags': '--no-watch-dog',
              # Nothing here is debugged, so JNI checking and debug info are
              # pure cost on a core this slow.
              'dalvik.vm.checkjni': 'false', 'dalvik.vm.check-jni': 'false',
              'ro.kernel.android.checkjni': '0',
              'debug.generate-debug-info': 'false',
              # The other half of the same switch. installd adds
              # `--generate-mini-debug-info` to every dex2oat invocation when
              # `dalvik.vm.dex2oat-minidebuginfo` is true, and on this image it
              # is: 32-bit dex2oat then faults in the thread that compresses the
              # mini debug info ("Mini-debug-info" in the tombstone) on every
              # single compile. Boot 47613206599 lost nine dex2oat processes to
              # it before the framework had finished starting, which is a large
              # part of why app starts were slow enough to ANR. The debug info
              # buys nothing on a disposable guest; the backtraces it exists for
              # are not needed here.
              'dalvik.vm.dex2oat-minidebuginfo': 'false',
              # Request at most two dex2oat threads per compiler process.
              # Two-core affinity below is a diagnostic request; concurrency
              # and boot-time benefit are not established by property values.
              'dalvik.vm.dex2oat-threads': '1',
              'dalvik.vm.boot-dex2oat-threads': '1',
              'dalvik.vm.image-dex2oat-threads': '1',
              # This image requires at least two online CPUs: ART rejects any
              # offline CPU in its affinity list. Runtime performance is unknown.
              'dalvik.vm.dex2oat-cpu-set': '0,1',
              'dalvik.vm.boot-dex2oat-cpu-set': '0,1',
              'dalvik.vm.image-dex2oat-cpu-set': '0,1',
              # Heap sizes are per-process limits in the guest's own RAM, which
              # has well over a gigabyte free; the ART defaults are tuned for
              # much smaller devices than this one.
              'dalvik.vm.heapgrowthlimit': '256m', 'dalvik.vm.heapsize': '512m',
              'dalvik.vm.heapstartsize': '16m',
              'dalvik.vm.heaptargetutilization': '0.75',
              'dalvik.vm.heapminfree': '512k', 'dalvik.vm.heapmaxfree': '8m',
              # system_server's Watchdog aborts the boot when a handler misses
              # its deadline, and on emulated cores it does: run 47407569948
              # died in startOtherServices with `system_server_watchdog`, and
              # boot 47600254535 died with `*** WATCHDOG KILLING SYSTEM PROCESS:
              # Blocked in handler on main thread (main)`.
              # This property is Build.HW_TIMEOUT_MULTIPLIER, which is the
              # documented multiplier for ANR and service timeouts. It is kept
              # because those paths do read it, but it is *not* a fix for the
              # watchdog: this release's Watchdog uses a constant 60 s
              # (DEFAULT_TIMEOUT) and never consults the multiplier, so the only
              # cure is not leaving the main thread blocked that long.
              'ro.hw_timeout_multiplier': '10',
              # Nobody watches this guest, and the boot animation renders
              # through SwiftShader on the same two vCPUs the framework needs.
              # A measured boot put bootanimation first in CPU at 38.5% of a
              # core while system_server's main thread was trying to stay inside
              # its hardcoded 60 s watchdog. Skipping it hands that back.
              'debug.sf.nobootanimation': '1',
              # Phase offsets are configuration only; they do not establish
              # that hardware or software VSYNC callbacks reach SurfaceFlinger.
              'debug.sf.vsync_phase_offset_ns': '0',
              'debug.cpurenderer.vsync': '1',
              'ro.surface_flinger.has_wide_color_display': 'false',
              'ro.surface_flinger.has_HDR_display': 'false',
              'ro.surface_flinger.primary_display_orientation': 'ORIENTATION_0',
              'ro.surface_flinger.use_color_management': 'false',
              'ro.surface_flinger.protected_contents': 'false',
              # The only sensor HAL in this vendor image exits immediately, so
              # its VINTF declaration is dropped (see drop_unserviceable_hals).
              # SensorService itself must still publish "sensorservice": with it
              # unpublished, SensorManager::assertStateLocked() -- reached from
              # DisplayRotation -> WindowOrientationListener ->
              # SystemSensorManager.nativeCreate -- loops on getService() for 60
              # tries of one second each and then LOG_ALWAYS_FATAL. That 60 s
              # block is exactly what the framework watchdog reported.
              # SensorService::publish() is just `new SensorService()`, so it
              # does not need a HAL: with the declaration gone it lists zero
              # sensors and registers in milliseconds. AOSP's default is already
              # 1; it is set explicitly so the intent is visible in the manifest.
              'system_init.startsensorservice': '1',
              # This image targets gaming plus WebView/Chrome and Google account
              # sign-in. Telephony, camera, bluetooth and consumer IR are not
              # present as hardware, so the framework is told so up front: each
              # of these stops a framework service from initialising a subsystem
              # that can only fail.
              'ro.radio.noril': 'yes', 'hw.nophone': 'true',
              'ro.telephony.sim_slots.count': '0',
              # Hints only; framework support for these properties is unverified.
              'ro.telephony.default_network': '0',
              'config.disable_consumerir': 'true',
              # Nothing on this VM can allocate the codec2 Ion memory that the
              # software codecs ask for, and the framework dies when a codec
              # thread asks for it. Measured on run 47686693691: system_server
              # took a SIGSEGV (fault addr 0x0) in a thread named
              # 'NDK MediaCodec_', in
              # C2AllocatorIon::setUsageMapper ->
              # UseComponentStoreForIonAllocator -> fetchIonAllocator, reached
              # from CCodec::start(). Nothing in a bare boot needs a codec, so
              # Codec2 components are removed from the codec list instead of
              # being offered and failing:
              # `debug.stagefright.ccodec=0` is documented in
              # Codec2InfoBuilder::buildMediaCodecList as "No Codec 2.0
              # components are available", and it is read while the list is
              # built, before any component can be created.
              #
              # OMX is left in place on purpose. The same function's ladder
              # shows OMX entries are only removed when Codec2 is enabled, so
              # the VM falls back to the OMX software codecs -- which run in
              # mediaserver, not in system_server -- rather than losing media
              # playback. The variant properties are also not set: they are
              # only consulted for files under /vendor/etc (see
              # MediaCodecsXmlParser::getDefaultXmlNames), so an empty value
              # such as `_empty` would name a file that does not exist.
              'debug.stagefright.ccodec': '0',
              # PackageManagerService enforces privileged permissions at boot.
              # In enforce mode a `priv-app` whose permission it cannot grant --
              # or a permission XML this debloat removed while a remaining APK
              # still asked for the feature -- aborts system_server with
              # `System.exit()`, and the whole framework restarts forever.
              # `log` keeps the exact same audit trail in logcat and lets the
              # boot continue, which is what a disposable experiment wants.
              'ro.control_privapp_permissions': 'log'}
# No lock screen, keyguard, PIN/pattern or biometric prompt: this is a single
# user, never-locked gaming guest, and the point of the boot is to reach
# Launcher3. LockSettingsService reads ro.lockscreen.disable.default and the
# SystemUI/OEM settings path reads lockscreen.disabled, so both are set; the
# remaining properties remove the prompts that would otherwise sit in front of
# the first Home screen (setup wizard, SIM/RIL gating, encryption gate).
# Requests only; Android or the driver may ignore unsupported properties.
# Never infer the pipeline, blur use, or watchdog health from these values.
LIGHTWEIGHT_HWUI_PROPERTIES = {
    'ro.surface_flinger.supports_background_blur': '0',
    'debug.sf.disable_blurs': '1',
    'persist.sys.sf.disable_blurs': '1',
    'ro.launcher.blur.appLaunch': '0',
    'ro.hwui.drop_shadow_cache_size': '0',
    'ro.sf.blurs_are_expensive': '1',
    'debug.hwui.renderer': 'opengl',
    'renderthread.skia.reduceopstasksplitting': 'true',
    'debug.hwui.use_buffer_age': 'false',
}


KEYGUARD_PROPERTIES = {
    # LockSettingsService: `disableLockScreen` is the whole screen lock.
    'ro.lockscreen.disable.default': 'true',
    # Settings.Secure-backed flag the framework and SystemUI both consult.
    'lockscreen.disabled': '1',
    'sys.lockscreen.disabled': '1',
    # KeyguardManager.isKeyguardSecure() and the SIM/PIN path: with no radio
    # there is no SIM to unlock, so the gate must not wait for one.
    'keyguard.no_require_sim': 'true',
    'ro.radio.noradio': '1',
    'ro.carrier': 'wifi-only',
    'ro.com.android.dataroaming': 'false',
    # The setup wizard would otherwise run before Home; DISABLED is the AOSP
    # value that skips it entirely (EMULATOR also works but leaves the wizard
    # installed and occasionally re-armed).
    'ro.setupwizard.mode': 'DISABLED',
    # Disposable unencrypted data only. These values are requests, not proof
    # of encryption state, unlock, or a way to decrypt an encrypted volume.
    'ro.crypto.state': 'unencrypted',
    'ro.crypto.type': 'none',
    'vold.has_adoptable': '0',
    # Let the screen come up already awake: no power key exists to wake it, and
    # a dozing display is rendered as a blank frame.
    'ro.boot.wakeup_keys_only': 'false',
    'persist.sys.disable_rescue': 'true',
}
PROPERTIES.update(KEYGUARD_PROPERTIES)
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
    b'    override\n    class hal animation\n    user root\n    group graphics drmrpc readproc\n'
    b'    onrestart restart surfaceflinger\n'
    b'    writepid /dev/cpuset/system-background/tasks\n')
SERVICE = re.compile(rb'^service\s+vendor\.hwcomposer-2-1\s.*$', re.M)
UEVENTD = b'''# Experimental VM device permissions; not a production SELinux policy.\n/dev/graphics/* 0660 system graphics\n/dev/dri/* 0660 system graphics\n/dev/dri/card0 0666 system graphics\n/dev/dri/renderD128 0666 system graphics\n/dev/ashmem 0666 root root\n/dev/binder 0666 root root\n/dev/hwbinder 0666 root root\n/dev/vndbinder 0666 root root\n# Disposable diagnostics only: grants every app access to raw input.\n/dev/input/* 0666 system input\n'''
def requested_software_vsync(properties_map):
    """Request a disposable property experiment, not proof of software VSYNC."""
    values = dict(properties_map)
    values['debug.sf.no_hw_vsync'] = '1'
    return values


def requested_gralloc_render_node(properties_map):
    """Pin the allocator and every mapper to the render node (platform default).

    The exact ELF contains this property name and node path. The primary node
    grants DRM master to its first opener with no SET_MASTER call, so a gralloc
    pinned to card0 wins master under the display stack (boot DY29:
    SurfaceFlinger's own mapper held master, the composer's lazy DRM init
    failed EBUSY forever, zero SET_SCANOUT). Allocation belongs on the render
    node; the composer is the only process that needs the primary node.
    """
    values = dict(properties_map)
    values['gralloc.gbm.device'] = '/dev/dri/renderD128'
    return values


def requested_gralloc_primary_node(properties_map):
    """Request primary-node gralloc for a disposable ordering experiment."""
    values = dict(properties_map)
    values['gralloc.gbm.device'] = '/dev/dri/card0'
    return values


GRALLOC_WAIT_SH = b'''#!/system/bin/sh
# The allocator must not win the DRM master race: whoever claims master first
# owns the display, and the allocator holding master means a black scanout
# (clients table, boot 50469950939). The composer is the only process that
# needs master, so this wrapper starts the allocator only after the composer
# verifiably holds it. The check reads the debugfs clients table, which names
# the command and its master flag directly. A card fd alone is only an
# ordering observation, not a master proof, so the fd marker is accepted only
# after a grace period, and on timeout the allocator starts anyway: a gralloc
# without master can still allocate (dumb buffers need no master), while a
# missing gralloc stops the whole boot.
count=0
# The clients table is the only master proof, but debugfs is not mounted
# this early (boot 50476804713: the check silently failed, the wrapper fell
# to its timeout, and the allocator won the master race again 155 s before
# the composer's claim). Mount it here, inside the wrapper, before gating.
if [ ! -r /sys/kernel/debug/dri/0/clients ]; then
    mkdir -p /sys/kernel/debug
    mount -t debugfs debugfs /sys/kernel/debug 2>/dev/null
fi
# The composer reaches its KMS claim ~150-300 s into a slow first boot, so a
# short budget would release the allocator into the same race the wrapper
# exists to prevent.
while [ "$count" -lt 600 ]; do
    if [ -r /sys/kernel/debug/dri/0/clients ]; then
        composer_pid=$(pidof android.hardware.graphics.composer@2.1-service 2>/dev/null | cut -d' ' -f1)
        if [ -n "$composer_pid" ] && tail -n +2 /sys/kernel/debug/dri/0/clients 2>/dev/null | awk -v pid="$composer_pid" '$2 == pid && $5 == "y" {found=1} END {exit !found}'; then
            echo "NEXUS_GRALLOC_WAIT_COMPOSER_MASTER pid=$composer_pid wait=$count uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/local/tmp/nexus-primary-order.log
            echo "NEXUS_GRALLOC_WAIT_COMPOSER_MASTER pid=$composer_pid wait=$count" >> /data/nexus-gralloc-wait.log 2>/dev/null
            exec /vendor/bin/hw/android.hardware.graphics.allocator@2.0-service
        fi
    elif [ -f /data/local/tmp/nexus-composer-card-ready ]; then
        sleep 5
        echo "NEXUS_GRALLOC_WAIT_FD_MARKER grace uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/local/tmp/nexus-primary-order.log
        echo "NEXUS_GRALLOC_WAIT_FD_MARKER grace" >> /data/nexus-gralloc-wait.log 2>/dev/null
        exec /vendor/bin/hw/android.hardware.graphics.allocator@2.0-service
    fi
    sleep 1
    count=$((count + 1))
done
echo "NEXUS_GRALLOC_WAIT_TIMEOUT uptime=$(cut -d' ' -f1 /proc/uptime) starting-anyway" >> /data/local/tmp/nexus-primary-order.log
echo "NEXUS_GRALLOC_WAIT_TIMEOUT starting-anyway" >> /data/nexus-gralloc-wait.log 2>/dev/null
exec /vendor/bin/hw/android.hardware.graphics.allocator@2.0-service
'''


def wrap_allocator_for_primary(data):
    """Replace only the exact allocator executable; fail closed on drift."""
    pattern = re.compile(rb'(?m)^service[ \t]+vendor[.]gralloc-2-0[ \t]+/vendor/bin/hw/android[.]hardware[.]graphics[.]allocator@2[.]0-service[ \t]*$')
    result, count = pattern.subn(b'service vendor.gralloc-2-0 /vendor/bin/nexus-gralloc-wait.sh', data)
    if count != 1:
        raise ValueError('expected exactly one pinned allocator service command')
    return result


def inject_allocator_guard(data):
    """Add an opt-in preload to the exact allocator service only."""
    pattern = re.compile(rb'(?m)^service[ \t]+vendor[.]gralloc-2-0[ \t]+/vendor/bin/hw/android[.]hardware[.]graphics[.]allocator@2[.]0-service[ \t]*$')
    match = list(pattern.finditer(data))
    if len(match) != 1:
        raise ValueError('expected exactly one pinned allocator service command')
    start = match[0].end()
    end_match = re.search(rb'(?m)^(?:service|on)[ \t]', data[start:])
    block_end = start + end_match.start() if end_match else len(data)
    if b'LD_PRELOAD' in data[start:block_end]:
        raise ValueError('allocator already has a preload setting')
    # v4 guard: windowed mode for the allocator — master is never idled
    # (dropped at open, claims released instantly) and each primary-node
    # dumb-buffer create is bracketed with a transient acquire/drop so the
    # composer's bounded retry always finds a free device.
    return data[:start] + b'\n    setenv LD_PRELOAD /vendor/lib64/libnexus_gralloc_guard.so\n    setenv NEXUS_GUARD_MODE windowed\n    setenv MALLOC_CONF retain:true,dirty_decay_ms:-1,muzzy_decay_ms:-1' + data[start:]


def requested_rendering_experiment(properties_map, ueventd):
    """Apply the requested insecure settings only to a disposable diagnostic image.

    Property support, effective permissions and rendering are runtime questions;
    this configuration is not a production security policy or a verified fix.
    """
    values = dict(properties_map)
    values.update({'debug.sf.hw': '0', 'persist.sys.setupwizard': 'DISABLED'})
    ueventd = ueventd.replace(b'/dev/dri/* 0660 system graphics',
                             b'/dev/dri/* 0666 root graphics')
    ueventd = ueventd.replace(b'/dev/dri/card0 0666 system graphics',
                             b'/dev/dri/card0 0666 root graphics')
    ueventd = ueventd.replace(b'/dev/dri/renderD128 0666 system graphics',
                             b'/dev/dri/renderD128 0666 root graphics\n'
                             b'/dev/dri/controlD64 0666 root graphics\n'
                             b'/dev/ion 0666 system system')
    return values, ueventd


DIAG_RC = b'''# Bounded diagnostic logcat collection on a disposable guest.\nservice nexus-graphics-diag /system/bin/sh /vendor/bin/nexus-graphics-diag.sh\n    class late_start\n    user root\n    group root system log graphics input\n    disabled\n    oneshot\n\non post-fs-data\n    start nexus-graphics-diag\n'''
# This service is started directly by init's boot-complete property trigger,
# independently of the slower periodic collector. It is a diagnostic Home
# request, not evidence that an activity drew, accepted input, or was unlocked.
HOME_DIAG_RC = b'''service nexus-boot-marker /system/bin/sh /vendor/bin/nexus-boot-marker.sh
    class late_start
    user root
    disabled
    oneshot

service nexus-home-trigger /system/bin/sh /vendor/bin/nexus-home-trigger.sh
    class late_start
    user root
    group root system log graphics input
    disabled
    oneshot

on property:sys.boot_completed=1
    start nexus-boot-marker
    start nexus-home-trigger
'''
# Each device write is bounded inside an asynchronous oneshot service; init's
# property action itself never waits for the serial device or a shell command.
BOOT_MARKER_SH = b'''#!/system/bin/sh
 timeout 2 /system/bin/sh -c 'echo "<6>[NEXUS_BOOT_COMPLETED]" > /dev/kmsg'
 timeout 2 /system/bin/sh -c 'echo "[NEXUS_BOOT_COMPLETED]" > /dev/ttyS0'
'''
WAKE_DIAG_RC = b'''service nexus-wake-request /system/bin/sh /vendor/bin/nexus-wake-request.sh
    class late_start
    user root
    disabled
    oneshot

on property:sys.boot_completed=1
    start nexus-wake-request
'''
WAKE_DIAG_SH = b'''#!/system/bin/sh
# This shell-injected request never counts as virtio or dispatcher proof.
exec >/data/nexus-wake-request.log 2>&1
echo "NEXUS_WAKE_REQUEST_BEGIN boot=$(getprop sys.boot_completed) epoch=$(date +%s) uptime=$(cut -d' ' -f1 /proc/uptime) system_server=$(pidof system_server)"
# Disposable post-boot intervention; shell events are not live virtio evidence.
case " $(cat /proc/cmdline) " in
  *" nexus.focus_draw_diagnostic=1 "*)
    echo NEXUS_POSTBOOT_DISMISS_BEGIN
    timeout 15 wm dismiss-keyguard 2>&1
    echo "NEXUS_POSTBOOT_DISMISS_RC $?"
    timeout 20 am start --user 0 -n com.android.launcher3/com.android.launcher3.uioverrides.QuickstepLauncher 2>&1
    echo "NEXUS_POSTBOOT_LAUNCH_RC $?"
    echo NEXUS_POSTBOOT_FOCUS_BEGIN
    timeout 15 dumpsys window windows 2>&1
    echo "NEXUS_POSTBOOT_FOCUS_RC $?"
    echo NEXUS_POSTBOOT_FOCUS_END
    ;;
esac
# Read-only diagnostics: no shell input injection or signal to the guest.
for service in display power; do
    echo "NEXUS_WAKE_SERVICE_BEGIN $service"
    timeout 12 dumpsys "$service" 2>&1
    echo "NEXUS_WAKE_SERVICE_END $service rc=$?"
done
'''
SAMPLER_SH = b'''#!/system/bin/sh
# Task and CPU sampler, started by init at early-init (PID 1 start plus one
# property trigger), not from post-fs-data and not after the boot-ID check. The
# freeze lands near 50 s of guest uptime, so samples taken after the first
# collectors are the least useful ones. Armed only by nexus.task_sampler=1 from
# the harness. Inside the sampling loop it forks nothing: /proc is read with
# redirections, globs, read, case and arithmetic, and it writes no console line.
# Its only forks are at setup: one ticker subshell writes a line to a FIFO every
# 2 s and the loop blocks on that FIFO. The earlier fallback busy-waited on
# /proc/uptime when the shell had no read -t; that spin took a vCPU itself and
# counted as load, so it is gone. If the delay binary is missing the sampler
# runs without delay and says so. Output goes to a devtmpfs buffer until /data
# is mounted, then the buffer is copied to /data and stdout is redirected there.
# Lines: SELF (this sampler's stat), C (per-CPU /proc/stat counters and
# procs_running, every sample), I (LOC row), S (softirq rows, every sample),
# P1 (PID 1 state, wchan, and the full /proc/1/syscall line: syscall number,
# then arg0 to arg5, sp and pc; every sample), P1W (PID 1 voluntary and
# nonvoluntary context switches, schedstat, and mount table size; every
# sample), EPFD (which PID 1 fds are epoll
# instances; full snapshots), E (each epoll instance's tfd lines from
# /proc/1/fdinfo: fd, events mask, data, pos, ino, sdev; every sample), F (start
# of a full snapshot, every 20 samples), FDI (other PID 1 fdinfo lines; full
# snapshots), NETU and NETL (unix and netlink socket tables; first sample only,
# to name inodes), T (task: uptime pid tid state utime stime processor wchan
# comm; full snapshots list every task, other scans list R and D tasks), Y
# (first token of each R task's syscall; -1 means not in a syscall). A task scan
# runs on full snapshots, whenever two or more tasks are runnable, and on every
# fourth sample otherwise.
buf=/dev/nexus-task-sampler.buf
migrated=0
exec >"$buf" 2>&1
data_mounted() {
  while read -r _dev mount_point _rest; do
    if [ "$mount_point" = /data ]; then return 0; fi
  done < /proc/mounts
  return 1
}
migrate_to_data() {
  exec 8<"$buf"
  exec >>/data/nexus-task-sampler.log 2>&1
  while read -r line <&8; do echo "$line"; done
  exec 8<&-
  migrated=1
}
read -r cmdline < /proc/cmdline
case "$cmdline" in
  *nexus.task_sampler=1*) ;;
  *) echo "NEXUS_TASK_SAMPLER_SKIPPED flag_absent"; exit 0;;
esac
read -r u junk < /proc/uptime
echo "NEXUS_TASK_SAMPLER_BEGIN uptime=$u"
read -r self < /proc/self/stat
echo "SELF $self"
fifo=/dev/nexus-task-sampler.fifo
rm -f "$fifo"
mkfifo "$fifo"
exec 9<>"$fifo"
sleeper=/system/bin/sleep
if [ -x "$sleeper" ]; then
  mode=ticker
  ( while :; do echo t; "$sleeper" 2; done ) >&9 2>/dev/null &
else
  mode=none
fi
echo "NEXUS_TASK_SAMPLER_DELAY mode=$mode"
# One fork at setup, before the loop: name each fd of PID 1 (init's epoll fds are
# created at its start, before this sampler arms). The loop itself forks nothing.
if [ -x /system/bin/ls ]; then
  /system/bin/ls -l /proc/1/fd 2>/dev/null | while read -r line; do
    case "$line" in
      l*" -> "*) pre=${line%" -> "*}; fdn=${pre##* }; target=${line#*" -> "}; echo "FDMAP $u fd=$fdn target=$target";;
    esac
  done
else
  echo "FDMAP $u unavailable no_ls"
fi
n=0
epfds=
while [ "$n" -lt 2000 ]; do
  n=$((n + 1))
  if [ "$migrated" = 0 ] && data_mounted; then migrate_to_data; fi
  read -r u junk < /proc/uptime
  full=0
  if [ $((n % 20)) -eq 1 ]; then full=1; fi
  procs=0
  while read -r l; do
    case "$l" in
      cpu[0-9]*) echo "C $u $l";;
      procs_running*) procs=${l#procs_running };;
    esac
  done < /proc/stat
  while read -r l; do
    case "$l" in *LOC:*) echo "I $u $l";; esac
  done < /proc/interrupts
  while read -r l; do
    echo "S $u $l"
  done < /proc/softirqs
  if read -r p1stat 2>/dev/null < /proc/1/stat; then
    p1rest=${p1stat##*") "}
    set -f
    set -- $p1rest
    set +f
    p1state=$1
  else
    p1state=-
  fi
  read -r p1wchan 2>/dev/null < /proc/1/wchan || p1wchan=-
  read -r p1sc 2>/dev/null < /proc/1/syscall || p1sc=-
  echo "P1 $u state=$p1state wchan=${p1wchan:--} sc=$p1sc"
  # Wake accounting for PID 1, fork-free. Voluntary switches rise once per
  # sleep-and-wake; flat switches with rising runtime mean a spin. schedstat is
  # runtime_ns wait_ns timeslices for the main thread. mcount and mbytes are a
  # size proxy for /proc/1/mounts churn: a change means the mount table moved,
  # which is what wakes the MountHandler fd (PRI).
  vcs=-
  nvcs=-
  while read -r l; do
    case "$l" in
      voluntary_ctxt_switches*) vcs=${l##*[[:space:]]};;
      nonvoluntary_ctxt_switches*) nvcs=${l##*[[:space:]]};;
    esac
  done < /proc/1/status
  read -r p1sched 2>/dev/null < /proc/1/schedstat || p1sched=-
  mcount=0
  mbytes=0
  while read -r l; do
    mcount=$((mcount + 1))
    mbytes=$((mbytes + ${#l}))
  done < /proc/1/mounts
  echo "P1W $u vcs=$vcs nvcs=$nvcs sched=$p1sched mcount=$mcount mbytes=$mbytes"
  if [ "$full" = 1 ]; then echo "F $u"; fi
  if [ "$full" = 1 ] || [ -z "$epfds" ]; then
    epfds=
    for fi in /proc/1/fdinfo/[0-9]*; do
      [ -r "$fi" ] || continue
      fd=${fi##*/}
      is_ep=0
      while read -r l; do
        case "$l" in tfd:*) is_ep=1;; esac
      done < "$fi"
      if [ "$is_ep" = 1 ]; then epfds="$epfds $fd"; fi
    done
    echo "EPFD $u fds=${epfds# }"
  fi
  if [ "$full" = 1 ]; then
    for fi in /proc/1/fdinfo/[0-9]*; do
      [ -r "$fi" ] || continue
      fd=${fi##*/}
      while read -r l; do
        case "$l" in tfd:*) ;; *) echo "FDI $u fd=$fd $l";; esac
      done < "$fi"
    done
  fi
  if [ "$n" = 1 ]; then
    while read -r l; do echo "NETU $u $l"; done < /proc/net/unix
    while read -r l; do echo "NETL $u $l"; done < /proc/net/netlink
  fi
  for e in $epfds; do
    while read -r l; do
      case "$l" in tfd:*) echo "E $u fd=$e $l";; esac
    done < /proc/1/fdinfo/$e
  done
  scan=0
  if [ "$full" = 1 ] || [ "$procs" -ge 2 ] || [ $((n % 4)) -eq 0 ]; then scan=1; fi
  if [ "$scan" = 1 ]; then
    for s in /proc/[0-9]*/task/[0-9]*/stat; do
      read -r st 2>/dev/null < "$s" || continue
      rest=${st##*") "}
      comm=${st#*"("}
      comm=${comm%") "*}
      set -f
      set -- $rest
      set +f
      state=$1
      ut=${12}
      stt=${13}
      cpu=${37}
      if [ "$full" = 1 ] || [ "$state" = R ] || [ "$state" = D ]; then
        p=${s#/proc/}
        p=${p%%/*}
        t=${s%/stat}
        t=${t##*/}
        w=-
        if [ "$state" = R ] || [ "$state" = D ]; then
          read -r w 2>/dev/null < "${s%/stat}/wchan" || w=-
        fi
        w=${w:--}
        echo "T $u $p $t $state $ut $stt $cpu $w $comm"
        if [ "$state" = R ]; then
          sc=-
          read -r sc 2>/dev/null < "${s%/stat}/syscall" || sc=-
          sc=${sc%% *}
          echo "Y $u $p $t $sc $comm"
        fi
      fi
    done
  fi
  if [ "$mode" = ticker ]; then read -r junk <&9; fi
done
read -r v junk < /proc/uptime
echo "NEXUS_TASK_SAMPLER_END n=$n uptime=$v mode=$mode"
'''
SAMPLER_RC = b'''service nexus-task-sampler /system/bin/sh /vendor/bin/nexus-task-sampler.sh
    class late_start
    user root
    group root system log graphics input
    disabled
    oneshot

on early-init
    start nexus-task-sampler
'''
HOME_DIAG_SH = b'''#!/system/bin/sh
exec >/data/nexus-home-trigger.log 2>&1
echo "NEXUS_HOME_TRIGGER_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime) boot=$(getprop sys.boot_completed) system_server=$(pidof system_server)"
# Bounded post-boot requests run asynchronously; their return codes do not
# prove user unlock, a drawn launcher, or delivery through virtio-input.
# Shell requests are never input proof.
    (
      boot_id=$(cat /proc/sys/kernel/random/boot_id)
      echo "NEXUS_EARLY_HOME_BEGIN boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime) boot=$(getprop sys.boot_completed)"
      am_out=$(timeout 20 am start --user 0 -a android.intent.action.MAIN -c android.intent.category.HOME 2>&1)
      home_rc=$?
      echo "NEXUS_EARLY_HOME_RC $home_rc"
      # Diagnostic: the am output and the resumed activity reach the host only through kmsg.
      echo "<6>NEXUS_EARLY_HOME_AM rc=$home_rc out=$(echo $am_out | tr '\n' ' ' | cut -c1-300)" >> /data/nexus-collector-kmsg.log
      sleep 15
      resumed=$(dumpsys activity activities 2>/dev/null | grep -m1 'mResumedActivity')
      echo "<6>NEXUS_EARLY_HOME_RESUMED $(echo $resumed | cut -c1-240)" >> /data/nexus-collector-kmsg.log
      echo "<6>NEXUS_EARLY_HOME_REQUESTS_DONE boot_id=$boot_id home_rc=$home_rc" > /dev/kmsg
    ) > /data/nexus-early-home.log 2>&1 &
# A separate bounded worker requests Home after an observed unlock. The request
# is not evidence that a window drew or that an input event was delivered.
(
  boot_id=$(cat /proc/sys/kernel/random/boot_id)
  echo "NEXUS_POST_UNLOCK_HOME_BEGIN boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime)"
  count=0
  while [ "$count" -lt 120 ]; do
    users=$(timeout 8 dumpsys activity users 2>&1); rc=$?
    if [ "$rc" = 0 ] && printf '%s\n' "$users" | grep -qE 'User #0: state=RUNNING_UNLOCKED'; then
      echo "NEXUS_POST_UNLOCK_HOME_REQUEST_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
      timeout 15 am start --user 0 -a android.intent.action.MAIN -c android.intent.category.HOME 2>&1
      echo "NEXUS_POST_UNLOCK_HOME_REQUEST_END rc=$? uptime=$(cut -d' ' -f1 /proc/uptime)"
      for setting in window_animation_scale transition_animation_scale animator_duration_scale; do
        value=$(timeout 8 settings get global "$setting" 2>&1); setting_rc=$?
        echo "NEXUS_POST_UNLOCK_SETTING name=$setting rc=$setting_rc value=$value"
      done
      for property in persist.sys.animation_scale persist.sys.window_animation_scale persist.sys.transition_animation_scale persist.sys.animator_duration_scale ro.lockscreen.disable.default lockscreen.disabled ro.crypto.state ro.crypto.type qemu.hw.mainkeys; do
        echo "NEXUS_POST_UNLOCK_PROPERTY name=$property value=$(getprop "$property")"
      done
      echo "NEXUS_POST_UNLOCK_DATA_MOUNT $(grep ' /data ' /proc/mounts)"
      echo "NEXUS_BOOTANIM_POSTBOOT_SAMPLE boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime) service=$(getprop init.svc.bootanim) pid=$(pidof bootanimation)"
      timeout 8 logcat -b all -d -v brief -t 4000 2>&1 | grep -iE 'bootanim|bootanimation' | tail -30
      echo NEXUS_POST_UNLOCK_KEYGUARD_BEGIN
      timeout 8 dumpsys window policy 2>&1 | grep -iE 'mShowingLockscreen|mShowingDream|mOccluded|keyguard' | head -40
      echo NEXUS_POST_UNLOCK_KEYGUARD_END
      sleep 8
      for service in 'activity activities' 'window windows' SurfaceFlinger; do
        echo "NEXUS_POST_UNLOCK_HOME_DUMP_BEGIN $service"
        timeout 15 dumpsys $service 2>&1
        echo "NEXUS_POST_UNLOCK_HOME_DUMP_END $service rc=$?"
      done
      break
    fi
    echo "NEXUS_POST_UNLOCK_HOME_CHECK count=$count rc=$rc uptime=$(cut -d' ' -f1 /proc/uptime)"
    sleep 5
    count=$((count + 1))
  done
  echo "NEXUS_POST_UNLOCK_HOME_END count=$count uptime=$(cut -d' ' -f1 /proc/uptime)"
) > /data/nexus-post-unlock-home.log 2>&1 &
post_unlock_worker=$!
# Additional focus interventions are still diagnostic-only.
case " $(cat /proc/cmdline) " in
  *" nexus.focus_draw_diagnostic=1 "*)
    (
      echo "NEXUS_FOCUS_DRAW_BEGIN boot_id=$(cat /proc/sys/kernel/random/boot_id) uptime=$(cut -d' ' -f1 /proc/uptime) system_server=$(pidof system_server)"
      for property in ro.zygote.disable_gl_preload ro.surface_flinger.default_composition_pixel_format dalvik.vm.usejit dalvik.vm.dex2oat-filter dalvik.vm.image-dex2oat-filter dalvik.vm.dex2oat-minidebuginfo pm.dexopt.first-boot ro.lockscreen.disable.default lockscreen.disabled sys.lockscreen.disabled ro.radio.noradio ro.carrier keyguard.no_require_sim debug.hwui.renderer ro.hardware.egl ro.opengles.version ro.config.low_ram dalvik.vm.heapsize ro.surface_flinger.supports_background_blur debug.sf.disable_blurs persist.sys.sf.disable_blurs ro.launcher.blur.appLaunch ro.hwui.drop_shadow_cache_size ro.sf.blurs_are_expensive renderthread.skia.reduceopstasksplitting debug.hwui.use_buffer_age; do
        echo "NEXUS_FOCUS_PROPERTY $property=$(getprop "$property")"
      done
      for phase in before after; do
        if [ "$phase" = after ]; then
          # Opt-in settings intervention; success of a write does not prove
          # WindowManager consumed it or that any surface was shown.
          case " $(cat /proc/cmdline) " in
            *" nexus.no_animation_diagnostic=1 "*)
              for setting in window_animation_scale transition_animation_scale animator_duration_scale; do
                echo "NEXUS_ANIMATION_BEGIN setting=$setting uptime=$(cut -d' ' -f1 /proc/uptime)"
                echo NEXUS_ANIMATION_BEFORE
                timeout 12 settings get global "$setting" 2>&1
                echo "NEXUS_ANIMATION_BEFORE_RC $?"
                timeout 12 settings put global "$setting" 0.0 2>&1
                echo "NEXUS_ANIMATION_PUT_RC $?"
                echo NEXUS_ANIMATION_AFTER
                timeout 12 settings get global "$setting" 2>&1
                echo "NEXUS_ANIMATION_AFTER_RC $?"
                echo "NEXUS_ANIMATION_END setting=$setting uptime=$(cut -d' ' -f1 /proc/uptime)"
              done
              ;;
          esac
          echo "NEXUS_FOCUS_COMMAND_BEGIN bootanim_exit"
          setprop service.bootanim.exit 1
          echo "NEXUS_FOCUS_COMMAND_END bootanim_exit rc=$?"
          echo "NEXUS_FOCUS_COMMAND_BEGIN dismiss_keyguard"
          timeout 15 wm dismiss-keyguard 2>&1
          echo "NEXUS_FOCUS_COMMAND_END dismiss_keyguard rc=$?"
          # This explicit setting request runs only on disposable focus probes;
          # a successful write/readback does not establish keyguard behavior.
          echo NEXUS_LOCKSCREEN_SETTING_BEGIN
          timeout 12 settings --user 0 put secure lockscreen.disabled 1 2>&1
          echo "NEXUS_LOCKSCREEN_PUT_RC $?"
          timeout 12 settings --user 0 get secure lockscreen.disabled 2>&1
          echo "NEXUS_LOCKSCREEN_GET_RC $?"
          echo NEXUS_LOCKSCREEN_SETTING_END
          # Disposable opt-in diagnostic only: record actual settings and, only
          # for an explicit zero, request the user's provisioning correction.
          for entry in global:device_provisioned secure:user_setup_complete; do
            scope=${entry%%:*}; setting=${entry#*:}
            value=$(timeout 12 settings --user 0 get "$scope" "$setting" 2>&1); rc=$?
            echo "NEXUS_PROVISION_BEFORE $entry rc=$rc value=$value"
            if [ "$rc" = 0 ] && [ "$value" = 0 ]; then
              timeout 12 settings --user 0 put "$scope" "$setting" 1 2>&1
              echo "NEXUS_PROVISION_PUT $entry rc=$?"
              value=$(timeout 12 settings --user 0 get "$scope" "$setting" 2>&1); rc=$?
              echo "NEXUS_PROVISION_AFTER $entry rc=$rc value=$value"
            fi
          done
          echo "NEXUS_FOCUS_COMMAND_BEGIN explicit_launcher"
          timeout 20 am start --user 0 -n com.android.launcher3/com.android.launcher3.uioverrides.QuickstepLauncher 2>&1
          echo "NEXUS_FOCUS_COMMAND_END explicit_launcher rc=$?"
          # Capture main/system and crash buffers separately; -b crash alone
          # would omit ActivityManager process lifecycle events.
          (
            echo "NEXUS_LAUNCH_TRACE_BEGIN boot_id=$(cat /proc/sys/kernel/random/boot_id) uptime=$(cut -d' ' -f1 /proc/uptime) system_server=$(pidof system_server)"
            for buffer in main system crash; do
              echo "NEXUS_LAUNCH_LOG_BEGIN buffer=$buffer"
              timeout 15 logcat -b "$buffer" -d -v threadtime -t 5000 -s ActivityManager:V ActivityTaskManager:V AndroidRuntime:V Launcher:V QuickstepLauncher:V Zygote:V PackageManager:V 2>&1
              echo "NEXUS_LAUNCH_LOG_END buffer=$buffer rc=$?"
            done
            echo NEXUS_LAUNCH_TRACE_END
          ) > /data/nexus-launch-lifecycle.log 2>&1 &
          sleep 20
        fi
        echo "NEXUS_FOCUS_PHASE $phase uptime=$(cut -d' ' -f1 /proc/uptime) system_server=$(pidof system_server) bootanim_state=$(getprop init.svc.bootanim) bootanim_exit=$(getprop service.bootanim.exit)"
        ps -A -o PID,NAME,ARGS 2>&1 | grep -iE 'PID|bootanim|launcher|systemui'
        for service in 'window windows' 'window visible-apps' activity; do
          echo "NEXUS_DUMPSYS_BEGIN $service phase=$phase"
          timeout 15 dumpsys $service 2>&1
          echo "NEXUS_DUMPSYS_END $service rc=$? phase=$phase"
        done
        echo "NEXUS_SF_DUMP_BEGIN phase=$phase"
        timeout 20 dumpsys SurfaceFlinger 2>&1
        echo "NEXUS_SF_DUMP_END rc=$? phase=$phase"
        echo "NEXUS_FOCUS_LOG_BEGIN phase=$phase"
        timeout 15 logcat -d -v threadtime -t 5000 -s RenderEngine:V EGL-SW:V hwcomposer-drm:V hwcomposer.drm:V hwc-drm-device:V hwc-drm-two:V hwc-drm-compositor:V OpenGLRenderer:V ViewRootImpl:V SurfaceFlinger:V ActivityTaskManager:V AndroidRuntime:V Launcher:V QuickstepLauncher:V HardwareRenderer:V RenderThread:V HWUI:V 2>&1
        echo "NEXUS_FOCUS_LOG_END rc=$? phase=$phase"
      done
      echo "NEXUS_FOCUS_DRAW_END uptime=$(cut -d' ' -f1 /proc/uptime)"
    ) > /data/nexus-focus-draw.log 2>&1 &
    # One non-certifying Home request only after an observed unlocked user.
    # Never unlock the user or count this shell command as input evidence.
    (
      echo "NEXUS_UNLOCK_HOME_BEGIN boot_id=$(cat /proc/sys/kernel/random/boot_id) uptime=$(cut -d' ' -f1 /proc/uptime)"
      count=0
      while [ "$count" -lt 20 ]; do
        users=$(timeout 8 dumpsys activity users 2>&1); rc=$?
        unlocked=false
        if [ "$rc" = 0 ] && printf '%s\n' "$users" | grep -qE 'User #0: state=RUNNING_UNLOCKED'; then unlocked=true; fi
        echo "NEXUS_UNLOCK_HOME_CHECK uptime=$(cut -d' ' -f1 /proc/uptime) rc=$rc value=$unlocked system_server=$(pidof system_server)"
        if [ "$rc" = 0 ] && [ "$unlocked" = true ]; then
          # Read-only verification of the offline seed, before requesting Home.
          for setting in window_animation_scale transition_animation_scale animator_duration_scale; do
            value=$(timeout 12 settings get global "$setting" 2>&1); setting_rc=$?
            echo "NEXUS_UNLOCK_HOME_SETTING name=$setting rc=$setting_rc value=$value uptime=$(cut -d' ' -f1 /proc/uptime)"
          done
          echo NEXUS_UNLOCK_HOME_REQUEST_BEGIN
          timeout 15 am start --user 0 -a android.intent.action.MAIN -c android.intent.category.HOME 2>&1
          echo "NEXUS_UNLOCK_HOME_REQUEST_END rc=$? uptime=$(cut -d' ' -f1 /proc/uptime)"
          break
        fi
        sleep 30
        count=$((count + 1))
      done
      echo "NEXUS_UNLOCK_HOME_END count=$count uptime=$(cut -d' ' -f1 /proc/uptime)"
    ) > /data/nexus-unlock-home.log 2>&1 &
    ;;
esac
# Disposable experiment only: Android's debug transaction requests client
# composition; runtime dumps must establish whether this build honored it.
# It does not bypass any verification and must never certify a release.
case " $(cat /proc/cmdline) " in
  *" nexus.force_client_diagnostic=1 "*)
    (
      echo "NEXUS_FORCE_CLIENT_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
      timeout 10 service call SurfaceFlinger 1008 i32 1 2>&1
      echo "NEXUS_FORCE_CLIENT_CALL_RC $?"
      sleep 10
      echo NEXUS_FORCE_CLIENT_SF_BEGIN
      timeout 20 dumpsys SurfaceFlinger 2>&1
      echo "NEXUS_FORCE_CLIENT_SF_END rc=$?"
      # These screenshots observe SurfaceFlinger capture, not KMS scanout or
      # individual layer buffers. The diagnostic must remain non-certifying.
      for delay in 0 90; do
        [ "$delay" = 0 ] || sleep "$delay"
        echo "NEXUS_SF_CAPTURE_BEGIN delay=$delay uptime=$(cut -d' ' -f1 /proc/uptime)"
        timeout 25 screencap > "/data/nexus-sf-capture-$delay.raw" 2> "/data/nexus-sf-capture-$delay.err"
        capture_rc=$?
        echo "NEXUS_SF_CAPTURE_END delay=$delay rc=$capture_rc uptime=$(cut -d' ' -f1 /proc/uptime)"
        cat "/data/nexus-sf-capture-$delay.err"
      done
      echo NEXUS_RENDER_LOG_BEGIN
      timeout 15 logcat -d -v threadtime -t 4000 -s SurfaceFlinger:V RenderEngine:V SwiftShader:V gralloc.gbm:V hwcomposer.drm:V > /data/nexus-render-logcat.log 2>&1
      echo "NEXUS_RENDER_LOG_END rc=$?"
    ) > /data/nexus-force-client.log 2>&1 &
    ;;
esac
for p in ro.build.display.id ro.product.brand ro.custom.version ro.tether.denied net.tethering.noprovider config.disable_tethering tether_dun_required ro.hardware.hwcomposer ro.hardware.gralloc ro.hardware.egl ro.config.wallpaper debug.sf.enable_gl_backpressure debug.sf.latch_unsignaled debug.sf.nobootanimation ro.surface_flinger.has_HDR_display ro.surface_flinger.use_color_management ro.surface_flinger.primary_display_orientation service.bootanim.exit init.svc.bootanim; do
    echo "NEXUS_PROPERTY $p=$(getprop $p)"
done
# Observe optional on-disk defaults without a Binder call. Missing files do
# not prove wallpaper failure: Android can use a framework resource instead.
echo NEXUS_WALLPAPER_FILES_BEGIN
ls -lZ /system/etc/default_wallpaper.png /product/etc/default_wallpaper.png /system/framework/framework-res.apk 2>&1
echo NEXUS_WALLPAPER_FILES_END
# Raw evdev and Android dispatcher observations are independent: a shell
# `input` command would bypass virtio-input and is not used as proof.
(
    {
        echo "NEXUS_INPUT_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
        ls -lZ /dev/input /dev/input/event* 2>&1
        ls -lZ /system/usr/keylayout/Generic.kl /system/usr/idc/virtio_input.idc /vendor/usr/idc/virtio_input.idc /system/usr/idc/Nexus_Input.idc /vendor/usr/idc/Nexus_Input.idc 2>&1
        echo NEXUS_INPUT_DEVICES_BEGIN
        timeout 10 getevent -lp 2>&1
        echo "NEXUS_INPUT_DEVICES_END rc=$?"
        # init terminates a oneshot service's process group when its main
        # process exits. The parent waits for this collector below so retries
        # survive the Home request and the FallbackHome-to-launcher handoff.
        # Bound by guest uptime, not iteration count: dumpsys may time out.
        # Only visible error dialogs reject the gate; stale window records do
        # not. A focused application alone never substitutes for focus.
        gate_no_error_dialog() {
            ! grep -qE "name=.*(Application Not Responding|Application Error|Application Crash).*visible=true" "$1"
        }
        ready=0
        attempt=0
        # Diagnostic load experiment: repeated synchronous Binder dumps can
        # contend with SystemUI startup. Keep every verification predicate, but
        # leave more time between samples; causation remains unproven.
        poll_delay=10
        deadline=$(( $(cut -d. -f1 /proc/uptime) + 600 ))
        while [ "$(cut -d. -f1 /proc/uptime)" -lt "$deadline" ]; do
            attempt=$((attempt + 1))
            echo "NEXUS_LAUNCHER_GATE_SAMPLE attempt=$attempt uptime=$(cut -d' ' -f1 /proc/uptime)"
            timeout 8 dumpsys window windows > /data/nexus-launcher-window.tmp 2>&1
            win_rc=$?
            timeout 8 dumpsys input > /data/nexus-launcher-input.tmp 2>&1
            input_rc=$?
            dialog=unknown
            if [ "$input_rc" = 0 ]; then
                if gate_no_error_dialog /data/nexus-launcher-input.tmp; then dialog=absent; else dialog=visible; fi
            fi
            # Avoid repeatedly issuing binder dumps at the fast cadence after
            # a timeout. A successful pair restores the 10-second pause.
            if [ "$win_rc" = 124 ] || [ "$input_rc" = 124 ]; then poll_delay=20; else poll_delay=10; fi
            echo "NEXUS_LAUNCHER_GATE_RESULT attempt=$attempt window_rc=$win_rc input_rc=$input_rc error_dialog=$dialog next_sleep=$poll_delay"
            if [ "$win_rc" = 0 ] && [ "$input_rc" = 0 ] && [ "$dialog" = absent ] &&
               grep -qE 'mCurrentFocus=.*com[.]android[.]launcher3/.*QuickstepLauncher' /data/nexus-launcher-window.tmp &&
               awk '/^[[:space:]]*FocusedWindows:/ {section=1; next} section && /^  [^ ]/ {section=0} section && /displayId=0,.*com[.]android[.]launcher3\/.*QuickstepLauncher/ {found=1} END {exit !found}' /data/nexus-launcher-input.tmp; then
                # A Displayed log is framework evidence, not proof of pixels.
                timeout 3 logcat -d -v brief -t 3000 > /data/nexus-launcher-displayed.tmp 2>&1
                log_rc=$?
                echo "NEXUS_LAUNCHER_GATE_DISPLAY_LOG_RC $log_rc"
                if [ "$log_rc" = 0 ] && grep -qE 'Displayed com[.]android[.]launcher3/[.]uioverrides[.]QuickstepLauncher' /data/nexus-launcher-displayed.tmp; then
                    echo NEXUS_INPUT_EVENTS_BEGIN
                    ( timeout 75 getevent -lt 2>&1; echo "NEXUS_INPUT_EVENTS_END rc=$?" ) &
                    input_reader=$!
                    sleep 2
                    # The host injects through virtio only after this signal.
                    timeout 8 dumpsys window windows > /data/nexus-launcher-focus-recheck.tmp 2>&1
                    recheck_win_rc=$?
                    timeout 8 dumpsys input > /data/nexus-launcher-input-recheck.tmp 2>&1
                    recheck_input_rc=$?
                    echo "NEXUS_LAUNCHER_GATE_RECHECK window_rc=$recheck_win_rc input_rc=$recheck_input_rc"
                    if [ "$recheck_win_rc" = 0 ] && [ "$recheck_input_rc" = 0 ] &&
                       kill -0 "$input_reader" 2>/dev/null &&
                       gate_no_error_dialog /data/nexus-launcher-input-recheck.tmp &&
                       awk '/^[[:space:]]*FocusedWindows:/ {section=1; next} section && /^  [^ ]/ {section=0} section && /displayId=0,.*com[.]android[.]launcher3\/.*QuickstepLauncher/ {found=1} END {exit !found}' /data/nexus-launcher-input-recheck.tmp &&
                       grep -qE 'mCurrentFocus=.*com[.]android[.]launcher3/.*QuickstepLauncher' /data/nexus-launcher-focus-recheck.tmp; then
                        ready=1
                        echo '<6>NEXUS_LAUNCHER_INPUT_CAPTURE_READY' > /dev/kmsg
                        wait "$input_reader"
                        break
                    fi
                    echo NEXUS_LAUNCHER_FOCUS_LOST_BEFORE_CAPTURE
                    kill "$input_reader" 2>/dev/null
                    wait "$input_reader" 2>/dev/null
                fi
            fi
            sleep "$poll_delay"
        done
        if [ "$ready" != 1 ]; then
            echo NEXUS_LAUNCHER_GATE_NOT_REACHED
            echo NEXUS_INPUT_END
            exit 0
        fi
        echo NEXUS_INPUT_DUMPSYS_BEGIN
        timeout 20 dumpsys input 2>&1
        echo "NEXUS_INPUT_DUMPSYS_END rc=$?"
        echo NEXUS_INPUT_DISPATCH_LOG_BEGIN
        timeout 15 logcat -d -v monotonic -t 6000 > /data/nexus-input-dispatch.tmp 2>&1
        rc=$?
        grep -iE 'InputDispatcher|InputReader|Nexus Input|QuickstepLauncher' /data/nexus-input-dispatch.tmp | tail -150
        echo "NEXUS_INPUT_DISPATCH_LOG_END rc=$rc"
        echo NEXUS_INPUT_END
        echo '<6>NEXUS_LAUNCHER_INPUT_CAPTURE_DONE' > /dev/kmsg
    } > /data/nexus-input-diag.log 2>&1
) &
input_collector=$!
# Who opens the primary node, and when? The kernel hands implicit DRM master
# to the FIRST opener of card0, so the first process in this window is the
# master holder the composer loses to, whatever its command line is. Enumerate
# /proc fd symlinks every 2 s for 900 s and print one line only when the set
# of openers changes: a handful of lines total, no debugfs, no card0 open of
# our own. PIDs are resolved to names once per change.
(
  previous=none
  count=0
  while [ "$count" -lt 450 ]; do
    seen=""
    for piddir in /proc/[0-9]*; do
      pid=${piddir##*/}
      for fd in $piddir/fd/*; do
        case "$(readlink "$fd" 2>/dev/null)" in
          /dev/dri/card0) seen="$seen $pid";;
        esac
      done
    done
    [ -z "$seen" ] && seen=none
    if [ "$seen" != "$previous" ]; then
      names=""
      for pid in $seen; do
        comm=$(cat "/proc/$pid/comm" 2>/dev/null || echo unknown)
        names="$names $pid:$comm"
      done
      echo "<6>NEXUS_CARD0_OPENERS uptime=$(cut -d' ' -f1 /proc/uptime) pids=$names" >> /data/nexus-collector-kmsg.log 2>/dev/null
      previous=$seen
    fi
    sleep 2
    count=$((count + 1))
  done
  echo "<6>NEXUS_CARD0_WATCHER_END uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log 2>/dev/null
) &
# Run connector evidence independently of allocator/lshal, so a slow binder
# query cannot suppress the device and KMS state observations.
(
    {
        echo "NEXUS_HOTPLUG_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
        echo "NEXUS_HOTPLUG_COMPOSER_STATE $(getprop init.svc.vendor.hwcomposer-2-1)"
        echo "NEXUS_HOTPLUG_CMDLINE $(cat /proc/cmdline)"
        echo NEXUS_HOTPLUG_MODESET_PARAMETER_BEGIN
        cat /sys/module/virtio_gpu/parameters/modeset /sys/module/drm/parameters/modeset 2>&1
        echo NEXUS_HOTPLUG_MODESET_PARAMETER_END
        ls -lZ /dev/dri 2>&1
        for f in /sys/class/drm/card*-*/status /sys/class/drm/card*-*/enabled /sys/class/drm/card*-*/modes /sys/kernel/debug/dri/0/state /sys/kernel/debug/dri/0/clients; do
            [ -f "$f" ] || continue
            echo "NEXUS_DRM_FILE $f"
            timeout 5 head -c 16384 "$f" 2>&1
        done
        echo NEXUS_HOTPLUG_RESOURCE_PROBE_BEGIN
        if [ -f /vendor/bin/nexus-gralloc-wait.sh ] || [ -f /vendor/lib64/libnexus_gralloc_guard.so ]; then
            echo NEXUS_HOTPLUG_RESOURCE_PROBE_GUARD_PRESENT_STILL_PROBING
        fi
        # Late master verdict: by now the composer already chose null-display
        # or took master, so this answers "who holds master at composer time"
        # directly. SET1 failing here means someone holds it; the matrix's
        # handover steps stay diagnostic either way and master is dropped.
        timeout 15 /vendor/bin/nexus-drm-probe --master-matrix > /data/nexus-master-matrix-late.tmp 2>&1
        echo "NEXUS_HOTPLUG_RESOURCE_PROBE_END rc=$?"
        sed 's/^/<6>/' /data/nexus-master-matrix-late.tmp >> /data/nexus-collector-kmsg.log 2>/dev/null
        cat /data/nexus-master-matrix-late.tmp
        composer_pid=$(pidof android.hardware.graphics.composer 2>/dev/null | cut -d' ' -f1)
        [ -n "$composer_pid" ] && [ -r "/proc/$composer_pid/status" ] \
            && sed -n 's/^Uid:/<6>NEXUS_HOTPLUG_COMPOSER_UID /p' "/proc/$composer_pid/status" >> /data/nexus-collector-kmsg.log 2>/dev/null \
            || echo "<6>NEXUS_HOTPLUG_COMPOSER_UID none" >> /data/nexus-collector-kmsg.log 2>/dev/null
        # The late matrix proves somebody holds master by composer time; the
        # debugfs clients table names that holder with pid and command.
        if [ ! -r /sys/kernel/debug/dri/0/clients ]; then
            mount -t debugfs debugfs /sys/kernel/debug >> /data/nexus-collector-kmsg.log 2>&1
        fi
        if [ -r /sys/kernel/debug/dri/0/clients ]; then
            echo "<6>NEXUS_HOTPLUG_DRM_CLIENTS_BEGIN" >> /data/nexus-collector-kmsg.log 2>/dev/null
            sed 's/^/<6>/' /sys/kernel/debug/dri/0/clients >> /data/nexus-collector-kmsg.log 2>/dev/null
            echo "<6>NEXUS_HOTPLUG_DRM_CLIENTS_END" >> /data/nexus-collector-kmsg.log 2>/dev/null
        else
            echo "<6>NEXUS_HOTPLUG_DRM_CLIENTS_UNAVAILABLE" >> /data/nexus-collector-kmsg.log 2>/dev/null
        fi
        echo NEXUS_HOTPLUG_LOG_BEGIN
        timeout 10 logcat -d -v brief -t 3000 > /data/nexus-hotplug-logcat.tmp 2>&1
        echo "NEXUS_HOTPLUG_LOG_RC $?"
        grep -iE 'hotplug|hwcomposer|hwc-drm|DrmDevice|DrmConnector|DrmCrtc|drmMode|drmSet|pipeline|primary plane|plane resources|universal plane|atomic cap|master access|PresentDisplay|CommitFrame|display.*(disconnected|connected)' /data/nexus-hotplug-logcat.tmp | tail -100
        echo NEXUS_HOTPLUG_SF_BEGIN
        timeout 15 dumpsys SurfaceFlinger 2>&1
        echo "NEXUS_HOTPLUG_SF_END rc=$?"
        echo NEXUS_HOTPLUG_END
    } > /data/nexus-hotplug.log 2>&1
) &
# A bounded, read-only snapshot: unsupported HWC metadata calls alone do not
# establish whether layers were client-composed or a KMS commit succeeded.
(
    {
        echo "NEXUS_COMPOSITION_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime) system_server=$(pidof system_server)"
        for p in ro.hardware.egl ro.hardware.hwcomposer ro.hardware.gralloc gralloc.gbm.device debug.drm.mode.force drm.hwc.display_primary vendor.hwc.drm.device hwc.drm.device debug.sf.hw debug.sf.enable_gl_backpressure debug.sf.latch_unsignaled; do
            echo "NEXUS_COMPOSITION_PROPERTY $p=$(getprop $p)"
        done
        echo NEXUS_ALLOCATOR_SERVICE_BEGIN
        echo "NEXUS_ALLOCATOR_INIT_STATE $(getprop init.svc.vendor.gralloc-2-0)"
        timeout 10 ps -A -o USER,PID,PPID,ARGS 2>&1 | grep -iE 'PID|allocator|gralloc|hwservicemanager'
        for f in /vendor/bin/hw/android.hardware.graphics.allocator@2.0-service /vendor/lib64/hw/gralloc.gbm.so /vendor/lib64/hw/android.hardware.graphics.mapper@2.0-impl.so /vendor/lib64/hw/android.hardware.graphics.mapper@2.1-impl.so /system/lib64/hw/android.hardware.graphics.mapper@2.0-impl.so /system/lib64/hw/android.hardware.graphics.mapper@2.1-impl.so /vendor/etc/init/android.hardware.graphics.allocator@2.0-service.rc; do
            ls -lZ "$f" 2>&1
        done
        for pid in $(pidof android.hardware.graphics.allocator@2.0-service 2>/dev/null); do
            echo "NEXUS_ALLOCATOR_PID $pid"
            grep -E '^(Uid|Gid|Groups|Cap(Inh|Prm|Eff|Bnd|Amb)):' /proc/$pid/status 2>&1
            grep -iE 'allocator|mapper|gralloc|libdrm|libgbm|linker' /proc/$pid/maps 2>&1 | head -40
        done
        for pid in $(pidof surfaceflinger 2>/dev/null); do
            echo "NEXUS_ALLOCATOR_SF_PID $pid"
            grep -iE 'allocator|mapper|gralloc|libdrm|libgbm|linker' /proc/$pid/maps 2>&1 | head -60
        done
        echo NEXUS_ALLOCATOR_LSHAL_BEGIN
        timeout 15 lshal > /data/nexus-allocator-lshal.tmp 2>&1
        rc=$?
        grep -iE 'graphics.(allocator|mapper|composer)' /data/nexus-allocator-lshal.tmp
        echo "NEXUS_ALLOCATOR_LSHAL_END rc=$rc"
        echo NEXUS_ALLOCATOR_MANIFEST_BEGIN
        for f in /vendor/etc/vintf/manifest.xml /vendor/etc/vintf/manifest/*.xml; do
            [ -f "$f" ] || continue
            grep -i -B 2 -A 12 -E 'android.hardware.graphics.(allocator|mapper)' "$f" | head -100
        done
        echo NEXUS_ALLOCATOR_MANIFEST_END
        echo NEXUS_ALLOCATOR_SERVICE_END
        echo NEXUS_COMPOSER_SERVICE_BEGIN
        echo "NEXUS_COMPOSER_INIT_STATE $(getprop init.svc.vendor.hwcomposer-2-1)"
        timeout 10 ps -A -o USER,PID,PPID,ARGS 2>&1 | grep -iE 'PID|composer|hwservicemanager|surfaceflinger'
        for bin in /vendor/bin/hw/android.hardware.graphics.composer@2.1-service /vendor/bin/hw/android.hardware.graphics.composer@2.2-service /vendor/lib64/hw/hwcomposer.drm.so /vendor/lib64/hw/gralloc.gbm.so; do
            ls -lZ "$bin" 2>&1
        done
        for pid in $(pidof android.hardware.graphics.composer@2.1-service 2>/dev/null); do
            echo "NEXUS_COMPOSER_PID $pid"
            grep -E '^(Uid|Gid|Groups|Cap(Inh|Prm|Eff|Bnd|Amb)):' /proc/$pid/status 2>&1
            ls -l /proc/$pid/fd 2>&1 | grep -E '/dev/dri| -> ' | head -50
            grep -iE 'composer|mapper|allocator|gralloc|libdrm|libgbm|libsync|linker' /proc/$pid/maps 2>&1 | head -40
        done
        echo NEXUS_COMPOSER_LSHAL_BEGIN
        timeout 15 lshal 2>&1 | grep -iE 'composer|hwservicemanager'
        echo NEXUS_COMPOSER_LSHAL_END
        echo NEXUS_COMPOSER_MANIFEST_BEGIN
        for f in /vendor/etc/vintf/manifest.xml /vendor/etc/vintf/manifest/*.xml; do
            [ -f "$f" ] || continue
            grep -i -B 2 -A 12 'android.hardware.graphics.composer' "$f" | head -60
        done
        echo NEXUS_COMPOSER_MANIFEST_END
        echo NEXUS_COMPOSER_SERVICE_END
        echo NEXUS_DMESG_BEGIN
        timeout 10 dmesg > /data/nexus-drm-dmesg.tmp 2>&1
        rc=$?
        grep -iE 'virtio_gpu|\[drm\]|drm_hwcomposer' /data/nexus-drm-dmesg.tmp | tail -150
        echo "NEXUS_DMESG_END rc=$rc"
        echo NEXUS_HWC_LOG_BEGIN
        timeout 15 logcat -d -v brief -t 4000 > /data/nexus-drm-logcat.tmp 2>&1
        rc=$?
        grep -iE 'hwcomposer|drm.?hwc|drm.?composer|drm.?connector|drm.?crtc|drm.?plane|drm.?atomic|drmMode|PresentDisplay|CommitFrame|GRALLOC-GBM|bootanim' /data/nexus-drm-logcat.tmp | tail -150
        echo "NEXUS_HWC_LOG_END rc=$rc"
        echo NEXUS_SF_DUMP_BEGIN
        timeout 20 dumpsys SurfaceFlinger 2>&1
        echo "NEXUS_SF_DUMP_END rc=$?"
        echo NEXUS_DRM_NODES_BEGIN
        ls -lZ /dev/dri 2>&1
        for f in /sys/class/drm/card*-*/status /sys/class/drm/card*-*/enabled /sys/class/drm/card*-*/modes; do
            [ -f "$f" ] || continue
            echo "NEXUS_DRM_FILE $f"
            cat "$f" 2>&1
        done
        for f in /sys/kernel/debug/dri/0/state /sys/kernel/debug/dri/0/clients; do
            [ -r "$f" ] || continue
            echo "NEXUS_DRM_FILE $f"
            timeout 10 head -c 32768 "$f" 2>&1
        done
        echo NEXUS_COMPOSITION_END
    } > /data/nexus-composition.log 2>&1
) &
# Read the user state; do not issue a blocking unlock or claim success.
echo NEXUS_USER_BEFORE_BEGIN
timeout 15 dumpsys activity users > /data/nexus-user-before.log 2>&1
user_rc=$?
cat /data/nexus-user-before.log
echo "NEXUS_USER_BEFORE_END rc=$user_rc"
# Reuse this existing one-shot sample; do not add a polling service.
if [ "$user_rc" = 0 ] && grep -qE 'User #0: state=RUNNING_UNLOCKED' /data/nexus-user-before.log; then
    boot_id=$(cat /proc/sys/kernel/random/boot_id)
    uptime=$(cut -d' ' -f1 /proc/uptime)
    set -- $(pidof system_server 2>/dev/null)
    if [ -n "$1" ]; then
        echo "<6>NEXUS_USER0_UNLOCKED_STATE boot_id=$boot_id uptime=$uptime system_server=$1" > /dev/kmsg
    fi
fi
echo NEXUS_HOME_START_BEGIN
timeout 15 am start --user 0 -a android.intent.action.MAIN -c android.intent.category.HOME
echo "NEXUS_HOME_START_END rc=$?"
for service in 'activity users' 'activity activities' 'window windows'; do
    echo "NEXUS_HOME_DUMPSYS_BEGIN $service"
    timeout 15 dumpsys $service
    echo "NEXUS_HOME_DUMPSYS_END $service rc=$?"
done
# Do not let init reap the input collector at the end of this oneshot service.
wait "$input_collector"
wait "$post_unlock_worker"
echo "NEXUS_HOME_TRIGGER_END uptime=$(cut -d' ' -f1 /proc/uptime)"
'''
DIAG_SH = b'''#!/system/bin/sh
# The full capture goes to /data, which the tombstone workflow captures and reads.
# Only a few high-signal records reach the kernel console: the VM harness reads
# that channel and a notice-based report has a small budget.
# Remove only our own per-boot diagnostic artifacts; never guest databases,
# DropBox, ANR traces, or tombstones. Failure prevents a freshness claim.
boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
case "$boot_id" in
  ????????-????-????-????-????????????) ;;
  *) echo '<3>NEXUS_DIAG_BOOT_ID_INVALID' > /dev/kmsg; exit 1;;
esac
echo "<6>NEXUS_DIAG_STAGE boot_id_ok uptime=$(cut -d' ' -f1 /proc/uptime)" > /dev/kmsg 2>&1
rm -f /data/nexus-current-boot.id || exit 1
echo "<6>NEXUS_DIAG_STAGE cleanup_1_rc=$? uptime=$(cut -d' ' -f1 /proc/uptime)" > /dev/kmsg 2>&1
rm -f /data/nexus-postboot-settings.log /data/nexus-logcat-tail.log /data/nexus-logcat-tail.meta /data/nexus-logcat-tail.tmp /data/nexus-watchdog-trigger.log /data/nexus-server-lifecycle.log /data/nexus-server-change-1.log /data/nexus-server-change-2.log /data/nexus-server-change-3.log /data/nexus-server-change-4.log /data/nexus-sf-timeline.log /data/nexus-guard-logcat.log /data/nexus-guard-logcat.tmp
rm -f /data/nexus-focus-draw.log /data/nexus-unlock-home.log /data/nexus-postboot-monitor.log /data/nexus-launch-lifecycle.log /data/nexus-user-home-0.log /data/nexus-user-home-30.log \
  /data/nexus-home-trigger.log /data/nexus-early-home.log /data/nexus-wake-request.log /data/nexus-input-diag.log \
  /data/nexus-sysserver.done /data/nexus-sysserver2.done /data/nexus-sysserver3.done \
  /data/nexus-crash.done /data/nexus-sysserver.log /data/nexus-sysserver2.log /data/nexus-sysserver3.log || exit 1
echo "<6>NEXUS_DIAG_STAGE cleanup_done uptime=$(cut -d' ' -f1 /proc/uptime)" > /dev/kmsg 2>&1
echo "$boot_id" > /data/nexus-current-boot.id || exit 1
echo "<6>NEXUS_DIAG_STAGE boot_id_write_rc=$?" > /dev/kmsg 2>&1
echo "<6>NEXUS_DIAG_BOOT_ID=$boot_id" > /dev/kmsg
# Early rc preload census: the post-boot diary prints the same lines, but a
# boot that dies before Home never reaches it. The SF drop-at-open guard is
# the platform master-race fix, so its presence must be visible on every
# serial, including crashed boots.
for nexus_rc in /vendor/etc/init/android.hardware.graphics.allocator@2.0-service.rc /vendor/etc/init/android.hardware.graphics.composer@2.1-service.rc /system/etc/init/surfaceflinger.rc; do
  if [ -f "$nexus_rc" ]; then
    echo "NEXUS_RC_EARLY rc=$nexus_rc preload=$(grep -c LD_PRELOAD "$nexus_rc" 2>/dev/null) windowed=$(grep -c NEXUS_GUARD_MODE "$nexus_rc" 2>/dev/null)" >>/data/nexus-rc-early.log
  else
    echo "NEXUS_RC_EARLY rc=$nexus_rc absent" >>/data/nexus-rc-early.log
  fi
done
LOG=/data/nexus-graphics-diag.log
if : >>$LOG 2>/dev/null; then
  exec >$LOG 2>&1
  echo "<6>NEXUS_DIAG_STAGE redirect_ok" > /dev/kmsg 2>&1
else
  echo "<3>NEXUS_DIAG_STAGE exec_redirect_failed log=$LOG" > /dev/kmsg 2>&1
fi
echo NEXUS_GRAPHICS_DIAG_BEGIN
# Certification-critical serial signal: the harness stops the VM the moment
# the serial shows the launcher displaying, which freezes the scanout while
# the launcher is on screen (a full-window run ends with the display
# idle-blanked and a black capture, boot DY22: fresh boot completed and home
# ready at 498 s but the final framebuffer captured black). The tick-scoped
# logcat scan samples too rarely to catch the line; this continuous stream
# mirrors it to kmsg within a second of the event.
(
  rm -f /data/nexus-launcher-stream.tmp 2>/dev/null
  timeout 3500 logcat -v brief -s ActivityTaskManager:V 2>/dev/null |
    grep -m1 'Displayed com.android.launcher3' > /data/nexus-launcher-stream.tmp 2>/dev/null
  sed 's/^/NEXUS_LAUNCHER_STREAM /' /data/nexus-launcher-stream.tmp > /data/nexus-launcher-stream.out 2>/dev/null
  echo "NEXUS_LAUNCHER_STREAM_ENDED rc=$?" >> /data/nexus-launcher-stream.out 2>/dev/null
  # End the run once the framework reports the launcher displayed: the
  # scanout surface freezes at the last presented frame, so the final
  # framebuffer capture shows the launcher instead of an idle-blanked
  # panel (boots DY22/DY24 finished fresh but their end-of-run captures
  # were black because the guest idled for the rest of the budget). The
  # shutdown is best-effort and only fires on a completed boot; if the
  # engine misses the halt the run simply continues to its deadline and
  # the stay-awake settings below keep the panel lit for that capture.
  sleep 12
  # Shut down only on a matched Displayed line for the launcher. A boot that
  # completes without that line must run to its deadline, not end early.
  if [ -s /data/nexus-launcher-stream.tmp ] && [ "$(getprop sys.boot_completed 2>/dev/null)" = "1" ]; then
    echo "<6>NEXUS_RUN_ENDED_LAUNCHER_DISPLAYED uptime=$(cut -d' ' -f1 /proc/uptime)" > /dev/kmsg 2>/dev/null
    sync
    setprop sys.powerctl shutdown 2>/dev/null || /system/bin/setprop sys.powerctl shutdown 2>/dev/null || /system/bin/reboot -p 2>/dev/null
  fi
) > /dev/null 2>&1 &
(
  # Certification requires the captured framebuffer to still show the
  # launcher at stop time. The display power controller blanks the panel
  # on the screen-off timeout, so apply the standard always-plugged stay
  # awake configuration the moment the framework is up: no battery exists
  # on this engine, AOSP treats a missing battery as powered, and these
  # are ordinary SettingsProvider values, not a diagnostic flag.
  count=0
  while [ "$count" -lt 900 ]; do
    if [ "$(getprop sys.boot_completed 2>/dev/null)" = "1" ]; then
      settings put global stay_on_while_plugged_in 7 2>/dev/null || /system/bin/settings put global stay_on_while_plugged_in 7 2>/dev/null
      settings put secure screen_off_timeout 2147483647 2>/dev/null || /system/bin/settings put secure screen_off_timeout 2147483647 2>/dev/null
      echo "<6>NEXUS_STAYON_APPLIED uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log 2>/dev/null
      exit 0
    fi
    sleep 2
    count=$((count + 2))
  done
  echo "<6>NEXUS_STAYON_ENDED uptime=$(cut -d' ' -f1 /proc/uptime) reason=no_boot_completed" >> /data/nexus-collector-kmsg.log 2>/dev/null
) > /dev/null 2>&1 &
echo 1 > /proc/sys/kernel/print-fatal-signals 2>/dev/null || echo NEXUS_FATAL_SIGNALS_UNAVAILABLE
# A separate lightweight lifecycle diary starts before boot completion and
# continues afterwards. Sampling can miss short-lived PIDs or PID reuse.
(
  echo "NEXUS_SERVER_LIFECYCLE_BEGIN boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s)"
  echo "NEXUS_GRAPHICS_PRELOAD_PROPERTY ro.zygote.disable_gl_preload=$(getprop ro.zygote.disable_gl_preload) debug.hwui.renderer=$(getprop debug.hwui.renderer)"
  for property in pm.dexopt.first-boot pm.dexopt.boot pm.dexopt.install pm.dexopt.bg-dexopt pm.dexopt.core-app pm.dexopt.inactive pm.dexopt.shared pm.dexopt.cmdline pm.dexopt.ab-ota dalvik.vm.systemservercompilerfilter dalvik.vm.dex2oat-filter dalvik.vm.image-dex2oat-filter dalvik.vm.dex2oat-flags dalvik.vm.usejit dalvik.vm.usejitprofiles ro.radio.noradio ro.telephony.default_network keyguard.no_require_sim config.disable_telephony config.disable_bluetooth config.disable_cameraservice config.disable_location debug.sf.nobootanimation dalvik.vm.boot-dex2oat-threads dalvik.vm.dex2oat-threads dalvik.vm.image-dex2oat-threads dalvik.vm.dex2oat-cpu-set dalvik.vm.boot-dex2oat-cpu-set dalvik.vm.image-dex2oat-cpu-set debug.sf.disable_backpressure debug.sf.enable_gl_backpressure debug.sf.latch_unsignaled ro.surface_flinger.supports_background_blur debug.sf.disable_blurs persist.sys.sf.disable_blurs ro.launcher.blur.appLaunch ro.hwui.drop_shadow_cache_size renderthread.skia.reduceopstasksplitting debug.hwui.use_buffer_age; do
    echo "NEXUS_EARLY_GRAPHICS_PROPERTY $property=$(getprop "$property")"
  done
  grep -E '^(MemTotal|MemFree|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo 2>&1
  previous=none; changes=0; tick=0
  while [ "$tick" -lt 180 ]; do
    current=$(pidof system_server 2>/dev/null | tr ' ' ',' | sed 's/,$//')
    [ -n "$current" ] || current=none
    if [ "$current" != "$previous" ]; then
      echo "NEXUS_SERVER_LIFECYCLE_CHANGE boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s) from=$previous to=$current boot=$(getprop sys.boot_completed)"
      if [ "$previous" != none ] && [ "$changes" -lt 4 ]; then
        changes=$((changes + 1))
        # No logcat clearing; historical entries require timestamp and PID
        # correlation, and a missing event does not establish a cause.
        (
          echo "NEXUS_SERVER_TRANSITION_BEGIN boot_id=$boot_id from=$previous to=$current uptime=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s)"
          for buffer in main system crash; do
            echo "NEXUS_SERVER_BUFFER_BEGIN $buffer"
            timeout 15 logcat -b "$buffer" -d -v epoch -t 3000 -s AndroidRuntime:V SystemServer:V Watchdog:V ActivityManager:V ActivityTaskManager:V Zygote:V libc:V 2>&1
            echo "NEXUS_SERVER_BUFFER_END $buffer rc=$?"
          done
          echo NEXUS_MEMORY_TRANSITION_BEGIN
          grep -E '^(MemTotal|MemFree|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo 2>&1
          grep -E '^(oom|oom_kill|pgscan|pswp)' /proc/vmstat 2>&1
          cat /proc/pressure/memory 2>&1
          echo NEXUS_OOM_DMESG_BEGIN
          timeout 8 dmesg > "/data/nexus-oom-dmesg-$changes.tmp" 2>&1; dmesg_rc=$?
          grep -iE 'out of memory|oom.kill|killed process|lowmemorykiller|lmkd|invoked oom' "/data/nexus-oom-dmesg-$changes.tmp" | tail -50
          echo "NEXUS_OOM_DMESG_END rc=$dmesg_rc"
          echo NEXUS_LMKD_LOG_BEGIN
          timeout 8 logcat -b main -b system -d -v epoch -t 1000 -s lmkd:V lowmemorykiller:V 2>&1
          echo "NEXUS_LMKD_LOG_END rc=$?"
          echo NEXUS_MEMORY_TRANSITION_END
          echo NEXUS_SERVER_TRANSITION_END
        ) > "/data/nexus-server-change-$changes.log" 2>&1 &
      fi
      previous=$current
    fi
    sleep 10
    tick=$((tick + 1))
  done
  echo "NEXUS_SERVER_LIFECYCLE_END uptime=$(cut -d' ' -f1 /proc/uptime)"
) > /data/nexus-server-lifecycle.log 2>&1 &
# SF/composer timeline (tracing only). Event lines are written on change and a
# heartbeat every 12 ticks; every field carries boot uptime and epoch so the
# composer's DRM probe (the guard's t_boot/t_epoch), SurfaceFlinger's publish to
# servicemanager, and a system_server main thread that stops using CPU can be
# ordered against each other. Every external command is bounded by timeout.
# The serial console stops early, so this /data file is the record.
(
  boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
  echo "NEXUS_SF_TL_BEGIN boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s)"
  prev_key=none
  prev_utime=-1
  idle=0
  sf_restarts=0
  prev_sf_pid=
  gseen=0
  n=0
  while [ "$n" -lt 900 ]; do
    up=$(cut -d' ' -f1 /proc/uptime)
    ep=$(date +%s)
    sf_pid=$(timeout 3 pidof surfaceflinger 2>/dev/null)
    sf_svc=$(getprop init.svc.surfaceflinger 2>/dev/null)
    composer_pid=$(timeout 3 pidof android.hardware.graphics.composer 2>/dev/null)
    pub=$(timeout 4 service check SurfaceFlinger 2>&1 | head -1 | cut -c1-60)
    ss_pid=$(timeout 3 pidof system_server 2>/dev/null)
    ss_state=none
    ss_utime=-1
    ss_wchan=none
    if [ -n "$ss_pid" ] && [ -r "/proc/$ss_pid/task/$ss_pid/stat" ]; then
      set -- $(cut -d' ' -f3,14 "/proc/$ss_pid/task/$ss_pid/stat" 2>/dev/null)
      ss_state=${1:-none}
      ss_utime=${2:--1}
      ss_wchan=$(cat "/proc/$ss_pid/task/$ss_pid/wchan" 2>/dev/null)
      [ -n "$ss_wchan" ] || ss_wchan=none
    fi
    if [ -n "$prev_sf_pid" ] && [ -n "$sf_pid" ] && [ "$sf_pid" != "$prev_sf_pid" ]; then
      sf_restarts=$((sf_restarts + 1))
    fi
    if [ -n "$sf_pid" ]; then prev_sf_pid=$sf_pid; fi
    # system_server main thread: utime frozen while in state S means it is blocked.
    if [ "$ss_state" = S ] && [ "$ss_utime" = "$prev_utime" ]; then
      idle=$((idle + 1))
    else
      if [ "$idle" -ge 3 ]; then
        echo "NEXUS_SF_TL_SS_IDLE_END uptime=$up epoch=$ep idle_ticks=$idle ss_pid=${ss_pid:-none}"
      fi
      idle=0
    fi
    prev_utime=$ss_utime
    if [ "$idle" = 3 ]; then
      echo "NEXUS_SF_TL_SS_IDLE_BEGIN uptime=$up epoch=$ep ss_pid=${ss_pid:-none} wchan=$ss_wchan"
    fi
    key="$sf_pid|$sf_svc|$pub|$composer_pid|$ss_pid"
    if [ "$key" != "$prev_key" ]; then
      echo "NEXUS_SF_TL_EVENT uptime=$up epoch=$ep sf_pid=${sf_pid:-none} sf_svc=${sf_svc:-none} sf_restarts=$sf_restarts publish=[$pub] composer_pid=${composer_pid:-none} ss_pid=${ss_pid:-none} ss_state=$ss_state ss_wchan=$ss_wchan"
      prev_key=$key
    fi
    if [ $((n % 12)) -eq 0 ]; then
      loc=$(grep 'LOC:' /proc/interrupts 2>/dev/null | head -1 | tr -s ' ' | cut -c1-90)
      echo "NEXUS_SF_TL_HEARTBEAT n=$n uptime=$up epoch=$ep sf_pid=${sf_pid:-none} publish=[$pub] ss_state=$ss_state ss_utime=$ss_utime idle=$idle loc=[$loc]"
    fi
    # Guard lines (composer DRM probe and errno) with their own stamps.
    timeout 5 logcat -b main -d -v epoch -s 'NexusGrallocGuard:V' 'SurfaceFlinger:V' 'hwc*:V' 'servicemanager:V' > /data/nexus-guard-logcat.tmp 2>&1
    gtotal=$(wc -l < /data/nexus-guard-logcat.tmp 2>/dev/null)
    gtotal=${gtotal:-0}
    if [ "$gtotal" -lt "$gseen" ]; then gseen=0; fi
    if [ "$gtotal" -gt "$gseen" ]; then
      tail -n $((gtotal - gseen)) /data/nexus-guard-logcat.tmp >> /data/nexus-guard-logcat.log
      gseen=$gtotal
    fi
    n=$((n + 1))
    sleep 5
  done
  echo "NEXUS_SF_TL_END uptime=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s) sf_restarts=$sf_restarts"
) > /data/nexus-sf-timeline.log 2>&1 &
# Disposable diagnostic: SIGQUIT is invasive and samples a moment in time, not
# necessarily the watchdog-kill instant. Watch only newly arriving log records;
# the half-timeout leaves time for bounded repeated samples of the same PID.
# Do not clear logcat or existing /data/anr records.
(
  echo "NEXUS_WATCHDOG_TRIGGER_BEGIN boot_id=$boot_id epoch=$(date +%s)"
  # Mirror every Watchdog-tag line to /data (bounded). The blocked-handler name
  # is only in these lines. Collectors write /data only: a console write from a
  # collector is a possible wedge, and the sampler exists to check that.
  wd_lines=0
  # Watchdog logs through Slog, which lands in the main buffer. A follow-mode
  # logcat piped into this loop is block-buffered and its output was lost when
  # the timeout killed it, so poll with logcat -d (each dump exits and flushes)
  # and emit only the lines that have not been seen yet. Bounded: 400 x 10 s.
  seen=0
  tick=0
  traces_size=''
  traces_seen=0
  while [ "$tick" -lt 400 ]; do
    timeout 10 logcat -b main -d -v epoch -t 2000 > /data/nexus-watchdog-dump.tmp 2>&1
    grep -i watchdog /data/nexus-watchdog-dump.tmp > /data/nexus-watchdog-match.tmp
    total=$(wc -l < /data/nexus-watchdog-match.tmp)
    if [ "$total" -gt "$seen" ]; then
      tail -n $((total - seen)) /data/nexus-watchdog-match.tmp
      seen=$total
    fi
    # Heartbeat: shows whether logcat returns any main-buffer data at all.
    if [ $((tick % 6)) -eq 0 ]; then
      echo "<6>NEXUS_WD_TICK tick=$tick main_lines=$(wc -l < /data/nexus-watchdog-dump.tmp) watchdog_lines=$total" >> /data/nexus-collector-kmsg.log 2>&1
    fi
    # Liveness on /data: the serial is gone long before a Watchdog kill, so the
    # file must show the loop still turning. Written directly, not via the pipe.
    if [ $((tick % 6)) -eq 0 ]; then
      echo "NEXUS_WD_ALIVE tick=$tick uptime=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s)" >> /data/nexus-watchdog-trigger.log
    fi
    # Watchdog kills write /data/anr/traces.txt; mirror its headers and the
    # blocked-thread lines when the file changes (bounded to 4 looks).
    if [ -s /data/anr/traces.txt ]; then
      size=$(wc -c < /data/anr/traces.txt)
      if [ "$size" != "$traces_size" ] && [ "$traces_seen" -lt 4 ]; then
        traces_size=$size
        traces_seen=$((traces_seen + 1))
        grep -E 'Cmd line|WATCHDOG|Blocked|waiting to lock|waiting on|^"(main|watchdog|android[.]|Binder|ActivityManager|system_server)' /data/anr/traces.txt | head -60 | sed 's/^/NEXUS_WD_TRACE /'
      fi
    fi
    sleep 10
    tick=$((tick + 1))
  done |
  while IFS= read -r line; do
    wd_lines=$((wd_lines + 1))
    if [ "$wd_lines" -le 300 ]; then
      printf '%s\n' "<6>NEXUS_WD_LINE $(printf '%s' "$line" | cut -c1-240)" >> /data/nexus-collector-kmsg.log 2>&1
    fi
    case "$line" in *'Watchdog: WAITED_HALF'*) ;; *) continue;; esac
    set -- $line
    watchdog_pid=$2
    case "$watchdog_pid" in ''|*[!0-9]*) continue;; esac
    echo "NEXUS_WATCHDOG_HALF boot_id=$boot_id log=$line"
    count=0
    while [ "$count" -lt 4 ]; do
      if [ ! -r "/proc/$watchdog_pid/cmdline" ]; then
        echo "NEXUS_WATCHDOG_SAMPLE_SKIP pid=$watchdog_pid reason=cmdline_unavailable"
        break
      fi
      # Android pads argv with NUL bytes; compare only the first argument.
      cmd=$(tr '[:cntrl:]' ' ' < "/proc/$watchdog_pid/cmdline")
      set -f
      set -- $cmd
      set +f
      if [ "${1:-}" != system_server ]; then
        echo "NEXUS_WATCHDOG_SAMPLE_SKIP pid=$watchdog_pid reason=cmdline_mismatch first=${1:-empty}"
        break
      fi
      echo "NEXUS_WATCHDOG_SAMPLE boot_id=$boot_id pid=$watchdog_pid sample=$count uptime=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s)"
      if grep -qw nexus.watchdog_stack_diagnostic=1 /proc/cmdline; then
        kill -3 "$watchdog_pid" 2>&1
        echo "NEXUS_WATCHDOG_SIGNAL_RC=$?"
      else
        echo "NEXUS_WATCHDOG_SIGNAL_SKIPPED diagnostic_not_enabled"
        break
      fi
      count=$((count + 1))
      [ "$count" -lt 4 ] && sleep 45
    done
    # One triggered series per boot, even if more historical events appear.
    break
  done
  echo "NEXUS_WATCHDOG_TRIGGER_END boot_id=$boot_id epoch=$(date +%s)"
) > /data/nexus-watchdog-trigger.log 2>&1 &
# Disposable stack sampler: since CB the first hwui window draw of a freshly
# started process stalls and nothing on the serial ever reaches
# "Displayed com.android.launcher3/". Boot DF pinned one stall in SwiftShader's
# GrallocModule getService (patched) and boot DN showed the desktop still on
# Settings' FallbackHome with the launcher absent. A Watchdog SIGQUIT only
# samples system_server, so the stalled draw's SwiftShader/Skia frames were
# never captured. When the diagnostic flag is armed, take bounded *native*
# backtraces (debuggerd -b, non-fatal ptrace) of the front-window process:
# the launcher once it exists, else FallbackHome's settings process, else
# system_server. Mirror only the decisive frames to kmsg so the serial carries
# them without blowing the annotation budget; the full file stays on /data.
echo "<6>NEXUS_DIAG_STAGE stack_sampler_spawn" > /dev/kmsg 2>&1
(
  if ! grep -qw nexus.watchdog_stack_diagnostic=1 /proc/cmdline; then
    echo "NEXUS_STACK_SAMPLER_SKIPPED diagnostic_not_enabled"
    exit 0
  fi
  dbg=/system/bin/debuggerd
  [ -x "$dbg" ] || dbg=/system/bin/debuggerd64
  if [ ! -x "$dbg" ]; then
    echo "NEXUS_STACK_SAMPLER_UNAVAILABLE reason=no_debuggerd"
    exit 0
  fi
  echo "NEXUS_STACK_SAMPLER_BEGIN boot_id=$boot_id epoch=$(date +%s)"
  echo "<6>NEXUS_STACK_SAMPLER_BEGIN boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log 2>&1
  count=0
  while [ "$count" -lt 6 ]; do
    sleep 300
    target_tag=none
    target_pid=
    for tag in com.android.launcher3 com.android.settings system_server; do
      pid=$(pidof "$tag" 2>/dev/null)
      if [ -n "$pid" ]; then
        target_tag=$tag
        target_pid=$(printf '%s' "$pid" | awk '{print $NF}')
        break
      fi
    done
    if [ -z "$target_pid" ]; then
      echo "NEXUS_STACK_SAMPLE_SKIP count=$count reason=no_target"
      count=$((count + 1))
      continue
    fi
    out=/data/nexus-stack-$target_tag-$count.log
    timeout 30 "$dbg" -b "$target_pid" > "$out" 2>&1
    echo "NEXUS_STACK_SAMPLE count=$count tag=$target_tag pid=$target_pid rc=$? uptime=$(cut -d' ' -f1 /proc/uptime) bytes=$(wc -c < "$out" 2>/dev/null)"
    echo "<6>NEXUS_STACK_SAMPLE count=$count tag=$target_tag pid=$target_pid uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log 2>&1
    grep -E 'RenderThread|android\.ui|main\" prio|SwiftShader|swiftshader|libhwui|libEGL|libGLESv2|Skia|skia|Gralloc|gralloc|egl[A-Z]|FrameBuffer|vendor/lib64/egl' "$out" 2>/dev/null \
      | cut -c1-110 | sed "s/^/NEXUS_STACK_F $target_tag $count /" | head -160 >> /data/nexus-collector-kmsg.log
    count=$((count + 1))
  done
  echo "NEXUS_STACK_SAMPLER_END boot_id=$boot_id epoch=$(date +%s)"
) > /data/nexus-stack-sampler.log 2>&1 &
# The VM may be forcibly stopped; maintain the latest completed, bounded
# logcat sample. It is not necessarily the final 500 lines at host timeout.
(
  count=0
  while [ "$count" -lt 60 ]; do
    timeout 12 logcat -b main -b system -v epoch -d -t 500 -s ActivityTaskManager:V WindowManager:V SurfaceFlinger:V hwcomposer:V hwcomposer.drm:V hwcomposer-drm:V hwc-drm-device:V hwc-drm-two:V hwc-drm-compositor:V RenderThread:V OpenGLRenderer:V Watchdog:V '*:S' > /data/nexus-logcat-tail.tmp 2>&1
    rc=$?
    if [ "$rc" = 0 ]; then
      mv /data/nexus-logcat-tail.tmp /data/nexus-logcat-tail.log
      echo "NEXUS_LOGCAT_TAIL boot_id=$boot_id epoch=$(date +%s) uptime=$(cut -d' ' -f1 /proc/uptime) sample=$count rc=$rc scope=last_completed_not_host_deadline" > /data/nexus-logcat-tail.meta.tmp
      mv /data/nexus-logcat-tail.meta.tmp /data/nexus-logcat-tail.meta
    else
      rm -f /data/nexus-logcat-tail.tmp
    fi
    count=$((count + 1))
    sleep 30
  done
) &
# Disposable primary-node ordering probe: no extra primary fd is opened.
if [ -f /vendor/bin/nexus-gralloc-wait.sh ]; then
    (
      count=0
      echo "NEXUS_PRIMARY_MONITOR_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/local/tmp/nexus-primary-order.log
      while [ "$count" -lt 120 ]; do
        if [ $((count % 10)) -eq 0 ]; then
          echo "NEXUS_PRIMARY_MONITOR_SAMPLE count=$count composer=$(pidof android.hardware.graphics.composer@2.1-service) allocator=$(getprop init.svc.vendor.gralloc-2-0) uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/local/tmp/nexus-primary-order.log
        fi
        for pid in $(pidof android.hardware.graphics.composer@2.1-service 2>/dev/null); do
          for fd in /proc/$pid/fd/*; do
            if [ "$(readlink "$fd" 2>/dev/null)" = /dev/dri/card0 ]; then
              echo "NEXUS_PRIMARY_COMPOSER_FD pid=$pid fd=${fd##*/} uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/local/tmp/nexus-primary-order.log
              : > /data/local/tmp/nexus-composer-card-ready
              chmod 0644 /data/local/tmp/nexus-composer-card-ready
              exit 0
            fi
          done
        done
        sleep 1
        count=$((count + 1))
      done
      echo "NEXUS_PRIMARY_COMPOSER_WAIT_TIMEOUT uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/local/tmp/nexus-primary-order.log
    ) &
fi
# Disposable-only monitoring. Inspect existing file descriptors after the HWC
# master error; reading fdinfo does not establish DRM master ownership.
case " $(cat /proc/cmdline) " in
  *" nexus.drm_owner_diagnostic=1 "*)
    # Save the small, filtered trace continuously; late snapshots may lose
    # early records to logcat ring-buffer wrap. This does not open a DRM node.
    if [ -f /vendor/lib64/libnexus_gralloc_guard.so ]; then
      ( timeout 600 logcat -v epoch -s NexusGrallocGuard:V hwc-drm-device:V hwc-drm-two:V '*:S' \
          > /data/nexus-master-trace.log 2>&1 ) &
    fi
    # Optional debugfs: only in this disposable diagnostic, never open card0.
    # Samples are timestamped observations, not an atomic open-time trace.
    (
      echo "NEXUS_DRM_CLIENTS_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
      grep ' /sys/kernel/debug debugfs ' /proc/mounts || {
        mkdir -p /sys/kernel/debug
        mount -t debugfs debugfs /sys/kernel/debug 2>&1
        echo "NEXUS_DEBUGFS_MOUNT_RC $?"
      }
      grep ' /sys/kernel/debug debugfs ' /proc/mounts || echo NEXUS_DEBUGFS_NOT_MOUNTED
      for attempt in $(seq 1 120); do
        echo "NEXUS_DRM_CLIENTS_SAMPLE attempt=$attempt uptime=$(cut -d' ' -f1 /proc/uptime)"
        if [ -r /sys/kernel/debug/dri/0/clients ]; then
          cat /sys/kernel/debug/dri/0/clients
        else
          echo NEXUS_DRM_CLIENTS_UNAVAILABLE
        fi
        sleep 1
      done
      echo NEXUS_DRM_CLIENTS_END
    ) > /data/nexus-drm-clients.log 2>&1 &
    # The composer attaches the display pipeline late (~60 s into a cold
    # boot); surfaceflinger registering before that loses the initial hotplug
    # (boot DY3: "Ignoring VSYNC request while display is disconnected" 100 ms
    # after "Attaching pipeline", then every framework boot wedged in
    # DisplayManagerService.onBootPhase until the Watchdog killed it). Touch
    # the marker the SF wait-wrapper gates on the moment hwc-drm-two logs the
    # attach; the streaming grep exits on the first match so the logcat reader
    # stops as soon as the marker exists.
    (
      n=0
      while [ ! -e /dev/dri/card0 ] && [ "$n" -lt 120 ]; do sleep 1; n=$((n + 1)); done
      timeout 900 logcat -v brief hwc-drm-two:V SurfaceFlinger:V *:S 2>/dev/null \
        | grep -m1 "Attaching pipeline" >/dev/null
      rc=$?
      if [ "$rc" = 0 ]; then
        touch /data/local/tmp/nexus-pipeline-ready
        echo "<6>NEXUS_PIPELINE_READY_MARKER uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log
      else
        echo "<6>NEXUS_PIPELINE_WATCH_ENDED rc=$rc uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log
      fi
    ) > /data/nexus-pipeline-watch.log 2>&1 &
    # This isolated render-node ioctl is not a GBM call and does not establish
    # what ioctl the allocator used. It creates at most one tiny temporary BO.
    (
      n=0
      while [ ! -e /dev/dri/renderD128 ] && [ "$n" -lt 120 ]; do sleep 1; n=$((n + 1)); done
      echo "NEXUS_RENDER_DUMB_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
      timeout 15 /vendor/bin/nexus-drm-probe --render-dumb
      echo "NEXUS_RENDER_DUMB_END rc=$? uptime=$(cut -d' ' -f1 /proc/uptime)"
    ) > /data/nexus-render-dumb.log 2>&1 &
    # Sample only the three graphics processes; fd presence does not establish
    # which open happened first or which client owns DRM master.
    (
      for delay in 0 30 60; do
        [ "$delay" = 0 ] || sleep "$delay"
        echo "NEXUS_DRM_FDS_SAMPLE delay=$delay uptime=$(cut -d' ' -f1 /proc/uptime) gralloc_device=$(getprop gralloc.gbm.device)"
        for process_name in android.hardware.graphics.allocator@2.0-service android.hardware.graphics.composer@2.1-service surfaceflinger; do
          for pid in $(pidof "$process_name" 2>/dev/null); do
            echo "NEXUS_DRM_FDS_PROCESS name=$process_name pid=$pid"
            for fd in /proc/$pid/fd/*; do
              target=$(readlink "$fd" 2>/dev/null)
              case "$target" in
                /dev/dri/card0|/dev/dri/renderD128)
                  echo "NEXUS_DRM_FDS_FD pid=$pid fd=${fd##*/} target=$target"
                  cat "/proc/$pid/fdinfo/${fd##*/}" 2>&1
                  ;;
              esac
            done
          done
        done
        echo "NEXUS_DRM_FDS_END delay=$delay uptime=$(cut -d' ' -f1 /proc/uptime)"
      done
    ) > /data/nexus-drm-fds.log 2>&1 &
    # Independent bounded clock and power sample, not proof of frame delivery.
    # Wait for the services to settle rather than competing with their startup.
    (
      sleep 150
      echo "NEXUS_CLOCK_SAMPLE uptime=$(cut -d' ' -f1 /proc/uptime) boot=$(getprop sys.boot_completed)"
      for property in debug.sf.no_hw_vsync debug.sf.vsync_reactor debug.sf.vsync_phase_offset_ns ro.hardware.egl; do
        echo "NEXUS_CLOCK_PROPERTY $property=$(getprop "$property")"
      done
      for option in --dispsync --vsync; do
        echo "NEXUS_CLOCK_SF_BEGIN $option"
        timeout 12 dumpsys SurfaceFlinger "$option" 2>&1
        echo "NEXUS_CLOCK_SF_END $option rc=$?"
      done
      for service in display power 'window windows'; do
        echo "NEXUS_CLOCK_SERVICE_BEGIN $service"
        timeout 12 dumpsys $service 2>&1
        echo "NEXUS_CLOCK_SERVICE_END $service rc=$?"
      done
      echo NEXUS_CLOCK_THREADS_BEGIN
      timeout 8 ps -A -T -o PID,TID,NAME,ARGS 2>&1 | grep -iE 'PID|vsync|composer|surfaceflinger' | head -80
      echo NEXUS_CLOCK_THREADS_END
      echo NEXUS_CLOCK_LOG_BEGIN
      timeout 12 logcat -d -v threadtime -t 4000 -s SurfaceFlinger:V HWComposer:V hwc-drm-two:V hwc-drm-device:V hwc-drm-compositor:V RenderEngine:V EGL-SW:V SwiftShader:V 2>&1
      echo "NEXUS_CLOCK_LOG_END rc=$?"
    ) > /data/nexus-display-clock.log 2>&1 &
    # An early dump can be unavailable or time out and does not certify
    # presentation. It is independent of the boot-completed property.
    (
      count=0
      while [ -z "$(pidof surfaceflinger 2>/dev/null)" ] && [ "$count" -lt 90 ]; do
        sleep 2
        count=$((count + 1))
      done
      for delay in 30 90; do
        sleep "$delay"
        {
          echo "NEXUS_HWC_EARLY_SAMPLE delay=$delay uptime=$(cut -d' ' -f1 /proc/uptime) boot=$(getprop sys.boot_completed) sf=$(pidof surfaceflinger) gralloc_device=$(getprop gralloc.gbm.device) client_format=$(getprop ro.surface_flinger.default_composition_pixel_format)"
          echo NEXUS_HWC_EARLY_LOG_BEGIN
          timeout 8 logcat -d -v threadtime -t 2000 -s hwc-drm-device:V hwc-drm-two:V hwc-drm-compositor:V HWComposer:V 2>&1
          echo "NEXUS_HWC_EARLY_LOG_END rc=$?"
          echo NEXUS_SF_DUMP_BEGIN
          timeout 20 dumpsys SurfaceFlinger 2>&1
          echo "NEXUS_SF_DUMP_END rc=$? uptime=$(cut -d' ' -f1 /proc/uptime)"
        } > "/data/nexus-hwc-early-$delay.log" 2>&1
      done
    ) &
    (
      echo "NEXUS_DRM_OWNER_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
      attempt=0
      while [ "$attempt" -lt 60 ]; do
        attempt=$((attempt + 1))
        timeout 3 logcat -d -v brief -t 1000 -s hwc-drm-device:E > /data/nexus-drm-owner-check.tmp 2>&1
        if grep -q 'DRM/KMS master access required' /data/nexus-drm-owner-check.tmp; then
          echo "NEXUS_DRM_OWNER_ERROR_SEEN uptime=$(cut -d' ' -f1 /proc/uptime)"
          cat /data/nexus-drm-owner-check.tmp
          echo "NEXUS_DRM_OWNER_CLIENTS_IMMEDIATE_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
          cat /sys/kernel/debug/dri/0/clients 2>&1
          echo "NEXUS_DRM_OWNER_CLIENTS_IMMEDIATE_END rc=$? uptime=$(cut -d' ' -f1 /proc/uptime)"
          for process in /proc/[0-9]*; do
            [ -d "$process/fd" ] || continue
            for fd in "$process"/fd/*; do
              [ "$(readlink "$fd" 2>/dev/null)" = /dev/dri/card0 ] || continue
              echo "NEXUS_DRM_OWNER_FD pid=${process##*/} fd=${fd##*/} uptime=$(cut -d' ' -f1 /proc/uptime)"
              tr '\\0' ' ' < "$process/cmdline" 2>/dev/null; echo
              cat "$process/fdinfo/${fd##*/}" 2>&1
            done
          done
          echo NEXUS_DRM_OWNER_CLIENTS_BEGIN
          cat /sys/kernel/debug/dri/0/clients 2>&1
          echo "NEXUS_DRM_OWNER_CLIENTS_END rc=$?"
          break
        fi
        sleep 2
      done
      echo "NEXUS_DRM_OWNER_END attempt=$attempt uptime=$(cut -d' ' -f1 /proc/uptime)"
    ) > /data/nexus-drm-owner.log 2>&1 &
    ;;
esac
# Display pre-activation experiment (nexus.display_preactivate=1, disposable
# diagnostic, never certification). One atomic DPMS-on commit with no
# framebuffer, driven by the probe before the composer claims master: the crtc
# becomes active, the kernel's vblank timer starts, and the composer's vsync
# thread and the framework's Choreographer unblock while the composer keeps
# ownership of every later commit. Boot DY7/DY9 ruled out the software-vsync
# escape hatch: debug.sf.no_hw_vsync=1 stops SurfaceFlinger's frame scheduling
# entirely (RenderEngine never initialized), so the deadlock must be broken at
# the crtc instead. Staged bytes are inert unless the cmdline property passes.
case " $(cat /proc/cmdline) " in
  *" nexus.display_preactivate=1 "*)
    (
      count=0
      while [ ! -e /dev/dri/card0 ] && [ "$count" -lt 120 ]; do
        sleep 1
        count=$((count + 1))
      done
      echo "NEXUS_PREACTIVATE_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
      if ! grep -q ' /sys/kernel/debug debugfs ' /proc/mounts; then
        mkdir -p /sys/kernel/debug
        mount -t debugfs debugfs /sys/kernel/debug 2>/dev/null
      fi
      # Detached: the probe commits and drops master within seconds, then
      # holds its fd open so crtc state survives; the shell must not wait on
      # it. The early resource probe also touches master around this phase,
      # so an EBUSY claim retries instead of silently skipping the commit.
      attempt=0
      while [ "$attempt" -lt 12 ]; do
        ( /vendor/bin/nexus-drm-probe --modeset-once >> /data/nexus-preactivate.log 2>&1 & )
        sleep 4
        if grep -q "NEXUS_PREACTIVATE_SET_MASTER rc=0" /data/nexus-preactivate.log 2>/dev/null; then
          echo "NEXUS_PREACTIVATE_MASTER_OK attempt=$attempt"
          break
        fi
        echo "NEXUS_PREACTIVATE_RETRY attempt=$attempt"
        attempt=$((attempt + 1))
        sleep 5
      done
      sleep 8
      echo "NEXUS_PREACTIVATE_STATE_AFTER uptime=$(cut -d' ' -f1 /proc/uptime)"
      if [ -r /sys/kernel/debug/dri/0/state ]; then
        grep -E "^(crtc-|active=|Virtual)" /sys/kernel/debug/dri/0/state 2>/dev/null | head -12
      else
        echo NEXUS_PREACTIVATE_STATE_UNAVAILABLE
      fi
      echo "NEXUS_PREACTIVATE_END uptime=$(cut -d' ' -f1 /proc/uptime)"
      grep "NEXUS_PREACTIVATE_" /data/nexus-preactivate.log 2>/dev/null | while IFS= read -r line; do
        echo "<6>$line" >> /data/nexus-collector-kmsg.log 2>/dev/null
      done
    ) > /data/nexus-preactivate.log 2>&1 &
    # Persistence samples: the composer claims master ~60 s into a cold boot;
    # the crtc must still be active after that takeover for the pre-activation
    # to have held.
    (
      sleep 75
      echo "NEXUS_PREACTIVATE_LATE uptime=$(cut -d' ' -f1 /proc/uptime)"
      if [ -r /sys/kernel/debug/dri/0/state ]; then
        grep -E "^(crtc-|active=)" /sys/kernel/debug/dri/0/state 2>/dev/null | head -8
      else
        echo NEXUS_PREACTIVATE_STATE_UNAVAILABLE
      fi
      sleep 45
      # Kernel-side state of the composer process: a composer blocked inside
      # its DRM init shows a syscall/wchan here and no /dev/dri fd, while an
      # idle one shows getevent/epoll. Three cheap proc reads, on the serial.
      hpid=$(pidof android.hardware.graphics.composer@2.1-service 2>/dev/null)
      echo "<6>NEXUS_HWC_PROC uptime=$(cut -d' ' -f1 /proc/uptime) pid=${hpid:-none}" >> /data/nexus-collector-kmsg.log 2>/dev/null
      if [ -n "$hpid" ]; then
        for hfd in /proc/$hpid/fd/*; do
          htarget=$(readlink "$hfd" 2>/dev/null)
          case "$htarget" in /dev/dri/*) echo "<6>NEXUS_HWC_FD fd=${hfd##*/} target=$htarget" >> /data/nexus-collector-kmsg.log 2>/dev/null;; esac
        done
        echo "<6>NEXUS_HWC_SYSCALL $(cat /proc/$hpid/syscall 2>/dev/null | cut -c1-80)" >> /data/nexus-collector-kmsg.log 2>/dev/null
        echo "<6>NEXUS_HWC_WCHAN $(cat /proc/$hpid/wchan 2>/dev/null)" >> /data/nexus-collector-kmsg.log 2>/dev/null
        # The main thread serves hwbinder; the DRM init runs on a worker.
        # A worker blocked in a kernel call names the exact stall point.
        n=0
        for htask in /proc/$hpid/task/*; do
          n=$((n + 1))
          [ "$n" -gt 12 ] && break
          htid=${htask##*/}
          [ "$htid" = "$hpid" ] && continue
          echo "<6>NEXUS_HWC_TASK tid=$htid syscall=$(cat $htask/syscall 2>/dev/null | cut -c1-60) wchan=$(cat $htask/wchan 2>/dev/null)" >> /data/nexus-collector-kmsg.log 2>/dev/null
        done
      fi
      # Master-transition watcher: the composer claims master when its DRM
      # init finally runs. Sample the clients table at 1 Hz for 300 s and
      # print only the composer row's master-flag transitions, timestamped.
      (
        prev=none
        w=0
        while [ "$w" -lt 300 ]; do
          row=$(grep -E '^ *composer' /sys/kernel/debug/dri/0/clients 2>/dev/null | head -1 | tr -s ' ')
          case "$row" in
            *' y '*) cur=master;;
            '') cur=absent;;
            *) cur=present;;
          esac
          if [ "$cur" != "$prev" ]; then
            echo "<6>NEXUS_HWC_MASTER uptime=$(cut -d' ' -f1 /proc/uptime) state=$cur row=${row:0:60}" >> /data/nexus-collector-kmsg.log 2>/dev/null
            prev=$cur
          fi
          sleep 1
          w=$((w + 1))
        done
      ) >> /data/nexus-collector-kmsg.log 2>/dev/null &
      # The composer starts ~40 s in and its DRM init logs only to logcat;
      # the tag-filtered dump proved blind when the ring was empty: this
      # build's composer may log under different tag names. A continuous
      # unfiltered stream from 40 s onward catches its exact failure or
      # attach line the moment it prints, whatever the tag; each sample
      # mirrors the matching lines to the serial console.
      ( sleep 40; timeout 320 logcat -v brief > /data/nexus-hwc-stream.log 2>&1 & )
      echo "NEXUS_HWC_DUMP_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime) svc=$(getprop init.svc.vendor.hwcomposer-2-1) pid=$(pidof android.hardware.graphics.composer@2.1-service) stream=$(wc -l < /data/nexus-hwc-stream.log 2>/dev/null)"
      grep -aicE 'hwc|drm_hw|drmhwc|backend|composer|card0|renderD|Attaching|connector' /data/nexus-hwc-stream.log 2>/dev/null
      grep -aiE 'hwc|drm_hw|drmhwc|backend|composer|card0|renderD|Attaching|connector' /data/nexus-hwc-stream.log 2>/dev/null | cut -c1-170 | head -100 > /data/nexus-hwc-dump.tmp
      sed 's/^/<6>NEXUS_HWC_LINE /' /data/nexus-hwc-dump.tmp >> /data/nexus-collector-kmsg.log 2>/dev/null
      cat /data/nexus-hwc-dump.tmp
      echo "NEXUS_HWC_DUMP_END rc=$?"
      sleep 75
      echo "NEXUS_PREACTIVATE_LATE2 uptime=$(cut -d' ' -f1 /proc/uptime)"
      if [ -r /sys/kernel/debug/dri/0/state ]; then
        grep -E "^(crtc-|active=)" /sys/kernel/debug/dri/0/state 2>/dev/null | head -8
      fi
      echo "NEXUS_HWC_DUMP2_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime) svc=$(getprop init.svc.vendor.hwcomposer-2-1) pid=$(pidof android.hardware.graphics.composer@2.1-service) stream=$(wc -l < /data/nexus-hwc-stream.log 2>/dev/null)"
      grep -aiE 'hwc|drm_hw|drmhwc|backend|composer|card0|renderD|Attaching|connector' /data/nexus-hwc-stream.log 2>/dev/null | cut -c1-170 | tail -60 > /data/nexus-hwc-dump2.tmp
      sed 's/^/<6>NEXUS_HWC_LINE /' /data/nexus-hwc-dump2.tmp >> /data/nexus-collector-kmsg.log 2>/dev/null
      cat /data/nexus-hwc-dump2.tmp
      echo "NEXUS_HWC_DUMP2_END rc=$?"
      grep "NEXUS_PREACTIVATE_" /data/nexus-preactivate.log 2>/dev/null | while IFS= read -r line; do
        echo "<6>$line" >> /data/nexus-collector-kmsg.log 2>/dev/null
      done
    ) >> /data/nexus-preactivate.log 2>&1 &
    ;;
esac
# Force-first-present experiment (nexus.force_first_present=1, disposable
# diagnostic, never certification). This build's composer HAL registers and
# serves but logs nothing, so the "Attaching pipeline" marker never appears
# and the SF wait gate falls to its 600 s timeout, by which time
# system_server has already wedged in LightsService waiting for the
# SurfaceFlinger binder service. Boot DY19 also showed the composer refusing
# to bind against a pre-activated crtc, and DY8 showed it binding an
# inactive crtc without ever committing it. The break is the commit itself:
# a watcher polls for the composer's /dev/dri/card0 fd (logging-independent
# proof that its DRM init ran), touches the SF start marker, waits for the
# surfaceflinger process, and then fires the force-client-composition call
# three times at 30 s intervals. A forced present drives the composer's
# first atomic commit, which activates the crtc, which starts hardware
# vsync, which unblocks DispSync, Choreographer, and every later frame;
# the exact cycle recorded across boots DY6/DY8/DY11/DY17/DY19.
case " $(cat /proc/cmdline) " in
  *" nexus.force_first_present=1 "*)
    (
      count=0
      while [ ! -e /dev/dri/card0 ] && [ "$count" -lt 120 ]; do
        sleep 1
        count=$((count + 1))
      done
      echo "NEXUS_FIRST_PRESENT_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
      # Boot DY20 proved this composer performs its DRM init lazily, on the
      # first SurfaceFlinger client connection: its card0 fd appeared only
      # after the gate-timeout SF start (~1028 s). The composer HAL itself
      # registers early, so start SurfaceFlinger as soon as the composer
      # process exists; the handshake then runs at the healthy DY8 timing,
      # and SF's binder service is published in time for LightsService.
      hpid=
      poll=0
      while [ "$poll" -lt 90 ]; do
        hpid=$(pidof android.hardware.graphics.composer@2.1-service 2>/dev/null)
        [ -n "$hpid" ] && break
        sleep 2
        poll=$((poll + 2))
      done
      echo "NEXUS_FIRST_PRESENT_COMPOSER pid=${hpid:-none} uptime=$(cut -d' ' -f1 /proc/uptime)"
      if [ -z "$hpid" ]; then
        echo "NEXUS_FIRST_PRESENT_END"
        exit 0
      fi
      sleep 5
      touch /data/local/tmp/nexus-pipeline-ready
      echo "NEXUS_FIRST_PRESENT_MARKER_TOUCHED uptime=$(cut -d' ' -f1 /proc/uptime)"
      # SurfaceFlinger publishes its binder service after its init, which
      # includes the composer handshake and RenderEngine; poll until the
      # service exists before forcing the present.
      spoll=0
      while [ "$spoll" -lt 300 ]; do
        if service check SurfaceFlinger >/dev/null 2>&1; then
          break
        fi
        sleep 2
        spoll=$((spoll + 2))
      done
      echo "NEXUS_FIRST_PRESENT_SF pid=$(pidof surfaceflinger) checked=$spoll service=$(service check SurfaceFlinger >/dev/null 2>&1 && echo yes || echo no) uptime=$(cut -d' ' -f1 /proc/uptime)"
      if [ "$spoll" -ge 300 ]; then
        echo "NEXUS_FIRST_PRESENT_SF_SERVICE_NEVER_PUBLISHED"
      fi
      # Boot DY21: 'service check' said yes at +140 s but every 'service call'
      # answered "does not exist" from +154 s, and the clients table showed
      # SurfaceFlinger holding DRM master. Dump the service list, SF's dri
      # file descriptors and master state before each attempt, and retry ten
      # times at 60 s intervals: a transiently absent service reappears, and
      # the fd dump names the master holder straight out.
      sleep 10
      echo "NEXUS_FIRST_PRESENT_SERVICE_LIST $(service list 2>/dev/null | grep -i surfaceflinger | head -2 | tr '\n' ' ')"
      attempt=1
      while [ "$attempt" -le 10 ]; do
        sp=$(pidof surfaceflinger 2>/dev/null)
        fdcount=0
        if [ -n "$sp" ]; then
          for hfd in /proc/$sp/fd/*; do
            case "$(readlink "$hfd" 2>/dev/null)" in /dev/dri/*) fdcount=$((fdcount + 1));; esac
          done
        fi
        check=$(service check SurfaceFlinger >/dev/null 2>&1 && echo yes || echo no)
        call=$(timeout 25 service call SurfaceFlinger 1008 i32 1 2>&1 | head -1)
        echo "NEXUS_FIRST_PRESENT_CALL$attempt uptime=$(cut -d' ' -f1 /proc/uptime) pid=$sp dri_fds=$fdcount check=$check reply=$call"
        sleep 60
        attempt=$((attempt + 1))
      done
      if [ -r /sys/kernel/debug/dri/0/state ]; then
        grep -E "^(crtc-|active=)" /sys/kernel/debug/dri/0/state 2>/dev/null | head -6
      fi
      echo "NEXUS_FIRST_PRESENT_END uptime=$(cut -d' ' -f1 /proc/uptime)"
      sed 's/^/<6>NEXUS_FP /' /data/nexus-first-present.log >> /data/nexus-collector-kmsg.log 2>/dev/null
    ) > /data/nexus-first-present.log 2>&1 &
    ;;
esac
# Unconditional display-chain bring-up (not a diagnostic; every boot runs
# it, including certification). This build's composer HAL registers early
# but initializes DRM lazily on the first SurfaceFlinger client connection
# and logs nothing, so the log-gated marker never appears and the SF wait
# gate falls to its 600 s timeout (after system_server has wedged in
# LightsService waiting for the SurfaceFlinger binder service). A watcher
# touches the SF start marker as soon as the composer HAL process exists,
# and after SurfaceFlinger is up it fires the force-client present three
# times: the forced present drives the composer's first atomic commit,
# which activates the crtc and starts hardware vsync (the cycle recorded
# across boots DY6/DY8/DY11/DY17/DY19). A second watcher mirrors the
# launcher's Displayed line to kmsg the moment it is logged, so the harness
# can stop the VM while the launcher is on screen instead of capturing an
# idle-blanked framebuffer after a full window (boot DY22: fresh boot
# completed, home ready at 498 s, black final capture).
(
  count=0
  while [ ! -e /dev/dri/card0 ] && [ "$count" -lt 120 ]; do
    sleep 1
    count=$((count + 1))
  done
  hpid=
  poll=0
  while [ "$poll" -lt 90 ]; do
    hpid=$(pidof android.hardware.graphics.composer@2.1-service 2>/dev/null)
    [ -n "$hpid" ] && break
    sleep 2
    poll=$((poll + 2))
  done
  echo "<6>NEXUS_BRINGUP_COMPOSER pid=${hpid:-none} uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log 2>/dev/null
  if [ -z "$hpid" ]; then
    exit 0
  fi
  sleep 5
  touch /data/local/tmp/nexus-pipeline-ready 2>/dev/null
  echo "<6>NEXUS_BRINGUP_MARKER_TOUCHED uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log 2>/dev/null
  spoll=0
  while [ "$spoll" -lt 300 ]; do
    if service check SurfaceFlinger >/dev/null 2>&1; then
      break
    fi
    sleep 2
    spoll=$((spoll + 2))
  done
  echo "<6>NEXUS_BRINGUP_SF pid=$(pidof surfaceflinger) waited=$spoll uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log 2>/dev/null
  sleep 10
  attempt=1
  while [ "$attempt" -le 10 ]; do
    call=$(timeout 25 service call SurfaceFlinger 1008 i32 1 2>&1 | head -1)
    echo "<6>NEXUS_BRINGUP_CALL$attempt uptime=$(cut -d' ' -f1 /proc/uptime) reply=$call" >> /data/nexus-collector-kmsg.log 2>/dev/null
    # Stop forcing once the framework is up: the display chain has then
    # either matured (first commit driven by an earlier call) or never will.
    # Ten attempts at sixty seconds span the dexopt-churn boots where the
    # composer only connects to the display several hundred seconds in
    # (boot DY27: power mode 2 arrived long after a 3x30 s window ended).
    if [ "$(getprop sys.boot_completed 2>/dev/null)" = "1" ]; then
      echo "<6>NEXUS_BRINGUP_END uptime=$(cut -d' ' -f1 /proc/uptime) reason=boot_completed" >> /data/nexus-collector-kmsg.log 2>/dev/null
      exit 0
    fi
    sleep 60
    attempt=$((attempt + 1))
  done
  echo "<6>NEXUS_BRINGUP_END uptime=$(cut -d' ' -f1 /proc/uptime) reason=exhausted" >> /data/nexus-collector-kmsg.log 2>/dev/null
) > /dev/null 2>&1 &
(
  rm -f /data/nexus-launcher-stream.tmp 2>/dev/null
  timeout 3500 logcat -v brief -s ActivityTaskManager:V 2>/dev/null |
    grep -m1 'Displayed com.android.launcher3' > /data/nexus-launcher-stream.tmp 2>/dev/null
  sed 's/^/NEXUS_LAUNCHER_STREAM /' /data/nexus-launcher-stream.tmp > /data/nexus-launcher-stream.out 2>/dev/null
  echo "NEXUS_LAUNCHER_STREAM_ENDED rc=$?" >> /data/nexus-launcher-stream.out 2>/dev/null
  # End the run once the framework reports the launcher displayed: the
  # scanout surface freezes at the last presented frame, so the final
  # framebuffer capture shows the launcher instead of an idle-blanked
  # panel (boots DY22/DY24/DY29 finished fresh but their end-of-run
  # captures were black because the guest idled for the rest of the
  # budget). The shutdown is best-effort and only fires on a completed
  # boot; if the engine misses the halt the run continues to its deadline
  # and the stay-awake settings below keep the panel lit for the capture.
  # This runs on every boot including certification, so it must stay inside
  # this unconditional block (the DIAG-scoped copy never executes on a
  # certification boot, which carries no diagnostic cmdline flags).
  sleep 12
  # Shut down only on a matched Displayed line for the launcher. A boot that
  # completes without that line must run to its deadline, not end early.
  if [ -s /data/nexus-launcher-stream.tmp ] && [ "$(getprop sys.boot_completed 2>/dev/null)" = "1" ]; then
    echo "<6>NEXUS_RUN_ENDED_LAUNCHER_DISPLAYED uptime=$(cut -d' ' -f1 /proc/uptime)" > /dev/kmsg 2>/dev/null
    sync
    setprop sys.powerctl shutdown 2>/dev/null || /system/bin/setprop sys.powerctl shutdown 2>/dev/null || /system/bin/reboot -p 2>/dev/null
  fi
) > /dev/null 2>&1 &
(
  # Certification requires the captured framebuffer to still show the
  # launcher at stop time. The display power controller blanks the panel
  # on the screen-off timeout, so apply the standard always-plugged stay
  # awake configuration the moment the framework is up: no battery exists
  # on this engine, AOSP treats a missing battery as powered, and these
  # are ordinary SettingsProvider values, not a diagnostic flag.
  count=0
  while [ "$count" -lt 900 ]; do
    if [ "$(getprop sys.boot_completed 2>/dev/null)" = "1" ]; then
      settings put global stay_on_while_plugged_in 7 2>/dev/null || /system/bin/settings put global stay_on_while_plugged_in 7 2>/dev/null
      settings put secure screen_off_timeout 2147483647 2>/dev/null || /system/bin/settings put secure screen_off_timeout 2147483647 2>/dev/null
      echo "<6>NEXUS_STAYON_APPLIED uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log 2>/dev/null
      exit 0
    fi
    sleep 2
    count=$((count + 2))
  done
  echo "<6>NEXUS_STAYON_ENDED uptime=$(cut -d' ' -f1 /proc/uptime) reason=no_boot_completed" >> /data/nexus-collector-kmsg.log 2>/dev/null
) > /dev/null 2>&1 &
(
  # Mirror the composer's DRM init trace to kmsg: drm_hwcomposer emits its
  # pipeline verdict ("Attaching pipeline", "No pipelines available",
  # master-claim results) under these tags, and the boot serial is the only
  # channel the harness decodes without a snapshot inspection. Pure log
  # mirroring; it changes no behavior and runs on every boot.
  timeout 3500 logcat -v brief -s hwc-drm-two:V hwc-resource-manager:V hwc-drm-display-pipeline:V hwc-display-configs:V hwc-backend:V DrmHwcTwo:V 2>/dev/null |
    sed 's/^/<6>NEXUS_HWC_TRACE /' >> /data/nexus-collector-kmsg.log 2>/dev/null
  echo "<6>NEXUS_HWC_TRACE_ENDED rc=$?" >> /data/nexus-collector-kmsg.log 2>/dev/null
) > /dev/null 2>&1 &
# Capture resource availability without waiting for Android boot complete.
# This probe opens its own fd and does not request DRM master or modeset.
# Linux may grant master implicitly to the first primary-node opener.
(
    {
        echo "NEXUS_DRM_EARLY_BEGIN uptime=$(cut -d' ' -f1 /proc/uptime)"
        count=0
        while [ ! -e /dev/dri/card0 ] && [ "$count" -lt 120 ]; do
            sleep 1
            count=$((count + 1))
        done
        echo "NEXUS_DRM_EARLY_READY uptime=$(cut -d' ' -f1 /proc/uptime)"
        echo "NEXUS_DRM_EARLY_CMDLINE $(cat /proc/cmdline)"
        ls -lZ /dev/dri 2>&1
        for f in /sys/module/virtio_gpu/parameters/modeset /sys/module/drm/parameters/modeset; do
            echo "NEXUS_DRM_EARLY_PARAMETER $f"
            cat "$f" 2>&1
        done
        # The fbdev client used to run the connector's initial detect; with
        # fbdev emulation disabled the connector stays "unknown" with zero
        # modes, so even a composer that wins master finds no pipeline and
        # falls back to null-display (boot 50517130878: no master error, yet
        # "No pipelines available"). Writing "detect" forces the connector's
        # detect function to run and flip the connector to connected with its
        # mode list before any composer starts. Idempotent and cheap.
        for status_file in /sys/class/drm/card*-*/status; do
            [ -e "$status_file" ] || continue
            echo detect > "$status_file" 2>/dev/null
            echo "NEXUS_DRM_EARLY_DETECT $status_file -> $(cat "$status_file" 2>&1)"
        done
        if [ -f /vendor/bin/nexus-gralloc-wait.sh ] || [ -f /vendor/lib64/libnexus_gralloc_guard.so ]; then
            echo NEXUS_DRM_EARLY_PROBE_GUARD_PRESENT_STILL_PROBING
        fi
        # The master verdict must come from before any userspace claimant
        # starts; skipping it when the gralloc guard is staged left the
        # master question unmeasured on exactly the disks under test. The
        # probe's full output is mirrored to the console: it is short, and
        # its SET_MASTER and CONNECTOR lines are the boot's master-and-pipe
        # verdict, readable without a snapshot inspection.
        timeout 15 /vendor/bin/nexus-drm-probe --no-master > /data/nexus-drm-probe-early.out 2>&1
        echo "NEXUS_DRM_EARLY_PROBE_END rc=$?"
        sed 's/^/<6>/' /data/nexus-drm-probe-early.out >> /data/nexus-collector-kmsg.log 2>/dev/null
        cat /data/nexus-drm-probe-early.out
        # The composer runs as uid system under the rc override while this
        # diagnostic runs as root. A master claim that works as root but
        # fails as system is a privilege gate, not kernel contention, and
        # the two-fd matrix reproduces the composer's self-contention path.
        # Each matrix is a dozen short lines, so mirroring it to the kernel
        # console keeps the verdict readable even when the inspection sink
        # truncates the tail of the early log.
        echo NEXUS_DRM_MASTER_MATRIX_ROOT_BEGIN
        timeout 15 /vendor/bin/nexus-drm-probe --master-matrix > /data/nexus-master-matrix-root.tmp 2>&1
        echo "NEXUS_DRM_MASTER_MATRIX_ROOT_END rc=$?"
        sed 's/^/<6>/' /data/nexus-master-matrix-root.tmp >> /data/nexus-collector-kmsg.log 2>/dev/null
        cat /data/nexus-master-matrix-root.tmp
        if [ -x /system/bin/setpriv ]; then
            echo NEXUS_DRM_MASTER_MATRIX_SYSTEM_BEGIN
            timeout 15 setpriv --reuid 1000 --regid 1000 --clear-groups /vendor/bin/nexus-drm-probe --master-matrix > /data/nexus-master-matrix-system.tmp 2>&1
            echo "NEXUS_DRM_MASTER_MATRIX_SYSTEM_END rc=$?"
            sed 's/^/<6>/' /data/nexus-master-matrix-system.tmp >> /data/nexus-collector-kmsg.log 2>/dev/null
            cat /data/nexus-master-matrix-system.tmp
        else
            echo NEXUS_DRM_MASTER_MATRIX_SYSTEM_UNAVAILABLE
        fi
        echo NEXUS_DRM_EARLY_END
    } > /data/nexus-drm-early.log 2>&1
) &
# This collector competes with the boot it is watching. A full `logcat -d` dump
# every ten seconds starves two emulated vCPUs badly enough that zygote starts
# and system_server never arrives, so during the boot the diary only mirrors
# fatal records, from the small crash buffer, and keeps quiet otherwise.
i=0
booted=0
while [ $i -lt 90 ]; do
    i=$((i+1))
    sleep 10
    # Append bounded boot progress while the VM is running; do not wait for
    # boot completion. No Binder call, synthetic focus or forced state change.
    if [ -d /data/local/tmp ]; then
        echo "NEXUS_BOOT_PROGRESS tick=$i uptime=$(cut -d' ' -f1 /proc/uptime) boot=$(getprop sys.boot_completed) system_server=$(pidof system_server) surfaceflinger=$(pidof surfaceflinger)" >> /data/local/tmp/nexus-boot-progress.log
    fi
    # Heavy collectors run only when the shim-diagnostic worker staged the
    # full-evidence flag. Measured guest time says the per-tick logcat and
    # dmesg drains cost 100-330 s of tick time on two vCPUs (boots
    # 50428873616/50434379186 crawled with them), which starves dexopt past
    # any certification window. Certification boots never stage the flag, so
    # their diary stays at the cheap progress lines and the one-shot drains.
    nexus_diag_full=0
    if [ -f /data/nexus-diag-full.flag ]; then
        nexus_diag_full=1
    fi
    # One cheap line per five ticks (50 s) proves the diary is still alive and
    # says how far into wall time the boot actually got. Every tick would be
    # costly; a shifted tick would be invisible.
    if [ $((i % 5)) -eq 0 ]; then
        # Uptime and load are the guest's own account of health: a guest whose
        # uptime keeps rising is running even when it prints nothing, and a
        # guest whose ksoftirqd saturates is livelocked rather than idle.
        up=$(cut -d' ' -f1 /proc/uptime 2>/dev/null)
        load=$(cut -d' ' -f1-2 /proc/loadavg 2>/dev/null)
        # pidof says whether the framework is alive at this instant; two
        # consecutive ticks with an empty value and the boot has already died.
        sp=$(pidof system_server 2>/dev/null | cut -d' ' -f1)
        echo "NEXUS_TICK $i uptime=$up load=$load zygote=$(pidof zygote64 2>/dev/null) sysserver=$sp" >> /data/nexus-collector-kmsg.log
        # What is the framework's own main thread blocked on, right now? Two
        # runs were ended by a Watchdog kill that named a stack
        # (PackageInstallerService$Callbacks.register) while the same buffer
        # said `StartRollbackManagerService took to complete: 2703ms` -- i.e.
        # the call had returned, so the annotated stack may describe an earlier
        # moment than the kill. A blocked *monitor* and a blocked *binder reply*
        # look identical from outside, and they need opposite fixes: a futex
        # wait is a lock held by someone in this process, an ioctl wait is a
        # reply owed by another process. The kernel answers that for free:
        # `wchan` and `syscall` are a read each, need no logcat, and cost
        # nothing next to the 35 s a full drain was measured to cost.
        if [ -n "$sp" ]; then
            echo "NEXUS_MAIN wchan=$(cat /proc/$sp/task/$sp/wchan 2>/dev/null) \
syscall=$(cut -c1-80 /proc/$sp/task/$sp/syscall 2>/dev/null) \
state=$(cut -d' ' -f3 /proc/$sp/task/$sp/stat 2>/dev/null)" >> /data/nexus-collector-kmsg.log
            # Every thread in the framework, by the kernel function it is
            # parked in. A thread waiting on another process shows as
            # binder_ioctl/unix_stream_read; one waiting on a lock shows as
            # futex_wait; one doing the boot shows its own syscalls.
            for tid in $(ls /proc/$sp/task 2>/dev/null | head -60); do
                echo "$(cat /proc/$sp/task/$tid/comm 2>/dev/null)|\
$(cat /proc/$sp/task/$tid/wchan 2>/dev/null)"
            done | sort | uniq -c | sort -rn | head -8 \
                | sed 's/^/NEXUS_THREAD /' >> /data/nexus-collector-kmsg.log
        fi
        if [ -n "$sp" ] && [ "$sp" != "$pinned_sp" ]; then
            pinned_sp=$sp
            # When the framework appeared, so the stack dumps can be scheduled
            # against its own age rather than the diary's tick count.
            date +%s > /data/nexus-ssborn 2>/dev/null
            # Keep Android's four-vCPU boot from being accidentally serialized by
            # this diagnostic collector. Do not repin services or system_server:
            # ART and Binder workers need to run concurrently with the main
            # thread, particularly while PackageManager holds its package lock.
            # Use the actual online set, so two-vCPU diagnostics remain valid.
            online=$(cat /sys/devices/system/cpu/online 2>/dev/null)
            case "$online" in
                ''|*[!0-9,-]*) echo "NEXUS_PIN invalid-online-cpus=$online" >> /data/nexus-collector-kmsg.log ;;
                *)
                    for cg in system foreground top-app; do
                        f=/dev/cpuset/$cg/cpus
                        if [ -w "$f" ]; then
                            before=$(cat "$f" 2>/dev/null)
                            if echo "$online" > "$f" 2>/dev/null; then
                                echo "NEXUS_PIN cpuset=$cg before=$before after=$(cat "$f" 2>/dev/null) online=$online" >> /data/nexus-collector-kmsg.log
                            else
                                echo "NEXUS_PIN cpuset=$cg write-failed online=$online" >> /data/nexus-collector-kmsg.log
                            fi
                        fi
                    done ;;
            esac
        fi
    fi
    # Mid-boot DRM master snapshots in the diary's own progress loop, which
    # demonstrably survives the whole boot where the logcat-heavy collectors
    # stall. Tick 12 lands near the composer's device-open decision and tick
    # 24 after it; the debugfs clients table names whoever holds master by
    # pid and command, and the matrix re-tests the claim from this context.
    if [ "$i" = 12 ] || [ "$i" = 24 ]; then
        # Fallback detect: if the early window raced the connector state or
        # the connector reset later, force the detect again and record the
        # resulting status on the console.
        for status_file in /sys/class/drm/card*-*/status; do
            [ -e "$status_file" ] || continue
            echo detect > "$status_file" 2>/dev/null
        done
        echo "<6>NEXUS_DIARY_DETECT $(cat /sys/class/drm/card0-Virtual-1/status 2>&1)" >> /data/nexus-collector-kmsg.log 2>/dev/null
        if [ ! -r /sys/kernel/debug/dri/0/clients ]; then
            mount -t debugfs debugfs /sys/kernel/debug >> /data/nexus-collector-kmsg.log 2>&1
        fi
        echo "<6>NEXUS_DIARY_DRM_CLIENTS tick=$i mounted=$(grep -c debugfs /proc/mounts 2>/dev/null)" >> /data/nexus-collector-kmsg.log 2>/dev/null
        ls /sys/kernel/debug/dri 2>&1 | sed 's/^/<6>NEXUS_DIARY_DRI /' >> /data/nexus-collector-kmsg.log 2>/dev/null
        sed 's/^/<6>/' /sys/kernel/debug/dri/0/clients >> /data/nexus-collector-kmsg.log 2>&1
        timeout 15 /vendor/bin/nexus-drm-probe --master-matrix > "/data/nexus-master-matrix-diary-$i.tmp" 2>&1
        sed 's/^/<6>/' "/data/nexus-master-matrix-diary-$i.tmp" >> /data/nexus-collector-kmsg.log 2>/dev/null
        rm -f "/data/nexus-master-matrix-diary-$i.tmp"
    fi
    # Why did that process die? Three independent senders are possible: the
    # kernel OOM killer, lmkd, and ActivityManager's own low-memory kill, and
    # only the last one names itself -- in the *events* buffer, as am_kill /
    # am_proc_died with an explicit reason. That buffer is separate from the
    # main one the boot is writing, so reading it does not disturb the boot.
    # A death is reported the moment it appears rather than six ticks later.
    if [ "$nexus_diag_full" = 1 ]; then
    timeout 10 logcat -b events -d -v brief 2>/dev/null > /data/nexus-events.buf || true
    grep -E 'am_kill|am_proc_died|am_low_memory|lmkd' /data/nexus-events.buf \
        > /data/nexus-events.kills 2>/dev/null || true
    if [ -s /data/nexus-events.kills ]; then
        if ! cmp -s /data/nexus-events.kills /data/nexus-kills.last; then
            cp /data/nexus-events.kills /data/nexus-kills.last
            cut -c1-150 /data/nexus-events.kills | tail -6 | sed 's/^/NEXUS_KILL /' >> /data/nexus-collector-kmsg.log
            # A launcher crash does not kill system_server, so the death-side
            # drain above can never run for it. Capture the framework's own
            # AndroidRuntime dump at the moment the event buffer records the
            # launcher going down; the stack is the whole difference between
            # a resource fault and a code fault.
            if grep -qE 'am_kill.*com.android.launcher3.*crash' /data/nexus-events.kills \
                    && [ ! -e /data/nexus-app-exception.done ]; then
                touch /data/nexus-app-exception.done
                timeout 15 logcat -d -v brief -s AndroidRuntime 2>/dev/null \
                    | grep -A46 -E 'FATAL EXCEPTION' | cut -c1-190 | head -52 \
                    | sed 's/^/NEXUS_APP_EXCEPTION /' >> /data/nexus-collector-kmsg.log
            fi
        fi
    fi
    fi
    # The kernel's own record: an OOM kill is printed here with the task and the
    # reclaim state. Only new lines are mirrored.
    # `out of memory` and `invoked oom` are the kernel OOM killer's own words;
    # matching the bare words `kill`/`oom` instead pulls in init's
    # "Successfully killed process cgroup" cleanup lines and this script's own
    # markers, which dmesg reads back out of the ring.
    if [ "$nexus_diag_full" = 1 ]; then
      dmesg 2>/dev/null | grep -E 'invoked oom-killer|Out of memory: Killed process|oom_reaper' \
          > /data/nexus-dmesg.kills 2>/dev/null || true
      if [ -s /data/nexus-dmesg.kills ] && ! cmp -s /data/nexus-dmesg.kills /data/nexus-dmesg.last; then
          cp /data/nexus-dmesg.kills /data/nexus-dmesg.last
          cut -c1-150 /data/nexus-dmesg.kills | tail -4 | sed 's/^/NEXUS_OOM /' >> /data/nexus-collector-kmsg.log
      fi
    fi
    # The crash buffer was drained on every tick, and measured guest time says
    # each pass cost about 35 s under this load, so the watcher was starving the
    # boot it watches. A crash is only interesting once, so the buffer is read
    # every sixth tick (60 s) and skipped entirely in between.
    #
    # That `continue` used to skip everything below it, including the pid watch
    # for system_server and zygote, which is how a boot that lost zygote between
    # two of those ticks produced no death record at all. Only the drains are
    # gated now; the watch runs on every tick, because a pid lookup costs
    # milliseconds and a missed death costs the whole run.
    crash_tick=0
    if [ $((i % 6)) -eq 0 ]; then
        crash_tick=1
    fi
    if [ "$nexus_diag_full" = 1 ] && [ "$crash_tick" = 1 ]; then
    timeout 10 logcat -b crash -d -v brief 2>&1 > /data/nexus-crash.buf
    grep -E 'Fatal signal|Abort message|Runtime aborting' /data/nexus-crash.buf \
        | sort -u > /data/nexus-fatal.new
    touch /data/nexus-fatal.old
    sort -u /data/nexus-fatal.old > /data/nexus-fatal.sorted
    # Each fatal line reaches the console once: the mirror is a signal, not a
    # stream, and repeated lines eat the harness's small report budget.
    comm -13 /data/nexus-fatal.sorted /data/nexus-fatal.new > /data/nexus-fresh
    sed 's/^/NEXUS_FATAL /' /data/nexus-fresh >> /data/nexus-collector-kmsg.log
    # The faulting frame is what makes a crash actionable. debuggerd sends the
    # same dump to the tombstone file and to the crash buffer; the file is
    # preferred, and the buffer is the fallback because on this image the
    # tombstone directory is often empty. Only the first crash is mirrored.
    if [ -s /data/nexus-fresh ] && [ ! -e /data/nexus-trace.done ]; then
        t=$(ls -t /data/tombstones/tombstone_* 2>/dev/null | head -1)
        if [ -n "$t" ]; then
            touch /data/nexus-trace.done
            echo "NEXUS_TRACE source=file" >> /data/nexus-collector-kmsg.log
            grep -E '^(Cmdline|pid:|signal |Abort message|backtrace| *cause:| *#[0-9])' "$t" \
                | cut -c1-170 | head -45 | sed 's/^/NEXUS_TRACE /' >> /data/nexus-collector-kmsg.log
        elif grep -q 'F DEBUG' /data/nexus-crash.buf; then
            touch /data/nexus-trace.done
            echo "NEXUS_TRACE source=crash-buffer" >> /data/nexus-collector-kmsg.log
            # `logcat -v brief` prefixes each line with level and tag, so the
            # frames are matched anywhere in the line rather than at its start.
            # head, not tail: the Abort message and the faulting frames are the
            # first lines of a debuggerd dump, and system_server's own fatal
            # message is logged before the dump, so a tail drops the cause.
            sed 's/^F DEBUG   : //' /data/nexus-crash.buf \
                | grep -E '^(Cmdline|pid:|signal |Abort message|backtrace| *cause:| *#[0-9])' \
                | cut -c1-170 | head -24 | sed 's/^/NEXUS_TRACE /' >> /data/nexus-collector-kmsg.log
            # Whatever the crashing process said about itself, in the main
            # buffer, just before the dump.
            timeout 15 logcat -d -v brief -s AndroidRuntime SystemServer ActivityManager \
                2>/dev/null | grep -E 'FATAL EXCEPTION|Aborted|Shutting down|Recovering|crash' \
                | cut -c1-165 | tail -12 | sed 's/^/NEXUS_CRASHLOG /' >> /data/nexus-collector-kmsg.log || true
        fi
    fi
    cat /data/nexus-fatal.new >> /data/nexus-fatal.old
    rm -f /data/nexus-fatal.new /data/nexus-fatal.sorted /data/nexus-fresh
    fi
    # system_server appears and then disappears before any boot-complete
    # property is set. Its own log is the only place that says why, so it is
    # taken exactly once, after zygote has started, which is late enough not to
    # starve early init and early enough to catch the framework's first death.
    if [ ! -e /data/nexus-sysserver.done ]; then
        # init creates this socket in the same action that starts zygote, and
        # unlike the crash buffer it is proof the boot got that far.
        if [ -S /dev/socket/zygote ]; then
            touch /data/nexus-sysserver.done
            echo NEXUS_SYSSERVER began >> /data/nexus-collector-kmsg.log
            grep -E '^(MemTotal|MemFree|MemAvailable|CmaFree)' /proc/meminfo \
                | sed 's/^/NEXUS_MEMORY /' >> /data/nexus-collector-kmsg.log
            # logd's buffers are read to disk here, once, so the framework's own
            # account of the boot exists somewhere readable; the diary's file
            # only holds stdout and cannot see a message the process never
            # printed. Reading it costs one drain at a moment that matters.
            timeout 45 logcat -d -v epoch 2>&1 | grep -v 'NEXUS_' > /data/nexus-sysserver.log || true
            total=$(wc -l < /data/nexus-sysserver.log)
            echo "NEXUS_SYSSERVER lines=$total" >> /data/nexus-collector-kmsg.log
            grep -iE 'system_server|SystemServer|dex2oat|FATAL|Zygote' \
                /data/nexus-sysserver.log | cut -c1-150 | head -30 \
                | sed 's/^/NEXUS_SYSSERVER /' >> /data/nexus-collector-kmsg.log
        fi
    fi
    # system_server starts after the first drain, so a second one, well after
    # zygote, is what carries its own account of the boot. Two drains per boot
    # are affordable; the loop is not.
    upnow=$(cut -d' ' -f1 /proc/uptime 2>/dev/null | cut -d. -f1)
    if [ ! -e /data/nexus-sysserver2.done ] && [ -e /data/nexus-sysserver.done ] \
            && [ "$i" -ge 8 ]; then
        touch /data/nexus-sysserver2.done
        timeout 45 logcat -d -v epoch -t 8000 2>&1 | grep -v 'NEXUS_' > /data/nexus-sysserver2.log || true
        echo "NEXUS_SYSSERVER2 lines=$(wc -l < /data/nexus-sysserver2.log)" >> /data/nexus-collector-kmsg.log
        # RenderEngine's 'EGL information' line is the gralloc-ready marker the
        # boot verifier greps for in the serial; the SwiftShader, gralloc and
        # hwcomposer tags are the same story for the display pipeline. They
        # get their own dedicated mirror: a shared tail lets thousands of late
        # system_server dexopt lines crowd the early graphics lines out.
        grep -iE 'RenderEngine|EGL information|SwiftShader|gralloc|hwcomposer|hwc-drm|allocator|GbmGralloc' \
            /data/nexus-sysserver2.log | cut -c1-150 | tail -30 \
            | sed 's/^/NEXUS_GFXLOG /' >> /data/nexus-collector-kmsg.log
        grep -iE 'system_server|SystemServer|dex2oat|FATAL|Zygote|ActivityManager' \
            /data/nexus-sysserver2.log | cut -c1-150 | tail -30 \
            | sed 's/^/NEXUS_SYSSERVER2 /' >> /data/nexus-collector-kmsg.log
        echo "NEXUS_LOGSPAN first=$(head -1 /data/nexus-sysserver2.log | cut -c1-19) \
last=$(tail -1 /data/nexus-sysserver2.log | cut -c1-19)" >> /data/nexus-collector-kmsg.log
    fi
    # Ask ART itself where the framework is. `kill -3` makes the target dump
    # every thread's Java stack to its own log (/data/anr/traces.txt on this
    # image), which is the one thing no passive probe has been able to show: a
    # boot that is merely slow and a boot that is blocked on a binder call look
    # identical from outside, and the difference decides whether the fix is a
    # property or a missing service. ART handles SIGQUIT even when the process is
    # not debuggable, and it needs no tool on the image, which is why this is
    # used instead of a stack sampler that would have to be shipped.
    #
    # Taken twice: once while the package scan owns the boot, and once late. A
    # dump is expensive and perturbs what it measures, so twice is the budget.
    sp_dump=$(pidof system_server 2>/dev/null | cut -d' ' -f1)
    # Invasive early ART traces are disabled unless explicitly opted in.
    if [ -n "$sp_dump" ] && grep -qw nexus.watchdog_stack_diagnostic=1 /proc/cmdline; then
        # Ticks are counted from the diary starting, but what matters is how long
        # system_server has been alive: the busy window is 18-30 s after it
        # appears, and every fixed tick number missed it by 8-9 ticks because the
        # diary starts before init reaches the framework. Measured: zygote64 at
        # 54.7% CPU and no dex2oat at all at tick 15, with the phase counter
        # stopped at StartInstaller.
        for when in 2 5 9; do
            if [ ! -e /data/nexus-ssborn ]; then
                date +%s > /data/nexus-ssborn 2>/dev/null
            fi
            born=$(cat /data/nexus-ssborn 2>/dev/null)
            age=$(( $(date +%s) - ${born:-0} ))
            # 18, 30 and 60 s into the framework's life.
            need=$(( when == 2 ? 18 : (when == 5 ? 30 : 60) ))
            if [ "$age" -ge "$need" ] && [ ! -e /data/nexus-dump-$when.done ]; then
                touch /data/nexus-dump-$when.done
                rm -f /data/anr/traces.txt 2>/dev/null
                kill -3 "$sp_dump" 2>/dev/null
                # The dump is written asynchronously and is large; give it time
                # and then take only the main thread's frames plus the top of the
                # file, which is where ART puts the timestamp and the reason.
                n=0
                while [ $n -lt 12 ] && [ ! -s /data/anr/traces.txt ]; do
                    sleep 1
                    n=$((n+1))
                done
                echo "NEXUS_USTACK when=$when pid=$sp_dump bytes=$(wc -c < /data/anr/traces.txt 2>/dev/null) wait=$n" >> /data/nexus-collector-kmsg.log
                cp /data/anr/traces.txt /data/nexus-ustack-$when.txt 2>/dev/null || true
                # The "main" thread is the one that runs startOtherServices and
                # finishBooting, so its frames are the whole question. ART writes
                # it as: "main" prio=5 tid=1 <state> then at/  - frames.
                awk '/^"main"/{f=1} f{print; c++} c>28{exit}' \
                    /data/nexus-ustack-$when.txt 2>/dev/null \
                    | cut -c1-150 | sed "s/^/NEXUS_UMAIN$when /" >> /data/nexus-collector-kmsg.log
                # Every distinct Java frame the process is sitting in, so a
                # blocked service is visible even when it is not main.
                grep -hoE 'at (android|com|java)\.[A-Za-z0-9_.$]+\.[A-Za-z0-9_$]+' \
                    /data/nexus-ustack-$when.txt 2>/dev/null | sort | uniq -c | sort -rn \
                    | head -12 | cut -c1-140 | sed "s/^/NEXUS_WHERE$when /" >> /data/nexus-collector-kmsg.log
                # Native frames matter too: a thread parked in a binder ioctl is
                # waiting on another process, not spinning.
                grep -hE 'native: #0[0-4] ' /data/nexus-ustack-$when.txt 2>/dev/null \
                    | cut -c1-140 | sort | uniq -c | sort -rn | head -8 \
                    | sed "s/^/NEXUS_UNATIVE$when /" >> /data/nexus-collector-kmsg.log
            fi
        done
    fi
    # A third drain late in the boot, counted rather than read: by then the
    # package scan is the whole boot, and the tag histogram says what it is
    # spending the vCPUs on. One drain per 300 s is affordable; a loop is not.
    if [ ! -e /data/nexus-sysserver3.done ] && [ "$i" -ge 15 ]; then
        touch /data/nexus-sysserver3.done
        timeout 45 logcat -d -v epoch -t 8000 2>&1 | grep -v 'NEXUS_' > /data/nexus-sysserver3.log || true
        echo "NEXUS_SYSSERVER3 lines=$(wc -l < /data/nexus-sysserver3.log) \
retries=$(grep -c 'Could not find' /data/nexus-sysserver3.log)" >> /data/nexus-collector-kmsg.log
        # Who is holding the locks the boot is waiting on. The framework does not
        # name the monitor it is blocked on until it is already dead, but ART
        # logs every long contention with the owning thread and frame, and that
        # pair of names decides whether the stall is a deadlock or a vCPU
        # shared with dex2oat.
        grep -hE 'Long monitor contention with owner' /data/nexus-sysserver3.log \
            2>/dev/null | sed 's/.*owner \([^(]*([0-9]*)\) at /owner=\1 at /' \
            | sort | uniq -c | sort -rn | head -8 | cut -c1-170 \
            | sed 's/^/NEXUS_SS_MONITOR /' >> /data/nexus-collector-kmsg.log
        awk '{print $5}' /data/nexus-sysserver3.log | sort | uniq -c | sort -rn \
            | head -8 | sed 's/^/NEXUS_BUSY /' >> /data/nexus-collector-kmsg.log
        # Why system_server died, if it did: zygote kills itself with SIGKILL
        # when its child dies, and init then restarts the whole framework, so
        # this one line names the cause of an otherwise silent restart loop.
        grep -hE 'Zygote failed to write|Exit zygote because|WATCHDOG KILLING|Blocked in|Watchdog:     at|FATAL EXCEPTION|Process .* has died' \
            /data/nexus-sysserver.log /data/nexus-sysserver2.log /data/nexus-sysserver3.log \
            | cut -c1-165 | head -26 | sed 's/^/NEXUS_DEATH /' >> /data/nexus-collector-kmsg.log
        grep -E 'SystemServerTiming|PackageManager' /data/nexus-sysserver3.log \
            | cut -c1-140 | tail -14 | sed 's/^/NEXUS_SYSSERVER3 /' >> /data/nexus-collector-kmsg.log
        # Why an app that mattered died, in full. The previous drain emitted only
        # the `FATAL EXCEPTION` header line, which names the failure without
        # naming the cause; the frames that follow it are the whole answer.
        grep -A14 -E 'FATAL EXCEPTION' /data/nexus-sysserver3.log \
            | cut -c1-190 | head -60 | sed 's/^/NEXUS_EXCEPTION /' >> /data/nexus-collector-kmsg.log
        grep -E 'Displayed |Starting phase 1000' /data/nexus-sysserver3.log \
            | cut -c1-170 | head -8 | sed 's/^/NEXUS_MILESTONE /' >> /data/nexus-collector-kmsg.log
        # A `verify` filter never creates a compiler thread, so the crash means
        # some caller passes its own filter. installd logs the real command line.
        grep -oE -- '--compiler-filter=[a-z-]+' /data/nexus-sysserver3.log | sort -u \
            | sed 's/^/NEXUS_DEXOPT_FILTER /' >> /data/nexus-collector-kmsg.log
        # NEXUS_BUSY counts log tags, which says who is logging but not who is
        # running. The watchdog kills system_server after 60 s of a blocked
        # thread, so the question behind every restart is simply what is using
        # both vCPUs. This is the guest's own answer, taken once at 900 s.
        # Every declared-but-unserviceable HAL is the same failure mode as the
        # sensors one: hwservicemanager retries an interface whose service exits,
        # and any framework client that blocks on it inherits a 60 s watchdog
        # death. Count them by interface so the next one is visible instead of
        # inferred.
        grep -hoE "Could not find '[^']*'" /data/nexus-sysserver.log \
            /data/nexus-sysserver2.log /data/nexus-sysserver3.log 2>/dev/null \
            | sed "s/Could not find '//;s/'$//" | sort | uniq -c | sort -rn \
            | head -10 | sed 's/^/NEXUS_UNSERVICED /' >> /data/nexus-collector-kmsg.log
        # A service that starts and exits on its own is the other half of the
        # same problem, and init records it verbatim.
        grep -hoE "Service '[^']*' .pid [0-9]+. exited with status [0-9]+" \
            /data/nexus-sysserver.log 2>/dev/null \
            | sed 's/ (pid [0-9]*)//' | sort | uniq -c | sort -rn | head -8 \
            | sed 's/^/NEXUS_EXITED /' >> /data/nexus-collector-kmsg.log
        # The complete inventory of HALs nobody serves, taken from the one
        # source that knows: hwservicemanager's own answers to init's
        # ctl.interface_start. Every entry here is a blocking lookup waiting to
        # become the watchdog's next victim, so the full list is printed rather
        # than a truncated count -- this is the sweep the fix works from.
        cat /data/nexus-sysserver.log /data/nexus-sysserver2.log 2>/dev/null \
            | grep -hoE "Could not find '[^']*'" | sed "s/Could not find '//;s/'$//" \
            | sort -u | sed 's/^/NEXUS_DEAD_HAL /' >> /data/nexus-collector-kmsg.log
        # A service that init started and that then exited is the same failure
        # seen from init's side, and it names the binary that cannot run here.
        cat /data/nexus-sysserver.log /data/nexus-sysserver2.log 2>/dev/null \
            | grep -hoE "Service '[^']*' \(pid [0-9]+\) exited with status [0-9]+" \
            | sed -E "s/Service '([^']*)'.*/\1/" | sort -u \
            | sed 's/^/NEXUS_DEAD_SERVICE /' >> /data/nexus-collector-kmsg.log
        echo NEXUS_PS_BEGIN >> /data/nexus-collector-kmsg.log
        ps -A -o pid,ppid,stat,pcpu,args 2>/dev/null | sort -k4 -rn | head -12 \
            | cut -c1-150 | sed 's/^/NEXUS_PS /' >> /data/nexus-collector-kmsg.log
        # Which thread holds realtime priority: the kernel logs only "RT
        # throttling activated" and names no task. Scheduling class and rt
        # priority per process, then per-thread CPU, identify the spinner.
        echo "NEXUS_RT runtime_us=$(cat /proc/sys/kernel/sched_rt_runtime_us 2>/dev/null) period_us=$(cat /proc/sys/kernel/sched_rt_period_us 2>/dev/null)" >> /data/nexus-collector-kmsg.log
        # Every thread whose policy is not SCHED_OTHER (0), read from its own
        # stat: field 40 is rt_priority and field 41 the policy. Fields after
        # the parenthesised comm start at field 3, so field n is ${n-2}.
        for tstat in /proc/[0-9]*/task/[0-9]*/stat; do
            read -r tline < "$tstat" 2>/dev/null || continue
            tcomm=${tline#*(}; tcomm=${tcomm%%) *}
            tpol_rest=${tline##*) }
            set -- $tpol_rest
            if [ "${39:-0}" != 0 ] 2>/dev/null; then
                echo "NEXUS_RT_THREAD tid=$(echo "$tstat" | cut -d/ -f5) comm=$tcomm policy=${39} rtprio=${38}" >> /data/nexus-collector-kmsg.log
            fi
        done
        cat /proc/interrupts 2>/dev/null | sed 's/^/NEXUS_IRQ_A /' >> /data/nexus-collector-kmsg.log
        cat /proc/softirqs 2>/dev/null | sed 's/^/NEXUS_SIRQ_A /' >> /data/nexus-collector-kmsg.log
        sleep 5
        cat /proc/interrupts 2>/dev/null | sed 's/^/NEXUS_IRQ_B /' >> /data/nexus-collector-kmsg.log
        cat /proc/softirqs 2>/dev/null | sed 's/^/NEXUS_SIRQ_B /' >> /data/nexus-collector-kmsg.log
        top -H -b -n 2 -d 3 -m 12 2>/dev/null | tail -n 16 | cut -c1-150 | sed 's/^/NEXUS_TOP_H /' >> /data/nexus-collector-kmsg.log
        # Route B: the watchdog's dump and the main buffer are kept on /data,
        # where the disposable snapshot can be read after the VM stops. The
        # full text never goes to serial: the engine fails a run past its
        # 1 MB UART limit, so kmsg gets only the matching lines.
        cat /data/anr/traces.txt 2>/dev/null > /data/nexus-ps-traces.txt || true
        logcat -d -b main -t 5000 2>/dev/null > /data/nexus-ps-main.txt || true
        grep -hE 'WATCHDOG|Blocked in' /data/nexus-ps-main.txt /data/nexus-ps-traces.txt 2>/dev/null \
            | cut -c1-170 | head -12 | sed 's/^/NEXUS_PS_WD /' >> /data/nexus-collector-kmsg.log
        echo NEXUS_PS_END >> /data/nexus-collector-kmsg.log
        # The watchdog's own dump names every thread and where it is blocked,
        # but it goes to DropBox and /data/anr, and on this image DropBox starts
        # yet never commits the entry, so /data/anr/traces.txt is never written.
        # The whole log is kept to /data (the artifact uploader reads it) and the
        # blocked threads are mirrored to the kernel console.
        grep -E 'WATCHDOG KILLING|Blocked in|Watchdog:     at ' \
            /data/nexus-sysserver.log /data/nexus-sysserver2.log /data/nexus-sysserver3.log \
            2>/dev/null > /data/nexus-watchdog.log || true
        echo "NEXUS_WATCHDOG lines=$(wc -l < /data/nexus-watchdog.log 2>/dev/null || echo 0)" >> /data/nexus-collector-kmsg.log
        # The thread names the watchdog reports for are the ones that matter:
        # main, android.fg, android.ui, and the AMS/WMS handlers.
        grep -E 'Blocked in .*(main|android\.fg|android\.ui|ActivityManager|WindowManager)' \
            /data/nexus-watchdog.log 2>/dev/null | cut -c1-190 | tail -6 \
            | sed 's/^/NEXUS_BLOCKED /' >> /data/nexus-collector-kmsg.log
        grep -E 'Watchdog:     at ' /data/nexus-watchdog.log 2>/dev/null \
            | cut -c1-150 | head -22 | sed 's/^/NEXUS_STACK /' >> /data/nexus-collector-kmsg.log
        # A live stack of every thread in the framework is stronger evidence
        # than a Watchdog frame when the framework is alive but stuck, so it is
        # taken once, from the kernel, which cannot itself block on the JVM.
        sp_now=$(pidof system_server 2>/dev/null | cut -d' ' -f1)
        if [ -n "$sp_now" ] && [ ! -e /data/nexus-stack.done ]; then
            touch /data/nexus-stack.done
            for t in /proc/$sp_now/task/*; do
                comm=$(cat $t/comm 2>/dev/null)
                state=$(cut -d' ' -f3 $t/stat 2>/dev/null)
                case "$comm" in
                    main|android.fg|android.ui|Binder*|Watchdog*|ActivityManager*|WindowManager*)
                        wchan=$(cat $t/wchan 2>/dev/null)
                        echo "NEXUS_TSTACK $comm state=$state wchan=$wchan" >> /data/nexus-collector-kmsg.log ;;
                esac
            done
        fi
        echo "NEXUS_PROCS total=$(ls /proc | grep -c '^[0-9]') \
running=$(ps -A -o stat 2>/dev/null | grep -c '^[RD]')" >> /data/nexus-collector-kmsg.log
    fi
    # A native crash in system_server prints its backtrace to the crash buffer
    # and never to /data (tombstones are not written on this image), so the
    # frames have to be read while the tracer's record is still in memory. The
    # last boot died in `NDK MediaCodec_` at fault addr 0x0 during framework
    # start-up, so this mirrors the newest native crash once, and only once so
    # the log does not fill with the same trace every tick.
    if [ ! -e /data/nexus-crash.done ]; then
        timeout 10 logcat -b crash -d -v brief 2>/dev/null > /data/nexus-crash.buf || true
        if grep -qE 'Fatal signal|SIGSEGV|SIGABRT' /data/nexus-crash.buf; then
            grep -E 'Fatal signal|signal [0-9]+|backtrace:|#0[0-9]|pid: [0-9]+, tid: [0-9]+' \
                /data/nexus-crash.buf | cut -c1-190 | head -45 \
                | sed 's/^/NEXUS_CRASH_FRAME /' >> /data/nexus-collector-kmsg.log
            # The signal line names the thread and the fault; the frames name the
            # code. Both are needed to tell a stale null handle from a bad ABI.
            grep -E 'Fatal signal' /data/nexus-crash.buf | cut -c1-190 \
                | sed 's/^/NEXUS_CRASH_SIGNAL /' >> /data/nexus-collector-kmsg.log
            touch /data/nexus-crash.done
        fi
    fi
    if [ $booted -eq 0 ]; then
        if [ "$(getprop sys.boot_completed)" = "1" ]; then
            booted=1
            echo NEXUS_HOME_READY
            echo NEXUS_HOME_READY >/dev/kmsg
            echo "<6>NEXUS_FRESH_BOOT_COMPLETED boot_id=$boot_id sys.boot_completed=1 system_server=$(pidof system_server)" > /dev/kmsg
            # Read-only setting observation is independent of user unlock and
            # does not change the setting or the desktop acceptance criteria.
            (
                echo "NEXUS_POSTBOOT_SETTINGS_BEGIN boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime)"
                value=$(timeout 12 settings get global window_animation_scale 2>&1); rc=$?
                verified=false
                [ "$rc" = 0 ] && [ "$value" = 0.0 ] && verified=true
                echo "NEXUS_POSTBOOT_SETTING name=window_animation_scale rc=$rc value=$value verified=$verified uptime=$(cut -d' ' -f1 /proc/uptime)"
                packages=$(timeout 15 pm list packages -d --user 0 2>&1); pm_rc=$?
                latin_disabled=unknown
                if [ "$pm_rc" = 0 ]; then
                    latin_disabled=false
                    printf '%s\n' "$packages" | grep -qx 'package:com.android.inputmethod.latin' && latin_disabled=true
                fi
                echo "NEXUS_POSTBOOT_LATINIME_DISABLED rc=$pm_rc value=$latin_disabled uptime=$(cut -d' ' -f1 /proc/uptime)"
            ) > /data/nexus-postboot-settings.log 2>&1 &
            # Post-boot PID observations continue even after the pre-boot diary
            # stops checking process death. A sample is not proof of continuity.
            (
                echo "NEXUS_POSTBOOT_BEGIN boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime)"
                previous=unset
                tick=0
                while [ "$tick" -lt 120 ]; do
                    current=$(pidof system_server 2>/dev/null | tr ' ' ',' | sed 's/,$//')
                    [ -n "$current" ] || current=none
                    if [ "$current" != "$previous" ]; then
                        echo "NEXUS_POSTBOOT_PID_CHANGE uptime=$(cut -d' ' -f1 /proc/uptime) from=$previous to=$current"
                        previous=$current
                    fi
                    echo "NEXUS_POSTBOOT_SAMPLE uptime=$(cut -d' ' -f1 /proc/uptime) system_server=$current boot=$(getprop sys.boot_completed)"
                    # Two bounded checks; Binder response is sampled only and
                    # success does not prove the server remains stable later.
                    if [ "$current" != none ] && { [ "$tick" = 3 ] || [ "$tick" = 12 ]; }; then
                        for service in activity window input; do
                            timeout 5 dumpsys "$service" -h >/dev/null 2>&1
                            echo "NEXUS_POSTBOOT_BINDER service=$service rc=$? uptime=$(cut -d' ' -f1 /proc/uptime) system_server=$(pidof system_server | tr ' ' ',')"
                        done
                    fi
                    sleep 10
                    tick=$((tick + 1))
                done
                echo "NEXUS_POSTBOOT_END uptime=$(cut -d' ' -f1 /proc/uptime)"
            ) > /data/nexus-postboot-monitor.log 2>&1 &
            # This marker is only sys.boot_completed, not a launcher assertion.
            # Collect bounded independent framework observations in the background
            # so an unresponsive binder cannot block this diagnostic loop. These
            # commands observe state; they do not force unlock or start an activity.
            (
                for delay in 0 30; do
                    sleep "$delay"
                    f=/data/nexus-user-home-$delay.log
                    {
                        echo "NEXUS_USER_HOME_SAMPLE boot_id=$boot_id delay=$delay uptime=$(cut -d' ' -f1 /proc/uptime) sys_boot_completed=$(getprop sys.boot_completed) system_server=$(pidof system_server)"
                        for cmd in 'activity users' 'user' 'activity activities' 'window windows' 'mount'; do
                            echo "NEXUS_DUMPSYS_BEGIN $cmd"
                            timeout 15 dumpsys $cmd 2>&1
                            echo "NEXUS_DUMPSYS_END $cmd rc=$?"
                        done
                        # Bounded, sequential probes limit Binder pressure. A
                        # timeout or unsupported subcommand is not an idle state.
                        for cmd in 'window displays' 'window transitions' 'window wallpaper' 'wallpaper'; do
                            echo "NEXUS_FOCUS_WALLPAPER_BEGIN $cmd uptime=$(cut -d' ' -f1 /proc/uptime)"
                            timeout 5 dumpsys $cmd 2>&1
                            echo "NEXUS_FOCUS_WALLPAPER_END $cmd rc=$? uptime=$(cut -d' ' -f1 /proc/uptime)"
                        done
                        echo "NEXUS_IMAGEWALLPAPER_PROCESSES uptime=$(cut -d' ' -f1 /proc/uptime)"
                        ps -A | grep -iE 'systemui|wallpaper' || true
                        echo 'NEXUS_DEVICE_PERMISSIONS_BEGIN'
                        ls -lZ /dev/dri /dev/graphics 2>&1
                        echo "NEXUS_DEVICE_PERMISSIONS_END rc=$?"
                        echo 'NEXUS_RESOLVE_HOME_BEGIN'
                        timeout 15 cmd package resolve-activity --brief --user 0 -a android.intent.action.MAIN -c android.intent.category.HOME 2>&1
                        echo "NEXUS_RESOLVE_HOME_END rc=$?"
                    } > "$f" 2>&1
                done
            ) &
            continue
        fi
        # Until now every diagnostic lived behind the in-loop `if`, so a boot
        # whose framework came up and then died took all of it to the grave: the
        # tick that would have reported the death needed a lagging counter, and
        # /data was never read. The cheap death watch below runs on every tick.
        sp_now=$(pidof system_server 2>/dev/null | cut -d' ' -f1)
        if [ -n "$sp_now" ]; then
            if [ -z "$ss_seen" ]; then
                ss_seen=$sp_now
                echo "NEXUS_SS_SEEN pid=$sp_now uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log
            fi
        elif [ -n "$ss_seen" ]; then
            # It was here and it is not now. Read the buffers once, so the reason
            # is captured before the next restart overwrites it.
            echo "NEXUS_SS_DIED pid=$ss_seen uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log
            # A dead framework answers its own cause before zigote is consulted:
            # DropBox is where a Watchdog or an uncaught exception leaves a file,
            # and `anr` is where a blocked-thread dump lands. Both are cheap to
            # list and they name the death even when logcat has already been
            # recycled by the restart cascade.
            for d in /data/system/dropbox /data/anr /data/tombstones; do
                echo "NEXUS_DEATH_DIR $d files=$(ls $d 2>/dev/null | wc -l) \
newest=$(ls -t $d 2>/dev/null | head -1)" >> /data/nexus-collector-kmsg.log
            done
            grep -hoE '(Watchdog|WATCHDOG KILLING|Blocked in [^ ]+|FATAL EXCEPTION|SystemServer.*exit)' \
                /data/system/dropbox/* /data/anr/* 2>/dev/null \
                | sort -u | cut -c1-150 | head -12 | sed 's/^/NEXUS_DEATH_CAUSE /' >> /data/nexus-collector-kmsg.log
            # The watchdog's own dump names the blocked thread and the frame it
            # is stuck in; DropBox never commits it on this image, but the same
            # text is written to /data/anr and to logcat. Both are read here,
            # because that stack is the difference between "the boot is slow"
            # and "this call never returns".
            timeout 20 logcat -d -v brief -t 6000 2>/dev/null \
                | grep -A14 'WATCHDOG KILLING' | cut -c1-190 | head -20 \
                | sed 's/^/NEXUS_WATCHDOG_FRAME /' >> /data/nexus-collector-kmsg.log
            anr=$(ls -t /data/anr/anr_* 2>/dev/null | head -1)
            if [ -n "$anr" ]; then
                echo "NEXUS_ANR_FILE ${anr} lines=$(wc -l < $anr)" >> /data/nexus-collector-kmsg.log
                head -6 "$anr" | cut -c1-170 | sed 's/^/NEXUS_ANR /' >> /data/nexus-collector-kmsg.log
                # The blocked thread's stack, from its name to the first blank
                # line, is the whole answer.
                sed -n '/^"main"/,/^$/p' "$anr" | cut -c1-170 | head -26 \
                    | sed 's/^/NEXUS_ANR_MAIN /' >> /data/nexus-collector-kmsg.log
            fi
            timeout 20 logcat -b crash -d -v brief 2>/dev/null > /data/nexus-crash2.buf || true
            grep -E 'Fatal signal|Abort message|backtrace:|#0[0-9]|pid: [0-9]+, tid: [0-9]+' \
                /data/nexus-crash2.buf | cut -c1-190 | head -40 \
                | sed 's/^/NEXUS_SS_CRASH /' >> /data/nexus-collector-kmsg.log
            # Zygote's own account of the death, and the line that explains the
            # SIGKILL on it: Init.kt's zygote child-death path logs
            # `Exit zygote because system server (pid N) has terminated
            # unexpectedly`, then zygote kills itself. That line is in logcat
            # only, so without this grep the kill looks unexplained.
            timeout 25 logcat -d -v brief -t 6000 2>/dev/null \
                | grep -E 'FATAL|Fatal signal|WATCHDOG|Abort message|SystemServer|died|has terminated|Exit zygote|Sending signal' \
                | cut -c1-190 | tail -25 | sed 's/^/NEXUS_SS_LAST /' >> /data/nexus-collector-kmsg.log
            # WatchdogDiagnostics writes the annotated frames to logcat's
            # system buffer one line at a time. The generic -A14 capture above
            # mixes unrelated tags and cuts off the actual stack. Filter by the
            # Watchdog tag first, then capture the main trace and its frames.
            timeout 25 logcat -b system -d -v brief -t 12000 2>/dev/null \
                | grep -E '^[A-Z]/Watchdog[[:space:]]*\(' \
                > /data/nexus-watchdog-system.log || true
            awk '/main (annotated )?stack trace:/{capture=1; count=0} \
                 capture {print; count++} \
                 capture && (/\*\*\* GOODBYE/ || count>=65){capture=0}' \
                /data/nexus-watchdog-system.log \
                | cut -c1-220 | sed 's/^/NEXUS_WATCHDOG_MAIN /' >> /data/nexus-collector-kmsg.log
            # Android 11 creates multiple anr_* files: the newest can be only
            # waiting channels, so look in every recent file for a Java main.
            # A missing stack remains missing evidence, not a guessed blocker.
            for trace in $(ls -t /data/anr/anr_* 2>/dev/null | head -8); do
                if grep -q '^"main"' "$trace"; then
                    echo "NEXUS_WATCHDOG_ANR_SOURCE $trace" >> /data/nexus-collector-kmsg.log
                    awk '/^"main"/{capture=1; count=0} capture {print; count++} \
                         capture && (count>=45 || /^$/){exit}' "$trace" \
                        | cut -c1-220 | sed 's/^/NEXUS_WATCHDOG_ANR_MAIN /' >> /data/nexus-collector-kmsg.log
                    break
                fi
            done
            touch /data/nexus-ss-died.done
            ss_seen=
        fi
        # The framework's *parent* can also be the one that dies. On the last
        # boot zygote was SIGKILLed while system_server was still alive and
        # working (StartPackageManagerService had just taken 82 s), and init
        # then restarted the whole framework for no reason the console records.
        # Watch zygote itself, and when its pid changes, read what zygote said
        # about itself: its own tag, on its own buffer, which is where a
        # self-inflicted kill or a parent-side timeout is written down.
        zy_now=$(pidof zygote64 2>/dev/null | cut -d' ' -f1)
        [ -z "$zy_now" ] && zy_now=$(pidof zygote 2>/dev/null | cut -d' ' -f1)
        if [ -n "$zy_seen" ] && [ "$zy_now" != "$zy_seen" ]; then
            echo "NEXUS_ZYGOTE_DIED pid=$zy_seen now=${zy_now:-none} \
sysserver=$(pidof system_server 2>/dev/null | cut -d' ' -f1) \
uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log
            timeout 25 logcat -d -v brief -t 8000 2>/dev/null \
                | grep -E 'Zygote|zygote' \
                | grep -vE 'Could not find' | cut -c1-190 | tail -18 \
                | sed 's/^/NEXUS_ZYGOTE_LAST /' >> /data/nexus-collector-kmsg.log
            timeout 20 logcat -b crash -d -v brief 2>/dev/null \
                | grep -E 'Fatal signal|Abort message' | cut -c1-190 | tail -6 \
                | sed 's/^/NEXUS_ZYGOTE_CRASH /' >> /data/nexus-collector-kmsg.log
        fi
        [ -n "$zy_now" ] && zy_seen=$zy_now
        # Two bounded mid-boot snapshots of the DRM clients table and the
        # master matrix. The post-fs-data window proves master free and the
        # late hotplug run proved it held, but that collector's schedule is
        # unreliable under vCPU starvation; the diary tick demonstrably runs
        # through the whole boot. Tick 12 lands near composer start, tick 24
        # after its null-display decision; the clients table names the holder
        # by pid and command.
        if [ "$i" = 12 ] || [ "$i" = 24 ]; then
            if [ ! -d /sys/kernel/debug/dri/0 ]; then
                mount -t debugfs debugfs /sys/kernel/debug 2>/dev/null
            fi
            echo "<6>NEXUS_DIARY_DRM_CLIENTS tick=$i" >> /data/nexus-collector-kmsg.log 2>/dev/null
            sed 's/^/<6>/' /sys/kernel/debug/dri/0/clients >> /data/nexus-collector-kmsg.log 2>/dev/null
            timeout 15 /vendor/bin/nexus-drm-probe --master-matrix > "/data/nexus-master-matrix-diary-$i.tmp" 2>&1
            sed 's/^/<6>/' "/data/nexus-master-matrix-diary-$i.tmp" >> /data/nexus-collector-kmsg.log 2>/dev/null
            rm -f "/data/nexus-master-matrix-diary-$i.tmp"
        fi
        # The JIT-keep shim logs under its own tag, which none of the greps in
        # this loop match, so until now no boot could show whether the preload
        # reached a process at all (every boot read "0 NEXUS_JITKEEP" and that
        # meant nothing). Two one-shot captures, one early and one after the
        # launcher has had time to start, name every process that loaded the
        # shim and what it did.
        # Logcat-independent proof that the JIT-keep preload is in effect. Read
        # the live processes directly: the environment each one was started
        # with, and whether the shim library is mapped into it. The logcat
        # capture reported zero lines in every boot, which could not tell "the
        # shim is not loaded" from "the capture did not read the log", and the
        # SurfaceFlinger crash frame (pc in [anon:libc_malloc]) suggests the
        # munmap guard was absent in that process.
        case "$i" in
            3|12|30|60)
                jk_lib=no
                if [ -r /system/lib64/libnexus_jit_keep.so ]; then jk_lib=yes; fi
                jk_log=$(timeout 10 logcat -d -t 300 2>/dev/null | wc -l)
                echo "NEXUS_JITKEEP_PROBE tick=$i staged=$jk_lib logcat_lines=$jk_log" >> /data/nexus-collector-kmsg.log
                for jk_name in surfaceflinger zygote64 droid.launcher3; do
                    for jk_pid in $(pidof $jk_name); do
                        jk_env=$(grep -a -o 'LD_PRELOAD=[^[:cntrl:]]*' /proc/$jk_pid/environ 2>/dev/null | head -1 | cut -c1-200)
                        jk_maps=$(grep -c nexus_jit_keep /proc/$jk_pid/maps 2>/dev/null || true)
                        echo "NEXUS_JITKEEP_PROBE tick=$i proc=$jk_name pid=$jk_pid maps=$jk_maps env=[$jk_env]" >> /data/nexus-collector-kmsg.log
                    done
                done
                ;;
        esac
        # What the framework is doing, sampled while it is alive: the tail of the
        # main buffer names the last thing that happened, which is what a boot
        # that dies without a crash report has to be diagnosed from.
        # Budget: a `logcat -d -t 4000` costs ~35 s of guest time on two
        # vCPUs (see below), so running three of them every minute
        # livelocked the box against system_server and starved the
        # watchdog into killing the framework long after boot had
        # completed (boots AL/AR/AS/AV). The heavy dumps now run every
        # sixth tick with tighter tails; the cheap step line stays on
        # every third tick.
        if [ -n "$sp_now" ] && [ $((i % 3)) -eq 0 ]; then
            echo "NEXUS_SS_ALIVE pid=$sp_now uptime=$(cut -d' ' -f1 /proc/uptime)" >> /data/nexus-collector-kmsg.log
            # `-t 400` over the main buffer is a small fraction of a tick and
            # names the phase startOtherServices reached.
            timeout 15 logcat -d -v brief -t 400 2>/dev/null \
                | grep -oE 'SystemServerTiming\([^)]*\): [A-Za-z_0-9]+' \
                | sed 's/.*: //' | tail -6 | tr '\n' ' ' \
                | sed 's/^/NEXUS_SS_STEP /' >> /data/nexus-collector-kmsg.log
        fi
        if [ -n "$sp_now" ] && [ $((i % 6)) -eq 0 ]; then
            # A full `logcat -d` costs about 35 s of guest time under this load,
            # which is a third of a tick and more than the framework can spare.
            # One narrow dump answers the only question that matters -- how far
            # startOtherServices got and what it is waiting on -- for a fraction
            # of that. `-t` bounds it from the tail so a growing buffer does not
            # grow the cost.
            timeout 20 logcat -d -v brief -t 1200 2>/dev/null \
                | grep -E 'SystemServerTiming|Start[A-Z][A-Za-z]+(Service|Manager)|Watchdog|Blocked in|SystemServer: ' \
                | cut -c1-150 | tail -12 | sed 's/^/NEXUS_SS_PHASE /' >> /data/nexus-collector-kmsg.log
            # A watchdog warning names the one subsystem that blocks the
            # framework, and it is cheap to ask for by name. WAITED_HALF means
            # half of the (multiplied) timeout has already gone by, so this line
            # arrives before the kill, while a stack can still be taken.
            timeout 20 logcat -d -v brief -t 1200 2>/dev/null \
                | grep -E 'WAITED_HALF|Watchdog.*(Blocked|blocked)|Watchdog: ' \
                | cut -c1-190 | tail -10 | sed 's/^/NEXUS_WATCHDOG /' >> /data/nexus-collector-kmsg.log
            # PackageManager is where a privileged-permission abort happens; its
            # last words are worth their own line, before the abort.
            timeout 20 logcat -d -v brief -t 1200 2>/dev/null \
                | grep -E 'PackageManager|privapp|Priv-app|permission' \
                | cut -c1-150 | tail -8 | sed 's/^/NEXUS_SS_PKG /' >> /data/nexus-collector-kmsg.log
            # RenderEngine's GL report is the gralloc-ready evidence the
            # checkpoint greps the serial for. Its line is printed once at
            # SurfaceFlinger start, so the big tail-window dumps scroll it
            # away and the full dump loses to its own timeout under churn
            # load; a tag-filtered scan reads the ring and prints only the
            # report lines, which survives the load.
            timeout 15 logcat -d -v brief -s RenderEngine:V EGL-SW:V SwiftShader:V 2>/dev/null \
                | grep -aiE 'OpenGL ES informations|EGL information|SwiftShader' \
                | cut -c1-160 | tail -4 | sed 's/^/NEXUS_RENGINE /' >> /data/nexus-collector-kmsg.log
            # The harness stops the guest the moment the serial shows the
            # launcher displaying, which is what freezes the scanout on a
            # drawn desktop instead of a post-churn black screen. The
            # Displayed line lives on ActivityTaskManager's tag, which no
            # other serial dump carries; a one-line tag-filtered scan is
            # the same cheap pattern as the RenderEngine scan above.
            timeout 12 logcat -d -v brief -s ActivityTaskManager:V 2>/dev/null \
                | grep -m1 'Displayed com.android.launcher3' \
                | cut -c1-160 | sed 's/^/NEXUS_LAUNCHER_DISPLAYED /' >> /data/nexus-collector-kmsg.log
        fi
        continue
    fi
    # Post-boot the diary can afford the expensive part: the framework's own
    # timeline is the answer to "how far did it get", so it is captured whole.
    for p in ro.hardware.hwcomposer ro.hardware.gralloc ro.hardware.egl \
             ro.build.display.id ro.product.brand ro.custom.version ro.product.cpu.abilist; do
        echo "NEXUS_PROPERTY $p=$(getprop $p)" >> /data/nexus-collector-kmsg.log
    done
    for nexus_rc in /vendor/etc/init/android.hardware.graphics.allocator@2.0-service.rc /vendor/etc/init/android.hardware.graphics.composer@2.1-service.rc /system/etc/init/surfaceflinger.rc; do
      if [ -f "$nexus_rc" ]; then
        echo "<6>NEXUS_RC_PRELOAD rc=$nexus_rc preload=$(grep -c LD_PRELOAD "$nexus_rc" 2>/dev/null) windowed=$(grep -c NEXUS_GUARD_MODE "$nexus_rc" 2>/dev/null)" >> /data/nexus-collector-kmsg.log
      else
        echo "<6>NEXUS_RC_PRELOAD rc=$nexus_rc absent" >> /data/nexus-collector-kmsg.log
      fi
    done
    ls -lZ /dev/dri /dev/input /dev/binder /dev/hwbinder /dev/vndbinder /dev/ashmem
    echo "NEXUS_SAMPLE $i" >> /data/nexus-collector-kmsg.log
    timeout 20 logcat -d -v brief 'SystemServer:*' 'ActivityManager:*' \
        'ActivityTaskManager:*' 'WindowManager:*' 'PackageManager:*' 'Launcher3:*' \
        'Zygote:*' 'SurfaceFlinger:*' 'Composer:*' 'RenderEngine:*' 'EGL-SW:*' '*:F' '*:E' 2>&1 | tail -400
    timeout 15 logcat -d -v brief -s RenderEngine:V EGL-SW:V SwiftShader:V 2>/dev/null \
        | grep -aiE 'OpenGL ES informations|EGL information|SwiftShader' \
        | cut -c1-160 | tail -4 | sed 's/^/NEXUS_RENGINE /'
done
echo NEXUS_GRAPHICS_DIAG_END
'''


DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'
TYPE = re.compile(r'Type:\s*(\w+)')
LINK = re.compile(r'Fast link dest:\s*"([^"]+)"')


def _stat_text(image, guest):
    """`debugfs stat` output for one path, or '' when the path is not there.

    debugfs exits non-zero for a missing path *and* for some parseable answers,
    so stdout decides: an `Inode:` line means the entry exists.
    """
    proc = subprocess.run([DEBUGFS, '-R', 'stat ' + guest, str(image)], capture_output=True,
                          text=True, timeout=300, stdin=subprocess.DEVNULL)
    return proc.stdout if 'Inode:' in proc.stdout else ''


def kind(image, guest):
    text = _stat_text(image, guest)
    if not text:
        return 'absent'
    match = TYPE.search(text)
    if not match:
        return 'other'
    if match.group(1) == 'symlink':
        link = LINK.search(text)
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


# Layers 2 and 3 of the debloat live in debloat.py because the system image has
# the same feature XMLs and most of the APKs, and one rule must govern both.
_DEBLOAT = Path(__file__).resolve().parent / 'debloat.py'
_spec = importlib.util.spec_from_file_location('nexus_debloat', _DEBLOAT)
_debloat = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_debloat)
parse_ls_p = _debloat.parse_ls_p
list_dir = _debloat.list_dir
find_removals = _debloat.find_removals
remove_tree = _debloat.remove_tree

# SwiftShader's blocking IMapper 4.0 getService call site is patched in the
# vendor image; the shared implementation lives in its own tool for testing.
_SWIFTSHADER = Path(__file__).resolve().parent / 'patch_swiftshader_gralloc_ctor.py'
_swiftshader_spec = importlib.util.spec_from_file_location('patch_swiftshader_gralloc_ctor', _SWIFTSHADER)
_gralloc_ctor_mod = importlib.util.module_from_spec(_swiftshader_spec)
_swiftshader_spec.loader.exec_module(_gralloc_ctor_mod)
patch_swiftshader_getservice_stub = _gralloc_ctor_mod.patch_swiftshader_getservice_stub
unwanted_feature_file = _debloat.unwanted_feature_file
unwanted_app_dir = _debloat.unwanted_app_dir
# Re-exported so the staging tool's own surface still names the lists it applies.
UNWANTED_APPS = _debloat.UNWANTED_APPS
KEPT_APPS = _debloat.KEPT_APPS
PERMISSION_DIRS = _debloat.PERMISSION_DIRS
APP_DIRS = _debloat.APP_DIRS
def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda: f.read(1024*1024), b''): h.update(b)
    return h.hexdigest()


REMOVED_CONFIG_PROPERTIES = frozenset({
    'config.disable_location', 'config.disable_telephony',
    'config.disable_cameraservice', 'config.disable_bluetooth',
})


def strip_disabled_properties(lines):
    """Remove active occurrences, including duplicates; retain comments."""
    return [line for line in lines if not (
        '=' in line and not line.lstrip().startswith('#') and
        line.split('=', 1)[0].strip() in REMOVED_CONFIG_PROPERTIES)]


def properties(data):
    text=data.decode('utf-8')
    if '\0' in text: raise ValueError('invalid property file')
    lines=strip_disabled_properties(text.splitlines()); found=set(); result=[]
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


UNSERVICEABLE_HAL = re.compile(rb'<hal\b[^>]*>.*?</hal>', re.S)
# Declared HALs whose implementations cannot run in this container, so the
# frameworks that wait on them block instead of degrading. Each is dropped from
# the manifest rather than left declared: a declared-but-absent service is what
# makes a client wait, and AOSP treats an undeclared HAL as "the device has
# none", which every one of these callers already handles.
#
# sensors   - the HAL exits at once; SensorService's client-side wait is 60 s
#             (SensorManager::assertStateLocked) and ends in LOG_ALWAYS_FATAL.
# camera    - the provider exits with status 1 and cameraserver loops.
# radio     - no modem behind it; this is a gaming/WebView image, not a phone.
# bluetooth - no controller; the stack would retry forever.
# gnss/nfc/biometrics/ir/vibrator/thermal/vr - no hardware, and each one either
#             blocks a framework thread or spins a service for nothing.
UNSERVICEABLE_NAMES = (
    b'android\\.hardware\\.sensors',
    b'android\\.hardware\\.camera\\.provider',
    b'android\\.hardware\\.radio(\\.[a-z]+)?',
    b'android\\.hardware\\.bluetooth(\\.[a-z]+)?',
    b'android\\.hardware\\.gnss',
    b'android\\.hardware\\.nfc',
    b'android\\.hardware\\.biometrics\\.[a-z]+',
    b'android\\.hardware\\.ir',
    b'android\\.hardware\\.vibrator',
    b'android\\.hardware\\.thermal',
    b'android\\.hardware\\.vr',
)
UNSERVICEABLE_NAME = re.compile(
    rb'<name>\s*(' + b'|'.join(UNSERVICEABLE_NAMES) + rb')\s*</name>')


def drop_unserviceable_hals(data, removed=None):
    """Remove HAL declarations whose only implementation cannot run here.

    The sensors HAL in this vendor image starts and exits immediately, and
    SensorDevice::connectHidlService() only *waits* for a sensors HAL when the
    device manifest declares one. Declared-but-dead is therefore worse than
    absent: SensorService never finishes connecting, so system_server's main
    thread blocks in SystemSensorManager.nativeCreate until the hardcoded 60 s
    watchdog kills it. Dropping the declaration is the documented outcome for a
    device without sensors, and it is what lets the boot continue without one.

    Returns the rewritten manifest, appending dropped names to ``removed``.
    """
    found = []
    def drop(match):
        block = match.group(0)
        if not UNSERVICEABLE_NAME.search(block):
            return block
        found.append(UNSERVICEABLE_NAME.search(block).group(0).decode('utf-8', 'replace'))
        return b''
    result = UNSERVICEABLE_HAL.sub(drop, data)
    if removed is not None:
        removed.extend(found)
    return result


POWER_HAL_NAME = re.compile(
    rb'<name>\s*android\.hardware\.power(\.[a-z]+)?\s*</name>')
HEALTH_HAL_NAME = re.compile(
    rb'<name>\s*android\.hardware\.health(\.[a-z]+)?\s*</name>')


def drop_hal_if_binary_missing(data, name_pattern, binary_present, removed=None):
    """Drop one HAL declaration when its binary is not in the image.

    The framework blocks on a HAL that is declared but never served, and that
    block is what its watchdog kills it for. A binary that exists is the better
    outcome and is left declared; this only removes the declaration when init
    provably has nothing to start, which is the case AOSP treats as "this
    device has no such HAL". Returns (manifest, dropped names).
    """
    if binary_present:
        return data, []
    found = []
    def drop(match):
        block = match.group(0)
        if not name_pattern.search(block):
            return block
        found.append(name_pattern.search(block).group(0).decode('utf-8', 'replace'))
        return b''
    result = UNSERVICEABLE_HAL.sub(drop, data)
    if removed is not None:
        removed.extend(found)
    return result, found


def drop_power_hal_if_binary_missing(data, binary_present, removed=None):
    """PowerManagerService's IPower binding; see drop_hal_if_binary_missing."""
    return drop_hal_if_binary_missing(data, POWER_HAL_NAME, binary_present, removed)


def override_composer_service(data):
    """Install an init override in the actual composer rc, retaining other blocks."""
    lines = data.splitlines()
    starts = [i for i, line in enumerate(lines) if SERVICE.match(line)]
    if len(starts) > 1:
        raise ValueError('duplicate composer definitions in composer rc')
    if starts:
        start = starts[0]
        end = start + 1
        while end < len(lines) and (not lines[end].strip() or lines[end][:1] in (b' ', b'\t', b'#')):
            end += 1
        lines[start:end] = COMPOSER_SERVICE.rstrip(b'\n').split(b'\n')
    else:
        lines.extend(COMPOSER_SERVICE.rstrip(b'\n').split(b'\n'))
    return b'\n'.join(lines) + b'\n'


def inject_composer_trace(data):
    """Trace composer DRM calls only in the disposable guarded experiment."""
    marker = b'    override\n    class hal animation\n'
    if data.count(marker) != 1:
        raise ValueError('unexpected composer service block')
    return data.replace(marker, marker + b'    setenv LD_PRELOAD /vendor/lib64/libnexus_gralloc_guard.so\n'
                        b'    setenv NEXUS_DRM_TRACE_ONLY 1\n'
                        b'    setenv NEXUS_GRALLOC_DEVICE /dev/dri/card0\n'
                        b'    setenv MALLOC_CONF retain:true,dirty_decay_ms:-1,muzzy_decay_ms:-1\n', 1)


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


# Waydroid's own HAL processes drive the Waydroid container: they talk to a
# host service this experiment does not provide, so the task HAL exits 1 and is
# restarted immediately, thousands of times, on two emulated vCPUs. That churn
# is what starves zygote and system_server. The services are left defined but
# marked `disabled`, which keeps the image's own definitions intact and stops
# init from starting them; the HAL-declaring vendor.waydroid.* entries are
# already removed from the VINTF manifest.
# Every service this sweep disables is one the framework can do without, or one
# whose HAL cannot run here. Two are exceptions and both are excluded by name so
# the reason survives:
#
#   vendor.hwcomposer-2-1  the composer is rewritten into AOSP's own, and
#                          SurfaceFlinger cannot start without it.
#   *power@1.0-service*    PowerManagerService binds IPower/default during
#                          startOtherServices and takes a wakelock before any
#                          display work. With it disabled, hwservicemanager asks
#                          init for the interface and init answers "Could not
#                          find 'android.hardware.power@1.0::IPower/default' for
#                          ctl.interface_start" forever, while the framework's
#                          main thread sits in StartPowerManager. The HAL itself
#                          is a small /sys/power/state writer that runs fine in
#                          this VM, so it is started normally rather than
#                          replaced by a stub.
WAYDROID_SERVICES = re.compile(
    rb'^service\s+(?!vendor\.hwcomposer-2-1\b)([A-Za-z0-9_.@-]+)\s+\S*waydroid[^\n]*\n'
    rb'(?:[ \t]+[^\n]*\n)*', re.M)
# Kept out of that sweep: the composer (rewritten into AOSP's own) and the power
# HAL (PowerManagerService binds android.hardware.power@1.0::IPower/default
# during startOtherServices and waits on it before any display work; with it
# disabled, hwservicemanager asks init for the interface and init answers
# "Could not find ... for ctl.interface_start" forever while the framework's
# main thread sits in StartPowerManager). The power HAL is a small
# /sys/power/state writer that runs fine in this VM, so it is started normally
# rather than replaced by a stub.
KEPT_WAYDROID_SERVICES = ('vendor.hwcomposer-2-1',)
# `IHealth` is the same trap as `IPower`. BatteryService is started in
# startCoreServices and its constructor obtains
# android.hardware.health@2.0::IHealth/default with a blocking lookup, so a
# health HAL that this sweep disabled leaves hwservicemanager answering
# "Could not find 'android.hardware.health@2.0::IHealth/default' for
# ctl.interface_start" while the framework's main thread waits -- which is the
# state the watchdog killed the boot in. `ILight` is kept for the same class of
# reason and because LightsService is on the path to a lit display. All three
# implementations are thin /sys writers that run unmodified in this VM.
KEPT_WAYDROID_HINTS = (b'power@1.0-service', b'health@2.0-service',
                       b'light@2.0-service')


def disable_waydroid_services(data):
    """Mark the container's own HAL services `disabled`; return (data, names).

    A service that is already disabled is left alone, so the rewrite is
    idempotent and reports exactly which services it changed.
    """
    names = []

    def mark(match):
        block = match.group(0)
        if any(hint in block for hint in KEPT_WAYDROID_HINTS):
            return block
        if re.search(rb'^[ \t]+disabled[ \t]*$', block, re.M):
            return block
        names.append(match.group(1).decode())
        lines = block.split(b'\n')
        # `disabled` belongs with the other service options: the indented lines
        # that follow the `service` line, before the first section keyword.
        head = lines[0]
        body = lines[1:]
        for index, line in enumerate(body):
            if line.startswith(b'on ') or not line.strip():
                body = body[:index] + [b'    disabled'] + body[index:]
                break
        else:
            body = [line for line in body if line.strip()] + [b'    disabled', b'']
        return b'\n'.join([head] + body)

    return WAYDROID_SERVICES.sub(mark, data), names


CAMERA_PROVIDER = b'vendor.camera-provider-2-4'
CAMERA_SERVICE = re.compile(
    rb'^service\s+vendor\.camera-provider-2-4\s+\S*[^\n]*\n(?:[ \t]+[^\n]*\n)*', re.M)


CAMERA_HAL_NAME = re.compile(rb'<name>\s*android\.hardware\.camera\.provider\s*</name>')


def drop_camera_hals(data, removed=None):
    """Remove the camera provider declaration; return (manifest, dropped)."""
    found = []

    def drop(match):
        block = match.group(0)
        if not CAMERA_HAL_NAME.search(block):
            return block
        found.append(CAMERA_HAL_NAME.search(block).group(0).decode('utf-8', 'replace'))
        return b''

    result = UNSERVICEABLE_HAL.sub(drop, data)
    if removed is not None:
        removed.extend(found)
    return result, found


def disable_camera_provider(data):
    """Mark the camera provider service `disabled`; return (data, changed).

    The service exits with status 1 three seconds after start, so cameraserver
    restarts in a loop and its cgroup is missing on this kernel. Marking the
    definition `disabled` stops the start without deleting the declaration, so
    the manifest and the service stay consistent.
    """
    changed = []

    def mark(match):
        block = match.group(0)
        if re.search(rb'^[ \t]+disabled[ \t]*$', block, re.M):
            return block
        changed.append('vendor.camera-provider-2-4')
        lines = block.split(b'\n')
        head, body = lines[0], lines[1:]
        for index, line in enumerate(body):
            if line.startswith(b'on ') or not line.strip():
                body = body[:index] + [b'    disabled'] + body[index:]
                break
        else:
            body = [line for line in body if line.strip()] + [b'    disabled', b'']
        return b'\n'.join([head] + body)

    return CAMERA_SERVICE.sub(mark, data), changed


def check_hal(path):
    """A replacement HAL must be a 64-bit little-endian x86-64 shared object."""
    with Path(path).open('rb') as f: head=f.read(20)
    if len(head)<20 or head[:5]!=b'\x7fELF\x02' or head[5]!=1 or head[18:20]!=b'\x3e\0':
        raise ValueError(f'{Path(path).name} must be a 64-bit little-endian x86-64 ELF')


def deduplicate_allocator_interface(data):
    """Remove repeated allocator interface options only within its service block."""
    lines = data.splitlines(keepends=True)
    active = False
    seen = False
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped and not line[:1].isspace() and not stripped.startswith(b'#'):
            active = stripped.split()[:2] == [b'service', b'vendor.gralloc-2-0']
            seen = False
        if active and stripped == b'interface android.hardware.graphics.allocator@2.0::IAllocator default':
            if seen:
                continue
            seen = True
        out.append(line)
    return b''.join(out)


def stage(source, composer, output, manifest, source_hash, composer_hash,
          gralloc=None, gralloc_hash=None, drm_probe=None, drm_probe_hash=None, primary_order_diagnostic=False,
          guard=None, guard_hash=None, wake_diagnostic=False, sf_map_diagnostic=False):
    source,composer,output,manifest=map(Path,(source,composer,output,manifest))
    # Paths arrive from argparse as strings.
    gralloc=Path(gralloc) if gralloc is not None else None
    drm_probe=Path(drm_probe) if drm_probe is not None else None
    guard=Path(guard) if guard is not None else None
    if guard is not None and primary_order_diagnostic: raise ValueError('allocator experiments are mutually exclusive')
    inputs=[source,composer]+([gralloc] if gralloc is not None else [])+([drm_probe] if drm_probe is not None else [])+([guard] if guard is not None else [])
    if any(p.is_symlink() or not p.is_file() for p in inputs):
        raise ValueError('source, composer and gralloc must be regular files, not symlinks')
    if len({p.resolve() for p in inputs}|{output.resolve(),manifest.resolve()})!=len(inputs)+2:
        raise ValueError('inputs and outputs must be distinct')
    if sha(source)!=source_hash or sha(composer)!=composer_hash:
        raise ValueError('input fingerprint mismatch')
    if gralloc is not None:
        if not gralloc_hash or sha(gralloc)!=gralloc_hash:
            raise ValueError('gralloc fingerprint mismatch')
    if drm_probe is not None and (not drm_probe_hash or sha(drm_probe)!=drm_probe_hash):
        raise ValueError('DRM probe fingerprint mismatch')
    if guard is not None and (not guard_hash or sha(guard)!=guard_hash):
        raise ValueError('allocator guard fingerprint mismatch')
    check_hal(composer)
    if gralloc is not None: check_hal(gralloc)
    if drm_probe is not None: check_hal(drm_probe)
    if guard is not None: check_hal(guard)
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
        def list_scripts(directory):
            """Guest paths of the init scripts directly inside a directory.

            `debugfs -R "ls -p <dir>"` prints one `/inode/mode/uid/gid/name/size/`
            record per entry; `parse_ls_p` reads the mode and the name
            positionally. Only regular files are rewritten here -- symlinks are
            followed by the caller so the target keeps its own label.
            """
            names=[]
            for line in debug('ls -p '+directory).splitlines():
                parsed=parse_ls_p(line)
                if parsed is None:
                    continue
                mode,name=parsed
                if not name.endswith('.rc'):
                    continue
                kind_of={'10':'regular','12':'symlink'}.get(mode.zfill(6)[0:2])
                if kind_of is None:
                    continue
                if name in ('.','..'):
                    continue
                names.append((name, kind_of))
            base=directory.rstrip('/')
            return [(base+'/'+name, found) for name, found in names]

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
        files=[];skipped=[];removed_hals=[];disabled_services=[]
        manifest_extra={}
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
                # ...and the sensors declaration, whose HAL cannot run here.
                # Keeping the declaration is what makes SensorService wait for
                # it; removing it is how the framework boots without sensors.
                updated=drop_unserviceable_hals(updated,removed_hals)
                # The camera provider crashes with status 1 three seconds after
                # start, so its declared interface is never registered and
                # cameraserver loops. Same reasoning as sensors: an undeclared
                # HAL is better than a declared one that cannot answer.
                updated,removed_camera=drop_camera_hals(updated,removed_hals)
                # The power HAL is the one Waydroid HAL this image keeps, so its
                # declaration is only dropped when its binary is provably absent
                # -- see drop_power_hal_if_binary_missing for the wait it avoids.
                power_bins=('/bin/hw/android.hardware.power@1.0-service.waydroid',
                            '/lib64/hw/android.hardware.power@1.0-service.waydroid.so')
                updated,removed_power=drop_power_hal_if_binary_missing(
                    updated,any(exists(b) for b in power_bins),removed_hals)
                # BatteryService blocks on IHealth the same way
                # PowerManagerService blocks on IPower.
                health_bins=('/bin/hw/android.hardware.health@2.0-service.waydroid',
                             '/lib64/hw/android.hardware.health@2.0-service.waydroid.so')
                updated,removed_health=drop_hal_if_binary_missing(
                    updated,HEALTH_HAL_NAME,
                    any(exists(b) for b in health_bins),removed_hals)
            else:
                updated=rewrite_composer_service(original.read_bytes())
                updated,disabled=disable_waydroid_services(updated)
                disabled_services.extend(disabled)
            debug('rm '+replaced,True)
            install(updated,replaced,0o600 if replaced==prop_path else 0o644,
                    {prop_path:label_prop,'/etc/vintf/manifest.xml':label_vintf,
                     waydroid_rc_path:label_waydroid_rc}[replaced])
        # Vendor image root is /vendor in the guest. If default.prop exists,
        # preserve its label and replace only the three requested crypto keys.
        default_prop=resolve(output,'/default.prop',('/default.prop','/vendor/default.prop'))
        if default_prop and default_prop[0] != prop_path:
            path=default_prop[0]
            original=tmp/'vendor-default-original'
            debug(f'dump {path} {original}')
            if not original.is_file(): raise ValueError('cannot read vendor default.prop')
            values={'ro.crypto.state':'unencrypted','ro.crypto.type':'none','vold.has_adoptable':'0'}
            lines=original.read_text(encoding='utf-8').splitlines()
            seen=set(); rewritten=[]
            for line in lines:
                key=line.split('=',1)[0].strip() if '=' in line and not line.lstrip().startswith('#') else ''
                if key in values:
                    if key in seen: raise ValueError('duplicate vendor default property: '+key)
                    seen.add(key); rewritten.append(key+'='+values[key])
                else: rewritten.append(line)
            rewritten.extend(k+'='+v for k,v in values.items() if k not in seen)
            label_default=get_label(path,'default-prop-label')
            install(('\n'.join(rewritten)+'\n').encode(),path,0o644,label_default,replace=True)
        elif not default_prop:
            skipped.append({'path':'/vendor/default.prop','reason':'absent; values are set in vendor build.prop'})
        # Waydroid's HAL services are not all in init.waydroid.rc: the task HAL
        # has its own file under /system/etc/init, so every init directory is
        # scanned and each script that still starts a waydroid service has that
        # service marked `disabled`. Definitions stay; only the start is stopped.
        # The camera provider's rc lives in /vendor/etc/init, and this image
        # also keeps scripts under /system/etc/init/hw and /odm, so every init
        # directory is scanned rather than a fixed shortlist.
        scanned_scripts=[]
        # This image's root is the guest's /vendor, so its vendor init scripts
        # are at /etc/init -- a list that only names the /vendor/etc/init spelling
        # scans nothing at all and reports an empty set of scripts.
        for directory in ('/etc/init','/etc/init/hw','/system/etc/init','/system/etc/init/hw',
                          '/vendor/etc/init','/vendor/etc/init/hw','/odm/etc/init'):
            if kind(output,directory)!='directory':
                continue
            scanned_scripts.extend(script for script,_ in list_scripts(directory))
            for script, entry in list_scripts(directory):
                if script==waydroid_rc_path:
                    continue
                found=entry
                # kind() returns 'symlink:<target>' for a link, so an equality
                # test against 'symlink' never matched and every symlinked init
                # script was silently skipped.
                if found.startswith('symlink'):
                    resolved=resolve(output,script,(script,))
                    script=resolved[0] if resolved else script
                    if kind(output,script)!='regular':
                        continue
                elif found!='regular':
                    continue
                original=tmp/('scan'+script.replace('/','_'))
                debug(f'dump {script} {original}')
                if not original.is_file():
                    continue
                rewritten,names=disable_waydroid_services(original.read_bytes())
                # The camera provider is not a waydroid service, but it fails
                # the same way: it exits with status 1 and takes cameraserver
                # into a restart loop. It is marked `disabled` here so the
                # definition and its manifest entry stay consistent.
                rewritten,camera=disable_camera_provider(rewritten)
                names.extend(camera)
                if not names:
                    continue
                label_scan=get_label(script,'scan-label-'+str(len(files)))
                debug('rm '+script,True)
                install(rewritten,script,0o644,label_scan)
                disabled_services.extend(names)
        # The camera provider's script is named after the HAL, so it is found by
        # path rather than by listing a directory: the guest parses it from
        # /vendor/etc/init and the image also keeps an /odm copy, and it is
        # defined twice (init warns "ignored duplicate definition"), so every
        # copy that exists is disabled.
        camera_scripts=[]
        # Paths here are image paths, and this image's root is the guest's
        # /vendor (its manifest is /etc/vintf/manifest.xml, not
        # /vendor/etc/vintf/...), so the rc is at /etc/init, without the prefix.
        for candidate in ('/etc/init/android.hardware.camera.provider@2.4-service.rc',
                          '/etc/init/hw/android.hardware.camera.provider@2.4-service.rc',
                          '/odm/etc/init/android.hardware.camera.provider@2.4-service.rc',
                          '/vendor/etc/init/android.hardware.camera.provider@2.4-service.rc'):
            located=resolve(output,candidate,(candidate,))
            path=located[0] if located else None
            if path is None or path in camera_scripts or kind(output,path)!='regular':
                continue
            camera_scripts.append(path)
            payload=tmp/('camera'+path.replace('/','_'));debug(f'dump {path} {payload}')
            if not payload.is_file():
                continue
            rewritten,changed=disable_camera_provider(payload.read_bytes())
            if not changed:
                continue
            label_camera=get_label(path,'camera-label-'+str(len(files)))
            debug('rm '+path,True)
            install(rewritten,path,0o644,label_camera)
            disabled_services.extend(changed)
        if not camera_scripts:
            skipped.append({'path':'camera provider rc','reason':'no known path exists in this image'})
        if waydroid_rc_path is None:
            skipped.append({'path':'/etc/init/init.waydroid.rc','reason':'absent in this image'})
        elif waydroid_rc[1] and waydroid_rc[1]!=waydroid_rc_path:
            skipped.append({'path':waydroid_rc[1],'reason':'symlink kept; rewritten at '+waydroid_rc_path})
        if prop_via and prop_via!=prop_path:
            skipped.append({'path':prop_via,'reason':'symlink kept; properties written to '+prop_path})
        # This file is parsed under /vendor/etc/init even when the image has no
        # vendor init.waydroid.rc. Its stock duplicate was ignored; explicitly
        # override the earlier definition so requested groups/caps can apply.
        composer_rc='/etc/init/android.hardware.graphics.composer@2.1-service.rc'
        source_rc=tmp/'composer-service-original'
        debug(f'dump {composer_rc} {source_rc}')
        if not source_rc.is_file(): raise ValueError('cannot read composer service rc')
        composer_data=override_composer_service(source_rc.read_bytes())
        if guard is not None:
            composer_data=inject_composer_trace(composer_data)
        install(composer_data,composer_rc,0o644,label_rc,replace=True)
        # The staging paths are partition-relative: /etc/init here is the
        # guest's /vendor/etc/init, which boot serials show being parsed.
        # Boot DU proved the guest allocator ran WITHOUT the guard preload
        # while the composer's engaged: the composer retried SET_MASTER for
        # ~3 s, saw continuous EBUSY, created a null display, and no app ever
        # received VSYNC again (launcher main idle in Looper.loop,
        # RenderThread idle in waitForWork). The DIAG script now verifies at
        # boot that the rc the guest actually parses carries the preload.
        allocator_candidates=('/etc/init/android.hardware.graphics.allocator@2.0-service.rc',
                              '/odm/etc/init/android.hardware.graphics.allocator@2.0-service.rc')
        allocator_rc=None
        allocator_rcs=[]
        for candidate in allocator_candidates:
            located=resolve(output,candidate,(candidate,))
            if located and located[0] and kind(output,located[0])=='regular':
                allocator_rcs.append(located[0])
        if allocator_rcs:
            allocator_rc=allocator_rcs[0]
        if allocator_rc is not None:
            original_allocator=tmp/'allocator-service-original'
            cleaned_by_path={}
            for guarded_path in allocator_rcs:
                debug(f'dump {guarded_path} {original_allocator}')
                allocator_data=original_allocator.read_bytes()
                cleaned=deduplicate_allocator_interface(allocator_data)
                if primary_order_diagnostic:
                    cleaned=wrap_allocator_for_primary(cleaned)
                    install(GRALLOC_WAIT_SH,'/bin/nexus-gralloc-wait.sh',0o755,label_script)
                if guard is not None:
                    # Windowed arbitration needs BOTH processes. The composer's
                    # preload (inject_composer_trace above) retries SET_MASTER
                    # for 60 s; the allocator's preload (inject_allocator_guard
                    # below) runs in windowed mode: its claims are forwarded, and
                    # master is dropped immediately after each successful
                    # dumb-buffer create, so the composer's retry always finds
                    # the device free. The old denial design (boot 50498478967)
                    # crashed the HAL; the windowed design keeps every allocator
                    # ioctl valid while shrinking master holds to microseconds.
                    # Boot 50603474513 proved the retry alone is useless against
                    # the stock allocator's continuous hold: attempts=300 all
                    # EBUSY.
                    cleaned=inject_allocator_guard(cleaned)
                cleaned_by_path[guarded_path]=cleaned
            if guard is not None:
                install(guard.read_bytes(),'/lib64/libnexus_gralloc_guard.so',0o644,label_hal)
            for guarded_path, cleaned in cleaned_by_path.items():
                if cleaned!=allocator_data:
                    label_allocator=get_label(guarded_path,'allocator-rc-label')
                    install(cleaned,guarded_path,0o644,label_allocator,replace=True)
            manifest_extra['allocator_guard_paths']=allocator_rcs
        else:
            if primary_order_diagnostic or guard is not None: raise ValueError('allocator diagnostic needs allocator rc')
            skipped.append({'path':'/'.join(allocator_candidates),'reason':'allocator rc absent or not a regular file'})
        install(composer.read_bytes(),'/lib64/hw/hwcomposer.drm.so',0o644,label_hal)
        # Boots DZ/51789022645 proved the composer finally holds DRM master
        # (clients table y/y, "Attaching pipeline", no EBUSY) once the
        # allocator's gralloc stayed off the primary node — and then lost
        # surfaceflinger to the resurfaced SwiftShader JIT race: SIGSEGV
        # pc 0x36d [anon:libc_malloc] in the main "surfaceflinger" thread,
        # the exact signature boots CT/CV recorded before the display ever
        # attached. The stage_sf_guard.py ini fix never ran on these disks
        # (flag-gated), and no prior boot rendered GL, so the race stayed
        # latent until the first boot with a real pipeline. SwiftShader
        # reads SwiftShader.ini from the process working directory, which
        # init leaves at / for surfaceflinger, zygote and every app, so one
        # ini at / plus the /system alias serializes the rasterizer and
        # enlarges the routine caches for every renderer at once (the
        # payload that fixed boots BT/BU/BZ/CB). Boots DY34-DY36 proved the
        # cache enlargement alone is not enough once the crtc is active:
        # with vsync flowing from boot the main thread renders every frame
        # and the routine cache still corrupts within a minute (SF died
        # with the identical pc 0x36d page in all three boots). Disable the
        # optimizing Reactor JIT as well: unoptimized routines are simpler,
        # fewer variants are compiled and the freed-routine race window
        # closes. Slower rasterization is the right trade for a boot that
        # must present one stable launcher frame. Unknown ini keys are
        # ignored by SwiftShader's parser, so both spellings are harmless.
        ini_payload=(b'[Renderer]\nThreadCount=1\n[Reactor]\nOptimize=0\nOptimizationLevel=0\n[Caches]\n'
                     b'VertexRoutineCacheSize=16384\nPixelRoutineCacheSize=16384\n')
        # surfaceflinger's ACTIVE service block is the LAST parsed definition:
        # boot DY's serial shows init parsing /init.waydroid.rc (496),
        # /vendor/etc/init/hw/init.waydroid.rc (498), /system/etc/init/
        # init.waydroid.rc (535) and finally /system/etc/init/surfaceflinger.rc
        # (575) — so that file's block wins, and the vendor-spelled candidates
        # stage_sf_guard.py used first only matched an unparsed duplicate (boot
        # 50624972250: zero SF-side guard lines from the ignored copy).
        sf_pattern=re.compile(rb'(?m)^service[ \t]+surfaceflinger[ \t]+/system/bin/surfaceflinger\b')
        sf_rc_path=None; sf_data=None
        for sf_candidate in ('/system/etc/init/surfaceflinger.rc',
                             '/etc/init/hw/init.waydroid.rc'):
            if not exists(sf_candidate):
                continue
            sf_probe=tmp/('sf-probe-'+sf_candidate.strip('/').replace('/','_'))
            debug(f'dump {sf_candidate} {sf_probe}')
            sf_content=sf_probe.read_bytes() if sf_probe.is_file() else b''
            if len(sf_pattern.findall(sf_content))==1:
                sf_rc_path=sf_candidate; sf_data=sf_content
                break
        if sf_rc_path is None:
            skipped.append({'path':'surfaceflinger rc','reason':'no candidate contains exactly one active service line'})
        ini_label_src=sf_rc_path or '/etc/init/android.hardware.graphics.composer@2.1-service.rc'
        label_ini=get_label(ini_label_src,'ini-label-'+str(len(files)))
        for ini_target in ('/SwiftShader.ini','/system/SwiftShader.ini'):
            if exists(ini_target):
                raise ValueError('swiftshader ini already exists: '+ini_target)
            if not exists(ini_target[:ini_target.rfind('/')] or '/'):
                skipped.append({'path':ini_target,'reason':'parent directory absent'})
                continue
            install(ini_payload,ini_target,0o644,label_ini)
        if sf_data is not None and b'MALLOC_CONF' not in sf_data and guard is not None:
            # Boot DX6/51803549113 finally named the master holder: the debugfs
            # clients table showed "surfaceflinger ... master y" while the
            # allocator sat masterless (its windowed guard working). SF's
            # in-process card0 open wins the implicit-master race whenever it
            # starts before the composer, and the composer's 300 retries then
            # all see EBUSY (boot DV proved the allocator never holds it).
            # DZ only won by startup-order luck. Preload the guard into SF in
            # its default drop-at-open mode: the implicit master is dropped at
            # once, imports/maps stay masterless-legal, and the composer's
            # windowed arbitration becomes deterministic.
            sf_marker=sf_pattern.search(sf_data)
            # SF is a SYSTEM binary: its linker namespace cannot resolve a
            # /vendor/lib64 preload (boot DY2 showed zero drop-at-open lines
            # with the vendor copy), which is why stage_sf_guard.py installs
            # its guard under /system/lib64. Stage the same guard binary there
            # and point SF's preload at the system copy. The label must come
            # from a real /system/lib64 file: the vendor_file label from the
            # composer .so would leave SF's own domain unable to map the lib
            # (stage_sf_guard.py copies libc.so's label for the same reason).
            install(guard.read_bytes(),'/system/lib64/libnexus_gralloc_guard.so',0o644,
                    get_label('/system/lib64/libc.so','sf-guard-label'))
            sf_cleaned=(sf_data[:sf_marker.end()]+
                b'\n    setenv LD_PRELOAD /system/lib64/libnexus_gralloc_guard.so'+
                b'\n    setenv MALLOC_CONF retain:true,dirty_decay_ms:-1,muzzy_decay_ms:-1'+
                sf_data[sf_marker.end():])
            label_sf=get_label(sf_rc_path,'sf-rc-label')
            install(sf_cleaned,sf_rc_path,0o644,label_sf,replace=True)
        # SwiftShader's GrallocModule ctor calls the imported IMapper 4.0
        # getService, which waits forever for a passthrough impl this image
        # does not ship; the hang pins eglSwapBuffers and keeps the launcher
        # from ever drawing (boot DF ANR trace, boot DI dlopen failure for the
        # naive symbol rewrite). Patch the call site inside the constructor
        # definition instead, so it falls back to the legacy gralloc.gbm
        # module the composer already proves works here.
        swiftshader_candidates=('/lib64/egl/libGLESv2_swiftshader.so',
                                '/odm/lib64/egl/libGLESv2_swiftshader.so')
        swiftshader_path=None
        for candidate in swiftshader_candidates:
            located=resolve(output,candidate,(candidate,))
            if located and located[0] and kind(output,located[0])=='regular':
                swiftshader_path=located[0]
                break
        if swiftshader_path is None:
            # Same convention as the camera provider rc: an image without the
            # library gets an explicit skipped record instead of a failure,
            # so synthetic fixtures without EGL stay stageable.
            skipped.append({'path':'/lib64/egl/libGLESv2_swiftshader.so',
                            'reason':'libGLESv2_swiftshader.so absent or not a regular file'})
            manifest_extra['swiftshader_getservice']={'image_path':None,'operation':'gralloc_ctor_absent'}
        else:
            swiftshader_orig=tmp/'swiftshader-original.so'
            debug(f'dump {swiftshader_path} {swiftshader_orig}')
            swiftshader_patched,swiftshader_report=patch_swiftshader_getservice_stub(
                swiftshader_orig.read_bytes())
            swiftshader_report['image_path']=swiftshader_path
            if swiftshader_patched is None:
                skipped.append({'path':swiftshader_path,
                                'reason':'gralloc ctor '+swiftshader_report.get('operation','discovery')})
            else:
                label_swiftshader=get_label(swiftshader_path,'swiftshader-label')
                install(swiftshader_patched,swiftshader_path,0o644,label_swiftshader,replace=True)
            manifest_extra['swiftshader_getservice']=swiftshader_report
        # The foreign composer imports client handles through the gralloc module
        # the *same* build ships: pairing it with Waydroid's gralloc.gbm segfaults
        # at 0x0 inside the HAL, so the collaborator is staged with it.
        if gralloc is not None:
            # The pairing replaces the image's own gralloc.gbm; its label is the
            # one the composer's gralloc module is expected under.
            label_gralloc=get_label('/lib64/hw/gralloc.gbm.so','gralloc-label')
            install(gralloc.read_bytes(),'/lib64/hw/gralloc.gbm.so',0o644,label_gralloc,replace=True)
        # Layers 2 and 3: stop advertising features this container cannot serve,
        # and drop the APKs that implement them. Removal happens after every
        # rewrite so the report lists exactly what a boot is missing.
        features, apps = find_removals(output, debug)
        removed_features, removed_apps = [], []
        for path in features:
            if remove_tree(output, path, debug):
                removed_features.append(path)
        for path in apps:
            if remove_tree(output, path, debug):
                removed_apps.append(path)
        for path in removed_features + removed_apps:
            if kind(output, path) != 'absent':
                raise ValueError('removal did not take effect: ' + path)
        app_inventory = _debloat.inventory_apps(output, debug)
        install(UEVENTD,'/ueventd.rc',0o644,label_rc)
        diag_script = DIAG_SH
        if sf_map_diagnostic:
            # Reuse the existing diagnostic service, whose log is observed in
            # retained boots. The child reads procfs and remains bounded.
            marker = b'echo NEXUS_GRAPHICS_DIAG_BEGIN\n'
            if diag_script.count(marker) != 1:
                raise ValueError('graphics diagnostic start marker missing or ambiguous')
            diag_script = diag_script.replace(marker, marker + b'echo NEXUS_SF_MAP_COLLECTOR_LAUNCH\n/system/bin/sh /vendor/bin/nexus-sf-maps.sh &\n')
            install(Path(__file__).with_name('diagnostic_sf_maps.sh').read_bytes(), '/bin/nexus-sf-maps.sh', 0o755, label_script)
        install(DIAG_RC,'/etc/init/nexus-graphics-diag.rc',0o644,label_rc)
        install(SAMPLER_RC,'/etc/init/nexus-task-sampler.rc',0o644,label_rc)
        install(SAMPLER_SH,'/bin/nexus-task-sampler.sh',0o755,label_script)
        install(diag_script,'/bin/nexus-graphics-diag.sh',0o755,label_script)
        install(HOME_DIAG_RC,'/etc/init/nexus-home-trigger.rc',0o644,label_rc)
        install(BOOT_MARKER_SH,'/bin/nexus-boot-marker.sh',0o755,label_script)
        install(HOME_DIAG_SH,'/bin/nexus-home-trigger.sh',0o755,label_script)
        if wake_diagnostic:
            install(WAKE_DIAG_RC,'/etc/init/nexus-wake-request.rc',0o644,label_rc)
            install(WAKE_DIAG_SH,'/bin/nexus-wake-request.sh',0o755,label_script)
        if drm_probe is not None:
            install(drm_probe.read_bytes(),'/bin/nexus-drm-probe',0o755,label_script)
    if sha(source)!=source_hash or sha(composer)!=composer_hash or (
            gralloc is not None and sha(gralloc)!=gralloc_hash) or (
            drm_probe is not None and sha(drm_probe)!=drm_probe_hash) or (
            guard is not None and sha(guard)!=guard_hash):
        raise ValueError('input changed during staging')
    result={'schema':1,'source_vendor_sha256':source_hash,'foreign_hal_sha256':composer_hash,
            'removed_feature_xmls':removed_features,'removed_apps':removed_apps,
            'app_inventory_after_debloat':app_inventory,
            'foreign_gralloc_sha256':gralloc_hash if gralloc is not None else None,
            'primary_order_diagnostic':primary_order_diagnostic, 'wake_diagnostic':wake_diagnostic, 'sf_map_diagnostic':sf_map_diagnostic,
            'gralloc_master_guard_sha256':guard_hash if guard is not None else None,
            'swiftshader_getservice':manifest_extra.get('swiftshader_getservice'),
            'derived_vendor_sha256':sha(output),'files':files,'skipped':skipped,'removed_vintf_hals':removed_hals,'disabled_services':disabled_services,'scanned_init_scripts':scanned_scripts,'properties':PROPERTIES,
            'scope':'isolated CI experiment; HAL ABI and gralloc/EGL/DRM compatibility unverified; not redistributable or boot certified'}
    with manifest.open('x') as f: json.dump(result,f,indent=2); f.write('\n')
    return result


def main():
    global PROPERTIES, UEVENTD
    p=argparse.ArgumentParser(description=__doc__)
    for flag in ('source','composer','output','manifest','source-sha256','composer-sha256'): p.add_argument('--'+flag,required=True)
    p.add_argument('--gralloc',help='optional matching gralloc HAL to stage with the composer')
    p.add_argument('--gralloc-sha256')
    p.add_argument('--sf-map-diagnostic', action='store_true', help='Disposable read-only /proc map samples; not certification')
    p.add_argument('--wake-diagnostic', action='store_true', help='Disposable shell wake request; never input verification')
    p.add_argument('--drm-probe')
    p.add_argument('--drm-probe-sha256')
    p.add_argument('--gralloc-master-guard', help='Disposable allocator preload library')
    p.add_argument('--gralloc-master-guard-sha256')
    p.add_argument('--drm-mode', choices=('800x600', '1024x768'), default='800x600',
                   help='Disposable mode experiment; does not prove KMS or HWC selection')
    p.add_argument('--lightweight-hwui-diagnostic', action='store_true',
                   help='Disposable only: request reduced blur and HWUI effects; support unverified')
    p.add_argument('--hwui-gl-diagnostic', action='store_true',
                   help='Disposable only: request HWUI OpenGL and GLES 3.0; runtime support unverified')
    p.add_argument('--software-vsync-diagnostic', action='store_true',
                   help='Disposable only: DISABLED experiment — debug.sf.no_hw_vsync=1 stops ALL SurfaceFlinger frame '
                        'scheduling in this build (boots DY7 51898190067/DY9 51914354168: SF ran but RenderEngine never '
                        'initialized, no frame was ever composed); do not use, keep for the record')
    p.add_argument('--gralloc-render-node-diagnostic', action='store_true',
                   help='Disposable only: request allocator render node; not a certified fix')
    p.add_argument('--gralloc-primary-order-diagnostic', action='store_true',
                   help='Disposable only: wait for composer card fd before starting allocator')
    p.add_argument('--bootanim-test', action='store_true', help='Disposable: let bootanimation draw the known test frame; not certification')
    p.add_argument('--insecure-rendering-experiment', action='store_true',
                   help='Disposable only: world-accessible DRM and ion, and requested rendering properties')
    a=p.parse_args()
    if a.bootanim_test:
        # Disposable boot-animation check: let bootanimation draw the test frame.
        PROPERTIES['debug.sf.nobootanimation']='0'
    if a.insecure_rendering_experiment:
        PROPERTIES, UEVENTD = requested_rendering_experiment(PROPERTIES, UEVENTD)
    # The render-node request and the master guard are complementary, not
    # competing: the guard arbitrates composer SET_MASTER retries while the
    # render node keeps the allocator's gralloc off the primary node entirely
    # (the unguarded card0 holder the composer starved against). Boot DV
    # showed the allocator never preloads the guard (no allocator-side guard
    # logs), so the primary-node open by its gralloc was the surviving
    # holder; only primary-order and the guard remain mutually exclusive.
    if a.gralloc_render_node_diagnostic and a.gralloc_primary_order_diagnostic:
        p.error('render-node and primary-order allocator diagnostics are mutually exclusive')
    if a.gralloc_primary_order_diagnostic and a.gralloc_master_guard:
        p.error('primary-order diagnostic already arbitrates the master race')
    if bool(a.gralloc_master_guard) != bool(a.gralloc_master_guard_sha256):
        p.error('guard and its fingerprint must be given together')
    if a.lightweight_hwui_diagnostic:
        PROPERTIES = dict(PROPERTIES, **LIGHTWEIGHT_HWUI_PROPERTIES)
    if a.hwui_gl_diagnostic:
        PROPERTIES = dict(PROPERTIES, **{'debug.hwui.renderer': 'opengl',
                          'ro.opengles.version': '196608', 'ro.config.low_ram': 'false'})
    if a.software_vsync_diagnostic:
        PROPERTIES = requested_software_vsync(PROPERTIES)
    # Platform default: keep the allocator on the primary node, masterless.
    # Both facts are now measured: boot DY29 proved card0 allocation works
    # masterless (37 GPU-backed resources created by the guarded allocator;
    # dumb buffers and gem creation need no master) while boot DY31 proved
    # the render node yields NO GPU resources at all (create=0, the pinned
    # minigbm falls back to software buffers) so the composer would have
    # nothing scanable even with its pipeline attached. The primary node
    # grants DRM master to its first opener with no SET_MASTER call, so the
    # guards make every card0 open transient: the allocator's drop-at-open
    # guard ships with every disk, and the disk workflow stages the same
    # drop-at-open guard into SurfaceFlinger (whose in-process mapper won
    # the implicit-master race on boot DY29: debugfs clients table showed
    # surfaceflinger master=y while the composer had no row at all). The
    # composer is then the only persistent master holder, which boots DZ
    # and DY30 prove leads to "Attaching pipeline" and real scanout.
    if a.gralloc_primary_order_diagnostic or a.gralloc_master_guard:
        PROPERTIES = requested_gralloc_primary_node(PROPERTIES)
    else:
        PROPERTIES = requested_gralloc_render_node(PROPERTIES)
    PROPERTIES['debug.drm.mode.force'] = a.drm_mode + '@60'
    if bool(a.gralloc)!=bool(a.gralloc_sha256):
        p.error('--gralloc and --gralloc-sha256 must be given together')
    if bool(a.drm_probe)!=bool(a.drm_probe_sha256):
        p.error('--drm-probe and --drm-probe-sha256 must be given together')
    # The wrapper's 600 s hold does more harm than good when staged without
    # the guard: boot 50491210183 collapsed when the delayed allocator left
    # hwservicemanager and its clients waiting (SIGPIPE cascade at ~420 s).
    # The certified configuration is instead the master-REFUSING guard,
    # always built and passed by the disk workflow; the wrapper stays a
    # flag-gated ordering experiment.
    primary_order=a.gralloc_primary_order_diagnostic
    try:
        result=stage(a.source,a.composer,a.output,a.manifest,a.source_sha256,a.composer_sha256,
                     a.gralloc,a.gralloc_sha256,a.drm_probe,a.drm_probe_sha256,primary_order,
                     a.gralloc_master_guard,a.gralloc_master_guard_sha256,a.wake_diagnostic,a.sf_map_diagnostic)
    except Exception as error:  # checks annotate stderr-less failures; job logs may be unavailable
        print(f'::error::DRM_STAGE_FAILURE={type(error).__name__}: {error}',flush=True)
        raise
    print(json.dumps(result,indent=2),flush=True)


if __name__=='__main__': main()
