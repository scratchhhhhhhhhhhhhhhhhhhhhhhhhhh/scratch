/* Host-side test for the JIT-keep interposer: executable mappings survive
 * munmap/madvise while ordinary mappings are released for real. */
#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static int failures;
#define CHECK(cond) do { if (!(cond)) { printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #cond); ++failures; } } while (0)

int main(void) {
    /* An executable mapping must survive munmap: the interposer records the
     * range at mmap time and blocks the unmap. */
    unsigned char *jit = mmap(0, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(jit != MAP_FAILED);
    memcpy(jit, "ROUTINE-PAGE", 12);
    CHECK(mprotect(jit, 4096, PROT_READ | PROT_EXEC) == 0);
    CHECK(munmap(jit, 4096) == 0);
    CHECK(memcmp(jit, "ROUTINE-PAGE", 12) == 0);
    CHECK(madvise(jit, 4096, MADV_DONTNEED) == 0);
    CHECK(memcmp(jit, "ROUTINE-PAGE", 12) == 0);

    /* A second mapping protected only by a later mprotect also survives. */
    unsigned char *later = mmap(0, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(later != MAP_FAILED);
    memcpy(later, "SECOND", 6);
    CHECK(mprotect(later, 4096, PROT_READ | PROT_WRITE | PROT_EXEC) == 0);
    CHECK(munmap(later, 4096) == 0);
    CHECK(memcmp(later, "SECOND", 6) == 0);

    /* A plain mapping without executable permission is released for real. */
    unsigned char *plain = mmap(0, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(plain != MAP_FAILED);
    CHECK(munmap(plain, 4096) == 0);
    CHECK(mincore(plain, 4096, (unsigned char *)&plain) == -1 && errno == ENOMEM);

    if (failures == 0) printf("jit-keep test OK\n");
    return failures != 0;
}
