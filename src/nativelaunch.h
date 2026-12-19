#pragma once
#include <QString>
#include <QStringList>

// The experimental direct-kernel engine accepts 128..3072 MiB. Qt's general
// resource policy can choose more on a large host; clamp only this diagnostic
// path rather than passing an invalid argument or changing VM-wide settings.
inline int nativeDiagnosticRamMiB(int selectedMiB) {
    return qBound(128, selectedMiB, 3072);
}

// Diagnostic-only native window launch. The Rust engine's --window creates the
// live virtio-input device and announces its MMIO slot to the guest. This is
// not an Android launch plan: there is no disk, bridge or Home certification.
inline QStringList nativeDiagnosticArguments(const QString &kernel, const QString &serial,
                                             const QString &initramfs, const QString &framebuffer,
                                             int ramMiB) {
    const QString cmdline = QStringLiteral("earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 "
        "nokaslr noapic nolapic acpi=off pci=off maxcpus=1 panic=-1");
    return {QStringLiteral("boot-kernel"), kernel, serial, cmdline, initramfs,
            QStringLiteral("--ram-mib=%1").arg(ramMiB),
            QStringLiteral("--framebuffer=") + framebuffer, QStringLiteral("--window")};
}
