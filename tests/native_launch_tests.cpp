#include "nativelaunch.h"
int main() {
    if (nativeDiagnosticRamMiB(64) != 128 || nativeDiagnosticRamMiB(256) != 256 ||
        nativeDiagnosticRamMiB(4096) != 3072) return 7;
    const auto args = nativeDiagnosticArguments("kernel", "serial.log", "initrd", "frame.ppm", 256);
    if (args.size() != 8) return 1;
    if (args[0] != "boot-kernel") return 2;
    if (args[1] != "kernel" || args[2] != "serial.log" || args[4] != "initrd") return 3;
    if (args[5] != "--ram-mib=256") return 4;
    if (args[6] != "--framebuffer=frame.ppm" || args[7] != "--window") return 5;
    if (args.contains("--input-probe") || args.contains("--bridge-home-check")) return 6;
    return 0;
}
