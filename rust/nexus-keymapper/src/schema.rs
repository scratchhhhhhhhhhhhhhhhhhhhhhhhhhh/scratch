//! The `.cfg` control-scheme document.
//!
//! This is a clean-room description of a keymapper profile format: the field
//! names and shapes below were derived from a user-supplied sample file and from
//! the behaviour the studio needs. No vendor source is reproduced here.
//!
//! Two properties matter more than any single field:
//!
//! * **Unknown fields survive.** Every struct carries a `rest` map, so a profile
//!   written by a newer parser round-trips through this one unchanged instead of
//!   losing data it did not understand.
//! * **Both type spellings are accepted, one is written.** Controls are tagged
//!   `"$type"` and the tag carries a suffix naming the application
//!   (`"Tap, Bluestacks"`). Reading accepts `Bluestacks` or `Nexus`; writing
//!   emits `Bluestacks` so the file stays loadable by the other tool.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

/// Suffix written when serialising a control tag.
pub const WRITE_SUFFIX: &str = "Bluestacks";
/// Parser version written for new and saved profiles.
pub const PARSER_VERSION: &str = "17";

/// `MetaData` as written at the top of a profile.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MetaData {
    #[serde(rename = "ParserVersion", default = "default_parser_version")]
    pub parser_version: String,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

fn default_parser_version() -> String {
    PARSER_VERSION.to_string()
}

/// `Default` has to mean "the current parser version", not "".
///
/// The serde `default = "default_parser_version"` attribute only covers a field
/// that is *absent from the input*; a struct built with `Default::default()` and
/// no serde involvement gets `String::default()`, which is empty. A fresh
/// profile written that way would carry `"ParserVersion": ""` and every reader
/// downstream would treat it as an old file.
impl Default for MetaData {
    fn default() -> Self {
        Self::current()
    }
}

impl MetaData {
    pub fn current() -> Self {
        Self { parser_version: PARSER_VERSION.to_string(), rest: BTreeMap::new() }
    }
}

/// A control's guidance block: the label the overlay shows for a key.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Guidance {
    #[serde(rename = "KeyAction", default, skip_serializing_if = "Option::is_none")]
    pub key_action: Option<String>,
    #[serde(rename = "Sensitivity", default, skip_serializing_if = "Option::is_none")]
    pub sensitivity: Option<f64>,
    #[serde(rename = "SensitivityRatioY", default, skip_serializing_if = "Option::is_none")]
    pub sensitivity_ratio_y: Option<f64>,
    /// `Tap`/`Script` guidance carries a `Key` instead of `KeyAction`.
    #[serde(rename = "Key", default, skip_serializing_if = "Option::is_none")]
    pub key: Option<String>,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

/// Fields every control carries regardless of kind.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct CommonControl {
    #[serde(rename = "X", default)]
    pub x: f64,
    #[serde(rename = "Y", default)]
    pub y: f64,
    #[serde(rename = "ShowOnOverlay", default)]
    pub show_on_overlay: bool,
    #[serde(rename = "Exclusive", default)]
    pub exclusive: bool,
    #[serde(rename = "ExclusiveDelay", default)]
    pub exclusive_delay: f64,
    #[serde(rename = "XExpr", default, skip_serializing_if = "String::is_empty")]
    pub x_expr: String,
    #[serde(rename = "YExpr", default, skip_serializing_if = "String::is_empty")]
    pub y_expr: String,
    #[serde(rename = "XOverlayOffset", default)]
    pub x_overlay_offset: f64,
    #[serde(rename = "YOverlayOffset", default)]
    pub y_overlay_offset: f64,
    #[serde(rename = "EnableCondition", default, skip_serializing_if = "String::is_empty")]
    pub enable_condition: String,
    #[serde(rename = "StartCondition", default, skip_serializing_if = "String::is_empty")]
    pub start_condition: String,
    #[serde(rename = "IsVisibleInOverlay", default)]
    pub is_visible_in_overlay: bool,
    #[serde(rename = "GuidanceCategory", default, skip_serializing_if = "String::is_empty")]
    pub guidance_category: String,
}

