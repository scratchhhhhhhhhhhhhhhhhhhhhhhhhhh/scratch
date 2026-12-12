# Why the boot stops before Home: what two deaths named

This records what the diagnostic diary established about the failure that keeps
the guest from reaching `sys.boot_completed=1`, and — just as importantly — what
it did **not** establish. It is written against runs `47686693691` (900 s
window, 2 vCPU) and `47691459604` (900 s window, 4 vCPU), both on disk
`47614608883`, and the earlier 900 s run `47625730147`.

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

## What ended the 2-vCPU boots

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

## The framework deadlocks against itself, and this is now proven

Run `47691459604` (4 vCPU, same disk and window) reached
`StartPackageManagerService` at **308 s** of the window and started
`system_server` at **780.6 s** — far further than the 2-vCPU boots ever got —
and then died of something new and much more specific. The Watchdog dump names
the exact pair of locks:

```
*** WATCHDOG KILLING SYSTEM PROCESS: Blocked in handler on main thread (main)
main annotated stack trace:
    at com.android.server.pm.PackageInstallerService$Callbacks.register(PackageInstallerService.java:1253)
    at com.android.server.pm.PackageInstallerService.registerCallback(PackageInstallerService.java:1080)
    at android.content.pm.PackageInstaller.registerSessionCallback(PackageInstaller.java:894)
    at com.android.server.rollback.RollbackManagerServiceImpl.registerUserCallbacks(RollbackManagerServiceImpl.java:285)
    at com.android.server.rollback.RollbackManagerServiceImpl.<init>(RollbackManagerServiceImpl.java:194)
    at com.android.server.rollback.RollbackManagerService.onStart(RollbackManagerService.java:39)
    at com.android.server.SystemServiceManager.startService(SystemServiceManager.java:178)
```

Linearizing it against AOSP 11 source gives a **self-deadlock on the main
thread**, not a slow boot and not a missing service:

1. `SystemServiceManager.startService(RollbackManagerService)` runs on the main
   thread and calls `RollbackManagerService.onStart()`
   (`SystemServer.java:996`).
2. `onStart()` constructs `RollbackManagerServiceImpl`, whose constructor
   iterates the users and calls `registerUserCallbacks(user)` (line 194).
3. `registerUserCallbacks` calls
   `PackageInstaller.registerSessionCallback(..., getHandler())` (line 285).
4. That is a **synchronous binder call back into the same process** — the
   main thread asking its own `PackageInstallerService` to register a callback.
5. `PackageInstallerService.registerCallback` → `Callbacks.register` →
   `RemoteCallbackList.register`, which does `synchronized (mCallbacks)`
   (line 1253).

The `mCallbacks` monitor is owned by the main thread for the whole of the
outer call, because `startService` never returns while `onStart` is running.
The inner binder call arrives on a binder thread and blocks on that same
monitor. The main thread blocks waiting for the binder reply. Neither can
progress, so no amount of CPU or wall time resolves it: **it is a deadlock, and
the Watchdog kill is the only way out.**

This also explains the earlier `StorageManagerService` death. That stack is the
same shape one level up: `StorageManagerService.snapshotAndMonitorLegacyStorageAppOp`
constructs a `PackageMonitor` and calls `monitor.register(...)`, which reaches
`AMS.registerReceiverWithFeature` — AMS's own method — from inside
`SystemServiceManager.startUser` on the main thread, i.e. an in-process binder
round trip into a `synchronized (this)` section of a service whose lock the
main thread was already inside.

Both are AOSP 11 bugs that a real phone's boot order happens not to expose. They
are **not** reachable by any property, any dexopt filter, or any amount of extra
vCPU: `47691459604` had four vCPUs, got all the way to
`StartRollbackManagerService`, and deadlocked in 2703 ms.

## What the earlier premise got right, and what it got wrong

The dexopt work was not wasted, but it was not the obstacle:

* Every `pm.dexopt.*` stage and `dalvik.vm.systemservercompilerfilter` is
  already `verify`; `--no-watch-dog` is on all three flag sets. There is nothing
  left to turn down except `skip`.
* The 4-vCPU run shows the compilation is real work — `dex2oat32` compiling
  `com.google.android.material`, `com.google.protobuf` and `androidx` classes,
  `dex2oat took 7.438s (0 cpu) (threads: 1)` — but it finishes, and the boot
  walks on past it.
* The stall that ended every boot was in service construction, after
  compilation, and it is deterministic in shape.

## Why more vCPU only moved the death

| Run | vCPU | Deeper than before? | Died of |
| --- | --- | --- | --- |
| `47686693691` | 2 | package scan | `system_server` SIGSEGV (`CCodec::start` Ion allocator) |
| `47691459604` | 4 | `StartPackageManagerService` 308 s, `system_server` 780 s | Watchdog: `RollbackManagerService` → `PackageInstallerService` deadlock |

Adding vCPU made the boot *longer-lived*, not *finishable*. That is the signature
of a fixed obstruction that is simply reached later, and it is why the next step
is not another property.

## The one untested escape: no users at all

There is no property or DeviceConfig flag in AOSP 11 that skips
`RollbackManagerService` — `SystemServer.java:996` starts it unconditionally.
But the deadlock needs a *user to iterate*: the constructor loops
`UserManager.get(mContext).getUsers(true)` and only enters `registerUserCallbacks`
for users that exist (line 192-194). With no users, the constructor skips the
in-process callback registration entirely and the obstruction is gone.

`/data/system/users/0` exists in the staged image, so user 0 is always present
on every boot so far, and the loop always runs. Making the initial set empty
means changing how `/data` is seeded, not how the framework behaves — which is
the same lever the warm-`/data` idea already uses, and the same reason it is a
sanctioned exception rather than a property change.

**This is a hypothesis, not a result.** It says the deadlock is avoidable by
removing its precondition; it does not say the framework boots to Home without a
user, and `sys.boot_completed=1` plus Home require user 0 to come up. What it
buys is a decision point: either the guest is defined as needing a single-user
boot path we do not have, or the image is the wrong base.

## Correction: on a fresh `/data` the main thread is spinning, not waiting

Run `47732498555` (4 vCPU, `debug.stagefright.ccodec=0`) was sampled every tick
with the kernel's own view of the framework's main thread, and it overturns the
"blocked on a monitor" reading of the earlier Watchdog dumps:

```
NEXUS_MAIN wchan=0 syscall=running state=R          (twice, on consecutive samples)
NEXUS_THREAD  6 |                      (threads with no wait channel)
NEXUS_THREAD  4 ActivityManager|do_epoll_wait
NEXUS_THREAD  1 watchdog|futex_wait_queue
```

