//! VirtIO-MMIO GPU transport. Service requires all vCPUs/workers stopped.
//! Queue 0 handles standard 2D control requests; cursor queue support is pending.
use crate::{guest_memory::GuestMemory,virtio_gpu::{self,Completion,GpuBackend,OFFERED},virtqueue::{SplitQueue,MAX_QUEUE}};

const ACK:u32=1;
const DRIVER:u32=2;
const DRIVER_OK:u32=4;
const FEATURES_OK:u32=8;
const NEEDS_RESET:u32=64;
const FAILED:u32=128;

#[derive(Default)]
struct QueueConfig {size:u16,ready:bool,desc:u64,avail:u64,used:u64,active:Option<SplitQueue>}

pub struct GpuMmio {
    features_sel:u32,driver_sel:u32,driver_features:u64,invalid_feature_page:bool,
    queue_sel:u32,command:QueueConfig,res_update:QueueConfig,status:u32,interrupt:u32,pending:bool,
    standard:crate::virtio_gpu_2d::Device,
}

impl GpuMmio {
    pub fn new()->Self {Self{features_sel:0,driver_sel:0,driver_features:0,invalid_feature_page:false,
        queue_sel:0,command:QueueConfig::default(),res_update:QueueConfig::default(),status:0,interrupt:0,pending:false,
        standard:crate::virtio_gpu_2d::Device::default()}}

    pub fn irq_asserted(&self)->bool {self.interrupt!=0}
    pub fn work_pending(&self)->bool {self.pending}
    pub fn take_frame_changed(&mut self)->bool {self.standard.take_frame_changed()}
    pub fn take_scanout_changed(&mut self)->bool {self.standard.take_scanout_changed()}
    pub fn scanout_has_pixels(&self)->bool {self.standard.scanout_has_pixels()}
    pub fn diagnostic(&self)->String {self.standard.diagnostic()}

    fn offered(&self)->u64 {OFFERED}
    fn queue(&self)->&QueueConfig {if self.queue_sel==0 {&self.command} else {&self.res_update}}
    fn queue_mut(&mut self)->&mut QueueConfig {if self.queue_sel==0 {&mut self.command} else {&mut self.res_update}}

    pub fn read(&self,offset:u64,size:u8)->Result<u32,String> {
        if size!=4||offset%4!=0 {return Err("VirtIO registers require aligned 32-bit access".into());}
        Ok(match offset {
            0=>virtio_gpu::MAGIC,4=>virtio_gpu::VERSION,8=>virtio_gpu::DEVICE_ID,0xc=>virtio_gpu::VENDOR_ID,
            0x10=>if self.features_sel<2 {(self.offered()>>(self.features_sel*32)) as u32} else {0},
            0x34=>if self.queue_sel<2 {u32::from(MAX_QUEUE)} else {0},
            0x44=>u32::from(self.queue().ready),0x48=>0,0x58=>0, // no readable-queue counts beyond selection.
            0x60=>self.interrupt,0x70=>self.status,0xfc=>0,
            // Shared-memory (SHM) region registers. The Linux virtio core probes
            // SHM by writing SHM_SEL then reading SHM_LEN; a length of -1 (all
            // ones) signals "no shared memory", so the driver proceeds without
            // SHM buffers. This mirrors QEMU's virtio-mmio behavior.
            0xac=>0,0xb0=>0xffff_ffff,0xb4=>0xffff_ffff,0xb8=>0,0xbc=>0,
            0x100|0x104|0x10c=>0, // events_read, events_clear, num_capsets
            0x108=>1, // one scanout
            _=>return Err(format!("Unsupported VirtIO-MMIO gpu read 0x{offset:x}")),
        })
    }

    fn set_status(&mut self,value:u32)->Result<(),String> {
        if value==0 {
            self.features_sel=0;self.driver_sel=0;self.driver_features=0;self.invalid_feature_page=false;
            self.queue_sel=0;self.command=QueueConfig::default();self.res_update=QueueConfig::default();
            self.status=0;self.interrupt=0;self.pending=false;self.standard.reset();
            return Ok(());
        }
        if self.status&(FAILED|NEEDS_RESET)!=0 {return Err("VirtIO device requires full reset".into());}
        if value&!(ACK|DRIVER|DRIVER_OK|FEATURES_OK|FAILED)!=0||value&self.status!=self.status {return Err("Invalid/non-monotonic device status".into());}
        if value&DRIVER!=0&&value&ACK==0 {return Err("DRIVER requires ACKNOWLEDGE".into());}
        if value&FEATURES_OK!=0 {
            if value&(ACK|DRIVER)!=(ACK|DRIVER) {return Err("FEATURES_OK requires DRIVER".into());}
            if self.driver_features&virtio_gpu::F_VERSION_1==0||self.driver_features&!self.offered()!=0||self.invalid_feature_page {
                self.status=value&!(FEATURES_OK|DRIVER_OK);return Ok(());
            }
        }
        if value&DRIVER_OK!=0&&(self.status&FEATURES_OK==0||value&FEATURES_OK==0) {return Err("DRIVER_OK before accepted FEATURES_OK".into());}
        self.status=value;Ok(())
    }

