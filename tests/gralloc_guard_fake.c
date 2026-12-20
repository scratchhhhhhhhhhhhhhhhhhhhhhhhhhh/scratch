/* Host-only fake: no DRM device is opened by this test. */
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <sys/ioctl.h>
#include <unistd.h>
static int drops;
static int auth_checks;
static int set_master_calls;
static int auth_errno = EACCES;
void test_auth_errno(int value) { auth_errno = value; }
int test_drop_count(void) { return drops; }
int test_auth_count(void) { return auth_checks; }
int test_set_master_count(void) { return set_master_calls; }
static int fake_set_master(void) {
    /* Every third attempt succeeds, so each guard path sees both the
     * denied-claim behavior and the successful-claim release. */
    if (++set_master_calls % 3 == 0) return 0;
    errno = EBUSY;
    return -1;
}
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
    /* The dumb-buffer create as minigbm encodes it (0xc04064a0): the windowed
     * guard brackets this with a transient acquire/drop. */
    if (request == 0xc04064a0ul) { return 0; }
    if (request == _IO('d', 0x1e)) { return fake_set_master(); }
    if (request == _IOW('d', 0x11, unsigned int)) {
        va_list args; va_start(args, request);
        unsigned int *magic = va_arg(args, unsigned int *);
        if (*magic == 0) auth_checks++;
        va_end(args);
        errno = auth_errno;
        return -1;
    }
    return -1;
}
#ifndef FAKE_NO_DRM
int drmSetMaster(int fd) { (void)fd; return fake_set_master(); }
int drmIsMaster(int fd) { (void)fd; errno = EACCES; return 0; }
#endif
