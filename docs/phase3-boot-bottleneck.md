# Why the boot stops before Home: what two deaths named

This records what the diagnostic diary established about the failure that keeps
the guest from reaching `sys.boot_completed=1`, and — just as importantly — what
it did **not** establish. It is written against run `47686693691` (900 s window,
2 vCPU, disk `47614608883`) and the earlier 900 s run `47625730147`.

## The premise this corrects

The working assumption for this phase was a "cold-boot package scan / dexopt
tax": that the guest spends its budget compiling system apps, and that the fix
is a dexopt property change. **The measurements do not support that.**

* Every `pm.dexopt.*` stage and `dalvik.vm.systemservercompilerfilter` is
  already `verify`, `dalvik.vm.usejit=true`, `usejitprofiles=false`, and all
  three dex2oat flag sets carry `--no-watch-dog`. There is no `speed` filter and
  no `speed-profile` left to turn down; the only further step is `skip`.
* On the previous long run, the process list taken at tick 15 — i.e. while the
  boot was still stalled — showed **no dex2oat at all**. The hot process was
  `zygote64` at 54.7% CPU.
* On this run dex2oat *did* appear, but it was a **32-bit app-compilation** pass
  (`dex2oat32` compiling `com.google.android.material`, `com.google.protobuf`,
  `androidx.recyclerview` classes, `dex2oat took 7.438s (0 cpu) (threads: 1)`),
  driven by `UpdatePackagesIfNeeded`. It is a real cost, and it is one reason
  the boot is slow, but it is not what ends the boot.

Compilation is a tax on a slow boot. It is not the cause of a boot that dies.

## The cause: two separate deaths, both named

The framework started twice and was destroyed twice inside 600 s of guest
uptime. Both deaths left a stack.

### Death 1 — `system_server` SIGSEGV in a codec thread

```
F/libc (331): Fatal signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0
              in tid 708 (NDK MediaCodec_), pid 331 (system_server)
  #00 libc++.so        std::__1::basic_string<...>
  #01 libcodec2_vndk.so  C2AllocatorIon::setUsageMapper(...)
  #02 libcodec2_vndk.so  UseComponentStoreForIonAllocator(...)
  #03 libcodec2_vndk.so  C2PlatformAllocatorStoreImpl::fetchIonAllocator()
  #04 libcodec2_vndk.so  C2PlatformAllocatorStoreImpl::fetchAllocator(...)
  #05 libsfplugin_ccodec.so  CCodecBufferChannel::start(...)
  #06 libsfplugin_ccodec.so  CCodec::start()
  #07 libsfplugin_ccodec.so  CCodec::onMessageReceived(...)
  #08 libstagefright_foundation.so  AHandler::deliverMessage(...)
  #09 libstagefright_foundation.so  AMessage::deliver()
```

A null dereference inside the **codec2 Ion allocator lookup**, reached from
`CCodec::start()` in a thread the framework itself started. The allocator store
is consulted while building the allocator's usage mapper; on this VM there is no
Ion-backed allocator to find, and the code path dereferences what it did not
get. `com.android.networkstack.process` (pid 861) was concurrently at ANR on
`IActivityManager.registerReceiverWithFeature` from
`TetheringService.onCreate` → `EntitlementManager.<init>`, then killed
`bg anr`; `zygote` reported `Exit zygote because system server (pid 331) has
terminated` and init restarted the whole framework.

This is upstream AOSP 11 code meeting a VM without an Ion allocator — not our
code, and not a property. The lever is to not reach that path during boot:
`C2PlatformAllocatorStore`'s Ion entry (`android.hardware.media.c2@1.0` ion
allocator, selected via `debug.stagefright.c2-poolmask` / codec service
registration) is only consulted when something starts a codec in the framework
process. Nothing in a bare boot needs one.

### Death 2 — Watchdog kill with `systemReady()` on the stack

