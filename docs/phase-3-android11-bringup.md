# Android 11 native guest: in-progress bring-up

## Candidate and evidence status

The **provisional experimental candidate** is the matching Waydroid LineageOS
18.1 Vanilla x86_64 system and Mainline vendor pair dated 2023-09-02. This is a
container userspace pair, not a complete VM image. It was chosen for comparative
Android 11 userspace inspection, **not** because its native-engine compatibility
has been established. Specifically, the upstream [18.1 device definition](https://github.com/waydroid/android_device_waydroid_waydroid/blob/lineage-18.1/device.mk)
selects `hwcomposer.waydroid` and Mesa/SwiftShader components in its current
branch; that does not prove this particular 2023 binary contains a direct DRM
composer, nor that it can present to our virtio-gpu. Wayland-specific container
integration likely needs replacement/adaptation. The engine's virtio-gpu is a
**2D subset**, not virgl or guest 3D. Never imply Mesa/virgl acceleration from
successful 2D Linux DRM tests.

Source files: `lineage-18.1-20230902-VANILLA-waydroid_x86_64-system.zip` and
`lineage-18.1-20230902-MAINLINE-waydroid_x86_64-vendor.zip` from Waydroid's
SourceForge distribution. The sandbox cannot fetch SourceForge directly;
GitHub CI is used for the isolated download. No publisher checksum/signature has
been verified yet, no redistribution rights determined, and no guest code is
executed during inspection. The inventory records SHA-256 fingerprints, which
are **not publisher authentication**. `VANILLA` does not establish complete
licence compliance or absence of all proprietary components.

## Disk layout (implemented assembler; candidate build still pending)

`guest-os/tools/assemble_disk.py` writes a fresh sparse raw MBR disk:

| Guest node, when an MBR-capable Linux kernel enumerates it | Contents |
|---|---|
| `/dev/vda1` | Unmodified upstream raw ext4 `system.img`, copied byte-for-byte |
| `/dev/vda2` | Unmodified upstream raw ext4 `vendor.img`, copied byte-for-byte |
| `/dev/vda3` | New, empty 1 GiB ext4 `NEXUS_DATA` scaffold |

Partitions are type `0x83`, 512-byte sectors, 1 MiB aligned; exact offsets,
sizes, input hashes and raw-disk SHA are emitted into the manifest. ZLAG v1
import and verification are wired into the CI inventory job. This does **not**
make the output bootable: there is no bootloader, Android first-stage ramdisk,
fstab, mount/SELinux policy, hardware composer adaptation or functioning
launcher integration. Kernel and initramfs are external to ZLAG in the direct
Linux loader. A new per-boot COW overlay will be mandatory once a boot fixture
exists. Do not use the diagnostic image as a distributable or overwrite a user
base. The assembler has local positive and negative tests using synthetic images;
those are not a real Android disk test.

## Measured roadblocks

- [Inventory run 47154986761](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47154986761)
  reached and checksum-verified the Linux 6.6 APIC test-kernel artifact, but its
  bulk SourceForge download failed with curl exit **28** (timeout). It never
  reached candidate inspection or disk assembly. The [network probe 47157005052](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47157005052)
  showed a successful 65,536-byte ranged GET from the Phoenix mirror; a different
  mirror failed DNS. A newer inventory uses bounded checked ranges, and its run
  status must be inspected before claiming any images were assembled.
- The test kernel enables virtio-mmio GPU/input/block, binder, ashmem and MBR
  partitions, but it was built for small Linux diagnostic fixtures. Its presence
  alone does not validate Android kernel feature, SELinux, cgroup, mount,
  properties or Android userspace requirements.
- `rust/nexus-engine/src/main.rs` rejects `--apic-probe` with
  `probe-android-*`: `--apic-probe supports Linux diagnostics only, not Android/APK`.
  The Phase 2 combined APIC player cannot yet be substituted into the Android
  probe by flipping that flag. Removing the guard without integrating the
  Android stop conditions, private bridge and memory/presentation synchronization
  would not prove correctness.
- The older, **different Bliss Android 11** observation
  [45865579002](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/45865579002)
  reached Android second-stage init at 15,456 ms, but exited with
  `Kernel exit budget exceeded; last reason=0x2, RIP=0xffffffff81d33b77, IO=0x3fd`
  at 69,171 ms, with `android_home_ready_ms: null`. Its logs include missing
  cpuset/stune task profiles. This is historical diagnostic evidence from a
  different source/engine commit, **not a boot log for Waydroid or the current
  certified Phase 2 engine**, and it does not identify the cause of all hangs.

## Latest DRM-HWC observation (run 47234503343)

The experimental Bliss `hwcomposer.drm.so` staging replaced Waydroid's Wayland
composer and removed the earlier composer SIGSEGV/SIGABRT loop: serial shows
`IComposer/default` registering and `SurfaceFlinger` initialising SwiftShader
`EGLSurface: 8-8-8-8`. Two further defects were then identified from the
replayed ext4 snapshot:

- Waydroid patches `SurfaceFlinger`'s `Composer::registerCallback()` to resolve
  `V1_0::IWaydroidDisplay::getService()`. With `vendor.waydroid.*` still declared
  in `/vendor/etc/vintf/manifest.xml`, that HIDL lookup blocks forever for a HAL
  this experiment replaced, so the framework never reaches `startBootAnim()`.
  `guest-os/tools/stage_drm_vendor.py` now strips exactly those four `<hal>`
  blocks and re-verifies the file, label and mode by readback. Waydroid's Java
  callers already null-guard `getService()`.
- `/vendor/etc/init/init.waydroid.rc` overrides the composer service with
  `--desktop_file_hint=Waydroid.desktop` and `user host`. The same tool rewrites
  that block to AOSP semantics (`user system`, `group graphics drmrpc`,
  `capabilities SYS_NICE`) while leaving every other service untouched.
- `ro.sf.lcd_density=160` is now set with the other graphics properties because
  SurfaceFlinger logged `ro.sf.lcd_density must be defined as a build property`.

`gralloc.gbm.so` from the same Waydroid build is **not** interchangeable with the
Bliss composer: Bliss `platformdrmgeneric.cpp` casts the `buffer_handle_t` to
`android_gralloc_t` from `android/gralloc_handle.h` and reads
`prime_fd/width/height/format/usage/stride`, while Waydroid's `gralloc_gbm.so`
backs handles with `cros_gralloc_handle` and imports via
`GBM_BO_IMPORT_FD_MODIFIER`. The pairing must stay internally consistent
(Bliss composer + Bliss `gralloc.gbm.so`, or Waydroid composer + Waydroid
gralloc); mixing them is an unproven ABI experiment. The kernel side also now
enables `CONFIG_ADVISE_SYSCALLS` so `zygote64` stops aborting on
`madvise(MADV_RANDOM)` in `IcuRegistration`, plus the `android-base.config`
netfilter/routing, SELinux-xattr, `memfd`, `sync_file`, `PSI`, `TASKSTATS`,
`DMABUF_HEAPS` and RTC options needed by `netd` and `SystemServer`.

## Branding staging and remaining gate

`guest-os/branding/stage.py` and its README create a separate overlay with the
requested Android 11 identity properties and opt-in animation. It checks the
source-reported API level, validates property limits and preserves the upstream
source tree; a missing root `/default.prop` is skipped rather than invented.
`guest-os/tools/install_branding.py` then installs that overlay into a **copy** of
the system image with `debugfs`, preserving and read-back-verifying mode,
`uid`/`gid` and the `security.selinux` xattr, and only creates `/media` from an
explicit allow list. Its manifest states `properties_verified_offline_only` and
`boot_verified: false`. Original notices are
not replaced, but the tool does not establish a complete combined AOSP,
LineageOS, Linux, Mesa and third-party notice. Wallpaper and launcher resources,
image insertion, SELinux xattrs and effective properties require candidate-specific
work and verification. [Brand profile CI 47157004707](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47157004707)
passed host-side staging/profile tests only.

The existing `tests/native_android_home_checkpoint.py` targets an older Bliss
layout and uses a nonuniform screenshot; it does not prove that Win32 input
changes Android UI or that a capture depicts the launcher. Do not reuse its
success as this mission's acceptance. A future actual fixture must capture,
from the same cold boot and isolated overlay: ordered init/binder/HAL stages;
actual Android 11 `getprop` branding; SurfaceFlinger/composer and virtio-gpu
scanout evidence; a verified resumed launcher correlated to its captured pixels;
Win32 keyboard/mouse events reaching Android EventHub and causing an observable
UI state change; no definitive crash/ANR/hang; unchanged base hash; and host
monotonic cold-start-to-usable-Home time **strictly below 100,000 ms**. Until
there is an evidence producer and these checks pass, no Android Home,
performance, visual branding or distributable image is claimed.

## WHP APIC first-stage observations (experimental)

The Windows two-vCPU [run 47218529960](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47218529960) mounted the candidate's system and vendor read-only and data read-write on an isolated COW, and reached its real `/init`. This is not a boot success. The image's `/init` is an absolute `/system/bin/init` symlink; the bootstrap checks that target beneath the mounted root before changing root. The original Phase 2 test kernel lacks `MULTIUSER` and `TMPFS`, among other Android prerequisites, and Android first-stage aborted with `setgroups` and tmpfs errors.

The separately built experimental Android-oriented kernel [run 47219397522](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47219397522) eliminated those particular errors in [run 47220056065](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47220056065), but Android init still aborted:

```
NEXUS_VM_MOUNTS_COMPLETE system=ro vendor=ro data=rw
NEXUS_VM_ANDROID_INIT_EXEC /init
init: mknod("/dev/kmsg", S_IFCHR | 0600, makedev(1, 11)) failed File exists
init: mknod("/dev/random", S_IFCHR | 0666, makedev(1, 8)) failed File exists
init: mknod("/dev/urandom", S_IFCHR | 0666, makedev(1, 9)) failed File exists
init: Init encountered errors starting first stage, aborting
```

The kernel saw virtio GPU with `-virgl`, 1 scanout and 0 cap sets, and initialized binder kernel devices and ashmem. This is not evidence of running ueventd, binder services, compositor, or input. The error snapshot reported AP CPU1 halted after the guest rebooted; the snapshot does not identify the cause of any other interrupt problem. The checkpoint confirmed the base ZLAG hash unchanged. An empty tmpfs device tree is now used for the handoff, but still needs a new real VM run and a coldboot/permission audit. Android is deliberately run permissive in this isolated experiment; this is not acceptable evidence of a production SELinux policy or verified boot.

The new kernel has not been certified for Android compatibility, clocks, or Phase 2. APIC device routes remain COM2 GSI 3, block GSI 5, GPU GSI 7, input GSI 9; the Phase 2 Linux IRQ test does not prove Android service-level handlers. The Android probe intentionally remains noncertifying even if a second-stage log is observed. HWC/gralloc compatibility, real visual branding and licensing, Home, user input, and the strict sub-100-second host-clock criterion remain outstanding.

The archive inventory run [47217547207](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47217547207) completed and saved the checked source cache; this first run does not prove a cache hit on a subsequent run. Matching fingerprints provide reproducibility, not independent upstream authenticity.

With an empty device filesystem, [run 47221199612](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47221199612) reached Android's first and second init stages. It started ueventd and attempted binder service startup, but rebooted after a 32-bit BoringSSL self-test reported `Exec format error`. [Evidence inspection 47221863276](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47221863276) records missing Waydroid ueventd config, SELinux device-label errors, and service startup; it does not establish successful IPC or correct device permissions.

After enabling 32-bit execution, [run 47222431528](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47222431528) shows the vendor 32- and 64-bit BoringSSL self-tests exit successfully. Android then rebooted because `bpfloader` exited status 2. The [captured excerpts](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47223010276) do not establish the underlying BPF failure. The experimental kernel is being extended with BPF support; a new VM run must establish whether this resolves it rather than bypassing the check. PTY and cgroup errors are also unresolved. No SurfaceFlinger start, interactive Home, valid branding, or clock and interrupt certification has been shown.

The BPF-enabled kernel built in [47223505099](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47223505099). Its [VM diagnostic 47224194103](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47224194103) progressed beyond the earlier BPF-triggered reboot. Android init started SurfaceFlinger and zygote services, but startup was not successful: the vendor composer repeatedly received signal 11, SurfaceFlinger was killed on composer restart, and `hwservicemanager` could not find `android.hardware.graphics.composer@2.1::IComposer/default`. The VM eventually hit its 180-second deadline. [Inspection 47225496721](https://github.com/scratchhhhhhhhhhhhhhhhhhhhhhhhhhh/scratch/actions/runs/47225496721) also records missing cpuset/stune paths, failed binder replies, and device SELinux-label errors. These observations do not establish why the composer crashes, that zygote initialized, or that system_server or Home ran. The base ZLAG checksum remained unchanged. This remains a failing diagnostic, not Phase 3 acceptance.
