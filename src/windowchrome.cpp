#include "windowchrome.h"
#include <QDialog>
#include <QFileDialog>
#include <QMessageBox>
#include <QEvent>
#include <QFrame>
#include <QHBoxLayout>
#include <QLabel>
#include <QLayout>
#include <QMainWindow>
#include <QMouseEvent>
#include <QPainter>
#include <QPainterPath>
#include <QLinearGradient>
#include <QPushButton>
#include <QSizeGrip>
#include <QVBoxLayout>
#include <QVariant>
#include <QWidget>
#include <QWindow>

namespace {
class BrandMark : public QWidget {
public:
    explicit BrandMark(QWidget *parent) : QWidget(parent) { setFixedSize(32, 32); setAttribute(Qt::WA_TransparentForMouseEvents); }
protected:
    void paintEvent(QPaintEvent *) override {
        QPainter p(this); p.setRenderHint(QPainter::Antialiasing);
        p.setPen(QColor("#54477c")); p.setBrush(QColor("#241e34")); p.drawRoundedRect(rect().adjusted(0, 0, -1, -1), 8, 8);
        QLinearGradient gradient(7, 7, 25, 25); gradient.setColorAt(0, Qt::white); gradient.setColorAt(1, QColor("#a58cff"));
        QPen pen(QBrush(gradient), 2.5); pen.setCapStyle(Qt::SquareCap); p.setPen(pen);
        QPainterPath path; path.moveTo(9, 23); path.lineTo(9, 9); path.lineTo(23, 23); path.lineTo(23, 9); p.drawPath(path);
    }
};
class TitleBar : public QWidget {
public:
    TitleBar(QWidget *window) : QWidget(window), target(window) {
        const bool player = window->property("nexusPlayer").toBool();
        setObjectName("nativeTitleBar"); setFixedHeight(player ? 56 : 38);
        setStyleSheet("#nativeTitleBar{background:#100d20;border:1px solid #302848;border-radius:14px;} #nativeTitleBar QLabel{color:#aaa4b5;background:transparent;font-size:11px;} #nativeTitleBar QPushButton{background:transparent;border:0;border-radius:7px;padding:0 9px;color:#aaa6b4;font-size:12px;} #nativeTitleBar QPushButton:hover{background:#292433;color:white;}");
        auto *row = new QHBoxLayout(this); row->setContentsMargins(player ? 24 : 10, 1, player ? 14 : 4, 1); row->setSpacing(player ? 10 : 4);
        if (player) {
            row->addWidget(new BrandMark(this));
            auto *brand = new QLabel("NEXUS", this); brand->setStyleSheet("color:#faf9ff;font-size:11px;font-weight:800;letter-spacing:3px;"); row->addWidget(brand);
            auto *rule = new QFrame(this); rule->setFixedSize(1, 19); rule->setStyleSheet("background:#3a3645;"); row->addWidget(rule);
            auto *tag = new QLabel("ANDROID EMULATOR", this); row->addWidget(tag);
            row->addStretch();
            if (auto *dock = window->findChild<QWidget *>("topDock")) { dock->setParent(this); dock->setStyleSheet("QFrame#topDock{background:#0d0b18;border:1px solid #262132;border-radius:18px;} QFrame#topDock QPushButton{background:transparent;border:0;border-radius:14px;padding:0 10px;color:#aaa4b6;font-size:11px;font-weight:650;} QFrame#topDock QPushButton:hover{background:#29233b;color:white;}"); row->addWidget(dock); dock->show(); }
            row->addStretch();
        } else {
            auto *label = new QLabel(window->windowTitle(), this); label->setAttribute(Qt::WA_TransparentForMouseEvents); row->addWidget(label); row->addStretch();
            connect(window, &QWidget::windowTitleChanged, label, &QLabel::setText);
        }
        auto *controls = new QFrame(this);
        controls->setObjectName("windowControls");
        auto *controlRow = new QHBoxLayout(controls); controlRow->setContentsMargins(player ? 4 : 0, player ? 3 : 0, player ? 4 : 0, player ? 3 : 0); controlRow->setSpacing(1);
        if (player) controls->setStyleSheet("QFrame#windowControls{background:#0d0b18;border:1px solid #262132;border-radius:18px;} QFrame#windowControls QPushButton{color:#aaa4b6;background:transparent;border:0;border-radius:14px;padding:0;font-size:16px;} QFrame#windowControls QPushButton:hover{background:#29233b;color:white;}");
        row->addWidget(controls);
        auto button = [&](const QString &text, const QString &description) {
            auto *b = new QPushButton(text, controls); b->setFixedSize(28, 28); b->setAccessibleName(description); b->setToolTip(description); controlRow->addWidget(b); return b;
        };
        connect(button("−", "Minimize"), &QPushButton::clicked, window, &QWidget::showMinimized);
        connect(button("□", "Maximize or restore"), &QPushButton::clicked, window, [window] { window->isMaximized() ? window->showNormal() : window->showMaximized(); });
        auto *close = button("×", "Close window"); close->setStyleSheet("QPushButton:hover{background:#49303f;color:white;}");
        connect(close, &QPushButton::clicked, window, &QWidget::close);
    }
protected:
    void mousePressEvent(QMouseEvent *event) override {
        if (event->button() == Qt::LeftButton && target->windowHandle()) target->windowHandle()->startSystemMove();
    }
    void mouseDoubleClickEvent(QMouseEvent *event) override {
        if (event->button() == Qt::LeftButton) target->isMaximized() ? target->showNormal() : target->showMaximized();
    }
private:
    QWidget *target;
};
}
bool WindowChrome::eventFilter(QObject *object, QEvent *event) {
    auto *widget = qobject_cast<QWidget *>(object);
    if (event->type() != QEvent::Show || !widget || !widget->isWindow() || widget->property("nexusChrome").toBool() ||
        (!qobject_cast<QMainWindow *>(widget) && !qobject_cast<QDialog *>(widget)) || widget->windowFlags().testFlag(Qt::FramelessWindowHint))
        return QObject::eventFilter(object, event);
    // Never hide/recreate file pickers or standard dialogs during Show. Native
    // dialog helpers can interpret that as cancellation and close immediately.
    if (qobject_cast<QFileDialog *>(widget) || qobject_cast<QMessageBox *>(widget))
        return QObject::eventFilter(object, event);
    if (!qobject_cast<QMainWindow *>(widget) && !qobject_cast<QVBoxLayout *>(widget->layout()))
        return QObject::eventFilter(object, event);
    widget->setProperty("nexusChrome", true);
    const auto geometry = widget->geometry();
    const auto state = widget->windowState();
    widget->setWindowFlag(Qt::FramelessWindowHint, true);
    auto *bar = new TitleBar(widget);
    if (auto *main = qobject_cast<QMainWindow *>(widget)) {
        main->setMenuWidget(bar);
    } else if (auto *layout = qobject_cast<QVBoxLayout *>(widget->layout())) {
        layout->insertWidget(0, bar);
        auto *grip = new QSizeGrip(widget); layout->addWidget(grip, 0, Qt::AlignRight);
    } else {
        // Standard message/file dialogs can use grid layouts; retain their native
        // frame rather than hiding the only close/move affordance.
        widget->setWindowFlag(Qt::FramelessWindowHint, false); delete bar;
    }
    widget->setGeometry(geometry); widget->setWindowState(state); widget->show();
    return QObject::eventFilter(object, event);
}
