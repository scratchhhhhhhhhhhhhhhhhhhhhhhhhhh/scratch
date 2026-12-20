#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
int main(void) {
    int fd = open("/dev/null", O_RDONLY);
    if (fd < 0) return 1;
    close(fd);
    int (*set_master)(int) = (int (*)(int))dlsym(RTLD_DEFAULT, "drmSetMaster");
    if (!set_master) return 2;
    errno = 0;
    /* Windowed arbitration: a denied claim is reported as success so the
     * allocator survives without master (boot 50498478967 crash loop). */
    if (set_master(-1) != 0) return 3;
    int (*fortified_open)(const char *, int) = (int (*)(const char *, int))dlsym(RTLD_DEFAULT, "__open_2");
    int (*drops)(void) = (int (*)(void))dlsym(RTLD_DEFAULT, "test_drop_count");
    if (!fortified_open || !drops) return 4;
    /* No master drop at open any more: the hold must last through the
     * allocation's own ioctl (boot 50498478967: dropping at open broke the
     * very next dumb-buffer create). */
    fd = fortified_open("/dev/dri/card0", O_RDWR);
    if (fd < 0 || drops() != 0) return 5;
    close(fd);
    fd = fortified_open("/dev/null", O_RDONLY);
    if (fd < 0 || drops() != 0) return 6;
    close(fd);
    int (*fortified_openat)(int, const char *, int) = (int (*)(int, const char *, int))dlsym(RTLD_DEFAULT, "__openat_2");
    if (!fortified_openat) return 7;
    fd = fortified_openat(AT_FDCWD, "/dev/dri/card0", O_RDWR);
    if (fd < 0 || drops() != 0) return 8;
    /* A successful dumb-buffer create on the primary target must release
     * master exactly once: this is the windowed handover the composer's
     * retry wins. The host fake's fd cannot resolve to a real card0 node,
     * so the guard's primary-target comparison is overridden for the run. */
    setenv("NEXUS_TEST_PRIMARY_TARGET", "/dev/null", 1);
    int (*real_ioctl)(int, unsigned long, ...) = (int (*)(int, unsigned long, ...))dlsym(RTLD_DEFAULT, "ioctl");
    if (!real_ioctl) return 9;
    errno = 0;
    if (real_ioctl(fd, 0xc04064a0ul) != 0) return 10;
    if (drops() != 1) return 11;
    unsetenv("NEXUS_TEST_PRIMARY_TARGET");
    int rc2 = real_ioctl(fd, 0xc04064a0ul);
    if (rc2 != 0 || drops() != 1) return 12;
    close(fd);
    puts("windowed master arbitration, fortified opens, and post-create drop verified");
    return 0;
}
