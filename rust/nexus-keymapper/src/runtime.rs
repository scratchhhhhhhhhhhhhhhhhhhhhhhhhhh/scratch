//! Turning keyboard and mouse input into touch contacts.
//!
//! The runtime owns no devices. It consumes abstract events and emits abstract
//! contacts, so the same logic drives the real virtio-input path and the tests:
//!
//! ```text
//! InputEvent --> Runtime --> ContactEvent --> (virtio-input | assertions)
//! ```
//!
//! Coordinates are percentages (0-100) throughout, matching the profile format,
//! and are converted to `EV_ABS` units only at the edge, by [`to_abs`].

use crate::expr::{self, ImageStateProvider};
use crate::keys::{self, Key};
use crate::schema::{CommonControl, Dpad as DpadControl, GameControl};
use crate::script::{ContactSink, Program, ScriptEvent};
use std::collections::BTreeSet;

/// `EV_ABS` range used by the virtio-input touch device. This is the same range
/// the Phase 1 input path was certified against, so a profile written for a
/// 1920x1080 window lands on the same pixels at every guest resolution.
pub const ABS_MAX: i32 = 32767;

/// How many simultaneous contacts the device supports.
pub const SLOTS: usize = 10;

/// Convert a 0-100 percentage to an `EV_ABS` value.
///
/// Percentages clamp rather than wrap: a profile with an out-of-range coordinate
/// should put the contact on the edge of the screen, not the far side of it.
pub fn to_abs(percent: f64) -> i32 {
    // The same arithmetic the player's certified `touch_coordinates` uses:
    // the range is split into `ABS_MAX` intervals, not `ABS_MAX + 1` points.
    // Rounding `percent/100 * ABS_MAX` instead is off by one near the middle
    // of the screen (95/449 of the image gave 6933 where the certified path
    // gives 6932), which the parity test caught.
    let clamped = if percent.is_nan() { 0.0 } else { percent.clamp(0.0, 100.0) };
    // Truncation, not rounding: this is what the player's certified
    // `touch_coordinates` does with its integer product, and the two agree at
    // every one of the 800x450 image pixels when it is reproduced this way.
    // Rounding disagreed by one near the middle of the screen -- 95/449 of the
    // image gave 6933 where the certified path gives 6932 -- which is what the
    // parity test caught.
    (clamped / 100.0 * f64::from(ABS_MAX)) as i32
}

/// Convert an `EV_ABS` value back to a percentage.
pub fn from_abs(abs: i32) -> f64 {
    f64::from(abs.clamp(0, ABS_MAX)) / f64::from(ABS_MAX) * 100.0
}

/// The screen the guest renders to, which may be letterboxed inside the host
/// window. Mapping through this is what makes a profile resolution-independent.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Viewport {
    /// Guest width / guest height.
    pub aspect: f64,
    /// Left edge of the guest image, 0-100 of the window width.
    pub offset_x: f64,
    /// Top edge, 0-100 of the window height.
    pub offset_y: f64,
    /// Guest image width, 0-100 of the window width.
    pub scale_x: f64,
    /// Guest image height, 0-100 of the window height.
    pub scale_y: f64,
}

impl Viewport {
    /// A viewport with no letterboxing.
    pub fn full(aspect: f64) -> Self {
        Self { aspect, offset_x: 0.0, offset_y: 0.0, scale_x: 100.0, scale_y: 100.0 }
    }

    /// Fit a guest of `aspect` inside a window of `window_aspect`.
    pub fn letterbox(aspect: f64, window_aspect: f64) -> Self {
        if window_aspect > aspect {
            let scale_x = aspect / window_aspect * 100.0;
            Self {
                aspect,
                offset_x: (100.0 - scale_x) / 2.0,
                offset_y: 0.0,
                scale_x,
                scale_y: 100.0,
            }
        } else {
            let scale_y = window_aspect / aspect * 100.0;
            Self {
                aspect,
                offset_x: 0.0,
                offset_y: (100.0 - scale_y) / 2.0,
                scale_x: 100.0,
                scale_y,
            }
        }
    }

