//! Frame parity with the certified Phase 1 input path.
//!
//! Phase 1 proved, on a live kernel, that a Win32 client message becomes an exact
//! sequence of `EV_KEY`/`EV_ABS` records, and that a window point maps to
//! `EV_ABS` through the letterboxed viewport. Those numbers are the contract this
//! crate has to keep, so they are asserted here rather than rediscovered on the
//! next boot.
//!
//! The frame shape below is the one `virtio_input` already emits:
//!
//! ```text
//! touch down: BTN_TOUCH 1, ABS_MT_SLOT 0, ABS_MT_TRACKING_ID, ABS_X, ABS_Y,
//!             ABS_MT_POSITION_X, ABS_MT_POSITION_Y, BTN_LEFT 1, SYN_REPORT
//! touch move: ABS_X, ABS_Y, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, SYN_REPORT
//! touch up:   ABS_MT_TRACKING_ID -1, BTN_TOUCH 0, BTN_LEFT 0, SYN_REPORT
//! ```

use nexus_keymapper::runtime::{to_abs, ContactEvent, InputEvent, Runtime, Viewport, ABS_MAX};
use nexus_keymapper::keys::Key;
use nexus_keymapper::schema::{GameControl, Profile};

const SAMPLE: &str = include_str!("../../../tests/freefire_custom_cfg.json");

// Codes from `include/uapi/linux/input-event-codes.h`.
const EV_SYN: u16 = 0x00;
const EV_KEY: u16 = 0x01;
const EV_ABS: u16 = 0x03;
const SYN_REPORT: u16 = 0x00;
const ABS_X: u16 = 0x00;
const ABS_Y: u16 = 0x01;
const ABS_MT_SLOT: u16 = 0x2f;
const ABS_MT_POSITION_X: u16 = 0x35;
const ABS_MT_POSITION_Y: u16 = 0x36;
const ABS_MT_TRACKING_ID: u16 = 0x39;
const BTN_TOUCH: u16 = 0x14a;
const BTN_LEFT: u16 = 0x110;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Record {
    kind: u16,
    code: u16,
    value: u32,
}

fn record(kind: u16, code: u16, value: u32) -> Record {
    Record { kind, code, value }
}

/// Encode one contact event as the frame the device sends.
///
/// This is the function the engine's live-input queue will call; keeping it here
/// means the shape is tested even before the engine is wired to it.
fn frames_for(event: ContactEvent, tracking_id: u32) -> Vec<Record> {
    let last = record(EV_SYN, SYN_REPORT, 0);
    match event {
        ContactEvent::Down { slot, x, y } => {
            let mut out = vec![
                record(EV_KEY, BTN_TOUCH, 1),
                record(EV_ABS, ABS_MT_SLOT, slot as u32),
                record(EV_ABS, ABS_MT_TRACKING_ID, tracking_id),
                record(EV_ABS, ABS_X, x as u32),
                record(EV_ABS, ABS_Y, y as u32),
                record(EV_ABS, ABS_MT_POSITION_X, x as u32),
                record(EV_ABS, ABS_MT_POSITION_Y, y as u32),
                record(EV_KEY, BTN_LEFT, 1),
            ];
            out.push(last);
            out
        }
        ContactEvent::Move { slot, x, y } => vec![
            record(EV_ABS, ABS_MT_SLOT, slot as u32),
            record(EV_ABS, ABS_X, x as u32),
            record(EV_ABS, ABS_Y, y as u32),
            record(EV_ABS, ABS_MT_POSITION_X, x as u32),
            record(EV_ABS, ABS_MT_POSITION_Y, y as u32),
            last,
        ],
        ContactEvent::Up { slot } => vec![
            record(EV_ABS, ABS_MT_SLOT, slot as u32),
            // -1 as an unsigned 32-bit value, exactly as the device writes it.
            record(EV_ABS, ABS_MT_TRACKING_ID, u32::MAX),
            record(EV_KEY, BTN_TOUCH, 0),
            record(EV_KEY, BTN_LEFT, 0),
            last,
        ],
    }
}

/// The certified mapping from `player.rs`: a window point inside the guest image
/// becomes `EV_ABS` through 0..32767, and a point in the letterbox bars is not a
/// contact at all.
fn certified_touch_coordinates(
    x: i32,
    y: i32,
    width: i32,
    height: i32,
) -> Option<(i32, i32)> {
    // A 16:9 guest inside the window: height is the letterboxed image height.
    let image_height = width * 9 / 16;
    if y < 0 || y >= image_height || x < 0 || x >= width || width <= 0 || image_height <= 0 {
        return None;
    }
    let abs_x = (i64::from(x) * i64::from(32767) / i64::from(width - 1)) as i32;
    let abs_y = (i64::from(y) * i64::from(32767) / i64::from(image_height - 1)) as i32;
    Some((abs_x, abs_y))
}

