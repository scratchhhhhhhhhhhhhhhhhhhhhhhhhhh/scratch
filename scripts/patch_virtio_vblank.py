"""Patch the v6.6 virtio-gpu driver with a vblank timer.

Upstream virtio-gpu registers no vblank support at all: no drm_vblank_init,
no drm_crtc_handle_vblank anywhere. The composer's vsync thread blocks on
drmWaitVBlank forever, so SurfaceFlinger never receives a vsync callback,
never schedules a present, and the composer never performs a page flip - the
scanout stays on the kernel framebuffer console's buffer with the display
physically dark behind whatever the guest renders (every boot of this
session: set=3 from the fbcon client only, zero flips, black captures while
the launcher was displayed). A 16 ms timer while the crtc is active gives
the vblank core a real event source: drm_crtc_handle_vblank wakes the
composer's wait, timestamps flow, and the atomic path - which now also waits
for vblanks like on real hardware - flips actual rendered frames onto the
scanout.
"""
import sys

path = 'drivers/gpu/drm/virtio/virtgpu_display.c'
src = open(path).read()

failures = []


def replace(anchor, replacement, label):
    if replacement in src:
        return src  # already patched
    if anchor not in src:
        failures.append(label)
        return src
    return src.replace(anchor, replacement, 1)


# The vblank timer and its start/stop helpers live with the CRTC callbacks.
HELPERS_ANCHOR = (
    'static void virtio_gpu_crtc_atomic_enable(struct drm_crtc *crtc,\n'
    '\t\t\t\t\t  struct drm_atomic_state *state)\n'
    '{\n'
    '}\n'
)
HELPERS = (
    'static struct timer_list virtio_gpu_vblank_timer;\n'
    'static struct drm_crtc *virtio_gpu_vblank_crtc;\n'
    '\n'
    '/* One scanout, one CRTC: a 16 ms timer stands in for the hardware\n'
    ' * vblank interrupt the virtio-gpu device does not provide. The vblank\n'
    ' * core is interrupt-safe, so the timer callback may call it directly. */\n'
    'static void virtio_gpu_vblank_timer_fn(struct timer_list *t)\n'
    '{\n'
    '\tstruct drm_crtc *crtc = virtio_gpu_vblank_crtc;\n'
    '\n'
    '\tif (!crtc || !crtc->state || !crtc->state->active)\n'
    '\t\treturn;\n'
    '\tdrm_crtc_handle_vblank(crtc);\n'
    '\tmod_timer(&virtio_gpu_vblank_timer, jiffies + msecs_to_jiffies(16));\n'
    '}\n'
    '\n'
    'static void virtio_gpu_vblank_start(struct drm_crtc *crtc)\n'
    '{\n'
    '\tvirtio_gpu_vblank_crtc = crtc;\n'
    '\tmod_timer(&virtio_gpu_vblank_timer, jiffies + msecs_to_jiffies(16));\n'
    '}\n'
    '\n'
    'static void virtio_gpu_vblank_stop(void)\n'
    '{\n'
    '\tdel_timer_sync(&virtio_gpu_vblank_timer);\n'
    '\tvirtio_gpu_vblank_crtc = NULL;\n'
    '}\n'
    '\n'
    'static void virtio_gpu_crtc_atomic_enable(struct drm_crtc *crtc,\n'
    '\t\t\t\t\t  struct drm_atomic_state *state)\n'
    '{\n'
    '\tdrm_crtc_vblank_on(crtc);\n'
    '\tvirtio_gpu_vblank_start(crtc);\n'
    '}\n'
)
src = replace(HELPERS_ANCHOR, HELPERS, 'crtc_enable')

# The disable path must stop the timer before the scanout is dropped, and
# park the vblank counter so waiters do not hang on a disabled CRTC.
DISABLE_ANCHOR = (
    'static void virtio_gpu_crtc_atomic_disable(struct drm_crtc *crtc,\n'
    '\t\t\t\t\t   struct drm_atomic_state *state)\n'
    '{\n'
    '\tstruct drm_device *dev = crtc->dev;'
)
DISABLE = (
    'static void virtio_gpu_crtc_atomic_disable(struct drm_crtc *crtc,\n'
    '\t\t\t\t\t   struct drm_atomic_state *state)\n'
    '{\n'
    '\tstruct drm_device *dev = crtc->dev;\n'
    '\n'
    '\tvirtio_gpu_vblank_stop();\n'
    '\tdrm_crtc_vblank_off(crtc);'
)
src = replace(DISABLE_ANCHOR, DISABLE, 'crtc_disable')

# Initialize the vblank core for the single CRTC and arm the timer structure
# during modeset init.
INIT_ANCHOR = (
    '\tret = drmm_mode_config_init(vgdev->ddev);\n'
    '\tif (ret)\n'
    '\t\treturn ret;\n'
)
INIT = (
    '\tret = drmm_mode_config_init(vgdev->ddev);\n'
    '\tif (ret)\n'
    '\t\treturn ret;\n'
    '\n'
    '\tret = drm_vblank_init(vgdev->ddev, 1);\n'
    '\tif (ret)\n'
    '\t\treturn ret;\n'
    '\ttimer_setup(&virtio_gpu_vblank_timer, virtio_gpu_vblank_timer_fn, 0);\n'
)
src = replace(INIT_ANCHOR, INIT, 'modeset_init')

# The timer helpers need the timer API and the vblank core.
INCLUDE_ANCHOR = '#include <drm/drm_atomic_helper.h>\n'
INCLUDE = (
    '#include <drm/drm_atomic_helper.h>\n'
    '#include <drm/drm_vblank.h>\n'
    '#include <linux/timer.h>\n'
)
src = replace(INCLUDE_ANCHOR, INCLUDE, 'includes')

if failures:
    for label in failures:
        print('MISSING ANCHOR: ' + label, file=sys.stderr)
    sys.exit(1)

open(path, 'w').write(src)
print('Patched virtgpu_display.c with the vblank timer')