`wchan=0` with `state=R` means the main thread is **runnable, burning CPU, not
waiting on anything**. The `futex_wait_queue` entries in the histogram are the
*other* threads. So the Watchdog's "Blocked in handler on main thread" is
literally true — the handler has not returned — but the cause is a loop, not a
lock. Any fix aimed at a contended monitor cannot help, because there is no
monitor to release.

What the loop is, from the same run's annotated stack:

```
SettingsProvider$SettingsRegistry.migrateAllLegacySettingsIfNeeded
  -> migrateLegacySettingsForUserLocked
    -> DatabaseHelper.dropDatabase() -> close()
      -> SQLiteConnectionPool.close() -> dispose()
        -> SQLiteConnection.close() -> dispose()
          -> PreparedStatementCache.evictAll() -> LruCache.trimToSize()
            -> java.util.HashMap$Node.getKey(HashMap.java:291)
```

`evictAll()` walks the cache's `HashMap`; a walk of a `HashMap` does not
terminate when the map has been corrupted (a cycle in a bin), and the thread is
observed spinning there. `DatabaseHelper.dropDatabase()` calls `close()` and
then `SQLiteDatabase.deleteDatabase()`; the close is what spins, so the delete
never runs. `migrateAllLegacySettingsIfNeeded` returns early when
`/data/system/users/0/settings_global.xml` exists, which makes this **a
first-boot-on-a-fresh-`/data` cost**, not a cost of every boot: the framework
persists the migrated settings to XML before it drops the database.

Two things follow, and they point the same way. A resumed overlay that has
already been through the migration skips this path entirely, and a `/data` whose
settings are already migrated never enters it. That is why the next run resumes
the overlay from `47732498555` instead of rebooting a blank one — and why the
warm-`/data` avenue the mission already sanctioned is the shortest route to Home,
rather than a framework patch for a spin that the platform does not hit on a
device that is only ever set up once.

Also measured on this run: `debug.stagefright.ccodec=0` removed the codec crash.
Zero `SIGSEGV`, zero `C2AllocatorIon`, zero `NDK MediaCodec` threads in the whole
log, against a run whose death was inside `C2AllocatorIon::setUsageMapper`.

## What follows from this, in order

1. **This is a code obstruction, and the sanctioned levers are limited.** The
   two deadlocks live in `services.jar`. Stripping a system service is a
   framework edit, so it needs an explicit decision before any work: either
   (a) accept a patched `services.jar` that skips the in-process callback
   registration, or (b) accept that this image cannot reach Home and pick a
   different base image. Nothing in the property/debloat surface can express
   "do not call your own binder service from your own main thread".
2. **Acceptance for either route is the same measurable line**, and the probe
   now reports each step of it separately: `Making services ready` →
   `Starting phase 1000` → `sys.boot_completed=1` →
   `Displayed com.android.launcher3/`.
3. `0x07e3457c (a java.util.ArrayList)` in the Watchdog dump is a monitor in
   the blocked-thread report and is not attributable without a matching `held
   mutexes` record; it is recorded here as unattributed rather than guessed.

## Evidence pointers

| What | Where |
| --- | --- |
| Ion-allocator SIGSEGV stack + `DeadSystemException` cascade | `NEXUS_SS_CRASH` / `NEXUS_SS_LAST`, run `47686693691` |
| `StorageManagerService` → `registerReceiverWithFeature` Watchdog stack | `NEXUS_DEATH`, run `47686693691` |
| `RollbackManagerService` → `PackageInstallerService` Watchdog stack | `NEXUS_WATCHDOG_FRAME`, run `47691459604` |
| dex2oat 32-bit app pass (real, and survivable) | `NEXUS_SYSSERVER2`, run `47686693691` |
| No dex2oat while stalled (2 vCPU) | `NEXUS_PS`, run `47625730147` |
| Boot reaching `StartPackageManagerService` at 308 s | `APIC_HANDOFF_FACTS`, run `47691459604` |
| Watchdog half-timeouts, no early kill | `NEXUS_WATCHDOG`, all runs |

## Correction: the warm-`/data` route works, and the first boot completed

The migration spin turned out to be the whole blocker. On a blank `/data` the
framework's main thread spins inside `SettingsProvider`'s one-time legacy
migration (`migrateAllLegacySettingsIfNeeded` →
`migrateLegacySettingsForUserLocked` → `DatabaseHelper.dropDatabase()` →
`SQLiteConnectionPool.dispose` → `PreparedStatementCache.evictAll` →
`LruCache.trimToSize` → `java.util.HashMap$Node.getKey`), runnable at 100 % CPU
(`wchan=0`, `state=R`), so no property can express the fix and the Watchdog
kills the process because the handler never returns.

On Android 11 the migration takes a documented early return:
`migrateAllLegacySettingsIfNeeded()` returns as soon as
`/data/system/users/<u>/settings_global.xml` exists (`AtomicFile.exists()`,
file **or** `.bak`), and the per-user pass returns as soon as
`settings_secure.xml` exists. A seeded file is honoured as real state, not as a
marker, because the settings are parsed from the same `AtomicFile`.

`guest-os/tools/seed_user_state.py` (with `tests/test_seed_user_state.py`)
writes those three files into the `data` image with the `version` attribute and
attribute layout `SettingsState` parses, owned `system:system` mode `0600`, and
seeds exactly one value — `Settings.Secure.ANDROID_ID`, which the framework
treats as an error to generate twice. The pre-provisioned-`/data` exception is
in effect and is recorded in the build manifest as such.

### Two failure modes the seed itself had to fix

* A directory `debugfs` creates is `root:root` `0755`. SettingsProvider runs as
  uid 1000, so the seed now sets the ownership Android gives those directories.
  `debugfs set_inode_field mode` writes the whole mode word, so the file-type
  bits are part of the value (`040771`, not `01771`); passing only the
  permission bits turns the inode into "bad type" and the next `mkdir` fails.
* `set_inode_field` on a file sets the file-mode bits only, which is what the
  `0600` seed relies on.

### Measured result

Run `47741655522` (fresh disk `47741032019`, 4 vCPU, `ccodec=0`, seeded
`/data`): **`sys.boot_completed=1` at 140.2 s, zero Watchdog kills,
`com.android.launcher3` launched and ran.** The framebuffer was written
(P6 800×600) but is essentially black (16 non-black pixels), and the Launcher
crash-loops with `FATAL EXCEPTION: main` — its stack is not yet captured; the
`NEXUS_EXCEPTION` drain added to `stage_drm_vendor.py` (grep `-A14 'FATAL
EXCEPTION'` from the logcat dump at tick ≥ 15) is meant to name it on the next
run that reaches the Launcher.

