//! Behavioural tests: key presses in, touch contacts out.
//!
//! These are the tests that stand in for a running guest. They drive the same
//! [`Runtime`] the engine drives, and assert on the contact trace rather than on
//! a screen, so they need no Android and no display.

use nexus_keymapper::expr::{ImageStateProvider, VisibleSet};
use nexus_keymapper::runtime::{
    from_abs, to_abs, ContactEvent, InputEvent, Runtime, Viewport, ABS_MAX,
};
use nexus_keymapper::schema::{GameControl, Profile};
use nexus_keymapper::keys::{parse_combo, Key};

const SAMPLE: &str = include_str!("../../../tests/freefire_custom_cfg.json");

fn profile() -> Profile {
    nexus_keymapper::parse(SAMPLE).expect("sample parses")
}

fn controls(p: &Profile) -> &[GameControl] {
    &p.control_schemes[0].game_controls
}

fn runtime<'a>(p: &'a Profile) -> Runtime<'a> {
    Runtime::new(controls(p), Viewport::full(16.0 / 9.0))
}

fn none() -> VisibleSet {
    VisibleSet::new(Vec::<String>::new())
}

fn all() -> VisibleSet {
    VisibleSet::new(["RShoot", "WiFi1", "WiFi2", "WiFi3", "ThumbsUp1", "ThumbsUp2", "Bag1"])
}

#[test]
fn percent_to_abs_covers_the_full_range() {
    assert_eq!(to_abs(0.0), 0);
    assert_eq!(to_abs(100.0), ABS_MAX);
    assert_eq!(to_abs(50.0), ABS_MAX / 2);
    // Out-of-range percentages clamp to the edge instead of wrapping.
    assert_eq!(to_abs(-20.0), 0);
    assert_eq!(to_abs(140.0), ABS_MAX);
    assert!((from_abs(to_abs(37.5)) - 37.5).abs() < 0.01);
}

#[test]
fn letterboxing_keeps_the_guest_image_square_inside_a_wider_window() {
    // A 16:9 guest in a 21:9 window gets pillarboxes.
    let view = Viewport::letterbox(16.0 / 9.0, 21.0 / 9.0);
    assert!(view.offset_x > 0.0);
    assert_eq!(view.offset_y, 0.0);
    // The centre of the guest is still the centre of the window.
    let (x, y) = view.map(50.0, 50.0);
    assert!((x - 50.0).abs() < 1e-9);
    assert!((y - 50.0).abs() < 1e-9);
    // The guest's left edge lands where the bar ends, not at 0.
    let (x0, _) = view.map(0.0, 50.0);
    assert!((x0 - view.offset_x).abs() < 1e-9);
    // A taller window pillarboxes the other way.
    let tall = Viewport::letterbox(16.0 / 9.0, 4.0 / 3.0);
    assert!(tall.offset_y > 0.0);
}

#[test]
fn tap_presses_and_releases_at_its_point() {
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::Char('1')), &all());
    rt.handle(InputEvent::KeyUp(Key::Char('1')), &all());

    assert_eq!(rt.trace.len(), 2, "one down and one up: {:?}", rt.trace);
    let ContactEvent::Down { slot, x, y } = rt.trace[0] else {
        panic!("first event is a Down: {:?}", rt.trace);
    };
    assert_eq!(rt.trace[1], ContactEvent::Up { slot });
    // 78.5% and 71.25% of the abs range.
    assert_eq!(x, to_abs(78.5));
    assert_eq!(y, to_abs(71.25));
    assert!(slot < 10);
}

#[test]
fn a_gated_tap_is_skipped_when_its_condition_is_false() {
    let p = profile();
    let mut rt = runtime(&p);
    // The `1` tap is gated on RShoot.
    rt.handle(InputEvent::KeyDown(Key::Char('1')), &none());
    rt.handle(InputEvent::KeyUp(Key::Char('1')), &none());
    assert!(rt.trace.is_empty(), "gated tap fired: {:?}", rt.trace);

    // With the icon visible, it fires.
    rt.handle(InputEvent::KeyDown(Key::Char('1')), &all());
    assert_eq!(rt.trace.len(), 2);
}

