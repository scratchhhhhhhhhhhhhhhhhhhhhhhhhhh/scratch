//! Key-name parsing.
//!
//! A `.cfg` names keys the way a player sees them, not the way a kernel does:
//! `"1"`, `"Oem3"`, `"MouseXButton2"`, `"GamepadLeftShoulder + GamepadDpadUp"`.
//! This module turns that text into a [`KeyCombo`] and back again, so a profile
//! can be loaded, edited and written without changing a spelling it did not
//! touch.

use std::fmt;

/// The separator between keys held together.
pub const COMBO: &str = " + ";

/// A single key.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Key {
    /// Letter or digit, stored as the character it is named after.
    Char(char),
    Space,
    Tab,
    Enter,
    Escape,
    Backspace,
    CapsLock,
    Shift,
    Ctrl,
    Alt,
    /// Keyboard `AltGr`/right-alt.
    AltGr,
    /// Windows/OEM key.
    Meta,
    F1,
    F2,
    F3,
    F4,
    F5,
    F6,
    F7,
    F8,
    F9,
    F10,
    F11,
    F12,
    /// `,` on a US layout.
    OemComma,
    /// `.` on a US layout.
    OemPeriod,
    /// `/` on a US layout.
    Oem2,
    /// `;` on a US layout.
    Oem1,
    /// `[` on a US layout.
    Oem4,
    /// `]` on a US layout.
    Oem6,
    /// `\` on a US layout.
    Oem5,
    /// `'` on a US layout.
    Oem7,
    /// `` ` `` on a US layout.
    Oem3,
    /// `-`.
    OemMinus,
    /// `=`.
    OemPlus,
    MouseLeft,
    MouseRight,
    MouseMiddle,
    MouseXButton1,
    MouseXButton2,
    GamepadA,
    GamepadB,
    GamepadX,
    GamepadY,
    GamepadLeftShoulder,
    GamepadRightShoulder,
    GamepadLeftTrigger,
    GamepadRightTrigger,
    GamepadDpadUp,
    GamepadDpadDown,
    GamepadDpadLeft,
    GamepadDpadRight,
    GamepadLeftStick,
    GamepadRightStick,
    GamepadStart,
    GamepadBack,
}

impl Key {
    /// Parse one key name. `""` is not a key: see [`parse_combo`].
    pub fn parse(text: &str) -> Option<Key> {
        let t = text.trim();
        if t.is_empty() {
            return None;
        }
        // A single letter or digit is its own name.
        let mut chars = t.chars();
        if let (Some(c), None) = (chars.next(), chars.next()) {
            if c.is_ascii_alphanumeric() {
                return Some(Key::Char(c.to_ascii_uppercase()));
            }
        }
        let lower = t.to_ascii_lowercase();
        Some(match lower.as_str() {
            "space" => Key::Space,
            "tab" => Key::Tab,
            "enter" | "return" => Key::Enter,
            "escape" | "esc" => Key::Escape,
            "backspace" => Key::Backspace,
            "capslock" => Key::CapsLock,
            "shift" => Key::Shift,
            "ctrl" | "control" => Key::Ctrl,
            "alt" => Key::Alt,
            "altgr" => Key::AltGr,
            "win" | "meta" | "super" => Key::Meta,
            "f1" => Key::F1,
            "f2" => Key::F2,
            "f3" => Key::F3,
            "f4" => Key::F4,
            "f5" => Key::F5,
            "f6" => Key::F6,
            "f7" => Key::F7,
            "f8" => Key::F8,
            "f9" => Key::F9,
            "f10" => Key::F10,
            "f11" => Key::F11,
            "f12" => Key::F12,
            "oemcomma" | "comma" => Key::OemComma,
            "oemperiod" | "period" | "dot" => Key::OemPeriod,
            "oem2" | "slash" => Key::Oem2,
            "oem1" | "semicolon" => Key::Oem1,
            "oem4" | "lbracket" => Key::Oem4,
            "oem6" | "rbracket" => Key::Oem6,
            "oem5" | "backslash" => Key::Oem5,
            "oem7" | "quote" => Key::Oem7,
            "oem3" | "grave" | "backquote" => Key::Oem3,
            "oemminus" | "minus" => Key::OemMinus,
            "oemplus" | "plus" | "equal" => Key::OemPlus,
            // Both spellings are accepted: `name()` writes the short `B`
            // form (MouseLButton), which is what a .cfg carries, and the long
            // `Button` form is what a hand-written studio profile tends to say.
            // Without the short form, a profile this crate saved could not be
            // read back by it -- which the round-trip test caught.
            "mouseleft" | "mouseleftbutton" | "mouselbutton" | "lbutton" => Key::MouseLeft,
            "mouseright" | "mouserightbutton" | "mouserbutton" | "rbutton" => Key::MouseRight,
            "mousemiddle" | "mousemiddlebutton" | "mousembutton" | "mbutton" => Key::MouseMiddle,
            "mousexbutton1" => Key::MouseXButton1,
            "mousexbutton2" => Key::MouseXButton2,
            "gamepada" => Key::GamepadA,
            "gamepadb" => Key::GamepadB,
            "gamepadx" => Key::GamepadX,
            "gamepady" => Key::GamepadY,
            "gamepadleftshoulder" => Key::GamepadLeftShoulder,
            "gamepadrightshoulder" => Key::GamepadRightShoulder,
            "gamepadlefttrigger" => Key::GamepadLeftTrigger,
            "gamepadrighttrigger" => Key::GamepadRightTrigger,
            "gamepaddpadup" => Key::GamepadDpadUp,
            "gamepaddpaddown" => Key::GamepadDpadDown,
            "gamepaddpadleft" => Key::GamepadDpadLeft,
            "gamepaddpadright" => Key::GamepadDpadRight,
            "gamepadleftstick" => Key::GamepadLeftStick,
            "gamepadrightstick" => Key::GamepadRightStick,
            "gamepadstart" => Key::GamepadStart,
            "gamepadback" => Key::GamepadBack,
            _ => return None,
        })
    }

