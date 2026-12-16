"""Add bounded, opt-in frame diagnostics to the exact reference vendor script.

Observations are not evidence of composition or input delivery on their own.
The collector runs only with nexus.drm_owner_diagnostic=1.
"""
import argparse
import hashlib
import json
from pathlib import Path
import stage_reference_drm_handover as handover

REFERENCE_SHA256 = '4a8745834906e2c6df1bbcc5acddacecd83efaa62221801dcf13b18ff2bce9d4'
MARKER = b'LOG=/data/nexus-graphics-diag.log\n'
WORKER = b'''# Disposable bounded frame timeline; no display or activity mutation.
case " $(cat /proc/cmdline) " in
  *" nexus.drm_owner_diagnostic=1 "*)
    rm -f /data/nexus-frame-trace.log /data/nexus-frame-trace.log.1 /data/nexus-frame-trace.log.2 /data/nexus-frame-timeline.log
    ( timeout 1600 logcat -b all -v epoch -f /data/nexus-frame-trace.log -r 256 -n 2 \\
        -s NexusGrallocGuard:V SurfaceFlinger:V HWComposer:V hwc-drm-two:V hwc-drm-device:V \\
        GraphicBufferAllocator:V ActivityTaskManager:V ActivityManager:V '*:S' ) >/data/nexus-frame-capture-status.log 2>&1 &
    (
      echo "NEXUS_FRAME_TIMELINE_BEGIN boot_id=$boot_id"
      for property in ro.sensor.orientation config.override_forced_orient system_init.startsensorservice pm.dexopt.bg-dexopt pm.dexopt.disable_bg_dexopt pm.dexopt.downgrade_after_inactive_days; do
        echo "NEXUS_SENSOR_PROPERTY name=$property value=$(getprop "$property")"
      done
      sample=0
      while [ "$sample" -lt 24 ]; do
        echo "NEXUS_FRAME_SAMPLE_BEGIN sample=$sample boot_id=$boot_id uptime=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s) boot=$(getprop sys.boot_completed) sf=$(pidof surfaceflinger)"
        for service in SurfaceFlinger 'activity activities' 'activity users'; do
          echo "NEXUS_FRAME_DUMP_BEGIN service=$service"
          timeout 12 dumpsys $service 2>&1 | grep -iE 'launcher|layer|composition|client target|visible|resumed|display|buffer|RUNNING_UNLOCKED|drm_hwcomposer|stats|failed|error' | head -80 | cut -c1-300
          echo "NEXUS_FRAME_DUMP_END service=$service"
        done
        echo "NEXUS_FRAME_SAMPLE_END sample=$sample uptime=$(cut -d' ' -f1 /proc/uptime)"
        sample=$((sample + 1))
        sleep 40
      done
      echo "NEXUS_FRAME_TIMELINE_END boot_id=$boot_id"
    ) > /data/nexus-frame-timeline.log 2>&1 &
    ;;
esac
'''


def transform(data):
    if hashlib.sha256(data).hexdigest() != REFERENCE_SHA256 or data.count(MARKER) != 1:
        raise ValueError('reference graphics diagnostic script mismatch')
    return data.replace(MARKER, WORKER + MARKER, 1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--vendor', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    result = handover.replace(a.vendor, '/bin/nexus-graphics-diag.sh', transform)
    result['scope'] = 'bounded disposable observations; trace may miss calls and does not prove presentation'
    a.output.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
