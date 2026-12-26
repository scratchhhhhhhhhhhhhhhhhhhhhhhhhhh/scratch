/*
 * Strict evdev reader for a future live-player integration checkpoint.
 *
 * Run in a 64-bit Linux guest after devtmpfs is mounted. This checks the
 * observed event stream, not device capabilities or serial markers. Its
 * expected sequence requires a player driver to send A down, mouse movement,
 * left-button down and wheel, then lose focus while A and the button are
 * held. It is not wired into CI and must not be reported as a guest pass until
 * driven by the real player/virtio-input path.
 */
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <termios.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

_Static_assert(sizeof(struct input_event) == 24, "requires the 64-bit Linux input_event ABI");
struct expected_event { unsigned short type, code; int value; };
static const struct expected_event expected[] = {
    {EV_KEY, KEY_A, 1}, {EV_SYN, SYN_REPORT, 0},
    {EV_KEY, KEY_A, 2}, {EV_SYN, SYN_REPORT, 0},
    {EV_KEY, KEY_A, 0}, {EV_SYN, SYN_REPORT, 0},
    {EV_KEY, KEY_A, 1}, {EV_SYN, SYN_REPORT, 0},
    {EV_REL, REL_X, 10}, {EV_REL, REL_Y, -5}, {EV_SYN, SYN_REPORT, 0},
    {EV_KEY, BTN_TOUCH, 1}, {EV_ABS, ABS_MT_TRACKING_ID, 1},
    {EV_ABS, ABS_X, 4511}, {EV_ABS, ABS_Y, 3665},
    {EV_ABS, ABS_MT_POSITION_X, 4511}, {EV_ABS, ABS_MT_POSITION_Y, 3665},
    {EV_KEY, BTN_LEFT, 1}, {EV_SYN, SYN_REPORT, 0},
    {EV_REL, REL_X, 10}, {EV_REL, REL_Y, 10}, {EV_SYN, SYN_REPORT, 0},
    {EV_ABS, ABS_X, 4921}, {EV_ABS, ABS_Y, 4212},
    {EV_ABS, ABS_MT_POSITION_X, 4921}, {EV_ABS, ABS_MT_POSITION_Y, 4212},
    {EV_SYN, SYN_REPORT, 0},
    {EV_REL, REL_WHEEL, 1}, {EV_SYN, SYN_REPORT, 0},
    {EV_ABS, ABS_MT_TRACKING_ID, -1}, {EV_KEY, KEY_A, 0},
    {EV_KEY, BTN_LEFT, 0}, {EV_KEY, BTN_TOUCH, 0}, {EV_SYN, SYN_REPORT, 0},
    {EV_KEY, BTN_TOUCH, 1}, {EV_ABS, ABS_MT_TRACKING_ID, 1},
    {EV_ABS, ABS_X, 16424}, {EV_ABS, ABS_Y, 16438},
    {EV_ABS, ABS_MT_POSITION_X, 16424}, {EV_ABS, ABS_MT_POSITION_Y, 16438},
    {EV_KEY, BTN_LEFT, 1}, {EV_SYN, SYN_REPORT, 0},
    {EV_ABS, ABS_MT_TRACKING_ID, -1}, {EV_KEY, BTN_TOUCH, 0},
    {EV_KEY, BTN_LEFT, 0}, {EV_SYN, SYN_REPORT, 0},
};

/* fflush only moves libc data to the TTY queue. Drain before reporting a
 * terminal result to the parent/engine, on success as well as failure. */
static void flush_serial(void)
{
    fflush(stdout);
    if (isatty(STDOUT_FILENO)) {
        int result;
        do { result = tcdrain(STDOUT_FILENO); } while (result < 0 && errno == EINTR);
        if (result < 0) {
            fprintf(stdout, "NEXUS_LIVE_INPUT_DRAIN_ERROR errno=%d\n", errno);
            fflush(stdout);
        }
    }
}

static int read_record(int fd, struct input_event *event)
{
    ssize_t count;
    do { count = read(fd, event, sizeof(*event)); } while (count < 0 && errno == EINTR);
    if (count != (ssize_t)sizeof(*event)) {
        fprintf(stdout, "NEXUS_LIVE_INPUT_READ_ERROR expected=%zu got=%zd errno=%d\n",
                sizeof(*event), count, count < 0 ? errno : 0);
        flush_serial();
        return -1;
    }
    return 0;
}

