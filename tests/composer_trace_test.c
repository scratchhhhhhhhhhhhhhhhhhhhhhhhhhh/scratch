#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
int main(void) {
    int (*op)(const char *, int) = (int (*)(const char *, int))dlsym(RTLD_DEFAULT, "__open_2");
    int (*drops)(void) = (int (*)(void))dlsym(RTLD_DEFAULT, "test_drop_count");
    int (*auth_count)(void) = (int (*)(void))dlsym(RTLD_DEFAULT, "test_auth_count");
    int (*set)(int) = (int (*)(int))dlsym(RTLD_DEFAULT, "drmSetMaster");
    int (*is)(int) = (int (*)(int))dlsym(RTLD_DEFAULT, "drmIsMaster");
    if (!op || !drops || !auth_count || !set || !is) return 1;
    errno = EDOM;
    int fd = op("/dev/dri/card0", O_RDWR);
    if (fd < 0 || drops() != 0 || auth_count() != 1 || errno != EDOM) return 2;
    errno = 0;
    if (set(fd) != -1 || errno != EBUSY) return 3;
    errno = 0;
    if (is(fd) != 0 || errno != EACCES) return 4;
    close(fd);
    return 0;
}