/// One overlay control. The `$type` tag selects the variant.
///
/// The tag is `"<Kind>, <Application>"` and the application half is written as
/// [`WRITE_SUFFIX`]; the `rename` lists below are what serde matches on read, and
/// between them they accept `Bluestacks`, `Nexus`, and a bare kind for files
/// that omit the suffix entirely.
///
/// `alias` carries the accepted spellings for reads; the `rename` value is the
/// one written back, which is always [`WRITE_SUFFIX`].
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "$type")]
pub enum GameControl {
    #[serde(rename = "Pan, Bluestacks", alias = "Pan, Nexus", alias = "Pan")]
    Pan(Pan),
    #[serde(rename = "Tap, Bluestacks", alias = "Tap, Nexus", alias = "Tap")]
    Tap(Tap),
    #[serde(
        rename = "TapRepeat, Bluestacks",
        alias = "TapRepeat, Nexus",
        alias = "TapRepeat"
    )]
    TapRepeat(TapRepeat),
    #[serde(rename = "Dpad, Bluestacks", alias = "Dpad, Nexus", alias = "Dpad")]
    Dpad(Dpad),
    #[serde(rename = "Script, Bluestacks", alias = "Script, Nexus", alias = "Script")]
    Script(Script),
}

/// Shooting-mode control: mouse look while a key holds the cursor locked.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Pan {
    #[serde(flatten)]
    pub common: CommonControl,
    #[serde(rename = "KeyStartStop", default, skip_serializing_if = "Option::is_none")]
    pub key_start_stop: Option<String>,
    #[serde(rename = "KeyStartStop_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_start_stop_alt1: Option<String>,
    #[serde(rename = "KeySuspend", default, skip_serializing_if = "Option::is_none")]
    pub key_suspend: Option<String>,
    #[serde(rename = "KeySuspend_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_suspend_alt1: Option<String>,
    #[serde(rename = "LookAroundX", default)]
    pub look_around_x: f64,
    #[serde(rename = "LookAroundY", default)]
    pub look_around_y: f64,
    #[serde(rename = "KeyLookAround", default, skip_serializing_if = "Option::is_none")]
    pub key_look_around: Option<String>,
    #[serde(rename = "LButtonX", default)]
    pub lbutton_x: f64,
    #[serde(rename = "LButtonY", default)]
    pub lbutton_y: f64,
    #[serde(rename = "Sensitivity", default = "default_sensitivity")]
    pub sensitivity: f64,
    #[serde(rename = "SensitivityRatioY", default = "default_ratio")]
    pub sensitivity_ratio_y: f64,
    #[serde(rename = "Tweaks", default, skip_serializing_if = "String::is_empty")]
    pub tweaks: String,
    #[serde(rename = "MouseAcceleration", default)]
    pub mouse_acceleration: bool,
    #[serde(rename = "GamepadStick", default, skip_serializing_if = "String::is_empty")]
    pub gamepad_stick: String,
    #[serde(rename = "GamepadSensitivity", default)]
    pub gamepad_sensitivity: f64,
    #[serde(rename = "LButtonXExpr", default, skip_serializing_if = "String::is_empty")]
    pub lbutton_x_expr: String,
    #[serde(rename = "LButtonYExpr", default, skip_serializing_if = "String::is_empty")]
    pub lbutton_y_expr: String,
    #[serde(rename = "LButtonXOverlayOffset", default)]
    pub lbutton_x_overlay_offset: f64,
    #[serde(rename = "LButtonYOverlayOffset", default)]
    pub lbutton_y_overlay_offset: f64,
    #[serde(rename = "LookAroundXExpr", default, skip_serializing_if = "String::is_empty")]
    pub look_around_x_expr: String,
    #[serde(rename = "LookAroundYExpr", default, skip_serializing_if = "String::is_empty")]
    pub look_around_y_expr: String,
    #[serde(rename = "LookAroundXOverlayOffset", default)]
    pub look_around_x_overlay_offset: f64,
    #[serde(rename = "LookAroundYOverlayOffset", default)]
    pub look_around_y_overlay_offset: f64,
    #[serde(rename = "LButtonShowOnOverlayExpr", default, skip_serializing_if = "String::is_empty")]
    pub lbutton_show_on_overlay_expr: String,
    #[serde(rename = "LookAroundShowOnOverlayExpr", default, skip_serializing_if = "String::is_empty")]
    pub look_around_show_on_overlay_expr: String,
    #[serde(rename = "Guidance", default, skip_serializing_if = "Option::is_none")]
    pub guidance: Option<Guidance>,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

