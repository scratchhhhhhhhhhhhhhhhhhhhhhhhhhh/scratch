#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
int main(int argc, char **argv) {
    /* The guard caches its mode from the exec environment (init's rc setenv
     * precedes exec in the guest), so this binary runs twice with different
     * environments and an argv-selected assertion set. */
    if (argc != 2) return 64;
    int windowed = strcmp(argv[1], "windowed") == 0;
    int dropopen = strcmp(argv[1], "dropopen") == 0;
    if (!windowed && !dropopen) return 64;
    int fd = open("/dev/null", O_RDONLY);
    if (fd < 0) return 1;
    close(fd);
    int (*set_master)(int) = (int (*)(int))dlsym(RTLD_DEFAULT, "drmSetMaster");
    if (!set_master) return 2;
    int (*fortified_open)(const char *, int) = (int (*)(const char *, int))dlsym(RTLD_DEFAULT, "__open_2");
    int (*fortified_openat)(int, const char *, int) = (int (*)(int, const char *, int))dlsym(RTLD_DEFAULT, "__openat_2");
    int (*drops)(void) = (int (*)(void))dlsym(RTLD_DEFAULT, "test_drop_count");
    int (*set_count)(void) = (int (*)(void))dlsym(RTLD_DEFAULT, "test_set_master_count");
    if (!fortified_open || !fortified_openat || !drops || !set_count) return 4;
    int (*real_ioctl)(int, unsigned long, ...) = (int (*)(int, unsigned long, ...))dlsym(RTLD_DEFAULT, "ioctl");
    if (!real_ioctl) return 9;
    errno = 0;
    /* v4: no guarded process may idle-hold master. Every mode drops at open
     * and releases a successful claim immediately; the windowed allocator
     * additionally brackets each primary-node dumb-buffer create with a
     * transient acquire/drop. */
    int rc1 = set_master(-1); /* fake attempt 1: denied */
    if (windowed) {
        /* A denied claim is reported as success so the allocator survives
         * without master (boot 50498478967 crash loop). */
        if (rc1 != 0) return 3;
    } else if (rc1 == 0 || errno != EBUSY) {
        return 3;
    }
    fd = fortified_open("/dev/dri/card0", O_RDWR);
    if (fd < 0 || drops() != 1) return 5;
    close(fd);
    fd = fortified_open("/dev/null", O_RDONLY);
    if (fd < 0 || drops() != 1) return 6;
    close(fd);
    fd = fortified_openat(AT_FDCWD, "/dev/dri/card0", O_RDWR);
    if (fd < 0 || drops() != 2) return 8;
    if (!windowed) {
        /* Drop-open: a real denied claim stays denied, and a later real
         * success is released instantly (fake attempt 3 succeeds). */
        if (set_master(-1) != -1 || errno != EBUSY || drops() != 2) return 10;
        if (set_master(-1) != 0 || drops() != 3) return 11;
        errno = 0;
        if (real_ioctl(fd, 0xc04064a0ul) != 0 || drops() != 3) return 12;
        close(fd);
        puts("drop-open mapper mode verified: open drops master, claims release instantly");
        return 0;
    }
    /* Windowed: the explicit denied claim above was fabricated as success.
     * The card0 fd (fake-resolved to /dev/null) brackets its dumb creates:
     * denied pre-acquires run the create masterless, a successful
     * pre-acquire is released the instant the create completes. */
    setenv("NEXUS_TEST_PRIMARY_TARGET", "/dev/null", 1);
    /* fake attempt 2 (denied pre-acquire): create passes through unheld. */
    if (real_ioctl(fd, 0xc04064a0ul) != 0 || drops() != 2) return 13;
    /* fake attempt 3 (successful explicit claim): released immediately. */
    if (set_master(-1) != 0 || drops() != 3) return 14;
    /* fake attempt 4 (denied pre-acquire). */
    if (real_ioctl(fd, 0xc04064a0ul) != 0 || drops() != 3) return 15;
    /* fake attempt 5 (denied pre-acquire). */
    if (real_ioctl(fd, 0xc04064a0ul) != 0 || drops() != 3) return 16;
    /* fake attempt 6 (successful pre-acquire): held through the create,
     * released right after it. */
    if (real_ioctl(fd, 0xc04064a0ul) != 0 || drops() != 4) return 17;
    /* fake attempt 7 (denied explicit claim): fabricated success, no hold. */
    if (set_master(-1) != 0 || drops() != 4) return 18;
    if (set_count() != 7) return 19;
    unsetenv("NEXUS_TEST_PRIMARY_TARGET");
    /* Without the override the fake's fd no longer matches the primary
     * target: the create runs unbracketed and nothing drops. */
    if (real_ioctl(fd, 0xc04064a0ul) != 0 || drops() != 4) return 20;
    close(fd);
    puts("windowed master arbitration verified: open drop, claim release, create bracket");
    return 0;
}
