/* Disposable persistent DRM-mapping shim for SurfaceFlinger.
 *
 * Evidence basis (docs/phase3/boot-mapping-control-investigation.md): in
 * traced boots, SurfaceFlinger threads faulted at addresses that had been
 * mmap'd MAP_SHARED from /dev/dri/card0 and successfully munmap'd tens of
 * milliseconds earlier, with the faulting PC inside SwiftShader's
 * JIT-compiled rasterizer code. Something in the process keeps CPU pointers
 * into gralloc/GBM buffer mappings beyond their gbm_bo_unmap lifetime.
 *
 * This shim keeps every /dev/dri mapping of the process alive: repeated
 * mmap calls for the same (offset, length) key return the same cached
 * virtual address instead of a fresh mapping, and munmap of a tracked
 * range is recorded and skipped so the address space stays valid. GEM
 * objects destroyed while still mapped are pinned by the kernel VMA
 * reference, so the memory stays readable; a reused offset could alias a
 * destroyed buffer, which is why this stays a disposable experiment.
 *
 * This changes scheduling and memory behavior; it is a fix candidate for
 * disposable verification, not a certification.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>
#ifdef __ANDROID__
#include <android/log.h>
#define LOG(...) __android_log_print(ANDROID_LOG_WARN, "NexusMapCache", __VA_ARGS__)
#else
#define LOG(...) do { fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while (0)
#endif
#include <fcntl.h>
#include <string.h>
#include <time.h>

/* Direct evidence file, independent of logd and of the bounded logcat
 * collector: if this file exists after a boot, the constructor ran; if it
 * does not, the linker never executed this library. Writes that cannot be
 * established (no /data yet, denied, full) are silently skipped. */
#define DIRECT_LOG_DEFAULT "/data/anr/nexus-mapcache-shim.log"

static char direct_path[128] = DIRECT_LOG_DEFAULT;