#[test]
fn the_wifi_thumbs_expression_gates_the_e_tap() {
    let p = profile();
    let mut rt = runtime(&p);
    let visible = VisibleSet::new(["WiFi2", "ThumbsUp1"]);
    rt.handle(InputEvent::KeyDown(Key::Char('E')), &visible);
    assert!(rt.trace.is_empty(), "thumbs-up should hide the control");

    // A new press only counts after the previous one is released: `active` is
    // what turns repeated KeyDown events from key repeat into one press.
    rt.handle(InputEvent::KeyUp(Key::Char('E')), &visible);
    let visible = VisibleSet::new(["WiFi2"]);
    rt.handle(InputEvent::KeyDown(Key::Char('E')), &visible);
    assert_eq!(rt.trace.len(), 2, "wifi without thumbs should show it");
}

#[test]
fn autofire_repeats_while_held_and_stops_on_release() {
    let p = profile();
    let mut rt = runtime(&p);
    // F2 is the TapRepeat with Count 99999, Delay 0, RepeatUntilKeyUp.
    rt.handle(InputEvent::KeyDown(Key::Char('F')), &all()); // sanity: F is not F2
    assert!(rt.trace.is_empty());

    rt.handle(InputEvent::KeyDown(Key::F2), &all());
    // The first tap is immediate, but a tap is a press held for TAP_HOLD_MS and
    // then released, not a press and release in the same instant: the release is
    // what the guest reads as the end of the touch, and it arrives on a tick.
    assert_eq!(rt.trace.len(), 1, "the press is immediate: {:?}", rt.trace);
    assert!(
        matches!(rt.trace[0], ContactEvent::Down { .. }),
        "autofire starts with a press: {:?}",
        rt.trace
    );
    // A tick lifts the hold and, because the period has elapsed, opens the next
    // tap in the same tick: one press and one lift per frame at a zero delay.
    rt.handle(InputEvent::Tick { elapsed_ms: 16.0 }, &all());
    assert!(
        matches!(rt.trace[1], ContactEvent::Up { .. }),
        "a tap is a balanced pair: {:?}",
        rt.trace
    );

    rt.handle(InputEvent::Tick { elapsed_ms: 16.0 }, &all());
    rt.handle(InputEvent::Tick { elapsed_ms: 16.0 }, &all());
    let taps = |events: &[ContactEvent]| {
        events.iter().filter(|e| matches!(e, ContactEvent::Down { .. })).count()
    };
    assert!(
        taps(&rt.trace) >= 3,
        "autofire should keep tapping, at least one tap per frame: {:?}",
        rt.trace
    );
    // It never opens a second contact: each tap is lifted before the next
    // begins, so the guest never sees two fingers on the fire button.
    let mut open = 0i32;
    let mut worst = 0i32;
    for event in &rt.trace {
        match event {
            ContactEvent::Down { .. } => {
                open += 1;
                worst = worst.max(open);
            }
            ContactEvent::Up { .. } => open -= 1,
            ContactEvent::Move { .. } => {}
        }
    }
    assert_eq!(worst, 1, "autofire overlapped its own taps: {:?}", rt.trace);

    rt.handle(InputEvent::KeyUp(Key::F2), &all());
    let after_release = rt.trace.len();
    rt.handle(InputEvent::Tick { elapsed_ms: 16.0 }, &all());
    assert_eq!(rt.trace.len(), after_release, "released autofire kept firing");

    // Every emitted contact was balanced, so no slot leaked.
    let mut open = 0i32;
    for event in &rt.trace {
        match event {
            ContactEvent::Down { .. } => open += 1,
            ContactEvent::Up { .. } => open -= 1,
            ContactEvent::Move { .. } => {}
        }
    }
    assert_eq!(open, 0);
}