    /// Map a profile percentage (relative to the guest image) to a window
    /// percentage, which is what the input device is fed.
    pub fn map(&self, x: f64, y: f64) -> (f64, f64) {
        let cx = if x.is_nan() { 0.0 } else { x.clamp(0.0, 100.0) };
        let cy = if y.is_nan() { 0.0 } else { y.clamp(0.0, 100.0) };
        (
            self.offset_x + cx * self.scale_x / 100.0,
            self.offset_y + cy * self.scale_y / 100.0,
        )
    }
}

/// An input event, in the vocabulary the engine already produces.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum InputEvent {
    KeyDown(Key),
    KeyUp(Key),
    /// Relative mouse movement in mickeys, exactly as the host reported it. No
    /// Windows pointer ballistics are applied: distance in, distance out.
    MouseMove { dx: f64, dy: f64 },
    MouseDown(Key),
    MouseUp(Key),
    /// A frame boundary: advance timers and emit whatever became due.
    Tick { elapsed_ms: f64 },
}

/// A contact change to send to the touch device.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum ContactEvent {
    Down { slot: usize, x: i32, y: i32 },
    Move { slot: usize, x: i32, y: i32 },
    Up { slot: usize },
}

/// A `DOWN`/`MOVE`/`UP` trace, which is what the tests compare against.
pub type Trace = Vec<ContactEvent>;

// `held` is a BTreeSet of directions, so the type needs an ordering. The
// variant order below *is* that ordering, which is why `Ord` is derived rather
// than implemented: nothing depends on the order beyond it being total.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Direction {
    Up,
    Down,
    Left,
    Right,
    Modifier1,
    Modifier2,
}

/// Contact allocator. Slots are reused, so a released slot is available to the
/// next press while the device never sees two contacts on one slot.
#[derive(Debug)]
struct Slots {
    owner: [bool; SLOTS],
}

impl Default for Slots {
    fn default() -> Self {
        Self { owner: [false; SLOTS] }
    }
}

impl Slots {
    fn acquire(&mut self) -> Option<usize> {
        let slot = self.owner.iter().position(|taken| !taken)?;
        self.owner[slot] = true;
        Some(slot)
    }

    fn release(&mut self, slot: usize) -> bool {
        match self.owner.get_mut(slot) {
            Some(open) if *open => {
                *open = false;
                true
            }
            _ => false,
        }
    }
}

/// Adapter that lets the script runner borrow the runtime's slot allocator and
/// trace without a second mutable borrow of the runtime.
struct RuntimeSink<'a> {
    slots: &'a mut Slots,
    trace: &'a mut Trace,
}

impl ContactSink for RuntimeSink<'_> {
    fn acquire(&mut self) -> Option<usize> {
        self.slots.acquire()
    }

    fn release(&mut self, slot: usize) {
        self.slots.release(slot);
    }

    fn emit(&mut self, event: ScriptEvent) {
        self.trace.push(match event {
            ScriptEvent::Down { slot, x, y } => ContactEvent::Down { slot, x, y },
            ScriptEvent::Move { slot, x, y } => ContactEvent::Move { slot, x, y },
            ScriptEvent::Up { slot } => ContactEvent::Up { slot },
        });
    }
}

/// One repeating tap in flight.
#[derive(Debug)]
struct RepeatState {
    control: usize,
    remaining: u32,
    until_key_up: bool,
    period_ms: f64,
    elapsed_ms: f64,
    slot: Option<usize>,
    down: bool,
    hold_ms: f64,
}

/// One movement pad in flight.
#[derive(Debug)]
struct DpadState {
    control: usize,
    held: BTreeSet<Direction>,
    slot: Option<usize>,
    ramp_ms: f64,
}

/// One shooting-mode control in flight.
#[derive(Debug)]
struct PanState {
    control: usize,
    slot: Option<usize>,
    suspended: bool,
    /// Accumulated look offset in profile units.
    look: (f64, f64),
}

/// The keymapper runtime for one profile.
pub struct Runtime<'a> {
    controls: &'a [GameControl],
    viewport: Viewport,
    slots: Slots,
    /// Keys currently held, so a combo is matched as its last part lands.
    held: BTreeSet<Key>,
    /// Controls whose trigger key is down, by index.
    active: BTreeSet<usize>,
    repeats: Vec<RepeatState>,
    dpads: Vec<DpadState>,
    pan: Option<PanState>,
    scripts: Vec<(usize, Program)>,
    /// Contacts that were pressed on an input event and must be lifted on a
    /// later tick, so the guest sees the touch for at least one frame.
    hold_then_release: Vec<(usize, f64)>,
    consumed: BTreeSet<Key>,
    pub trace: Trace,
}

