//! VirtIO-MMIO input register/service model; WHP adapter/IRQ wiring mirrors
//! virtio_gpu_mmio.rs. Synchronous service with all guest CPUs/workers stopped;
//! two split queues: events (device = producer, writes 8-byte events into
//! guest-posted writable buffers) and status (device = consumer, drains
//! guest-posted status buffers).
//!
//! Config space uses the modern virtio-input select/subsel protocol: the guest
//! writes select (u8) and subsel (u8), reads size (u8), then reads the response
//! bytes (string/bitmap/absinfo/devids) from the union at offset 0x108. This
//! requires byte-level (1/2/4-byte) config access, unlike the GPU's aligned
//! 32-bit scanout geometry.
use crate::{guest_memory::GuestMemory,virtio_input::{self,Completion,InputBackend,OFFERED,service_events,service_status},virtqueue::{SplitQueue,MAX_QUEUE}};
const MAX_QUEUE_INPUT:u16=MAX_QUEUE;

const ACK:u32=1;
const DRIVER:u32=2;
const DRIVER_OK:u32=4;
const FEATURES_OK:u32=8;
const NEEDS_RESET:u32=64;
const FAILED:u32=128;

static ISR_DIAG:std::sync::atomic::AtomicU32=std::sync::atomic::AtomicU32::new(0);
static VQ_DIAG:std::sync::atomic::AtomicU32=std::sync::atomic::AtomicU32::new(0);

#[derive(Default)]
struct QueueConfig {size:u16,ready:bool,desc:u64,avail:u64,used:u64,active:Option<SplitQueue>}

pub struct InputMmio {
    features_sel:u32,driver_sel:u32,driver_features:u64,invalid_feature_page:bool,
    queue_sel:u32,events:QueueConfig,status:QueueConfig,status_reg:u32,interrupt:u32,pending:bool,
    // Config-space select/subsel state (mirrors `struct virtio_input_config`).
    config_select:u8,config_subsel:u8,config_size:u8,
    // Response payload for the current (select, subsel): string/bitmap/absinfo/devids.
    config_response:[u8;128],
}

impl InputMmio {
    pub fn new()->Self {
        Self{features_sel:0,driver_sel:0,driver_features:0,invalid_feature_page:false,
            queue_sel:0,events:QueueConfig::default(),status:QueueConfig::default(),
            status_reg:0,interrupt:0,pending:false,
            config_select:virtio_input::CFG_UNSET,config_subsel:0,config_size:0,
            config_response:[0;128]}
    }

    pub fn irq_asserted(&self)->bool {self.interrupt!=0}
    pub fn work_pending(&self)->bool {self.pending}

    fn offered(&self)->u64 {OFFERED}
    fn queue(&self)->&QueueConfig {if self.queue_sel==0 {&self.events} else {&self.status}}
    fn queue_mut(&mut self)->&mut QueueConfig {if self.queue_sel==0 {&mut self.events} else {&mut self.status}}