    /// The canonical spelling written back to a profile.
    pub fn name(self) -> String {
        match self {
            Key::Char(c) => c.to_string(),
            Key::Space => "Space".into(),
            Key::Tab => "Tab".into(),
            Key::Enter => "Enter".into(),
            Key::Escape => "Escape".into(),
            Key::Backspace => "Backspace".into(),
            Key::CapsLock => "CapsLock".into(),
            Key::Shift => "Shift".into(),
            Key::Ctrl => "Ctrl".into(),
            Key::Alt => "Alt".into(),
            Key::AltGr => "AltGr".into(),
            Key::Meta => "Win".into(),
            Key::F1 => "F1".into(),
            Key::F2 => "F2".into(),
            Key::F3 => "F3".into(),
            Key::F4 => "F4".into(),
            Key::F5 => "F5".into(),
            Key::F6 => "F6".into(),
            Key::F7 => "F7".into(),
            Key::F8 => "F8".into(),
            Key::F9 => "F9".into(),
            Key::F10 => "F10".into(),
            Key::F11 => "F11".into(),
            Key::F12 => "F12".into(),
            Key::OemComma => "OemComma".into(),
            Key::OemPeriod => "OemPeriod".into(),
            Key::Oem2 => "Oem2".into(),
            Key::Oem1 => "Oem1".into(),
            Key::Oem4 => "Oem4".into(),
            Key::Oem6 => "Oem6".into(),
            Key::Oem5 => "Oem5".into(),
            Key::Oem7 => "Oem7".into(),
            Key::Oem3 => "Oem3".into(),
            Key::OemMinus => "OemMinus".into(),
            Key::OemPlus => "OemPlus".into(),
            Key::MouseLeft => "MouseLButton".into(),
            Key::MouseRight => "MouseRButton".into(),
            Key::MouseMiddle => "MouseMButton".into(),
            Key::MouseXButton1 => "MouseXButton1".into(),
            Key::MouseXButton2 => "MouseXButton2".into(),
            Key::GamepadA => "GamepadA".into(),
            Key::GamepadB => "GamepadB".into(),
            Key::GamepadX => "GamepadX".into(),
            Key::GamepadY => "GamepadY".into(),
            Key::GamepadLeftShoulder => "GamepadLeftShoulder".into(),
            Key::GamepadRightShoulder => "GamepadRightShoulder".into(),
            Key::GamepadLeftTrigger => "GamepadLeftTrigger".into(),
            Key::GamepadRightTrigger => "GamepadRightTrigger".into(),
            Key::GamepadDpadUp => "GamepadDpadUp".into(),
            Key::GamepadDpadDown => "GamepadDpadDown".into(),
            Key::GamepadDpadLeft => "GamepadDpadLeft".into(),
            Key::GamepadDpadRight => "GamepadDpadRight".into(),
            Key::GamepadLeftStick => "GamepadLeftStick".into(),
            Key::GamepadRightStick => "GamepadRightStick".into(),
            Key::GamepadStart => "GamepadStart".into(),
            Key::GamepadBack => "GamepadBack".into(),
        }
    }
}