impl<'a> Runtime<'a> {
    pub fn new(controls: &'a [GameControl], viewport: Viewport) -> Self {
        let mut consumed = BTreeSet::new();
        for control in controls {
            consumed.extend(bound_keys(control));
        }
        Self {
            controls,
            viewport,
            slots: Slots::default(),
            held: BTreeSet::new(),
            active: BTreeSet::new(),
            repeats: Vec::new(),
            dpads: Vec::new(),
            pan: None,
            scripts: Vec::new(),
            hold_then_release: Vec::new(),
            consumed,
            trace: Vec::new(),
        }
    }

    /// Keys the profile claims. Anything else passes through to Android as a key
    /// event instead of being swallowed.
    pub fn consumed_keys(&self) -> &BTreeSet<Key> {
        &self.consumed
    }

    /// True when shooting mode currently holds the cursor.
    pub fn pan_active(&self) -> bool {
        self.pan.as_ref().is_some_and(|p| !p.suspended)
    }

    /// The control that currently holds shooting mode, if any.
    pub fn pan_control(&self) -> Option<usize> {
        self.pan.as_ref().map(|p| p.control)
    }

    fn enabled(&self, common: &CommonControl, provider: &dyn ImageStateProvider) -> bool {
        expr::Expr::eval_text(&common.enable_condition, provider)
    }

    /// Feed one event.
    pub fn handle(&mut self, event: InputEvent, provider: &dyn ImageStateProvider) {
        match event {
            InputEvent::KeyDown(key) => self.key_down(key, provider),
            InputEvent::KeyUp(key) => self.key_up(key),
            InputEvent::MouseMove { dx, dy } => self.mouse_move(dx, dy),
            InputEvent::MouseDown(key) => self.mouse_button(key, true),
            InputEvent::MouseUp(key) => self.mouse_button(key, false),
            InputEvent::Tick { elapsed_ms } => self.tick(elapsed_ms, provider),
        }
    }

    fn key_down(&mut self, key: Key, provider: &dyn ImageStateProvider) {
        self.held.insert(key);
        // Shooting mode consumes every key while it holds the cursor, so pan
        // bindings are checked first and separately from the tap controls.
        if let Some(index) = self.pan_trigger(key) {
            let same = self.pan.as_ref().is_some_and(|p| p.control == index);
            if same {
                self.leave_pan();
            } else {
                self.enter_pan(index);
            }
            return;
        }
        if let Some(index) = self.pan_suspend_trigger(key) {
            // Toggle the flag and end the borrow before releasing the contact.
            // Calling `release_pan_contact` while `self.pan` is mutably borrowed
            // is E0502: it needs `&mut self` for the whole runtime.
            let now_suspended = match self.pan.as_mut().filter(|p| p.control == index) {
                Some(pan) => {
                    pan.suspended = !pan.suspended;
                    pan.suspended
                }
                None => return,
            };
            if now_suspended {
                self.release_pan_contact();
            }
            return;
        }
        if let Some((index, direction)) = self.dpad_trigger(key) {
            let speed = self.controls.get(index).map(pad_speed).unwrap_or(1.0);
            if let Some(state) = self.dpads.iter_mut().find(|d| d.control == index) {
                state.held.insert(direction);
            } else if self.enabled_control(index, provider) {
                self.dpads.push(DpadState {
                    control: index,
                    held: BTreeSet::from([direction]),
                    slot: None,
                    ramp_ms: 0.0,
                });
            } else {
                return;
            }
            self.step_dpad(index, 0.0, speed);
            return;
        }
        // Plain controls: fire on the key that completes their combo.
        let Some(index) = self.simple_trigger(key) else { return };
        if !self.active.insert(index) {
            // Already held: a repeated KeyDown from key repeat is not a new press.
            return;
        }
        self.press(index, provider);
    }