    /// Recompute the config-space response payload and size for the current
    /// (select, subsel) pair. Mirrors the kernel's `virtinput_cfg_select` /
    /// `virtinput_cfg_bits` / `virtinput_cfg_abs` probe sequence.
    fn compute_config_response(&mut self) {
        self.config_response=[0;128];
        let select=self.config_select;
        let subsel=self.config_subsel;
        match select {
            virtio_input::CFG_ID_NAME=>{
                let s=b"Nexus Input";
                self.config_response[..s.len()].copy_from_slice(s);
                self.config_size=s.len() as u8;
            }
            virtio_input::CFG_ID_SERIAL=>{
                let s=b"nexus-input-0";
                self.config_response[..s.len()].copy_from_slice(s);
                self.config_size=s.len() as u8;
            }
            virtio_input::CFG_ID_DEVIDS=>{
                // struct virtio_input_devids: bustype(u16), vendor(u16), product(u16), version(u16)
                // BUS_VIRTUAL=0x0006; vendor=0x5358 ("NX"); product=0x454e ("EN"); version=0x0001.
                let bustype=6u16.to_le_bytes();
                let vendor=0x5358u16.to_le_bytes();
                let product=0x454eu16.to_le_bytes();
                let version=1u16.to_le_bytes();
                self.config_response[..2].copy_from_slice(&bustype);
                self.config_response[2..4].copy_from_slice(&vendor);
                self.config_response[4..6].copy_from_slice(&product);
                self.config_response[6..8].copy_from_slice(&version);
                self.config_size=8;
            }
            virtio_input::CFG_PROP_BITS=>{
                // INPUT_PROP_DIRECT: absolute coordinates address the display.
                self.config_response[0]=1<<1;
                self.config_size=1;
            }
            virtio_input::CFG_EV_BITS=>{
                match subsel as u16 {
                    virtio_input::EV_KEY=>{
                        // Advertise exactly the keyboard keys mapped by the
                        // Win32 player plus its three mouse buttons.
                        let size=42usize; // includes BTN_TOUCH (330)
                        for vk in 0..=255 {
                            if let Some(bit)=crate::player::vk_to_linux(vk) {
                                self.config_response[(bit/8) as usize]|=1u8<<(bit%8);
                            }
                        }
                        for bit in [272u16,273,274,virtio_input::BTN_TOUCH] {self.config_response[(bit/8) as usize]|=1u8<<(bit%8);}
                        self.config_size=size as u8;
                    }
                    virtio_input::EV_REL=>{
                        // Set REL_X(0), REL_Y(1), REL_WHEEL(8).
                        let bits=[virtio_input::REL_X,virtio_input::REL_Y,virtio_input::REL_WHEEL];
                        let size=2usize; // ceil(9/8)
                        for &bit in &bits {
                            if bit < size as u16*8 {
                                self.config_response[(bit/8) as usize]|=1u8<<(bit%8);
                            }
                        }
                        self.config_size=size as u8;
                    }
                    virtio_input::EV_ABS=>{
                        // Set ABS_X(0), ABS_Y(1), ABS_MT_SLOT(0x2f), ABS_MT_POSITION_X(0x35),
                        // ABS_MT_POSITION_Y(0x36), ABS_MT_TRACKING_ID(0x39).
                        let bits=[virtio_input::ABS_X,virtio_input::ABS_Y,virtio_input::ABS_MT_SLOT,
                                  virtio_input::ABS_MT_POSITION_X,virtio_input::ABS_MT_POSITION_Y,
                                  virtio_input::ABS_MT_TRACKING_ID];
                        let size=8usize; // ceil(58/8)
                        for &bit in &bits {
                            if bit < size as u16*8 {
                                self.config_response[(bit/8) as usize]|=1u8<<(bit%8);
                            }
                        }
                        self.config_size=size as u8;
                    }
                    _=>{
                        // EV_MSC, EV_SW, EV_LED, EV_SND, EV_REP: no codes advertised.
                        self.config_size=0;
                    }
                }
            }
            virtio_input::CFG_ABS_INFO=>{
                // struct virtio_input_absinfo: min(u32), max(u32), fuzz(u32), flat(u32), res(u32)
                let (min,max)=match subsel as u16 {
                    virtio_input::ABS_MT_SLOT=>(0u32,7u32),
                    virtio_input::ABS_MT_TRACKING_ID=>(0u32,0x7fff_ffff),
                    virtio_input::ABS_X|virtio_input::ABS_Y|virtio_input::ABS_MT_POSITION_X|virtio_input::ABS_MT_POSITION_Y=>(0u32,virtio_input::ABS_COORD_MAX),
                    _=>{self.config_size=0;return;},
                };
                let vals=[min,max,0u32,0u32,0u32];
                for (i,v) in vals.iter().enumerate() {
                    self.config_response[i*4..i*4+4].copy_from_slice(&v.to_le_bytes());
                }
                self.config_size=20;
            }
            _=>{
                self.config_size=0;
            }
        }
    }