Run `47745348243` (identical content plus that drain) died earlier, before the
Launcher stage: the framework's main thread was still inside
`ThermalManagerService.onActivityManagerReady()` → `HwBinder.getService` for
`thermal@1.1` — an undeclared, unserviced HAL — when the Watchdog fired. The
annotated stack shows the thread in `binder_ioctl` waiting on
`hwservicemanager`, not blocked on a monitor; run `47741655522` passed through
the same call without incident. This is vCPU contention (load 11 on 4 vCPUs),
not a deadlock: `ThermalManagerService` is on `PHASE_ACTIVITY_MANAGER_READY`,
and the thermal declaration was already dropped from the device manifest
(`UNSERVICEABLE_NAMES`), so the wait is the HIDL `getService(true)` block that
depends on the hwservicemanager answering. Tracking it as flaky-under-load, not
as a code patch target yet.
## Correction: the deterministic disk now carries the services.jar patch

`guest-os/tools/patch_services_jar.py` rewrites the two confirmed self-deadlock
methods to `return-void`:

* `StorageManagerService.snapshotAndMonitorLegacyStorageAppOp(Landroid/os/UserHandle;)V`
* `RollbackManagerServiceImpl.registerUserCallbacks(Landroid/os/UserHandle;)V`

The synthetic unit tests cover DEX integrity fields, jar replacement of only
`classes*.dex`, multidex handling, refusal of a jar without the targets, and an
ext4 install/readback with the SELinux label preserved. The first real-image
stage failed because the parser misread `encoded_field` as carrying a third
`annotation_off` value; DEX `encoded_field` is only `field_idx_diff` and
`access_flags`. Fixing that made the stage find and patch both methods.

Disk build `47792589402` (`a5a1f57`) succeeded deterministically: evidence
reports `/system/framework/services.jar` patched at code offsets `3622072` and
`3864176`, source `DISK_ZYGOTE64` derived system `6dc67338...`, and
`DISK_ZLAG_SHA256=87b4664361191de2cf988da4821a542027cc6e450043a6abbeb42da4d9e8f694`.
This is an offline filesystem/DEX result, not boot evidence. It does not show a
Home screen, `sys.boot_completed=1`, Launcher3, or Phase 3 certification; the
900 s diagnostic `47788081228` on the previously-authorized warm image still
did not validate the new deterministic disk.

## 47822863331: available progression and fast-boot experiment

Run 47822863331 used disk 47821952551, 2 vCPUs and a 600 s budget. Its
serial annotations report a system_server PID first observed at guest uptime
468.73 s and still observed at 477.61 s. These are process observations, **not**
evidence that SystemServer.main entered, that PackageManager scanned packages,
or that RollbackManagerService completed. The workflow milestone parser reports
`system_server_enter=false`, `launcher3_start=false` and `home_ready=false`.
The available serialized handoff excerpt has no SystemServerTiming/phase log
and no package-scan timings; it does not establish where the remaining time was
spent or that a prior deadlock was bypassed. The engine reported an LAPIC CPU0
run deadline, `gralloc_ready=false`, a black framebuffer and
`guest_input_verified=false`. Log/artifact downloads were inaccessible from
this sandbox, so absence in the excerpt is not proof of absence in all logs.

LineageOS 18.1's `PackageManagerServiceCompilerMapping` checks these
`pm.dexopt.*` values through `DexFile.isValidCompilerFilter`; its ART
`CompilerFilter::ParseCompilerFilter` does not accept `skip`. Consequently
this experiment retains `verify`, not `skip`, for boot, first-boot, and install,
and explicitly writes those values to system as well as vendor. Four-CPU ART
affinity is an experiment, not a demonstrated speedup. Its boot must use at
least four vCPUs. The inventory records app directory names after the existing
conservative removals on both system and vendor images; directory names are not
package identity, dependency, Google Login, WebView, or boot-function proof.
No additional unclassified components were removed on the basis of names alone.
References (source-family references, not a byte-for-byte proof of image code):
https://github.com/LineageOS/android_frameworks_base/blob/lineage-18.1/services/core/java/com/android/server/pm/PackageManagerServiceCompilerMapping.java
https://github.com/LineageOS/android_art/blob/lineage-18.1/runtime/compiler_filter.cc

## Experimental fallback-wallpaper bind bypass

The watchdog stack in diagnostic 47833033766 (not the older 47827442005) shows
`WallpaperManagerService.initializeFallbackWallpaper()` attempting to bind the
image wallpaper service; the main thread was in `ServiceManager.getService`
through `StorageManager.isUserKeyUnlocked`. This does not prove why Binder was
stalled or that the earlier run had the same stack. A separate earlier ANR
snapshot in the same run shows a package-installer `fsync`, not this stack.

For the disposable unencrypted diagnostic disk only, staging now rewrites one
unused-result invoke in `initializeFallbackWallpaper()` to NOPs. It does **not**
force user keys unlocked or claim a secure/FBE-capable image. It leaves the
fallback WallpaperData object intact but can leave its wallpaper connection null,
so wallpaper rendering and secondary-display behavior are not certified. The
patch fails closed unless exactly one matching method and invoke are found, and
both DEX entries undergo dexdump verification. System and vendor build properties
specify `ro.crypto.state=unencrypted`, `ro.crypto.type=none`, and
`vold.has_adoptable=0`. An existing vendor `default.prop` is updated if present;
its absence is reported rather than inventing a file or asserting init reads it.
The runtime crypto properties, bypass effectiveness, Home, input, and display
remain unverified until measured on the patched image.

### NetworkStack background ANR follow-up

The retained event buffer from boot 47839524886 records an ANR executing
`com.android.networkstack.tethering/.TetheringService` in PID 1260, followed by
`am_kill ... bg anr`, restart, and the SystemServer `Lost network stack` fatal.
This establishes the disconnect sequence, not the blocked thread's cause; USB,
cellular, or netlink waits have not been demonstrated. The real-image audit in
build 47846024127 found a CRC-valid NetworkStack APK and NetworkStack entries in
`privapp-permissions-platform.xml`; the separately named networkstack XML was
absent. Offline inspection does not establish effective runtime grants.

The requested `net.tethering.noprovider`, `config.disable_tethering`, and
`tether_dun_required` system properties are staged as an experiment. There is no
verified Android 11 consumer for these names and they must not be represented as
disabling tethering or fixing the ANR without further evidence. In particular,
`tether_dun_required` is commonly an Android global setting rather than a system
property. Do not suppress the ConnectivityModuleConnector failure solely to hide
the disconnect. A process-specific ANR trace and a new diagnostic boot are needed.

