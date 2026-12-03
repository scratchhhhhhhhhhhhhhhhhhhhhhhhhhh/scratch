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
