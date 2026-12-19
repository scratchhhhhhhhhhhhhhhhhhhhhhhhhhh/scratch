#include "keymapcfg.h"

#include <QFile>
#include <QFileInfo>
#include <QHash>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonParseError>
#include <QSaveFile>
#include <QtMath>
#include <algorithm>

namespace {

// The field names are the format; they are spelled out rather than built from
// fragments so a reader can compare them with the document itself.
const char *kType = "$type";
const char *kBluestacks = "Bluestacks";
const char *kNexus = "Nexus";

QString typeTag(const QString &kind) {
    return QString::fromLatin1(kind.toUtf8()) + QStringLiteral(", ") + QString::fromLatin1(kBluestacks);
}

/// The kind half of a `"Kind, Application"` tag, tolerating either suffix and a
/// bare kind. Unknown application names are accepted: the suffix names the
/// writer, not the format.
QString typeKind(const QString &tag) {
    const int comma = tag.indexOf(QLatin1Char(','));
    return (comma < 0 ? tag : tag.left(comma)).trimmed();
}

QString readString(const QJsonObject &o, const char *name, const QString &fallback = {}) {
    const auto v = o.value(QLatin1String(name));
    return v.isString() ? v.toString() : fallback;
}

double readDouble(const QJsonObject &o, const char *name, double fallback) {
    const auto v = o.value(QLatin1String(name));
    return v.isDouble() ? v.toDouble() : fallback;
}

bool readBool(const QJsonObject &o, const char *name, bool fallback) {
    const auto v = o.value(QLatin1String(name));
    return v.isBool() ? v.toBool() : fallback;
}

/// Every field of `o` that the profile model does not interpret, so export can
/// put it back. `known` is the set of names this build reads for that kind.
/// The key fields `saveCfg` writes itself, whatever the control kind.
///
/// A field the writer regenerates must not also be carried in `extra`: after a
/// save, the writer emits `Key` even for a kind that never had one, and the next
/// load would then preserve it while the original document did not have it --
/// so the round trip grew a field. The exception is a combined binding, which
/// the writer cannot regenerate from a single key and which is carried in `extra`
/// on purpose.
bool isWrittenKeyField(const QJsonObject &o, const QString &name) {
    if (name != QStringLiteral("Key") && name != QStringLiteral("KeyUp") &&
        name != QStringLiteral("KeyStartStop")) {
        return false;
    }
    const auto value = o.value(name);
    return !(value.isString() && value.toString().contains(QStringLiteral(" + ")));
}

QJsonObject remainder(const QJsonObject &o, const QStringList &known) {
    QJsonObject out;
    for (auto it = o.begin(); it != o.end(); ++it) {
        if (known.contains(it.key())) continue;
        if (isWrittenKeyField(o, it.key())) continue;
        out.insert(it.key(), it.value());
    }
    return out;
}

// The fields `loadCfg` reads into a member, and nothing else.
//
// This list is what `remainder()` subtracts, so naming a field here is a claim
// that the loader keeps it. It did not: it named every field each control kind
// could carry -- KeySuspend, LookAroundX, LButtonX, Sensitivity, Tweaks,
// XRadius, Count, Delay, Commands and two dozen more -- while reading only the
// few below into a member, so `remainder()` discarded all of them and a control
// came back from a load/save round trip as a skeleton. Everything not named here
// is preserved verbatim in `extra`, which is what re-export writes.
const QStringList kBaseFields{
    QStringLiteral("$type"), QStringLiteral("X"), QStringLiteral("Y"),
    QStringLiteral("ShowOnOverlay"), QStringLiteral("IsVisibleInOverlay"),
    QStringLiteral("EnableCondition"), QStringLiteral("GuidanceCategory"),
};

/// The one binding field of each kind, which the loader decodes into `key`.
/// A combined binding is not decodable and stays in `extra` instead.
QStringList knownFields(const QString &kind) {
    QStringList fields = kBaseFields;
    if (kind == QStringLiteral("Dpad")) {
        fields << QStringLiteral("KeyUp");
    } else if (kind == QStringLiteral("Pan")) {
        fields << QStringLiteral("KeyStartStop");
    } else {
        fields << QStringLiteral("Key");
    }
    return fields;
}

/// Keep the document's own number unless the studio actually moved it.
///
/// The model stores a fraction of the screen and the document stores a
/// percentage, so an untouched control still makes the trip x/100*100, which is
/// not always bit-exact. Writing the result back would change the file for no
/// reason and would show up as a spurious edit.
double keepUnlessMoved(double original, double moved) {
    return std::abs(original - moved) > 1e-9 ? moved : original;
}

double clampPercent(double value) {
    if (!std::isfinite(value)) return 0.0;
    return qBound(0.0, value, 100.0);
}

} // namespace

