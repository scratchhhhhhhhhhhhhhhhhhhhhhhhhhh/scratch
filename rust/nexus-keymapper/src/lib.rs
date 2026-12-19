//! A clean-room keymapper for the Nexus engine, compatible with `.cfg` profiles.
//!
//! The crate is deliberately device-free: [`schema`] describes a profile,
//! [`keys`] and [`expr`] interpret its text, [`runtime`] turns input into touch
//! contacts, and [`script`] runs macros. The engine feeds it events and sends
//! the resulting contacts to virtio-input, so the same code is exercised by the
//! unit tests and by the guest.
//!
//! Nothing in this crate is derived from another product's source; the format is
//! described from a user-supplied sample and the behaviour from the studio's
//! requirements.

pub mod expr;
pub mod keys;
pub mod runtime;
pub mod schema;
pub mod script;

pub use expr::{Expr, ImageStateProvider};
pub use keys::{format_combo, parse_combo, Key, KeyCombo};
pub use runtime::{ContactEvent, InputEvent, Runtime, Viewport, ABS_MAX, SLOTS};
pub use schema::{ControlScheme, GameControl, Image, MetaData, Profile, PARSER_VERSION};

use std::path::Path;

/// Read a profile from disk.
pub fn load(path: impl AsRef<Path>) -> Result<Profile, String> {
    let text = std::fs::read_to_string(path.as_ref())
        .map_err(|e| format!("cannot read {}: {e}", path.as_ref().display()))?;
    parse(&text)
}

/// Parse profile text.
pub fn parse(text: &str) -> Result<Profile, String> {
    serde_json::from_str(text).map_err(|e| format!("invalid profile: {e}"))
}

/// Serialise a profile, pretty-printed so a diff of two profiles is readable.
pub fn save_text(profile: &Profile) -> String {
    let mut text = serde_json::to_string_pretty(profile).expect("profile serialises");
    text.push('\n');
    text
}

/// Write a profile to disk.
pub fn save(path: impl AsRef<Path>, profile: &Profile) -> Result<(), String> {
    std::fs::write(path.as_ref(), save_text(profile))
        .map_err(|e| format!("cannot write {}: {e}", path.as_ref().display()))
}

#[cfg(test)]
mod round_trip_tests;
