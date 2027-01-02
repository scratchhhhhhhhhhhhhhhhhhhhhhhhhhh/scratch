"""Install opt-in procfs mapping observation into the actual replay vendor copy."""
import argparse
import hashlib
import json
from pathlib import Path
import stage_reference_drm_handover as handover
import stage_reference_frame_trace as trace

MARKER = b'echo NEXUS_GRAPHICS_DIAG_BEGIN\n'
TAG = b'NEXUS_SF_MAP_COLLECTOR_LAUNCH'


def transform(data, script, strace_script=None, settings_script=None, caller_log=False):
    if data.count(trace.WORKER) != 1 or data.count(MARKER) != 1 or TAG in data:
        raise ValueError('reference frame-traced diagnostic missing, ambiguous, or already modified')
    if not script.startswith(b'#!/system/bin/sh\n') or len(script) > 12000:
        raise ValueError('unexpected mapping sampler')
    # Child inherits no log FD after its own initial redirection; all writes
    # are bounded diagnostic files on disposable data, no guest mutation.
    worker = b'echo ' + TAG + b'\n(\n' + script + b'\n) &\n'
    if strace_script is not None:
        if not strace_script.startswith(b'#!/system/bin/sh\n') or len(strace_script) > 12000:
            raise ValueError('unexpected strace diagnostic')
        worker += b'echo NEXUS_SF_STRACE_COLLECTOR_LAUNCH\n(\n' + strace_script + b'\n) &\n'
    if settings_script is not None:
        if not settings_script.startswith(b'#!/system/bin/sh\n') or len(settings_script) > 12000:
            raise ValueError('unexpected settings probe')
        worker += b'echo NEXUS_SETTINGS_PROBE_LAUNCH\n(\n' + settings_script + b'\n) &\n'
    if caller_log:
        worker += (b'echo NEXUS_UNMAP_LOG_COLLECTOR_LAUNCH\n'
                   b'( timeout 1600 logcat -b all -v epoch -f /data/nexus-unmap-caller.log '
                   b'-r 256 -n 2 -s NexusUnmapCaller:V \'*:S\' ) >/data/nexus-unmap-caller-status.log 2>&1 &\n')
    return data.replace(MARKER, MARKER + worker, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--vendor', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--strace-diagnostic', action='store_true', help='Intrusive bounded ptrace in disposable guest only')
    parser.add_argument('--caller-log', action='store_true', help='Isolated bounded logcat for interposer, may perturb scheduling')
    parser.add_argument('--settings-probe', action='store_true', help='Disposable Settings and shell tap probe; not input certification')
    args = parser.parse_args()
    script = Path(__file__).with_name('diagnostic_sf_maps.sh').read_bytes()
    strace_script = Path(__file__).with_name('diagnostic_sf_strace.sh').read_bytes() if args.strace_diagnostic else None
    settings_script = Path(__file__).with_name('diagnostic_settings_probe.sh').read_bytes() if args.settings_probe else None
    result = handover.replace(args.vendor, '/bin/nexus-graphics-diag.sh', lambda data: transform(data, script, strace_script, settings_script, args.caller_log))
    result['sampler_sha256'] = hashlib.sha256(script).hexdigest()
    result['strace_sha256'] = hashlib.sha256(strace_script).hexdigest() if strace_script else None
    result['isolated_caller_log'] = args.caller_log
    result['settings_probe_sha256'] = hashlib.sha256(settings_script).hexdigest() if settings_script else None
    result['scope'] = 'disposable periodic read-only procfs samples; not proof of buffer lifetime or desktop'
    args.output.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