bool isCfgKeyBinding(const QString &text) {
    const QString t = text.trimmed();
    if (t.isEmpty()) return true; // The empty binding means "no key".
    const auto parts = t.split(QStringLiteral(" + "));
    for (const auto &part : parts) {
        // Every part has to name a key this build knows. `0` comes back for an
        // unknown name, which is also what an empty part would be; both are a
        // malformed combo, and an empty string was handled above.
        if (cfgKeyFromName(part.trimmed()) == 0) return false;
    }
    return true;
}

QString cfgKeyName(int studioKey) {
    if (studioKey == 0) return QString();
    // Gamepad buttons are a fixed, small set, and a name is the only thing a
    // `.cfg` can carry, so the reverse table is spelled out rather than derived.
    static const QHash<int, QString> gamepad{
        {0x200, QStringLiteral("GamepadA")},
        {0x201, QStringLiteral("GamepadB")},
        {0x202, QStringLiteral("GamepadX")},
        {0x203, QStringLiteral("GamepadY")},
        {0x204, QStringLiteral("GamepadLeftShoulder")},
        {0x205, QStringLiteral("GamepadRightShoulder")},
        {0x206, QStringLiteral("GamepadLeftTrigger")},
        {0x207, QStringLiteral("GamepadRightTrigger")},
        {0x208, QStringLiteral("GamepadDpadUp")},
        {0x209, QStringLiteral("GamepadDpadDown")},
        {0x20a, QStringLiteral("GamepadDpadLeft")},
        {0x20b, QStringLiteral("GamepadDpadRight")},
        {0x20c, QStringLiteral("GamepadStart")},
        {0x20d, QStringLiteral("GamepadBack")},
        {0x20e, QStringLiteral("GamepadLeftStick")},
        {0x20f, QStringLiteral("GamepadRightStick")},
        {0x210, QStringLiteral("GamepadLeftStickUp")},
        {0x211, QStringLiteral("GamepadLeftStickDown")},
        {0x212, QStringLiteral("GamepadLeftStickLeft")},
        {0x213, QStringLiteral("GamepadLeftStickRight")},
        {0x214, QStringLiteral("GamepadRightStickUp")},
        {0x215, QStringLiteral("GamepadRightStickDown")},
        {0x216, QStringLiteral("GamepadRightStickLeft")},
        {0x217, QStringLiteral("GamepadRightStickRight")},
    };
    if (const auto it = gamepad.constFind(studioKey); it != gamepad.cend()) return it.value();
    if (studioKey >= 'A' && studioKey <= 'Z') return QString(QChar(studioKey));
    if (studioKey >= '0' && studioKey <= '9') return QString(QChar(studioKey));
    if (studioKey >= 0x70 && studioKey <= 0x7B) {
        return QStringLiteral("F%1").arg(studioKey - 0x70 + 1);
    }
    if (studioKey >= 0x60 && studioKey <= 0x69) {
        return QStringLiteral("Num%1").arg(studioKey - 0x60);
    }
    switch (studioKey) {
    case 0x08: return QStringLiteral("Backspace");
    case 0x09: return QStringLiteral("Tab");
    case 0x0D: return QStringLiteral("Enter");
    case 0x10: return QStringLiteral("Shift");
    case 0x11: return QStringLiteral("Ctrl");
    case 0x12: return QStringLiteral("Alt");
    case 0x14: return QStringLiteral("CapsLock");
    case 0x20: return QStringLiteral("Space");
    case 0x1B: return QStringLiteral("Escape");
    case 0x5B: return QStringLiteral("Win");
    case 0xBA: return QStringLiteral("Oem1");      // ';'
    case 0xBB: return QStringLiteral("OemPlus");   // '='
    case 0xBC: return QStringLiteral("OemComma");  // ','
    case 0xBD: return QStringLiteral("OemMinus");  // '-'
    case 0xBE: return QStringLiteral("OemPeriod"); // '.'
    case 0xBF: return QStringLiteral("Oem2");      // '/'
    case 0xC0: return QStringLiteral("Oem3");      // '`'
    case 0xDB: return QStringLiteral("Oem4");      // '['
    case 0xDC: return QStringLiteral("Oem5");      // '\\'
    case 0xDD: return QStringLiteral("Oem6");      // ']'
    case 0xDE: return QStringLiteral("Oem7");      // '\''
    case MouseLeftButton: return QStringLiteral("MouseLButton");
    case MouseRightButton: return QStringLiteral("MouseRButton");
    case MouseMiddleButton: return QStringLiteral("MouseMButton");
    case MouseX1Button: return QStringLiteral("MouseXButton1");
    case MouseX2Button: return QStringLiteral("MouseXButton2");
    default: return QString();
    }
}