impl fmt::Display for Key {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.name())
    }
}

/// One binding: a single key or several held together.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Default)]
pub struct KeyCombo {
    pub keys: Vec<Key>,
}

impl KeyCombo {
    /// The empty binding, which means "no key".
    pub fn none() -> Self {
        Self { keys: Vec::new() }
    }

    pub fn is_none(&self) -> bool {
        self.keys.is_empty()
    }

    pub fn single(key: Key) -> Self {
        Self { keys: vec![key] }
    }

    /// True when `key` is one of the parts, so a combo can be matched
    /// incrementally as keys go down.
    pub fn contains(&self, key: Key) -> bool {
        self.keys.contains(&key)
    }
}

impl fmt::Display for KeyCombo {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let parts: Vec<String> = self.keys.iter().map(|k| k.name()).collect();
        f.write_str(&parts.join(COMBO))
    }
}

/// Parse a binding. Returns `Ok(None)` for the empty string, which is a binding
/// that intentionally has no key, and `Err` for text that names a key this
/// parser does not know.
pub fn parse_combo(text: &str) -> Result<Option<KeyCombo>, String> {
    let t = text.trim();
    if t.is_empty() {
        return Ok(None);
    }
    let mut keys = Vec::new();
    for part in t.split(COMBO) {
        match Key::parse(part) {
            Some(k) => {
                if !keys.contains(&k) {
                    keys.push(k)
                }
            }
            None => return Err(format!("unknown key name: {:?}", part.trim())),
        }
    }
    if keys.is_empty() {
        Ok(None)
    } else {
        Ok(Some(KeyCombo { keys }))
    }
}

/// Parse a binding, treating an unknown name as "no key".
///
/// Profiles in the wild contain labels this parser has never seen; dropping the
/// key is safer than refusing the file, and the original text is preserved in
/// the control's `rest` map by the caller.
pub fn parse_combo_lossy(text: &str) -> KeyCombo {
    parse_combo(text).ok().flatten().unwrap_or_else(KeyCombo::none)
}

/// Format a binding for writing.
pub fn format_combo(combo: &KeyCombo) -> String {
    if combo.is_none() {
        String::new()
    } else {
        combo.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn letters_digits_and_empty() {
        assert_eq!(Key::parse("1"), Some(Key::Char('1')));
        assert_eq!(Key::parse("e"), Some(Key::Char('E')));
        assert_eq!(Key::parse(""), None);
        assert_eq!(parse_combo(""), Ok(None));
    }

    #[test]
    fn named_keys_round_trip() {
        for name in ["Space", "Alt", "Tab", "CapsLock", "Ctrl", "F1", "F3", "Oem3",
                     "Shift", "MouseRButton", "MouseXButton1", "MouseXButton2",
                     "GamepadDpadUp"] {
            let key = Key::parse(name).unwrap_or_else(|| panic!("{name} should parse"));
            assert_eq!(key.name(), name);
        }
    }

    #[test]
    fn combos_use_the_documented_separator() {
        let combo = parse_combo("GamepadLeftShoulder + GamepadDpadUp").unwrap().unwrap();
        assert_eq!(combo.keys, vec![Key::GamepadLeftShoulder, Key::GamepadDpadUp]);
        assert_eq!(format_combo(&combo), "GamepadLeftShoulder + GamepadDpadUp");
    }

    #[test]
    fn duplicate_parts_collapse() {
        let combo = parse_combo("Alt + Alt").unwrap().unwrap();
        assert_eq!(combo.keys, vec![Key::Alt]);
    }

    #[test]
    fn unknown_names_are_an_error_but_lossy_is_not() {
        assert!(parse_combo("HyperKey").is_err());
        assert!(parse_combo_lossy("HyperKey").is_none());
    }
}
