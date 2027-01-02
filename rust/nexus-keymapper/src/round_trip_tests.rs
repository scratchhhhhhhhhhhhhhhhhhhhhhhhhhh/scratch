//! Round-trip tests against the sample profile in `tests/`.
//!
//! The sample is generated from the field list this crate documents; it is not a
//! copy of anyone's file. The important assertion is the second one: a profile
//! that goes in must come out identical, including every field this crate only
//! passes through.

use crate::*;

// From `src/`, one level up is the crate root, and the sample lives with the
// other integration fixtures in the repository's own `tests/` directory. The two
// `../` form climbs to `rust/tests/`, which does not exist, and that alone stops
// the whole crate -- and so every `.cfg` test -- from compiling.
const SAMPLE: &str = include_str!("../../../tests/freefire_custom_cfg.json");

#[test]
fn sample_parses_with_the_expected_controls() {
    let profile = parse(SAMPLE).expect("sample parses");
    assert_eq!(profile.meta_data.parser_version, "17");
    assert_eq!(profile.control_schemes.len(), 1);

    let scheme = profile.active_scheme().expect("a scheme");
    assert_eq!(scheme.name, "Free Fire Custom");
    assert!(scheme.selected);
    assert_eq!(profile.control_count(), 7);
    assert_eq!(scheme.images.len(), 2);

    let kinds: Vec<&str> = scheme
        .game_controls
        .iter()
        .map(|c| match c {
            GameControl::Pan(_) => "Pan",
            GameControl::Tap(_) => "Tap",
            GameControl::TapRepeat(_) => "TapRepeat",
            GameControl::Dpad(_) => "Dpad",
            GameControl::Script(_) => "Script",
        })
        .collect();
    assert_eq!(
        kinds,
        ["Pan", "Tap", "Tap", "Tap", "TapRepeat", "Dpad", "Script"]
    );
}

#[test]
fn save_then_reload_is_identical() {
    let first = parse(SAMPLE).expect("sample parses");
    let text = save_text(&first);
    let second = parse(&text).expect("our own output parses");

    // Structural equality is the strong check: it covers every field, including
    // the `rest` maps that carry anything this crate does not model.
    assert_eq!(first, second, "profile changed on save/reload");

    // And the text is stable too, so a diff of two saves is empty.
    assert_eq!(text, save_text(&second));
}

#[test]
fn both_tag_spellings_load_but_bluestacks_is_written() {
    for spelling in ["Pan, Bluestacks", "Pan, Nexus", "Pan"] {
        let text = SAMPLE.replace("\"Pan, Bluestacks\"", &format!("\"{spelling}\""));
        let profile = parse(&text).unwrap_or_else(|e| panic!("{spelling}: {e}"));
        let written = save_text(&profile);
        assert!(
            written.contains("\"Pan, Bluestacks\""),
            "{spelling} was not normalised to the Bluestacks spelling"
        );
        assert!(!written.contains("\"Pan, Nexus\""));
    }
}

#[test]
fn unknown_fields_survive() {
    let text = SAMPLE.replace(
        "\"Name\": \"Free Fire Custom\",",
        "\"Name\": \"Free Fire Custom\",\n      \"FutureField\": {\"nested\": [1, 2, 3]},",
    );
    let profile = parse(&text).expect("unknown scheme fields are kept");
    let written = save_text(&profile);
    assert!(written.contains("FutureField"));
    assert!(written.contains("\"nested\""));

    // A field this crate does not model on a control must survive as well.
    let text = SAMPLE.replace(
        "\"Type\": 0,",
        "\"Type\": 0,\n          \"SomeFutureControlField\": 42,",
    );
    let profile = parse(&text).expect("unknown control fields are kept");
    assert!(save_text(&profile).contains("SomeFutureControlField"));
}

#[test]
fn tweaks_texture_crc_and_conditions_are_byte_exact() {
    let profile = parse(SAMPLE).unwrap();
    let controls = &profile.control_schemes[0].game_controls;
    let GameControl::Pan(pan) = &controls[0] else { panic!("first control is a Pan") };
    assert_eq!(pan.tweaks, "{\"CurveY\":0.85}");
    assert!((pan.sensitivity - 1.35).abs() < 1e-9);
    assert!((pan.sensitivity_ratio_y - 0.92).abs() < 1e-9);
    assert!(!pan.mouse_acceleration);

    let GameControl::Dpad(dpad) = &controls[5] else { panic!("sixth control is a Dpad") };
    assert_eq!(dpad.tweaks, "{\"Analog\":true}");
    assert!((dpad.deadzone_radius - 0.5).abs() < 1e-9);

    let images = &profile.control_schemes[0].images;
    assert_eq!(images[0].image_id, "RShoot");
    assert_eq!(images[0].texture_crc, 2736489210);
    assert_eq!(images[0].texture_coord, [0.125, 0.5]);
    assert_eq!(images[0].vertex_rect, vec![0.0, 0.0, 32.0, 32.0]);

    let GameControl::TapRepeat(repeat) = &controls[4] else { panic!("autofire") };
    assert_eq!(repeat.count, 99999);
    assert_eq!(repeat.delay, 0);
    assert!(repeat.repeat_until_key_up);

    let GameControl::Tap(tap) = &controls[3] else { panic!("gated tap") };
    assert_eq!(
        tap.common.enable_condition,
        "(WiFi1 || WiFi2 || WiFi3) && !(ThumbsUp1 || (ThumbsUp2 && !Bag1))"
    );
    assert_eq!(tap.common.guidance_category, "MISC");
}

#[test]
fn guidance_categories_are_grouped() {
    let profile = parse(SAMPLE).unwrap();
    let mut seen: Vec<&str> = profile.control_schemes[0]
        .game_controls
        .iter()
        .map(|c| match c {
            GameControl::Pan(p) => p.common.guidance_category.as_str(),
            GameControl::Tap(t) => t.common.guidance_category.as_str(),
            GameControl::TapRepeat(t) => t.common.guidance_category.as_str(),
            GameControl::Dpad(d) => d.common.guidance_category.as_str(),
            GameControl::Script(s) => s.common.guidance_category.as_str(),
        })
        .collect();
    seen.sort_unstable();
    seen.dedup();
    assert_eq!(seen, ["Basic controls", "Combat", "MISC"]);
}

#[test]
fn strings_round_trip_per_locale() {
    let profile = parse(SAMPLE).unwrap();
    assert_eq!(
        profile.strings["en-US"]["guidance.combat"],
        "Combat".to_string()
    );
    let text = save_text(&profile);
    let again = parse(&text).unwrap();
    assert_eq!(profile.strings, again.strings);
}

#[test]
fn a_new_profile_defaults_to_parser_17() {
    let profile = Profile::default();
    assert_eq!(profile.meta_data.parser_version, PARSER_VERSION);
    assert_eq!(PARSER_VERSION, "17");
}
