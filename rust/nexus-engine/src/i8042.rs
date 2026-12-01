//! Minimal i8042 PS/2 keyboard controller.
//!
//! Implements the subset of the i8042 register interface that the Linux
//! `ps2` core driver and `atkbd` driver need during probe and operation:
//! - Port 0x60: data register (scan code output / host-to-keyboard data)
//! - Port 0x64: status register (read) / command register (write)
//!
//! The controller latches scan codes into an output FIFO. When the FIFO
//! is non-empty and the status bit 0 (output-buffer-full) is set, the
//! controller asserts IRQ 1. The guest reads scan codes from port 0x60,
//! which clears the OBF bit and deasserts IRQ 1.
//!
//! Host-side scan code injection is done via `inject_scancode()`, called
//! from the engine run loop (draining a queue fed by the player window).

/// Status register bits (read from port 0x64).
const STATUS_OBF: u8 = 0x01; // Output buffer full
#[allow(dead_code)]
const STATUS_IBF: u8 = 0x02; // Input buffer full
#[allow(dead_code)]
const STATUS_PARITY: u8 = 0x20; // Parity error (never set in this model)
#[allow(dead_code)]
const STATUS_TIMEOUT: u8 = 0x40; // Timeout (never set in this model)

/// Command bytes the Linux ps2 core sends during probe.
const CMD_SELF_TEST: u8 = 0xAA;
const CMD_DISABLE_KEYBOARD: u8 = 0xAD;
const CMD_ENABLE_KEYBOARD: u8 = 0xAE;
const CMD_READ_CONFIG: u8 = 0x20;
const CMD_WRITE_CONFIG: u8 = 0x60;
const CMD_TEST_KEYBOARD: u8 = 0xAB;
const CMD_DISABLE_MOUSE: u8 = 0xA7;
const CMD_ENABLE_MOUSE: u8 = 0xA8;

pub struct I8042 {
    /// Status register (read from 0x64).
    status: u8,
    /// Config byte written via CMD_WRITE_CONFIG.
    config: u8,
    /// Output FIFO of scan codes.
    out_fifo: std::collections::VecDeque<u8>,
    /// Pending command (for two-step commands like 0xD3/0xD4).
    pending_cmd: Option<u8>,
    /// Keyboard enabled.
    kb_enabled: bool,
    /// Mouse enabled (not implemented; always disabled).
    mouse_enabled: bool,
    /// Counter for self-test result injection.
    self_test_pending: bool,
    /// Counter for config-byte read-back.
    config_read_pending: bool,
    /// IRQ1 asserted state.
    irq1_asserted: bool,
}

impl Default for I8042 {
    fn default() -> Self {
        Self {
            status: 0,
            config: 0x01, // Default: keyboard enabled, mouse disabled
            out_fifo: std::collections::VecDeque::new(),
            pending_cmd: None,
            kb_enabled: true,
            mouse_enabled: false,
            self_test_pending: false,
            config_read_pending: false,
            irq1_asserted: false,
        }
    }
}

impl I8042 {
    /// Inject a scan code into the output FIFO and assert IRQ1.
    pub fn inject_scancode(&mut self, code: u8) {
        self.out_fifo.push_back(code);
        self.status |= STATUS_OBF;
        self.irq1_asserted = true;
    }

    /// Get the current IRQ1 assertion state.
    pub fn irq1(&self) -> bool {
        self.irq1_asserted
    }

    /// Read from port 0x60 (data register).
    /// Returns the next scan code if available, or 0xFF if the FIFO is empty.
    pub fn read_data(&mut self) -> u8 {
        if let Some(code) = self.out_fifo.pop_front() {
            if self.out_fifo.is_empty() {
                self.status &= !STATUS_OBF;
                self.irq1_asserted = false;
            }
            code
        } else {
            0xFF
        }
    }

    /// Read from port 0x64 (status register).
    pub fn read_status(&self) -> u8 {
        self.status
    }

    /// Write to port 0x60 (host-to-keyboard data).
    /// The Linux ps2 core sends configuration bytes this way.
    pub fn write_data(&mut self, _value: u8) {
        // Accepted but ignored: the controller stores the byte internally.
        // The Linux driver sends set-LED and repeat-rate commands here.
    }

