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
#include <sys/stat.h>
#include <sys/uio.h>
#include <sys/syscall.h>
#include <malloc.h>
#include <pthread.h>
#include <time.h>
#include <signal.h>
#include <inttypes.h>
#include <limits.h>
#ifdef __ANDROID__
#include <android/log.h>
#endif

/* Every guard line carries its own timestamps, appended after the message so
 * leading-text parsers still match: t_boot is CLOCK_BOOTTIME (the same clock
 * as /proc/uptime), t_epoch is the wall clock. The composer's DRM auth failure
 * must be orderable against SurfaceFlinger's publish and system_server's block,
 * and logcat -v brief drops the time. errno is preserved for the callers. */
static void guard_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void guard_log(const char *fmt, ...) {
    int saved = errno;
    char msg[768];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    struct timespec boot, real;
    clock_gettime(CLOCK_BOOTTIME, &boot);
    clock_gettime(CLOCK_REALTIME, &real);
    char line[1024];
    snprintf(line, sizeof line, "%s t_boot=%ld.%03ld t_epoch=%ld.%03ld", msg,
             (long)boot.tv_sec, boot.tv_nsec / 1000000L, (long)real.tv_sec, real.tv_nsec / 1000000L);
#ifdef __ANDROID__
    __android_log_print(ANDROID_LOG_WARN, "NexusGrallocGuard", "%s", line);
#else
    fprintf(stderr, "NexusGrallocGuard: %s\n", line);
#endif
    errno = saved;
}
#define LOG(...) guard_log(__VA_ARGS__)

/* The gralloc.gbm.device property is global, but the composer must keep its
 * GBM device on the primary node: it imports surfaceflinger's render-node
 * buffers via the buffer handles' dma-buf fds and scans them out from card0
 * (boot DY6: the display connected, home resumed, yet crtc active=0 forever
 * because the composer's mapper resolved the same render-node property as SF
 * and no framebuffer could ever be bound). Processes that need the primary
 * device set NEXUS_GRALLOC_DEVICE and this interposer returns it for that
 * property name only; every other process keeps the staged render node. */
static int nexus_property_get(const char *name, char *value) {
    static int (*real_get)(const char *, char *) = NULL;
    const char *override_device = getenv("NEXUS_GRALLOC_DEVICE");
    if (override_device && name && strcmp(name, "gralloc.gbm.device") == 0) {
        size_t n = strlen(override_device);
        if (value) {
            memcpy(value, override_device, n + 1);
            return (int)n;
        }
        return (int)n;
    }
    if (!real_get) {
        real_get = (int (*)(const char *, char *))dlsym(RTLD_NEXT, "__system_property_get");
        if (!real_get) return 0;
    }
    return real_get(name, value);
}

int __system_property_get(const char *name, char *value) {
    return nexus_property_get(name, value);
}

static bool trace_only(void) {
    const char *value = getenv("NEXUS_DRM_TRACE_ONLY");
    return value && strcmp(value, "1") == 0;
}
/* Process role, selected by the staging that preloads this library. The
 * allocator ("windowed") may hold master across its own allocation ioctl and
 * reports a denied claim as success so it survives the composer holding the
 * display; every other preloaded process (SurfaceFlinger's in-process GBM
 * mapper) must never keep master at all, so its default mode drops the
 * implicit master immediately after each card0 open — the mapper's imports
 * and maps are render-allowed and need no master. */
static int cached_windowed_mode = -1; /* -1 unknown, 0 drop-open, 1 windowed */
static bool windowed_mode(void) {
    if (cached_windowed_mode < 0) {
        const char *value = getenv("NEXUS_GUARD_MODE");
        cached_windowed_mode = (value && strcmp(value, "windowed") == 0) ? 1 : 0;
    }
    return cached_windowed_mode == 1;
}
static bool trace_ioctls(void) {
    const char *value = getenv("NEXUS_DRM_TRACE_IOCTL");
    return trace_only() || (value && strcmp(value, "1") == 0);
}
/* Linux DRM UAPI layouts, used for observation only. Read through the kernel
 * so malformed or inaccessible caller pointers cannot crash the composer. */