int cfgKeyFromName(const QString &name) {
    const QString t = name.trimmed();
    if (t.isEmpty()) return 0;
    if (t.size() == 1) {
        const QChar c = t.at(0).toUpper();
        if (c.isLetterOrNumber()) return c.unicode();
    }
    static const QHash<QString, int> named{
        {QStringLiteral("Backspace"), 0x08},
        {QStringLiteral("Tab"), 0x09},
        {QStringLiteral("Enter"), 0x0D},
        {QStringLiteral("Return"), 0x0D},
        {QStringLiteral("Shift"), 0x10},
        {QStringLiteral("Ctrl"), 0x11},
        {QStringLiteral("Control"), 0x11},
        {QStringLiteral("Alt"), 0x12},
        {QStringLiteral("CapsLock"), 0x14},
        {QStringLiteral("Space"), 0x20},
        {QStringLiteral("Escape"), 0x1B},
        {QStringLiteral("Esc"), 0x1B},
        {QStringLiteral("Win"), 0x5B},
        {QStringLiteral("Meta"), 0x5B},
        {QStringLiteral("Oem1"), 0xBA},
        {QStringLiteral("OemPlus"), 0xBB},
        {QStringLiteral("OemComma"), 0xBC},
        {QStringLiteral("OemMinus"), 0xBD},
        {QStringLiteral("OemPeriod"), 0xBE},
        {QStringLiteral("Oem2"), 0xBF},
        {QStringLiteral("Oem3"), 0xC0},
        {QStringLiteral("Oem4"), 0xDB},
        {QStringLiteral("Oem5"), 0xDC},
        {QStringLiteral("Oem6"), 0xDD},
        {QStringLiteral("Oem7"), 0xDE},
        {QStringLiteral("MouseLButton"), MouseLeftButton},
        {QStringLiteral("MouseLeftButton"), MouseLeftButton},
        {QStringLiteral("MouseRButton"), MouseRightButton},
        {QStringLiteral("MouseRightButton"), MouseRightButton},
        {QStringLiteral("MouseMButton"), MouseMiddleButton},
        {QStringLiteral("MouseMiddleButton"), MouseMiddleButton},
        {QStringLiteral("MouseXButton1"), MouseX1Button},
        {QStringLiteral("MouseXButton2"), MouseX2Button},
        // Gamepad names. A `.cfg` from a real profile binds them -- the fixture's
        // script is "GamepadLeftShoulder + GamepadDpadUp" -- and without these
        // the whole binding was reported invalid, so the pad binding could not be
        // typed, validated or round tripped. The values are DirectInput button
        // codes past the mouse range, kept clear of the Win32 virtual keys the
        // rest of this table uses.
        {QStringLiteral("GamepadA"), 0x200},
        {QStringLiteral("GamepadB"), 0x201},
        {QStringLiteral("GamepadX"), 0x202},
        {QStringLiteral("GamepadY"), 0x203},
        {QStringLiteral("GamepadLeftShoulder"), 0x204},
        {QStringLiteral("GamepadRightShoulder"), 0x205},
        {QStringLiteral("GamepadLeftTrigger"), 0x206},
        {QStringLiteral("GamepadRightTrigger"), 0x207},
        {QStringLiteral("GamepadDpadUp"), 0x208},
        {QStringLiteral("GamepadDpadDown"), 0x209},
        {QStringLiteral("GamepadDpadLeft"), 0x20a},
        {QStringLiteral("GamepadDpadRight"), 0x20b},
        {QStringLiteral("GamepadStart"), 0x20c},
        {QStringLiteral("GamepadBack"), 0x20d},
        {QStringLiteral("GamepadLeftStick"), 0x20e},
        {QStringLiteral("GamepadRightStick"), 0x20f},
        {QStringLiteral("GamepadLeftStickUp"), 0x210},
        {QStringLiteral("GamepadLeftStickDown"), 0x211},
        {QStringLiteral("GamepadLeftStickLeft"), 0x212},
        {QStringLiteral("GamepadLeftStickRight"), 0x213},
        {QStringLiteral("GamepadRightStickUp"), 0x214},
        {QStringLiteral("GamepadRightStickDown"), 0x215},
        {QStringLiteral("GamepadRightStickLeft"), 0x216},
        {QStringLiteral("GamepadRightStickRight"), 0x217},
    };
    const auto it = named.constFind(t);
    if (it != named.cend()) return it.value();
    // Function and numpad keys are regular: F1..F12, Num0..Num9.
    if (t.size() >= 2 && (t.at(0) == QLatin1Char('F') || t.at(0) == QLatin1Char('f'))) {
        bool ok = false;
        const int n = t.mid(1).toInt(&ok);
        if (ok && n >= 1 && n <= 12) return 0x70 + n - 1;
    }
    if (t.startsWith(QStringLiteral("Num"), Qt::CaseInsensitive)) {
        bool ok = false;
        const int n = t.mid(3).toInt(&ok);
        if (ok && n >= 0 && n <= 9) return 0x60 + n;
    }
    return 0;
}

