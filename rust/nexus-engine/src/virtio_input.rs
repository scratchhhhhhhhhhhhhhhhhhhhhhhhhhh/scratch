//! Transport-independent VirtIO-input event model. Mirrors the Linux kernel's
//! virtio_input driver contract: two split queues (events = device producer,
//! status = device consumer), an 8-byte event struct, and a select/subsel
//! config space. No MMIO registers or IRQ delivery yet; all guest CPUs must be
//! stopped during calls.
//!
//! Device identity: VIRTIO_ID_INPUT = 18 (0x12), matching the standard Linux
//! virtio device-type IDs already used by the engine's block (2) and gpu (16)
//! devices. Vendor ID 0x5358454e ("NEXS") is shared across all nexus virtio
//! devices.
use crate::{guest_memory::GuestMemory,virtqueue::{SplitQueue,MAX_QUEUE}};

pub const MAGIC:u32=0x74726976; // "virt"
pub const VERSION:u32=2;
pub const DEVICE_ID:u32=0x12; // virtio-input (VIRTIO_ID_INPUT = 18)
pub const VENDOR_ID:u32=0x5358454e; // "NEXS" vendor label, not a PCI allocation.

pub const F_VERSION_1:u64=1<<32;
pub const OFFERED:u64=F_VERSION_1;

/// Config-space select values (mirrors `virtio_input_config_select`).
pub const CFG_UNSET:u8=0x00;
pub const CFG_ID_NAME:u8=0x01;
pub const CFG_ID_SERIAL:u8=0x02;
pub const CFG_ID_DEVIDS:u8=0x03;
pub const CFG_PROP_BITS:u8=0x10;
pub const CFG_EV_BITS:u8=0x11;
pub const CFG_ABS_INFO:u8=0x12;

// Input event type codes (mirrors `include/uapi/linux/input-event-codes.h`).
pub const EV_SYN:u16=0x00;
pub const EV_KEY:u16=0x01;
pub const EV_REL:u16=0x02;
pub const EV_ABS:u16=0x03;
pub const EV_MSC:u16=0x04;
pub const EV_SW:u16=0x05;
pub const EV_LED:u16=0x13;
pub const EV_SND:u16=0x16;
pub const EV_REP:u16=0x18;

// SYN sub-codes.
pub const SYN_REPORT:u16=0x00;

// REL codes.
pub const REL_X:u16=0x00;
pub const REL_Y:u16=0x01;
pub const REL_WHEEL:u16=0x08;

// KEY codes (subset relevant to the FPS keymapper).
pub const KEY_LEFTCTRL:u16=0x1d;
pub const KEY_A:u16=0x1e;
pub const KEY_F1:u16=0x3a;
pub const BTN_TOUCH:u16=0x14a;
pub const ABS_COORD_MAX:u32=32767;

// ABS codes (multitouch + absolute pointer).
pub const ABS_X:u16=0x00;
pub const ABS_Y:u16=0x01;
pub const ABS_MT_SLOT:u16=0x2f;
pub const ABS_MT_TRACKING_ID:u16=0x39;
pub const ABS_MT_POSITION_X:u16=0x35;
pub const ABS_MT_POSITION_Y:u16=0x36;

/// An 8-byte VirtIO input event: `{type:u16, code:u16, value:u32}` little-endian.
#[derive(Clone,Copy,Debug,PartialEq)]
pub struct InputEvent {pub event_type:u16,pub code:u16,pub value:u32}

impl InputEvent {
    pub fn new(event_type:u16,code:u16,value:u32)->Self {Self{event_type,code,value}}
    pub fn encode(&self)->[u8;8] {
        let mut out=[0;8];
        out[..2].copy_from_slice(&self.event_type.to_le_bytes());
        out[2..4].copy_from_slice(&self.code.to_le_bytes());
        out[4..8].copy_from_slice(&self.value.to_le_bytes());
        out
    }
}

/// Completions reported by the input device service step.
#[derive(Debug)]
pub struct Completion {pub head:u16,pub events:u32,pub notify:bool}