```
W Watchdog: *** WATCHDOG KILLING SYSTEM PROCESS: Blocked in handler on main thread (main)
  at ActivityManagerService.registerReceiverWithFeature(ActivityManagerService.java:15640)
  at ContextImpl.registerReceiverInternal(ContextImpl.java:1626)
  at ContextImpl.registerReceiverAsUser(ContextImpl.java:1601)
  at com.android.internal.content.PackageMonitor.register(PackageMonitor.java:98)
  at StorageManagerService.snapshotAndMonitorLegacyStorageAppOp(StorageManagerService.java:2058)
  at StorageManagerService$Lifecycle.onUserStarting(StorageManagerService.java:296)
  at SystemServiceManager.onUser(SystemServiceManager.java:343)
  at SystemServiceManager.startUser(SystemServiceManager.java:258)
  at ActivityManagerService.systemReady(ActivityManagerService.java:9764)
  at SystemServer.startOtherServices(SystemServer.java:2265)
```

**This is the phase answer.** "Phase 71" is not a boot phase in the
`PHASE_BOOT_COMPLETED` sense and there is no step 71 in our code — the number was
a counter over sampled records. What it counted is the sequence that stops here:
the framework gets through `StartOtherServices`, through the package scan, all
the way to `ActivityManagerService.systemReady`, and dies inside the **user-0
bring-up** that `systemReady` performs — `SystemServiceManager.startUser` →
each service's `onUserStarting` → `StorageManagerService` snapshotting legacy
storage — before `startHomeOnAllDisplays` is ever reached.

Read the three frames together with AOSP 11 source to see the actual shape:

* `snapshotAndMonitorLegacyStorageAppOp` iterates installed applications calling
  `mIAppOpsService.checkOperation(...)` — a **oneway→sync binder round trip per
  installed app**, so the stripping already applied (this is why fewer apps
  should help here too).
* It then constructs a `PackageMonitor` and calls `monitor.register(...)`, which
  registers a receiver through `IActivityManager`.
* `registerReceiverWithFeature` is **AMS's own method**. So the main thread has
  called a synchronized method of the service it *is*, through binder, on the
  main thread — the classic self-deadlock shape. That it is at line 15640
  (`mRegisteredReceivers.put(...)`, inside `synchronized (this)`) rather than at
  the entry of the method means the reentrant call got in and blocked on
  something inside the critical section, not on the monitor at the door.

The Watchdog struck at exactly the point `systemReady` had been blocked for its
half-timeout, and `WAITED_HALF` ×8 with no kill earlier in the run shows this is
not a one-off: the same window was entered and survived several times.

## What is not yet established

* **Which** innermost monitor, and who held it. The stack names the frames but
  the Watchdog dump does not name the lock owner. Run `47689615502` adds a
  per-tick `NEXUS_SS_MONITOR` probe for ART's `Long monitor contention with
  owner <thread> at <frame>` lines, which names the holder and would settle
  whether death 2 is a true deadlock (owner parked forever) or starvation (owner
  merely not scheduled on a 2-vCPU box sharing with dex2oat).
* **Whether death 2 is time-dependent.** That is what run `47689615502`
  (4 vCPU, same disk, same window) tests: a pure deadlock looks identical at
  4 vCPU, a contention/starvation stall does not.
* **Whether death 1 is deterministic.** It appeared on this run and not on
  `47625730147`. It may be a race that a slower boot simply does not reach.

## What follows from this, in order

1. Confirm the two attributions with the 4-vCPU run and the monitor probe.
2. For death 1: keep the framework from starting a codec during boot — the
   cleanest is that nothing in a bare boot should; if something does, strip the
   component that starts it rather than patching AOSP's allocator.
3. For death 2: the honest options are (a) reduce the installed-app count that
   `snapshotAndMonitorLegacyStorageAppOp` walks and `PackageMonitor` registers
   against, (b) give the boot enough vCPU that the contended owner gets
   scheduled, or (c) both. Raising a Watchdog timeout is **not** on the list:
   it would turn a named death into a silent stall inside the 600 s budget.

## Evidence pointers

| What | Where |
| --- | --- |
| First death stack + `DeadSystemException` cascade | `NEXUS_SS_CRASH` / `NEXUS_SS_LAST`, run `47686693691` |
| Second death stack (`systemReady`) | `NEXUS_DEATH`, run `47686693691` |
| dex2oat 32-bit app pass | `NEXUS_SYSSERVER2`, run `47686693691` |
| No dex2oat while stalled (earlier) | `NEXUS_PS`, run `47625730147` |
| Watchdog half-timeouts, no kill | `NEXUS_WATCHDOG`, both runs |