bool loadCfg(const QString &path, QList<CfgScheme> *schemes, QString *error) {
    QFile f(path);
    if (!f.open(QIODevice::ReadOnly)) {
        if (error) *error = f.errorString();
        return false;
    }
    // A profile with fifty controls and their guidance is a few hundred KiB;
    // this bound rejects a wrong file instead of parsing it.
    if (f.size() > 8 * 1024 * 1024) {
        if (error) *error = QStringLiteral("That file is too large to be a keymap.");
        return false;
    }
    QJsonParseError parse;
    const auto doc = QJsonDocument::fromJson(f.readAll(), &parse);
    if (parse.error != QJsonParseError::NoError || !doc.isObject()) {
        if (error) *error = QStringLiteral("Invalid keymap document.");
        return false;
    }
    const auto root = doc.object();
    const auto list = root.value(QStringLiteral("ControlSchemes"));
    if (!list.isArray()) {
        if (error) *error = QStringLiteral("That file has no control schemes.");
        return false;
    }
    const auto metaData = root.value(QStringLiteral("MetaData")).toObject();
    const int version = metaData.value(QStringLiteral("ParserVersion")).toString().toInt();
    // `MinParserVersion`, when present, is the version below which this document
    // must not be read at all. A file that asks for more than this build knows is
    // refused by name, rather than loaded with the fields it cares about silently
    // missing -- which is the failure mode that shows up later as a lost binding.
    const int minVersion = metaData.value(QStringLiteral("MinParserVersion")).toString().toInt();
    if (minVersion > kCfgMaxParserVersion) {
        if (error) {
            *error = QStringLiteral("This keymap needs parser version %1; this build reads up to %2.")
                         .arg(minVersion)
                         .arg(kCfgMaxParserVersion);
        }
        return false;
    }
    QList<CfgScheme> loaded;
    for (const auto &entry : list.toArray()) {
        if (!entry.isObject()) continue;
        const auto o = entry.toObject();
        CfgScheme scheme;
        scheme.name = readString(o, "Name", QStringLiteral("Imported"));
        scheme.keyboardLayout = readString(o, "KeyboardLayout");
        scheme.parserVersion = version > 0 ? version : kCfgMaxParserVersion;
        scheme.minParserVersion = minVersion > 0 ? minVersion : kCfgMinParserVersion;
        scheme.images = o.value(QStringLiteral("Images")).toArray();
        // `Strings` is a document-level table of localised captions, keyed by
        // locale. It was never read, so every export wrote the empty default in
        // its place and the file lost its own text.
        scheme.strings = root.value(QStringLiteral("Strings")).toObject();
        const auto controls = o.value(QStringLiteral("GameControls")).toArray();
        for (const auto &c : controls) {
            if (!c.isObject()) continue;
            const auto co = c.toObject();
            const QString kind = typeKind(readString(co, "$type"));
            if (kind.isEmpty()) continue;
            CfgControl control;
            control.kind = kind;
            control.x = readDouble(co, "X", 0.0);
            control.y = readDouble(co, "Y", 0.0);
            control.showOnOverlay = readBool(co, "ShowOnOverlay", true);
            control.visibleInOverlay = readBool(co, "IsVisibleInOverlay", true);
            control.enableCondition = readString(co, "EnableCondition");
            control.guidanceCategory = readString(co, "GuidanceCategory");
            const auto guidance = co.value(QStringLiteral("Guidance")).toObject();
            control.label = readString(guidance, "KeyAction", readString(guidance, "Key"));
            // `key` is one key in the studio's encoding, so a combined binding
            // ("A + B") cannot live in it: cfgKeyFromName returns 0 for the
            // whole string. Leaving it there lost the binding entirely, because
            // export then wrote an empty Key back. The combined text is kept
            // verbatim in `extra`, which is what re-export writes.
            const bool isDpadKey = kind == QStringLiteral("Dpad");
            const bool isPanKey = kind == QStringLiteral("Pan");
            const QString keyText = readString(co, isDpadKey ? "KeyUp" : (isPanKey ? "KeyStartStop" : "Key"));
            if (keyText.contains(QStringLiteral(" + "))) {
                control.key = 0;
                control.extra = remainder(co, knownFields(kind));
                control.extra.insert(isDpadKey ? QStringLiteral("KeyUp")
                                     : isPanKey ? QStringLiteral("KeyStartStop")
                                                : QStringLiteral("Key"),
                                    keyText);
            } else {
                control.key = cfgKeyFromName(keyText);
                control.extra = remainder(co, knownFields(kind));
            }
            scheme.controls.append(control);
        }
        loaded.append(scheme);
    }
    if (loaded.isEmpty()) {
        if (error) *error = QStringLiteral("That file has no control schemes.");
        return false;
    }
    *schemes = loaded;
    return true;
}