The recovered ANR trace for PID 1260 (`anr_2026-12-07-14-21-56-287`)
shows the main thread runnable in `Reference.get` → `ThreadLocalMap.getEntry` →
`AppOpsManager.pauseNotedAppOpsCollection` → `BinderProxy.transact`, called
from `INetd.registerUnsolicitedEventListener` during TetheringService creation.
This is a sampled stack before the Binder transaction, not evidence that netlink
or a hardware interface blocked it. Diagnostic boot 47849552877 on commit
c4762c9 with the requested properties timed out at 600 seconds: phase 500 was
observed, no Home-ready marker, framebuffer had only 16 non-black pixels, and
guest input was unverified. It does not establish that the properties fixed the
ANR, nor certify the desktop. Its disposable snapshot is retained for inspection.

### User unlock, launcher crash, and DRM access experiment

On diagnostic boot 47855661141 (c0f18de), user 0 reached
`RUNNING_UNLOCKED`, and events recorded `uc_send_user_broadcast` for
`android.intent.action.USER_UNLOCKED`, followed by FallbackHome requesting
finish and being destroyed. `cmd package resolve-activity` resolved HOME to
`com.android.launcher3/.uioverrides.QuickstepLauncher`; ActivityTaskManager
reported it resumed, but the window was a splash screen. Trebuchet repeatedly
crashed in `DotRenderer.java:60` dereferencing a null bitmap. The same process
logged `GRALLOC-GBM ... /dev/dri/card0 ... Permission denied` and failed 16×16
graphic-buffer allocation. Correlation strongly implicates device access, but
the full causal chain remains to be verified by another boot.

The experimental vendor uevent rule changes card0 from 0660 to 0666 to test
whether app-side GBM allocations recover. This gives all guest apps access to
the DRM primary node: it is a diagnostic security relaxation, not an acceptable
production isolation policy. The existing disk workflow is already marked
NOT-A-RELEASE; do not certify or release this relaxation without separately
resolving and reviewing DRM access isolation. SELinux or other restrictions may
still deny access. An Android 11 reference implementation creates the dot
shadow using a hardware bitmap; it is not independently verified against the
image's exact APK bytecode.

### Resolver-lock contention and diagnostic affinity

In 900-second boot 47938214043, watchdog killed system_server PID 393 while
its main thread waited for the PackageManager lock in ComponentResolver's
`queryProvider`. An earlier, separate ANR dump of the same process, at
22:58:41, shows the main thread waiting on a PackageManager lock during permission
synchronization, held by Binder thread 99 while `getInstalledPackages` generated
package information. The earlier sample shows the same displayed monitor ID as
the watchdog log, but IDs from separate dumps are not sufficient proof of
identity. It does not prove thread 99 was the owner at watchdog kill, nor
establish a permanent deadlock or the Binder caller's identity.

The diagnostic collector had attempted to pin all system_server threads to CPU 1
and limited several cpusets to 0–1 even when the VM exposed four vCPUs. The
experimental collector now widens those cpusets to the online CPU set and no
longer repins system_server or other services. This tests a scheduling hypothesis;
it does not remove locks or change package-query semantics, and it is not proof
that the watchdog problem or desktop rendering is fixed. Guest logs record the
actual cpuset writes. No 900-second run is authorized for this new build by that
previous one-run authorization; use the standard 600-second diagnostic.

### Diagnostic watchdog timeout experiment

The image's dexdump shows `Watchdog.<init>` and `addThread(Handler)` each use
an inlined 60,000 ms literal, and `run()` has a separate 30,000 ms polling
interval. The image's staged `ro.hw_timeout_multiplier=10` does not affect this
Android 11 watchdog implementation. The optional diagnostic DEX patch changes
those two specific inlined timeout values to 180,000 ms; it leaves the polling
interval and the static final field's encoded 60,000 ms metadata unchanged.
The timeout applies for the lifetime of this diagnostic image, not only on
first boot, and slows detection of genuine stalls. The workflow requires
`dexdump` confirmation of both modified sites and the unchanged polling interval.
A longer timeout does not establish that contention is benign or that boot is
stable, and this is not a release or production watchdog policy.

### Boot-complete Home trigger diagnostic

Run 47969426117 (b2afb18) logged `sys.boot_completed=1` near host 554.5 s,
but the periodic post-boot snapshots were not captured before the 600-second
engine deadline. SurfaceFlinger had logged power mode 2; the framebuffer still
contained only 16 non-black pixels. User unlock, a launcher desktop, input, and
runtime branding were not established by that run.

The experimental vendor image now has a one-shot init service triggered by
`sys.boot_completed=1`. It requests HOME via `am start`, then records bounded
user, activity, and window dumps and branding properties in disposable `/data`.
This is a diagnostic request, not a bypass of the user unlock state, a claim of
visible launcher content, or proof of input. The existing collector and this
new trigger may add boot load; command return codes and missing output must be
reported rather than inferred as success.

### Durable COW write batching and user start request

The run 47972294305 snapshot showed `RUNNING_LOCKED` with FallbackHome focused
at the sampled post-boot moment. A sampled system_server chain showed main
waiting on ActivityManager, an AudioService thread waiting on a PackageManager
lock, and the lock holder in `FileDescriptor.sync` while writing package
restrictions. This is a snapshot, not proof of a permanent deadlock or of how
long that sync took.

The overlay previously issued `sync_data` after every individual 512-byte
record. It now writes bounded batches and calls `sync_data` once per guest
write request, before returning success. Flush requests continue to call
`sync_all`; acknowledged writes retain their durability boundary, and failures
poison the overlay. Multi-sector writes were never atomic; failed writes may
leave complete or incomplete records and still require the existing strict
reopen or explicit incomplete-tail recovery. This is a performance experiment,
not evidence of a successful Android unlock or permission to relax durability.

The diagnostic post-boot service records the real user state, requests
`am start-user -w 0` only when user 0 is observed `RUNNING_LOCKED`, then requests
HOME and records state again. All commands are time-bounded and output and exit
status are captured. No `USER_UNLOCKED` broadcast is fabricated, and a shell
success code is not interpreted as proof of unlock.

### 900-second graphics observation

Diagnostic 47978765721 on 69ac353 reached boot-completed at 262.2 host
seconds. A later user dump recorded User 0 RUNNING_UNLOCKED, the framework
recorded `uc_finish_user_unlocked_completed`, FallbackHome was destroyed, and
QuickstepLauncher was resumed and reported as the focused app. The explicit
`start-user -w 0` timed out (rc 124); causation is not established. The
captured 800x600 framebuffer was entirely black, host-reported gralloc
readiness was false, and guest input was not verified. The Android home-ready
marker is not evidence of a rendered desktop. SurfaceFlinger reported
unsupported layer-name and buffer-info metadata operations; those messages by
themselves do not show that composition or display presentation failed.

