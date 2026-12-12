// Real MainWindow launch/embedding harness for the Linux evdev CI guest.
// This exercises the production Qt code, not an Android or physical-input test.
#include "mainwindow.h"
#include <QApplication>
#include <QCoreApplication>
#include <QJsonDocument>
#include <QJsonObject>
#include <QProcess>
#include <QSettings>
#include <QStandardPaths>
#include <QTimer>
#include <iostream>
#include <cwchar>

struct Search { DWORD pid; HWND child = nullptr; };
static BOOL CALLBACK findNativeChild(HWND hwnd, LPARAM arg) {
    auto *search = reinterpret_cast<Search *>(arg);
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    wchar_t name[128] = {};
    GetClassNameW(hwnd, name, 128);
    if (pid == search->pid && std::wcscmp(name, L"NexusNativeScanout") == 0) {
        search->child = hwnd; return FALSE;
    }
    return TRUE;
}

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QCoreApplication::setOrganizationName("NexusNativeCI");
    QCoreApplication::setApplicationName("NativeLaunchGuestCheck");
    QStandardPaths::setTestModeEnabled(true);
    QSettings settings;
    settings.setValue("nativeEngine", true);
    settings.sync();
    MainWindow window;
    // The production constructor schedules launch() on the event loop.
    // Forward diagnostics so the external idle-IRQ oracle sees engine stderr.
    for (auto *p : window.findChildren<QProcess *>()) p->setProcessChannelMode(QProcess::ForwardedChannels);
    window.show();
    QTimer timer; timer.setInterval(50);
    bool reported = false, connected = false;
    QObject::connect(&timer, &QTimer::timeout, [&] {
        for (auto *p : window.findChildren<QProcess *>()) {
            if (!p->program().endsWith("nexus-engine.exe", Qt::CaseInsensitive)) continue;
            if (!connected) {
                connected = true;
                QObject::connect(p, qOverload<int, QProcess::ExitStatus>(&QProcess::finished),
                    &app, [&](int code, QProcess::ExitStatus status) {
                        app.exit(reported && status == QProcess::NormalExit && code == 0 ? 0 : 1);
                    });
            }
            if (reported || p->state() != QProcess::Running) continue;
            Search search{static_cast<DWORD>(p->processId())};
            EnumChildWindows(reinterpret_cast<HWND>(window.winId()), findNativeChild, reinterpret_cast<LPARAM>(&search));
            if (!search.child) continue;
            const auto args = p->arguments();
            if (args.size() < 5 || args[0] != "boot-kernel" || !args.contains("--window")) { app.exit(2); return; }
            QJsonObject data{{"pid", static_cast<qint64>(p->processId())},
                             {"hwnd", static_cast<qint64>(reinterpret_cast<quintptr>(search.child))},
                             {"serial", args[2]}, {"embedded", true}};
            std::cout << "QT_NATIVE_LAUNCH=" << QJsonDocument(data).toJson(QJsonDocument::Compact).constData() << std::endl;
            reported = true;
        }
    });
    QObject::connect(&app, &QCoreApplication::aboutToQuit, [&] { timer.stop(); });
    timer.start();
    QTimer::singleShot(60000, &app, [&] { app.exit(3); });
    return app.exec();
}