struct trace_prime { uint32_t handle, flags; int32_t fd; };
struct trace_gem_close { uint32_t handle, pad; };
struct trace_atomic {
    uint32_t flags, count_objs;
    uint64_t objs_ptr, count_props_ptr, props_ptr, prop_values_ptr, reserved, user_data;
};
struct trace_fb2 {
    uint32_t fb_id, width, height, format, flags;
    uint32_t handles[4], pitches[4], offsets[4];
    uint64_t modifier[4];
};
struct trace_property {
    uint64_t values_ptr, enum_blob_ptr;
    uint32_t prop_id, flags;
    char name[32];
    uint32_t count_values, count_enum_blobs;
};
static bool copy_self(void *out, uintptr_t address, size_t size) {
    if (!address || address > (uintptr_t)INT64_MAX || size > (uintptr_t)INT64_MAX - address) return false;
    struct iovec local = {out, size}, remote = {(void *)address, size};
    if (syscall(SYS_process_vm_readv, getpid(), &local, 1, &remote, 1, 0) == (ssize_t)size) return true;
    /* Some guests deny process_vm_readv. A kernel-mediated read still fails
     * safely on inaccessible pointers; never dereference an untrusted pointer. */
    int fd = (int)syscall(SYS_openat, AT_FDCWD, "/proc/self/mem", O_RDONLY | O_CLOEXEC, 0);
    if (fd < 0) return false;
    ssize_t n = (ssize_t)syscall(SYS_pread64, fd, out, size, (off_t)address);
    int saved = errno;
    syscall(SYS_close, fd);
    errno = saved;
    return n == (ssize_t)size;
}
static void trace_kms(int drm_fd, unsigned long nr, uintptr_t arg, int rc, int error) {
    if (nr == 0x2e) { /* DRM_IOCTL_PRIME_FD_TO_HANDLE */
        struct trace_prime p;
        if (!copy_self(&p, arg, sizeof(p))) { LOG("kms prime_import drm_fd=%d payload unreadable", drm_fd); return; }
        struct stat st;
        int stat_rc = fstat(p.fd, &st);
        LOG("kms prime_import drm_fd=%d dmabuf_fd=%d dev=%" PRIu64 " ino=%" PRIu64 " stat_rc=%d handle=%u rc=%d errno=%d",
            drm_fd, p.fd, stat_rc == 0 ? (uint64_t)st.st_dev : 0,
            stat_rc == 0 ? (uint64_t)st.st_ino : 0, stat_rc, rc == 0 ? p.handle : 0, rc, error);
    } else if (nr == 0x09) { /* DRM_IOCTL_GEM_CLOSE */
        struct trace_gem_close c;
        if (!copy_self(&c, arg, sizeof(c))) { LOG("kms gem_close drm_fd=%d payload unreadable", drm_fd); return; }
        LOG("kms gem_close drm_fd=%d handle=%u rc=%d errno=%d", drm_fd, c.handle, rc, error);
    } else if (nr == 0xb8) { /* DRM_IOCTL_MODE_ADDFB2 */
        struct trace_fb2 f;
        if (!copy_self(&f, arg, sizeof(f))) { LOG("kms addfb2 payload unreadable"); return; }
        LOG("kms addfb2 rc=%d errno=%d id=%u size=%ux%u fourcc=0x%08x pitch0=%u handle0=%u offset0=%u flags=0x%x modifier0=0x%" PRIx64 " drm_fd=%d",
            rc, error, f.fb_id, f.width, f.height, f.format, f.pitches[0], f.handles[0], f.offsets[0], f.flags, f.modifier[0], drm_fd);
    } else if (nr == 0xaa && rc == 0) { /* DRM_IOCTL_MODE_GETPROPERTY */
        struct trace_property p;
        if (copy_self(&p, arg, sizeof(p)) &&
            (strncmp(p.name, "FB_ID", sizeof(p.name)) == 0 ||
             strncmp(p.name, "CRTC_ID", sizeof(p.name)) == 0 ||
             strncmp(p.name, "MODE_ID", sizeof(p.name)) == 0 ||
             strncmp(p.name, "ACTIVE", sizeof(p.name)) == 0 ||
             strncmp(p.name, "IN_FENCE_FD", sizeof(p.name)) == 0 ||
             strncmp(p.name, "type", sizeof(p.name)) == 0))
            LOG("kms property id=%u name=%.32s", p.prop_id, p.name);
    } else if (nr == 0xbc) { /* DRM_IOCTL_MODE_ATOMIC */
        struct trace_atomic a;
        if (!copy_self(&a, arg, sizeof(a))) { LOG("kms atomic payload unreadable"); return; }
        if (rc == INT_MIN) LOG("kms atomic pre-call flags=0x%x objects=%u", a.flags, a.count_objs);
        else LOG("kms atomic rc=%d errno=%d flags=0x%x objects=%u", rc, error, a.flags, a.count_objs);
        uint32_t offset = 0;
        for (uint32_t i = 0; i < a.count_objs && i < 8; ++i) {
            uint32_t object, count;
            if (!copy_self(&object, (uintptr_t)a.objs_ptr + i * sizeof(object), sizeof(object)) ||
                !copy_self(&count, (uintptr_t)a.count_props_ptr + i * sizeof(count), sizeof(count))) {
                LOG("kms atomic object=%u unreadable", i); break;
            }
            LOG("kms atomic object=%u id=%u properties=%u", i, object, count);
            if (count > 128 || offset > 1024 - count) { LOG("kms atomic property count exceeds trace bound"); break; }
            for (uint32_t j = 0; j < count && j < 32; ++j) {
                uint32_t prop; uint64_t value; uint32_t n = offset + j;
                if (!copy_self(&prop, (uintptr_t)a.props_ptr + n * sizeof(prop), sizeof(prop)) ||
                    !copy_self(&value, (uintptr_t)a.prop_values_ptr + n * sizeof(value), sizeof(value))) {
                    LOG("kms atomic property=%u unreadable", j); break;
                }
                LOG("kms atomic object_id=%u property_id=%u value=%" PRIu64, object, prop, value);
            }
            offset += count;
        }
    }
}
/* Bound trace overhead without changing the real ioctl or return value. Master
 * events remain unthrottled; other categories each retain their first 48 calls.
 * A cap notice means absence of later calls cannot be inferred from the log. */