A subsequent diagnostic adds a time-bounded read-only SurfaceFlinger dump,
DRM connector status and, if already accessible, kernel DRM state/clients. It
also extracts composition and graphics errors separately from optional layer
metadata noise. Missing or inaccessible debugfs files do not prove absence of
commits; a client-composition declaration is not proof of a successful page
flip. No SurfaceFlinger, pixel-format, KMS or security policy was changed on
this evidence. The 600-second workflow default remains unchanged.

### Connector-mode alignment experiment

The journal-replayed 47978765721 logs show SwiftShader GLES initialization and
an Android display reported as 1024x768, while the engine advertises and
captures an 800x600 virtio-gpu scanout. These observations are from different
layers; the mismatch is a hypothesis, not yet evidence of a failed KMS commit.
The Linux 6.6 virtio-gpu driver creates a virtual connector and supports common
modes, including 1024x768, even when the host scanout preference is 800x600.

The Android handoff boot now requests `video=Virtual-1:800x600@60` (first DRM
virtual connector) to match the existing 800x600 GET_DISPLAY_INFO, bounded
scanout allocation, mapped XRGB framebuffer and capture dimensions. This is a
kernel mode request, not proof the correct connector exists, the HAL selected
that mode, a compatible buffer was allocated, or a commit was presented. The
mount-only probe and standard 600-second default are unchanged. SurfaceFlinger
and DRM snapshots must establish the effective mode and presentation; no
SurfaceFlinger flags or pixel formats are changed speculatively.

### Scanout and HAL audit

In run 47985908626, the requested `video=Virtual-1:800x600@60` did not
establish end-to-end alignment: a post-boot snapshot found three 1024x768
FramebufferSurface allocations and `card0-Virtual-1` connected but disabled.
SystemServer and zygote had restarted by the time the snapshot was taken, so
the disabled state is not proof of an earlier failed mode set. Boot-completed,
branding and the prior successful unlock are independent observations, not
proof that this run had a live launcher.

The current 2D device does not support arbitrary capture dimensions:
SET_SCANOUT rejects rectangles larger than 800x600; TRANSFER_TO_HOST_2D copies
into a resource, and RESOURCE_FLUSH copies the intersection with the selected
scanout to the fixed 800x600 output. It does not silently crop an oversized
SET_SCANOUT, but smaller scanouts still use the fixed output geometry. The new
host counters record command/error counts and the last requested scanout size
and response at engine termination; they are not proof that a KMS page flip
or a particular app produced the displayed content. The build additionally
audits property-like strings from the exact hashed HAL binary; a string match
alone does not prove that a property is supported or operational. No
unverified `debug.drm.mode.force` property is asserted as a fix.

The exact fingerprinted Bliss HAL in disk run 47988975091 contains the string
`debug.drm.mode.force`. A related drm_hwcomposer patch at
https://github.com/tesla-android/android-raspberry-pi/blob/7104721dd81f4a4e2d639d0cd7a10ae075ca33bd/patches-aosp/glodroid/vendor/drm_hwcomposer/0002-drm_hwcomposer-allow-to-force-mode-by-a-property.patch
parses `WIDTHxHEIGHT[@REFRESH]` and filters connector modes. It is not proven
to be the source of this exact binary. The isolated guest now sets
`debug.drm.mode.force=800x600` before the HAL starts and records its runtime
value. This is an experiment, not evidence that a connector is active or that a
buffer has been presented; a mode absent from the HAL's available list might
leave no usable mode. The already-bounded scanout contract is unchanged.

### Guest KMS and display-info observation

Run 47990155727 on 7286040 recorded GET-independent GPU counters of zero
SET_SCANOUT, TRANSFER_TO_HOST_2D and RESOURCE_FLUSH, with 27 control queue
completions. These counters were reset by a device reset, so they described
only the period since the last reset, not necessarily the entire run. The
new counters include successful/error GET_DISPLAY_INFO requests and preserve
cumulative counters across device resets, reporting the reset count. Existing
GET_DISPLAY_INFO tests assert enabled=1 and 800x600; a successful response
being sent is not proof the kernel or HWC used that mode.

The post-boot composition snapshot now starts independently of potentially
slow user/start/HOME commands and records bounded dmesg DRM messages, HWC
logcat, SurfaceFlinger dump, connector status/modes and readable DRM debugfs
state. A snapshot does not prove a flip was attempted if the log is silent;
missing debugfs and timeouts are explicitly not success. These commands do not
set a CRTC or pretend to draw a desktop.

### Composer registration diagnosis

Run 47994501239 showed one successful GET_DISPLAY_INFO and no SET_SCANOUT,
TRANSFER_TO_HOST_2D or RESOURCE_FLUSH in counters retained across the recorded
device reset. That establishes the observed host command sequence, not the
reason for it. SurfaceFlinger logged that it used the default HWComposer
service and its dump contained a `drm_hwcomposer` section; neither establishes
HAL liveness, correct registration or a working CRTC. A 1024x768 allocation is
not sufficient evidence that the HIDL service failed to register.

The post-boot collector now records init service state, process list,
readable process maps, file modes/labels, bounded `lshal` and VINTF composer
entries in addition to DRM and SurfaceFlinger evidence. The inspector retains
context below the `drm_hwcomposer` dump heading. Absence of output, failed
commands, or a captured process is not proof of successful presentation.

### Experimental composer privileges and explicit DRM node

In run 47998403237, the service was running, the hashed `hwcomposer.drm.so`
was mapped into its process, the vendor VINTF manifest declared composer 2.1,
and its dump reported `NULL-DISPLAY`. That does not show whether mastership,
atomic capabilities, node selection, or some other initialization step failed.
User 0 was observed RUNNING_UNLOCKED and the launcher resumed in that run, but
the framebuffer was not a desktop and GPU scanout commands were absent.

The next disposable-image experiment explicitly requests card0 through both
`vendor.hwc.drm.device` and `hwc.drm.device` and adds `readproc` plus
`SYS_ADMIN` to the composer service's existing groups/capabilities. The exact
HAL's property strings contain `vendor.hwc.drm.device`; actual property
loading, device use and mastership must be measured. Runtime process status,
DRM file descriptors, and effective caps are recorded if available.
`CAP_SYS_ADMIN` is a very broad security relaxation, and the existing primary
node 0666 grants access to all guest apps. Neither is an acceptable production
policy or proof of a fix. The change is restricted to the experimental image.

