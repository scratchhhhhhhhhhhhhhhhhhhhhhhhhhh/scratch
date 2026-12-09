/* Test exact diagnostic cmdline tokens without running privileged PID1. */
#define main nexus_vm_init_main
#include "../guest-os/tools/vm_init.c"
#undef main
#include <assert.h>

int main(void) {
    assert(cmdline_contains("console=ttyS0 nexus.handoff=1 nexus.data_mount=unsafe_diagnostic", "nexus.handoff=1"));
    assert(cmdline_contains("nexus.handoff=1\tnexus.data_mount=unsafe_diagnostic\n", "nexus.data_mount=unsafe_diagnostic"));
    assert(!cmdline_contains("nexus.data_mount=unsafe_diagnostic_extra", "nexus.data_mount=unsafe_diagnostic"));
    assert(!cmdline_contains("other=nexus.data_mount=unsafe_diagnostic", "nexus.data_mount=unsafe_diagnostic"));
    assert(!cmdline_contains("", "nexus.data_mount=unsafe_diagnostic"));
    return 0;
}
