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
    puts("guard denial and normal open verified");
    return 0;
}