Run 48004348306 on 54f5c48 loaded both card0 properties and had card0 open in
the running composer process, but `/proc` showed `CapEff=0x800000` (SYS_NICE
only), bounding set the same, and groups 1003/1026; the requested SYS_ADMIN and
readproc did not take effect. Init logged that the stock
`/vendor/etc/init/android.hardware.graphics.composer@2.1-service.rc` definition
was ignored as a duplicate. The GPU still reported one display-info response and
zero set/transfer/flush operations; no KMS presentation was demonstrated.

The staging script now installs the requested service with init's `override`
option directly into that composer rc, retaining other definitions and its
SELinux label. This avoids depending on a vendor `init.waydroid.rc` that is
absent in this image. Actual init ordering, effective capability bits and
mastership remain to be verified by a new boot. This remains an explicitly
privileged disposable experiment, not a production configuration.

### Allocator investigation

The retained boot log for 48007799181 shows init starting
`vendor.gralloc-2-0` and repeated hwservicemanager messages that the 2.0
allocator was not registered during the sampled interval. It does not prove
that allocator failure caused `NULL-DISPLAY`, nor whether the allocator later
registered or why it was missing. The matching composer and GBM modules are
staged together; previous dumps show framebuffer allocations but not a
successful scanout.

The next disk build audits the actual vendor allocator binary, mapper and GBM
module file metadata, init rc, and allocator/mapper VINTF declarations. A
bounded post-boot collector records service state, process maps and `lshal`
result. This is diagnostic only: no allocator declaration or service is
fabricated, and missing evidence does not mean successful registration.

### Input and boot-animation diagnostic experiment

The disposable image now stages `debug.sf.nobootanimation=1` and disables HDR
and color management in the system property file; vendor properties are also
set. These settings and boot-animation service state must be checked at runtime,
and do not establish why KMS is inactive. The input collector records device
metadata, a bounded raw `getevent` stream, and `dumpsys input`. Post-boot host
key and tap messages are attempts only, not proof of guest event delivery.

The requested `/dev/input/* 0666 system input` rule permits all guest apps to
read raw input and potentially inject events. This is an experimental security
relaxation, **not production-safe**, and effective permissions and SELinux must
still be verified. It must not be shipped or certified as an isolation policy.

### Connector selection and input dispatch experiment

On `3c772fa`, synchronized getevent recorded `KEY_HOMEPAGE` and a complete
multitouch tap on guest evdev. That establishes guest kernel event receipt,
not dispatch to an Android application; the player still reports
`guest_input_verified=false`. SurfaceFlinger showed `NULL-DISPLAY` while
Virtual-1 was connected but disabled; the cause and any callback/CRTC binding
are not established by that observation.

The next disposable build tests `drm.hwc.display_primary=Virtual-1` and
`debug.drm.mode.force=800x600@60` as requested, and collects InputDispatcher
logs with monotonic timestamps. A literal string audit of the pinned HAL is
included: absence of a string is not proof of non-support, and presence is not
proof the property was read. Neither staged properties nor evdev events alone
constitute display or app-level input verification. InputDispatcher logging
may be compiled out, filtered, truncated, or absent even when events occur.

### Per-file DRM resource diagnostic

This disposable build adds a bounded static DRM UAPI probe. It opens card0,
sets UNIVERSAL_PLANES and ATOMIC client capabilities on **its own file
handle**, and enumerates CRTC, connector, encoder and plane IDs, compatibility
masks and plane type properties. It does not take DRM master or set a mode.
Success on this separate file descriptor is not proof that the composer's own
capability calls or resource binding succeeded; likewise, a connected connector
or requested kernel parameter is not evidence of an active CRTC.

The related (not independently matched to our staged binary) `r-x86` source
at `supremegamers/drm_hwcomposer` calls both capability setters, attempts DRM
master, and can reject a pipeline when it finds no primary plane. It also
recognizes virtual connectors. None of those source observations identifies
which branch our exact binary took. The kernel command now includes requested
`drm.modeset=1` and `virtio-gpu.modeset=1`; readback and kernel logs are needed
to determine whether each parameter is actually recognized. The broad card0 and
raw input permissions and SYS_ADMIN remain non-production-safe diagnostics.

#### Early resource observation on 65f9756

Disposable disk 48059436147 and 600-second boot 48061548106, inspected in
48063871582, showed a different outcome from prior null-display boots. At
19.7 seconds the probe's independent fd successfully enabled universal planes
and atomic client capabilities. It saw one connected Virtual-1 connector (ID
34, 35 modes), one encoder (35, possible CRTCs 0x1), one CRTC (index 0, ID
33), and two planes (primary ID 31 and cursor ID 32, each possible CRTCs
0x1 and one format). Initially the CRTC had no mode or framebuffer. At 403
seconds Virtual-1 was enabled, encoder 35 and primary plane 31 were bound to
CRTC 33, and its mode was valid with framebuffer ID 36. The host recorded two
SET_SCANOUT requests, one transfer, one flush, and one scanout commit. These
observations establish an active KMS arrangement in this run, not which process
committed it, the exact commit API, an onHotplug callback, or desktop rendering.
They do not establish why other runs reported no pipelines. The earlier probe
only counted formats and modes; it did not print their values.

The host's 800x600 capture remained entirely black; there was no Home milestone
within 600 seconds. Injected KEY_HOMEPAGE and touch were observed on guest
/dev/input/event0, but not dispatched to QuickstepLauncher. The recorded focus
was FallbackHome or null, not the target app. Do not set guest_input_verified or
claim certification on this evidence. A follow-up probe now lists mode details
and plane fourccs, and preserves the next line after early module parameters;
its output requires a new diagnostic run. This does not prove format intersection
with a compositor buffer or client capability success on the composer's fd.

#### Mode and format observation on 6b669fb

Disk 48064145146, boot 48065891324, and snapshot inspection 48068599817
again showed an enabled connector and CRTC with framebuffer ID 36 at the later
probe, and the host saw two SET_SCANOUTs, one transfer, one flush, and one
scanout commit. The host scanout dimensions were 800x600, and the connector
advertised 800x600 at 60 Hz. That advertisement is not proof of the CRTC's
selected refresh rate. The early primary plane advertised XR24 (DRM
XRGB8888); the cursor advertised AR24 (ARGB8888). The actual framebuffer
and SwiftShader client-target formats were not captured, so format alignment
has not been established. The next diagnostic probe additionally reports
GETCRTC's selected mode and GETFB2 metadata when available; an ioctl error is
not treated as successful verification.

The host framebuffer was completely black. The guest reported User 0 unlocked,
and QuickstepLauncher resumed and was identified as focused app, but these are
not pixel or input-dispatch evidence. The input capture was incomplete in this
snapshot and did not establish dispatch. Branding getprop values were
EMU_BRAND OS 1.0, EMU_BRAND, and EMU_BRAND OS 1.0 · Based on Android 11
(API 30) · Open-source licenses. Emulator CI runs 48064117754 and 48064150116
passed for 6b669fb. No Phase 3 certification is implied by any of these.