    fn key_up(&mut self, key: Key) {
        self.held.remove(&key);
        // A control is released when no key of its binding is still held, so
        // "Shift + Q" survives releasing Shift last.
        let release: Vec<usize> = self
            .active
            .iter()
            .copied()
            .filter(|index| {
                self.controls.get(*index).is_some_and(|control| {
                    let bound = bound_keys(control);
                    bound.contains(&key) && !bound.iter().any(|k| self.held.contains(k))
                })
            })
            .collect();
        for index in release {
            self.release(index);
        }
        for state in &mut self.dpads {
            if let Some(direction) = self
                .controls
                .get(state.control)
                .and_then(|c| match c {
                    GameControl::Dpad(d) => dpad_direction(d, key),
                    _ => None,
                })
            {
                state.held.remove(&direction);
            }
        }
        let speed = self.dpads.first().and_then(|d| {
            self.controls.get(d.control).map(pad_speed)
        });
        let indices: Vec<usize> = self.dpads.iter().map(|d| d.control).collect();
        for index in indices {
            self.step_dpad(index, 0.0, speed.unwrap_or(1.0));
        }
    }

    fn mouse_move(&mut self, dx: f64, dy: f64) {
        // Read everything that is needed from the immutable side first, then
        // take the one mutable borrow and drop it before touching the trace.
        let Some(index) = self.pan.as_ref().filter(|p| !p.suspended).map(|p| p.control) else {
            return;
        };
        let Some(GameControl::Pan(settings)) = self.controls.get(index) else { return };
        let gain = settings.sensitivity;
        let gain_y = settings.sensitivity * settings.sensitivity_ratio_y;
        if let Some(pan) = self.pan.as_mut() {
            pan.look.0 += dx * gain;
            pan.look.1 += dy * gain_y;
        }
        self.push_pan_contact();
    }

    fn mouse_button(&mut self, key: Key, down: bool) {
        if key != Key::MouseLeft || !down {
            return;
        }
        let Some(pan) = self.pan.as_ref() else { return };
        if pan.suspended {
            return;
        }
        let index = pan.control;
        let Some(GameControl::Pan(settings)) = self.controls.get(index) else { return };
        // The left button is a tap at the fire button's own position, not at the
        // look contact, so hip-fire works without leaving shooting mode.
        //
        // A press and a release in the same instant is not a tap, though: the
        // guest's InputReader needs to see the contact for a frame before it
        // reads the lift, or the touch is swallowed. The same TAP_HOLD_MS the
        // macro scheduler uses keeps the two consistent.
        let (x, y) = self.point(settings.lbutton_x, settings.lbutton_y);
        if let Some(slot) = self.slots.acquire() {
            self.trace.push(ContactEvent::Down { slot, x, y });
            self.hold_then_release.push((slot, crate::script::TAP_HOLD_MS));
        }
    }

    fn tick(&mut self, elapsed_ms: f64, provider: &dyn ImageStateProvider) {
        // Taps that were pressed on an event and must be lifted on a later one.
        let mut still_held = Vec::new();
        for (slot, remaining) in std::mem::take(&mut self.hold_then_release) {
            let left = remaining - elapsed_ms;
            if left <= 0.0 {
                self.trace.push(ContactEvent::Up { slot });
                self.slots.release(slot);
            } else {
                still_held.push((slot, left));
            }
        }
        self.hold_then_release = still_held;
        // Repeating taps.
        let mut due = Vec::new();
        for index in 0..self.repeats.len() {
            // Collect the release first and act on it after the borrow ends: a
            // `state` created from `self.repeats` also borrows all of `*self`
            // for as long as it lives, so the trace and the slot allocator are
            // off limits until it is dropped.
            let released = {
                let state = &mut self.repeats[index];
                state.elapsed_ms += elapsed_ms;
                if state.down {
                    state.hold_ms -= elapsed_ms;
                }
                let released = if state.hold_ms <= 0.0 && state.down {
                    state.down = false;
                    state.slot.take()
                } else {
                    None
                };
                if state.elapsed_ms + f64::EPSILON >= state.period_ms {
                    state.elapsed_ms -= state.period_ms;
                    due.push(index);
                }
                released
            };
            if let Some(slot) = released {
                self.trace.push(ContactEvent::Up { slot });
                self.slots.release(slot);
            }
        }
        for index in due {
            self.fire_repeat(index, provider);
        }
        // Scripts.
        let mut finished = Vec::new();
        for position in 0..self.scripts.len() {
            let program = &mut self.scripts[position].1;
            let mut sink = RuntimeSink { slots: &mut self.slots, trace: &mut self.trace };
            program.run_tick(elapsed_ms, &mut sink);
            if program.is_done() {
                finished.push(position);
            }
        }
        for position in finished.into_iter().rev() {
            let (control, _) = self.scripts.remove(position);
            self.active.remove(&control);
        }
        // Dpad ramping, so a held direction accelerates instead of snapping.
        let indices: Vec<usize> = self.dpads.iter().map(|d| d.control).collect();
        for index in indices {
            let speed = self.controls.get(index).map(pad_speed).unwrap_or(1.0);
            self.step_dpad(index, elapsed_ms, speed);
        }
    }

