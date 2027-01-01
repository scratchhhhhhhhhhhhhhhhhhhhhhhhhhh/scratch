/* Static PID 1 that paints a known test pattern on /dev/fb0 and then idles.
 *
 * Purpose: verify the scanout path (guest framebuffer -> virtual display ->
 * engine capture) without waiting for Android. A correct capture shows eight
 * labelled colour bars, a grey ramp and a white border. Anything else on the
 * capture means the pixel layout, stride or byte order is wrong somewhere in
 * the path, which is the open question for the Android frames.
 *
 * Build: gcc -std=c11 -static -O2 -Wall -Wextra -Werror vm_test_pattern.c
 * Define NEXUS_TEST_PATTERN_NO_MAIN to compile only the drawing code (host test).
 */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#ifndef NEXUS_TEST_PATTERN_NO_MAIN
#include <linux/fb.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/stat.h>
#endif

/* Writes one pixel. Only 32-bit formats are used by the scanout (XRGB8888);
 * the byte order is B,G,R,X in memory, which is the little-endian XRGB word. */
static void put_pixel(uint8_t *fb, size_t stride, int bpp, int x, int y,
                      uint8_t r, uint8_t g, uint8_t b) {
    uint8_t *p = fb + (size_t)y * stride + (size_t)x * (size_t)(bpp / 8);
    p[0] = b;
    p[1] = g;
    p[2] = r;
    if (bpp == 32) p[3] = 0xff;
}

/* Returns 0 on success, -1 for a format this pattern does not support. */
int nexus_draw_test_pattern(uint8_t *fb, int width, int height, size_t stride, int bpp) {
    if (!fb || width <= 0 || height <= 0 || bpp != 32 || stride < (size_t)width * 4) return -1;
    static const uint8_t bars[8][3] = {
        {255, 255, 255}, {255, 255, 0}, {0, 255, 255}, {0, 255, 0},
        {255, 0, 255},   {255, 0, 0},   {0, 0, 255},   {0, 0, 0},
    };
    int ramp_top = height * 3 / 4;
    for (int y = 0; y < height; y++) {
        for (int x = 0; x < width; x++) {
            uint8_t r, g, b;
            if (y < ramp_top) {
                int bar = x * 8 / width;
                if (bar > 7) bar = 7;
                r = bars[bar][0];
                g = bars[bar][1];
                b = bars[bar][2];
            } else {
                uint8_t v = (uint8_t)(x * 255 / (width > 1 ? width - 1 : 1));
                r = g = b = v;
            }
            /* A two-pixel white border makes the edges and any offset obvious. */
            if (x < 2 || y < 2 || x >= width - 2 || y >= height - 2) {
                r = g = b = 255;
            }
            put_pixel(fb, stride, bpp, x, y, r, g, b);
        }
    }
    return 0;
}

#ifndef NEXUS_TEST_PATTERN_NO_MAIN
static void mark(const char *line) {
    int fd = open("/dev/kmsg", O_WRONLY);
    if (fd >= 0) {
        dprintf(fd, "<6>NEXUS_TESTPAT %s\n", line);
        close(fd);
    }
}

/* Logs what framebuffer devices the kernel has, so a missing /dev/fb0 is
 * explained by the next run instead of guessed at. */
static void mark_fb_inventory(void) {
    char line[256];
    int fd = open("/proc/fb", O_RDONLY);
    if (fd >= 0) {
        ssize_t n = read(fd, line, sizeof line - 1);
        close(fd);
        if (n > 0) {
            line[n] = '\0';
            for (char *p = line; *p; p++) if (*p == '\n') *p = ';';
            char out[320];
            snprintf(out, sizeof out, "proc_fb %s", line);
            mark(out);
            return;
        }
    }
    mark("proc_fb_empty");
}

static void timer_ticks(int count) {
    for (int i = 0; i < count; i++) {
        struct timespec before, after, want = {1, 0};
        clock_gettime(CLOCK_MONOTONIC, &before);
        nanosleep(&want, NULL);
        clock_gettime(CLOCK_MONOTONIC, &after);
        long slept_ms = (long)(after.tv_sec - before.tv_sec) * 1000L
                        + (after.tv_nsec - before.tv_nsec) / 1000000L;
        char line[120];
        snprintf(line, sizeof line, "timer_tick i=%d slept_ms=%ld mono_s=%ld",
                 i, slept_ms, (long)after.tv_sec);
        mark(line);
    }
    mark("timer_ticks_done");
}

int main(void) {
    /* PID 1 must not exit. Mount devtmpfs so /dev/fb0 exists; ignore EBUSY. */
    mkdir("/dev", 0755);
    (void)mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
    mark("start");

    /* The fbdev node can register a little after PID 1 starts, so poll for it
     * for up to 60 s before concluding it is absent. */
    int fd = -1;
    for (int attempt = 0; attempt < 120 && fd < 0; attempt++) {
        fd = open("/dev/fb0", O_RDWR);
        if (fd < 0) {
            struct timespec ts = {0, 500000000L};
            nanosleep(&ts, NULL);
        }
    }
    if (fd < 0) {
        mark("no_fb0");
        mark_fb_inventory();
    } else {
        struct fb_var_screeninfo var;
        struct fb_fix_screeninfo fix;
        if (ioctl(fd, FBIOGET_VSCREENINFO, &var) == 0 && ioctl(fd, FBIOGET_FSCREENINFO, &fix) == 0) {
            size_t stride = fix.line_length;
            size_t len = stride * var.yres_virtual;
            uint8_t *fb = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
            char line[160];
            snprintf(line, sizeof line, "info w=%u h=%u bpp=%u stride=%zu", var.xres, var.yres,
                     var.bits_per_pixel, stride);
            mark(line);
            if (fb != MAP_FAILED &&
                nexus_draw_test_pattern(fb, (int)var.xres, (int)var.yres, stride, (int)var.bits_per_pixel) == 0) {
                mark("drawn");
            } else {
                mark("draw_failed");
            }
        } else {
            mark("ioctl_failed");
        }
        close(fd);
    }
    /* Timer check (tracing only): 20 one-second sleeps, each marked with the
     * measured elapsed time. A stalled timer shows as a long or missing tick. */
    timer_ticks(20);
    for (;;) pause();
}
#endif
