/* SurfaceFlinger-only experimental interposer: keep executable routine pages
 * mapped. SwiftShader 4.1's Reactor jitcache unmaps a routine's page on cache
 * eviction while another thread can still be executing that routine: the boot
 * serial shows SIGSEGV SEGV_MAPERR with the faulting PC itself inside an
 * executable malloc-backed page at a constant offset 0x36d (boots DY34-DY42,
 * main and worker threads alike, always at the boot-animation to launcher
 * transition when new shader routines compile). Blocking the unmap of a page
 * that was ever made executable leaves stale routines validly mapped for any
 * thread still using them; the memory cost is a few megabytes of leaked JIT
 * pages per boot, which is irrelevant on this engine. Ordinary allocator
 * mappings never carry PROT_EXEC, so general unmaps pass through untouched.
 * Pure memory-policy interposition: no DRM state is read or modified. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

#ifdef __ANDROID__
#include <android/log.h>
#define NEXUS_LOG(...) __android_log_print(ANDROID_LOG_INFO, "NEXUS_JITKEEP", __VA_ARGS__)
#else
#include <stdio.h>
#define NEXUS_LOG(...) do { fprintf(stderr, "NEXUS_JITKEEP "); fprintf(stderr, __VA_ARGS__); fprintf(stderr, "\n"); } while (0)
#endif

#define NEXUS_MAX_RANGES 8192
#define NEXUS_LOG_PROTECT_BUDGET 32
#define NEXUS_LOG_UNMAP_BUDGET 64

struct NexusRange { uintptr_t start, end; };
static struct NexusRange nexus_ranges[NEXUS_MAX_RANGES];
static unsigned nexus_range_cursor;
static unsigned nexus_protect_logged;
static unsigned nexus_unmap_logged;

static void nexus_remember(uintptr_t start, uintptr_t end) {
    for (unsigned i = 0; i < NEXUS_MAX_RANGES; ++i) {
        if (nexus_ranges[i].start == 0) {
            nexus_ranges[i].start = start;
            nexus_ranges[i].end = end;
            return;
        }
    }
    /* Table full: replace in ring order. Ranges are never removed, so the
     * table only fills after hundreds of distinct executable mappings; the
     * oldest entry's pages stay protected by their earlier record only. */
    nexus_ranges[nexus_range_cursor].start = start;
    nexus_ranges[nexus_range_cursor].end = end;
    nexus_range_cursor = (nexus_range_cursor + 1) % NEXUS_MAX_RANGES;
}

static int nexus_overlaps_exec(uintptr_t start, uintptr_t end) {
    for (unsigned i = 0; i < NEXUS_MAX_RANGES; ++i) {
        if (nexus_ranges[i].start == 0) continue;
        if (start < nexus_ranges[i].end && nexus_ranges[i].start < end) return 1;
    }
    return 0;
}

void *nexus_mmap(void *addr, size_t length, int prot, int flags, int fd, off_t offset) __asm__("mmap");
void *nexus_mmap(void *addr, size_t length, int prot, int flags, int fd, off_t offset) {
    void *result = (void *)(intptr_t)syscall(SYS_mmap, addr, length, prot, flags, fd, offset);
    if (result != MAP_FAILED && (prot & PROT_EXEC) && nexus_protect_logged < NEXUS_LOG_PROTECT_BUDGET) {
        nexus_remember((uintptr_t)result, (uintptr_t)result + length);
        ++nexus_protect_logged;
        NEXUS_LOG("mmap exec range=%p..%p", result, (char *)result + length);
    }
    return result;
}

void *nexus_mmap64(void *addr, size_t length, int prot, int flags, int fd, int64_t offset) __asm__("mmap64");
void *nexus_mmap64(void *addr, size_t length, int prot, int flags, int fd, int64_t offset) {
    return nexus_mmap(addr, length, prot, flags, fd, (off_t)offset);
}

int nexus_mprotect(void *addr, size_t length, int prot) __asm__("mprotect");
int nexus_mprotect(void *addr, size_t length, int prot) {
    int result = (int)syscall(SYS_mprotect, addr, length, prot);
    if (result == 0 && (prot & PROT_EXEC) && nexus_protect_logged < NEXUS_LOG_PROTECT_BUDGET) {
        nexus_remember((uintptr_t)addr, (uintptr_t)addr + length);
        ++nexus_protect_logged;
        NEXUS_LOG("mprotect exec range=%p..%p", addr, (char *)addr + length);
    }
    return result;
}

int nexus_munmap(void *addr, size_t length) __asm__("munmap");
int nexus_munmap(void *addr, size_t length) {
    uintptr_t start = (uintptr_t)addr, end = start + length;
    if (nexus_overlaps_exec(start, end)) {
        if (nexus_unmap_logged < NEXUS_LOG_UNMAP_BUDGET) {
            ++nexus_unmap_logged;
            NEXUS_LOG("blocked munmap of exec range=%p..%p", addr, (char *)addr + length);
        }
        errno = 0;
        return 0;
    }
    return (int)syscall(SYS_munmap, addr, length);
}

int nexus_madvise(void *addr, size_t length, int advice) __asm__("madvise");
int nexus_madvise(void *addr, size_t length, int advice) {
    if ((advice == MADV_DONTNEED || advice == MADV_FREE || advice == MADV_REMOVE) &&
        nexus_overlaps_exec((uintptr_t)addr, (uintptr_t)addr + length)) {
        if (nexus_unmap_logged < NEXUS_LOG_UNMAP_BUDGET) {
            ++nexus_unmap_logged;
            NEXUS_LOG("blocked madvise=%d of exec range=%p..%p", advice, addr, (char *)addr + length);
        }
        errno = 0;
        return 0;
    }
    return (int)syscall(SYS_madvise, addr, length, advice);
}