#### Active framebuffer and fence diagnostic

On aa69c99, 600-second diagnostic boot 48069700203 and inspection 48072225766
reported active CRTC 33 at 800x600@60 with FB 36, DRM fourcc XR24 (XRGB8888),
pitch 3200; the bound primary plane advertises XR24. The host recorded one
scanout commit, one transfer and one flush, but the final image was all black.
This does not identify the FB owner or show import/presentation of a drawn client
target. The system zygote logged that it died with an exception, without its
cause in the previously emitted bounded annotations. Emulator CI 48068885021
passed on that SHA.

The next disposable experiment stages debug.sf.latch_unsignaled=1 in both
system and vendor properties and logs its runtime value. Related LineageOS
18.1 BufferLayer source reads this property; the staged system binary has not
been proved to read it. Latching unfinished buffers is a diagnostic with
tearing and synchronization risks, not a production-safe fix or proof of a
fence problem. Runtime egl/gralloc/backpressure values are collected alongside
it. A static audit reports available DRM import symbols; symbol presence alone
does not establish that composer imported or presented a client buffer.

#### Repeated tethering ANR and requested deny property

Run 48075028630 again recorded `am_anr` while executing TetheringService,
ActivityManager killing NetworkStack PID 1277 for a background ANR, service
restart as PID 1606, and `IllegalStateException: Lost network stack` in
system_server. Inspection 48077895519 recovered the sequence but does not
establish why the service timed out. These events occurred despite the three
previously staged tether properties, so their presence is not proof that a
provider was disabled. The additional requested `ro.tether.denied=true` is
staged and its runtime value is captured when the home collector runs; neither
its consumer nor effectiveness has been established for this guest.

The inspector now prioritizes any captured NetworkStack ANR main thread before
noisy log annotations. Do not suppress ConnectivityModuleConnector's fatal
error or disable a critical service as a substitute for proving networking and
system_server stability. This is still a disposable diagnostic image, not a
production configuration.

#### Disconnect-only diagnostic experiment

The exact pinned services.jar audit (disk 48092691307, inspection 48094244954)
found `android.net.ConnectivityModuleConnector$ModuleServiceConnection` in
`services.jar` classes.dex. Its `onServiceDisconnected(ComponentName)` invokes
`ConnectivityModuleConnector.access$400` with `Lost network stack`; its
`onServiceConnected` invokes the module callback. The related AOSP/Lineage 11
source keeps a cached connector in NetworkStackClient. The existence of a
connection callback alone does not prove pending clients are safely recovered.

The user-requested disposable diagnostic changes only the observed disconnect
callback to return-void. The patch requires an exact method descriptor, register
layout and byte-for-byte audited instructions, and aborts on mismatches; it
preserves DEX checksums and relies on independent dexdump validation. Initial
bind and service resolution error paths remain intact. This masks a severe
failure and does not implement a retry, clear dead cached binders, verify
network functionality, or establish client recovery. It is unsafe for release
and cannot by itself certify uninterrupted system service health. The original
NetworkStack ANR remains unresolved. Runtime evidence must demonstrate both
reconnection and functional clients, in addition to the separate display, input,
zero-restart and three-run certification gates.

#### Explicit real unlock request experiment

For disposable diagnostics only, when a bounded user-state dump reports user 0
RUNNING_LOCKED and both crypto properties explicitly say `unencrypted` and
`none`, the home collector requests `am unlock-user 0 ! !`, with a timeout,
then records a fresh user-state dump. This calls the actual UserController and
uses null token and secret; no broadcast or user-state value is forged. It can
alter unlock behavior and is not a credential/security guarantee. The shell's
return code is not proof of unlock: the Android 11 shell can return zero even
when the API reports failure. Require independent RUNNING_UNLOCKED and actual
lifecycle observations, and do not use this on production or user disks. The
staged disconnect callback bypass and other permissive diagnostic settings also
remain release blockers.

#### Launcher-focused virtio-input synchronization

The next disposable diagnostic waits for a simultaneous `mCurrentFocus` and
InputDispatcher `FocusedWindows` entry naming QuickstepLauncher on display 0,
plus an Android `Displayed ...QuickstepLauncher` log record. It then starts
`getevent`, rechecks current window focus, and only signals the host to inject
KEY_HOMEPAGE and a center tap while the evdev collector is alive. The host
keeps the guest running for the bounded evdev capture and subsequent input
and log snapshots before requesting shutdown. If the gate is not reached,
no post-boot probe is sent. Focus may change after recheck; the logs must be
examined, and the event stream, dispatch to the intended window, framebuffer
pixels and desktop content remain independent evidence. A Displayed record,
focus, or host send alone is not a rendered desktop or input certification.
Android may consume HOME as a system key rather than deliver it to an app.
The standard 600-second deadline and fail-closed `guest_input_verified=false`
remain unchanged.

### Launcher gate lifecycle follow-up

In 900-second run `48122346946` (`fc6d144`), the retained first gate
sample named FallbackHome; later activity evidence showed Quickstep resumed.
The input log did not record a second attempt, so a transient handoff alone
cannot explain the missing signal. The collector was a background child of an
init oneshot service whose main shell could finish before its polling loop;
Android init's service process-group cleanup is a possible early-termination
mechanism, not a demonstrated cause in that run. The parent now waits for the
bounded input collector, which polls again after failed samples and logs command
return codes. Focus and a historical Displayed log still do not prove current
KMS pixels or event delivery, and focus can change after the recheck. The host
continues to inject through the virtio input path only after the signal. No
input-verification or certification claim follows from this change alone.

#### Bounded poll observed; SystemUI dialog owns input focus

Repeat boot `48198727935` used disk `48186056617` and code `ebf5b99`
with the standard 600-second limit. `sys.boot_completed=1` appeared 262.2 s
into the live-window observation. Reinspection `48200775330` found 33 gate
samples from guest uptime 292.33 through 593.72 seconds, with several dumpsys
timeouts. Thus the revised collector did retry during this run; the nominal
2-second sleep is not a 2-second sampling interval when dumpsys is slow.

A retained input dump shows QuickstepLauncher as focused *application*, but
the focused *window* is `Application Not Responding: com.android.systemui`;
the launcher window is visible yet hasFocus=false. This is a snapshot, not a
claim about every poll. The guarded unlock request was followed by an observed
RUNNING_UNLOCKED state, but that does not establish causality. The 800x600
framebuffer was entirely black; one scanout commit, transfer, and flush were
recorded. No ready/done signal or post-boot key/tap was observed, and
`guest_input_verified` stayed false.