    pub fn read(&self,offset:u64,size:u8)->Result<u32,String> {
        // Config space: byte-level access at 0x100..0x200 (select/subsel/size + union).
        if (0x100..0x200).contains(&offset) {
            if !(1..=4).contains(&size) {return Err("Config access must be 1..4 bytes".into());}
            if offset+u64::from(size)>0x200 {return Err("Config read crosses device config space".into());}
            let at=(offset-0x100) as usize;
            let mut out=[0;4];
            let src:&[u8]=match offset {
                0x100=>&[self.config_select],
                0x101=>&[self.config_subsel],
                0x102=>&[self.config_size],
                0x103..=0x107=>&[0;4][..size as usize],
                _=>{
                    // Union data at offset 0x108+: index into config_response.
                    let union_at=at-8;
                    let end=(union_at+size as usize).min(128);
                    &self.config_response[union_at..end]
                }
            };
            out[..size as usize].copy_from_slice(&src[..size as usize]);
            return Ok(u32::from_le_bytes(out));
        }
        if size!=4||offset%4!=0 {return Err("VirtIO registers require aligned 32-bit access".into());}
        Ok(match offset {
            0=>virtio_input::MAGIC,4=>virtio_input::VERSION,8=>virtio_input::DEVICE_ID,0xc=>virtio_input::VENDOR_ID,
            0x10=>if self.features_sel<2 {(self.offered()>>(self.features_sel*32)) as u32} else {0},
            0x34=>u32::from(MAX_QUEUE_INPUT), // two queues (events, status)
            0x44=>u32::from(self.queue().ready),0x48=>0,0x58=>0,
            0x60=>{let v=self.interrupt;if ISR_DIAG.load(std::sync::atomic::Ordering::Relaxed)<20 {eprintln!("NEXUS_INPUT_DIAG ISR read value=0x{:x}",v);ISR_DIAG.fetch_add(1,std::sync::atomic::Ordering::Relaxed);}v},0x70=>self.status_reg,0xfc=>0,
            // Shared-memory (SHM) region registers: no shared memory.
            0xac=>0,0xb0=>0xffff_ffff,0xb4=>0xffff_ffff,0xb8=>0,0xbc=>0,
            _=>return Err(format!("Unsupported VirtIO-MMIO input read 0x{offset:x}")),
        })
    }

    fn set_status(&mut self,value:u32)->Result<(),String> {
        if value==0 {
            self.features_sel=0;self.driver_sel=0;self.driver_features=0;self.invalid_feature_page=false;
            self.queue_sel=0;self.events=QueueConfig::default();self.status=QueueConfig::default();
            self.status_reg=0;self.interrupt=0;self.pending=false;
            self.config_select=virtio_input::CFG_UNSET;self.config_subsel=0;self.config_size=0;
            self.config_response=[0;128];
            return Ok(());
        }
        if self.status_reg&(FAILED|NEEDS_RESET)!=0 {return Err("VirtIO device requires full reset".into());}
        if value&!(ACK|DRIVER|DRIVER_OK|FEATURES_OK|FAILED)!=0||value&self.status_reg!=self.status_reg {return Err("Invalid/non-monotonic device status".into());}
        if value&DRIVER!=0&&value&ACK==0 {return Err("DRIVER requires ACKNOWLEDGE".into());}
        if value&FEATURES_OK!=0 {
            if value&(ACK|DRIVER)!=(ACK|DRIVER) {return Err("FEATURES_OK requires DRIVER".into());}
            if self.driver_features&virtio_input::F_VERSION_1==0||self.driver_features&!self.offered()!=0||self.invalid_feature_page {
                self.status_reg=value&!(FEATURES_OK|DRIVER_OK);return Ok(());
            }
        }
        if value&DRIVER_OK!=0&&(self.status_reg&FEATURES_OK==0||value&FEATURES_OK==0) {return Err("DRIVER_OK before accepted FEATURES_OK".into());}
        self.status_reg=value;Ok(())
    }

