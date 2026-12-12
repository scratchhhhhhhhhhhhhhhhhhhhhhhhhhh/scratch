//! Macro command language for `Script` controls.
//!
//! A script is a list of strings, one command each:
//!
//! ```text
//! Tap <x> <y>              press and release at a percentage point
//! Swipe x1 y1 x2 y2 <ms>   drag between two points over a duration
//! wait <ms>                pause, in milliseconds
//! Loop <n>                 repeat the following commands n times
//! EndLoop
//! ```
//!
//! Nothing here sleeps. [`Program::run_tick`] advances the program by a slice of
//! time and emits whatever contacts became due, so a macro can never stall the
//! event loop it runs on.

/// Upper bound on the flattened program, so `Loop 999999` fails to load instead
/// of exhausting memory.
pub const MAX_STEPS: usize = 10_000;

/// How long an autofire contact is held down before it is released, so the guest
/// sees a real press rather than a zero-length one. One frame at 60 Hz.
pub const TAP_HOLD_MS: f64 = 16.0;

/// Gap between commands, so two consecutive taps are two gestures.
pub const SETTLE_MS: f64 = 16.0;

/// One emitted contact action.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum ScriptEvent {
    Down { slot: usize, x: i32, y: i32 },
    Move { x: i32, y: i32, slot: usize },
    Up { slot: usize },
}

/// Contact slots, owned by the caller.
pub trait ContactSink {
    fn acquire(&mut self) -> Option<usize>;
    fn release(&mut self, slot: usize);
    fn emit(&mut self, event: ScriptEvent);
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum Op {
    Tap { x: f64, y: f64 },
    Swipe { from: (f64, f64), to: (f64, f64), ms: f64 },
    Wait { ms: f64 },
}

#[derive(Debug, Clone, Copy, PartialEq)]
struct SwipeState {
    from: (f64, f64),
    to: (f64, f64),
    duration_ms: f64,
    elapsed_ms: f64,
    slot: Option<usize>,
    sent_first: bool,
}

/// A parsed script, ready to advance.
#[derive(Debug, Clone, PartialEq)]
pub struct Program {
    ops: Vec<Op>,
    pc: usize,
    wait_ms: f64,
    swipe: Option<SwipeState>,
    done: bool,
}

impl Program {
    /// Parse command text.
    ///
    /// Unknown commands are skipped so a profile written for another tool still
    /// runs the parts this one understands, but a malformed loop is an error:
    /// guessing where a loop ends would produce a macro that does something the
    /// author did not ask for.
    pub fn parse(commands: &[String]) -> Result<Program, String> {
        let mut it = Lines { lines: commands, pos: 0 };
        let nodes = parse_block(&mut it, 0)?;
        if it.pos < commands.len() {
            return Err(format!("EndLoop without Loop (line {})", it.pos + 1));
        }
        let mut ops = Vec::new();
        flatten(&nodes, &mut ops)?;
        // `ops` is moved into the struct first; the emptiness test has to be
        // read before the move, or it would borrow the value it just gave away.
        let done = ops.is_empty();
        Ok(Program { ops, pc: 0, wait_ms: 0.0, swipe: None, done })
    }

    /// True when nothing is left to run.
    pub fn is_done(&self) -> bool {
        self.done
    }

    /// How many commands are left, for the studio's progress display.
    pub fn remaining(&self) -> usize {
        if self.done {
            0
        } else {
            self.ops.len().saturating_sub(self.pc)
        }
    }

