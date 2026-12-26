/* Trivial LD_PRELOAD discriminator library.
 *
 * Every guest process that loads the full DRM-mapping shim segfaults before
 * the shim's constructor produces any marker, and the same instant death hits
 * the plain `sh -c echo` probe shells. This library isolates whether the
 * failure is specific to the full shim's ELF (interposers, TLS, large BSS,
 * liblog dependency) or generic to LD_PRELOAD handling in the guest linker:
 * it carries no interposers and no dependencies, and its constructor only
 * performs raw leaf syscalls (one write to fd 2, one append to a /data file).
 * If this constructor also never runs in the guest, LD_PRELOAD itself is
 * broken in that environment; if it runs while the full shim's does not, the
 * full shim's ELF content is what kills the loader. Disposable diagnostic.
 *
 * NEXUS_MINIMAL_LOG_PATH overrides the marker file so the host build check
 * can redirect it to a temp directory; the guest default is /data.
 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stddef.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <unistd.h>

__attribute__((constructor)) static void minimal_loaded(void) {
    const char *path = getenv("NEXUS_MINIMAL_LOG_PATH");
    if (!path || !*path) path = "/data/nexus-minimal-ctor.log";
    (void)!syscall(__NR_write, 2, "NEXUS_MINIMAL CTOR-RAN\n", 22);
    long fd = syscall(__NR_openat, (long)AT_FDCWD, path,
                      O_WRONLY | O_APPEND | O_CREAT, 0644L);
    if (fd >= 0) {
        (void)!syscall(__NR_write, fd, "NEXUS_MINIMAL CTOR-RAN\n", 23);
        syscall(__NR_close, fd);
    }
}