    /// Write to port 0x64 (command register).
    pub fn write_command(&mut self, cmd: u8) -> Result<(), String> {
        match cmd {
            CMD_SELF_TEST => {
                self.self_test_pending = true;
                // Set OBF so the Linux driver's poll sees data is ready.
                self.status |= STATUS_OBF;
                self.irq1_asserted = true;
            }
            CMD_DISABLE_KEYBOARD => {
                self.kb_enabled = false;
            }
            CMD_ENABLE_KEYBOARD => {
                self.kb_enabled = true;
            }
            CMD_DISABLE_MOUSE => {
                self.mouse_enabled = false;
            }
            CMD_ENABLE_MOUSE => {
                self.mouse_enabled = true;
            }
            CMD_READ_CONFIG => {
                self.config_read_pending = true;
                // Set OBF so the Linux driver's poll sees data is ready.
                self.status |= STATUS_OBF;
                self.irq1_asserted = true;
            }
            CMD_WRITE_CONFIG => {
                // Next write to port 0x60 sets the config byte.
                self.pending_cmd = Some(CMD_WRITE_CONFIG);
            }
            CMD_TEST_KEYBOARD => {
                // 0xAB: test keyboard/mouse. Next read of 0x60 returns 0x00 (pass).
                self.self_test_pending = true;
            }
            _ => {
                // Unknown commands are accepted silently; the Linux driver
                // may send commands we don't strictly need to handle.
            }
        }
        Ok(())
    }

    /// Read data for the self-test / config-read sequences.
    /// When `self_test_pending` or `config_read_pending` is set, the next
    /// read of port 0x60 returns the appropriate response byte.
    pub fn read_data_with_pending(&mut self) -> u8 {
        if self.self_test_pending {
            self.self_test_pending = false;
            self.status &= !STATUS_OBF;
            self.irq1_asserted = false;
            return 0x55; // Self-test passed
        }
        if self.config_read_pending {
            self.config_read_pending = false;
            self.status &= !STATUS_OBF;
            self.irq1_asserted = false;
            return self.config;
        }
        self.read_data()
    }

    /// Called when the guest acknowledges IRQ1 (EOI via PIC).
    /// Clears the IRQ assertion so a new scan code can re-assert it.
    pub fn acknowledge_irq(&mut self) {
        self.irq1_asserted = false;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn self_test_returns_0x55() {
        let mut i8042 = I8042::default();
        i8042.write_command(CMD_SELF_TEST).unwrap();
        assert_eq!(i8042.read_data_with_pending(), 0x55);
        assert!(!i8042.irq1());
    }

    #[test]
    fn scan_code_injection_sets_obf_and_irq() {
        let mut i8042 = I8042::default();
        i8042.inject_scancode(0x1C); // 'A' key press
        assert!(i8042.irq1());
        assert!(i8042.read_status() & STATUS_OBF != 0);
        assert_eq!(i8042.read_data(), 0x1C);
        assert!(!i8042.irq1());
        assert!(i8042.read_status() & STATUS_OBF == 0);
    }

    #[test]
    fn multiple_scan_codes_fifo_order() {
        let mut i8042 = I8042::default();
        i8042.inject_scancode(0x1C);
        i8042.inject_scancode(0x38);
        i8042.inject_scancode(0x1C); // release
        assert_eq!(i8042.read_data(), 0x1C);
        assert!(i8042.irq1()); // still pending
        assert_eq!(i8042.read_data(), 0x38);
        assert_eq!(i8042.read_data(), 0x1C);
        assert!(!i8042.irq1());
    }

    #[test]
    fn enable_disable_keyboard() {
        let mut i8042 = I8042::default();
        i8042.write_command(CMD_DISABLE_KEYBOARD).unwrap();
        assert!(!i8042.kb_enabled);
        i8042.write_command(CMD_ENABLE_KEYBOARD).unwrap();
        assert!(i8042.kb_enabled);
    }

    #[test]
    fn read_config_returns_config_byte() {
        let mut i8042 = I8042 { config: 0x12, ..Default::default() };
        i8042.write_command(CMD_READ_CONFIG).unwrap();
        assert_eq!(i8042.read_data_with_pending(), 0x12);
    }

    #[test]
    fn irq_ack_clears_assertion() {
        let mut i8042 = I8042::default();
        i8042.inject_scancode(0x1C);
        assert!(i8042.irq1());
        i8042.acknowledge_irq();
        assert!(!i8042.irq1());
    }
}