static void direct_log(const char *fmt, ...) {
    char message[256];
    va_list args;
    va_start(args, fmt);
    vsnprintf(message, sizeof(message), fmt, args);
    va_end(args);
    int fd = open(direct_path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
    if (fd >= 0) {
        ssize_t ignored = write(fd, message, strlen(message));
        (void)ignored;
        close(fd);
    }
    /* The SurfaceFlinger service carries the 'log' group on staged images, so
     * /dev/kmsg mirrors the same line onto the serial console. */
    int kmsg = open("/dev/kmsg", O_WRONLY | O_APPEND | O_CLOEXEC);
    if (kmsg >= 0) {
        char kmsg_line[300];
        int n = snprintf(kmsg_line, sizeof(kmsg_line), "<6>NEXUS_MAPCACHE %s", message);
        ssize_t ignored = write(kmsg, kmsg_line, (size_t)n);
        (void)ignored;
        close(kmsg);
    }
    /* The staged service carries 'console': stderr reaches the serial log,
     * which makes shim lifecycle evidence observable without any daemon. */
    ssize_t serial_ignored = write(2, message, strlen(message));
    (void)serial_ignored;
}

#define MAX_ENTRIES 512
#define FIRST_LOG 32
#define PERIOD_LOG 64

typedef struct {
    uintptr_t vaddr;
    size_t length;
    off_t offset;
    int prot;
    int flags;
} entry_t;

static entry_t table[MAX_ENTRIES];
static int entry_count;
static unsigned long kept_unmaps, dedup_maps, fresh_maps, real_unmaps, untracked_unmaps;
static int log_events;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static char dri_prefix[96] = "/dev/dri/";

static __thread int in_hook;

/* Tests can redirect the device prefix; guests never set this. */
static int constructor_ran;
static int late_proof_written;

/* debuggerd never produced a tombstone in this image, so the shim installs
 * its own bounded fatal-signal recorder: the fault address, faulting PC and
 * /proc/self/maps land in a direct evidence file, then the default handler
 * is restored and the signal re-raised so init still observes the crash. */
#include <signal.h>
#include <unistd.h>

static void crash_recorder(int number, siginfo_t *info, void *context);

/* debuggerd_init overrides any handler installed by this constructor after
 * main starts, and the mmap hooks never fire for vendor-namespace libraries
 * (linkerconfig namespaces), so a detached thread re-arms the recorder every
 * second for a bounded time and replays the constructor proof once /data is
 * reachable. */
static void rearm_crash_recorder(void);

static void *recorder_keeper(void *argument) {
    (void)argument;
    for (int second = 0; second < 900; second++) {
        rearm_crash_recorder();
        if (second % 5 == 0 && !late_proof_written) {
            char line[192];
            int n = snprintf(line, sizeof(line), "constructor-ran-late pid=%ld prefix=%s\n",
                             (long)getpid(), dri_prefix);
            int fd = open(direct_path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
            if (fd >= 0) {
                ssize_t ignored = write(fd, line, (size_t)n);
                (void)ignored;
                close(fd);
                late_proof_written = 1;
            }
            int kmsg = open("/dev/kmsg", O_WRONLY | O_APPEND | O_CLOEXEC);
            if (kmsg >= 0) {
                char kmsg_line[240];
                int m = snprintf(kmsg_line, sizeof(kmsg_line), "<6>NEXUS_MAPCACHE %s", line);
                ssize_t ignored = write(kmsg, kmsg_line, (size_t)m);
                (void)ignored;
                close(kmsg);
            }
            ssize_t serial_ignored = write(2, line, (size_t)n);
            (void)serial_ignored;
            late_proof_written = 1;
        }
        struct timespec pause = {1, 0};
        nanosleep(&pause, NULL);
    }
    return NULL;
}

static void rearm_crash_recorder(void) {
    /* The observed crash is a stack-exhaustion fault; without SA_ONSTACK the
     * recorder itself would fault on the exhausted stack and never write. */
    static char alternate_stack[128 * 1024];
    stack_t ss;
    memset(&ss, 0, sizeof(ss));
    ss.ss_sp = alternate_stack;
    ss.ss_size = sizeof(alternate_stack);
    ss.ss_flags = 0;
    sigaltstack(&ss, NULL);
    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_sigaction = crash_recorder;
    action.sa_flags = SA_SIGINFO | SA_RESETHAND | SA_NODEFER | SA_ONSTACK;
    sigaction(SIGSEGV, &action, NULL);
    sigaction(SIGBUS, &action, NULL);
    sigaction(SIGFPE, &action, NULL);
}

static void crash_recorder(int number, siginfo_t *info, void *context) {
    char header[224];
    int n = snprintf(header, sizeof(header),
                     "<6>NEXUS_SF_CRASH number=%d code=%d fault-addr=%p pid=%ld constructor-ran=%d\n",
                     number, info ? info->si_code : 0, info ? info->si_addr : NULL,
                     (long)getpid(), constructor_ran);
    ucontext_t *uc = (ucontext_t *)context;
    char pc[128];
    int m = snprintf(pc, sizeof(pc), "<6>NEXUS_SF_CRASH faulting-rip=%p\n",
                     uc ? (void *)uc->uc_mcontext.gregs[REG_RIP] : NULL);
    /* /dev/kmsg reaches the serial console even when /data is unusable. */
    int kmsg = open("/dev/kmsg", O_WRONLY | O_APPEND | O_CLOEXEC);
    if (kmsg >= 0) {
        ssize_t ignored = write(kmsg, header, (size_t)n);
        (void)ignored;
        ignored = write(kmsg, pc, (size_t)m);
        (void)ignored;
        close(kmsg);
    }
    int fd = open("/data/nexus-sf-crash.log", O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
    if (fd >= 0) {
        ssize_t ignored = write(fd, header, (size_t)n);
        (void)ignored;
        char buffer[4096];
        ssize_t got;
        int maps = open("/proc/self/maps", O_RDONLY | O_CLOEXEC);
        if (maps >= 0) {
            while ((got = read(maps, buffer, sizeof(buffer))) > 0) {
                ignored = write(fd, buffer, (size_t)got);
                (void)ignored;
            }
            close(maps);
        }
        ignored = write(fd, pc, (size_t)m);
        (void)ignored;
        close(fd);
    }
    signal(number, SIG_DFL);
}

__attribute__((constructor)) static void mapcache_loaded(void) {
    const char *fake = getenv("NEXUS_MAPCACHE_FAKE_DRI");
    if (fake && *fake) {
        strncpy(dri_prefix, fake, sizeof(dri_prefix) - 1);
        dri_prefix[sizeof(dri_prefix) - 1] = '\0';
    }
    const char *direct = getenv("NEXUS_MAPCACHE_DIRECT_LOG");
    if (direct && *direct) strncpy(direct_path, direct, sizeof(direct_path) - 1);
    constructor_ran = 1;
    /* First thing: the process maps, so the stack extent and whatever sits
     * below it are visible even if later constructor steps fault. */
    {
        int kmsg = open("/dev/kmsg", O_WRONLY | O_APPEND | O_CLOEXEC);
        if (kmsg >= 0) {
            const char marker[] = "<6>NEXUS_MAPCACHE constructor entered pid=";
            ssize_t ignored = write(kmsg, marker, sizeof(marker) - 1);
            (void)ignored;
            char pidline[32];
            int n = snprintf(pidline, sizeof(pidline), "%ld\n", (long)getpid());
            ignored = write(kmsg, pidline, (size_t)n);
            (void)ignored;
            char buffer[512];
            ssize_t got;
            int maps = open("/proc/self/maps", O_RDONLY | O_CLOEXEC);
            if (maps >= 0) {
                int lines_written = 0;
                while (lines_written < 40 && (got = read(maps, buffer, sizeof(buffer) - 1)) > 0) {
                    buffer[got] = '\0';
                    char *cursor = buffer;
                    while (cursor && *cursor && lines_written < 40) {
                        char *newline = strchr(cursor, '\n');
                        if (newline) *newline = '\0';
                        char entry[320];
                        int m = snprintf(entry, sizeof(entry), "<6>NEXUS_MAPCACHE MAP %s\n", cursor);
                        ignored = write(kmsg, entry, (size_t)m);
                        (void)ignored;
                        lines_written++;
                        cursor = newline ? newline + 1 : NULL;
                    }
                }
                close(maps);
            }
            close(kmsg);
        }
    }
    rearm_crash_recorder();
    pthread_t keeper;
    if (pthread_create(&keeper, NULL, recorder_keeper, NULL) == 0)
        pthread_detach(keeper);
    LOG("persistent drm map cache loaded pid=%ld prefix=%s cap=%d", (long)getpid(), dri_prefix, MAX_ENTRIES);
    /* /data and logd may not exist yet when SurfaceFlinger links; the first
     * hook event replays the constructor proof once storage is reachable. */
    direct_log("loaded pid=%ld prefix=%s cap=%d\n", (long)getpid(), dri_prefix, MAX_ENTRIES);
}

static void bounded_log(const char *fmt, ...) {
    int n = __atomic_add_fetch(&log_events, 1, __ATOMIC_RELAXED);
    if (n == 1 && constructor_ran)
        direct_log("constructor-ran-late pid=%ld prefix=%s\n", (long)getpid(), dri_prefix);
    if (n > FIRST_LOG && n % PERIOD_LOG != 0) return;
    va_list args;
    va_start(args, fmt);
    char message[256];
    vsnprintf(message, sizeof(message), fmt, args);
    va_end(args);
    LOG("%s", message);
    direct_log("%s\n", message);
}

static int is_dri_fd(int fd) {
    if (fd < 0) return 0;
    char path[64], target[192];
    snprintf(path, sizeof(path), "/proc/self/fd/%d", fd);
    ssize_t n = readlink(path, target, sizeof(target) - 1);
    if (n <= 0) return 0;
    target[n] = '\0';
    return strncmp(target, dri_prefix, strlen(dri_prefix)) == 0;
}

/* A kernel-side replacement or move of tracked pages invalidates the entry. */
static void untrack_overlapping_locked(uintptr_t start, uintptr_t stop) {
    for (int i = 0; i < entry_count;) {
        entry_t *e = &table[i];
        uintptr_t begin = e->vaddr, end = e->vaddr + e->length;
        if (start < end && stop > begin) {
            off_t offset = e->offset;
            size_t length = e->length;
            *e = table[--entry_count];
            __atomic_add_fetch(&untracked_unmaps, 1, __ATOMIC_RELAXED);
            bounded_log("untrack offset=0x%lx len=%zu va=0x%lx entries=%d",
                        (unsigned long)offset, length, (unsigned long)begin, entry_count);
            continue; /* re-check slot i: it now holds a moved entry */
        }
        i++;
    }
}

void *mmap(void *address, size_t length, int prot, int flags, int fd, off_t offset) {
    int tracked = 0;
    rearm_crash_recorder();
    if (!in_hook) {
        in_hook = 1;
        if ((flags & MAP_FIXED) && length) {
            pthread_mutex_lock(&lock);
            untrack_overlapping_locked((uintptr_t)address, (uintptr_t)address + length);
            pthread_mutex_unlock(&lock);
        }
        if (!(flags & MAP_FIXED) && is_dri_fd(fd)) {
            tracked = 1;
            pthread_mutex_lock(&lock);
            for (int i = 0; i < entry_count; i++) {
                entry_t *e = &table[i];
                if (e->offset == offset && e->length == length && (e->prot & prot) == prot &&
                    (e->flags & MAP_PRIVATE) == (flags & MAP_PRIVATE)) {
                    __atomic_add_fetch(&dedup_maps, 1, __ATOMIC_RELAXED);
                    bounded_log("dedup offset=0x%lx len=%zu prot=%d va=0x%lx total=%lu",
                                (unsigned long)offset, length, prot, (unsigned long)e->vaddr, dedup_maps);
                    pthread_mutex_unlock(&lock);
                    in_hook = 0;
                    return (void *)e->vaddr;
                }
            }
            pthread_mutex_unlock(&lock);
        }
        in_hook = 0;
    }
    long result = syscall(SYS_mmap, address, length, prot, flags, fd, offset);
    if (tracked && result != -1) {
        in_hook = 1;
        pthread_mutex_lock(&lock);
        if (entry_count < MAX_ENTRIES) {
            entry_t *e = &table[entry_count++];
            e->vaddr = (uintptr_t)result;
            e->length = length;
            e->offset = offset;
            e->prot = prot;
            e->flags = flags;
            __atomic_add_fetch(&fresh_maps, 1, __ATOMIC_RELAXED);
            bounded_log("track offset=0x%lx len=%zu prot=%d va=0x%lx entries=%d",
                        (unsigned long)offset, length, prot, (unsigned long)result, entry_count);
        } else {
            bounded_log("table full, passthrough va=0x%lx len=%zu", (unsigned long)result, length);
        }
        pthread_mutex_unlock(&lock);
        in_hook = 0;
    }
    return (void *)result;
}

void *mmap64(void *address, size_t length, int prot, int flags, int fd, off_t offset) {
    return mmap(address, length, prot, flags, fd, offset);
}

int munmap(void *address, size_t length) {
    rearm_crash_recorder();
    if (!in_hook && length) {
        in_hook = 1;
        pthread_mutex_lock(&lock);
        for (int i = 0; i < entry_count; i++) {
            entry_t *e = &table[i];
            uintptr_t begin = e->vaddr, end = e->vaddr + e->length;
            uintptr_t start = (uintptr_t)address, stop = start + length;
            if (start >= begin && stop <= end && stop > start) {
                __atomic_add_fetch(&kept_unmaps, 1, __ATOMIC_RELAXED);
                bounded_log("keep offset=0x%lx va=0x%lx len=%zu entries=%d total=%lu",
                            (unsigned long)e->offset, (unsigned long)begin, length, entry_count, kept_unmaps);
                pthread_mutex_unlock(&lock);
                in_hook = 0;
                return 0;
            }
        }
        untrack_overlapping_locked((uintptr_t)address, (uintptr_t)address + length);
        pthread_mutex_unlock(&lock);
        in_hook = 0;
    }
    __atomic_add_fetch(&real_unmaps, 1, __ATOMIC_RELAXED);
    return (int)syscall(SYS_munmap, address, length);
}

void *mremap(void *old_address, size_t old_size, size_t new_size, int flags, ...) {
    void *moved_to = NULL;
    int tracked = 0;
    off_t moved_offset = 0;
    if (!in_hook) {
        in_hook = 1;
        pthread_mutex_lock(&lock);
        for (int i = 0; i < entry_count; i++) {
            entry_t *e = &table[i];
            uintptr_t begin = e->vaddr, end = e->vaddr + e->length;
            uintptr_t start = (uintptr_t)old_address, stop = start + old_size;
            if (start >= begin && stop <= end && stop > start) {
                tracked = 1;
                moved_offset = e->offset;
            }
        }
        pthread_mutex_unlock(&lock);
        in_hook = 0;
    }
    long result;
    if (flags & MREMAP_FIXED) {
        va_list args;
        va_start(args, flags);
        moved_to = va_arg(args, void *);
        va_end(args);
        result = syscall(SYS_mremap, old_address, old_size, new_size, flags, moved_to);
    } else {
        result = syscall(SYS_mremap, old_address, old_size, new_size, flags);
    }
    if (tracked && !in_hook && result != -1) {
        in_hook = 1;
        pthread_mutex_lock(&lock);
        for (int i = 0; i < entry_count; i++) {
            entry_t *e = &table[i];
            if ((uintptr_t)old_address >= e->vaddr &&
                (uintptr_t)old_address + old_size <= e->vaddr + e->length) {
                if ((uintptr_t)result == e->vaddr) {
                    e->length = new_size;
                    bounded_log("grow offset=0x%lx va=0x%lx len=%zu", (unsigned long)moved_offset,
                                (unsigned long)result, new_size);
                } else {
                    off_t offset = e->offset;
                    size_t length = e->length;
                    *e = table[--entry_count];
                    __atomic_add_fetch(&untracked_unmaps, 1, __ATOMIC_RELAXED);
                    bounded_log("moved offset=0x%lx len=%zu entries=%d", (unsigned long)offset, length, entry_count);
                }
                break;
            }
        }
        pthread_mutex_unlock(&lock);
        in_hook = 0;
    }
    return (void *)result;
}