fn default_sensitivity() -> f64 {
    1.0
}
fn default_ratio() -> f64 {
    1.0
}

/// A single key press mapped to a point on screen.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Tap {
    #[serde(flatten)]
    pub common: CommonControl,
    #[serde(rename = "Key", default, skip_serializing_if = "Option::is_none")]
    pub key: Option<String>,
    #[serde(rename = "Key_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_alt1: Option<String>,
    #[serde(rename = "Guidance", default, skip_serializing_if = "Option::is_none")]
    pub guidance: Option<Guidance>,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

/// A tap that repeats while its key is held: autofire when `delay` is 0.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct TapRepeat {
    #[serde(flatten)]
    pub common: CommonControl,
    #[serde(rename = "Key", default, skip_serializing_if = "Option::is_none")]
    pub key: Option<String>,
    #[serde(rename = "Key_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_alt1: Option<String>,
    #[serde(rename = "Count", default = "default_count")]
    pub count: u32,
    /// Milliseconds between repeats.
    #[serde(rename = "Delay", default)]
    pub delay: u32,
    #[serde(rename = "RepeatUntilKeyUp", default)]
    pub repeat_until_key_up: bool,
    #[serde(rename = "Guidance", default, skip_serializing_if = "Option::is_none")]
    pub guidance: Option<Guidance>,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

fn default_count() -> u32 {
    1
}

/// Eight-way movement pad driven by four direction keys.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Dpad {
    #[serde(flatten)]
    pub common: CommonControl,
    #[serde(rename = "XRadius", default = "default_radius")]
    pub x_radius: f64,
    #[serde(rename = "KeyUp", default, skip_serializing_if = "Option::is_none")]
    pub key_up: Option<String>,
    #[serde(rename = "KeyDown", default, skip_serializing_if = "Option::is_none")]
    pub key_down: Option<String>,
    #[serde(rename = "KeyLeft", default, skip_serializing_if = "Option::is_none")]
    pub key_left: Option<String>,
    #[serde(rename = "KeyRight", default, skip_serializing_if = "Option::is_none")]
    pub key_right: Option<String>,
    #[serde(rename = "KeyUp_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_up_alt1: Option<String>,
    #[serde(rename = "KeyDown_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_down_alt1: Option<String>,
    #[serde(rename = "KeyLeft_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_left_alt1: Option<String>,
    #[serde(rename = "KeyRight_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_right_alt1: Option<String>,
    #[serde(rename = "GamepadStick", default, skip_serializing_if = "String::is_empty")]
    pub gamepad_stick: String,
    #[serde(rename = "KeySpeedModifier1", default, skip_serializing_if = "Option::is_none")]
    pub key_speed_modifier1: Option<String>,
    #[serde(rename = "KeySpeedModifier2", default, skip_serializing_if = "Option::is_none")]
    pub key_speed_modifier2: Option<String>,
    #[serde(rename = "KeySpeedModifier1_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_speed_modifier1_alt1: Option<String>,
    #[serde(rename = "KeySpeedModifier2_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_speed_modifier2_alt1: Option<String>,
    #[serde(rename = "XRadius1", default)]
    pub x_radius1: f64,
    #[serde(rename = "XRadius2", default)]
    pub x_radius2: f64,
    #[serde(rename = "Speed", default = "default_speed")]
    pub speed: f64,
    #[serde(rename = "ActivationTime", default)]
    pub activation_time: f64,
    #[serde(rename = "ActivationSpeed", default)]
    pub activation_speed: f64,
    #[serde(rename = "DeadzoneRadius", default)]
    pub deadzone_radius: f64,
    #[serde(rename = "Tweaks", default, skip_serializing_if = "String::is_empty")]
    pub tweaks: String,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

