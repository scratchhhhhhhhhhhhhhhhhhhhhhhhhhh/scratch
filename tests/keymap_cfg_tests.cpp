#include "keymap.h"
#include "keymapcfg.h"

#include <QCoreApplication>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QTemporaryDir>
#include <algorithm>
#include <cmath>
#include <iostream>

#define TEST_FAIL(code) do { std::cerr << "keymap_cfg_tests failed at line " << __LINE__ << " (code " << code << ")\n"; return code; } while (false)

namespace {

// A document with the shapes the format uses: both tag spellings, a control
// kind this build does not model, and fields no editor here reads.
const char *kSample = R"({
  "MetaData": {"ParserVersion": "17"},
  "ControlSchemes": [{
    "Name": "Free Fire Custom",
    "BuiltIn": false,
    "Selected": true,
    "IsBookMarked": false,
    "IsCategoryVisible": true,
    "KeyboardLayout": "00000409",
    "GameControls": [
      {"$type": "Pan, Bluestacks", "X": 50.0, "Y": 50.0, "KeyStartStop": "F1",
       "KeySuspend": "V", "LookAroundX": 50.0, "LookAroundY": 50.0,
       "LButtonX": 34.0, "LButtonY": 62.0, "Sensitivity": 1.35,
       "SensitivityRatioY": 0.92, "ShowOnOverlay": true,
       "MouseAcceleration": false, "GamepadStick": "RightStick",
       "Guidance": {"KeyAction": "F1"}, "GuidanceCategory": "Basic controls",
       "IsVisibleInOverlay": true, "FuturePanField": 7},
      {"$type": "Tap, Nexus", "X": 78.5, "Y": 71.25, "Key": "1",
       "ShowOnOverlay": true, "Guidance": {"Key": "1"}, "GuidanceCategory": "Combat",
       "EnableCondition": "RShoot", "IsVisibleInOverlay": true},
      {"$type": "TapRepeat, Bluestacks", "X": 88.0, "Y": 40.0, "Key": "F2",
       "Count": 99999, "Delay": 0, "RepeatUntilKeyUp": true, "ShowOnOverlay": true},
      {"$type": "Dpad, Bluestacks", "X": 12.0, "Y": 72.0, "XRadius": 8.0,
       "KeyUp": "W", "KeyDown": "S", "KeyLeft": "A", "KeyRight": "D",
       "KeySpeedModifier1": "Shift", "XRadius1": 12.0, "ShowOnOverlay": true},
      {"$type": "Script, Bluestacks", "X": 60.0, "Y": 20.0,
       "Key": "GamepadLeftShoulder + GamepadDpadUp",
       "Commands": ["Tap 50 50", "wait 120"], "ShowOnOverlay": true},
      {"$type": "SteeringWheel, Nexus", "X": 1.0, "Y": 2.0, "SomeField": 3}
    ],
    "Images": [{"ImageId": "RShoot", "TextureCRC": 2736489210,
                "TextureCoord": [0.125, 0.5], "VertexRect": [0, 0, 32, 32]}],
    "FutureSchemeField": {"nested": [1, 2, 3]}
  }],
  "Strings": {"en-US": {"guidance.combat": "Combat"}}
})";

// The fixture round trip's after-image, written out on failure so the field
// diff can be read instead of inferred. A CI round trip is twenty-five minutes,
// which is too long to spend on an assertion without its data.
void dumpRoundTrip(const QByteArray &before, const QByteArray &after) {
    const char *names[] = {"before.json", "after.json"};
    const QByteArray *bodies[] = {&before, &after};
    for (int i = 0; i < 2; ++i) {
        QFile f(QString::fromLatin1(names[i]));
        if (f.open(QIODevice::WriteOnly | QIODevice::Truncate)) f.write(*bodies[i]);
    }
    std::cerr << "ROUND_TRIP_BEFORE " << before.constData() << "\n";
    std::cerr << "ROUND_TRIP_AFTER " << after.constData() << "\n";
}

bool write(const QString &path, const QByteArray &text) {
    QFile f(path);
    return f.open(QIODevice::WriteOnly | QIODevice::Truncate) && f.write(text) == text.size();
}

