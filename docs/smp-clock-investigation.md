# SMP clock investigation (not certified)

The 1/2/4/8-vCPU combined-device milestone remains open. These are diagnostic
observations, not a substitute for an invariant-TSC contract, TSC_ADJUST
emulation or three consecutive combined-device runs.

* [APIC run 47086148808](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47086148808)
  on `5f01eb8b33cbe9b3339699575441df45e185cfa0` passed its stricter
  Linux clock oracle and existing APIC/disk checkpoints. This is not the
  combined GPU/input/Binder/Ashmem gate. In its 8-vCPU baseline sample,
  the PIT generated 1321 edges, 200 were coalesced within polls, and 1116
  were delivered by the IOAPIC. The clock stayed selected as TSC in that
  sample. These counters cover the whole run, not a watchdog interval.
* [APIC run 47087244917](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47087244917)
  on `4b41dad` failed the new no-unstable-clock oracle in its third clean
  ext4 sample (8 vCPUs), even though the disk and monotonic checks passed.
  The watchdog reported a 1367 ms skew over a 512 ms refined-jiffies
  interval, marked `tsc-early` unstable, then Linux selected `tsc`.
  The PIT generated 1101 edges, with 189 coalesced within polls and 910
  IOAPIC deliveries over the complete run. The full evidence is retained
  in the run's `native-apic-os-evidence` artifact; the extracted clock
  summary is in [inspection 47087835138](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47087835138).
  This shows lost/coalesced reference ticks are plausible contributors,
  not that they caused this particular watchdog failure or rule out TSC skew.
* In the latter run WHP returned `0xc0350005` for the `TscAdjust` register
  on this host, whereas another host in run 47086148808 returned success.
  A register enum's presence in SDK headers therefore does not establish
  runtime availability. Initial stopped VPs reported equal TSC values and
  zero virtual offsets on both hosts; after AP INIT recreation, sequential
  TSC observations advanced with host time. These observations do not measure
  concurrent guest skew or prove the TSC_ADJUST write semantics.

The three synthetic power MSRs are per-vCPU inert latches, not host frequency
control. The Windows `smp-smoke` fixture exercises all three through actual
WHP exits, with read/write high and low halves; the
[foundation run 47087241874](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47087241874)
passed. Unknown MSRs still fault. TSC_ADJUST is intentionally **not** modeled
as an inert latch because it must affect the guest clock correctly.

An AP CLI/HLT is accepted only when an explicit VM stop had already been
observed at the exit. A halt observed earlier remains an error even if the BSP
stops later. This shutdown race policy still needs a dedicated OS shutdown
and mid-run-crash test; it does not establish the order of the older panic.

## Run 47088046553: exact watchdog diagnostic

The fourth baseline sample (4 vCPUs) in
[run 47088046553](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47088046553)
contains, interleaved with PID1 tick output:

```text
clocksource: timekeeping watchdog on CPU2: Marking clocksource 'tsc-early' as unstable because the skew is too large:
clocksource:                       'refined-jiffies' wd_nsec: 512032000 wd_now: fffedc88 wd_last: fffedc08 mask: ffffffff
clocksource:                       'tsc-early' cs_nsec: 1987554119 cs_now: 21b50768f cs_last: f99c6af1 mask: ffffffffffffffff
```

The preserved serial ends during the next `clocksource:` line, because the
checkpoint stopped when PID1 became ready; do not infer the omitted text.
The preserved sample is accessible via
[inspection 47088516189](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47088516189).
This is specifically a watchdog comparison (B), not a `tsc_sync.c` warp
message (A). The log also reports `tsc: Fast TSC calibration failed` followed
by `tsc: Detected 2445.425 MHz processor`; the supplied early rate was derived
from WHP's 2,445,425,222 Hz capability. This does not independently verify
that WHP's guest TSC actually advanced at that rate, nor prove that the
reference clock, rather than TSC or calibration, caused the mismatch (C).
The 4-vCPU sample had 802 generated PIT edges, zero coalesced within polls,
and 798 IOAPIC deliveries over the entire run. IOAPIC delivery alone does not
establish guest timer handling: repeated edges can coalesce in LAPIC IRR or
remain undelivered while the destination is preempted or masks interrupts.