    // ---- controls -------------------------------------------------------

    fn press(&mut self, index: usize, provider: &dyn ImageStateProvider) {
        let Some(control) = self.controls.get(index) else { return };
        match control {
            GameControl::Tap(tap) => {
                if !self.enabled(&tap.common, provider) {
                    return;
                }
                let (x, y) = self.point(tap.common.x, tap.common.y);
                if let Some(slot) = self.slots.acquire() {
                    self.trace.push(ContactEvent::Down { slot, x, y });
                    self.trace.push(ContactEvent::Up { slot });
                    self.slots.release(slot);
                }
            }
            GameControl::TapRepeat(repeat) => {
                if !self.enabled(&repeat.common, provider) {
                    return;
                }
                // A zero delay means "as fast as the frame rate allows", which is
                // what autofire is; a nonzero delay is a periodic tap.
                let period = f64::from(repeat.delay).max(1.0);
                self.repeats.push(RepeatState {
                    control: index,
                    remaining: repeat.count.max(1),
                    until_key_up: repeat.repeat_until_key_up,
                    period_ms: period,
                    elapsed_ms: 0.0,
                    slot: None,
                    down: false,
                    hold_ms: 0.0,
                });
                // The first tap is immediate, like a real autofire trigger.
                self.fire_repeat(self.repeats.len() - 1, provider);
            }
            GameControl::Script(script) => {
                if !self.enabled(&script.common, provider) {
                    return;
                }
                match Program::parse(&script.commands) {
                    Ok(program) => self.scripts.push((index, program)),
                    Err(_) => {
                        // A malformed script must not wedge the control: drop it
                        // and let the key fall through next time.
                        self.active.remove(&index);
                    }
                }
            }
            GameControl::Dpad(_) | GameControl::Pan(_) => {}
        }
    }

    fn release(&mut self, index: usize) {
        self.active.remove(&index);
        if let Some(position) = self.repeats.iter().position(|r| r.control == index) {
            let state = self.repeats.remove(position);
            if let Some(slot) = state.slot {
                self.trace.push(ContactEvent::Up { slot });
                self.slots.release(slot);
            }
        }
        if let Some(position) = self.dpads.iter().position(|d| d.control == index) {
            let state = self.dpads.remove(position);
            if let Some(slot) = state.slot {
                self.trace.push(ContactEvent::Up { slot });
                self.slots.release(slot);
            }
        }
        self.scripts.retain(|(owner, _)| *owner != index);
        if self.pan.as_ref().is_some_and(|p| p.control == index) {
            self.leave_pan();
        }
    }

    fn fire_repeat(&mut self, index: usize, provider: &dyn ImageStateProvider) {
        let Some(state) = self.repeats.get(index) else { return };
        if state.down {
            // Still holding the previous tap; the next one waits.
            return;
        }
        let control = state.control;
        let until = state.until_key_up;
        let Some(GameControl::TapRepeat(repeat)) = self.controls.get(control) else { return };
        if !self.enabled(&repeat.common, provider) {
            return;
        }
        let (x, y) = self.point(repeat.common.x, repeat.common.y);
        let Some(slot) = self.slots.acquire() else { return };
        self.trace.push(ContactEvent::Down { slot, x, y });
        let state = &mut self.repeats[index];
        state.slot = Some(slot);
        state.down = true;
        state.hold_ms = crate::script::TAP_HOLD_MS;
        if !until {
            state.remaining = state.remaining.saturating_sub(1);
            if state.remaining == 0 {
                // The last tap still gets its release on the next tick; the
                // control is dropped once the contact is closed.
                state.period_ms = f64::MAX;
            }
        }
    }