Inspector `48200640061` retained a trace naming com.android.systemui with its
main thread in BubbleDataRepository initialization; a trace and an ANR dialog do
not by themselves establish root cause or prove they are the same occurrence.
Trace files may also be deliberate SIGQUIT samples. Reinspection used
`eb31fc0`, not the boot SHA. Diagnostic permissions, fatal-disconnect
suppression, unlock request and other bypasses remain release blockers.

#### Active-flush and SystemUI follow-up

The SystemUI main thread in the retained `anr_2026-12-09-00-50-33-465`
trace was sampled in `BubbleDataRepository.<init>` at line 45, in a suspended
thread whose reported Linux state was runnable. Related LineageOS 18.1 source
places coroutine dispatcher initialization at that line, but its exact identity
with the staged APK is unverified. A single sample does not prove a persistent
block, lock cycle, or the cause of the later dialog; no keyguard, navigation,
broadcast-timeout, or other SystemUI bypass has been applied on that basis.

The virtio-gpu diagnostic now reports resource id, intersection rectangle,
CRC32 of converted BGRX bytes and nonzero RGB bytes/pixels for the last
successful flush into the selected scanout. The count excludes the X/alpha
byte and does not claim the entire frame or a desktop is visible. The existing
capture writes the last committed shared dynamic surface when one exists;
otherwise it uses the legacy mapping. This telemetry does not prove the
host frame is current after a scanout switch with no subsequent flush.

The launcher gate now rejects visible ANR/error windows and rechecks both
window focus and InputDispatcher focus immediately before signaling. Focus can
still change after the signal. These checks and nonzero pixels alone do not
prove wallpaper/icons or delivery of the key and touch to Launcher.

#### Exact SystemUI bubble audit and capture metric

The read-only audit in disk run `48209452275`, exposed by inspection run
`48210240879`, identifies `/system_ext/priv-app/SystemUI/SystemUI.apk` with
SHA-256 `15be9752ef2513bb4a6d08ae6965faa3db7b0f7163c58bbaa80d57ddeb0bd40a`.
No resource name matching `config_*bubble*` or `bubble*_enabled` was found by
`aapt dump resources` in that APK or the framework resources. This does not
rule out another configuration mechanism. The exact DEX constructor initializes
coroutine scopes, including `Dispatchers.getIO`; the factory resolves injected
dependencies before constructing BubbleController. The previously observed
single runnable stack does not prove synchronous disk I/O, a Binder wait, or
that bubbles caused an ANR. The related source's notification-click handler
uses its BubbleController without a null guard; returning null from the factory
is therefore not a safe general fix. No unverified patch or assertion of a
resolved ANR has been made.

The PPM evidence parser now rejects invalid geometry, truncated or trailing
pixel data, unsupported formats and oversized files. It independently reports
non-black pixels and mean Rec. 709 RGB luma, requiring mean luminance strictly
above 10 percent for the diagnostic pixel threshold. Passing this numeric
threshold is not evidence of launcher icons, wallpaper, focus or input, and does
not change the existing fail-closed release outcome.

#### Presentation snapshot and polling pressure

Inspection `48214114869` of boot `48211201107` recovered an early
SurfaceFlinger dump and two window samples. The early window sample reported
FallbackHome `mHasSurface=true`, `mDrawState=HAS_DRAWN`, `shown=true`, and
`isOnScreen=true`; the later sample reported it hidden and destroying. The
same boot's one GPU transfer and flush contained zero nonzero RGB bytes. These
are differently timed observations: they do not prove which buffer the
compositor presented or that an active launcher or wallpaper was drawn.
No wallpaper lifecycle records matched the retained sample, which is not proof
that a wallpaper asset is missing. RenderEngine reported an unprotected program
cache of 48 and framebuffer image cache size 0; that is not proof of a failure.
`dumpsys` return codes alone cannot distinguish CPU load, I/O, scheduling, or
Binder contention.

Inspection `48214232409` of the earlier boot `48198727935` recovered an
ImageWallpaper service-restart event and a launcher-related window sample;
the latter contained `mDrawState=NO_SURFACE` in its extracted window context.
Those samples are not synchronized with the final input-focused-window dump.
Neither proves the cause of a black scanout.

The diagnostic gate retains the same focus, dialog and displayed checks. Its
bounded window and input dumps now allow up to eight seconds, and a timed-out
pair increases the following sleep from two to eight seconds before retrying;
a successful pair restores the two-second pause. This limits retry pressure,
not a claim that contention is fixed. A non-Binder `ls -lZ` records whether
common wallpaper paths and framework resources exist; absence of a PNG alone
cannot prove the framework wallpaper resource is missing.

#### Explicit display-mode diagnostic

In reinspection `48215184715` of `48211201107`, a separate-fd KMS probe
reported an active 800x600 XR24 framebuffer and CRTC, while a later
SurfaceFlinger dump in the same collector described an enabled, powered-on
1024x768 FallbackHome output layer. In reinspection `48215189170` of
`48198727935`, KMS likewise reported 800x600 while a later composition dump
showed a 1024x768 Quickstep output layer with device composition. These are
sequential, not atomic observations, and do not establish which modes were
active at the same instant or why HWC submitted no later GPU flush. Linux 6.6
virtio-gpu's primary plane check rejects scaling; this related source is a
reason to test the mismatch, not proof of a failed commit in the running guest.

A disposable workflow option now requests 1024x768 in both guest property
files and the kernel command line, with matching system/vendor build manifests
required before a non-default boot. The standard 800x600 request and legacy
fixed framebuffer fallback remain unchanged. A mode request is not evidence of
actual mode selection, correct HWC composition, non-black pixels, user unlock,
input dispatch or certification. This diagnostic retains the existing unsafe
permissions and patches and must not be treated as a production image.

The opt-in 1024x768 diagnostic disk `48217095574` and boot `48217799758`
used `b4adc30` and the standard 600-second budget. Boot completion was
observed 414.3 seconds into the live-window observation; phase 1000 was at
480.3 seconds. Snapshot inspection `48219538422` reported a 1024x768@60 KMS
mode and XR24 framebuffer, and a later SurfaceFlinger snapshot reported power
mode On and a 1024x768 device-composed FallbackHome layer. The host recorded
one 1024x768 active-resource transfer/flush and an entirely black capture.
The last saved input snapshot had Quickstep as focused application but no
focused window; a SystemUI ANR window was present but marked not visible in
that snapshot. No post-boot key or tap was sent. This experiment demonstrates
that matching the requested KMS geometry did not alone produce a desktop in
this run; it does not rule out other modes, transient timing or other failures.
The default 800x600 path is unchanged, and neither diagnostic image is certified.