## LAPIC delivery evidence

[Run 47089679871](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47089679871)
failed on 5 vCPUs. The watchdog compared 2,024,665,134 ns of `tsc-early`
against 512,032,000 ns of `refined-jiffies`, then Linux switched to
`refined-jiffies`; PID1 reported `NEXUS_CLOCK_NO_SUBMS_DELTA` and panicked.
The preserved failure is exposed in
[inspection 47090011217](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47090011217).
In the complete run, 942 PIT edges were generated, 102 coalesced in PIT
polls, 836 were delivered through IOAPIC pin 2, and 433 destination requests
found the same vector already pending in LAPIC IRR. The latter counter includes
early boot before the watchdog starts and counts destinations rather than
elapsed ticks; it proves a second place where arrivals can coalesce, not the
amount of loss during this particular watchdog interval. Successful 1–4 CPU
samples also had hundreds of such collisions, underscoring that run-wide
counts alone cannot establish the cause. Stage snapshots now make it possible
to narrow this observation without claiming exact watchdog-window timing.

[Foundation 47089681468](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47089681468)
passed a real WHP fixture that executes an AP CLI/HLT both before and after
an explicit host stop observation, checking the same classification used by
the AP worker. This synthetic stop is not Linux graceful-shutdown coverage.

## Clock-marker snapshots and WHP control probes

[Run 47090265235](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47090265235)
failed at 6 vCPUs. In its preserved
[clock summary 47090739842](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47090739842),
the early-TSC serial marker snapshot reported generated/poll-coalesced/IOAPIC
transfers/LAPIC IRR collisions of `410/142/257/171`; the unstable-clock marker
snapshot reported `806/215/580/194`. Both poll and LAPIC IRR coalescing thus
occurred between those observer snapshots. They are not exact watchdog start
and end samples, so they do not apportion the reported 343 ms skew or prove
that the TSC is correctly synchronized.

[WHP foundation run 47091882556](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47091882556)
passed a separate disposable-VM probe on its Windows runner:

* This host accepted the legacy MSR-exit bitmap with TSC-write exits. Guest
  WRMSR `0x10`, and guest WRMSR/RDMSR `0x3b` as unhandled MSRs, actually
  exited to the host in the probe. This is a host observation, not a promise
  that another WHP implementation will treat `0x3b` as unhandled.
* Setting `WHvX64RegisterTscVirtualOffset` returned `0xc0350005`. Setting the
  `WHvX64RegisterTsc` register was accepted and shifted a subsequent guest
  `RDTSC` by approximately the requested 2^40 ticks. That single-vCPU test
  does not yet validate relative adjustments, cross-vCPU skew or AP reset.
* The probed per-MSR action-list configuration reached partition setup but
  `WHvSetupPartition` returned `0xc0350006`; we cannot rely on that
  configuration on this runner. No production partition was changed by these
  disposable tests.

Correct `TSC_ADJUST` support still requires both coherent TSC-write and adjust
semantics, per-vCPU state and reset behavior, and a verified way to intercept
or otherwise account for *all* relevant accesses on each supported host. A
latch that changes without affecting guest `RDTSC`, or intercepting TSC writes
while leaving a host-managed adjust register stale, would be incorrect. The
probe does not activate either behavior in the production VM.

### Catch-up gate and guest TSC rate observation (2026-11-24)

The APIC clock checkpoint now fails closed if its final `NATIVE_PIT_DIAG`
record is missing or has more than four deferred periods. Four is a small
backlog guard, **not** a measurement or proof of sub-millisecond time accuracy;
the independent guest sub-millisecond/monotonic and TSC watchdog checks remain
required. The bounded replay policy is a virtual-device policy, not physical
8254 behavior. PIT periods accumulated while the route is masked are discarded
rather than replayed when it is unmasked.