    /// Advance by `elapsed_ms`, emitting contacts through `sink`.
    pub fn run_tick(&mut self, elapsed_ms: f64, sink: &mut dyn ContactSink) {
        if self.done {
            return;
        }
        let mut budget = elapsed_ms.max(0.0);
        // Guards against a zero-duration step looping forever when every op is
        // instantaneous.
        let mut spins = 0;
        loop {
            spins += 1;
            if spins > MAX_STEPS + self.ops.len() + 4 {
                self.done = true;
                return;
            }
            if let Some(state) = self.swipe {
                let step = budget.min(state.duration_ms - state.elapsed_ms);
                // No time left in this tick: the contact cannot move, and
                // emitting a Move at the position it already has is a
                // duplicate. Without this the loop spun here until the guard
                // fired and reported the same point ten thousand times.
                if step <= 0.0 {
                    return;
                }
                let elapsed = state.elapsed_ms + step;
                let t = if state.duration_ms > 0.0 {
                    (elapsed / state.duration_ms).clamp(0.0, 1.0)
                } else {
                    1.0
                };
                let x = state.from.0 + (state.to.0 - state.from.0) * t;
                let y = state.from.1 + (state.to.1 - state.from.1) * t;
                let point = (crate::runtime::to_abs(x), crate::runtime::to_abs(y));
                let mut slot = state.slot;
                if slot.is_none() {
                    slot = sink.acquire();
                }
                let _ = &mut slot;
                match slot {
                    Some(s) => {
                        if state.sent_first {
                            sink.emit(ScriptEvent::Move { x: point.0, y: point.1, slot: s });
                        } else {
                            sink.emit(ScriptEvent::Down { slot: s, x: point.0, y: point.1 });
                        }
                    }
                    None => {
                        // No slot free: the gesture is abandoned rather than
                        // written to a contact the device does not have.
                        if let Some(s) = state.slot {
                            sink.release(s);
                        }
                        self.swipe = None;
                        budget = 0.0;
                        continue;
                    }
                }
                let finished = elapsed + f64::EPSILON >= state.duration_ms;
                if let Some(s) = slot {
                    self.swipe = Some(SwipeState {
                        elapsed_ms: elapsed,
                        slot: Some(s),
                        sent_first: true,
                        ..state
                    });
                }
                if finished {
                    if let Some(s) = slot {
                        sink.emit(ScriptEvent::Up { slot: s });
                        sink.release(s);
                    }
                    self.swipe = None;
                    self.wait_ms = SETTLE_MS;
                }
                budget -= step;
                // `budget + EPSILON <= 0.0` was never true at exactly zero, the
                // one value that matters, so an exhausted tick kept looping.
                if budget <= 0.0 && self.swipe.is_some() {
                    return;
                }
                continue;
            }
            if self.wait_ms > 0.0 {
                let used = budget.min(self.wait_ms);
                self.wait_ms -= used;
                budget -= used;
                if self.wait_ms > f64::EPSILON {
                    return;
                }
                self.wait_ms = 0.0;
            }
            if !self.step(sink) {
                return;
            }
            // An op that costs no time (a tap, a comment) would otherwise run
            // the rest of the program inside this single tick, ignoring the
            // tick's length entirely.
            if budget <= 0.0 {
                return;
            }
        }
    }

    /// Run one op. Returns false when the program must yield.
    fn step(&mut self, sink: &mut dyn ContactSink) -> bool {
        let Some(op) = self.ops.get(self.pc).copied() else {
            self.done = true;
            return false;
        };
        self.pc += 1;
        match op {
            Op::Wait { ms } => {
                self.wait_ms = ms;
                // Continue the loop so the wait is advanced by whatever is left
                // of this tick. Yielding here threw that budget away: a
                // "wait 100" in two ticks of 50 and 60 ms had advanced only 60,
                // which is why the test that follows a wait saw no tap.
                true
            }
            Op::Tap { x, y } => {
                let point = (crate::runtime::to_abs(x), crate::runtime::to_abs(y));
                match sink.acquire() {
                    Some(slot) => {
                        sink.emit(ScriptEvent::Down { slot, x: point.0, y: point.1 });
                        sink.emit(ScriptEvent::Up { slot });
                        sink.release(slot);
                        self.wait_ms = SETTLE_MS;
                    }
                    None => {
                        self.done = true;
                        return false;
                    }
                }
                // A tap is finished the moment its Up is emitted. Returning
                // false here yielded the tick with budget still in hand, so
                // "wait 100 / Tap" never tapped on the tick that finished the
                // wait, and the settle delay below was never spent.
                true
            }
            Op::Swipe { from, to, ms } => {
                // The contact goes down at the start point immediately: a swipe
                // that only appears after its first frame has lost its origin.
                match sink.acquire() {
                    Some(slot) => {
                        sink.emit(ScriptEvent::Down {
                            slot,
                            x: crate::runtime::to_abs(from.0),
                            y: crate::runtime::to_abs(from.1),
                        });
                        self.swipe = Some(SwipeState {
                            from,
                            to,
                            duration_ms: ms,
                            elapsed_ms: 0.0,
                            slot: Some(slot),
                            sent_first: true,
                        });
                    }
                    None => {
                        // No slot free: skip the gesture rather than write to a
                        // contact the device does not have.
                        self.wait_ms = SETTLE_MS;
                        return true;
                    }
                }
                // The contact is down, so the swipe is now in flight: hand the
                // rest of this tick to the swipe branch above, which is what
                // moves the contact to its second point inside the same tick.
                // Returning false here emitted the Down and then stopped, so a
                // 50 ms slice of a 100 ms swipe contained no motion at all.
                true
            }
        }
    }
}

#[derive(Debug)]
struct Lines<'a> {
    lines: &'a [String],
    pos: usize,
}

