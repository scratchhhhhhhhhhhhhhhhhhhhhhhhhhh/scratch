# DRM handover and client format investigation

Scope: disposable Android 11 Phase 3 diagnostics, not a release or certification.
The earlier bright frame from run 49247325894 did not establish a usable desktop
or input delivery, and the disk it actually used was run 49201665812; the
presence of optional guard code at a commit does not prove it was enabled.

## Handover and format

- Guarded, permission-replay disk run 49604822504 retained the captured policy and
  applied the reference guard to SurfaceFlinger, allocator and composer. Its
  offline reference system/vendor hashes were checked before the controlled
  modifications. Display property files were rewritten and read back.
- Boot 49606750449 recorded successful allocator and SurfaceFlinger
  `DRM_IOCTL_DROP_MASTER` calls and composer `drmSetMaster` returning zero on
  `/dev/dri/card0`. It had 0 active scanout samples. A successful intercepted
  call is not proof of persistent ownership or complete interposition.
- Boot 49612890348 with bounded owner tracing captured at least five failed
  1024x768 `DRM_IOCTL_MODE_ADDFB2` calls using FourCC `0x34324241` (AB24), each
  returning errno 2, despite successful PRIME imports on the same reported
  descriptor. The exact cause of errno 2 remains unknown. A successful atomic
  call was also seen, but its property payload was unreadable and does not
  prove which framebuffer was presented.
- Disk 49619325661 additionally requested HAL format 5 using the existing
  exact-hash, single-instruction SurfaceFlinger diagnostic and property. This
  changes an allocation request, not the format label on existing buffers.
  Boot 49620871526 did not reach boot completion and showed high interrupt
  activity; it cannot establish the effect on a fully initialized desktop.
- Repeat boot 49627262424 reached boot completion. The trace included successful
  1024x768 `ADDFB2` calls with `0x34325241` (AR24) and `0x34325258` (XR24),
  and successful atomic calls whose object payloads were unreadable. The native
  GPU reported 78 flushes. Its selected active scanout sample contained
  6,821/786,432 non-black pixels and 0.15764% mean luminance, below the
  78,643-pixel and 7.0% gates. No launcher focus/input gate opened, so 0/1 HOME
  and 0/1 touch were injected and recorded. The sample is not proof of a usable
  desktop, correct color or application input consumption.
- Snapshot inspection 49633090431 found a successful post-unlock HOME request,
  later system_server PID changes, and SystemUI ANR traces. Their relationship
  to the scanout loss has not been established. The logged `WAITED_HALF` is not
  itself proof of a watchdog kill.

The guard and BGRA changes are explicitly diagnostic. No certification runs were
started: the required diagnostic gates have not passed. Do not infer persistent
master ownership, connector binding, color correctness, app delivery, or safety
from individual ioctl returns or a partially non-black frame.