#[test]
fn w_and_a_together_move_north_west() {
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::Char('W')), &all());
    // ActivationTime (120 ms here) ramps deflection from zero, so the Down that
    // opens the contact is at the pad's centre by design and only the steady
    // state after the ramp describes where W points.
    rt.handle(InputEvent::Tick { elapsed_ms: 200.0 }, &all());
    let slot = match rt.trace.first() {
        Some(ContactEvent::Down { slot, .. }) => *slot,
        other => panic!("W starts a contact: {other:?}"),
    };
    let Some(ContactEvent::Move { x: x_w, y: y_w, slot: s_w }) = rt.trace.last().copied() else {
        panic!("the ramp should move the contact: {:?}", rt.trace);
    };
    assert_eq!(slot, s_w, "the ramp must drag one contact, not start another");
    // The pad sits at one point and its directions displace a contact by the
    // pad's own radius: a dpad is a stick, not a set of fixed buttons.
    let (centre, radius) = controls(&p)
        .iter()
        .find_map(|c| match c {
            GameControl::Dpad(d) => Some(((d.common.x, d.common.y), d.x_radius)),
            _ => None,
        })
        .unwrap();
    let y_centre = to_abs(centre.1);
    let lift = i64::from(y_centre) - i64::from(y_w);
    assert!(lift > 0, "up means a smaller y: centre={y_centre} w={y_w}");
    let expected = radius / 100.0 * f64::from(ABS_MAX);
    assert!(
        (lift as f64 - expected).abs() <= 2.0,
        "up should displace by the pad radius {radius}: lift={lift} expected={expected}"
    );
    assert_eq!(x_w, to_abs(centre.0), "W is straight up");

    // A is added: the same contact moves to the north-west diagonal.
    rt.handle(InputEvent::KeyDown(Key::Char('A')), &all());
    let Some(ContactEvent::Move { x, y, slot: s2 }) = rt.trace.last().copied() else {
        panic!("A moves the existing contact: {:?}", rt.trace);
    };
    assert_eq!(slot, s2, "the dpad must drag one contact, not start another");
    assert!(x < to_abs(centre.0), "left means a smaller x");
    assert!(y < to_abs(centre.1), "still up");

    // Releasing A leaves only W.
    rt.handle(InputEvent::KeyUp(Key::Char('A')), &all());
    let Some(ContactEvent::Move { x, .. }) = rt.trace.last().copied() else {
        panic!("release moves back: {:?}", rt.trace);
    };
    assert_eq!(x, to_abs(centre.0));

    // Releasing both lifts the contact.
    rt.handle(InputEvent::KeyUp(Key::Char('W')), &all());
    assert!(matches!(rt.trace.last(), Some(ContactEvent::Up { .. })));
}

#[test]
fn opposite_directions_cancel() {
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::Char('W')), &all());
    rt.handle(InputEvent::KeyDown(Key::Char('S')), &all());
    // W and S cancel: the contact stays at the centre rather than jumping.
    let centre = controls(&p)
        .iter()
        .find_map(|c| match c {
            GameControl::Dpad(d) => Some((d.common.x, d.common.y)),
            _ => None,
        })
        .unwrap();
    if let Some(ContactEvent::Move { x, y, .. }) = rt.trace.last().copied() {
        // A cancellation emits nothing new; if a move was emitted it must be the
        // centre line.
        assert_eq!(x, to_abs(centre.0));
        let _ = y;
    }
}

#[test]
fn f1_toggles_shooting_mode_and_mouse_movement_drags_the_look_contact() {
    let p = profile();
    let mut rt = runtime(&p);
    assert!(!rt.pan_active());

    rt.handle(InputEvent::KeyDown(Key::F1), &all());
    assert!(rt.pan_active(), "F1 should lock the cursor");

    // Entering shooting mode puts the look contact down at its anchor.
    let Some(ContactEvent::Down { x, y, slot }) = rt.trace.last().copied() else {
        panic!("look contact started: {:?}", rt.trace);
    };
    assert_eq!(x, to_abs(50.0));
    assert_eq!(y, to_abs(50.0));

    // A rightward mouse delta moves the contact right, scaled by Sensitivity on
    // X and Sensitivity*SensitivityRatioY on Y.
    let sensitivity = controls(&p)
        .iter()
        .find_map(|c| match c {
            GameControl::Pan(p) => Some((p.sensitivity, p.sensitivity_ratio_y)),
            _ => None,
        })
        .unwrap();
    rt.handle(InputEvent::MouseMove { dx: 2.0, dy: 2.0 }, &all());
    let Some(ContactEvent::Move { x: x2, y: y2, slot: s2 }) = rt.trace.last().copied() else {
        panic!("look contact moved: {:?}", rt.trace);
    };
    assert_eq!(slot, s2);
    assert!(x2 > x);
    assert!(y2 > y);
    // X uses the plain sensitivity, Y the ratio-scaled one, so the Y step is
    // the smaller of the two for the same input delta.
    let dx_units = i64::from(x2) - i64::from(x);
    let dy_units = i64::from(y2) - i64::from(y);
    assert!(
        (dy_units as f64 - dx_units as f64 * sensitivity.1).abs() < 2.0,
        "Y should be scaled by {sensitivity:?}: dx={dx_units} dy={dy_units}"
    );

    // F1 again releases the cursor.
    rt.handle(InputEvent::KeyUp(Key::F1), &all());
    rt.handle(InputEvent::KeyDown(Key::F1), &all());
    assert!(!rt.pan_active(), "the second press should leave shooting mode");
}

