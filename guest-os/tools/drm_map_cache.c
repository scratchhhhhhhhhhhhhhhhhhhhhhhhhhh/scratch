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

/* ---- main-stack wall workaround --------------------------------------------
 * Kernel fatal-signal dumps (boots 50237705215 and 50242717537) show every
 * shim-loaded process dying inside rearm_crash_recorder: the main stack VMA
 * cannot grow by even a single page because a mapping sits directly adjacent
 * below it, so any non-leaf call made at constructor depth (rearm's memset,
 * pthread_create, __android_log_print, vsnprintf) faults pushing a return
 * address. All constructor work therefore runs on this static replacement
 * stack, and every logging entry point switches to it as well so hooks never
 * deepen the main stack beyond what the guest already does. */
static char safe_stack[262144] __attribute__((aligned(64)));
static volatile int safe_stack_busy;
/* Plain static, not __thread: the guest's bionic kills every process that
 * touches this library's TLS before its constructors run (observed boots
 * 50353791813/50359800215: the interposer's leaf-only prologue completes,
 * then the process dies with no ctor marker). Cross-thread false positives
 * merely degrade to the direct-call fallback below. */
static int in_safe_call;

__attribute__((noinline)) static void safe_call(void (*function)(void)) {
    if (in_safe_call) {
        function();
        return;
    }
    for (int attempt = 0; attempt < 1000000; attempt++) {
        int expected = 0;
        if (__atomic_compare_exchange_n(&safe_stack_busy, &expected, 1, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            void *top = (void *)(((uintptr_t)safe_stack + sizeof(safe_stack) - 256) &
                                 (uintptr_t)~0xF);
            in_safe_call = 1;
            void *saved_rsp;
            __asm__ __volatile__(
                "movq %%rsp, %[saved]\n\t"
                "movq %[top], %%rsp\n\t"
                "call *%[fn]\n\t"
                "movq %[saved], %%rsp"
                : [saved] "=r"(saved_rsp)
                : [top] "r"(top), [fn] "r"(function)
                : "rax", "rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11",
                  "memory", "cc");
            in_safe_call = 0;
            __atomic_store_n(&safe_stack_busy, 0, __ATOMIC_RELEASE);
            return;
        }
    }
    /* Another thread is holding the safe stack; the caller's stack is usually
     * deep enough by hook time, so degrade instead of blocking forever. */
    function();
}

/* ---- constructor evidence: /proc/self/maps head+tail ----------------------
 * The tail carries the [stack] VMA and whatever sits directly below it: the
 * identity of the growth-blocking mapping. Emission uses raw syscall() leaves
 * plus static buffers, so the dump cannot deepen any stack that cannot grow.
 * fd 2 is wired to /dev/console by the staged 'console' option and reaches the
 * serial log directly; /dev/kmsg is attempted best-effort (absent nodes and
 * DAC denials are silently skipped). */
#define MAPS_CAPTURE_CAP 32768
static char maps_capture[MAPS_CAPTURE_CAP];
static char maps_line[448];

static void maps_emit_prefixed(long kmsg_fd, const char *raw, size_t raw_length) {
    /* raw already carries "<6>"; stderr sees the same text without it. The
     * /dev/kmsg path is intentionally gone: a 90-line burst per shimmed
     * process at the 115200-baud console coincided with whole-guest freezes
     * (boots 50411800443/50415240298 went silent immediately after the late
     * test's dump), and fd 2 plus the /data file carry the same evidence
     * without a printk storm. The fd is kept in the signature so call sites
     * stay unchanged. */
    (void)kmsg_fd;
    (void)!syscall(__NR_write, 2, raw + 3, (long)(raw_length - 3));
}

__attribute__((noinline)) static void dump_maps_head_tail(void) {
    long maps = syscall(__NR_openat, (long)AT_FDCWD, "/proc/self/maps", O_RDONLY, 0L);
    if (maps < 0) return;
    long kmsg = syscall(__NR_openat, (long)AT_FDCWD, "/dev/kmsg", O_WRONLY | O_APPEND, 0L);
    size_t filled = 0;
    int ringed = 0;
    for (;;) {
        if (filled >= MAPS_CAPTURE_CAP / 2) {
            memmove(maps_capture, maps_capture + (MAPS_CAPTURE_CAP / 2),
                    filled - (MAPS_CAPTURE_CAP / 2));
            filled -= MAPS_CAPTURE_CAP / 2;
            ringed = 1;
        }
        long got = syscall(__NR_read, maps, maps_capture + filled,
                           (long)(MAPS_CAPTURE_CAP - 1 - filled));
        if (got <= 0) break;
        filled += (size_t)got;
    }
    syscall(__NR_close, maps);
    maps_capture[filled] = '\0';
    const char *const end = maps_capture + filled;

    /* File sink: whenever /data is mounted (probe-time processes), the full
     * capture lands in the data snapshot regardless of console routing. */
    long out = syscall(__NR_openat, (long)AT_FDCWD, "/data/nexus-ctor-maps.log",
                       O_WRONLY | O_APPEND | O_CREAT, 0644L);
    if (out >= 0) {
        (void)!syscall(__NR_write, out, maps_capture, (long)filled);
        syscall(__NR_close, out);
    }

    int marked = snprintf(maps_line, sizeof(maps_line),
                          "<6>NEXUS_MAPCACHE CONSTRUCTOR-ENTERED pid=%ld rsp-approx=%p cap=%zu\n",
                          (long)getpid(), (void *)&maps, filled);
    maps_emit_prefixed(kmsg, maps_line, (size_t)marked);

    /* Head: the first five whole lines (exe/linker context). */
    const char *cursor = maps_capture;
    if (ringed) {
        const char *first_newline = memchr(maps_capture, '\n', filled);
        if (first_newline) cursor = first_newline + 1;
    }
    for (int head = 0; head < 5 && cursor < end;) {
        const char *newline = memchr(cursor, '\n',
                                     (size_t)(end - cursor));
        if (!newline) break;
        size_t length = (size_t)(newline - cursor);
        if (length > sizeof(maps_line) - 64) length = sizeof(maps_line) - 64;
        memcpy(maps_line, "<6>NEXUS_MAPCACHE MAP ", 22);
        memcpy(maps_line + 22, cursor, length);
        maps_line[22 + length] = '\n';
        maps_emit_prefixed(kmsg, maps_line, (size_t)22 + length + 1);
        cursor = newline + 1;
        head++;
    }
    /* Tail: the last forty whole lines (stack region and the wall below it). */
    const char *tail = end;
    for (int have = 0; have < 40 && tail > maps_capture;) {
        tail--;
        if (*tail == '\n') have++;
    }
    if (tail > maps_capture && *tail == '\n') tail++;
    int total = 0;
    for (const char *scan = maps_capture; scan < end; scan++)
        if (*scan == '\n') total++;
    if (total > 45) {
        int note = snprintf(maps_line, sizeof(maps_line),
                            "<6>NEXUS_MAPCACHE MAPS-SNIP total-lines=%d head=5 tail=40\n", total);
        maps_emit_prefixed(kmsg, maps_line, (size_t)note);
    }
    while (tail < end) {
        const char *newline = memchr(tail, '\n',
                                     (size_t)(end - tail));
        size_t length = newline ? (size_t)(newline - tail)
                                : (size_t)(end - tail);
        if (length > sizeof(maps_line) - 64) length = sizeof(maps_line) - 64;
        memcpy(maps_line, "<6>NEXUS_MAPCACHE MAP ", 22);
        memcpy(maps_line + 22, tail, length);
        maps_line[22 + length] = '\n';
        maps_emit_prefixed(kmsg, maps_line, (size_t)22 + length + 1);
        if (!newline) break;
        tail = newline + 1;
    }
    if (kmsg >= 0) syscall(__NR_close, kmsg);
}

static char direct_pending[256];

static void direct_log_on_safe(void) {
    int fd = open(direct_path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
    if (fd >= 0) {
        ssize_t ignored = write(fd, direct_pending, strlen(direct_pending));
        (void)ignored;
        close(fd);
    }
    /* The SurfaceFlinger service carries the 'log' group on staged images, so
     * /dev/kmsg mirrors the same line onto the serial console. */
    int kmsg = open("/dev/kmsg", O_WRONLY | O_APPEND | O_CLOEXEC);
    if (kmsg >= 0) {
        char kmsg_line[300];
        int n = snprintf(kmsg_line, sizeof(kmsg_line), "<6>NEXUS_MAPCACHE %s", direct_pending);
        ssize_t ignored = write(kmsg, kmsg_line, (size_t)n);
        (void)ignored;
        close(kmsg);
    }
    /* The staged service carries 'console': stderr reaches the serial log,
     * which makes shim lifecycle evidence observable without any daemon. */
    ssize_t serial_ignored = write(2, direct_pending, strlen(direct_pending));
    (void)serial_ignored;
}

static void direct_log(const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    vsnprintf(direct_pending, sizeof(direct_pending), fmt, args);
    va_end(args);
    safe_call(direct_log_on_safe);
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

/* Plain global atomic, not __thread: TLS is banned in this library (see the
 * in_safe_call note). The exchange-based guard serializes hook bodies
 * across threads; a lost race only means the concurrent call takes the
 * always-correct raw-syscall passthrough instead of tracking. */
static volatile int in_hook;

static int hook_guard_acquire(void) {
    return !__atomic_exchange_n(&in_hook, 1, __ATOMIC_ACQ_REL);
}

static void hook_guard_release(void) {
    __atomic_store_n(&in_hook, 0, __ATOMIC_RELEASE);
}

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
                /* The running process's maps land in the evidence file too:
                 * the data-snapshot inspection reads the stack region and the
                 * mapping directly below it, which the ctor dump only mirrors
                 * to the serial console. */
                int maps = open("/proc/self/maps", O_RDONLY | O_CLOEXEC);
                if (maps >= 0) {
                    char buffer[4096];
                    ssize_t got;
                    while ((got = read(maps, buffer, sizeof(buffer))) > 0) {
                        ignored = write(fd, buffer, (size_t)got);
                        (void)ignored;
                    }
                    close(maps);
                }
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
    /* fd 2 is /dev/console for staged services: the most direct serial sink. */
    ssize_t serial_header = write(2, header, (size_t)n);
    (void)serial_header;
    ssize_t serial_pc = write(2, pc, (size_t)m);
    (void)serial_pc;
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

__attribute__((noinline)) static void ctor_on_safe_stack(void) {
    /* Evidence first: the process maps, so the stack extent and whatever sits
     * directly below it are visible before anything else can fault. This runs
     * on the static safe stack with syscall leaves only. */
    dump_maps_head_tail();
    const char *fake = getenv("NEXUS_MAPCACHE_FAKE_DRI");
    if (fake && *fake) {
        strncpy(dri_prefix, fake, sizeof(dri_prefix) - 1);
        dri_prefix[sizeof(dri_prefix) - 1] = '\0';
    }
    const char *direct = getenv("NEXUS_MAPCACHE_DIRECT_LOG");
    if (direct && *direct) strncpy(direct_path, direct, sizeof(direct_path) - 1);
    rearm_crash_recorder();
    pthread_t keeper;
    if (pthread_create(&keeper, NULL, recorder_keeper, NULL) == 0)
        pthread_detach(keeper);
    LOG("persistent drm map cache loaded pid=%ld prefix=%s cap=%d", (long)getpid(), dri_prefix, MAX_ENTRIES);
    /* /data and logd may not exist yet when SurfaceFlinger links; the first
     * hook event replays the constructor proof once storage is reachable. */
    direct_log("loaded pid=%ld prefix=%s cap=%d\n", (long)getpid(), dri_prefix, MAX_ENTRIES);
}

/* Deliberate main-stack growth experiment: each frame consumes ~4 KiB, so
 * depth 48 needs ~192 KiB and must cross the ~132 KiB initial stack VMA edge,
 * forcing the kernel to expand the main stack on demand. The constructor logs
 * start and survival markers around it, so a boot that dies between them has
 * proven that main-stack growth itself is broken in the guest. */
__attribute__((noinline)) static int growth_probe(int depth) {
    volatile char pad[4096];
    pad[0] = (char)depth;
    pad[4095] = (char)depth;
    if (depth > 0) return growth_probe(depth - 1) + pad[0];
    return pad[4095];
}

static void growth_mark(const char *text, size_t length) {
    long fd = syscall(__NR_openat, (long)AT_FDCWD, "/data/nexus-stack-growth.log",
                      O_WRONLY | O_APPEND | O_CREAT, 0644L);
    if (fd >= 0) {
        (void)!syscall(__NR_write, fd, text, (long)length);
        syscall(__NR_close, fd);
    }
}

__attribute__((noinline)) static void growth_experiment(void) {
    growth_mark("start depth=48\n", 16);
    int result = growth_probe(48);
    char line[64];
    long n = 0;
    const char *prefix = "survived result=";
    for (long i = 0; prefix[i]; i++) line[n++] = prefix[i];
    line[n++] = (char)('0' + (result & 0x7f));
    line[n++] = '\n';
    growth_mark(line, (size_t)n);
}

__attribute__((constructor)) static void mapcache_loaded(void) {
    /* Static writes only here: at constructor depth the main stack cannot grow
     * (see the safe-stack note above), so every call is deferred to the safe
     * stack. These raw leaf-syscall writes run before anything else: the fd 2
     * marker reaches the serial for console-wired services and the /data file
     * survives for every other process, so any boot can prove the constructor
     * started even when the process dies moments later. */
    (void)!syscall(__NR_write, 2, "NEXUS_MAPCACHE CTOR-ENTERED-RAW\n", 30);
    {
        long mark = syscall(__NR_openat, (long)AT_FDCWD, "/data/nexus-ctor-ran.log",
                            O_WRONLY | O_APPEND | O_CREAT, 0644L);
        if (mark >= 0) {
            (void)!syscall(__NR_write, mark, "NEXUS_MAPCACHE CTOR-ENTERED-RAW\n", 30);
            syscall(__NR_close, mark);
        }
    }
    constructor_ran = 1;
    growth_experiment();
    safe_call(ctor_on_safe_stack);
}

static va_list bounded_va;
static const char *bounded_fmt;

static void bounded_log_on_safe(void) {
    int n = __atomic_add_fetch(&log_events, 1, __ATOMIC_RELAXED);
    if (n == 1 && constructor_ran)
        direct_log("constructor-ran-late pid=%ld prefix=%s\n", (long)getpid(), dri_prefix);
    if (n > FIRST_LOG && n % PERIOD_LOG != 0) return;
    char message[256];
    vsnprintf(message, sizeof(message), bounded_fmt, bounded_va);
    LOG("%s", message);
    direct_log("%s\n", message);
}

static void bounded_log(const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    /* The copied va_list points into this frame's register save area, which
     * stays alive until safe_call returns. Concurrent hooks may overwrite the
     * staging slots; event counts stay exact and labels may mix, which is
     * acceptable for a diagnostic build. */
    memcpy(bounded_va, args, sizeof(va_list));
    va_end(args);
    bounded_fmt = fmt;
    safe_call(bounded_log_on_safe);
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

/* The Android-side kernel dumps show shim-loaded processes dying during
 * dynamic linking, before any constructor runs, with RSP at the stack VMA
 * bottom. The mmap hook is the only code of ours that executes that early,
 * so the first interposed mapping captures /proc/self/maps with raw
 * syscall leaves: the layout of a dying process, including whatever sits
 * below [stack] and blocks growth. */
static volatile int linker_maps_captured;

static void capture_linker_maps(void) {
    if (__atomic_load_n(&linker_maps_captured, __ATOMIC_ACQUIRE)) return;
    long maps = syscall(__NR_openat, (long)AT_FDCWD, "/proc/self/maps", O_RDONLY, 0L);
    if (maps >= 0) {
        long out = syscall(__NR_openat, (long)AT_FDCWD, "/data/nexus-linker-maps.log",
                           O_WRONLY | O_CREAT | O_TRUNC, 0644L);
        if (out >= 0) {
            char buffer[512];
            for (;;) {
                long got = syscall(__NR_read, maps, buffer, (long)sizeof(buffer) - 1);
                if (got <= 0) break;
                buffer[got] = '\0';
                (void)!syscall(__NR_write, out, buffer, got);
            }
            syscall(__NR_close, out);
        }
        syscall(__NR_close, maps);
    }
    __atomic_store_n(&linker_maps_captured, 1, __ATOMIC_RELEASE);
}

void *mmap(void *address, size_t length, int prot, int flags, int fd, off_t offset) {
    int tracked = 0;
    if (!__atomic_load_n(&linker_maps_captured, __ATOMIC_ACQUIRE))
        capture_linker_maps();
    /* No rearm here: the recorder runs on the guest's main stack, and the
     * observed stack wall faults any non-leaf call made at hook depth (the
     * keeper thread re-arms once per second, which is enough). */
    if (hook_guard_acquire()) {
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
                    hook_guard_release();
                    return (void *)e->vaddr;
                }
            }
            pthread_mutex_unlock(&lock);
        }
        hook_guard_release();
    }
    long result = syscall(SYS_mmap, address, length, prot, flags, fd, offset);
    if (tracked && result != -1 && hook_guard_acquire()) {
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
        hook_guard_release();
    }
    return (void *)result;
}

void *mmap64(void *address, size_t length, int prot, int flags, int fd, off_t offset) {
    return mmap(address, length, prot, flags, fd, offset);
}

int munmap(void *address, size_t length) {
    if (!__atomic_load_n(&linker_maps_captured, __ATOMIC_ACQUIRE))
        capture_linker_maps();
    if (length && hook_guard_acquire()) {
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
                hook_guard_release();
                return 0;
            }
        }
        untrack_overlapping_locked((uintptr_t)address, (uintptr_t)address + length);
        pthread_mutex_unlock(&lock);
        hook_guard_release();
    }
    __atomic_add_fetch(&real_unmaps, 1, __ATOMIC_RELAXED);
    return (int)syscall(SYS_munmap, address, length);
}

void *mremap(void *old_address, size_t old_size, size_t new_size, int flags, ...) {
    void *moved_to = NULL;
    int tracked = 0;
    off_t moved_offset = 0;
    if (hook_guard_acquire()) {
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
        hook_guard_release();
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
    if (tracked && result != -1 && hook_guard_acquire()) {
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
        hook_guard_release();
    }
    return (void *)result;
}