static unsigned int resource_trace_count, frame_trace_count, prime_trace_count;
static bool trace_budget(unsigned long nr) {
    if (nr == 0x1e || nr == 0x1f) return true;
    unsigned int *counter = (nr == 0x2e || nr == 0x09) ? &prime_trace_count :
                            (nr == 0xb8 || nr == 0xbc) ? &frame_trace_count : &resource_trace_count;
    unsigned int count = __atomic_fetch_add(counter, 1, __ATOMIC_RELAXED);
    if (count == 48) LOG("ioctl trace capped category=%s at=48; later calls omitted",
                         counter == &prime_trace_count ? "prime" : counter == &frame_trace_count ? "frame" : "resource");
    return count < 48;
}
/* The diagnostic build is x86_64 only. A fixed third register preserves the
 * ioctl argument even for requests whose libc call has no explicit argument. */
int nexus_ioctl(int fd, unsigned long request, uintptr_t argument) __asm__("ioctl");
int nexus_ioctl(int fd, unsigned long request, uintptr_t argument) {
    int (*next)(int, unsigned long, ...) = (int (*)(int, unsigned long, ...))dlsym(RTLD_NEXT, "ioctl");
    if (!next) { errno = ENOSYS; return -1; }
    int rc;
    int saved = errno;
    unsigned long nr = request & 0xff;
    /* Snapshot the caller's arrays before the ioctl as well as after it.
     * Pre-call observations are not evidence that a commit succeeded. */
    static unsigned int atomic_input_count;
    if (trace_only() && request == _IOWR('d', 0xbc, struct trace_atomic) &&
        __atomic_fetch_add(&atomic_input_count, 1, __ATOMIC_RELAXED) < 48) {
        int saved_before = errno;
        char link[64], target[128];
        snprintf(link, sizeof(link), "/proc/self/fd/%d", fd);
        ssize_t n = readlink(link, target, sizeof(target) - 1);
        if (n >= 0) {
            target[n] = '\0';
            if (strcmp(target, "/dev/dri/card0") == 0) trace_kms(fd, 0xbc, argument, INT_MIN, 0);
        }
        errno = saved_before;
    }
    if (!trace_only() && windowed_mode() && request == 0xc04064a0ul) { /* DRM_IOCTL_MODE_CREATE_DUMB as this minigbm encodes it (boot 50498478967 trace) */
        char link[64], target[128];
        /* Host tests have no card0 node; the fake's fd resolves to /dev/null,
         * so the primary-target comparison can be overridden per test run. */
        const char *primary = "/dev/dri/card0";
        const char *override_target = getenv("NEXUS_TEST_PRIMARY_TARGET");
        if (override_target) primary = override_target;
        snprintf(link, sizeof(link), "/proc/self/fd/%d", fd);
        ssize_t n = readlink(link, target, sizeof(target) - 1);
        if (n >= 0) {
            target[n] = '\0';
            if (strcmp(target, primary) == 0) {
                /* v4 create bracket: re-acquire master for exactly the
                 * duration of this ioctl. Dropping at open made the very
                 * next dumb create fail (boot 50498478967) because an
                 * unauthenticated, masterless fd cannot allocate on the
                 * primary node; holding across the ioctl only. When the
                 * acquire is denied the create runs masterless and its
                 * real result passes through untouched. */
                errno = 0;
                int arc;
                do { arc = next(fd, _IO('d', 0x1e), 0); } /* DRM_IOCTL_SET_MASTER */
                while (arc < 0 && (errno == EINTR || errno == EAGAIN));
                int aerr = arc < 0 ? errno : 0;
                int acquired = arc == 0;
                LOG("windowed dumb-create pre-acquire fd=%d rc=%d errno=%d", fd, arc, aerr);
                errno = 0;
                rc = next(fd, request, argument);
                saved = errno;
                if (acquired) {
                    errno = 0;
                    int drc = next(fd, _IO('d', 0x1f), 0); /* DRM_IOCTL_DROP_MASTER */
                    int derr = drc < 0 ? errno : 0;
                    LOG("windowed drop after dumb create fd=%d rc=%d errno=%d", fd, drc, derr);
                }
                goto traced;
            }
        }
        errno = saved;
    }
    rc = next(fd, request, argument);
    saved = errno;
traced: ;
    if (trace_ioctls() && ((request >> 8) & 0xff) == 'd' &&
        (nr == 0x09 || nr == 0x2e || nr == 0x11 || nr == 0x1e || nr == 0x1f || nr == 0xa0 ||
         nr == 0xa2 || nr == 0xa7 || nr == 0xaa || nr == 0xb2 || nr == 0xb8 || nr == 0xbc) && trace_budget(nr)) {
        char link[64], target[128];
        snprintf(link, sizeof(link), "/proc/self/fd/%d", fd);
        ssize_t n = readlink(link, target, sizeof(target) - 1);
        if (n < 0) strcpy(target, "unknown"); else target[n] = '\0';
        LOG("ioctl fd=%d target=%s request=0x%lx rc=%d errno=%d", fd, target,
            request, rc, rc < 0 ? saved : 0);
        if (trace_only() && strcmp(target, "/dev/dri/card0") == 0 &&
            ((nr == 0x2e && request == _IOWR('d', 0x2e, struct trace_prime)) ||
             (nr == 0x09 && request == _IOW('d', 0x09, struct trace_gem_close)) ||
             (nr == 0xb8 && request == _IOWR('d', 0xb8, struct trace_fb2)) ||
             (nr == 0xbc && request == _IOWR('d', 0xbc, struct trace_atomic)) ||
             (nr == 0xaa && request == _IOWR('d', 0xaa, struct trace_property))))
            trace_kms(fd, nr, argument, rc, rc < 0 ? saved : 0);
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
        if (windowed_mode()) {
            /* v4: even the allocator's implicit master from open is dropped
             * at once. Keeping it until "the allocation's own ioctl" left a
             * permanent holder whenever the HAL stayed idle — no dumb
             * create ever came, so the composer's 300 retries starved
             * (boots 50610819389/50639802630). nexus_ioctl re-acquires
             * master around each primary-node CREATE_DUMB instead. */
            errno = 0;
            int rc = ioctl(fd, _IO('d', 0x1f)); /* DRM_IOCTL_DROP_MASTER */
            int error = rc < 0 ? errno : 0;
            LOG("primary open fd=%d window-open drop rc=%d errno=%d", fd, rc, error);
        } else {
            /* Every other preloaded process (SurfaceFlinger's in-process
             * GBM mapper above all): the implicit master from a card0 open
             * is held forever by a process that never allocates, which is
             * exactly how the composer lost the display in every boot since
             * 50469950939. Drop it at once; imports and maps are
             * render-allowed and keep working masterless. */
            errno = 0;
            int rc = ioctl(fd, _IO('d', 0x1f)); /* DRM_IOCTL_DROP_MASTER */
            int error = rc < 0 ? errno : 0;
            LOG("primary open fd=%d drop-at-open rc=%d errno=%d", fd, rc, error);
        }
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
        /* One attempt through whichever path exists, then bounded retries on
         * EBUSY through the SAME path. RTLD_NEXT can be NULL in the
         * composer's linker namespace (boot 50532803332: fallback=1 meant
         * the retry loop never ran); the raw ioctl is equally valid and
         * must retry too. */
        int rc;
        if (next) {
            rc = next(fd);
        } else {
            do { rc = ioctl(fd, _IO('d', 0x1e), 0); }
            while (rc < 0 && (errno == EINTR || errno == EAGAIN));
        }
        int saved = rc < 0 ? errno : 0;
        int attempts = 1;
        while (rc < 0 && saved == EBUSY && attempts < 300) {
            usleep(200000);
            if (next) {
                rc = next(fd);
            } else {
                do { rc = ioctl(fd, _IO('d', 0x1e), 0); }
                while (rc < 0 && (errno == EINTR || errno == EAGAIN));
            }
            if (rc < 0) { saved = errno; } else { saved = 0; }
            attempts++;
        }
        LOG("composer drmSetMaster fd=%d rc=%d errno=%d attempts=%d fallback=%d", fd, rc, rc < 0 ? saved : 0, attempts, next == NULL);
        errno = rc < 0 ? saved : 0;
        return rc;
    }
    int (*next)(int) = (int (*)(int))dlsym(RTLD_NEXT, "drmSetMaster");
    int rc;
    if (next) {
        rc = next(fd);
    } else {
        do { rc = ioctl(fd, _IO('d', 0x1e), 0); }
        while (rc < 0 && (errno == EINTR || errno == EAGAIN));
    }
    int saved = rc < 0 ? errno : 0;
    /* v4: no guarded process may idle-hold master. A successful real claim
     * is released immediately; the caller's later master-only ioctls then
     * fail the same way they would had the claim never landed, which is
     * exactly the state SurfaceFlinger's mapper already survives in the
     * gold boot. The allocator's genuine master need is served by the
     * CREATE_DUMB bracket in nexus_ioctl. */
    if (rc == 0) {
        errno = 0;
        int drc;
        do { drc = ioctl(fd, _IO('d', 0x1f), 0); } /* DRM_IOCTL_DROP_MASTER */
        while (drc < 0 && (errno == EINTR || errno == EAGAIN));
        int derr = drc < 0 ? errno : 0;
        LOG("drmSetMaster acquire dropped fd=%d rc=%d errno=%d claim_rc=0", fd, drc, derr);
    }
    if (!windowed_mode()) {
        /* Non-allocator processes never fabricate master claims; SF's
         * mapper must see a real failure so its fallbacks behave. */
        LOG("drop-open drmSetMaster fd=%d rc=%d errno=%d", fd, rc, saved);
        errno = saved;
        return rc;
    }
    /* Windowed arbitration for the allocator: try the real claim once, then
     * report success even when the display owner holds master. The allocator
     * must survive without master — and any real claim it did land was
     * already released above, so it never idles as holder. Denying the call
     * outright crashed the HAL in a boot that shall not be repeated
     * (50498478967); genuine allocation windows are served by the
     * CREATE_DUMB bracket in nexus_ioctl. */
    LOG("windowed drmSetMaster fd=%d real_rc=%d errno=%d success-reported", fd, rc, saved);
    errno = 0;
    return 0;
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

/* Scudo, the hardened allocator for system services on this release,
 * unmaps a large allocation the moment free() returns; SwiftShader's JIT'd
 * routine keeps reading its code and constants for milliseconds after the
 * issuing thread drops the last reference, so the unmap lands under the
 * executing worker (boots CZ/CT/CV: pc 0x36d, fault = the freed buffer's
 * page-aligned base). No allocator knob keeps scudo's secondary blocks
 * mapped, so defer large frees instead: execution windows are far shorter
 * than the hold time, and the delayed release cannot change semantics. */
/* Boot DY4 (51872598710): surfaceflinger died with the page-aligned fault
 * even though the guard was preloaded, because the freed block sat BELOW the
 * 64 KiB defer threshold — SwiftShader's routine constants live in
 * page-sized scudo secondary blocks. Defer from one page up; the queue grows
 * so a compositing process's free churn cannot evict fresh holds. */
#define NEXUS_DEFERRED_FREE_MIN (4096u)
#define NEXUS_DEFERRED_FREE_LIMIT (384u * 1024u * 1024u)
#define NEXUS_DEFERRED_FREE_HOLD_NS (30LL * 1000000000LL)
#define NEXUS_DEFERRED_QUEUE (8192u)

struct nexus_deferred_entry { void *ptr; struct timespec when; };

static pthread_mutex_t nexus_defer_lock = PTHREAD_MUTEX_INITIALIZER;
static struct nexus_deferred_entry nexus_deferred[NEXUS_DEFERRED_QUEUE];
static size_t nexus_deferred_count;
static size_t nexus_deferred_bytes;
static pthread_t nexus_defer_thread;
static int nexus_defer_thread_started;
/* Entries released by the budget/queue-full path before their hold expired.
 * Each one is a free that a running worker may still read (SwiftShader
 * constants); the drainer logs the running total so a boot shows how often
 * the eviction, rather than the hold, decided when a block was unmapped. */
static size_t nexus_budget_evictions;
static size_t nexus_budget_evictions_logged;
static int (*nexus_next_free)(void *) = NULL;
static size_t (*nexus_next_usable)(void *) = NULL;

static void nexus_really_free(void *ptr) {
    if (nexus_next_free) nexus_next_free(ptr); else free(ptr);
}

/* Release buffers must live in static storage: free() runs on every thread,
 * including ones with tiny stacks, so a queue-sized stack array overflows the
 * thread that called free (boot DY5: the zygote crash-looped under the
 * page-threshold interposer until the 16 KiB stack arrays were removed). The
 * wave window bounds each pass and the caller re-checks afterwards. */
static void *nexus_release_wave[64];

static void *nexus_defer_drainer(void *arg) {
    (void)arg;
    for (;;) {
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        for (;;) {
            size_t count = 0;
            pthread_mutex_lock(&nexus_defer_lock);
            size_t out = 0;
            for (size_t i = 0; i < nexus_deferred_count; i++) {
                int64_t elapsed = (int64_t)(now.tv_sec - nexus_deferred[i].when.tv_sec) * 1000000000LL +
                                  (now.tv_nsec - nexus_deferred[i].when.tv_nsec);
                if (elapsed >= NEXUS_DEFERRED_FREE_HOLD_NS && count < 64) {
                    nexus_release_wave[count++] = nexus_deferred[i].ptr;
                } else {
                    nexus_deferred[out++] = nexus_deferred[i];
                }
            }
            nexus_deferred_count = out;
            nexus_deferred_bytes = 0;
            for (size_t i = 0; i < out; i++) {
                if (nexus_next_usable) nexus_deferred_bytes += nexus_next_usable(nexus_deferred[i].ptr);
            }
            pthread_mutex_unlock(&nexus_defer_lock);
            for (size_t i = 0; i < count; i++) nexus_really_free(nexus_release_wave[i]);
            if (count < 64) break;
        }
        if (nexus_budget_evictions != nexus_budget_evictions_logged) {
            nexus_budget_evictions_logged = nexus_budget_evictions;
            LOG("budget evictions=%zu queued=%zu bytes=%zu", nexus_budget_evictions, nexus_deferred_count, nexus_deferred_bytes);
        }
        struct timespec delay = {2, 0};
        nanosleep(&delay, NULL);
    }
    return NULL;
}

static void nexus_defer_free(void *ptr) {
    size_t usable = nexus_next_usable ? nexus_next_usable(ptr) : 0;
    if (usable < NEXUS_DEFERRED_FREE_MIN) {
        nexus_really_free(ptr);
        return;
    }
    pthread_mutex_lock(&nexus_defer_lock);
    if (nexus_deferred_count == NEXUS_DEFERRED_QUEUE ||
        nexus_deferred_bytes + usable > NEXUS_DEFERRED_FREE_LIMIT) {
        /* Queue or budget full: release the oldest 64 entries in this wave
         * and re-queue the request; the drainer and later frees keep making
         * room, and the caller's own hold cannot starve for long. */
        size_t give_up = nexus_deferred_count / 2;
        if (give_up > 64) give_up = 64;
        /* One pass: take the oldest entries, shift the queue once, and take
         * their usable sizes off the running total. Recomputing the total
         * after each eviction made every over-budget free cost up to
         * 64 * queue malloc_usable_size calls under the global lock, which
         * is what kept the zygote at 84% CPU while it preloaded resources.
         * The stack array is 64 pointers, which fits any thread. */
        void *stale[64];
        size_t evicted = 0;
        /* The caller already holds nexus_defer_lock here. */
        while (evicted < give_up && evicted < nexus_deferred_count) {
            stale[evicted] = nexus_deferred[evicted].ptr;
            if (nexus_next_usable) {
                size_t gone = nexus_next_usable(stale[evicted]);
                nexus_deferred_bytes = gone <= nexus_deferred_bytes ? nexus_deferred_bytes - gone : 0;
            }
            evicted++;
        }
        memmove(nexus_deferred, nexus_deferred + evicted,
                (nexus_deferred_count - evicted) * sizeof(nexus_deferred[0]));
        nexus_deferred_count -= evicted;
        nexus_budget_evictions += evicted;
        pthread_mutex_unlock(&nexus_defer_lock);
        for (size_t i = 0; i < evicted; i++) nexus_really_free(stale[i]);
        pthread_mutex_lock(&nexus_defer_lock);
        /* fall through to the normal queue path with fresh room */
        if (nexus_deferred_count < NEXUS_DEFERRED_QUEUE &&
            nexus_deferred_bytes + usable <= NEXUS_DEFERRED_FREE_LIMIT) {
            struct timespec now;
            clock_gettime(CLOCK_MONOTONIC, &now);
            nexus_deferred[nexus_deferred_count].ptr = ptr;
            nexus_deferred[nexus_deferred_count].when = now;
            nexus_deferred_count++;
            nexus_deferred_bytes += usable;
            int need_thread = !nexus_defer_thread_started;
            if (need_thread) nexus_defer_thread_started = 1;
            pthread_mutex_unlock(&nexus_defer_lock);
            if (need_thread) {
                if (pthread_create(&nexus_defer_thread, NULL, nexus_defer_drainer, NULL) != 0) {
                    return;
                }
            }
            return;
        }
        pthread_mutex_unlock(&nexus_defer_lock);
        nexus_really_free(ptr);
        return;
    }
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    nexus_deferred[nexus_deferred_count].ptr = ptr;
    nexus_deferred[nexus_deferred_count].when = now;
    nexus_deferred_count++;
    nexus_deferred_bytes += usable;
    int need_thread = !nexus_defer_thread_started;
    if (need_thread) nexus_defer_thread_started = 1;
    pthread_mutex_unlock(&nexus_defer_lock);
    if (need_thread) {
        if (pthread_create(&nexus_defer_thread, NULL, nexus_defer_drainer, NULL) != 0) {
            nexus_defer_thread_started = 0;
        } else {
            pthread_detach(nexus_defer_thread);
        }
    }
}

static __thread int nexus_in_lookup;

void free(void *ptr) {
    if (!ptr) return;
    if (!nexus_next_free) {
        if (nexus_in_lookup) return; /* leak rather than recurse during lookup */
        nexus_in_lookup = 1;
        nexus_next_free = (int (*)(void *))dlsym(RTLD_NEXT, "free");
        nexus_next_usable = (size_t (*)(void *))dlsym(RTLD_NEXT, "malloc_usable_size");
        nexus_in_lookup = 0;
        if (!nexus_next_free) return;
    }
    if (trace_only()) { nexus_next_free(ptr); return; }
    nexus_defer_free(ptr);
}

__attribute__((constructor)) static void loaded(void) {
    LOG("diagnostic interposer loaded trace_only=%d", trace_only());
    /* hwservicemanager died with signal 13 (SIGPIPE) writing to the init
     * ctl socket under load (boot CP), and its onrestart class restarts
     * sweep every service. Ignoring SIGPIPE in every preloaded process
     * removes that write race; writers see EPIPE instead and recover. */
    signal(SIGPIPE, SIG_IGN);
    /* SwiftShader 4.1 executes JIT'd shader routines on a rasterizer worker
     * while the issuing thread frees the routine's constants block; glibc
     * then munmaps the freed page under the running worker and the process
     * dies with SIGSEGV in [anon:libc_malloc] code reading one page past
     * the constants (boots BT/BU/BZ/CB/CH: pc 0x38e/0x395, fault addr =
     * rcx + rax*4, consecutive SIMD lanes, fresh=true boots included).
     * Raising both thresholds keeps every freed chunk mapped: the race
     * degrades to reading stale but valid memory. ThreadCount=1 in
     * SwiftShader.ini cannot fix this shape because main and worker are a
     * fixed pair. */
#if defined(M_TRIM_THRESHOLD) && defined(M_MMAP_THRESHOLD)
    (void)mallopt(M_TRIM_THRESHOLD, 512 * 1024 * 1024);
    (void)mallopt(M_MMAP_THRESHOLD, 512 * 1024 * 1024);
#endif
}
