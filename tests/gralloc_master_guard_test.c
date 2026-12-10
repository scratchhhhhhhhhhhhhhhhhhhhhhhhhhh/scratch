#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>
int main(void) {
    int fd = open("/dev/null", O_RDONLY);
    if (fd < 0) return 1;
    close(fd);
    int (*set_master)(int) = (int (*)(int))dlsym(RTLD_DEFAULT, "drmSetMaster");
    if (!set_master) return 2;
    errno = 0;
    if (set_master(-1) != -1 || errno != EPERM) return 3;
    int (*fortified_open)(const char *, int) = (int (*)(const char *, int))dlsym(RTLD_DEFAULT, "__open_2");
    int (*drops)(void) = (int (*)(void))dlsym(RTLD_DEFAULT, "test_drop_count");
    if (!fortified_open || !drops) return 4;
    fd = fortified_open("/dev/dri/card0", O_RDWR);
    if (fd < 0 || drops() != 1) return 5;
    close(fd);
    fd = fortified_open("/dev/null", O_RDONLY);
    if (fd < 0 || drops() != 1) return 6;
    close(fd);
    int (*fortified_openat)(int, const char *, int) = (int (*)(int, const char *, int))dlsym(RTLD_DEFAULT, "__openat_2");
    if (!fortified_openat) return 7;
    fd = fortified_openat(AT_FDCWD, "/dev/dri/card0", O_RDWR);
    if (fd < 0 || drops() != 2) return 8;
    close(fd);
    puts("guard denial, normal open, and fortified primary opens verified");
    return 0;
}
