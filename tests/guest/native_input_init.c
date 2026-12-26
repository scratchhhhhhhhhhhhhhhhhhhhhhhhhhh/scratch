/* Diagnostic PID 1 for the future live player/evdev checkpoint, not Android. */
#ifdef NEXUS_INPUT_STREAM_TEST
#error "The guest init must never include the host-only stream bypass"
#endif
#define main input_reader_main
#include "native_input_exact.c"
#undef main

#include <sys/mount.h>
#ifdef NEXUS_GPU_KMS_CHILD
#include "native_gpu_kms.c"
#include "native_ap_irq.c"
#endif

int main(void)
{
#ifdef NEXUS_INPUT_CHILD
    /* Combined PID1 already mounted devtmpfs; direct all helper diagnostics to
     * the actual guest console even if PID1 inherited no console descriptor. */
    int console = open("/dev/console", O_WRONLY | O_CLOEXEC);
    if (console < 0 || dup2(console, STDOUT_FILENO) < 0 || dup2(console, STDERR_FILENO) < 0) return 1;
    if (console > STDERR_FILENO) close(console);
#else
    if (getpid() != 1) {
        fprintf(stderr, "native input init must run as guest PID 1\n");
        return 1;
    }
    /* The cpio archive supplies /dev and /dev/console for early diagnostics.
     * Device nodes for input come only from the kernel's devtmpfs. */
    if (mount("devtmpfs", "/dev", "devtmpfs", 0, NULL) < 0 && errno != EBUSY) {
        perror("mount devtmpfs");
        return 1;
    }
#endif
#ifdef NEXUS_GPU_KMS_CHILD
    if (start_kms_worker() != 0) return 1;
#endif
    char path[64];
    int found = 0;
    for (unsigned i = 0; i < 64; ++i) {
        snprintf(path, sizeof(path), "/dev/input/event%u", i);
        int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) continue;
        char name[128] = {0};
        struct input_id id = {0};
        int ok = ioctl(fd, EVIOCGNAME(sizeof(name)), name) >= 0 &&
                 ioctl(fd, EVIOCGID, &id) >= 0;
        name[sizeof(name) - 1] = '\0';
        close(fd);
        if (ok && strcmp(name, "Nexus Input") == 0 && id.bustype == BUS_VIRTUAL &&
            id.vendor == 0x5358 && id.product == 0x454e && id.version == 1) {
            found = 1;
            break;
        }
    }
    if (!found) {
        fprintf(stderr, "Nexus Input evdev device not found\n");
        return 1;
    }
    printf("NEXUS_LIVE_INPUT_PATH %s\n", path);
    fflush(stdout);
    char *args[] = { (char *)"native-input-exact", path, NULL };
    int result = input_reader_main(2, args);
    if (result != 0) return result;
#ifdef NEXUS_GPU_KMS_CHILD
    if (test_ap_block_irqs() != 0) {flush_serial();return 1;}
#endif
#ifdef NEXUS_INPUT_CHILD
    return 0;
#else
    /* Engine diagnostic stop marker is emitted only after exact comparison. */
    puts("NEXUS_USERSPACE_READY");
    fflush(stdout);
    for (;;) pause();
#endif
}