#[derive(Debug)]
enum Node {
    Op(Op),
    Loop { count: u32, body: Vec<Node> },
}

fn parse_block(it: &mut Lines<'_>, depth: usize) -> Result<Vec<Node>, String> {
    if depth > 8 {
        // A line number, not just the complaint. The engine's own validator
        // reports the index of the command that failed, and without one an
        // author with a forty-line script has to bisect it by hand.
        return Err(format!("loops nested too deeply (line {})", it.pos + 1));
    }
    let mut body = Vec::new();
    while it.pos < it.lines.len() {
        let text = it.lines[it.pos].trim().to_string();
        it.pos += 1;
        if text.is_empty() {
            continue;
        }
        let mut parts = text.split_whitespace();
        let head = parts.next().unwrap_or("");
        match head.to_ascii_lowercase().as_str() {
            "loop" => {
                let count: u32 = parts.next().and_then(|n| n.parse().ok()).unwrap_or(1);
                let inner = parse_block(it, depth + 1)?;
                // A nested block that stops without consuming its EndLoop is the
                // end of the file, which parse() reports.
                body.push(Node::Loop { count, body: inner });
            }
            "endloop" => {
                // Only a nested block may close here. At the top level this is
                // an unmatched EndLoop, and silently dropping it let
                // "Tap 1 1 / EndLoop" load as a program with one tap.
                if depth == 0 {
                    // `it.pos` already moved past this line, so the line the
                    // author is looking for is the one just read.
                    return Err(format!("EndLoop without Loop (line {})", it.pos));
                }
                return Ok(body);
            }
            _ => {
                if let Some(op) = parse_op(head, &mut parts) {
                    body.push(Node::Op(op));
                }
            }
        }
    }
    if depth > 0 {
        return Err(format!("Loop without EndLoop (line {})", it.pos));
    }
    Ok(body)
}

fn flatten(nodes: &[Node], ops: &mut Vec<Op>) -> Result<(), String> {
    for node in nodes {
        match node {
            Node::Op(op) => {
                if ops.len() >= MAX_STEPS {
                    return Err(format!("script exceeds {MAX_STEPS} commands"));
                }
                ops.push(*op);
            }
            // A loop is expanded here, so the executor only ever walks a flat
            // list of ops and `Loop 0` naturally contributes nothing.
            Node::Loop { count, body } => {
                for _ in 0..*count {
                    flatten(body, ops)?;
                }
            }
        }
    }
    Ok(())
}