    pub fn write(&mut self,offset:u64,size:u8,value:u32)->Result<(),String> {
        // Config space: byte-level writes to select/subsel trigger a response recompute.
        if (0x100..0x200).contains(&offset) {
            if !(1..=4).contains(&size) {return Err("Config access must be 1..4 bytes".into());}
            if offset+u64::from(size)>0x200 {return Err("Config write crosses device config space".into());}
            let byte=(value&0xff) as u8;
            match offset {
                0x100=>{self.config_select=byte;self.compute_config_response();}
                0x101=>{self.config_subsel=byte;self.compute_config_response();}
                // size/reserved/union are device-owned (read-only from guest perspective).
                _=>{}
            }
            return Ok(());
        }
        if size!=4||offset%4!=0 {return Err("VirtIO registers require aligned 32-bit access".into());}
        if offset==0x70 {return self.set_status(value);}
        if offset==0x64 {if ISR_DIAG.load(std::sync::atomic::Ordering::Relaxed)<40 {eprintln!("NEXUS_INPUT_DIAG ISR_ACK write value=0x{:x}",value);}self.interrupt&=!(value&3);return Ok(());}
        if self.status_reg&(FAILED|NEEDS_RESET)!=0 {return Err("VirtIO device requires reset".into());}
        match offset {
            0x14=>self.features_sel=value,
            0x24=>self.driver_sel=value,
            0x20=>{
                if self.status_reg&DRIVER==0||self.status_reg&FEATURES_OK!=0 {return Err("Feature write outside negotiation".into());}
                if self.driver_sel<2 {let shift=self.driver_sel*32;self.driver_features=(self.driver_features&!(0xffff_ffffu64<<shift))|(u64::from(value)<<shift);}
                else if value!=0 {self.invalid_feature_page=true;}
            }
            0x30=>self.queue_sel=value,
            0x50=>{
                if value!=0||!self.queue().ready||self.status_reg&DRIVER_OK==0 {return Err("Notify for unavailable/not-started queue".into());}
                if self.queue_sel>1 {return Err("Invalid queue selection".into());}
                self.pending=true;
            }
            0x38|0x44|0x80|0x84|0x90|0x94|0xa0|0xa4=>{
                if self.queue_sel>1||self.status_reg&FEATURES_OK==0 {return Err("Unavailable queue or features not accepted".into());}
                if offset==0x44&&value==0 {let q=self.queue_mut();q.ready=false;q.active=None;self.pending=false;return Ok(());}
                if self.queue().ready {
                    if offset==0x44&&value==1 {self.pending=true;return Ok(());}
                    return Err("Live queue cannot be reprogrammed".into());
                }
                let q=self.queue_mut();
                match offset {
                    0x38=>{if value==0||value>u32::from(MAX_QUEUE_INPUT)||!value.is_power_of_two() {return Err("Invalid queue size".into());}q.size=value as u16;}
                    0x44=>{if value>1 {return Err("QueueReady must be 0 or 1".into());}q.ready=value!=0;if q.ready {self.pending=true;}}
                    _=>{
                        let address=match offset {0x80|0x84=>&mut q.desc,0x90|0x94=>&mut q.avail,_=>&mut q.used};
                        if offset&4==0 {*address=(*address&0xffff_ffff_0000_0000)|u64::from(value);} else {*address=(*address&0xffff_ffff)|(u64::from(value)<<32);}
                    }
                }
            }
            // SHM region registers: accept and ignore.
            0xac|0xb0|0xb4|0xb8|0xbc=>{}
            _=>return Err(format!("Unsupported VirtIO-MMIO input write 0x{offset:x}")),
        }
        Ok(())
    }