fn default_radius() -> f64 {
    10.0
}
fn default_speed() -> f64 {
    1.0
}

/// A macro: a sequence of commands run when its key is pressed.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Script {
    #[serde(flatten)]
    pub common: CommonControl,
    #[serde(rename = "Key", default, skip_serializing_if = "Option::is_none")]
    pub key: Option<String>,
    #[serde(rename = "Key_alt1", default, skip_serializing_if = "Option::is_none")]
    pub key_alt1: Option<String>,
    #[serde(rename = "Commands", default)]
    pub commands: Vec<String>,
    #[serde(rename = "Guidance", default, skip_serializing_if = "Option::is_none")]
    pub guidance: Option<Guidance>,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

/// A template image used by visibility conditions.
///
/// Preserved field-for-field: a matcher needs the texture identity and the
/// vertex geometry, so nothing here is normalised or recomputed.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Image {
    #[serde(rename = "ImageId", default, skip_serializing_if = "String::is_empty")]
    pub image_id: String,
    #[serde(rename = "ImageType", default)]
    pub image_type: i64,
    #[serde(rename = "DetectColor", default)]
    pub detect_color: i64,
    #[serde(rename = "MatchColor", default)]
    pub match_color: i64,
    #[serde(rename = "TextureCRC", default)]
    pub texture_crc: i64,
    #[serde(rename = "TextureIndex", default)]
    pub texture_index: i64,
    #[serde(rename = "VertexIndex", default)]
    pub vertex_index: i64,
    #[serde(rename = "TextureCoord", default)]
    pub texture_coord: [f64; 2],
    #[serde(rename = "VertexRect", default)]
    pub vertex_rect: Vec<f64>,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

/// One named control scheme.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct ControlScheme {
    #[serde(rename = "Name", default, skip_serializing_if = "String::is_empty")]
    pub name: String,
    #[serde(rename = "BuiltIn", default)]
    pub built_in: bool,
    #[serde(rename = "Selected", default)]
    pub selected: bool,
    #[serde(rename = "IsBookMarked", default)]
    pub is_book_marked: bool,
    #[serde(rename = "IsCategoryVisible", default)]
    pub is_category_visible: bool,
    #[serde(rename = "KeyboardLayout", default, skip_serializing_if = "String::is_empty")]
    pub keyboard_layout: String,
    #[serde(rename = "GameControls", default)]
    pub game_controls: Vec<GameControl>,
    #[serde(rename = "Images", default)]
    pub images: Vec<Image>,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

/// Localised overlay strings: locale -> key -> text.
///
/// Kept as a map so a locale this tool does not know about is written back
/// untouched, while only the entries this tool owns are generated.
pub type Strings = BTreeMap<String, BTreeMap<String, String>>;

/// A whole `.cfg` profile.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Profile {
    #[serde(rename = "MetaData", default)]
    pub meta_data: MetaData,
    #[serde(rename = "ControlSchemes", default)]
    pub control_schemes: Vec<ControlScheme>,
    #[serde(rename = "Strings", default)]
    pub strings: Strings,
    #[serde(flatten)]
    pub rest: BTreeMap<String, serde_json::Value>,
}

impl Profile {
    /// Number of controls across every scheme.
    pub fn control_count(&self) -> usize {
        self.control_schemes.iter().map(|s| s.game_controls.len()).sum()
    }

    /// The scheme marked `Selected`, or the first one.
    pub fn active_scheme(&self) -> Option<&ControlScheme> {
        self.control_schemes
            .iter()
            .find(|s| s.selected)
            .or_else(|| self.control_schemes.first())
    }
}