bool saveCfg(const QString &path, const CfgScheme &scheme, QString *error) {
    QJsonArray controls;
    for (const auto &c : scheme.controls) {
        QJsonObject o = c.extra; // Start from what was preserved, then set ours.
        o.insert(QString::fromLatin1(kType), typeTag(c.kind));
        o.insert(QStringLiteral("X"), clampPercent(c.x));
        o.insert(QStringLiteral("Y"), clampPercent(c.y));
        o.insert(QStringLiteral("ShowOnOverlay"), c.showOnOverlay);
        o.insert(QStringLiteral("IsVisibleInOverlay"), c.visibleInOverlay);
        o.insert(QStringLiteral("EnableCondition"), c.enableCondition);
        if (!c.guidanceCategory.isEmpty()) {
            o.insert(QStringLiteral("GuidanceCategory"), c.guidanceCategory);
        }
        // The key field differs by kind: a pad is driven by four of them and a
        // shooting-mode control by its toggle.
        const QString keyName = cfgKeyName(c.key);
        if (c.kind == QStringLiteral("Dpad")) {
            if (!keyName.isEmpty()) o.insert(QStringLiteral("KeyUp"), keyName);
        } else if (c.kind == QStringLiteral("Pan")) {
            // The imported binding may be a combination, which lives in `extra`
            // rather than in `key`. Writing an empty string over it would delete
            // the only copy of it.
            if (!keyName.isEmpty() || !c.extra.contains(QStringLiteral("KeyStartStop"))) {
                o.insert(QStringLiteral("KeyStartStop"), keyName);
            }
        } else if (!keyName.isEmpty() || !c.extra.contains(QStringLiteral("Key"))) {
            // Same rule as KeyStartStop: a combined binding is carried in
            // `extra`, so an empty `key` must not overwrite it.
            o.insert(QStringLiteral("Key"), keyName);
        }
        // `Guidance` is the author's own object and arrives complete in
        // `extra`; the label only fills in a caption when the imported object
        // had none. Never build it from `label` alone -- that is how the rest of
        // a real profile's Guidance ("Sensitivity", "SensitivityRatioY") was
        // lost on export.
        if (!c.label.isEmpty()) {
            QJsonObject guidance = o.value(QStringLiteral("Guidance")).toObject();
            if (!guidance.contains(QStringLiteral("Key")) &&
                !guidance.contains(QStringLiteral("KeyAction"))) {
                guidance.insert(QStringLiteral("Key"), c.label);
                o.insert(QStringLiteral("Guidance"), guidance);
            }
        }
        controls.append(o);
    }
    const QJsonObject schemeObj{
        {QStringLiteral("Name"), scheme.name},
        {QStringLiteral("BuiltIn"), false},
        {QStringLiteral("Selected"), true},
        {QStringLiteral("IsBookMarked"), false},
        {QStringLiteral("IsCategoryVisible"), true},
        {QStringLiteral("KeyboardLayout"), scheme.keyboardLayout},
        {QStringLiteral("GameControls"), controls},
        {QStringLiteral("Images"), scheme.images},
    };
    QJsonObject root{
        {QStringLiteral("MetaData"),
         QJsonObject{{QStringLiteral("ParserVersion"), QString::number(scheme.parserVersion)},
                    // Written together: a reader that only honours the floor would
                    // otherwise treat this document as readable by anything at all.
                    {QStringLiteral("MinParserVersion"), QString::number(scheme.minParserVersion)}}},
        {QStringLiteral("ControlSchemes"), QJsonArray{schemeObj}},
        {QStringLiteral("Strings"), scheme.strings.isEmpty()
                                        ? QJsonObject{{QStringLiteral("en-US"), QJsonObject{}}}
                                        : scheme.strings},
    };
    QSaveFile f(path);
    if (!f.open(QIODevice::WriteOnly)) {
        if (error) *error = f.errorString();
        return false;
    }
    f.write(QJsonDocument(root).toJson(QJsonDocument::Indented));
    if (!f.commit()) {
        if (error) *error = f.errorString();
        return false;
    }
    return true;
}