The prior green APIC matrix on `ccb3ce5` did not establish that replay keeps up:
[run 47098271389](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47098271389)
last sample (2 vCPUs) recorded 1507 generated, 649 deliveries, 648 replayed,
and 756 still pending. On `6ef0880`, the tightened checkpoint correctly failed
[run 47099501321](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47099501321)
at 2 vCPUs with 397 pending. After preventing masked-edge replay,
[run 47100128822](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47100128822)
still failed at 1 vCPU with 724 pending (846 generated, 109 delivered). These
are whole-run counts; debt discarded on reprogramming/route changes and early
PIC routing mean the counters are not an exact lost-tick count. The route was
`0x100000000000830`, and IRR collisions were zero. The cause of the slow
replay needs further investigation; passing the older guest-only checks did
not prove timer delivery was fixed.

A new disposable real-WHP guest executes two RDTSCs separated by a host wait,
with monotonic-time bracketing around both VP runs. In
[foundation run 47100118389](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47100118389),
the resulting rate bounds were 2,296,996,320–2,302,977,620 Hz versus WHP's
2,299,999,492 Hz. This measures guest TSC progression against the host monotonic
clock on that VP and includes scheduling/entry/exit uncertainty. It is not an
independent host hardware counter measurement, proof of invariance or cross-CPU
synchronization, nor proof that a different APIC run used the same clock rate.

Phase 2 remains uncertified. The APIC path currently rejects player and
framebuffer output, and GPU/input probes; the combined SMP + live input +
GPU/display + COW ext4 + binder/ashmem checkpoint has not been implemented or
run. CPUID `0x40000010` and invariant/constant/nonstop claims, active initial
TSC baseline synchronization, and a delivery solution that meets the strict
backlog/clock gate remain open. No Phase 3 readiness is implied.

### Interrupt-window, PIT handoff and CPUID follow-up (2026-11-24)

This section supersedes the earlier bounded-replay policy and its backlog
threshold. The APIC path now models at most one pending edge/vector and does
**not** replay an artificial queue of missed PIT ticks. When GSI2 is masked,
its target is not eligible, or PIT channel 0 is not periodic, periodic periods
are not accumulated as debt. The legacy PIC mask is independent of the IOAPIC
mask: a masked PIC IRQ0 does not mask an unmasked IOAPIC GSI2. Mask/unmask,
reprogramming, multiple elapsed periods, and no stale replay are covered by
platform unit tests. The new whole-boot `coalesced_active <= 4` guard is an
intentionally conservative diagnostic gate, not a measurement of an exact
watchdog interval; the larger counts below still fail it. Before certification
it needs an interval-aware replacement that distinguishes guest-IF-disabled
boot periods and the handoff from genuine active-clockevent loss, together with
an independent guest-versus-host elapsed-time oracle. Merely observing no FIFO
or allowing the whole-boot guard to be bypassed is not a timer fix.

The exact historical state in [run 47100128822](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47100128822)
was not fully recorded. Its snapshots show GSI2 route `0x100000000000830`,
whose IOAPIC mask bit 16 is **clear**; they do not prove the entire intervening
route history. In a newly instrumented reproduction
[47103222616](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47103222616),
mode 2 reload was 4773 (~250 Hz, about 4 ms per period), the PIC IRQ0 was
masked, IOAPIC GSI2 was unmasked, and LAPIC timer LVT `0x300ec` was masked
with initial count zero at both snapshots. The GSI2 vector was in CPU0's IRR,
not in its ISR. At the ready snapshot 28,904 pending-vector injection checks
found guest IF clear: 7,364 immediately followed COM1 I/O exits and 20,048
followed other I/O exits. In [47103534877](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47103534877),
20,016 of the latter followed port `0x64`, the i8042 status port. The emulator
currently accepts unimplemented i8042 commands without a response. Linux v6.6
polls i8042 under `spin_lock_irqsave`, up to 10,000 iterations with 50 us
udelay per read timeout; this supports a likely explanation for the long
interrupt-disabled stretch, not a direct trace proving the exact command in
the original run. A separate `i8042.noaux` comparison is diagnostic only and
is never a certification substitute.

