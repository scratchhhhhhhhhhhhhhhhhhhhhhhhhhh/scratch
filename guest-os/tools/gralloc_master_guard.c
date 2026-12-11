/* Disposable diagnostic only: release implicit master on primary-node open.
 * A denied drmSetMaster is reported as an error, never fabricated success.
 * Symbol interposition is not proof that every possible ioctl is intercepted.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#ifdef __ANDROID__
#include <android/log.h>
#define LOG(...) __android_log_print(ANDROID_LOG_WARN, "NexusGrallocGuard", __VA_ARGS__)
#else
#define LOG(...) do { fprintf(stderr, "NexusGrallocGuard: "); fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while (0)
#endif

static bool trace_only(void) {
    const char *value = getenv("NEXUS_DRM_TRACE_ONLY");
    return value && strcmp(value, "1") == 0;
}
static bool trace_ioctls(void) {
    const char *value = getenv("NEXUS_DRM_TRACE_IOCTL");
    return trace_only() || (value && strcmp(value, "1") == 0);
}
/* The diagnostic build is x86_64 only. A fixed third register preserves the
 * ioctl argument even for requests whose libc call has no explicit argument. */
int nexus_ioctl(int fd, unsigned long request, uintptr_t argument) __asm__("ioctl");
int nexus_ioctl(int fd, unsigned long request, uintptr_t argument) {
    int (*next)(int, unsigned long, ...) = (int (*)(int, unsigned long, ...))dlsym(RTLD_NEXT, "ioctl");
    if (!next) { errno = ENOSYS; return -1; }
    int rc = next(fd, request, argument);
    int saved = errno;
    unsigned long nr = request & 0xff;
    if (trace_ioctls() && ((request >> 8) & 0xff) == 'd' &&
        (nr == 0x11 || nr == 0x1e || nr == 0x1f || nr == 0xa0 ||
         nr == 0xa2 || nr == 0xa7 || nr == 0xb2 || nr == 0xbc)) {
        char link[64], target[128];
        snprintf(link, sizeof(link), "/proc/self/fd/%d", fd);
        ssize_t n = readlink(link, target, sizeof(target) - 1);
        if (n < 0) strcpy(target, "unknown"); else target[n] = '\0';
        LOG("ioctl fd=%d target=%s request=0x%lx rc=%d errno=%d", fd, target,
            request, rc, rc < 0 ? saved : 0);
    }
    errno = saved;
    return rc;
}
int close(int fd) {
    int (*next)(int) = (int (*)(int))dlsym(RTLD_NEXT, "close");
    if (!next) { errno = ENOSYS; return -1; }
    bool card = false;
    if (trace_ioctls()) {
        char link[64], target[128];
        snprintf(link, sizeof(link), "/proc/self/fd/%d", fd);
        ssize_t n = readlink(link, target, sizeof(target) - 1);
        if (n >= 0) { target[n] = '\0'; card = strcmp(target, "/dev/dri/card0") == 0; }
    }
    int rc = next(fd), saved = errno;
    if (card) LOG("close primary fd=%d rc=%d errno=%d", fd, rc, rc < 0 ? saved : 0);
    errno = saved;
    return rc;
}
static bool needs_mode(int flags) {
    if (flags & O_CREAT) return true;
#ifdef O_TMPFILE
    if ((flags & O_TMPFILE) == O_TMPFILE) return true;
#endif
    return false;
}
static int finish_open(const char *path, int fd) {
    int saved = errno;
    if (fd >= 0 && path && strcmp(path, "/dev/dri/card0") == 0) {
        if (trace_only()) {
            /* libdrm uses invalid magic zero as a non-mutating master check.
             * Record the raw result; unexpected errno is not interpreted. */
            unsigned int magic = 0;
            errno = 0;
            int rc = ioctl(fd, _IOW('d', 0x11, unsigned int), &magic);
            int error = rc < 0 ? errno : 0;
            LOG("composer primary open fd=%d auth_magic_zero_rc=%d errno=%d", fd, rc, error);
            errno = saved;
            return fd;
        }
        errno = 0;
        int rc = ioctl(fd, _IO('d', 0x1f)); /* DRM_IOCTL_DROP_MASTER */
        int error = rc < 0 ? errno : 0;
        LOG("primary open fd=%d drop_master_rc=%d errno=%d", fd, rc, error);
    }
    errno = saved;
    return fd;
}
#define DEFINE_OPEN(name) \
int name(const char *path, int flags, ...) { \
    mode_t mode = 0; \
    if (needs_mode(flags)) { va_list args; va_start(args, flags); mode = va_arg(args, int); va_end(args); } \
    int (*next)(const char *, int, ...) = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, #name); \
    if (!next) { errno = ENOSYS; return -1; } \
    return finish_open(path, next(path, flags, mode)); \
}
#define DEFINE_OPENAT(name) \
int name(int dirfd, const char *path, int flags, ...) { \
    mode_t mode = 0; \
    if (needs_mode(flags)) { va_list args; va_start(args, flags); mode = va_arg(args, int); va_end(args); } \
    int (*next)(int, const char *, int, ...) = (int (*)(int, const char *, int, ...))dlsym(RTLD_NEXT, #name); \
    if (!next) { errno = ENOSYS; return -1; } \
    return finish_open(path, next(dirfd, path, flags, mode)); \
}
/* Android's fortified calls bypass the public open symbols. Preserve the
 * libc fortify check by forwarding to the corresponding real entry point. */
int __open_2(const char *path, int flags) {
    int (*next)(const char *, int) = (int (*)(const char *, int))dlsym(RTLD_NEXT, "__open_2");
    if (!next) { errno = ENOSYS; return -1; }
    return finish_open(path, next(path, flags));
}
int __openat_2(int dirfd, const char *path, int flags) {
    int (*next)(int, const char *, int) = (int (*)(int, const char *, int))dlsym(RTLD_NEXT, "__openat_2");
    if (!next) { errno = ENOSYS; return -1; }
    return finish_open(path, next(dirfd, path, flags));
}
DEFINE_OPEN(open)
DEFINE_OPEN(open64)
DEFINE_OPENAT(openat)
DEFINE_OPENAT(openat64)

int drmSetMaster(int fd) {
    if (trace_only()) {
        int (*next)(int) = (int (*)(int))dlsym(RTLD_NEXT, "drmSetMaster");
        int rc;
        if (next) {
            rc = next(fd);
        } else {
            /* The vendor HAL may be local to a different linker namespace.
             * Fall back to the real ioctl, never a synthetic success. */
            do { rc = ioctl(fd, _IO('d', 0x1e), 0); }
            while (rc < 0 && (errno == EINTR || errno == EAGAIN));
        }
        int saved = errno;
        LOG("composer drmSetMaster fd=%d rc=%d errno=%d fallback=%d", fd, rc, rc < 0 ? saved : 0, next == NULL);
        errno = saved;
        return rc;
    }
    LOG("denied drmSetMaster fd=%d errno=%d", fd, EPERM);
    errno = EPERM;
    return -1;
}
int drmIsMaster(int fd) {
    int (*next)(int) = (int (*)(int))dlsym(RTLD_NEXT, "drmIsMaster");
    int rc, saved;
    if (next) {
        rc = next(fd);
        saved = errno;
    } else if (trace_only()) {
        unsigned int magic = 0;
        int status;
        do { status = ioctl(fd, _IOW('d', 0x11, unsigned int), &magic); }
        while (status < 0 && (errno == EINTR || errno == EAGAIN));
        saved = errno;
        /* Zero is not a valid magic. EINVAL proves master for this test;
         * EACCES and all unexpected failures are treated as not master. */
        rc = status == 0 || (status < 0 && saved == EINVAL);
    } else {
        errno = ENOSYS;
        return 0;
    }
    if (trace_only()) LOG("composer drmIsMaster fd=%d rc=%d errno=%d fallback=%d", fd, rc, saved, next == NULL);
    errno = saved;
    return rc;
}
__attribute__((constructor)) static void loaded(void) {
    LOG("diagnostic interposer loaded trace_only=%d", trace_only());
}