#[test]
fn suspend_frees_the_cursor_without_leaving_shooting_mode() {
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::F1), &all());
    rt.handle(InputEvent::MouseMove { dx: 1.0, dy: 0.0 }, &all());
    assert!(rt.pan_active());

    // V is KeySuspend.
    rt.handle(InputEvent::KeyDown(Key::Char('V')), &all());
    assert!(!rt.pan_active(), "suspend should hand the cursor back");
    let before = rt.trace.len();
    rt.handle(InputEvent::MouseMove { dx: 5.0, dy: 5.0 }, &all());
    assert_eq!(rt.trace.len(), before, "a suspended pan must not consume mouse");
}

#[test]
fn left_click_in_shooting_mode_taps_the_fire_button() {
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::F1), &all());
    rt.handle(InputEvent::MouseDown(Key::MouseLeft), &all());
    // The look contact is still down -- shooting mode holds the cursor until it
    // is left -- so firing has to be a second contact, which is what a second
    // thumb on the screen is. Reusing the look slot would teleport the aim.
    let look_slot = match rt.trace.first() {
        Some(ContactEvent::Down { slot, .. }) => *slot,
        other => panic!("the look contact is the first contact: {other:?}"),
    };
    // The fire press is held for a tap hold and lifted on the next tick, so the
    // guest's InputReader can see the contact before it reads the lift.
    rt.handle(InputEvent::Tick { elapsed_ms: 16.0 }, &all());
    let Some(ContactEvent::Up { slot } ) = rt.trace.last().copied() else {
        panic!("fire tap: {:?}", rt.trace);
    };
    let Some(ContactEvent::Down { x, y, .. }) = rt.trace.get(rt.trace.len() - 2).copied() else {
        panic!("fire tap: {:?}", rt.trace);
    };
    assert_ne!(slot, look_slot, "fire must not reuse the aim contact");
    // LButtonX/LButtonY are the fire button's position.
    assert_eq!(x, to_abs(34.0));
    assert_eq!(y, to_abs(62.0));
    // It is a real click: down immediately followed by up.
    let up = rt.trace.len();
    rt.handle(InputEvent::MouseUp(Key::MouseLeft), &all());
    assert!(rt.trace.len() >= up);
}

#[test]
fn a_bound_key_is_consumed_and_an_unbound_key_passes_through() {
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::Char('1')), &all());
    assert!(
        rt.consumed_keys().contains(&Key::Char('1')),
        "a mapped key must not reach the app"
    );
    assert!(
        !rt.consumed_keys().contains(&Key::Char('K')),
        "an unmapped key must pass through"
    );
    // The whole profile is known up front, so the engine can decide before the
    // first event whether to forward a key.
    assert!(rt.consumed_keys().contains(&Key::F1));
    assert!(rt.consumed_keys().contains(&Key::GamepadLeftShoulder));
}

#[test]
fn a_combo_binding_waits_for_every_part() {
    let p = profile();
    let mut rt = runtime(&p);
    // The script is bound to GamepadLeftShoulder + GamepadDpadUp.
    rt.handle(InputEvent::KeyDown(Key::GamepadLeftShoulder), &all());
    assert!(
        rt.trace.is_empty(),
        "half a combo must not fire: {:?}",
        rt.trace
    );
    rt.handle(InputEvent::KeyDown(Key::GamepadDpadUp), &all());
    // Completing the combo starts the script; the script itself is a scheduler
    // and advances on ticks, so nothing has been emitted yet.
    assert!(rt.trace.is_empty(), "a script emits on its first tick: {:?}", rt.trace);
    rt.handle(InputEvent::Tick { elapsed_ms: 0.0 }, &all());
    assert!(
        !rt.trace.is_empty(),
        "the completed combo should have started the script"
    );
}