    pub fn write(&mut self,offset:u64,size:u8,value:u32)->Result<(),String> {
        if size!=4||offset%4!=0 {return Err("VirtIO registers require aligned 32-bit access".into());}
        if offset==0x70 {return self.set_status(value);}
        if offset==0x64 {self.interrupt&=!(value&3);return Ok(());}
        if self.status&(FAILED|NEEDS_RESET)!=0 {return Err("VirtIO device requires reset".into());}
        match offset {
            0x14=>self.features_sel=value,
            0x24=>self.driver_sel=value,
            0x20=>{
                if self.status&DRIVER==0||self.status&FEATURES_OK!=0 {return Err("Feature write outside negotiation".into());}
                if self.driver_sel<2 {let shift=self.driver_sel*32;self.driver_features=(self.driver_features&!(0xffff_ffffu64<<shift))|(u64::from(value)<<shift);}
                else if value!=0 {self.invalid_feature_page=true;}
            }
            0x30=>self.queue_sel=value,
            0x50=>{
                if value!=0||!self.command.ready||self.status&DRIVER_OK==0 {return Err("Unsupported or unavailable GPU queue notification".into());}
                self.pending=true;
            }
            0x38|0x44|0x80|0x84|0x90|0x94|0xa0|0xa4=>{
                if self.queue_sel>1||self.status&FEATURES_OK==0 {return Err("Unavailable queue or features not accepted".into());}
                if offset==0x44&&value==0 {let q=self.queue_mut();q.ready=false;q.active=None;self.pending=false;return Ok(());}
                if self.queue().ready {
                    if offset==0x44&&value==1 {return Ok(());}
                    return Err("Live queue cannot be reprogrammed".into());
                }
                let q=self.queue_mut();
                match offset {
                    0x38=>{if value==0||value>u32::from(MAX_QUEUE)||!value.is_power_of_two() {return Err("Invalid queue size".into());}q.size=value as u16;}
                    0x44=>{if value>1 {return Err("QueueReady must be 0 or 1".into());}q.ready=value!=0;}
                    _=>{
                        let address=match offset {0x80|0x84=>&mut q.desc,0x90|0x94=>&mut q.avail,_=>&mut q.used};
                        if offset&4==0 {*address=(*address&0xffff_ffff_0000_0000)|u64::from(value);} else {*address=(*address&0xffff_ffff)|(u64::from(value)<<32);}
                    }
                }
            }
            0x104=>{}, // events_clear (no asynchronous configuration events)
            // Shared-memory (SHM) region registers: accept and ignore. SHM_LEN
            // reads return -1 (no shared memory), so the driver never uses SHM
            // buffers; these writes are the virtio core's SHM probe.
            0xac|0xb0|0xb4|0xb8|0xbc=>{}
            _=>return Err(format!("Unsupported VirtIO-MMIO gpu write 0x{offset:x}")),
        }
        Ok(())
    }