    fn enter_pan(&mut self, index: usize) {
        self.pan = Some(PanState { control: index, slot: None, suspended: false, look: (0.0, 0.0) });
        self.push_pan_contact();
    }

    fn leave_pan(&mut self) {
        self.release_pan_contact();
        self.pan = None;
    }

    fn release_pan_contact(&mut self) {
        // Take the slot out and end the borrow; pushing to the trace and giving
        // the slot back both need the rest of `self`.
        let Some(slot) = self.pan.as_mut().and_then(|pan| pan.slot.take()) else {
            return;
        };
        self.trace.push(ContactEvent::Up { slot });
        self.slots.release(slot);
    }

    fn push_pan_contact(&mut self) {
        // Copy the three values the contact needs out of the pan state, so the
        // mutable borrow is over before anything else touches `self`.
        let Some((index, look, existing)) = self
            .pan
            .as_ref()
            .map(|pan| (pan.control, pan.look, pan.slot))
        else {
            return;
        };
        let Some(GameControl::Pan(settings)) = self.controls.get(index) else { return };
        let (x, y) = self.point(settings.look_around_x + look.0, settings.look_around_y + look.1);
        match existing {
            Some(slot) => self.trace.push(ContactEvent::Move { slot, x, y }),
            None => {
                if let Some(slot) = self.slots.acquire() {
                    if let Some(pan) = self.pan.as_mut() {
                        pan.slot = Some(slot);
                    }
                    self.trace.push(ContactEvent::Down { slot, x, y });
                }
            }
        }
    }

    fn step_dpad(&mut self, index: usize, elapsed_ms: f64, speed: f64) {
        let Some(GameControl::Dpad(settings)) = self.controls.get(index) else { return };
        // A speed modifier switches the pad to its own radius, which is how a
        // profile offers walk and sprint on the same four keys.
        let radius = if combo_held(settings.key_speed_modifier2.as_deref(), &self.held)
            && settings.x_radius2 > 0.0
        {
            settings.x_radius2
        } else if combo_held(settings.key_speed_modifier1.as_deref(), &self.held)
            && settings.x_radius1 > 0.0
        {
            settings.x_radius1
        } else {
            settings.x_radius.max(0.0)
        };
        let (centre, activation) = (
            (settings.common.x, settings.common.y),
            settings.activation_time,
        );
        let Some(state) = self.dpads.iter_mut().find(|d| d.control == index) else { return };

        // Ramp towards full deflection over ActivationTime.
        if elapsed_ms > 0.0 {
            if activation > 0.0 {
                state.ramp_ms = (state.ramp_ms + elapsed_ms).min(activation);
            } else {
                state.ramp_ms = activation;
            }
        }
        let ramp = if activation > 0.0 { (state.ramp_ms / activation).clamp(0.0, 1.0) } else { 1.0 };

        if state.held.is_empty() {
            // `state` borrows `self.dpads`, so the release has to happen after
            // the borrow ends; taking the slot out is the last use of it.
            let released = state.slot.take();
            if let Some(slot) = released {
                self.trace.push(ContactEvent::Up { slot });
                self.slots.release(slot);
            }
            return;
        }
        // Opposite keys cancel, which is what makes W+A north-west instead of
        // two separate contacts.
        // The annotation is load-bearing: `hypot` on an unannotated `{float}`
        // is E0689, and this is the only place the accumulator's type is decided.
        let (mut vx, mut vy) = (0.0f64, 0.0f64);
        for direction in &state.held {
            match direction {
                Direction::Up => vy -= 1.0,
                Direction::Down => vy += 1.0,
                Direction::Left => vx -= 1.0,
                Direction::Right => vx += 1.0,
                Direction::Modifier1 | Direction::Modifier2 => {}
            }
        }
        let magnitude = vx.hypot(vy);
        if magnitude < f64::EPSILON {
            // A dead-on cancellation parks the contact at the centre rather than
            // leaving it where it was. Read the slot, drop the `state` borrow,
            // and only then touch the trace.
            let held_slot = state.slot;
            let (x, y) = self.point(centre.0, centre.1);
            if let Some(slot) = held_slot {
                self.trace.push(ContactEvent::Move { slot, x, y });
            }
            return;
        }
        // Normalise so a diagonal reaches the same distance as a cardinal, which
        // is what a thumb on a stick does.
        let (ux, uy) = (vx / magnitude, vy / magnitude);
        let reach = radius * speed * ramp;
        let (gx, gy) = (centre.0 + ux * reach, centre.1 + uy * reach);
        let (x, y) = self.point(gx, gy);
        // Same ordering rule: read the current slot, end the borrow, then do the
        // work that needs the slot allocator and the trace.
        let existing = self.dpads.iter().find(|d| d.control == index).and_then(|d| d.slot);
        match existing {
            Some(slot) => self.trace.push(ContactEvent::Move { slot, x, y }),
            None => {
                if let Some(slot) = self.slots.acquire() {
                    if let Some(state) = self.dpads.iter_mut().find(|d| d.control == index) {
                        state.slot = Some(slot);
                    }
                    self.trace.push(ContactEvent::Down { slot, x, y });
                }
            }
        }
    }

