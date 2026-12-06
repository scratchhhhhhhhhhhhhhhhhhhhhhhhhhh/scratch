#include "keymap.h"
#include "keymapcfg.h"

#include <QCoreApplication>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QTemporaryDir>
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
    if (profile.taps.size() != 1) TEST_FAIL(40);
    if (std::abs(profile.taps[0].x - 0.785) > 1e-9) TEST_FAIL(41);
    if (profile.taps[0].key != '1') TEST_FAIL(42);
    // A pad needs four keys; its up key is the one the pair shares with the model.
    if (profile.dpads.size() != 1 || profile.dpads[0].keyUp != 'W' ||
        profile.dpads[0].keyLeft != 'A' || profile.dpads[0].sprintKey != 0x10) TEST_FAIL(43);
    if (profile.scripts.size() != 1) TEST_FAIL(44);
    if (!profile.scripts[0].scriptText.contains(QStringLiteral("wait 120"))) TEST_FAIL(45);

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

    // 15. A `.cfg` copied from a real BlueStacks 4 profile: the fields this
    //     build does not model must survive a load/save round trip verbatim.
    //     This is the format check the CI job exists for, and it reads the same
    //     fixture the Rust crate uses rather than an inline literal.
    const QString fixture = QStringLiteral(CFG_FIXTURE_DIR "/freefire_custom_cfg.json");
    QFile sample(fixture);
    if (!sample.exists()) TEST_FAIL(87);
    if (!sample.open(QIODevice::ReadOnly)) TEST_FAIL(88);
    const QByteArray sampleBytes = sample.readAll();
    sample.close();
    const QString samplePath = tmp.filePath("fixture.cfg");
    { QFile out(samplePath); if (!out.open(QIODevice::WriteOnly)) TEST_FAIL(89); out.write(sampleBytes); }
    QList<CfgScheme> fixtureSchemes;
    if (!loadCfg(samplePath, &fixtureSchemes, &error)) TEST_FAIL(90);
    if (fixtureSchemes.size() != 1) TEST_FAIL(91);
    if (fixtureSchemes.first().name != QStringLiteral("Free Fire Custom")) TEST_FAIL(92);
    const KeymapProfile fixtureProfile = cfgToKeymapProfile(fixtureSchemes.first());
    // A Pan becomes the profile's aim config, not a list entry, so a
    // profile with one Pan and one Tap has two controls but one tap.
    if (fixtureProfile.taps.isEmpty()) TEST_FAIL(93);
    // Every unmodelled field of the first control comes back untouched.
    const CfgScheme fixtureRound = keymapProfileToCfg(fixtureProfile, fixtureSchemes.first().controls);
    const QString roundPath = tmp.filePath("fixture-round.cfg");
    if (!saveCfg(roundPath, fixtureRound, &error)) TEST_FAIL(96);
    const QByteArray reencoded = read(roundPath);
    if (reencoded.isEmpty()) TEST_FAIL(97);
    const QJsonObject before = QJsonDocument::fromJson(sampleBytes).object();
    const QJsonObject after = QJsonDocument::fromJson(reencoded).object();
    const QJsonArray beforeControls = before.value("ControlSchemes").toArray()
                                          .first().toObject().value("GameControls").toArray();
    const QJsonArray afterControls = after.value("ControlSchemes").toArray()
                                         .first().toObject().value("GameControls").toArray();
    if (beforeControls.size() != afterControls.size()) TEST_FAIL(94);
    for (int i = 0; i < beforeControls.size(); ++i) {
        const QJsonObject b = beforeControls.at(i).toObject();
        const QJsonObject a = afterControls.at(i).toObject();
        for (auto it = b.begin(); it != b.end(); ++it) {
            // `$type` is normalised to the writer's spelling by design; every
            // other field, known or not, has to be identical.
            if (it.key() == QStringLiteral("$type")) continue;
            if (a.value(it.key()) != it.value()) TEST_FAIL(95);
        }
    }

    std::cout << "keymap_cfg_tests ok\n";
    return 0;
}
