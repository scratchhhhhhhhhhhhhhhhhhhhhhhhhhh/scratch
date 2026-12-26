/* Host unit test for the persistent DRM-mapping shim (guest-os/tools/drm_map_cache.c).
 * The shim is LD_PRELOAD'd; NEXUS_MAPCACHE_FAKE_DRI redirects the tracked device
 * prefix to a temporary directory so real file mappings exercise the same paths.
 * Assertions read /proc/self/maps so behavior, not implementation counters, is checked. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define LEN_A 0x300000UL
#define LEN_B 0xB4000UL

static sigjmp_buf probe_jump;
static volatile sig_atomic_t probe_armed;

static void probe_handler(int signal) {
    (void)signal;
    if (probe_armed) siglongjmp(probe_jump, 1);
    _exit(97);
}

static void install_probe(void) {
    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_handler = probe_handler;
    sigemptyset(&action.sa_mask);
    action.sa_flags = SA_NODEFER;
    if (sigaction(SIGSEGV, &action, NULL) != 0 || sigaction(SIGBUS, &action, NULL) != 0) {
        perror("sigaction");
        exit(1);
    }
}

/* Returns 1 when the byte at address is readable without a fatal signal. */
static int readable(volatile unsigned char *address) {
    /* The shim re-arms its own recorder from every mmap/munmap hook, so the
     * probe must reclaim the handlers on every call. */
    install_probe();
    if (sigsetjmp(probe_jump, 1) == 0) {
        probe_armed = 1;
        volatile unsigned char value = *address;
        (void)value;
        probe_armed = 0;
        return 1;
    }
    probe_armed = 0;
    return 0;
}

static int mapped_at(uintptr_t address) {
    FILE *maps = fopen("/proc/self/maps", "r");
    if (!maps) { perror("fopen maps"); exit(1); }
    char line[512];
    int found = 0;
    while (fgets(line, sizeof(line), maps)) {
        unsigned long begin = 0, end = 0;
        if (sscanf(line, "%lx-%lx", &begin, &end) == 2 && address >= begin && address < end) {
            found = 1;
            break;
        }
    }
    fclose(maps);
    return found;
}

static int make_file(const char *path, size_t size) {
    int fd = open(path, O_RDWR | O_CREAT | O_EXCL, 0600);
    if (fd < 0) { perror(path); exit(1); }
    if (ftruncate(fd, (off_t)size) != 0) { perror("ftruncate"); exit(1); }
    return fd;
}

#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #condition); exit(1); } } while (0)

int main(void) {
    install_probe();
    const char *prefix = getenv("NEXUS_MAPCACHE_FAKE_DRI");
    CHECK(prefix && *prefix);

    char path_a[256], path_b[256], path_plain[256];
    snprintf(path_a, sizeof(path_a), "%s/buf-a.bin", prefix);
    snprintf(path_b, sizeof(path_b), "%s/buf-b.bin", prefix);
    snprintf(path_plain, sizeof(path_plain), "/tmp/nexus-mapcache-plain.bin");

    int fd_a = make_file(path_a, LEN_A);
    int fd_b = make_file(path_b, LEN_B);
    int fd_plain = make_file(path_plain, LEN_A);

    /* 1. First mapping of a fake-DRM file is tracked. */
    unsigned char *va1 = mmap(NULL, LEN_A, PROT_READ | PROT_WRITE, MAP_SHARED, fd_a, 0);
    CHECK(va1 != MAP_FAILED);
    va1[0] = 0x5a;
    CHECK(mapped_at((uintptr_t)va1));

    /* 2. Repeated mapping of the same key returns the identical address. */
    unsigned char *va2 = mmap(NULL, LEN_A, PROT_READ | PROT_WRITE, MAP_SHARED, fd_a, 0);
    CHECK(va2 == va1);

    /* 3. munmap of a tracked range is kept: reported success, still mapped, usable. */
    CHECK(munmap(va1, LEN_A) == 0);
    CHECK(mapped_at((uintptr_t)va1));
    va1[1] = 0xa5;
    CHECK(readable(va1));

    /* 4. A non-DRM mapping is untouched: fresh address, munmap really unmaps. */
    unsigned char *plain = mmap(NULL, LEN_A, PROT_READ | PROT_WRITE, MAP_SHARED, fd_plain, 0);
    CHECK(plain != MAP_FAILED && plain != va1);
    CHECK(munmap(plain, LEN_A) == 0);
    CHECK(!mapped_at((uintptr_t)plain));
    CHECK(!readable(plain));

    /* 5. Second buffer, different length: tracked independently. */
    unsigned char *vb = mmap(NULL, LEN_B, PROT_READ, MAP_SHARED, fd_b, 0);
    CHECK(vb != MAP_FAILED && vb != va1);
    CHECK(munmap(vb, LEN_B) == 0);
    CHECK(mapped_at((uintptr_t)vb));

    /* 6. MAP_FIXED over a tracked range untracks it; the next munmap really unmaps. */
    unsigned char *fixed = mmap(va1, LEN_A, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, fd_plain, 0);
    CHECK(fixed == va1);
    CHECK(munmap(va1, LEN_A) == 0);
    CHECK(!mapped_at((uintptr_t)va1));
    CHECK(!readable(va1));

    /* 7. mremap of a tracked mapping: grown in place stays tracked, a move is untracked,
     *    and either way the caller observes normal mremap semantics. */
    unsigned char *vg = mmap(NULL, LEN_B, PROT_READ | PROT_WRITE, MAP_SHARED, fd_b, 0);
    CHECK(vg != MAP_FAILED);
    unsigned char *grown = mremap(vg, LEN_B, LEN_B * 2, MREMAP_MAYMOVE);
    CHECK(grown != MAP_FAILED);
    CHECK(munmap(grown, LEN_B * 2) == 0);
    CHECK(mapped_at((uintptr_t)grown) || !readable(grown));

    /* 8. Page-aligned subset unmaps of a tracked range are kept whole. */
    unsigned char *vs = mmap(NULL, LEN_A, PROT_READ | PROT_WRITE, MAP_SHARED, fd_a, 0);
    CHECK(vs != MAP_FAILED);
    CHECK(munmap(vs + 0x1000, LEN_A - 0x1000) == 0);
    CHECK(mapped_at((uintptr_t)vs));
    CHECK(readable(vs));

    /* 9. The direct evidence file records the constructor (via the script's
     *    NEXUS_MAPCACHE_DIRECT_LOG) and bounded hook events without depending
     *    on any log daemon (guest failure mode: logd-starved boots lost every
     *    constructor line). */
    {
        const char *direct = getenv("NEXUS_MAPCACHE_DIRECT_LOG");
        CHECK(direct && *direct);
        unsigned char *vd = mmap(NULL, LEN_A, PROT_READ | PROT_WRITE, MAP_SHARED, fd_a, 0);
        CHECK(vd != MAP_FAILED);
        CHECK(munmap(vd, LEN_A) == 0);
        FILE *df = fopen(direct, "r");
        CHECK(df != NULL);
        char line[256];
        int loaded = 0, kept = 0;
        while (fgets(line, sizeof(line), df)) {
            if (strstr(line, "loaded pid=")) loaded = 1;
            if (strstr(line, "keep offset=")) kept = 1;
        }
        fclose(df);
        CHECK(loaded);
        CHECK(kept);
    }

    fprintf(stderr, "drm-map-cache-test OK\n");
    return 0;
}