WHP's delivery-window notification was exercised by a disposable real guest
that executes CLI, an I/O exit, then STI/NOP; the observed exit was reason 7
with IF set ([foundation 47106506747](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47106506747)).
The APIC loop now requests this notification when an eligible pending interrupt
is blocked by IF or the interrupt shadow, clears it after delivery/window exit
and on worker teardown, and falls back to periodic cancellation if the host
rejects the register. The one-millisecond timer pump remains for new timer
edges; it is not a real-time scheduling guarantee. In a non-certifying
[1/2/4/6/8 diagnostic matrix 47105422893](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47105422893),
the ready snapshots showed mode 0 and an active periodic LAPIC timer, with
46–52 whole-boot coalesced PIT periods and actual notification exits; the older
watchdog failure did not recur in these samples. It is not possible to compute
how much of the old watchdog skew disappeared because that run did not capture
matching watchdog intervals. On 6/8 vCPUs the maximum measured run bracket was
155–372 ms; this includes host scheduling and RAM-gate acquisition and is not a
measurement of uninterrupted guest execution, but clearly precludes a blanket
claim of prompt wakeup under oversubscription.

The APIC profile now advertises hypervisor presence with the custom twelve-byte
vendor `NexusNexusVM`, maximum leaf `0x40000010`, zero feature leaves in between,
and the VMware-compatible frequency layout (EAX WHP-reported TSC kHz rounded
down, EBX software LAPIC bus 100000 kHz). It does not impersonate VMware, KVM
or Hyper-V or advertise their other interfaces. A real guest CPUID fixture in
[foundation 47106923687](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47106923687)
read the advertised vendor/frequencies and hypervisor bit; WHP capability was
2,445,434,202 Hz and leaf EAX was 2,445,434 kHz. The observed guest
`CPUID.80000007H:EDX[8]` was set by WHP on that host; it was not newly forced
by this code and a 250 ms rate probe does not prove host invariance, drift
bounds, suspend behavior or migration safety. CPUID leaf 0x15 remains derived
from the WHP capability, not an independent host clock measurement.

