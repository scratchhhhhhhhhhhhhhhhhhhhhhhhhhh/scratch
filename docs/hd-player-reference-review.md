# HD-Player reference review

Inspected 2026-11-24 from the user-supplied `HD-Player.rar` on main
(Git blob `69be9e7eda856fd1401af22b4a43c6a454c8ef6b`, 195436 bytes).
Extracted for static inspection only; no supplied code or executable was run.
Reference files remain outside the shipped source and packages.

## What the archive contains

A C# desktop host project targeting .NET Framework 3.5, with WinForms/WPF
components. Assembly metadata identifies BlueStacks Android Host 4.280.1.1002
and a BlueStack Systems copyright. Token/RVA comments suggest decompiled source;
provenance and redistribution permissions have not been established. No code,
icons or branding from this reference were copied into Nexus.

The archive is not a self-contained emulator engine. The project references
BstkTypeLib and HD-Common; VMCommand imports HD-VMCommand-Native.dll and SysPGA
imports HD-OpenGl-Native.dll. The native graphics/hypervisor implementations
are not supplied by these C# wrappers. Their presence cannot enable Nexus GPU
acceleration, Android translation, FPS control or commercial-emulator compatibility.

## Architectural observations

- VMWindow and LayoutManager coordinate window/display lifecycle.
- AndroidBootUp and StateMachine separate boot progress from the window shell.
- IGraphics exposes graphics lifecycle, orientation and capability queries;
  Opengl delegates rendering to native implementations.
- InputMapper, MacroManager, camera, media and gamepad components are separate
  subsystems rather than toolbar-only features.

## Independent Nexus improvements in this change

- Toolbar order: Back, Home, Recents, fullscreen, keymap menu, volume, APK, settings.
- Keymap menu owns Studio access, keymap enable, hints and mouse lock.
- No title-bar Aim button; aim configuration remains in Keymap Studio.
- Volume up/down/mute use Android ADB key events with the same bounded,
  asynchronous, authorized-guest prerequisites as navigation.
- Browser preview mirrors menus and clearly identifies demo-only operations.

## Remaining engineering work (not claimed complete)

A guest-capability service, structured boot diagnostics, display backend abstraction,
and measured GPU acceleration need independent implementations and testing. A
native renderer cannot be substituted merely by copying this host's function names.
Rust remains the runtime/input migration path; QEMU remains the VM/display backend.

## Additional input review

`InputMapper.cs` registers Windows raw input and forwards buffers to the native
`ImapHandleRawInput` function. The supplied wrapper does not contain the native
mapper's processing implementation, so its smoothing/latency behavior cannot be
reproduced from this file alone. Nexus currently uses Windows hooks and a 16 ms
movement-coalescing timer for aim; it does not yet have equivalent raw-input
transport or measured end-to-end latency. Independent X/Y sensitivity exists,
but changing timer rates alone is not proof of smoother or faster gameplay.
No QML files were found in the supplied archive or available chat uploads.

## The `.cfg` contract, re-read for the keymapper

The archive was re-extracted on this branch to answer a narrow question: what does
a `.cfg` document promise, and does our reader keep those promises? Only the
declarations and the version/document plumbing were read; the mapper itself is
native and absent from the archive, as noted above.

Two facts came out of it, and both were used as *independent* fixes in
`src/keymapcfg.cpp`, not copied:

- The host reports **two** version numbers, `ParserVersion` and
  `MinParserVersion` (via `GetKeyMappingParserVersion` / `GetMinKeyMappingParserVersion`).
  A document therefore declares a floor as well as a ceiling. Our loader read only
  the ceiling, so a file written for a newer reader was loaded with the fields it
  depends on silently absent. It is now refused by name when its floor is above
  what this build reads, and the floor is written on export.
- Its script validator, `ImapValidateScriptCommands(commands, ref errIndex,
  ref isValid)`, reports the *index* of the command that failed. Ours reported a
  message with no position, leaving an author to bisect a forty-line macro by
  hand. Every script parse error in `rust/nexus-keymapper` now names its line.

What the archive did **not** supply, and what is therefore still ours to design:
the raw-input transport, the sensitivity/deadzone curve, the macro scheduler, the
`.cfg` writer, and the coordinate mapping. Where our behaviour changed in this
pass -- `Tweaks` (the response curve) being deleted on export, `SensitivityRatioY`
being re-derived out of a product, autofire's `Delay: 0` becoming 25 ms, a D-pad's
forward key being dropped, `Images` and `Strings` being emptied -- those were found
by round-tripping our own fixture and are fixed on our own terms.

No source, name, constant or table from the archive was copied. The gamepad key
table added to `src/keymapcfg.cpp` is a list of button names the `.cfg` format
already uses in our own fixture, encoded as our own key values.