fn parse_op<'a, I>(head: &str, rest: &mut I) -> Option<Op>
where
    I: Iterator<Item = &'a str>,
{
    let mut num = |default: Option<f64>| -> Option<f64> {
        match rest.next() {
            Some(v) => v.parse().ok().or(default),
            None => default,
        }
    };
    match head.to_ascii_lowercase().as_str() {
        "tap" => Some(Op::Tap { x: num(None)?, y: num(None)? }),
        "swipe" => {
            let x1 = num(None)?;
            let y1 = num(None)?;
            let x2 = num(None)?;
            let y2 = num(None)?;
            let ms = num(Some(200.0)).unwrap_or(200.0);
            Some(Op::Swipe { from: (x1, y1), to: (x2, y2), ms })
        }
        "wait" => Some(Op::Wait { ms: num(Some(0.0))? }),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct Recorder {
        next: usize,
        open: Vec<usize>,
        events: Vec<ScriptEvent>,
    }

    impl ContactSink for Recorder {
        fn acquire(&mut self) -> Option<usize> {
            if self.open.len() >= 10 {
                return None;
            }
            let slot = self.next % 10;
            self.next += 1;
            self.open.push(slot);
            Some(slot)
        }
        fn release(&mut self, slot: usize) {
            self.open.retain(|s| *s != slot);
        }
        fn emit(&mut self, event: ScriptEvent) {
            self.events.push(event);
        }
    }

    fn cmds(lines: &[&str]) -> Vec<String> {
        lines.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn wait_holds_the_next_command() {
        let mut p = Program::parse(&cmds(&["wait 100", "Tap 10 20"])).unwrap();
        let mut rec = Recorder::default();
        p.run_tick(50.0, &mut rec);
        assert!(rec.events.is_empty(), "tapped early: {:?}", rec.events);
        p.run_tick(60.0, &mut rec);
        assert_eq!(rec.events.len(), 2);
        assert!(matches!(rec.events[0], ScriptEvent::Down { .. }));
    }

    #[test]
    fn tap_is_a_balanced_press() {
        let mut p = Program::parse(&cmds(&["Tap 100 0"])).unwrap();
        let mut rec = Recorder::default();
        p.run_tick(0.0, &mut rec);
        assert_eq!(
            rec.events,
            vec![
                ScriptEvent::Down { slot: 0, x: crate::runtime::ABS_MAX, y: 0 },
                ScriptEvent::Up { slot: 0 }
            ]
        );
        assert!(rec.open.is_empty(), "the tap leaked its slot");
    }

    #[test]
    fn loop_runs_its_body_the_declared_number_of_times() {
        let mut p = Program::parse(&cmds(&["Loop 3", "Tap 1 2", "EndLoop"])).unwrap();
        let mut rec = Recorder::default();
        for _ in 0..40 {
            p.run_tick(50.0, &mut rec);
            if p.is_done() {
                break;
            }
        }
        let taps = rec
            .events
            .iter()
            .filter(|e| matches!(e, ScriptEvent::Down { .. }))
            .count();
        assert_eq!(taps, 3, "events: {:?}", rec.events);
        assert!(rec.open.is_empty());
    }

    #[test]
    fn loop_zero_runs_nothing() {
        let mut p = Program::parse(&cmds(&["Loop 0", "Tap 1 2", "EndLoop"])).unwrap();
        let mut rec = Recorder::default();
        p.run_tick(100.0, &mut rec);
        assert!(rec.events.is_empty());
        assert!(p.is_done());
    }

    #[test]
    fn unmatched_loops_are_errors() {
        assert!(Program::parse(&cmds(&["Loop 2", "Tap 1 1"])).is_err());
        assert!(Program::parse(&cmds(&["Tap 1 1", "EndLoop"])).is_err());
        assert!(Program::parse(&cmds(&["Loop 999999", "Tap 1 1", "EndLoop"])).is_err());
    }

    #[test]
    fn a_parse_error_names_the_line_to_look_at() {
        // The message has to be usable, not just true: an author fixes a script
        // by the line number, and the engine's own validator reports an index
        // for the same reason.
        let stray = Program::parse(&cmds(&["Tap 1 1", "Tap 2 2", "EndLoop"])).unwrap_err();
        assert!(stray.contains("line 3"), "{stray}");
        let unclosed = Program::parse(&cmds(&["Tap 1 1", "Loop 2", "Tap 1 1"])).unwrap_err();
        assert!(unclosed.contains("Loop without EndLoop"), "{unclosed}");
        // A well-formed program still parses.
        assert!(Program::parse(&cmds(&["Loop 2", "Tap 1 1", "EndLoop"])).is_ok());
    }

    #[test]
    fn unknown_commands_are_skipped() {
        let mut p = Program::parse(&cmds(&["Frobnicate 1", "Tap 5 5"])).unwrap();
        let mut rec = Recorder::default();
        p.run_tick(0.0, &mut rec);
        assert_eq!(rec.events.len(), 2);
    }

    #[test]
    fn swipe_moves_between_its_endpoints() {
        let mut p = Program::parse(&cmds(&["Swipe 0 0 100 100 100"])).unwrap();
        let mut rec = Recorder::default();
        p.run_tick(50.0, &mut rec);
        let moves: Vec<&ScriptEvent> = rec
            .events
            .iter()
            .filter(|e| matches!(e, ScriptEvent::Move { .. }))
            .collect();
        assert_eq!(moves.len(), 1, "events: {:?}", rec.events);
        let ScriptEvent::Move { x, y, .. } = *moves[0] else { unreachable!() };
        // Halfway through a 0,0 -> 100,100 swipe.
        assert!((f64::from(x) - f64::from(crate::runtime::ABS_MAX) / 2.0).abs() < 200.0);
        assert!((f64::from(y) - f64::from(crate::runtime::ABS_MAX) / 2.0).abs() < 200.0);

        p.run_tick(60.0, &mut rec);
        assert!(p.swipe.is_none(), "the swipe did not finish");
        assert!(rec.open.is_empty(), "the swipe leaked its slot");
    }
}