KeymapProfile cfgToKeymapProfile(const CfgScheme &scheme) {
    KeymapProfile profile;
    profile.name = scheme.name.isEmpty() ? QStringLiteral("Imported") : scheme.name;
    for (const auto &c : scheme.controls) {
        // `.cfg` positions are percentages of the screen; the studio's model is
        // a 0..1 fraction, so this is the one place the scale changes.
        const double fx = clampPercent(c.x) / 100.0;
        const double fy = clampPercent(c.y) / 100.0;
        if (c.kind == QStringLiteral("Pan")) {
            profile.aim.enabled = true;
            profile.aim.anchorX = fx;
            profile.aim.anchorY = fy;
            profile.aim.sensitivityX = c.extra.value(QStringLiteral("Sensitivity")).toDouble(1.0);
            profile.aim.sensitivityY = profile.aim.sensitivityX *
                c.extra.value(QStringLiteral("SensitivityRatioY")).toDouble(1.0);
            profile.aim.toggleKey = c.key;
            profile.aim.showOverlay = c.showOnOverlay;
        } else if (c.kind == QStringLiteral("Tap") || c.kind == QStringLiteral("TapRepeat")) {
            KeyBinding b;
            b.key = c.key;
            b.x = fx;
            b.y = fy;
            b.showOverlay = c.showOnOverlay;
            b.label = c.label;
            b.repeat = c.kind == QStringLiteral("TapRepeat");
            b.visibleInOverlay = c.visibleInOverlay;
            b.enableCondition = c.enableCondition;
            const int delay = c.extra.value(QStringLiteral("Delay")).toInt(0);
            // A zero delay means "as fast as the frame rate allows" -- that is
            // autofire, and it is what a real profile uses (the fixture's
            // TapRepeat is Delay 0 with Count 99999). The clamp below is for the
            // studio's editor spin box, which cannot show 0, and it was being
            // applied on import: a Delay of 0 came back as 25, so opening and
            // saving an autofire control multiplied its interval by twenty-five
            // and turned a held trigger into a 40 Hz one. The document's own
            // value is kept in `extra` and the export writes that back, so the
            // file is unchanged while the editor still has a number to show.
            if (b.repeat) b.intervalMs = delay > 0 ? qBound(25, delay, 5000) : 0;
            profile.taps.append(b);
        } else if (c.kind == QStringLiteral("Dpad")) {
            DpadControl d;
            d.x = fx;
            d.y = fy;
            // The loader decodes a pad's up key into `key`, because that is the
            // one binding field it shares with every other kind, and
            // knownFields("Dpad") therefore keeps "KeyUp" *out* of `extra`.
            // Reading it back from `extra` alone found nothing and left the
            // studio's forward key unbound on every import; the other three
            // directions live only in `extra`, which is why they worked.
            const int upFromDocument = cfgKeyFromName(c.extra.value(QStringLiteral("KeyUp")).toString());
            d.keyUp = upFromDocument != 0 ? upFromDocument : c.key;
            d.keyDown = cfgKeyFromName(c.extra.value(QStringLiteral("KeyDown")).toString());
            d.keyLeft = cfgKeyFromName(c.extra.value(QStringLiteral("KeyLeft")).toString());
            d.keyRight = cfgKeyFromName(c.extra.value(QStringLiteral("KeyRight")).toString());
            d.sprintKey = cfgKeyFromName(c.extra.value(QStringLiteral("KeySpeedModifier1")).toString());
            d.sprintMultiplier = c.extra.value(QStringLiteral("XRadius1")).toDouble(0.0) > 0.0
                ? c.extra.value(QStringLiteral("XRadius1")).toDouble() /
                      qMax(0.01, c.extra.value(QStringLiteral("XRadius")).toDouble(10.0))
                : d.sprintMultiplier;
            d.radius = qBound(0.02, c.extra.value(QStringLiteral("XRadius")).toDouble(10.0) / 100.0, 0.5);
            d.showOverlay = c.showOnOverlay;
            if (!c.label.isEmpty()) d.label = c.label;
            profile.dpads.append(d);
        } else if (c.kind == QStringLiteral("Script")) {
            ScriptControl s;
            s.key = c.key;
            s.x = fx;
            s.y = fy;
            s.showOverlay = c.showOnOverlay;
            if (!c.label.isEmpty()) s.label = c.label;
            QStringList lines;
            for (const auto &command : c.extra.value(QStringLiteral("Commands")).toArray()) {
                lines << command.toString();
            }
            if (!lines.isEmpty()) s.scriptText = lines.join(QLatin1Char('\n'));
            profile.scripts.append(s);
        }
        // Any other kind is dropped from the profile but stays in the scheme the
        // editor holds, so saving does not lose it.
    }
    return profile;
}

CfgDocument CfgDocument::fromScheme(const CfgScheme &scheme) {
    CfgDocument document;
    document.images = scheme.images;
    document.strings = scheme.strings;
    document.keyboardLayout = scheme.keyboardLayout;
    document.parserVersion = scheme.parserVersion;
    document.minParserVersion = scheme.minParserVersion;
    return document;
}