/// Host-side source of input events to inject into the guest. The engine
/// pulls events via `next_event` and writes them into guest-posted writable
/// buffers on the events queue.
pub trait InputBackend {
    /// Return the next event to inject, or `None` when the script is exhausted.
    fn next_event(&mut self)->Option<InputEvent>;
}

/// A deterministic scripted backend that replays a fixed event sequence. Used
/// by the CI checkpoint to prove the full guest-side virtio-input → evdev →
/// /dev/input/event0 path without a real host input device.
///
/// Replay is bounded. The diagnostic probe can additionally wait until its
/// userspace client has opened evdev before offering any events.
pub struct ScriptedInputBackend {events:Vec<InputEvent>,index:usize,round:u32,max_rounds:u32,armed:bool,open_matched:usize}

impl ScriptedInputBackend {
    pub fn new(events:Vec<InputEvent>)->Self {Self::with_max_rounds(events,30)}
    pub fn with_max_rounds(events:Vec<InputEvent>,max_rounds:u32)->Self {Self{events,index:0,round:0,max_rounds,armed:true,open_matched:0}}
    /// The diagnostic fixture signals after opening evdev; its client cannot
    /// receive earlier events. Use one bounded script after that signal.
    pub fn awaiting_guest_open(events:Vec<InputEvent>)->Self {
        let mut backend=Self::with_max_rounds(events,1);
        backend.armed=false;
        backend
    }
    /// Observe serial incrementally because a marker can span many UART exits.
    pub fn observe_probe_serial(&mut self,bytes:&[u8]) {
        const OPEN:&[u8]=b"NEXUS_VIRTIO_INPUT_OPEN_OK";
        if self.armed {return;}
        for &byte in bytes {
            if byte==OPEN[self.open_matched] {self.open_matched+=1;}
            else {self.open_matched=usize::from(byte==OPEN[0]);}
            if self.open_matched==OPEN.len() {self.armed=true;self.open_matched=0;break;}
        }
    }
    /// Whether this bounded script can currently produce an event without
    /// consuming it. The SMP runner uses this to avoid needless RAM rendezvous.
    pub fn has_pending(&self)->bool {
        self.armed&&!self.events.is_empty()&&(self.index<self.events.len()||self.round+1<self.max_rounds)
    }
    pub fn default_script()->Vec<InputEvent> {
        vec![
            InputEvent::new(EV_KEY,KEY_A,1),
            InputEvent::new(EV_KEY,KEY_A,0),
            InputEvent::new(EV_REL,REL_X,10),
            InputEvent::new(EV_REL,REL_Y,u32::try_from(-5i32).unwrap_or(0)),
            InputEvent::new(EV_ABS,ABS_MT_SLOT,0),
            InputEvent::new(EV_ABS,ABS_MT_TRACKING_ID,1),
            InputEvent::new(EV_ABS,ABS_MT_POSITION_X,100),
            InputEvent::new(EV_ABS,ABS_MT_POSITION_Y,200),
            InputEvent::new(EV_ABS,ABS_MT_TRACKING_ID,0),
            InputEvent::new(EV_SYN,SYN_REPORT,0),
        ]
    }
}

impl InputBackend for ScriptedInputBackend {
    fn next_event(&mut self)->Option<InputEvent> {
        if !self.armed {return None;}
        // Replay is bounded so the guest cannot be flooded indefinitely.
        if self.index>=self.events.len() {
            if self.round+1>=self.max_rounds {
                return None;
            }
            self.round+=1;
            self.index=0;
            eprintln!("NEXUS_INPUT_DIAG script loop round {}/{} — re-injecting event sequence",self.round,self.max_rounds);
        }
        let event=self.events.get(self.index).copied()?;
        self.index+=1;
        Some(event)
    }
}

/// Null backend: injects no events. The device still drains the status queue.
pub struct NullInputBackend;
impl InputBackend for NullInputBackend {
    fn next_event(&mut self)->Option<InputEvent> {None}
}

