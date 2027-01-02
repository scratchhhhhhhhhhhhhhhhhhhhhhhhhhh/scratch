/* Host check for the test-pattern drawing: bar colours, ramp, border, layout. */
#define NEXUS_TEST_PATTERN_NO_MAIN
#include "../guest-os/tools/vm_test_pattern.c"

#include <stdio.h>
#include <stdlib.h>

#define W 800
#define H 600

static int failures;

static void expect_px(const uint8_t *fb, size_t stride, int x, int y, uint8_t r, uint8_t g, uint8_t b) {
    const uint8_t *p = fb + (size_t)y * stride + (size_t)x * 4;
    if (p[2] != r || p[1] != g || p[0] != b) {
        fprintf(stderr, "pixel (%d,%d) expected %u,%u,%u got %u,%u,%u\n", x, y, r, g, b, p[2], p[1], p[0]);
        failures++;
    }
}

int main(void) {
    size_t stride = (size_t)W * 4 + 64; /* padded pitch: must be honoured */
    uint8_t *fb = calloc(stride, H);
    if (!fb) return 1;
    if (nexus_draw_test_pattern(fb, W, H, stride, 32) != 0) { fprintf(stderr, "draw failed\n"); return 1; }

    /* Bars across the top three quarters: first bar white, last bar black. */
    expect_px(fb, stride, 50, 100, 255, 255, 255);
    expect_px(fb, stride, 150, 100, 255, 255, 0);
    expect_px(fb, stride, 250, 100, 0, 255, 255);
    expect_px(fb, stride, 750, 100, 0, 0, 0);
    /* Border is white on all four edges. */
    expect_px(fb, stride, 0, 300, 255, 255, 255);
    expect_px(fb, stride, 799, 300, 255, 255, 255);
    expect_px(fb, stride, 400, 0, 255, 255, 255);
    expect_px(fb, stride, 400, 599, 255, 255, 255);
    /* Ramp in the bottom quarter: dark at left, bright at right. */
    expect_px(fb, stride, 10, 500, 3, 3, 3);   /* 10*255/799 */
    expect_px(fb, stride, 790, 500, 252, 252, 252); /* 790*255/799 */
    /* Padding bytes after each row are not written. */
    if (fb[(size_t)100 * stride + W * 4] != 0) { fprintf(stderr, "row padding written\n"); failures++; }
    /* Unsupported formats are rejected, not drawn. */
    if (nexus_draw_test_pattern(fb, W, H, stride, 16) != -1) { fprintf(stderr, "16bpp accepted\n"); failures++; }
    if (nexus_draw_test_pattern(fb, W, H, (size_t)W * 2, 32) != -1) { fprintf(stderr, "short stride accepted\n"); failures++; }

    free(fb);
    if (failures) { fprintf(stderr, "%d failures\n", failures); return 1; }
    puts("vm_test_pattern: ok");
    return 0;
}