    /// Bounded synchronous dispatch. Serves both the events queue (device
    /// producer: injects events from the backend into guest writable buffers)
    /// and the status queue (device consumer: drains guest status buffers).
    pub fn service(&mut self,m:&mut GuestMemory<'_>,backend:&mut dyn InputBackend,budget:usize)->Result<Vec<Completion>,String> {
        if budget==0||budget>MAX_QUEUE_INPUT as usize {return Err("Service budget must be 1..256".into());}
        if self.status_reg&DRIVER_OK!=DRIVER_OK {return Ok(Vec::new());}
        // Diagnostic: log virtqueue state before servicing.
        if let Some(q)=self.events.active.as_ref() {
            let mut ab=[0u8;2]; let mut ub=[0u8;2];
            if m.read(self.events.avail+2,&mut ab).is_ok() {
                let ai=u16::from_le_bytes(ab);
                if m.read(self.events.used+2,&mut ub).is_ok() {
                    let ui=u16::from_le_bytes(ub);
                    if VQ_DIAG.load(std::sync::atomic::Ordering::Relaxed)<30 {
                        eprintln!("NEXUS_INPUT_DIAG vq_state avail_idx={} used_idx={} next_used={} status=0x{:x} irq={}",ai,ui,q.next_used(),self.status_reg,self.interrupt);
                        VQ_DIAG.fetch_add(1,std::sync::atomic::Ordering::Relaxed);
                    }
                }
            }
        }
        // No pending gate: the kernel may re-post buffers without re-setting
        // QueueReady or the notify register. Always check the avail ring.
        let result=(|| {
            let mut done=Vec::new();
            // Events queue (queue 0): device = producer.
            if self.events.ready&&self.events.active.is_none() {
                self.events.active=Some(SplitQueue::new(m,self.events.size,self.events.desc,self.events.avail,self.events.used)?);
            }
            if let Some(queue)=self.events.active.as_mut() {
                let (injected,asserted)=service_events(m,queue,backend,budget)?;
                if asserted {self.interrupt|=1;}
                if injected>0 {done.push(Completion{head:0,events:injected,notify:asserted});}
            }
            // Status queue (queue 1): device = consumer.
            if self.status.ready&&self.status.active.is_none() {
                self.status.active=Some(SplitQueue::new(m,self.status.size,self.status.desc,self.status.avail,self.status.used)?);
            }
            if let Some(queue)=self.status.active.as_mut() {
                let (drained,asserted)=service_status(m,queue,budget)?;
                if asserted {self.interrupt|=1;}
                if drained>0 {done.push(Completion{head:0,events:drained,notify:asserted});}
            }
            // Recompute pending: any queue with an available chain keeps work pending.
            let events_pending=self.events.active.as_ref().is_some_and(|q|q.peek(m).ok().flatten().is_some());
            let status_pending=self.status.active.as_ref().is_some_and(|q|q.peek(m).ok().flatten().is_some());
            self.pending=events_pending||status_pending;
            Ok(done)
        })();
        if result.is_err() {self.status_reg|=NEEDS_RESET;self.interrupt|=2;self.pending=false;}
        result
    }
}

impl Default for InputMmio {fn default()->Self {Self::new()}}

#[cfg(test)]
mod touch_capability_tests {
    use super::*;
    #[test] fn advertises_direct_touch_and_only_supported_axis_bounds() {
        let mut d=InputMmio::new();
        d.write(0x100,1,virtio_input::CFG_PROP_BITS as u32).unwrap();
        assert_eq!(d.read(0x102,1).unwrap(),1);assert_eq!(d.read(0x108,1).unwrap(),2);
        d.write(0x100,1,virtio_input::CFG_EV_BITS as u32).unwrap();
        d.write(0x101,1,virtio_input::EV_KEY as u32).unwrap();
        assert_eq!(d.read(0x102,1).unwrap(),42);
        assert_ne!(d.read(0x108+41,1).unwrap()&(1<<2),0);
        d.write(0x100,1,virtio_input::CFG_ABS_INFO as u32).unwrap();
        for axis in [virtio_input::ABS_X,virtio_input::ABS_Y,virtio_input::ABS_MT_POSITION_X,virtio_input::ABS_MT_POSITION_Y] {
            d.write(0x101,1,axis as u32).unwrap();
            assert_eq!(d.read(0x102,1).unwrap(),20);assert_eq!(d.read(0x108,4).unwrap(),0);
            assert_eq!(d.read(0x10c,4).unwrap(),virtio_input::ABS_COORD_MAX);
        }
        d.write(0x101,1,0xff).unwrap();assert_eq!(d.read(0x102,1).unwrap(),0);
    }
}