/// Service the events queue: the device is the PRODUCER. Peek the guest-posted
/// writable buffers on the avail ring, fill each with an event from the backend,
/// then complete (write the used ring + advance indices). Asserts the device
/// interrupt when at least one event was injected.
///
/// Returns the number of events injected across all completed chains.
pub fn service_events(
    m:&mut GuestMemory<'_>,
    queue:&mut SplitQueue,
    backend:&mut dyn InputBackend,
    budget:usize,
)->Result<(u32,bool),String> {
    let mut injected=0u32;
    let mut asserted=false;
    for _ in 0..budget.max(1) {
        let Some(chain)=queue.peek(m)? else {break;};
        let mut chain_events=0u32;
        for descriptor in &chain.descriptors {
            // Events-queue descriptors are writable (device writes into them).
            if !descriptor.writable {continue;}
            if let Some(event)=backend.next_event() {
                let encoded=event.encode();
                // Each descriptor holds exactly one 8-byte event.
                let length=descriptor.length.min(8);
                if length==0 {continue;}
                m.write(descriptor.address,&encoded[..length as usize])?;
                chain_events=chain_events.checked_add(1).ok_or("Event count overflow")?;
                eprintln!("NEXUS_INPUT_DIAG inject type={} code={} value={} addr=0x{:x} len={}",event.event_type,event.code,event.value,descriptor.address,length);
            } else {
                // Backend exhausted: leave this chain for a later notify.
                break;
            }
        }
        if chain_events>0 {
            queue.complete(m,chain.head,8)?;
            injected=injected.checked_add(chain_events).ok_or("Event count overflow")?;
            asserted=true;
            eprintln!("NEXUS_INPUT_DIAG complete head={} used_addr=0x{:x}",chain.head,queue.used_addr());
        } else {
            break;
        }
    }
    Ok((injected,asserted))
}

/// Service the status queue: the device is the CONSUMER. Peek the guest-posted
/// read-only buffers on the avail ring, read the status events (LED state etc.),
/// then complete (write the used ring). The engine does not act on status events
/// beyond draining the queue so the guest's `virtinput_send_status` never stalls.
///
/// Returns the number of status buffers drained.
pub fn service_status(
    m:&mut GuestMemory<'_>,
    queue:&mut SplitQueue,
    budget:usize,
)->Result<(u32,bool),String> {
    let mut drained=0u32;
    let mut asserted=false;
    for _ in 0..budget.max(1) {
        let Some(chain)=queue.peek(m)? else {break};
        // Read (and discard) each status buffer so the guest can reclaim it.
        for descriptor in &chain.descriptors {
            if descriptor.writable {continue;}
            let length=descriptor.length.min(8);
            if length>0 {
                let mut buf=[0;8];
                m.read(descriptor.address,&mut buf[..length as usize])?;
            }
        }
        queue.complete(m,chain.head,8)?;
        drained=drained.checked_add(1).ok_or("Status count overflow")?;
        asserted=true;
    }
    Ok((drained,asserted))
}

/// Validate that a queue size is acceptable for the input device.
pub fn validate_queue_size(size:u16)->Result<(),String> {
    if size==0||size>MAX_QUEUE||!size.is_power_of_two() {
        return Err(format!("Invalid virtio-input queue size {size}"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn diagnostic_script_waits_for_open_marker_across_serial_chunks() {
        let event=InputEvent::new(EV_KEY,KEY_A,1);
        let mut backend=ScriptedInputBackend::awaiting_guest_open(vec![event]);
        assert!(!backend.has_pending());assert_eq!(backend.next_event(),None);
        backend.observe_probe_serial(b"noise NEXUS_VIRTIO_INPUT_OPEN_");
        assert_eq!(backend.next_event(),None);
        backend.observe_probe_serial(b"OK\n");
        assert!(backend.has_pending());assert_eq!(backend.next_event(),Some(event));
        assert!(!backend.has_pending());
        assert_eq!(backend.next_event(),None);
        backend.observe_probe_serial(b"NEXUS_VIRTIO_INPUT_OPEN_OK");
        assert_eq!(backend.next_event(),None);
    }

    #[test]
    fn regular_script_remains_immediately_available() {
        let event=InputEvent::new(EV_REL,REL_X,10);
        let mut backend=ScriptedInputBackend::with_max_rounds(vec![event],1);
        assert_eq!(backend.next_event(),Some(event));
        assert_eq!(backend.next_event(),None);
    }
}