Linux v6.6's `check_system_tsc_reliable` disables the TSC clocksource watchdog
if CONSTANT_TSC, NONSTOP_TSC and TSC_ADJUST are all present and the node count
is within its bound; both AMD and Intel setup derive the first two from the
invariant-TSC bit. Thus a lack of watchdog warnings does **not** prove the
watchdog ran, nor that timer delivery was sound. The custom signature is not a
recognized Linux hypervisor ABI and does not, by itself, provide a Linux
paravirtualized clock. Actual guest flags and watchdog configuration still need
runtime verification across hosts. See Linux v6.6
[`tsc.c`](https://github.com/torvalds/linux/blob/v6.6/arch/x86/kernel/tsc.c),
[`amd.c`](https://github.com/torvalds/linux/blob/v6.6/arch/x86/kernel/cpu/amd.c),
and [`intel.c`](https://github.com/torvalds/linux/blob/v6.6/arch/x86/kernel/cpu/intel.c).

The combined 1/2/4-vCPU COW/ext4 + GPU/display + live input + binder/ashmem
checkpoint still does not exist. Three consecutive green runs on one SHA and
green Emulator CI are still required; neither diagnostic matrices nor older
separate-device runs count. Phase 2 remains open and Phase 3 has not begun.

### Post-handoff interval instrumentation (in progress)

The APIC fixture now brackets two guest `CLOCK_MONOTONIC` syscalls with
serialized RDTSC reads on the last CPU selected by `sched_setaffinity`, with a
1.2 s nanosleep between samples. The oracle converts cycles with the WHP
reported frequency, requires 1–10 s elapsed, caps each read bracket at
5 ms, and allows 1 ms outside the resulting TSC interval. This is not an
independent clock comparison when Linux itself uses TSC for CLOCK_MONOTONIC,
and the capability is not proof of invariance or safe migration.

Serial-observer snapshots bound an approximate, slightly wider interval that
includes marker output, not the precise guest instructions. They compare
lifetime PIT active-coalescing and per-LAPIC elapsed-expiration/IRR-coalescing
counters. Missing, malformed, reversed or inconsistent observations fail the
strict oracle; PIT must be nonperiodic at the boundaries with no periodic
restart between them and the selected CPU's LAPIC timer must be unmasked and
programmed at both boundaries. The interval must contain a LAPIC expiration
and at most four combined coalesced periods. The counts do **not** purport to
measure IF-enabled windows and coalesced one-shot reprogramming is not
invented or replayed. These checks are a post-handoff diagnostic on one short
interval, not proof of all timer behavior or that Linux's watchdog ran. Strict
checks also reject watchdog/skew output and clocksource instability. The 1/2/4
CPU matrix and separate disk fixtures are not the required combined-device
certification; GPU/display/live input on the APIC path and active initial TSC
baseline synchronization remain unfinished.

On commit `d3b58fd`, strict separate APIC and disk checkpoint run
[47112429232](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47112429232)
passed with the original 200 ms measurement. Diagnostic-only run
[47112434664](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47112434664)
reported every interval check true at 1/2/4/6/8 CPUs; the 6/8 cases are not
certifying. Neither run exercised the combined devices. The measurement was
then lengthened to 1.2 s to cover more than a nominal watchdog interval, but
this still cannot establish that Linux enabled its watchdog. The longer
measurement needs fresh CI validation.

The longer 1.2 s strict run
[47113347479](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47113347479)
failed the interval gate on the 1-vCPU ext4 clean-reopen sample: LAPIC
expirations rose 921→1223 while coalesced periods rose 840→845; active PIT
coalescing stayed 83→83. The allowed combined delta is four, so five fails;
clock delta, watchdog-message, and other checks passed for that sample. This
is not proof of five periods lost while interrupts were enabled, nor proof of a
specific root cause. The earlier 200 ms success cannot discharge this failure.
Do not relax the threshold or declare Phase 2 complete. Added separate
cumulative counts for multiple periods in one timer advance versus the first
edge colliding with a pending IRR bit, to distinguish where to investigate;
these remain observer-delimited diagnostics, not continuous IF evidence.

In [47114075070](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47114075070)
on `b3a5ba2`, the 1-vCPU baseline again failed the strict interval gate:
302 expirations and five coalesced periods during the observer window. The
new breakdown reports zero batch coalescences and five collisions with an
already-pending IRR bit. This does not distinguish time spent IF-clear,
interrupt shadow, pending injection, or host scheduling delays. On `3c70ef9`,
[47114169306](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47114169306)
also failed interval coalescing in a 2-vCPU ext4 reopen; its clock agreement,
watchdog-message and remaining listed checks passed. Further attribution and
a genuine fix are needed, not a looser threshold.

### Continuous in-service proof and initial TSC setup

The strict interval check now permits coalescences only when the timer vector
was provably in service across the entire timer-advance interval. A proof
starts only at a stopped-VP observation with the modeled timer ISR bit set
and WHP's pending-interruption register clear (injection consumed). Any ISR
acknowledge/EOI or timer configuration write invalidates the proof. Sampling
IF, interrupt shadow, or TPR at the end of a WHP run cannot establish their
state at the earlier expiration, so those cases are not excused: they remain
unclassified and fail closed, even if guest blocking is plausible. Unclassified
is **not** a claim that the engine stalled. No unclassified period or active
PIT coalescence is allowed in this strict interval; the previous four-period
allowance is superseded. The existing serial-observer timing, TSC correlation,
and watchdog-disabled caveats still apply. More work is required to observe
IF/shadow transitions and distinguish proven engine stalls from unknown time.

All vCPUs are now actively written to TSC baseline zero while stopped, before
any vCPU thread enters guest execution. A readback must match on every VP;
the native backend also requires initial TSC_ADJUST to read zero or refuses
the VM. This is initialization and stopped-VP verification, not a measurement
of simultaneous running-vCPU skew or evidence of migration safety. The real
WHP/Linux gates must validate it across supported backends; no combined-device
or Phase 2 certification is claimed by this change.

[47116865215](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47116865215)
on `ddb266f` failed the stricter unknown-coalescence gate on its first 1-vCPU
baseline: 302 LAPIC expirations and eight coalescences during the observer
window, none covered by the continuous-ISR proof; PIT coalescence was
unchanged. The native WHP backend initialized and read back TSC zero on that
CPU. The result does not establish IF at expiration or prove those eight were
engine stalls. Foundation and executable build passed on that commit.

The generated diagnostic initramfs can now compose ext4, display, GPU,
Binder/ashmem and input fragments without duplicate labels or repeated
`devtmpfs` mounts; its archive includes `/mnt` in IPC/input modes. Unit tests
only check structure and do not demonstrate that the combined fixture boots,
that live UI input reaches the guest, or that the APIC path supports those
devices. Device wiring and the actual combined checkpoint remain outstanding.

For follow-up attribution, each VP logs at most 64 coalescing observations
within the serial-observer interval. The record includes the elapsed advance,
last exit type/port, stopped-VP flags, interrupt state, pending injection and
exception, RIP, modeled ISR, and PPR. These are **after-interval samples**:
none proves the IF/shadow state at the actual deadline or classifies an
unknown period as blocked or as an engine stall. Logging itself can affect
scheduling and the bounded sample list is not a complete event history.

In [47117609755](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47117609755)
on `f6dfa7a`, the 1-vCPU sample had five unclassified coalescences out of
302 LAPIC expirations, and zero proved in-service coalescences. All five
stopped-VP samples had IF clear and followed UART port exits (`0x3fd` or
`0x3f8`); this is consistent with serial output with interrupts disabled,
but is not a continuous-state measurement and does not prove the state at
any expiration. The strict oracle correctly failed. The same run reported
successful stopped-VP TSC initialization using the software MSR backend;
the earlier `ddb266f` run observed it with the native backend on 1 CPU.
Neither observation proves running-vCPU clock synchronization.

The SMP PID1 fixture also samples serialized RDTSC immediately before and
after each `sched_setaffinity` migration and refuses a backward result. Both
baseline and disk checkpoints require the per-CPU marker. Migration and host
scheduling latency can hide smaller cross-vCPU skew, so this is a regression
probe, not proof of simultaneous synchronization or a replacement for the
combined-device gate. This addition requires a fresh real-WHP run.

### Observable-clock oracle revision

The requested Phase 2 clock criterion is now guest `CLOCK_MONOTONIC` versus
bracketed RDTSC over the post-PID1 interval with strictly less than 2% error,
1–10 seconds guest elapsed, and each sample bracket at most 5 ms. The RDTSC
conversion uses the WHP frequency capability; guest TSC-based monotonic time
is correlated with RDTSC, so this is not an independent wall-clock guarantee.
The full boot serial log is checked for TSC instability and watchdog-skew
warnings, with CPU-online/affinity and monotonic markers still required.

PIT/LAPIC coalescing is now informational only, including proved-in-service
and unclassified deltas when snapshots exist. Missing or high diagnostic
counts cannot fail this clock oracle. Unclassified does not mean
engine-stalled or guest-blocked. Older descriptions of a coalescing threshold
and zero-unproven gate above are historical and superseded. A successful
separate APIC clock run remains distinct from the required combined-device
checkpoint and cannot certify Phase 2.

### APIC block/COM2 missing READY investigation

The earlier [47121265885](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47121265885)
reached exact block readback and the guest's exact COM2 query marker but timed
out waiting for READY. It had one vCPU, so AP-thread contention cannot explain
that specific failure. It did not capture enough device state to prove its
cause directly.

A reproduction, [47123895132](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47123895132),
added endpoint snapshots: GSI5 had four IOAPIC deliveries and the block device
four completions, no pending block work or asserted IRQ. GSI3 had 137 IOAPIC
deliveries, and the bridge had received its complete response (117 bytes,
result true, empty partial line and transmit queue); COM2 IRQ was deasserted.
The snapshots do not prove latency, the timing of every interrupt, or behavior
of AP-targeted IRQs under load. In this reproduction the guest nevertheless
never printed READY.

The Linux v6.6 `devkmsg_write` implementation returns the full byte count even
when its per-open rate limiter discards a userspace write, and initializes a
fresh rate limiter for each open. The PID1 fixture produces more than the
standard burst of ten messages before READY. This suggested a missing marker,
not an incomplete COM2 response. The test-only kernel command line now uses
`printk.devkmsg=on` to disable that **userspace /dev/kmsg write** throttling;
this does not suppress kernel watchdog warnings. With this change the complete
existing APIC/block/ext4/COM2/fault checkpoint passed at
[47124731502](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47124731502).
That result supports the rate-limit explanation but does not retroactively
prove the original run's exact kernel state. The checkpoint is not the combined
GPU/display/live-input device gate and does not certify Phase 2.

For routing, the current APIC platform mirrors COM2 to IOAPIC GSI3 and block
to GSI5, then the redirection table selects a LAPIC IRR; each VP's run loop
handles pending injection, HLT wake, and interrupt-window notifications. A
model regression covers GSI3 and GSI5 directed to CPU1 rather than CPU0; the
existing end-to-end SMP and disk tests do not establish that Linux routed a
real device IRQ to an AP. GPU and input remain unavailable on the APIC path;
no IRQ7/IRQ9 device delivery or live-player claim is made here.

The expanded driver-capable SMP test kernel and the existing (not combined)
APIC checkpoint also passed in
[47124866559](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47124866559).
Enabling kernel drivers alone does not wire the devices into the hypervisor.

### Combined APIC device bring-up and an important GPU limitation

The experimental APIC fabric now routes the block, GPU and input transports
through the shared stopped-vCPU RAM rendezvous and IOAPIC; the player reads
its framebuffer snapshot only under that same gate. A scripted-input matrix
passed in [47129284326](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47129284326).
A live-player matrix passed its then-current checks at 1/2/4 vCPUs in
[47130964615](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47130964615):
exact synthetic Win32-to-evdev event records (including touch bounds), ext4,
COM2, binder/ashmem, simple framebuffer pixel capture and presentation, DRM
version discovery, clock interval and serial watchdog checks. This is neither
physical-device testing nor Android certification.

**These results do not establish a working standard virtio-gpu rendering
path.** The current GPU transport acknowledges Linux requests outside the
engine's custom 24-byte command model without executing those requests, and
`DRM_IOCTL_VERSION` merely identifies the driver. The captured 0xc0000000
surface is the separate simplefb software framebuffer, not evidence that a
standard DRM resource/scanout command rendered pixels. The live checkpoint
now explicitly rejects compatibility acknowledgements; genuine protocol
support and a guest-rendered GPU readback/scanout test are still needed. The
previous green run is diagnostic only, not a Phase 2 pass.

IOAPIC per-target queue counters and model tests for APs 1, 2 and 3 help trace
routes but are not proof that a Linux guest handler executed on those APs.
Actual AP-directed device IRQ execution remains unverified. No three-run
combined certification or Phase 3 work is claimed. Kernel lockup warnings are
scanned in the full serial log; absence of a warning does not prove that a
particular watchdog was configured and running (`nmi_watchdog=0` is present).

### Four-vCPU affinity fixture failure (supersedes the earlier GPU status)

Run [47139114217](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47139114217)
reached the live-device fixture but failed before issuing the first targeted
block read: after requesting CPU 1, the guest saw effective affinity CPU 3.
It is not evidence that the IOAPIC delivered an interrupt to the wrong CPU.
Linux 6.6's `irq_set_affinity_locked` can defer a migration until an IRQ; the
fixture had required the effective mask to change *before* issuing that IRQ.
The fixture now drives bounded direct reads to allow migration, then checks the
effective mask and separately measures at least two subsequent guest handler
counts for each CPU, with both PIC masks read back as `ff`. It also tests CPU 0.
A host-side route record includes the programmed IOAPIC entry and the selected
LAPIC's physical ID, logical destination register, and software-enable state;
separate bounded WHP interrupt-window samples are diagnostic only. These
changes need fresh WHP evidence; an affinity request by itself is not proof of
routing or handler execution.

Standard virtio-gpu 2D resource handling has since been added. The combined
fixture draws a KMS dumb buffer with a pattern deliberately distinct from the
simplefb pattern, and checks the captured output and player submission. A
partial run observed matching KMS output at 1/2/4 CPUs, but the four-CPU IRQ
failure means that run was not a combined pass. This is software 2D, not virgl,
3D acceleration, Android boot, or a physical-input test.
