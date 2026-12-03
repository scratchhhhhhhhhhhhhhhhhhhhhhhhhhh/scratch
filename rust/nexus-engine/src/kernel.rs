//! Strict subset of Linux x86 boot protocol 2.12..2.15, 32-bit entry.
//! This is a loader, not firmware or a complete PC platform. Inputs must be trusted.
use std::fs::File;
use std::io::Read;
use std::path::Path;
pub const BOOT_PARAMS:usize=0x10000;
pub const CMDLINE:usize=0x20000;
pub const GDT:usize=0x5000;
pub const STACK:u64=0x90000;
pub const DEFAULT_RAM:usize=256*1024*1024;
// Contiguous low RAM must stay below the VirtIO MMIO page at GPA 0xd0000000.
// >3 GiB requires a discontiguous GPA map and matching E820/initrd placement.
pub const MAX_RAM:usize=3072*1024*1024;
pub fn parse_ram_mib(value:&str)->Result<usize,String> {
    if value.is_empty()||!value.bytes().all(|b|b.is_ascii_digit()) {return Err("RAM MiB must be an unsigned decimal integer".into());}
    let mib=value.parse::<usize>().map_err(|_|"RAM MiB overflows host size")?;
    if !(128..=3072).contains(&mib) {return Err("Kernel RAM must be 128..3072 MiB".into());}
    Ok(mib*1024*1024)
}
pub const MAX_INPUT:usize=64*1024*1024;
fn u16_at(b:&[u8],i:usize)->u16 {u16::from_le_bytes(b[i..i+2].try_into().unwrap())}
fn u32_at(b:&[u8],i:usize)->u32 {u32::from_le_bytes(b[i..i+4].try_into().unwrap())}
fn u64_at(b:&[u8],i:usize)->u64 {u64::from_le_bytes(b[i..i+8].try_into().unwrap())}
fn put32(b:&mut [u8],i:usize,n:u32) {b[i..i+4].copy_from_slice(&n.to_le_bytes());}
fn put64(b:&mut [u8],i:usize,n:u64) {b[i..i+8].copy_from_slice(&n.to_le_bytes());}
pub fn read_input(path:&Path)->Result<Vec<u8>,String> {
    let file=File::open(path).map_err(|e|e.to_string())?;
    if !file.metadata().map_err(|e|e.to_string())?.is_file() {return Err("Kernel/initramfs must be a regular file".into());}
    let mut data=Vec::new();file.take((MAX_INPUT+1) as u64).read_to_end(&mut data).map_err(|e|e.to_string())?;
    if data.is_empty()||data.len()>MAX_INPUT {return Err("Kernel/initramfs size must be 1..64 MiB".into());}Ok(data)
}
#[derive(Debug)]
pub struct Region {pub address:usize,pub bytes:Vec<u8>}
#[derive(Clone,Copy,Debug)]
pub enum DmaFailure {Error,Panic,ErrorAfter,PanicAfter}
/// Renderer selection that governs the scanout/present path.
/// `Software` is the only implemented path (framebuffer capture + optional
/// window player). `Hardware` is refused at plan validation: guest GPU
/// acceleration is not implemented, so the selection must govern execution
/// by rejecting the unsupported path rather than silently no-op'ing.
#[derive(Clone,Copy,Debug,PartialEq,Eq,Default)]
pub enum Renderer {#[default]Software,Hardware}
impl Renderer {
    pub fn parse(value:&str)->Result<Self,String> {
        match value {"software"=>Ok(Renderer::Software),"hardware"=>Ok(Renderer::Hardware),
            _=>Err("Renderer must be software or hardware".into())}
    }
    pub fn as_str(&self)->&'static str {match self {Renderer::Software=>"software",Renderer::Hardware=>"hardware"}}
}
/// Audio backend selection that governs the VirtIO-audio device's host-side
/// sample sink/source. `Null` discards playback and returns silence (the
/// default, no host audio stack). `Real` records playback to a playable WAV
/// and synthesizes a real tone for capture, carrying real audio data without
/// a host audio device.
#[derive(Clone,Copy,Debug,PartialEq,Eq,Default)]
pub enum AudioBackendKind {#[default]Null,Real}
impl AudioBackendKind {
    pub fn parse(value:&str)->Result<Self,String> {
        match value {"null"=>Ok(AudioBackendKind::Null),"real"=>Ok(AudioBackendKind::Real),
            _=>Err("Audio backend must be null or real".into())}
    }
    pub fn as_str(&self)->&'static str {match self {AudioBackendKind::Null=>"null",AudioBackendKind::Real=>"real"}}
}
#[derive(Debug)]
pub struct KernelPlan {
    pub dma_failure:Option<DmaFailure>,pub cpu_count:u32,pub apic_probe:bool,pub regions:Vec<Region>, pub ram_bytes:usize,pub entry:u64,pub protocol:u16,
    pub runtime_end:usize,pub initrd_address:Option<usize>,pub framebuffer_output:Option<std::path::PathBuf>,pub android_init_probe:bool,pub android_observe:bool,pub bridge_probe:bool,pub bridge_apk:Option<std::path::PathBuf>,pub bridge_home_check:bool,pub player:Option<std::sync::Arc<crate::player::Session>>,pub renderer:Renderer,pub net_probe:bool,pub audio_probe:bool,pub audio_backend:AudioBackendKind,pub gpu_probe:bool,pub input_probe:bool,
}
impl KernelPlan {
    pub fn build(image:&[u8],initrd:Option<&[u8]>,command:&str,ram:usize)->Result<Self,String> {
        if !(128*1024*1024..=MAX_RAM).contains(&ram)||ram%4096!=0 {return Err("Kernel RAM must be page-aligned 128..3072 MiB".into());}
        if image.len()<0x268||image.len()>MAX_INPUT {return Err("Truncated/oversized Linux boot image".into());}
        if u16_at(image,0x1fe)!=0xaa55 || &image[0x202..0x206]!=b"HdrS" {return Err("Not an x86 Linux bzImage (AA55/HdrS missing)".into());}
        let protocol=u16_at(image,0x206);
        if !(0x20c..=0x20f).contains(&protocol) {return Err("Supported Linux boot protocols: 2.12..2.15 only".into());}
        let header_end=0x202+usize::from(image[0x201]);
        let setup=(usize::from(if image[0x1f1]==0 {4} else {image[0x1f1]})+1)*512;
        if !(0x264..=0x290).contains(&header_end)||setup<header_end||setup>=image.len() {return Err("Invalid/truncated setup header or protected payload".into());}
        if image[0x211]&1==0||u16_at(image,0x236)&1==0||u32_at(image,0x23c)!=0 {return Err("Only loaded-high x86-64 bzImage on standard PC subarchitecture supported".into());}
        let payload=&image[setup..];let declared=u32_at(image,0x1f4) as usize*16;
        if declared==0||declared>payload.len().saturating_add(15)||payload.len()>declared.saturating_add(16) {return Err("Protected payload length disagrees with syssize".into());}
        let reloc=image[0x234];
        if reloc>1 {return Err("Invalid relocatable_kernel flag".into());}
        let alignment=u32_at(image,0x230) as usize;
        if !alignment.is_power_of_two()||alignment>32*1024*1024 {return Err("Unsupported kernel alignment".into());}
        let (address,runtime_start)=if reloc==1 {
            let address=alignment.max(0x100000);(address,address)
        } else {
            let address=u32_at(image,0x214) as usize;
            let preferred=usize::try_from(u64_at(image,0x258)).map_err(|_|"Kernel runtime address overflow")?;
            if address<0x100000||address%4096!=0||preferred<0x100000||preferred%4096!=0 {
                return Err("Invalid nonrelocatable load/runtime address".into());
            }(address,preferred)
        };
        let runtime=u32_at(image,0x260) as usize;
        let load_end=address.checked_add(payload.len()).ok_or("Kernel payload address overflow")?;
        let runtime_end=runtime_start.checked_add(runtime).ok_or("Kernel runtime overflow")?.max(load_end);
        if runtime<payload.len()||runtime_end>ram {return Err("Kernel runtime/decompression region does not fit RAM".into());}
        let cap=(u32_at(image,0x238) as usize).min(4096);
        if command.as_bytes().contains(&0)||command.len()+1>cap {return Err("Command line contains NUL or exceeds kernel/prototype limit".into());}
        let mut params=vec![0;4096];params[0x1f1..header_end].copy_from_slice(&image[0x1f1..header_end]);
        params[0x210]=0xff;params[0x211]&=!0x60; // Undefined loader; clear QUIET/KEEP_SEGMENTS.
        put32(&mut params,0x214,address as u32);put32(&mut params,0x228,CMDLINE as u32);
        put32(&mut params,0x218,0);put32(&mut params,0x21c,0);put64(&mut params,0x250,0); // no setup_data chain
        params[0x1e8]=3; // boot_params.e820_entries, packed entries of 20 bytes.
        for (i,(start,size,kind)) in [(0u64,0x9fc00u64,1u32),(0x9fc00,0x60400,2),(0x100000,(ram-0x100000) as u64,1)].into_iter().enumerate() {
            let at=0x2d0+i*20;put64(&mut params,at,start);put64(&mut params,at+8,size);put32(&mut params,at+16,kind);
        }
        let mut cmd=command.as_bytes().to_vec();cmd.push(0);
        let mut gdt=vec![0;32];put64(&mut gdt,16,0x00cf9b000000ffff);put64(&mut gdt,24,0x00cf93000000ffff);
        let mut regions=vec![Region{address:BOOT_PARAMS,bytes:params},Region{address:CMDLINE,bytes:cmd},Region{address:GDT,bytes:gdt},Region{address,bytes:payload.to_vec()}];
        let mut initrd_address=None;
        if let Some(data)=initrd {
            if data.is_empty()||data.len()>MAX_INPUT {return Err("Initramfs size must be 1..64 MiB".into());}
            let top=(ram as u64).min(u64::from(u32_at(image,0x22c))+1) as usize;
            let at=top.checked_sub(data.len()).ok_or("Initramfs exceeds address limit")?&!4095;
            if at<runtime_end {return Err("Initramfs overlaps kernel runtime/decompression region".into());}
            put32(&mut regions[0].bytes,0x218,at as u32);put32(&mut regions[0].bytes,0x21c,data.len() as u32);
            regions.push(Region{address:at,bytes:data.to_vec()});initrd_address=Some(at);
        }
        let p=Self{dma_failure:None,cpu_count:1,apic_probe:false,regions,ram_bytes:ram,entry:address as u64,protocol,runtime_end,initrd_address,framebuffer_output:None,android_init_probe:false,android_observe:false,bridge_probe:false,bridge_apk:None,bridge_home_check:false,player:None,renderer:Renderer::Software,net_probe:false,audio_probe:false,audio_backend:AudioBackendKind::Null,gpu_probe:false,input_probe:false};p.validate_regions()?;Ok(p)
    }
    /// Linux early TSC calibration handoff for vendors which don't consume CPUID15.
    /// Kernel versions lacking this parameter still need a verified clocksource gate.
    pub fn command_with_tsc_hz(&self,hz:u64)->Result<Vec<u8>,String> {
        crate::tsc::frequency_leaf(hz)?;
        let command=&self.regions.iter().find(|r|r.address==CMDLINE).ok_or("Missing command line")?.bytes;
        let text=command.strip_suffix(&[0]).ok_or("Unterminated command line")?;
        let text=std::str::from_utf8(text).map_err(|_|"Invalid command line encoding")?;
        if text.split_ascii_whitespace().any(|s|s.starts_with("tsc_early_khz=")) {return Err("tsc_early_khz is managed from the WHP clock, not user nominal MHz".into());}
        let params=&self.regions.iter().find(|r|r.address==BOOT_PARAMS).ok_or("Missing boot_params")?.bytes;
        if params.len()<0x23c {return Err("Truncated clock boot_params".into());}
        let cap=(u32_at(params,0x238) as usize).min(4096);
        let input_arg="virtio_mmio.device=4K@0xd0007000:9";
        let add_input=self.player.is_some()&&!text.split_ascii_whitespace().any(|s|s==input_arg);
        let mut result=format!("{text}{} tsc_early_khz={}",if add_input {format!(" {input_arg}")} else {String::new()},hz/1000).into_bytes();result.push(0);
        if result.len()>cap {return Err("TSC handoff exceeds kernel command-line capacity".into());}
        let end=CMDLINE.checked_add(result.len()).ok_or("Clock command overflow")?;
        if end>self.ram_bytes||self.regions.iter().any(|r|r.address!=CMDLINE&&r.address<end&&CMDLINE<r.address+r.bytes.len()) {return Err("Clock command overlaps another load region".into());}
        Ok(result)
    }
    pub fn with_framebuffer(mut self,path:&Path)->Result<Self,String> {
        let params=self.regions.iter_mut().find(|r|r.address==BOOT_PARAMS).ok_or("Missing boot_params")?;
        crate::framebuffer::configure(&mut params.bytes)?;
        self.framebuffer_output=Some(path.to_path_buf());Ok(self)
    }
    /// Activate the VirtIO-MMIO net device for the boot. The net device is
    /// constructed and wired into the platform at `MMIO_NET_BASE`; a guest OS
    /// with a VirtIO-net driver can then negotiate and use it.
    pub fn with_net_probe(mut self)->Self {self.net_probe=true;self}
    pub fn with_audio_probe(mut self)->Self {self.audio_probe=true;self}
    pub fn with_audio_backend_real(mut self)->Self {self.audio_backend=AudioBackendKind::Real;self}
    /// Activate the VirtIO-MMIO GPU device for the boot. The GPU device is
    /// constructed and wired into the platform at `MMIO_GPU_BASE`; a guest OS
    /// with a VirtIO-GPU driver can then negotiate and submit 2D commands.
    pub fn with_gpu_probe(mut self)->Self {self.gpu_probe=true;self}
    /// Activate the VirtIO-MMIO input device for the boot. The input device is
    /// constructed and wired into the platform at `MMIO_INPUT_BASE`; a guest OS
    /// with a VirtIO-input driver can then negotiate and receive injected events.
    pub fn with_input_probe(mut self)->Self {self.input_probe=true;self}
    pub fn validate_regions(&self)->Result<(),String> {
        if self.dma_failure.is_some()&&(!self.apic_probe||self.cpu_count<2) {return Err("DMA failure injection requires SMP/APIC".into());}
        if !(1..=8).contains(&self.cpu_count)||(!self.apic_probe&&self.cpu_count!=1) {return Err("Multiple CPUs require the explicit APIC profile (1..8 CPUs)".into());}
        if self.renderer==Renderer::Hardware {return Err("Hardware renderer is not implemented; guest GPU acceleration is unavailable, use software".into());}
        if self.net_probe&&self.apic_probe {return Err("Net device probe requires the single-vCPU platform path, not the APIC profile".into());}
        if self.audio_probe&&self.apic_probe {return Err("Audio device probe requires the single-vCPU platform path, not the APIC profile".into());}
        if self.gpu_probe&&self.apic_probe {return Err("GPU device probe requires the single-vCPU platform path, not the APIC profile".into());}
        if self.input_probe&&self.apic_probe {return Err("Input device probe requires the single-vCPU platform path, not the APIC profile".into());}
        if self.audio_backend==AudioBackendKind::Real&&!self.audio_probe {return Err("Real audio backend requires the audio device probe (--audio-probe)".into());}
        for (i,r) in self.regions.iter().enumerate() {
            let end=r.address.checked_add(r.bytes.len()).ok_or("Kernel region overflow")?;
            if r.bytes.is_empty()||end>self.ram_bytes {return Err("Kernel region outside RAM".into());}
            for other in &self.regions[..i] {
                let other_end=other.address.checked_add(other.bytes.len()).ok_or("Kernel region overflow")?;
                if r.address<other_end&&other.address<end {return Err("Overlapping kernel load regions".into());}
            }
        }Ok(())
    }
}
/// Synthetic handshake image for loader execution tests, NOT a Linux kernel.
pub fn contract_image()->Vec<u8> {
    let mut b=vec![0;2560+4096];b[0x1f1]=4;b[0x201]=0x6a;
    b[0x1fe..0x200].copy_from_slice(&0xaa55u16.to_le_bytes());b[0x202..0x206].copy_from_slice(b"HdrS");
    b[0x206..0x208].copy_from_slice(&0x20fu16.to_le_bytes());b[0x211]=1;b[0x234]=1;
    put32(&mut b,0x1f4,256);put32(&mut b,0x214,0x100000);put32(&mut b,0x22c,0x37ffffff);
    put32(&mut b,0x230,0x200000);b[0x236]=1;put32(&mut b,0x238,2048);put32(&mut b,0x260,0x100000);
    let code=[0x8b,0x86,0x28,0x02,0,0,0x8b,0x18,0x8b,0x8e,0x14,0x02,0,0,
        0x8b,0xbe,0x18,0x02,0,0,0x8b,0x17,0x0f,0xb6,0xae,0xe8,0x01,0,0,0xf4];
    b[2560..2560+code.len()].copy_from_slice(&code);b
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn hardware_renderer_is_refused_at_validation() {
        let mut p=KernelPlan::build(&contract_image(),None,"nexus",DEFAULT_RAM).unwrap();
        assert_eq!(p.renderer,Renderer::Software);
        p.renderer=Renderer::Hardware;
        assert!(p.validate_regions().is_err(),"Hardware renderer must be refused");
    }
    #[test] fn software_renderer_validates() {
        let p=KernelPlan::build(&contract_image(),None,"nexus",DEFAULT_RAM).unwrap();
        assert_eq!(p.renderer,Renderer::Software);
        p.validate_regions().unwrap();
    }
    #[test] fn net_probe_requires_single_vcpu_platform_path() {
        let mut p=KernelPlan::build(&contract_image(),None,"nexus",DEFAULT_RAM).unwrap();
        assert!(!p.net_probe);
        p=p.with_net_probe();
        assert!(p.net_probe);
        p.validate_regions().unwrap();
        p.apic_probe=true;p.cpu_count=2;
        assert!(p.validate_regions().is_err(),"net_probe must be refused with APIC profile");
    }
    #[test] fn audio_probe_requires_single_vcpu_platform_path() {
        let mut p=KernelPlan::build(&contract_image(),None,"nexus",DEFAULT_RAM).unwrap();
        assert!(!p.audio_probe);
        p=p.with_audio_probe();
        assert!(p.audio_probe);
        p.validate_regions().unwrap();
        p.apic_probe=true;p.cpu_count=2;
        assert!(p.validate_regions().is_err(),"audio_probe must be refused with APIC profile");
    }
    #[test] fn gpu_probe_requires_single_vcpu_platform_path() {
        let mut p=KernelPlan::build(&contract_image(),None,"nexus",DEFAULT_RAM).unwrap();
        assert!(!p.gpu_probe);
        p=p.with_gpu_probe();
        assert!(p.gpu_probe);
        p.validate_regions().unwrap();
        p.apic_probe=true;p.cpu_count=2;
        assert!(p.validate_regions().is_err(),"gpu_probe must be refused with APIC profile");
    }
    #[test] fn real_audio_backend_requires_audio_probe() {
        let mut p=KernelPlan::build(&contract_image(),None,"nexus",DEFAULT_RAM).unwrap();
        assert_eq!(p.audio_backend,AudioBackendKind::Null);
        // Real backend without the audio device probe is refused.
        p=p.with_audio_backend_real();
        assert_eq!(p.audio_backend,AudioBackendKind::Real);
        assert!(p.validate_regions().is_err(),"real audio backend must require --audio-probe");
        // Real backend with the probe validates.
        p=p.with_audio_probe();
        assert!(p.validate_regions().is_ok());
    }
    #[test] fn clock_handoff_uses_actual_frequency_and_preserves_command_prefix() {
        let mut p=KernelPlan::build(&contract_image(),None,"nexus",DEFAULT_RAM).unwrap();
        assert_eq!(p.command_with_tsc_hz(2_600_123_000).unwrap(),b"nexus tsc_early_khz=2600123\0");
        assert!(p.command_with_tsc_hz(0).is_err());
        p.regions.iter_mut().find(|r|r.address==CMDLINE).unwrap().bytes=b"tsc_early_khz=1\0".to_vec();
        assert!(p.command_with_tsc_hz(2_600_000_000).is_err());
        p.regions.iter_mut().find(|r|r.address==CMDLINE).unwrap().bytes=vec![b'x';2047];
        p.regions.iter_mut().find(|r|r.address==CMDLINE).unwrap().bytes.push(0);
        assert!(p.command_with_tsc_hz(2_600_000_000).is_err());
    }
    #[test] fn boot_params_and_layout() {
        let p=KernelPlan::build(&contract_image(),Some(b"INIT"),"nexus",DEFAULT_RAM).unwrap();
        assert_eq!(p.entry,0x200000);assert_eq!(p.runtime_end,0x300000);
        let b=&p.regions[0].bytes;assert_eq!(u32_at(b,0x228),CMDLINE as u32);assert_eq!(b[0x1e8],3);
        assert_eq!(u64_at(b,0x2f8),0x100000);assert_eq!(u64_at(b,0x300),(DEFAULT_RAM-0x100000) as u64);
        assert_eq!(u32_at(b,0x218),p.initrd_address.unwrap() as u32);assert_eq!(u32_at(b,0x21c),4);
        assert_eq!(u64_at(b,0x250),0);assert_eq!(b[0x1ef],0);
        assert_eq!(p.regions[1].bytes,b"nexus\0");assert_eq!(p.regions[2].bytes.len(),32);
    }
    #[test] fn malformed_headers_refused() {
        let original=contract_image();
        for (at,value) in [(0x1fe,0),(0x202,0),(0x206,1),(0x207,3),(0x201,0),(0x211,0),(0x236,0),(0x234,2),(0x23c,1)] {
            let mut b=original.clone();b[at]=value;assert!(KernelPlan::build(&b,None,"",DEFAULT_RAM).is_err(),"offset {at:x}");
        }
        for len in [0,0x100,0x267,2560,3000] {assert!(KernelPlan::build(&original[..len],None,"",DEFAULT_RAM).is_err());}
    }
    #[test] fn bounds_and_initrd_collision() {
        let b=contract_image();assert!(KernelPlan::build(&b,None,"nul\0line",DEFAULT_RAM).is_err());
        assert!(KernelPlan::build(&b,None,&"x".repeat(2048),DEFAULT_RAM).is_err());
        for ram in [0,64*1024*1024,DEFAULT_RAM+1,MAX_RAM+4096] {assert!(KernelPlan::build(&b,None,"",ram).is_err());}
        let mut bad=b.clone();put32(&mut bad,0x260,u32::MAX);assert!(KernelPlan::build(&bad,None,"",DEFAULT_RAM).is_err());
        bad=b.clone();put32(&mut bad,0x230,3);assert!(KernelPlan::build(&bad,None,"",DEFAULT_RAM).is_err());
        bad=b.clone();put32(&mut bad,0x22c,0x200000);assert!(KernelPlan::build(&bad,Some(b"INIT"),"",DEFAULT_RAM).is_err());
        assert!(KernelPlan::build(&b,Some(b""),"",DEFAULT_RAM).is_err());
    }
    #[test] fn larger_ram_e820_initrd_and_mmio_separation() {
        for mib in [128,256,512,1024,2048,3072] {
            let ram=parse_ram_mib(&mib.to_string()).unwrap();
            let p=KernelPlan::build(&contract_image(),Some(b"INIT"),"nexus",ram).unwrap();
            assert_eq!(p.ram_bytes,ram);assert_eq!(u64_at(&p.regions[0].bytes,0x300),(ram-0x100000) as u64);
            let at=p.initrd_address.unwrap();assert!(at+4<=ram&&at+4<=0x38000000&&at>=p.runtime_end);
            assert!(ram<0xd0000000);
        }
        for bad in ["","127","3073","-128","+256"," 256","256 ","1.5","0x100","184467440737095516160"] {assert!(parse_ram_mib(bad).is_err());}
    }
    #[test] fn nonrelocatable_runtime_is_separate_from_compressed_load() {
        let mut image=contract_image();image[0x234]=0;put64(&mut image,0x258,0x1000000);
        let plan=KernelPlan::build(&image,None,"",DEFAULT_RAM).unwrap();
        assert_eq!(plan.entry,0x100000);assert_eq!(plan.runtime_end,0x1100000);
        put64(&mut image,0x258,u64::MAX);assert!(KernelPlan::build(&image,None,"",DEFAULT_RAM).is_err());
    }
    #[test] fn selected_cpu_count_requires_matching_boot_profile() {
        let mut p=KernelPlan::build(&contract_image(),None,"",DEFAULT_RAM).unwrap();
        for count in 1..=8 {p.cpu_count=count;assert_eq!(p.validate_regions().is_ok(),count==1);}
        p.apic_probe=true;for count in 1..=8 {p.cpu_count=count;p.validate_regions().unwrap();}
        for count in [0,9,u32::MAX] {p.cpu_count=count;assert!(p.validate_regions().is_err());}
    }
    #[test] fn overlap_validation() {
        let mut p=KernelPlan::build(&contract_image(),None,"",DEFAULT_RAM).unwrap();
        p.regions.push(Region{address:BOOT_PARAMS,bytes:vec![1]});assert!(p.validate_regions().is_err());
        p.regions.pop();p.regions.push(Region{address:usize::MAX,bytes:vec![1]});assert!(p.validate_regions().is_err());
    }
}
