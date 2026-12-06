#pragma once

#include "keymap.h"

#include <QJsonArray>
#include <QJsonObject>
#include <QString>
#include <QStringList>

// Import and export of `.cfg` control-scheme profiles.
//
// The studio keeps its own `KeymapProfile` model, which is smaller and typed.
// This header is the seam between that model and the `.cfg` document: import
// converts a scheme into a profile, export converts a profile back into a
// scheme. Nothing here replaces the studio's own format -- `loadKeymapProfile`
// and `saveKeymapProfile` stay the native path -- and a `.cfg` opened and saved
// again keeps every field this build understands.
//
// The document itself is described in `rust/nexus-keymapper`, which is the
// reference implementation and the one the runtime uses. This is the editor's
// side of the same format.

/// One control as the editor sees it: the profile model plus what `.cfg` carries
/// that the model has no field for.
struct CfgControl {
    QString kind;              // "Pan", "Tap", "TapRepeat", "Dpad", "Script".
    int key = 0;               // Primary binding, in the studio's key encoding.
    double x = 0.0;            // Percent, 0..100.
    double y = 0.0;            // Percent, 0..100.
    bool showOnOverlay = true;
    bool visibleInOverlay = true;
    QString enableCondition;   // Empty means always enabled.
    QString guidanceCategory;  // "Basic controls", "Combat", "MISC", or empty.
    QString label;             // Overlay caption, from Guidance.

    // Kind-specific values, kept as the document wrote them so an untouched
    // control exports byte-for-byte. `extra` holds every field this build does
    // not interpret.
    QJsonObject extra;
};

/// The document's minimum parser version: a `.cfg` written for a newer reader
/// than this one is refused rather than half-read.
///
/// The format declares two versions, not one. The player this editor's files are
/// meant for reports both `ParserVersion` and `MinParserVersion`, and a document
/// whose floor is above the reader's ceiling must not be loaded -- the fields it
/// depends on are precisely the ones this reader cannot see.
constexpr int kCfgMaxParserVersion = 17;
constexpr int kCfgMinParserVersion = 1;

/// A whole `.cfg` scheme, flattened for the editor.
struct CfgScheme {
    QString name;
    QString keyboardLayout;
    int parserVersion = 17;
    int minParserVersion = 1;
    QList<CfgControl> controls;
    QJsonArray images;         // Passed through untouched.
    QJsonObject strings;       // locale -> key -> value.
};

/// Read every control scheme in a `.cfg`. Fails only when the document is not a
/// `.cfg` at all; an unknown field or control type is preserved, not rejected.
bool loadCfg(const QString &path, QList<CfgScheme> *schemes, QString *error);

/// Write one scheme back out. `ParserVersion` defaults to 17.
bool saveCfg(const QString &path, const CfgScheme &scheme, QString *error);

/// Convert a scheme into the studio's profile, so the existing overlay, editors
/// and engine work on an imported `.cfg` unchanged.
KeymapProfile cfgToKeymapProfile(const CfgScheme &scheme);

/// The parts of an imported document that have no representation in the studio's
/// profile and therefore have to be handed back on export.
///
/// A `.cfg` carries more than controls: the template images that EnableCondition
/// and the overlay refer to, the localised `Strings`, the keyboard layout, and a
/// version floor. None of them appear in the studio, so an export that is given
/// only the controls silently deletes all of them -- which is what happened: the
/// fixture's Images and Strings came back empty.
struct CfgDocument {
    QJsonArray images;
    QJsonObject strings;
    QString keyboardLayout;
    int parserVersion = kCfgMaxParserVersion;
    int minParserVersion = kCfgMinParserVersion;

    /// Capture everything except the controls from a loaded scheme.
    static CfgDocument fromScheme(const CfgScheme &scheme);
};

/// Convert the studio's profile into a scheme for export. Controls keep their
/// original `extra` when the profile was imported, and `document` -- when given
/// -- restores the fields that live outside the control list.
CfgScheme keymapProfileToCfg(const KeymapProfile &profile,
                             const QList<CfgControl> &original = {},
                             const CfgDocument *document = nullptr);

/// True when `text` is a bare key name or a `" + "` combo this build knows, e.g.
/// `F1`, `MouseXButton2`, `GamepadLeftShoulder + GamepadDpadUp`.
bool isCfgKeyBinding(const QString &text);

/// The `.cfg` spelling of a studio key, or an empty string for "no key".
QString cfgKeyName(int studioKey);

/// The studio key for a `.cfg` key name, or 0 when it is not a binding.
int cfgKeyFromName(const QString &name);