CfgScheme keymapProfileToCfg(const KeymapProfile &profile, const QList<CfgControl> &original,
                             const CfgDocument *document) {
    CfgScheme scheme;
    // The document keeps the user's own scheme name: sanitizeSchemeName strips
    // characters that are illegal in a *file name*, and a name like "Free Fire
    // 1.2" is perfectly valid inside the document.
    scheme.name = profile.name.trimmed();
    if (scheme.name.isEmpty()) scheme.name = QStringLiteral("Default");
    scheme.parserVersion = kCfgMaxParserVersion;
    // Everything outside the control list is the imported document's, not ours
    // to invent: template images and strings are referred to by name from the
    // controls, so dropping them leaves conditions that can never match.
    if (document) {
        scheme.images = document->images;
        scheme.strings = document->strings;
        scheme.keyboardLayout = document->keyboardLayout;
        scheme.parserVersion = document->parserVersion > 0 ? document->parserVersion
                                                           : kCfgMaxParserVersion;
        scheme.minParserVersion = document->minParserVersion > 0 ? document->minParserVersion
                                                                 : kCfgMinParserVersion;
    }

    // Controls are paired by kind and position: the i-th tap of the profile
    // updates the i-th tap of the imported document, so an edit in the studio
    // reaches the file while any field the studio does not model is untouched.
    // Originals beyond the profile's count (a kind this build cannot represent,
    // or a control the engine dropped) are kept exactly as imported.
    int tapIndex = 0, padIndex = 0, scriptIndex = 0;
    bool panUpdated = false;
    for (const auto &imported : original) {
        CfgControl c = imported;
        if (c.kind == QStringLiteral("Pan")) {
            if (!panUpdated) {
                c.x = keepUnlessMoved(c.x, profile.aim.anchorX * 100.0);
                c.y = keepUnlessMoved(c.y, profile.aim.anchorY * 100.0);
                c.key = profile.aim.toggleKey;
                c.showOnOverlay = profile.aim.showOverlay;
                // `extra` already holds this .cfg's own values for the fields the
                // studio models but does not keep in a member of their own.
                // Clearing them before writing stops one field being written
                // twice, which is not a value the format allows.
                //
                // `Tweaks` is deliberately not in this list. It is the response
                // curve -- "{\"CurveY\":0.85}" in a real profile -- and the
                // studio has no member for it, so removing it deleted the user's
                // aiming curve from their file on every export while nothing put
                // it back. A field this editor does not model is exactly the
                // kind that has to survive untouched.
                const double importedGain =
                    c.extra.value(QStringLiteral("SensitivityRatioY")).toDouble(1.0);
                c.extra.remove(QStringLiteral("Sensitivity"));
                c.extra.remove(QStringLiteral("SensitivityRatioY"));
                c.extra.insert(QStringLiteral("Sensitivity"), profile.aim.sensitivityX);
                const double gain = profile.aim.sensitivityX > 0.0
                                        ? profile.aim.sensitivityY / profile.aim.sensitivityX
                                        : 1.0;
                // The studio keeps Y as an absolute product, so deriving the
                // ratio back from it is not bit-exact: 1.35 * 0.92 returns as
                // 0.9200000000000002 and would show up as an edit nobody made.
                // Same rule as keepUnlessMoved: keep the document's own number
                // while it still says the same thing.
                c.extra.insert(QStringLiteral("SensitivityRatioY"),
                               std::abs(importedGain - gain) < 1e-9 ? importedGain : gain);
                panUpdated = true;
            }
        } else if (c.kind == QStringLiteral("Tap") || c.kind == QStringLiteral("TapRepeat")) {
            if (tapIndex < profile.taps.size()) {
                const auto &b = profile.taps.at(tapIndex++);
                c.x = keepUnlessMoved(c.x, b.x * 100.0);
                c.y = keepUnlessMoved(c.y, b.y * 100.0);
                c.key = b.key;
                c.showOnOverlay = b.showOverlay;
                c.label = b.label;
                // A binding the studio calls repeating is exported as one; the
                // reverse flip is left alone because a TapRepeat cannot become
                // a Tap without losing its count and delay.
                if (b.repeat && c.kind == QStringLiteral("Tap")) {
                    c.kind = QStringLiteral("TapRepeat");
                    for (const char *field : {"Count", "RepeatUntilKeyUp", "Delay"}) {
                        c.extra.remove(QLatin1String(field));
                    }
                    c.extra.insert(QStringLiteral("Count"), 1);
                    c.extra.insert(QStringLiteral("RepeatUntilKeyUp"), true);
                    // A TapRepeat without a Delay is not the shape the format
                    // writes, and removing it above left the converted control
                    // with none at all.
                    c.extra.insert(QStringLiteral("Delay"), b.intervalMs);
                }
                if (b.repeat) {
                    // Only replace the document's Delay when the editor actually
                    // changed it. `intervalMs` is a display value -- clamped to
                    // at least 25 and holding 0 for "every frame" -- so writing
                    // it back unconditionally re-encoded 0 as 25 on every save.
                    const int original = c.extra.value(QStringLiteral("Delay")).toInt(b.intervalMs);
                    if (b.intervalMs != original &&
                        !(b.intervalMs == 0 || original == 0)) {
                        c.extra.remove(QStringLiteral("Delay"));
                        c.extra.insert(QStringLiteral("Delay"), b.intervalMs);
                    }
                }
            }
        } else if (c.kind == QStringLiteral("Dpad")) {
            if (padIndex < profile.dpads.size()) {
                const auto &d = profile.dpads.at(padIndex++);
                c.x = keepUnlessMoved(c.x, d.x * 100.0);
                c.y = keepUnlessMoved(c.y, d.y * 100.0);
                c.key = d.keyUp;
                c.showOnOverlay = d.showOverlay;
                c.label = d.label;
                for (const char *field : {"XRadius", "KeyDown", "KeyLeft", "KeyRight",
                                          "KeySpeedModifier1", "XRadius1"}) {
                    c.extra.remove(QLatin1String(field));
                }
                c.extra.insert(QStringLiteral("XRadius"), d.radius * 100.0);
                // `KeyUp` is written once, from `key`, by saveCfg; putting it in
                // `extra` as well wrote the same field twice into one object,
                // which is not a shape the format allows.
                c.extra.insert(QStringLiteral("KeyDown"), cfgKeyName(d.keyDown));
                c.extra.insert(QStringLiteral("KeyLeft"), cfgKeyName(d.keyLeft));
                c.extra.insert(QStringLiteral("KeyRight"), cfgKeyName(d.keyRight));
                if (d.sprintKey) {
                    c.extra.insert(QStringLiteral("KeySpeedModifier1"), cfgKeyName(d.sprintKey));
                    c.extra.insert(QStringLiteral("XRadius1"),
                                   d.radius * d.sprintMultiplier * 100.0);
                }
            }
        } else if (c.kind == QStringLiteral("Script")) {
            if (scriptIndex < profile.scripts.size()) {
                const auto &sc = profile.scripts.at(scriptIndex++);
                c.x = keepUnlessMoved(c.x, sc.x * 100.0);
                c.y = keepUnlessMoved(c.y, sc.y * 100.0);
                c.key = sc.key;
                c.showOnOverlay = sc.showOverlay;
                c.label = sc.label;
                c.extra.remove(QStringLiteral("Commands"));
                c.extra.insert(QStringLiteral("Commands"),
                               QJsonArray::fromStringList(sc.scriptText.split(QLatin1Char('\n'))));
            }
        }
        scheme.controls.append(c);
    }

    // Everything the profile has beyond what was imported is new.
    for (int i = tapIndex; i < profile.taps.size(); ++i) {
        const auto &b = profile.taps.at(i);
        CfgControl c;
        c.kind = b.repeat ? QStringLiteral("TapRepeat") : QStringLiteral("Tap");
        c.key = b.key;
        c.x = b.x * 100.0;
        c.y = b.y * 100.0;
        c.showOnOverlay = b.showOverlay;
        c.label = b.label;
        if (b.repeat) {
            c.extra.insert(QStringLiteral("Count"), 1);
            c.extra.insert(QStringLiteral("Delay"), b.intervalMs);
            c.extra.insert(QStringLiteral("RepeatUntilKeyUp"), true);
        }
        scheme.controls.append(c);
    }
    for (int i = padIndex; i < profile.dpads.size(); ++i) {
        const auto &d = profile.dpads.at(i);
        CfgControl c;
        c.kind = QStringLiteral("Dpad");
        c.key = d.keyUp;
        c.x = d.x * 100.0;
        c.y = d.y * 100.0;
        c.showOnOverlay = d.showOverlay;
        c.label = d.label;
        c.extra.insert(QStringLiteral("XRadius"), d.radius * 100.0);
        // Not KeyUp: `saveCfg` writes it from `key`, and writing it here too
        // means the same field twice in one object.
        c.extra.insert(QStringLiteral("KeyDown"), cfgKeyName(d.keyDown));
        c.extra.insert(QStringLiteral("KeyLeft"), cfgKeyName(d.keyLeft));
        c.extra.insert(QStringLiteral("KeyRight"), cfgKeyName(d.keyRight));
        scheme.controls.append(c);
    }
    for (int i = scriptIndex; i < profile.scripts.size(); ++i) {
        const auto &sc = profile.scripts.at(i);
        CfgControl c;
        c.kind = QStringLiteral("Script");
        c.key = sc.key;
        c.x = sc.x * 100.0;
        c.y = sc.y * 100.0;
        c.showOnOverlay = sc.showOverlay;
        c.label = sc.label;
        c.extra.insert(QStringLiteral("Commands"),
                       QJsonArray::fromStringList(sc.scriptText.split(QLatin1Char('\n'))));
        scheme.controls.append(c);
    }
    // A profile that had no Pan at all gains one only if the aim configuration
    // is switched on, so exporting a tap-only scheme does not invent a control.
    if (!panUpdated && profile.aim.enabled) {
        CfgControl c;
        c.kind = QStringLiteral("Pan");
        c.key = profile.aim.toggleKey;
        c.x = profile.aim.anchorX * 100.0;
        c.y = profile.aim.anchorY * 100.0;
        c.showOnOverlay = profile.aim.showOverlay;
        c.extra.insert(QStringLiteral("LookAroundX"), c.x);
        c.extra.insert(QStringLiteral("LookAroundY"), c.y);
        c.extra.insert(QStringLiteral("Sensitivity"), profile.aim.sensitivityX);
        scheme.controls.prepend(c);
    }
    return scheme;
}