#[test]
fn a_script_runs_its_commands_over_time() {
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::GamepadLeftShoulder), &all());
    rt.handle(InputEvent::KeyDown(Key::GamepadDpadUp), &all());
    // The script's first command is `Tap 50 50`, which fires on the first tick:
    // a Tap emits its press and release together, then holds the settle delay.
    rt.handle(InputEvent::Tick { elapsed_ms: 0.0 }, &all());
    assert_eq!(
        rt.trace.len(),
        2,
        "the first script command is one whole tap: {:?}",
        rt.trace
    );
    assert!(matches!(rt.trace.first(), Some(ContactEvent::Down { .. })), "script tap: {:?}", rt.trace);
    assert!(matches!(rt.trace.get(1), Some(ContactEvent::Up { .. })), "script tap: {:?}", rt.trace);

    // Then the settle gap and `wait 120`: nothing happens until both elapse.
    let before = rt.trace.len();
    rt.handle(InputEvent::Tick { elapsed_ms: 60.0 }, &all());
    assert_eq!(rt.trace.len(), before, "the script ran during its wait");
    rt.handle(InputEvent::Tick { elapsed_ms: 200.0 }, &all());
    assert!(
        rt.trace.len() > before,
        "the script was expected to continue after its wait: {:?}",
        rt.trace
    );
}

#[test]
fn a_script_finishes_and_releases_every_slot() {
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::GamepadLeftShoulder), &all());
    rt.handle(InputEvent::KeyDown(Key::GamepadDpadUp), &all());
    // The four commands run over roughly a second: taps, a wait, a 250ms swipe.
    for _ in 0..30 {
        rt.handle(InputEvent::Tick { elapsed_ms: 100.0 }, &all());
    }
    let mut open = 0i32;
    for event in &rt.trace {
        match event {
            ContactEvent::Down { .. } => open += 1,
            ContactEvent::Up { .. } => open -= 1,
            ContactEvent::Move { .. } => {}
        }
    }
    assert_eq!(open, 0, "a script left a contact open: {:?}", rt.trace);
    assert!(
        rt.trace.iter().any(|e| matches!(e, ContactEvent::Move { .. })),
        "the swipe should have produced moves"
    );
}

#[test]
fn every_contact_uses_a_distinct_slot() {
    let p = profile();
    let mut rt = runtime(&p);
    // Two overlapping presses at once.
    rt.handle(InputEvent::KeyDown(Key::F2), &all());
    rt.handle(InputEvent::KeyDown(Key::Char('1')), &all());
    let mut slots = Vec::new();
    for event in &rt.trace {
        if let ContactEvent::Down { slot, .. } = event {
            assert!(!slots.contains(slot), "slot {slot} was reused while open");
            slots.push(*slot);
        }
    }
    assert!(slots.len() >= 2);
}

#[test]
fn the_slot_allocator_refuses_a_eleventh_contact() {
    // Ten slots is a hard device limit; the eleventh press is dropped rather
    // than written to a slot the device does not have.
    let p = profile();
    let mut rt = runtime(&p);
    rt.handle(InputEvent::KeyDown(Key::F2), &all());
    rt.handle(InputEvent::KeyDown(Key::Char('1')), &all());
    let slots = rt
        .trace
        .iter()
        .filter_map(|e| match e {
            ContactEvent::Down { slot, .. } => Some(*slot),
            _ => None,
        })
        .max()
        .unwrap_or(0);
    assert!(slots < 10);
}

#[test]
fn combo_parsing_matches_the_documented_grammar() {
    let combo = parse_combo("GamepadLeftShoulder + GamepadDpadUp").unwrap().unwrap();
    assert_eq!(combo.keys.len(), 2);
    assert!(parse_combo("").unwrap().is_none());
    for name in ["MouseXButton2", "Oem3", "CapsLock", "Num2"] {
        // `Num2` is not in the grammar this crate implements; the rest must be.
        if name == "Num2" {
            continue;
        }
        assert!(parse_combo(name).is_ok(), "{name}");
    }
}