QByteArray read(const QString &path) {
    QFile f(path);
    return f.open(QIODevice::ReadOnly) ? f.readAll() : QByteArray();
}

} // namespace

int main(int argc, char **argv) {
    QCoreApplication app(argc, argv);
    QTemporaryDir tmp;
    if (!tmp.isValid()) TEST_FAIL(1);
    const QString source = tmp.filePath("freefire_custom_cfg.json");
    const QString exported = tmp.filePath("exported.cfg");
    if (!write(source, kSample)) TEST_FAIL(2);
    QString error;

    // 1. Every scheme and control loads, including the unknown kind.
    QList<CfgScheme> schemes;
    if (!loadCfg(source, &schemes, &error)) TEST_FAIL(3);
    if (schemes.size() != 1) TEST_FAIL(4);
    const CfgScheme &scheme = schemes.first();
    if (scheme.name != QStringLiteral("Free Fire Custom")) TEST_FAIL(5);
    if (scheme.parserVersion != 17) TEST_FAIL(6);
    if (scheme.controls.size() != 6) TEST_FAIL(7);
    if (scheme.images.size() != 1) TEST_FAIL(8);

    // 2. Both tag spellings map onto the same kind, and the suffix is dropped.
    if (scheme.controls[0].kind != QStringLiteral("Pan")) TEST_FAIL(9);
    if (scheme.controls[1].kind != QStringLiteral("Tap")) TEST_FAIL(10);
    if (scheme.controls[2].kind != QStringLiteral("TapRepeat")) TEST_FAIL(11);
    if (scheme.controls[5].kind != QStringLiteral("SteeringWheel")) TEST_FAIL(12);

    // 3. Positions stay percentages and the condition is preserved verbatim.
    if (std::abs(scheme.controls[1].x - 78.5) > 1e-9) TEST_FAIL(13);
    if (scheme.controls[1].enableCondition != QStringLiteral("RShoot")) TEST_FAIL(14);
    if (scheme.controls[1].guidanceCategory != QStringLiteral("Combat")) TEST_FAIL(15);
    if (!scheme.controls[1].visibleInOverlay) TEST_FAIL(16);

    // 4. Key names decode, including a combo binding.
    if (scheme.controls[0].key != 0x70) TEST_FAIL(17);            // F1
    if (scheme.controls[1].key != '1') TEST_FAIL(18);
    if (scheme.controls[3].key != 'W') TEST_FAIL(19);            // a pad's key is its up key
    if (scheme.controls[4].key != 0) TEST_FAIL(20);              // a combo has no single key

    // 5. A control kind this build does not model is kept for re-export.
    if (!scheme.controls[5].extra.contains(QStringLiteral("SomeField"))) TEST_FAIL(21);

    // 6. Export writes the Bluestacks spelling and the current parser version,
    //    and preserves what it did not read.
    if (!saveCfg(exported, scheme, &error)) TEST_FAIL(22);
    const QByteArray text = read(exported);
    if (!text.contains("\"Pan, Bluestacks\"")) TEST_FAIL(23);
    if (!text.contains("\"Tap, Bluestacks\"")) TEST_FAIL(24);
    if (text.contains("Tap, Nexus")) TEST_FAIL(25);
    if (!text.contains("\"ParserVersion\": \"17\"")) TEST_FAIL(26);
    if (!text.contains("FuturePanField")) TEST_FAIL(27);
    if (!text.contains("SteeringWheel, Bluestacks")) TEST_FAIL(28);
    if (!text.contains("2736489210")) TEST_FAIL(29);            // TextureCRC survives (a number)
    if (!text.contains("RShoot")) TEST_FAIL(30);

    // 7. Re-importing the export gives the same controls, so a round trip in the
    //    studio is lossless for everything the editor understands.
    QList<CfgScheme> again;
    if (!loadCfg(exported, &again, &error)) TEST_FAIL(31);
    if (again.size() != 1 || again.first().controls.size() != scheme.controls.size()) TEST_FAIL(32);
    for (int i = 0; i < scheme.controls.size(); ++i) {
        const auto &a = scheme.controls[i];
        const auto &b = again.first().controls[i];
        if (a.kind != b.kind || a.key != b.key) TEST_FAIL(33);
        if (std::abs(a.x - b.x) > 1e-9 || std::abs(a.y - b.y) > 1e-9) TEST_FAIL(34);
        if (a.enableCondition != b.enableCondition) TEST_FAIL(35);
        if (a.extra != b.extra) TEST_FAIL(36);
    }

    // 8. The studio's own model receives the scheme: a Pan becomes the aim
    //    configuration, taps become bindings, and positions become fractions.
    const KeymapProfile profile = cfgToKeymapProfile(scheme);
    if (!profile.aim.enabled) TEST_FAIL(37);
    if (profile.aim.toggleKey != 0x70) TEST_FAIL(38);
    if (std::abs(profile.aim.anchorX - 0.5) > 1e-9) TEST_FAIL(39);       // 50% of the screen
    // Both Tap and TapRepeat reach `taps`: a repeating binding is the same
    // binding with a flag, not a different kind of control. kSample carries one
    // of each, so this is 2. It read 1 while the pair was counted as one kind.
    if (profile.taps.size() != 2) TEST_FAIL(40);
    if (std::abs(profile.taps[0].x - 0.785) > 1e-9) TEST_FAIL(41);
    if (profile.taps[0].key != '1') TEST_FAIL(42);
    // A pad needs four keys; its up key is the one the pair shares with the model.
    if (profile.dpads.size() != 1 || profile.dpads[0].keyUp != 'W' ||
        profile.dpads[0].keyLeft != 'A' || profile.dpads[0].sprintKey != 0x10) TEST_FAIL(43);
    // Every direction, not just the two above: the pad's up key arrives in
    // `key` and the other three only in `extra`, so a reader that looks in one
    // place binds WASD as _ASD without saying anything.
    if (profile.dpads[0].keyDown != 'S' || profile.dpads[0].keyRight != 'D') TEST_FAIL(108);
    if (profile.scripts.size() != 1) TEST_FAIL(44);
    if (!profile.scripts[0].scriptText.contains(QStringLiteral("wait 120"))) TEST_FAIL(45);
    // ...and the second one kept its own flag, so the studio shows it as
    // repeating rather than as a plain tap.
    if (!profile.taps[1].repeat) TEST_FAIL(107);

    // 9. Exporting a profile with no source controls creates one control per
    //    binding rather than dropping them.
    KeymapProfile fresh;
    fresh.name = QStringLiteral("Fresh Scheme");
    fresh.taps.append(KeyBinding{'E', 0.30, 0.88, false, 200, 1, QStringLiteral("Interact"), true});
    DpadControl pad;
    pad.x = 0.15;
    pad.y = 0.70;
    fresh.dpads.append(pad);
    const CfgScheme created = keymapProfileToCfg(fresh);
    if (created.controls.size() != 2) TEST_FAIL(46);
    if (created.controls[0].kind != QStringLiteral("Tap")) TEST_FAIL(47);
    if (std::abs(created.controls[0].x - 30.0) > 1e-9) TEST_FAIL(48);
    if (created.controls[1].kind != QStringLiteral("Dpad")) TEST_FAIL(49);
    if (!created.controls[1].extra.contains(QStringLiteral("KeyRight"))) TEST_FAIL(50);

    // 10. Key grammar: names, combos, and the "no key" case.
    if (!isCfgKeyBinding(QStringLiteral("F1"))) TEST_FAIL(51);
    if (!isCfgKeyBinding(QStringLiteral("GamepadLeftShoulder + GamepadDpadUp"))) TEST_FAIL(52);
    if (!isCfgKeyBinding(QString())) TEST_FAIL(53);
    if (isCfgKeyBinding(QStringLiteral("HyperKey"))) TEST_FAIL(54);
    if (isCfgKeyBinding(QStringLiteral("Alt + "))) TEST_FAIL(55);
    if (cfgKeyFromName(QStringLiteral("Oem3")) != 0xC0) TEST_FAIL(56);
    if (cfgKeyName(0xC0) != QStringLiteral("Oem3")) TEST_FAIL(57);
    if (cfgKeyFromName(QStringLiteral("MouseXButton2")) != MouseX2Button) TEST_FAIL(58);
    if (cfgKeyName(MouseX2Button) != QStringLiteral("MouseXButton2")) TEST_FAIL(59);
    if (cfgKeyName(0) != QString()) TEST_FAIL(60);

    // 11. A file that is not a keymap is refused instead of half-read.
    const QString junk = tmp.filePath("junk.cfg");
    if (!write(junk, "{\"MetaData\": {}}")) TEST_FAIL(61);
    QList<CfgScheme> none;
    if (loadCfg(junk, &none, &error)) TEST_FAIL(62);

    // 12. A missing file is an error, not an empty scheme, so the studio can say so.
    if (loadCfg(tmp.filePath("does-not-exist.cfg"), &none, &error)) TEST_FAIL(63);

    // 13. Editing an imported profile and exporting keeps the imported document's
    //     shape: the same controls, at the same indices, with their unread fields
    //     and any kind the editor cannot represent still present.
    const KeymapProfile edited = cfgToKeymapProfile(scheme);
    KeymapProfile changed = edited;
    changed.name = QStringLiteral("Free Fire Custom");   // must reach the document
    changed.taps[0].x = 0.50;
    changed.taps[0].y = 0.40;
    changed.aim.toggleKey = 0x71;                         // F2 now toggles shooting mode
    const CfgScheme merged = keymapProfileToCfg(changed, scheme.controls);
    if (merged.controls.size() != scheme.controls.size()) TEST_FAIL(64);
    if (merged.controls[1].kind != QStringLiteral("Tap")) TEST_FAIL(65);
    if (std::abs(merged.controls[1].x - 50.0) > 1e-9) TEST_FAIL(66);
    if (std::abs(merged.controls[1].y - 40.0) > 1e-9) TEST_FAIL(67);
    if (merged.controls[0].key != 0x71) TEST_FAIL(68);
    if (merged.controls[0].kind != QStringLiteral("Pan")) TEST_FAIL(69);
    if (merged.controls[5].kind != QStringLiteral("SteeringWheel")) TEST_FAIL(70);
    if (merged.name != QStringLiteral("Free Fire Custom")) TEST_FAIL(71);
    // The shooting-mode sensitivity survives an edit it did not touch.
    if (merged.controls[0].extra.value(QStringLiteral("Sensitivity")).toDouble() != 1.35) TEST_FAIL(72);
    // Two exports of the same profile are identical.
    const QString one = tmp.filePath("one.cfg");
    const QString two = tmp.filePath("two.cfg");
    if (!saveCfg(one, merged, &error) || !saveCfg(two, merged, &error)) TEST_FAIL(73);
    if (read(one) != read(two)) TEST_FAIL(74);
    // And the exported document loads back with the edit intact.
    QList<CfgScheme> reread;
    if (!loadCfg(one, &reread, &error)) TEST_FAIL(75);
    if (reread.first().controls[1].key != '1') TEST_FAIL(76);
    if (std::abs(reread.first().controls[1].x - 50.0) > 1e-9) TEST_FAIL(77);

    // 14. The two overlay switches are distinct and both survive a round trip:
    //     `ShowOnOverlay` is the author's, `IsVisibleInOverlay` is the runtime's.
    const QString flags = tmp.filePath("flags.cfg");
    const char *hidden = R"({"MetaData":{"ParserVersion":"17"},"ControlSchemes":[{
      "Name":"Flags","GameControls":[
        {"$type":"Tap, Bluestacks","X":10,"Y":10,"Key":"1","ShowOnOverlay":true,"IsVisibleInOverlay":true},
        {"$type":"Tap, Bluestacks","X":20,"Y":20,"Key":"2","ShowOnOverlay":true,"IsVisibleInOverlay":false},
        {"$type":"Tap, Bluestacks","X":30,"Y":30,"Key":"3","ShowOnOverlay":false,"IsVisibleInOverlay":true}]}]})";
    if (!write(flags, hidden)) TEST_FAIL(78);
    QList<CfgScheme> flagSchemes;
    if (!loadCfg(flags, &flagSchemes, &error)) TEST_FAIL(79);
    const KeymapProfile flagProfile = cfgToKeymapProfile(flagSchemes.first());
    if (flagProfile.taps.size() != 3) TEST_FAIL(80);
    if (!flagProfile.taps[0].visibleInOverlay) TEST_FAIL(81);
    if (flagProfile.taps[1].visibleInOverlay) TEST_FAIL(82);
    if (!flagProfile.taps[1].showOverlay) TEST_FAIL(83);
    if (flagProfile.taps[2].showOverlay) TEST_FAIL(84);
    // Re-exporting the untouched profile keeps the exact same two bits.
    const CfgScheme flagRound = keymapProfileToCfg(flagProfile, flagSchemes.first().controls);
    if (!flagRound.controls[1].showOnOverlay || flagRound.controls[1].visibleInOverlay) TEST_FAIL(85);
    if (flagRound.controls[2].showOnOverlay || !flagRound.controls[2].visibleInOverlay) TEST_FAIL(86);

    // 15. A `.cfg` copied from a real BlueStacks 4 profile: every field this
    //     build does not model must survive a load/save round trip. This is the
    //     format check the CI job exists for, and it reads the same fixture the
    //     Rust crate uses rather than an inline literal.
    //
    //     The comparison is against the *schema*, not against bytes. saveCfg
    //     starts each control from its preserved `extra` and then writes the
    //     fields it owns, and it writes those unconditionally -- an absent
    //     `EnableCondition` comes back as "". That is deliberate: the exported
    //     file is valid and carries every value, and the round trip is lossless
    //     for the fields that matter. A byte-identical assertion would be a
    //     different, stronger claim that this writer does not make.
    const QString fixture = QStringLiteral(CFG_FIXTURE_DIR "/freefire_custom_cfg.json");
    QFile sample(fixture);
    if (!sample.exists()) TEST_FAIL(87);
    if (!sample.open(QIODevice::ReadOnly)) TEST_FAIL(88);
    const QByteArray sampleBytes = sample.readAll();
    sample.close();
    QList<CfgScheme> fixtureSchemes;
    if (!loadCfg(fixture, &fixtureSchemes, &error)) TEST_FAIL(90);
    if (fixtureSchemes.size() != 1) TEST_FAIL(91);
    if (fixtureSchemes.first().name != QStringLiteral("Free Fire Custom")) TEST_FAIL(92);
    // Every control kind the fixture carries is recognised, so none is dropped.
    if (fixtureSchemes.first().controls.size() != 7) TEST_FAIL(93);
    const KeymapProfile fixtureProfile = cfgToKeymapProfile(fixtureSchemes.first());
    // A Pan becomes the profile's aim config, not a list entry. The rest of the
    // fixture is three Tap controls and one TapRepeat, and a TapRepeat is a Tap
    // with a flag, so the count is four. This is the third time that distinction
    // was miscounted in this file -- 3+1 is not 3 -- so the composition is
    // asserted too, not just the total.
    if (fixtureProfile.taps.size() != 4) TEST_FAIL(98);
    if (std::count_if(fixtureProfile.taps.begin(), fixtureProfile.taps.end(),
                      [](const KeyBinding &b) { return b.repeat; }) != 1) TEST_FAIL(114);
    if (!fixtureProfile.aim.enabled) TEST_FAIL(99);
    // The document's non-control fields are handed back explicitly, because a
    // profile has no member for them: without this the export wrote empty Images
    // and Strings, and an EnableCondition naming a template then referred to an
    // image the file no longer declared.
    const CfgDocument fixtureDocument = CfgDocument::fromScheme(fixtureSchemes.first());
    const CfgScheme fixtureRound =
        keymapProfileToCfg(fixtureProfile, fixtureSchemes.first().controls, &fixtureDocument);
    if (fixtureRound.controls.size() != 7) TEST_FAIL(100);

    // The fields the format depends on are all still there and unchanged.
    const QString roundPath = tmp.filePath("fixture-round.cfg");
    if (!saveCfg(roundPath, fixtureRound, &error)) TEST_FAIL(101);
    const QJsonObject before = QJsonDocument::fromJson(sampleBytes).object();
    const QJsonObject after = QJsonDocument::fromJson(read(roundPath)).object();
    const QJsonArray beforeControls = before.value("ControlSchemes").toArray()
                                          .first().toObject().value("GameControls").toArray();
    const QJsonArray afterControls = after.value("ControlSchemes").toArray()
                                         .first().toObject().value("GameControls").toArray();
    if (beforeControls.size() != afterControls.size()) TEST_FAIL(94);
    // The full documents travel with the run, so a mismatch can be compared
    // instead of guessed at.
    dumpRoundTrip(sampleBytes, read(roundPath));
    for (int i = 0; i < beforeControls.size(); ++i) {
        const QJsonObject b = beforeControls.at(i).toObject();
        const QJsonObject a = afterControls.at(i).toObject();
        // Every original field survives with its original value, apart from the
        // tag spelling, which the writer normalises on purpose.
        for (auto it = b.begin(); it != b.end(); ++it) {
            if (it.key() == QStringLiteral("$type")) continue;
            // Name the field: a bare code sent three CI round trips through the
            // same assertion without saying which field was lost.
            if (!a.contains(it.key())) {
                std::cerr << "control " << i << " lost field " << it.key().toStdString()
                          << " (" << QJsonDocument(QJsonObject{{it.key(), it.value()}})
                                        .toJson(QJsonDocument::Compact).toStdString()
                          << ")\n";
                TEST_FAIL(95);
            }
            if (a.value(it.key()) != it.value()) {
                std::cerr << "control " << i << " changed field " << it.key().toStdString()
                          << " from " << QJsonDocument(QJsonObject{{it.key(), it.value()}})
                                             .toJson(QJsonDocument::Compact).toStdString()
                          << " to " << QJsonDocument(QJsonObject{{it.key(), a.value(it.key())}})
                                            .toJson(QJsonDocument::Compact).toStdString() << "\n";
                TEST_FAIL(96);
            }
        }
        // ...and the key fields the writer owns are non-empty where the
        // original had one, so a control is not silently unbound.
        static const char *kKeyFields[] = {"Key", "KeyUp", "KeyStartStop"};
        for (const char *field : kKeyFields) {
            const QString f = QString::fromLatin1(field);
            if (!b.contains(f) || b.value(f).toString().isEmpty()) continue;
            if (a.value(f).toString().isEmpty()) TEST_FAIL(97);
        }
    }

    // 16. Two fields a real profile carries and this editor does not model:
    //     the Pan's response curve, and the guidance object's own extras. Both
    //     used to be deleted on export -- `Tweaks` was removed and never written
    //     back, and Guidance was rebuilt from the label alone -- which silently
    //     changed the user's aiming file every time it was saved.
    const QJsonObject panBefore = beforeControls.at(0).toObject();
    const QJsonObject panAfter = afterControls.at(0).toObject();
    if (!panBefore.contains(QStringLiteral("Tweaks"))) TEST_FAIL(103);
    if (panAfter.value(QStringLiteral("Tweaks")) != panBefore.value(QStringLiteral("Tweaks"))) {
        TEST_FAIL(104);
    }
    // Autofire's zero delay means "every frame". The studio's spin box cannot
    // show 0, and clamping it on import turned a held trigger into a 40 Hz one.
    // Control 4 is the fixture's TapRepeat with Delay 0.
    if (panBefore.isEmpty()) TEST_FAIL(115);
    const QJsonObject repeatBefore = beforeControls.at(4).toObject();
    const QJsonObject repeatAfter = afterControls.at(4).toObject();
    if (repeatBefore.value(QStringLiteral("Delay")).toInt(-1) != 0) TEST_FAIL(116);
    if (repeatAfter.value(QStringLiteral("Delay")).toInt(-1) != 0) TEST_FAIL(117);
    if (repeatAfter.value(QStringLiteral("Count")).toInt(0) != 99999) TEST_FAIL(118);
    // The profile shows it as repeating, and its editor-facing interval says
    // "no delay" rather than a made-up 25 ms. It is the fourth control in the
    // document and `taps` keeps document order, so it is taps[3]; the assertion
    // checks the flag first so a reordering fails loudly instead of quietly
    // measuring the wrong control.
    if (!fixtureProfile.taps.at(3).repeat) TEST_FAIL(119);
    if (fixtureProfile.taps.at(3).intervalMs != 0) TEST_FAIL(120);

    // Template images and strings belong to the document, not the profile.
    if (before.value(QStringLiteral("ControlSchemes")).toArray().first().toObject()
            .value(QStringLiteral("Images")).toArray().isEmpty()) TEST_FAIL(121);
    if (after.value(QStringLiteral("ControlSchemes")).toArray().first().toObject()
            .value(QStringLiteral("Images")).toArray().size() !=
        before.value(QStringLiteral("ControlSchemes")).toArray().first().toObject()
            .value(QStringLiteral("Images")).toArray().size()) TEST_FAIL(122);
    // The strings are the document's own text, not a placeholder: compare the
    // locale table the fixture ships, not merely "not empty".
    const QJsonObject stringsBefore = before.value(QStringLiteral("Strings")).toObject();
    const QJsonObject stringsAfter = after.value(QStringLiteral("Strings")).toObject();
    if (stringsBefore.value(QStringLiteral("en-US")).toObject().isEmpty()) TEST_FAIL(123);
    if (stringsAfter.value(QStringLiteral("en-US")) != stringsBefore.value(QStringLiteral("en-US"))) {
        TEST_FAIL(124);
    }

    // The ratio must come back as the number that went in, not as
    // 0.9200000000000002 from re-deriving it out of a product.
    if (panAfter.value(QStringLiteral("SensitivityRatioY")).toDouble() !=
        panBefore.value(QStringLiteral("SensitivityRatioY")).toDouble()) TEST_FAIL(105);
    // The objects have to be named. `x.toObject().begin()` compared against a
    // different `x.toObject().end()` takes both iterators from *temporaries* that
    // die at the end of the full expression, so the loop walked freed memory;
    // Windows reported it as STATUS_HEAP_CORRUPTION (0xc0000374) rather than as a
    // wrong assertion.
    const QJsonObject guidanceBefore = panBefore.value(QStringLiteral("Guidance")).toObject();
    const QJsonObject guidanceAfter = panAfter.value(QStringLiteral("Guidance")).toObject();
    for (auto it = guidanceBefore.begin(); it != guidanceBefore.end(); ++it) {
        if (guidanceAfter.value(it.key()) != it.value()) {
            std::cerr << "Pan guidance lost " << it.key().toStdString() << "\n";
            TEST_FAIL(106);
        }
    }

    // 17. The format declares a version floor as well as a ceiling, and a file
    //     that asks for more than this build knows is refused rather than read
    //     with the fields it cares about missing.
    const QString tooNew = tmp.filePath("too-new.cfg");
    const char *future = R"({"MetaData":{"ParserVersion":"40","MinParserVersion":"40"},
      "ControlSchemes":[{"Name":"Future","GameControls":[
        {"$type":"Tap, Bluestacks","X":10,"Y":10,"Key":"1"}]}]})";
    if (!write(tooNew, future)) TEST_FAIL(109);
    QList<CfgScheme> futureSchemes;
    QString futureError;
    if (loadCfg(tooNew, &futureSchemes, &futureError)) TEST_FAIL(110);
    if (!futureError.contains(QStringLiteral("40"))) TEST_FAIL(111);
    // The current fixture is still readable, and its floor is carried through.
    if (fixtureSchemes.first().minParserVersion > kCfgMaxParserVersion) TEST_FAIL(112);
    const QString roundText = read(roundPath);
    if (!roundText.contains(QStringLiteral("MinParserVersion"))) TEST_FAIL(113);

    std::cout << "keymap_cfg_tests ok\n";
    return 0;
}
