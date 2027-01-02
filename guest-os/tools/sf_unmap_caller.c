/* Disposable guest-only diagnostic. This interposes libc munmap, so scheduling
 * and behavior can change; direct syscalls and hidden bindings may bypass it.
 * Not a fix, not certification. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdint.h>
#include <stddef.h>
#include <sys/syscall.h>
#include <unistd.h>
#ifdef __ANDROID__
#include <android/log.h>
#define LOG(...) __android_log_print(ANDROID_LOG_WARN, "NexusUnmapCaller", __VA_ARGS__)
#else
#include <stdio.h>
#define LOG(...) do { fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while (0)
#endif
static unsigned long count;
static unsigned long total;
__attribute__((constructor)) static void diagnostic_loaded(void) {
    LOG("diagnostic loaded pid=%ld; interception remains unproven", (long)getpid());
}
static __thread int in_log;
int munmap(void *address, size_t length) {
    void *caller = __builtin_return_address(0);
    int result = (int)syscall(SYS_munmap, address, length);
    int saved_errno = errno;
    if (!in_log) {
        unsigned long all = __atomic_add_fetch(&total, 1, __ATOMIC_RELAXED);
        int selected = length == 3145728 || length == 737280;
        unsigned long n = selected ? __atomic_add_fetch(&count, 1, __ATOMIC_RELAXED) : 0;
        if (all <= 32 || (selected && (n <= 64 || n % 16 == 0))) {
            in_log = 1;
            Dl_info info = {0};
            int found = dladdr(caller, &info);
            uintptr_t offset = found ? (uintptr_t)caller - (uintptr_t)info.dli_fbase : 0;
            LOG("unmap total=%lu selected=%lu addr=%p len=%zu rc=%d errno=%d caller=%p module=%s offset=0x%lx",
                all, n, address, length, result, result < 0 ? saved_errno : 0, caller,
                found && info.dli_fname ? info.dli_fname : "unknown", (unsigned long)offset);
            in_log = 0;
        }
    }
    errno = saved_errno;
    return result;
}
