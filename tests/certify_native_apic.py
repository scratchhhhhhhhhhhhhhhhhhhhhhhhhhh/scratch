"""Verify three latest combined WHP matrices and Emulator CI on one git SHA.

Reads GitHub Actions metadata/annotations via gh. A single matrix remains
`verified: false`; this tool checks the required consecutive-run policy.
"""
import json
import subprocess
import sys

STEP = 'Combined APIC live player diagnostic (not certification)'
COMMON = {
    'NEXUS_EXT4_FILE_FSYNC_UNMOUNT_MATCH', 'NEXUS_FRAME_COMPLETE',
    'NEXUS_FB0_PATTERN_WRITTEN', 'NEXUS_DRM_VIRTIO_GPU_VERSION_OK',
    'NEXUS_DRM_KMS_PATTERN_SUBMITTED', 'NEXUS_BINDER_ASHMEM_DEVICES_OK',
    'NEXUS_PRIVATE_COM2_EXACT_QUERY_MATCH', 'NEXUS_USERSPACE_READY',
    'NEXUS_LIVE_INPUT_DEVICE name=Nexus Input id=0006:5358:454e:0001',
    'NEXUS_TOUCH_BOUNDS_OK min=0 max=32767', 'NEXUS_LIVE_INPUT_EXACT_OK',
    'tsc_final_clocksource', 'no_tsc_unstable', 'no_watchdog_skew',
    'no_kernel_lockup_or_hung_task', 'submillisecond_monotonic',
    'monotonic_tsc_interval_agrees', 'legacy_pic_masked',
    'all_target_queues_masked_pic', 'exit_success', 'exact_events',
    'framebuffer_exact', 'player_presented', 'base_unchanged', 'block_irq',
    'gpu_irq', 'gpu_standard_scanout_committed', 'input_irq', 'bridge_irq',
    'no_gpu_compatibility_ack', 'no_kernel_panic',
}


def check_samples(samples):
    if len(samples)!=3 or {s.get('cpus') for s in samples}!={1,2,4}:
        raise ValueError('matrix must contain exactly one sample for 1, 2, and 4 CPUs')
    for sample in samples:
        n=sample['cpus']
        required=COMMON|{f'NEXUS_SMP_AFFINITY_OK cpus={n}', f'NEXUS_SMP_RDTSC_NONDECREASING cpus={n}'}
        required|={f'cpu{cpu}_{suffix}' for cpu in range(n)
                   for suffix in ('guest_block_irq','effective_affinity','ioapic_destination','window_observed')}
        if not required<=sample.keys():
            raise ValueError(f'CPU {n} missing checks: {sorted(required-sample.keys())}')
        failed=[key for key,value in sample.items() if key!='cpus' and value is not True]
        if failed: raise ValueError(f'CPU {n} failed checks: {failed}')


def certify(sha, runs, emulator):
    """Runs newest first, including any failed/in-progress combined runs."""
    if len(runs)<3: raise ValueError('fewer than three consecutive combined runs')
    chosen=runs[:3]
    if len({run['databaseId'] for run in chosen})!=3: raise ValueError('repeated run ID')
    for run in chosen:
        if run['headSha']!=sha or run['status']!='completed' or run['conclusion']!='success':
            raise ValueError(f'combined run {run["databaseId"]} is not green on target SHA')
        check_samples(run['samples'])
    if emulator.get('headSha')!=sha or emulator.get('status')!='completed' or emulator.get('conclusion')!='success':
        raise ValueError('Emulator CI is not green on target SHA')
    return {'verified':True, 'sha':sha, 'whp_runs':[r['databaseId'] for r in reversed(chosen)],
            'emulator_ci_run':emulator['databaseId'],
            'scope':'Linux test kernel, synthetic Win32 input and software 2D KMS; not Android, physical input or 3D',
            'caveat':'nmi_watchdog=0; absence of warnings does not prove an active independent watchdog'}


def gh(*args):
    return json.loads(subprocess.check_output(['gh',*args],text=True))


def main():
    if len(sys.argv)!=2 or len(sys.argv[1])!=40: raise SystemExit('usage: certify_native_apic.py <exact-40-character-sha>')
    sha=sys.argv[1]
    repo=gh('repo','view','--json','nameWithOwner')['nameWithOwner']
    branch=subprocess.check_output(['git','branch','--show-current'],text=True).strip()
    fields='databaseId,headSha,status,conclusion,event'
    recent=gh('run','list','--branch',branch,'--workflow','native-apic.yml','--limit','100','--json',fields)
    combined=[]
    for run in recent:
        if run['headSha']!=sha or run['event']!='workflow_dispatch': continue
        # Do not skip an unfinished dispatch on the target SHA: its kind and
        # outcome are not yet reliable, so the consecutive gate stays closed.
        if run['status']!='completed': raise ValueError(f'run {run["databaseId"]} is still in progress')
        details=gh('run','view',str(run['databaseId']),'--json','jobs')
        matches=[(job,step) for job in details['jobs'] for step in job.get('steps',[]) if step['name']==STEP and step['conclusion']!='skipped']
        if not matches: continue
        if len(matches)!=1: raise ValueError('ambiguous combined job')
        job,step=matches[0]
        annotations=gh('api',f'repos/{repo}/check-runs/{job["databaseId"]}/annotations?per_page=100')
        prefix='APIC_LIVE_CHECKS='
        run['samples']=[json.loads(a['message'][len(prefix):]) for a in annotations if a['message'].startswith(prefix)]
        combined.append(run)
        if len(combined)==3: break
    emulators=gh('run','list','--branch',branch,'--workflow','Emulator CI','--limit','100','--json',fields)
    green=next((r for r in emulators if r['headSha']==sha and r['conclusion']=='success' and r['status']=='completed'),{})
    print(json.dumps(certify(sha,combined,green),indent=2))


if __name__=='__main__':
    main()