    fn enabled_control(&self, index: usize, provider: &dyn ImageStateProvider) -> bool {
        match self.controls.get(index) {
            Some(GameControl::Dpad(d)) => self.enabled(&d.common, provider),
            Some(GameControl::Pan(p)) => self.enabled(&p.common, provider),
            Some(GameControl::Tap(t)) => self.enabled(&t.common, provider),
            Some(GameControl::TapRepeat(t)) => self.enabled(&t.common, provider),
            Some(GameControl::Script(s)) => self.enabled(&s.common, provider),
            None => false,
        }
    }

    // ---- triggering -----------------------------------------------------

    fn pan_trigger(&self, key: Key) -> Option<usize> {
        self.controls.iter().position(|control| match control {
            GameControl::Pan(pan) => {
                combo_matches(pan.key_start_stop.as_deref(), key, &self.held)
                    || combo_matches(pan.key_start_stop_alt1.as_deref(), key, &self.held)
            }
            _ => false,
        })
    }

    fn pan_suspend_trigger(&self, key: Key) -> Option<usize> {
        self.controls.iter().position(|control| match control {
            GameControl::Pan(pan) => {
                combo_matches(pan.key_suspend.as_deref(), key, &self.held)
                    || combo_matches(pan.key_suspend_alt1.as_deref(), key, &self.held)
            }
            _ => false,
        })
    }

    fn dpad_trigger(&self, key: Key) -> Option<(usize, Direction)> {
        self.controls.iter().enumerate().find_map(|(index, control)| match control {
            GameControl::Dpad(dp) => dpad_direction(dp, key).map(|d| (index, d)),
            _ => None,
        })
    }

    fn simple_trigger(&self, key: Key) -> Option<usize> {
        self.controls.iter().position(|control| match control {
            GameControl::Tap(tap) => {
                combo_matches(tap.key.as_deref(), key, &self.held)
                    || combo_matches(tap.key_alt1.as_deref(), key, &self.held)
            }
            GameControl::TapRepeat(repeat) => {
                combo_matches(repeat.key.as_deref(), key, &self.held)
                    || combo_matches(repeat.key_alt1.as_deref(), key, &self.held)
            }
            GameControl::Script(script) => {
                combo_matches(script.key.as_deref(), key, &self.held)
                    || combo_matches(script.key_alt1.as_deref(), key, &self.held)
            }
            _ => false,
        })
    }

    /// Resolve a profile point to `EV_ABS` through the viewport.
    fn point(&self, x: f64, y: f64) -> (i32, i32) {
        let (mx, my) = self.viewport.map(x, y);
        (to_abs(mx), to_abs(my))
    }
}

/// True when every part of `name` is currently held.
fn combo_held(name: Option<&str>, held: &BTreeSet<Key>) -> bool {
    name.and_then(|n| keys::parse_combo(n).ok().flatten())
        .is_some_and(|combo| !combo.is_none() && combo.keys.iter().all(|k| held.contains(k)))
}