int main(int argc, char **argv)
{
    int test_stream = 0;
#ifdef NEXUS_INPUT_STREAM_TEST
    /* Compiled only in the host parser test, never in the guest fixture. */
    test_stream = argc == 3 && strcmp(argv[1], "--test-stream") == 0;
#endif
    if ((!test_stream && argc != 2) || (argc == 2 && argv[1][0] == '-')) {
        fprintf(stderr, "usage: %s /dev/input/eventN\n", argv[0]);
        return 2;
    }
    const char *path = argv[test_stream ? 2 : 1];
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) { perror("open evdev"); return 1; }
    if (!test_stream) {
        char name[128] = {0};
        struct input_id id = {0};
        if (ioctl(fd, EVIOCGNAME(sizeof(name)), name) < 0 ||
            ioctl(fd, EVIOCGID, &id) < 0) {
            perror("evdev identity");
            close(fd);
            return 1;
        }
        name[sizeof(name) - 1] = '\0';
        if (strcmp(name, "Nexus Input") != 0 || id.bustype != BUS_VIRTUAL ||
            id.vendor != 0x5358 || id.product != 0x454e || id.version != 1) {
            fprintf(stderr, "wrong evdev device: name=%s id=%04x:%04x:%04x:%04x\n",
                    name, id.bustype, id.vendor, id.product, id.version);
            close(fd);
            return 1;
        }
        unsigned char keys[(KEY_MAX + 8) / 8] = {0};
        unsigned char properties[(INPUT_PROP_MAX + 8) / 8] = {0};
        if (ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(keys)), keys) < 0 ||
            !(keys[BTN_TOUCH / 8] & (1u << (BTN_TOUCH % 8))) ||
            ioctl(fd, EVIOCGPROP(sizeof(properties)), properties) < 0 ||
            !(properties[INPUT_PROP_DIRECT / 8] & (1u << (INPUT_PROP_DIRECT % 8)))) {
            fprintf(stderr, "touch capability missing\n");
            close(fd);
            return 1;
        }
        for (unsigned axis = 0; axis < 4; ++axis) {
            const unsigned codes[] = {ABS_X, ABS_Y, ABS_MT_POSITION_X, ABS_MT_POSITION_Y};
            struct input_absinfo info;
            if (ioctl(fd, EVIOCGABS(codes[axis]), &info) < 0 ||
                info.minimum != 0 || info.maximum != 32767) {
                fprintf(stderr, "touch axis bounds invalid: axis=%u\n", codes[axis]);
                close(fd);
                return 1;
            }
        }
        puts("NEXUS_TOUCH_BOUNDS_OK min=0 max=32767");
        printf("NEXUS_LIVE_INPUT_DEVICE name=%s id=%04x:%04x:%04x:%04x\n",
               name, id.bustype, id.vendor, id.product, id.version);
    }
    /* The driver must wait for this after the open, not inject before it. */
    puts("NEXUS_LIVE_INPUT_OPEN_OK");
    fflush(stdout);
    for (size_t i = 0; i < sizeof(expected) / sizeof(expected[0]); ++i) {
        struct input_event event;
        if (read_record(fd, &event) < 0) { close(fd); return 1; }
        printf("NEXUS_LIVE_INPUT_EVENT index=%zu type=%u code=%u value=%d\n",
               i, event.type, event.code, event.value);
        fflush(stdout);
        if (event.type != expected[i].type || event.code != expected[i].code ||
            event.value != expected[i].value) {
            fprintf(stdout, "NEXUS_LIVE_INPUT_MISMATCH event %zu: got (%u,%u,%d), expected (%u,%u,%d)\n", i,
                    event.type, event.code, event.value,
                    expected[i].type, expected[i].code, expected[i].value);
            flush_serial();
            close(fd);
            return 1;
        }
    }
    /* Detect extra guest events for a bounded interval, not host polling rate. */
    struct pollfd pfd = { .fd = fd, .events = POLLIN };
    int ready;
    do { ready = poll(&pfd, 1, 300); } while (ready < 0 && errno == EINTR);
    if (ready != 0) {
        if (ready < 0) {
            fprintf(stdout, "NEXUS_LIVE_INPUT_POLL_ERROR errno=%d\n", errno);
        } else if (pfd.revents & POLLIN) {
            struct input_event event;
            if (read_record(fd, &event) == 0) {
                fprintf(stdout, "NEXUS_LIVE_INPUT_UNEXPECTED type=%u code=%u value=%d\n",
                        event.type, event.code, event.value);
            }
        } else {
            fprintf(stdout, "NEXUS_LIVE_INPUT_POLL_FLAGS revents=0x%x\n", pfd.revents);
        }
        flush_serial();
        close(fd);
        return 1;
    }
    close(fd);
    puts("NEXUS_LIVE_INPUT_EXACT_OK");
    flush_serial();
    return 0;
}
