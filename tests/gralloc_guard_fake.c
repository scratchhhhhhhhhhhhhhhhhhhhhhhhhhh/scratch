/* Host-only fake: no DRM device is opened by this test. */
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <sys/ioctl.h>
#include <unistd.h>
static int drops;
int test_drop_count(void) { return drops; }
int __open_2(const char *path, int flags) {
    (void)path; (void)flags;
    return open("/dev/null", O_RDONLY);
}
int __openat_2(int dirfd, const char *path, int flags) {
    (void)dirfd; (void)path; (void)flags;
    return open("/dev/null", O_RDONLY);
}
int ioctl(int fd, unsigned long request, ...) {
    (void)fd;
    if (request == _IO('d', 0x1f)) { drops++; return 0; }
    return -1;
}
int drmSetMaster(int fd) { (void)fd; errno = EBUSY; return -1; }
int drmIsMaster(int fd) { (void)fd; errno = EACCES; return 0; }