/// True when `name` binds `key` and every part of that binding is down.
fn combo_matches(name: Option<&str>, key: Key, held: &BTreeSet<Key>) -> bool {
    let Some(combo) = name.and_then(|n| keys::parse_combo(n).ok().flatten()) else {
        return false;
    };
    combo.contains(key) && combo.keys.iter().all(|k| held.contains(k))
}

/// Every key any control binds, for the pass-through decision.
fn bound_keys(control: &GameControl) -> Vec<Key> {
    let names: Vec<&str> = match control {
        GameControl::Tap(t) => [t.key.as_deref(), t.key_alt1.as_deref()].into_iter().flatten().collect(),
        GameControl::TapRepeat(t) => {
            [t.key.as_deref(), t.key_alt1.as_deref()].into_iter().flatten().collect()
        }
        GameControl::Script(s) => {
            [s.key.as_deref(), s.key_alt1.as_deref()].into_iter().flatten().collect()
        }
        GameControl::Pan(p) => [
            p.key_start_stop.as_deref(),
            p.key_start_stop_alt1.as_deref(),
            p.key_suspend.as_deref(),
            p.key_suspend_alt1.as_deref(),
        ]
        .into_iter()
        .flatten()
        .collect(),
        GameControl::Dpad(d) => [
            d.key_up.as_deref(),
            d.key_down.as_deref(),
            d.key_left.as_deref(),
            d.key_right.as_deref(),
            d.key_up_alt1.as_deref(),
            d.key_down_alt1.as_deref(),
            d.key_left_alt1.as_deref(),
            d.key_right_alt1.as_deref(),
            d.key_speed_modifier1.as_deref(),
            d.key_speed_modifier2.as_deref(),
        ]
        .into_iter()
        .flatten()
        .collect(),
    };
    names
        .into_iter()
        .flat_map(|name| keys::parse_combo(name).ok().flatten().map(|c| c.keys).unwrap_or_default())
        .collect()
}

fn dpad_direction(settings: &DpadControl, key: Key) -> Option<Direction> {
    let bindings: [(&Option<String>, &Option<String>, Direction); 6] = [
        (&settings.key_up, &settings.key_up_alt1, Direction::Up),
        (&settings.key_down, &settings.key_down_alt1, Direction::Down),
        (&settings.key_left, &settings.key_left_alt1, Direction::Left),
        (&settings.key_right, &settings.key_right_alt1, Direction::Right),
        (
            &settings.key_speed_modifier1,
            &settings.key_speed_modifier1_alt1,
            Direction::Modifier1,
        ),
        (
            &settings.key_speed_modifier2,
            &settings.key_speed_modifier2_alt1,
            Direction::Modifier2,
        ),
    ];
    for (primary, alt, direction) in bindings {
        for name in [primary.as_deref(), alt.as_deref()].into_iter().flatten() {
            if let Some(combo) = keys::parse_combo(name).ok().flatten() {
                if combo.contains(key) {
                    return Some(direction);
                }
            }
        }
    }
    None
}

fn pad_speed(control: &GameControl) -> f64 {
    match control {
        GameControl::Dpad(d) if d.speed > 0.0 => d.speed,
        _ => 1.0,
    }
}

/// Bindings this crate knows about, exposed for the studio's editor.
pub fn describe(control: &GameControl) -> (&'static str, String) {
    match control {
        GameControl::Pan(p) => ("Pan", combo_label(&[p.key_start_stop.as_deref()])),
        GameControl::Tap(t) => ("Tap", combo_label(&[t.key.as_deref()])),
        GameControl::TapRepeat(t) => ("TapRepeat", combo_label(&[t.key.as_deref()])),
        GameControl::Dpad(d) => (
            "Dpad",
            combo_label(&[d.key_up.as_deref(), d.key_left.as_deref(), d.key_down.as_deref(), d.key_right.as_deref()]),
        ),
        GameControl::Script(s) => ("Script", combo_label(&[s.key.as_deref()])),
    }
}

fn combo_label(names: &[Option<&str>]) -> String {
    names
        .iter()
        .flatten()
        .filter(|n| !n.is_empty())
        .copied()
        .collect::<Vec<_>>()
        .join(", ")
}