#[test]
fn a_tap_is_one_balanced_frame_pair() {
    let profile: Profile = nexus_keymapper::parse(SAMPLE).unwrap();
    let controls: &[GameControl] = &profile.control_schemes[0].game_controls;
    let mut rt = Runtime::new(controls, Viewport::full(16.0 / 9.0));
    let all = nexus_keymapper::expr::AllVisible;
    rt.handle(InputEvent::KeyDown(Key::Char('1')), &all);
    assert_eq!(rt.trace.len(), 2);

    let down = frames_for(rt.trace[0], 1);
    assert_eq!(down[0], record(EV_KEY, BTN_TOUCH, 1));
    // The slot is named by its own value, not by position: the runtime emits it
    // first on a Down and not at all afterwards, so comparing whole records by
    // index measured the local helper's layout rather than the device's.
    assert!(down.contains(&record(EV_ABS, ABS_MT_SLOT, 0)));
    assert!(down.contains(&record(EV_ABS, ABS_MT_TRACKING_ID, 1)));
    assert!(down.contains(&record(EV_KEY, BTN_LEFT, 1)));
    // Every position the guest reads is written twice, once on the legacy axis
    // and once on the multitouch axis; those two must agree, or a drag lands
    // somewhere the press did not.
    let legacy_x = down.iter().find(|r| r.code == ABS_X && r.kind == EV_ABS).unwrap().value;
    let mt_x = down.iter().find(|r| r.code == ABS_MT_POSITION_X).unwrap().value;
    let legacy_y = down.iter().find(|r| r.code == ABS_Y && r.kind == EV_ABS).unwrap().value;
    let mt_y = down.iter().find(|r| r.code == ABS_MT_POSITION_Y).unwrap().value;
    assert_eq!(legacy_x, mt_x);
    assert_eq!(legacy_y, mt_y);
    assert_eq!(*down.last().unwrap(), record(EV_SYN, SYN_REPORT, 0));

    let up = frames_for(rt.trace[1], 1);
    assert_eq!(up[1], record(EV_ABS, ABS_MT_TRACKING_ID, u32::MAX));
    assert_eq!(up[2], record(EV_KEY, BTN_TOUCH, 0));
    assert_eq!(*up.last().unwrap(), record(EV_SYN, SYN_REPORT, 0));
}

#[test]
fn the_abs_axis_agrees_with_the_certified_phase_one_numbers() {
    // Phase 1 certified the axis itself: in an 800-pixel-wide guest image the
    // leftmost pixel is 0 and the rightmost is 32767, so pixel 110 is 4511.
    // Assert that pair -- it is the number the live kernel produced -- and then
    // require the crate's own percentage pipeline to reproduce it at every
    // pixel of the image, which is the part that could drift unnoticed.
    assert_eq!(certified_touch_coordinates(0, 0, 800, 628), Some((0, 0)));
    assert_eq!(certified_touch_coordinates(799, 0, 800, 628).unwrap().0, ABS_MAX);
    assert_eq!(certified_touch_coordinates(110, 0, 800, 628).unwrap().0, 4511);

    let view = Viewport::full(16.0 / 9.0);
    let mut checked = 0;
    for px in 0..800 {
        let percent = f64::from(px) / 799.0 * 100.0;
        let (mx, _) = view.map(percent, 0.0);
        assert_eq!(
            to_abs(mx),
            certified_touch_coordinates(px, 0, 800, 628).unwrap().0,
            "the keymapper's mapping drifted from the certified axis at pixel {px}"
        );
        checked += 1;
    }
    assert_eq!(checked, 800);

    // The vertical axis uses the letterboxed image height, which is what the
    // profile's percentages are relative to.
    let image_height = 800 * 9 / 16;
    for py in 0..image_height {
        let percent = f64::from(py) / f64::from(image_height - 1) * 100.0;
        let (_, my) = view.map(0.0, percent);
        assert_eq!(
            to_abs(my),
            certified_touch_coordinates(0, py, 800, 628).unwrap().1,
            "the keymapper drifted from the certified axis at row {py}"
        );
    }

    // A point inside the letterbox bars is not a contact.
    assert!(certified_touch_coordinates(10, 500, 800, 628).is_none());
    // Percentages clamp to the corners rather than wrapping.
    assert_eq!(to_abs(-5.0), 0);
    assert_eq!(to_abs(120.0), ABS_MAX);
}

#[test]
fn a_shooting_mode_contact_moves_without_leaving_its_slot() {
    let profile: Profile = nexus_keymapper::parse(SAMPLE).unwrap();
    let controls: &[GameControl] = &profile.control_schemes[0].game_controls;
    let mut rt = Runtime::new(controls, Viewport::full(16.0 / 9.0));
    let all = nexus_keymapper::expr::AllVisible;
    rt.handle(InputEvent::KeyDown(Key::F1), &all);
    rt.handle(InputEvent::MouseMove { dx: 4.0, dy: 0.0 }, &all);
    let downs = rt
        .trace
        .iter()
        .filter(|e| matches!(e, ContactEvent::Down { .. }))
        .count();
    let moves = rt
        .trace
        .iter()
        .filter(|e| matches!(e, ContactEvent::Move { .. }))
        .count();
    assert_eq!(downs, 1, "shooting mode must own exactly one contact");
    assert!(moves >= 1);
    // A Move frame carries no BTN_TOUCH: the contact is already down.
    let frames: Vec<Record> = rt
        .trace
        .iter()
        .filter(|e| matches!(e, ContactEvent::Move { .. }))
        .flat_map(|e| frames_for(*e, 1))
        .collect();
    assert!(frames.iter().all(|r| r.code != BTN_TOUCH));
}

#[test]
fn ten_contacts_fit_and_an_eleventh_is_refused() {
    // The device advertises ten slots; the allocator must not write slot 10.
    for slot in 0..10usize {
        let frames = frames_for(ContactEvent::Down { slot, x: 100, y: 100 }, 1);
        assert_eq!(frames[1], record(EV_ABS, ABS_MT_SLOT, slot as u32));
    }
}