    /// Bounded synchronous dispatch, never called directly from an
    /// instruction-emulator callback. Serves the command queue.
    pub fn service(&mut self,m:&mut GuestMemory<'_>,backend:&mut dyn GpuBackend,budget:usize)->Result<Vec<Completion>,String> {
        if budget==0||budget>MAX_QUEUE as usize {return Err("Service budget must be 1..256".into());}
        if self.status&(DRIVER_OK|FAILED|NEEDS_RESET)!=DRIVER_OK||!self.command.ready {return Err("VirtIO gpu device/queue not running".into());}
        if !self.pending {return Ok(Vec::new());}
        let result=(|| {
            if self.command.active.is_none() {self.command.active=Some(SplitQueue::new(m,self.command.size,self.command.desc,self.command.avail,self.command.used)?);}
            let queue=self.command.active.as_mut().ok_or("Missing active command queue")?;
            let mut done=Vec::new();
            for _ in 0..budget {
                let Some(chain)=queue.peek(m)? else {break;};
                let first=chain.descriptors.first().ok_or("Empty GPU chain")?;
                let mut opcode=[0u8;4];let mut copied=0;
                for desc in &chain.descriptors {
                    if desc.writable {break;}
                    let n=(desc.length as usize).min(opcode.len()-copied);
                    if n!=0 {m.read(desc.address,&mut opcode[copied..copied+n])?;copied+=n;}
                    if copied==opcode.len() {break;}
                }
                if copied!=opcode.len() {return Err("GPU opcode unavailable".into());}
                let opcode=u32::from_le_bytes(opcode);
                let completion=if opcode<=virtio_gpu::CMD_SCANOUT2D && first.length==24 {
                    // Legacy synthetic smoke only; Linux uses standard opcodes.
                    virtio_gpu::process_one(m,queue,backend)?.ok_or("GPU chain vanished")?
                } else {
                    let written=self.standard.execute_chain(m,&chain,backend)?;
                    queue.complete(m,chain.head,written)?;
                    Completion{head:chain.head,status:0,written,notify:chain.notify,error:None}
                };
                if completion.notify {self.interrupt|=1;}
                done.push(completion);
            }
            self.pending=queue.peek(m)?.is_some();
            Ok(done)
        })();
        if result.is_err() {self.status|=NEEDS_RESET;self.interrupt|=2;self.pending=false;}
        result
    }


}

impl Default for GpuMmio {fn default()->Self {Self::new()}}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{guest_memory::RamRegion,virtio_gpu::{ScanoutBackend,Surface,FORMAT_XRGB8888}};
    #[test] fn standard_control_queue_display_info_and_capabilities() {
        let mut ram=vec![0u8;0x8000];
        // Split queue head 0: standard GET_DISPLAY_INFO -> writable response.
        ram[0x100..0x108].copy_from_slice(&0x1000u64.to_le_bytes());
        ram[0x108..0x10c].copy_from_slice(&2u32.to_le_bytes());
        ram[0x10c..0x110].copy_from_slice(&[1,0,1,0]);
        ram[0x110..0x118].copy_from_slice(&0x1002u64.to_le_bytes());
        ram[0x118..0x11c].copy_from_slice(&22u32.to_le_bytes());
        ram[0x11c..0x120].copy_from_slice(&[1,0,2,0]);
        ram[0x120..0x128].copy_from_slice(&0x2000u64.to_le_bytes());
        ram[0x128..0x12c].copy_from_slice(&408u32.to_le_bytes());
        ram[0x12c..0x130].copy_from_slice(&[2,0,0,0]);
        ram[0x202..0x204].copy_from_slice(&1u16.to_le_bytes());
        ram[0x1000..0x1004].copy_from_slice(&0x100u32.to_le_bytes());
        let mut m=GuestMemory::new(vec![RamRegion{gpa:0,bytes:&mut ram,writable:true}]).unwrap();
        let mut d=GpuMmio::new();let mut backend=ScanoutBackend{surface:Surface::allocate(4,3,FORMAT_XRGB8888,16).unwrap()};
        assert_eq!(d.read(0x10,4).unwrap(),0);assert_eq!(d.read(0x108,4).unwrap(),1);
        for (offset,value) in [(0x70,1),(0x70,3),(0x24,1),(0x20,1),(0x70,11),(0x70,15),
                               (0x30,0),(0x38,8),(0x80,0x100),(0x90,0x200),(0xa0,0x300),(0x44,1),
                               (0x30,1),(0x50,0)] {d.write(offset,4,value).unwrap();}
        let complete=d.service(&mut m,&mut backend,8).unwrap();assert_eq!(complete.len(),1);
        assert_eq!(complete[0].written,408);assert!(d.irq_asserted());
        let mut response=[0;408];m.read(0x2000,&mut response).unwrap();
        assert_eq!(u32::from_le_bytes(response[..4].try_into().unwrap()),0x1101);
        assert_eq!(u32::from_le_bytes(response[32..36].try_into().unwrap()),800);
        assert!(!d.take_frame_changed());
        d.write(0x64,4,1).unwrap();assert!(!d.irq_asserted());
        d.write(0x70,4,0).unwrap();assert_eq!(d.read(0x70,4).unwrap(),0);
    }
}
