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
