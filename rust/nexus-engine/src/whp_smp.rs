// This preflight runs on a disposable partition once per process. The legacy
// bitmap does NOT force exits for host-implemented MSRs. Refuse this APIC
// backend if either TSC_ADJUST direction or IA32_TSC writes bypass us: in
// that case a software latch would silently diverge from the guest clock.
fn verify_tsc_intercepts()->Result<(),String> {
    static RESULT:std::sync::OnceLock<Result<(),String>>=std::sync::OnceLock::new();
    RESULT.get_or_init(|| ->Result<(),String> {
        use crate::cpu;
        let partition=create_machine_with_msr_probe(1,true,2)?;
        let memory=allocate(&partition,cpu::RAM_BYTES)?;
        unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"TSC preflight create VP")?;}
        let _vp=Processor(&partition,0);
        let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
        let code=[0xb9,0x3b,0,0,0,0x31,0xc0,0x31,0xd2,0x0f,0x30,0x0f,0x32,
                  0xb9,0x10,0,0,0,0x0f,0x30,0xf4];
        f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
        unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
        configure_fixture(&partition,&f)?;
        for (msr,write) in [(0x3bu32,true),(0x3b,false),(0x10,true)] {
            let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
            let number=u32::from_le_bytes(exit.0[52..56].try_into().unwrap());
            let is_write=u32::from_le_bytes(exit.0[48..52].try_into().unwrap())&1!=0;
            if expired||exit.reason()!=0x1000||number!=msr||is_write!=write {
                return Err(format!("WHP cannot safely intercept clock MSR {msr:x} write={write}: exit={:x} msr={number:x} write={is_write} timeout={expired}",exit.reason()));
            }
            let rip=u64::from_le_bytes(exit.0[32..40].try_into().unwrap());
            let mode=crate::cpu::CpuMode::from_exit(&exit.0)?;
            set_registers(&partition,&[0x10],&[Register::scalar(mode.next_rip(rip,exit.0[10]&15)?)])?;
        }
        let name=0x2000;let mut tsc=Register::scalar(0);
        unsafe {
            check(WHvGetVirtualProcessorRegisters(partition.0,0,&name,1,&mut tsc),"TSC preflight read")?;
            check(WHvSetVirtualProcessorRegisters(partition.0,0,&name,1,&tsc),"TSC preflight write")?;
        }
        Ok(())
    }).clone().map_err(|e|format!("Coherent APIC TSC backend unavailable: {e}"))
}
fn store_pair(out:&mut Vec<u8>,address:u32) {
    out.push(0xa3);out.extend_from_slice(&address.to_le_bytes());
    out.extend_from_slice(&[0x89,0x15]);out.extend_from_slice(&(address+4).to_le_bytes());
}
fn clock_probe_code()->Vec<u8> {
    let mut clock_probe=Vec::new();
    clock_probe.extend_from_slice(&[0x0f,0x31]);store_pair(&mut clock_probe,0xa100);
    clock_probe.extend_from_slice(&[0xb9,0x3b,0,0,0,0x31,0xc0,0xba,0,1,0,0,0x0f,0x30,0x0f,0x32]);store_pair(&mut clock_probe,0xa108);
    clock_probe.extend_from_slice(&[0x0f,0x31]);store_pair(&mut clock_probe,0xa110);
    clock_probe.extend_from_slice(&[0x31,0xc0,0x31,0xd2,0x0f,0x30,0x0f,0x32]);store_pair(&mut clock_probe,0xa120);
    clock_probe.extend_from_slice(&[0x0f,0x31]);store_pair(&mut clock_probe,0xa118);
    clock_probe.extend_from_slice(&[0xb9,0x10,0,0,0,0x31,0xc0,0xba,0,0x10,0,0,0x0f,0x30,
                                   0xb9,0x3b,0,0,0,0x0f,0x32]);store_pair(&mut clock_probe,0xa128);
    clock_probe.extend_from_slice(&[0x0f,0x31]);store_pair(&mut clock_probe,0xa130);
    clock_probe
}
fn select_tsc_backend()->Result<bool,String> {
    static RESULT:std::sync::OnceLock<Result<bool,String>>=std::sync::OnceLock::new();
    RESULT.get_or_init(||match verify_tsc_intercepts() {
        Ok(())=>{eprintln!("NATIVE_TSC_BACKEND software_legacy_exits");Ok(true)},
        Err(software_error)=>{
            verify_native_tsc().map_err(|native_error|format!("Neither coherent TSC backend is usable: software={software_error}; native={native_error}"))?;
            eprintln!("NATIVE_TSC_BACKEND whp_native (software exits unavailable)");Ok(false)
        }
    }).clone()
}
fn verify_native_tsc()->Result<(),String> {
    use crate::cpu;
    let partition=create_machine_with_msr_probe(1,true,0)?;
    let memory=allocate(&partition,cpu::RAM_BYTES)?;
    unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"Native TSC preflight create VP")?;}
    let _vp=Processor(&partition,0);
    let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
    let mut code=clock_probe_code();code.extend_from_slice(&[0xfa,0xf4]);
    f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    configure_fixture(&partition,&f)?;
    let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
    if expired||exit.reason()!=8 {return Err(format!("Native TSC probe exited 0x{:x} timeout={expired}",exit.reason()));}
    let word=|at:usize|unsafe {std::ptr::read_unaligned(memory.address.cast::<u8>().add(at).cast::<u32>())};
    let q=|at:usize|u64::from(word(at))|(u64::from(word(at+4))<<32);
    let (before,plus,after,latch,actual)=(q(0xa100),q(0xa110),q(0xa118),q(0xa128),q(0xa130));
    let (shift,target,margin)=(1u64<<40,1u64<<44,partition.1.saturating_mul(10));
    let delta=plus.wrapping_sub(before);
    if q(0xa108)!=shift||q(0xa120)!=0||delta<shift.saturating_sub(margin)||delta>shift.saturating_add(margin)
        ||after.wrapping_sub(before)>margin||actual.wrapping_sub(target)>margin
        ||latch.abs_diff(target.wrapping_sub(after))>margin {return Err("Native WHP clock MSRs lack coherent guest RDTSC/adjust semantics".into());}
    let name=0x2096;let mut adjust=Register::scalar(0);
    unsafe {
        check(WHvGetVirtualProcessorRegisters(partition.0,0,&name,1,&mut adjust),"Native TSC adjust read")?;
        if u64::from_le_bytes(adjust.0[..8].try_into().unwrap())!=latch {return Err("Native TSC adjust register disagrees with guest".into());}
        check(WHvSetVirtualProcessorRegisters(partition.0,0,&name,1,&adjust),"Native TSC adjust restore")?;
    }
    Ok(())
}
// All VPs exist and none has executed when this runs. Initialize their WHP
// virtual TSC registers to a common baseline; verify every read back rather
// than assuming a successful set synchronized the clocks. This does not prove
// concurrent running-vCPU skew or host migration safety.
fn initialize_tsc_baseline(partition:&Partition)->Result<(),String> {
    let name=0x2000u32;let baseline=Register::scalar(0);
    for cpu in 0..partition.2 {
        unsafe {check(WHvSetVirtualProcessorRegisters(partition.0,cpu,&name,1,&baseline),"Initialize TSC baseline")?;}
    }
    for cpu in 0..partition.2 {
        let mut value=Register::scalar(0);
        unsafe {check(WHvGetVirtualProcessorRegisters(partition.0,cpu,&name,1,&mut value),"Verify initial TSC baseline")?;}
        let value=u64::from_le_bytes(value.0[..8].try_into().unwrap());
        if value!=0 {return Err(format!("WHP initial TSC synchronization failed CPU{cpu}: {value} != 0"));}
        // Native IA32_TSC_ADJUST is architecturally visible. Do not silently
        // start with a nonzero adjustment introduced by host initialization.
        if !partition.4 {
            let adjust_name=0x2096u32;let mut adjust=Register::scalar(0);
            unsafe {check(WHvGetVirtualProcessorRegisters(partition.0,cpu,&adjust_name,1,&mut adjust),"Verify initial native TSC_ADJUST")?;}
            let adjust=u64::from_le_bytes(adjust.0[..8].try_into().unwrap());
            if adjust!=0 {return Err(format!("Nonzero initial native TSC_ADJUST CPU{cpu}: {adjust}"));}
        }
    }
    eprintln!("NATIVE_TSC_BASELINE_INITIALIZED cpus={} tsc=0 backend={}",partition.2,if partition.4 {"software"} else {"native"});
    Ok(())
}
// Included inside whp::windows. Experimental two-vCPU startup frontend.
// Guest INIT/SIPI commands drive architectural AP startup; markers are guest stores.
// Exercises fixed IPI routing, not the production Linux SMP scheduler or full LAPIC/IOAPIC.
fn registers_at(partition:&Partition,index:u32,names:&[u32],values:&[Register])->Result<(),String> {
    if index>=partition.2||names.len()!=values.len() {return Err("Invalid indexed register access".into());}
    unsafe {check(WHvSetVirtualProcessorRegisters(partition.0,index,names.as_ptr(),names.len() as u32,values.as_ptr()),"WHP indexed registers")}
}
struct ApicDisk {device:crate::virtio_mmio::BlockMmio,backend:crate::overlay::Overlay,accesses:u64,completions:u64,masked_pic_targets:[u64;8]}
// Experimental SMP diagnostic devices. Guest RAM is accessed only while every
// VP is outside WHP Run under the same exclusive gate as block DMA.
struct ApicGpu {device:crate::virtio_gpu_mmio::GpuMmio,backend:crate::virtio_gpu::ScanoutBackend,dynamic:Option<crate::virtio_gpu::DynamicScanoutBackend>,shared:Option<crate::virtio_gpu::SharedScanout>,surface:Option<(usize,usize)>,accesses:u64,completions:u64,scanout_commits:u64}
struct ApicInput {device:crate::virtio_input_mmio::InputMmio,backend:InputSource,notify:bool,next_poll:std::time::Instant,accesses:u64,completions:u64}
type RamGate=std::sync::Arc<std::sync::RwLock<()>>;
struct ApicState {software_tsc:bool,tsc_adjust:Vec<crate::tsc::Adjust>,dma_failure:Option<crate::kernel::DmaFailure>,started_aps:Vec<bool>,ram_gate:RamGate,dma_rendezvous:u64,disk:Option<ApicDisk>,gpu:Option<ApicGpu>,input:Option<ApicInput>,os:bool,stop:bool,timer_window_active:bool,startup_routes:Vec<Option<std::sync::mpsc::Sender<StartupEvent>>>,injections:u64,timer_injections:u64,io_accesses:u64,platform:crate::platform::EarlyPlatform,pit:crate::platform::PitRouter,epoch:std::time::Instant,cpus:Vec<crate::lapic::LocalApic>,io:crate::ioapic::IoApic}
impl std::ops::Deref for ApicState {type Target=[crate::lapic::LocalApic];fn deref(&self)->&Self::Target {&self.cpus}}
impl std::ops::DerefMut for ApicState {fn deref_mut(&mut self)->&mut Self::Target {&mut self.cpus}}
type ApicFabric=std::sync::Arc<std::sync::Mutex<ApicState>>;
#[derive(Clone,Copy)]
enum StartupEvent {Init,Sipi(u8)}
// Do not carry a pending notification across AP INIT or an error exit.
struct ApicWindow {partition:*mut c_void,index:u32,armed:u64,supported:bool}
impl Drop for ApicWindow {fn drop(&mut self) {if self.armed!=0 {
    let name=0x80000004u32;let value=Register::scalar(0);
    let hr=unsafe {WHvSetVirtualProcessorRegisters(self.partition,self.index,&name,1,&value)};
    if hr<0 {eprintln!("NATIVE_INTERRUPT_WINDOW_CLEANUP_FAILURE cpu={} hr=0x{:08x}",self.index,hr as u32);}
}}}
// Dropped inside the thread scope before scope's implicit joins on every exit.
struct StopApic(ApicFabric);
impl Drop for StopApic {fn drop(&mut self) {
    let mut state=self.0.lock().unwrap_or_else(std::sync::PoisonError::into_inner);state.stop=true;
}}
struct ApicContext {ram_gate:RamGate,timer_clock:std::time::Instant,partition:*mut c_void,index:u32,ram:*mut u8,bytes:usize,icr_high:u32,power_msr:crate::power_msr::PowerMsrs,lapics:ApicFabric,error:Option<String>}
fn sync_cr8(c:&ApicContext,local:&mut crate::lapic::LocalApic)->Result<(),String> {
    let name=0x20;let mut value=Register::scalar(0);
    unsafe {check(WHvGetVirtualProcessorRegisters(c.partition,c.index,&name,1,&mut value),"APIC read CR8")?;}
    local.set_cr8(u64::from_le_bytes(value.0[..8].try_into().unwrap()))
}
fn apic_callback(context:*mut c_void,f:impl FnOnce(&mut ApicContext)->Result<(),String>)->i32 {
    if context.is_null() {return 0x80004003u32 as i32;}
    let ctx=unsafe {&mut *context.cast::<ApicContext>()};
    if ctx.error.is_some() {return 0x80004005u32 as i32;}
    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(||f(ctx))) {
        Ok(Ok(()))=>0,
        Ok(Err(e))=>{ctx.error=Some(e);0x80004005u32 as i32},
        Err(_)=>{ctx.error=Some("APIC callback panic contained".into());0x80004005u32 as i32},
    }
}
extern "system" fn apic_io(ctx:*mut c_void,_a:*mut c_void)->i32 {apic_callback(ctx,|_|Err("Unexpected APIC port emulation".into()))}
extern "system" fn apic_get(ctx:*mut c_void,names:*const u32,count:u32,values:*mut Register)->i32 {
    apic_callback(ctx,|c| {if names.is_null()||values.is_null()||count==0||count>256 {return Err("Invalid APIC register callback".into());}
        unsafe {check(WHvGetVirtualProcessorRegisters(c.partition,c.index,names,count,values),"APIC get registers")}})
}
extern "system" fn apic_set(ctx:*mut c_void,names:*const u32,count:u32,values:*const Register)->i32 {
    apic_callback(ctx,|c| {if names.is_null()||values.is_null()||count==0||count>256 {return Err("Invalid APIC register callback".into());}
        unsafe {check(WHvSetVirtualProcessorRegisters(c.partition,c.index,names,count,values),"APIC set registers")}})
}
extern "system" fn apic_translate(ctx:*mut c_void,gva:u64,flags:u32,result:*mut u32,gpa:*mut u64)->i32 {
    apic_callback(ctx,|c| {
        if result.is_null()||gpa.is_null() {return Err("Invalid APIC translation callback".into());}
        let _ram=c.ram_gate.read().map_err(|_|"RAM rendezvous poisoned")?;
        let mut translated=Translation{code:0,reserved:0};let mut address=0;
        unsafe {check(WHvTranslateGva(c.partition,c.index,gva,flags,&mut translated,&mut address),"APIC translate")?;*result=translated.code;*gpa=address;}Ok(())
    })
}
extern "system" fn apic_memory(ctx:*mut c_void,access:*mut EmulatorMemory)->i32 {
    apic_callback(ctx,|c| {
        if access.is_null() {return Err("Invalid APIC memory callback".into());}
        let a=unsafe {&mut *access};let n=usize::from(a.size);
        if n==0||n>8||a.direction>1 {return Err("Invalid APIC memory shape".into());}
        let end=a.gpa.checked_add(n as u64).ok_or("APIC memory overflow")?;
        if end<=c.bytes as u64 {
            // Instruction-fetch bytes only. No host RAM mutation while an AP runs.
            if a.direction!=0 {return Err("Concurrent APIC emulator RAM write refused".into());}
            let _ram=c.ram_gate.read().map_err(|_|"RAM rendezvous poisoned")?;
            unsafe {std::ptr::copy_nonoverlapping(c.ram.add(a.gpa as usize),a.data.as_mut_ptr(),n);}return Ok(());
        }
        if (MMIO_BASE..MMIO_BASE+4096).contains(&a.gpa) {
            if ![1,2,4].contains(&a.size)||end>MMIO_BASE+4096 {return Err("Invalid APIC-profile block MMIO shape".into());}
            let mut state=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
            let disk=state.disk.as_mut().ok_or("Unconfigured APIC block device")?;
            let offset=a.gpa-MMIO_BASE;
            if a.direction==0 {a.data[..n].copy_from_slice(&disk.device.read(offset,a.size)?.to_le_bytes()[..n]);}
            else {
                let config=(0x100..0x200).contains(&offset)&&end<=MMIO_BASE+0x200;
                let readonly=[0,4,8,0xc,0x10,0x34,0x60,0xfc].contains(&offset)&&a.size==4&&offset%4==0;
                if !config&&!readonly {disk.device.write(offset,a.size,u32::from_le_bytes(a.data[..4].try_into().unwrap()))?;}
            }
            disk.accesses+=1;let irq=disk.device.irq_asserted();
            // Preserve ACK deassertion before another CPU can complete more work.
            // Sampling only at the next run-loop tick can lose an edge on ISA GSI5.
            state.io.set_line(5,irq)?;return Ok(());
        }
        if (MMIO_GPU_BASE..MMIO_GPU_BASE+4096).contains(&a.gpa) {
            if a.size!=4||end>MMIO_GPU_BASE+4096 {return Err("Invalid APIC GPU MMIO shape".into());}
            let mut state=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
            let gpu=state.gpu.as_mut().ok_or("Unconfigured APIC GPU")?;let offset=a.gpa-MMIO_GPU_BASE;
            if a.direction==0 {a.data[..4].copy_from_slice(&gpu.device.read(offset,a.size)?.to_le_bytes());}
            else {
                let readonly=[0,4,8,0xc,0x10,0x34,0x60,0xfc].contains(&offset)&&offset%4==0;
                if !readonly {
                    let value=u32::from_le_bytes(a.data[..4].try_into().unwrap());
                    if offset==0x70&&value==0 {
                        // A reset invalidates any previously published frame.
                        let mut snapshot=gpu.shared.as_ref().map(|s|s.lock().map_err(|_|"GPU snapshot lock poisoned")).transpose()?;
                        gpu.device.write(offset,a.size,value)?;
                        if let Some(frame)=snapshot.as_mut() {**frame=None;}
                    } else {gpu.device.write(offset,a.size,value)?;}
                }
            }
            gpu.accesses+=1;let irq=gpu.device.irq_asserted();state.io.set_line(7,irq)?;return Ok(());
        }
        if (MMIO_INPUT_BASE..MMIO_INPUT_BASE+4096).contains(&a.gpa) {
            if ![1,2,4].contains(&a.size)||end>MMIO_INPUT_BASE+4096 {return Err("Invalid APIC input MMIO shape".into());}
            let mut state=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
            let input=state.input.as_mut().ok_or("Unconfigured APIC input")?;let offset=a.gpa-MMIO_INPUT_BASE;
            if a.direction==0 {a.data[..n].copy_from_slice(&input.device.read(offset,a.size)?.to_le_bytes()[..n]);}
            else {
                let mut word=[0u8;4];word[..n].copy_from_slice(&a.data[..n]);
                input.device.write(offset,a.size,u32::from_le_bytes(word))?;
                if offset==0x50 {input.notify=true;}
            }
            input.accesses+=1;let irq=input.device.irq_asserted();state.io.set_line(9,irq)?;return Ok(());
        }
        if (0xfec00000..0xfec00020).contains(&a.gpa) {
            if a.size!=4 {return Err("IOAPIC requires 32-bit MMIO".into());}
            let mut state=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
            state.io_accesses+=1;
            let offset=(a.gpa-0xfec00000) as u32;
            if a.direction==0 {a.data[..4].copy_from_slice(&state.io.read(offset)?.to_le_bytes());}
            else {state.io.write(offset,u32::from_le_bytes(a.data[..4].try_into().unwrap()))?;}
            return Ok(());
        }
        if !(0xfee00000..0xfee01000).contains(&a.gpa)||a.size!=4||a.gpa%16!=0 {return Err(format!("Unsupported APIC MMIO address/width: cpu={} gpa=0x{:x} size={} direction={}",c.index,a.gpa,a.size,a.direction));}
        let now=std::time::Instant::now();
        c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?[c.index as usize].advance_ns(now.duration_since(c.timer_clock).as_nanos().min(u128::from(u64::MAX)) as u64)?;
        c.timer_clock=now;
        let offset=(a.gpa-0xfee00000) as u32;
        if offset==0x310 {
            if a.direction==0 {a.data[..4].copy_from_slice(&c.icr_high.to_le_bytes());}
            else {c.icr_high=u32::from_le_bytes(a.data[..4].try_into().unwrap());}
            return Ok(());
        }
        if offset==0x80 {let mut state=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;sync_cr8(c,&mut state[c.index as usize])?;}
        if offset==0x380&&a.direction!=0 {
            let value=u32::from_le_bytes(a.data[..4].try_into().unwrap());
            crate::clock_trace::record_sample(c.index,crate::clock_trace::Kind::Tmict,read_guest_tsc(c.partition,c.index).ok(),value);
        }
        if a.direction==0 {
            let value=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?[c.index as usize].read(offset)?;
            a.data[..4].copy_from_slice(&value.to_le_bytes());
        } else {
            let value=u32::from_le_bytes(a.data[..4].try_into().unwrap());
            if offset==0x300 {
                if value&!0x000ccfff!=0 {return Err("APIC ICR shorthand/reserved bits not supported".into());}
                let kind=(value>>8)&7;
                if kind==0 {
                    let shorthand=(value>>18)&3;
                    if value&(1<<15)!=0 {return Err("Fixed IPI requires edge-triggered delivery".into());}
                    let mut cpus=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
                    if value&(1<<11)!=0 {crate::lapic::send_fixed_logical(&mut cpus,c.index as usize,(c.icr_high>>24) as u8,shorthand as u8,value as u8)?;}
                    else {crate::lapic::send_fixed(&mut cpus,c.index as usize,(c.icr_high>>24) as u8,shorthand as u8,value as u8)?;}
                    return Ok(());
                }
                if ![5,6].contains(&kind)||value&(1<<11)!=0 {return Err("Unsupported APIC startup delivery mode".into());}
                let event=if kind==5 {StartupEvent::Init} else {StartupEvent::Sipi(value as u8)};
                // Level-triggered INIT deassert is not a second CPU reset.
                if kind==5&&value&(1<<15)!=0&&value&(1<<14)==0 {return Ok(());}
                let shorthand=(value>>18)&3;
                {
                    let mut state=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
                    let targets:Vec<usize>=match shorthand {
                        0=>vec![(c.icr_high>>24) as usize],
                        3=>(0..state.len()).filter(|id|*id!=c.index as usize).collect(),
                        _=>return Err("Self/all startup reset unsupported".into()),
                    };
                    // Validate every destination before sending any event. Initial
                    // INIT is consumed by the target's worker before it reenters WHP.
                    for &target in &targets {
                        state.startup_routes.get(target).and_then(Option::as_ref).ok_or("Startup targets absent/BSP CPU")?;
                    }
                    for target in targets {
                        if kind==6&&state.started_aps.get(target)==Some(&true) {continue;} // duplicate SIPI is ignored architecturally
                        state.startup_routes[target].as_ref().ok_or("Missing startup route")?.send(event).map_err(|_|"OS AP startup worker disconnected")?;
                        state.started_aps[target]=kind==6;
                    }
                }
            } else {
                let mut state=c.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
                if offset==0xb0 {
                    let local=&mut state[c.index as usize];
                    let level=local.service_vector().filter(|v|local.in_service_level(*v));
                    local.eoi();if let Some(vector)=level {state.io.eoi(vector);}
                }
                else {
                    state[c.index as usize].write(offset,value)?;
                    if offset==0x80 {
                        let name=0x20;let cr8=Register::scalar(u64::from((value>>4)&15));
                        unsafe {check(WHvSetVirtualProcessorRegisters(c.partition,c.index,&name,1,&cr8),"APIC TPR to CR8")?;}
                    }
                }

            }
        }Ok(())
    })
}
fn dma_fault_after(failure:crate::kernel::DmaFailure)->bool {matches!(failure,crate::kernel::DmaFailure::ErrorAfter|crate::kernel::DmaFailure::PanicAfter)}
fn inject_dma_fault(failure:crate::kernel::DmaFailure,index:u32,count:u32,started:usize,completed:usize)->Result<(),String> {
    let before=!dma_fault_after(failure);
    eprintln!("NATIVE_DMA_FAILURE_INJECTED kind={failure:?} cpu={index} cpus={count} started_aps={started} exclusive=true before_service={before} completed={completed}");
    match failure {
        crate::kernel::DmaFailure::Error|crate::kernel::DmaFailure::ErrorAfter=>Err("INJECTED_DMA_ERROR".into()),
        crate::kernel::DmaFailure::Panic|crate::kernel::DmaFailure::PanicAfter=>panic!("INJECTED_DMA_PANIC"),
    }
}
type ApicObserver<'a>=Option<&'a mut dyn FnMut(&mut ApicState)->Result<bool,String>>;
/// Reads one little-endian qword at a guest-physical address inside the RAM slice.
fn guest_qword(ram:&[u8],gpa:u64)->Option<u64> {
    let at=usize::try_from(gpa).ok()?;
    let end=at.checked_add(8)?;
    let bytes=ram.get(at..end)?;
    Some(u64::from_le_bytes(bytes.try_into().ok()?))
}

/// Four-level x86-64 page walk (no LA57) from CR3. Returns None when a level is
/// not present or a table lies outside guest RAM. Diagnostic use only.
fn guest_virtual_to_physical(ram:&[u8],cr3:u64,va:u64)->Option<u64> {
    const FRAME:u64=0x000f_ffff_ffff_f000;
    let mut table=cr3&FRAME;
    for shift in [39u32,30,21,12] {
        let entry=guest_qword(ram,table.checked_add(((va>>shift)&0x1ff)*8)?)?;
        if entry&1==0 {return None;}
        if shift==12 {return Some((entry&FRAME)|(va&0xfff));}
        if shift<39&&entry&(1<<7)!=0 {
            let mask=(1u64<<shift)-1;
            return Some((entry&FRAME&!mask)|(va&mask));
        }
        table=entry&FRAME;
    }
    None
}

/// Last WHP exit per vCPU (reason, RIP, RFLAGS), stored at each exit. A running
/// vCPU's registers cannot be read safely, so the deadline report uses these
/// values and labels them as the last exit, not the current state.
const LAST_EXIT_SLOTS:usize=8;
static LAST_EXIT:std::sync::Mutex<[(u64,u64,u64);LAST_EXIT_SLOTS]>=std::sync::Mutex::new([(0,0,0);LAST_EXIT_SLOTS]);

fn record_last_exit(cpu:u32,exit:&ExitContext) {
    // 0x2001 is the host cancelling the vCPU (the timer pump and the budget
    // teardown), not a guest exit. Its RIP and RFLAGS are where the guest was
    // when it was stopped, so recording it hid the exit that led to the stall.
    // Cancels stay in the exit histogram instead.
    if exit.reason()==0x2001 {return;}
    let slot=cpu as usize;
    if slot>=LAST_EXIT_SLOTS {return;}
    let rip=u64::from_le_bytes(exit.0[32..40].try_into().unwrap());
    let flags=u64::from_le_bytes(exit.0[40..48].try_into().unwrap());
    if let Ok(mut last)=LAST_EXIT.lock() {last[slot]=(u64::from(exit.reason()),rip,flags);}
}

/// Per-vCPU exit histogram for the whole process: count and time inside
/// WHvRunVirtualProcessor for each exit reason, plus the first and last exit
/// time. Wall time minus run time is the host-side cost of the exit loop (the
/// timer pump, handlers and locks), which is what decides whether cancel
/// exits are a real cost or benign.
const EXIT_HIST_REASONS:usize=16;
#[derive(Clone,Copy)]
struct ExitHistCpu {
    reasons:[u32;EXIT_HIST_REASONS],
    counts:[u64;EXIT_HIST_REASONS],
    run_ns:[u64;EXIT_HIST_REASONS],
    other:u64,
    first:Option<std::time::Instant>,
    last:Option<std::time::Instant>,
}
static EXIT_HIST:std::sync::Mutex<[ExitHistCpu;LAST_EXIT_SLOTS]>=std::sync::Mutex::new([ExitHistCpu{reasons:[0;EXIT_HIST_REASONS],counts:[0;EXIT_HIST_REASONS],run_ns:[0;EXIT_HIST_REASONS],other:0,first:None,last:None};LAST_EXIT_SLOTS]);

fn record_exit_histogram(cpu:u32,reason:u32,run:std::time::Duration) {
    let slot=cpu as usize;
    if slot>=LAST_EXIT_SLOTS {return;}
    let now=std::time::Instant::now();
    let run_ns=run.as_nanos().min(u128::from(u64::MAX)) as u64;
    if let Ok(mut hist)=EXIT_HIST.lock() {
        let cpu_hist=&mut hist[slot];
        if cpu_hist.first.is_none() {cpu_hist.first=Some(now);}
        cpu_hist.last=Some(now);
        let found=(0..EXIT_HIST_REASONS).find(|&i|cpu_hist.counts[i]>0&&cpu_hist.reasons[i]==reason);
        let free=(0..EXIT_HIST_REASONS).find(|&i|cpu_hist.counts[i]==0);
        match found.or(free) {
            Some(i)=>{
                cpu_hist.reasons[i]=reason;
                cpu_hist.counts[i]+=1;
                cpu_hist.run_ns[i]=cpu_hist.run_ns[i].saturating_add(run_ns);
            },
            None=>cpu_hist.other+=1,
        }
    }
}

/// One EXIT_HISTOGRAM line per vCPU that exited at least once. Printed at the
/// end of every run, success or deadline, next to the CLOCK_TRACE summaries.
fn exit_histogram_lines()->Vec<String> {
    let Ok(hist)=EXIT_HIST.lock() else {return vec!["EXIT_HISTOGRAM unavailable=lock_poisoned".to_string()];};
    let mut out=Vec::new();
    for (cpu,h) in hist.iter().enumerate() {
        let (Some(first),Some(last))=(h.first,h.last) else {continue;};
        let total:u64=h.counts.iter().sum::<u64>()+h.other;
        let wall_ns=last.duration_since(first).as_nanos();
        let in_run:u128=h.run_ns.iter().map(|ns|u128::from(*ns)).sum();
        let mut reasons=Vec::new();
        for (i,count) in h.counts.iter().enumerate() {
            if *count>0 {
                reasons.push(format!("0x{:x}:n={count},run_ms={:.1}",h.reasons[i],h.run_ns[i] as f64/1e6));
            }
        }
        out.push(format!("EXIT_HISTOGRAM cpu={cpu} exits={total} other={} wall_ms={:.1} in_run_ms={:.1} outside_run_ms={:.1} reasons={}",
            h.other,wall_ns as f64/1e6,in_run as f64/1e6,wall_ns.saturating_sub(in_run) as f64/1e6,reasons.join(" ")));
    }
    out
}

/// Reason of the last exit for `cpu`; 0 when the vCPU has no slot.
fn last_exit_reason(cpu:u32)->u64 {
    let slot=cpu as usize;
    if slot>=LAST_EXIT_SLOTS {return 0;}
    LAST_EXIT.lock().map(|last|last[slot].0).unwrap_or(0)
}

fn last_exit_line(cpu:u32)->String {
    let slot=cpu as usize;
    if slot>=LAST_EXIT_SLOTS {return format!("VCPU_LAST_EXIT cpu={cpu} unavailable");}
    match LAST_EXIT.lock() {
        Ok(last)=>{let (reason,rip,flags)=last[slot];format!("VCPU_LAST_EXIT cpu={cpu} reason=0x{reason:x} rip=0x{rip:x} rflags=0x{flags:x}")},
        Err(_)=>format!("VCPU_LAST_EXIT cpu={cpu} unavailable=lock_poisoned"),
    }
}

/// Prints 64 qwords at RSP (one line each) for the deadline report. The DMA gate
/// is only tried, never waited on, so a stalled writer cannot hang the report.
fn dump_guest_stack(cpu:u32,rsp:u64,cr3:u64,ram:*const u8,bytes:usize,gate:&RamGate) {
    let guard=match gate.try_read() {
        Ok(guard)=>guard,
        Err(_)=>{eprintln!("LAPIC_STACK cpu={cpu} skipped=ram_gate_busy");return;},
    };
    let ram=unsafe {std::slice::from_raw_parts(ram,bytes)};
    // Each word is translated on its own page, so one unmapped page cannot hide
    // the words after it. A run of translated words ending at a page boundary is
    // the stack top, not a walk failure: the summary states where the run ends.
    let mut translated=0u32;let mut first_gap=None;
    for slot in 0..64u64 {
        let va=rsp.wrapping_add(slot*8);
        match guest_virtual_to_physical(ram,cr3,va).and_then(|gpa|guest_qword(ram,gpa)) {
            Some(value)=>{translated+=1;eprintln!("LAPIC_STACK cpu={cpu} slot={slot} rsp=0x{rsp:x} value=0x{value:x}");},
            None=>{if first_gap.is_none(){first_gap=Some((slot,va));}eprintln!("LAPIC_STACK cpu={cpu} slot={slot} rsp=0x{rsp:x} untranslated");},
        }
    }
    match first_gap {
        Some((slot,va))=>eprintln!("LAPIC_STACK_SUMMARY cpu={cpu} translated={translated}/64 first_gap_slot={slot} first_gap_va=0x{va:x} rsp=0x{rsp:x}"),
        None=>eprintln!("LAPIC_STACK_SUMMARY cpu={cpu} translated=64/64 rsp=0x{rsp:x}"),
    }
    drop(guard);
}

/// Interrupt deliveries per vector across all vCPUs (top four), each vCPU's
/// initial-count re-arms, and the smallest non-zero initial count written.
fn apic_vector_summary(cpus:&[crate::lapic::LocalApic])->String {
    let mut totals=[0u64;256];
    for cpu in cpus {for (vector,count) in cpu.vector_injection_counts().iter().enumerate() {totals[vector]+=*count;}}
    let mut ranked:Vec<(u64,usize)>=totals.iter().enumerate().filter(|(_,count)|**count>0).map(|(vector,count)|(*count,vector)).collect();
    ranked.sort_by_key(|&(count,vector)|std::cmp::Reverse((count,vector)));
    let top:Vec<String>=ranked.iter().take(4).map(|(count,vector)|format!("0x{vector:x}:{count}")).collect();
    let rearms:Vec<String>=cpus.iter().map(|cpu|cpu.tmict_write_count().to_string()).collect();
    let minimums:Vec<String>=cpus.iter().map(|cpu|cpu.tmict_min_written().to_string()).collect();
    format!("vectors_top={} tmict_writes={} tmict_min={}",top.join(","),rearms.join(","),minimums.join(","))
}

fn run_index(handle:usize,index:u32,memory:(usize,usize),lapics:ApicFabric,mut observe:ApicObserver<'_>,reset:Option<&std::sync::mpsc::Receiver<StartupEvent>>,android:bool)->Result<(u32,u64),String> {
    let (ram,bytes)=memory;
    let callbacks=Box::new(EmulatorCallbacks{size:std::mem::size_of::<EmulatorCallbacks>() as u32,reserved:0,io:apic_io,memory:apic_memory,get:apic_get,set:apic_set,translate:apic_translate});
    let mut emulator=std::ptr::null_mut();
    unsafe {check(WHvEmulatorCreateEmulator(&*callbacks,&mut emulator),"APIC create emulator")?;}
    if emulator.is_null() {return Err("APIC emulator returned null handle".into());}
    let emulator=Emulator{handle:emulator,_callbacks:callbacks};
    let ram_gate=lapics.lock().map_err(|_|"LAPIC lock poisoned")?.ram_gate.clone();
    let mut ctx=ApicContext{ram_gate,timer_clock:std::time::Instant::now(),partition:handle as *mut c_void,index,ram:ram as *mut u8,bytes,icr_high:0,power_msr:crate::power_msr::PowerMsrs::default(),lapics,error:None};
    let os=ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?.os;
    let count=ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?.len() as u32;
    let deadline=std::time::Instant::now()+std::time::Duration::from_secs(crate::timing::apic_run_deadline_seconds(os,android));
    let mut halted=false;let mut halt_waits=0;let mut last_exit_kind=5usize;let mut last_io_port=None;let mut timer_samples=0u32;let mut block_window_samples=0u32;let mut window=ApicWindow{partition:ctx.partition,index,armed:0,supported:true};
    // A guest that raises interrupts at a high rate can burn half a million
    // exits long before its wall-clock budget expires, which ended an Android
    // run at 430 s of a 900 s allowance. The exit count is therefore a guard
    // against an emulator loop, not a boot budget: the deadline above decides
    // when a run ends, and this only catches a storm that produces no time.
    for _ in 0..50_000_000 {
        if let Some(rx)=reset {
            match rx.try_recv() {
                Ok(StartupEvent::Init)=>return Ok((0x3000,halt_waits)),
                Ok(StartupEvent::Sipi(_))=>continue, // redundant SIPI while running
                Err(std::sync::mpsc::TryRecvError::Empty)=>{},
                Err(_)=>return Err("AP startup channel disconnected while running".into()),
            }
        }
        if std::time::Instant::now()>=deadline {
            // RIP, RFLAGS, RSP and CR3 of the stalled vCPU. The stack words are
            // printed before the error so the symbolizer can name the callers.
            let names=[0x10,0x11,4,0x1e];let mut state=[Register::scalar(0);4];
            unsafe {WHvGetVirtualProcessorRegisters(ctx.partition,index,names.as_ptr(),4,state.as_mut_ptr());}
            let rip=u64::from_le_bytes(state[0].0[..8].try_into().unwrap());
            let flags=u64::from_le_bytes(state[1].0[..8].try_into().unwrap());
            let rsp=u64::from_le_bytes(state[2].0[..8].try_into().unwrap());
            let cr3=u64::from_le_bytes(state[3].0[..8].try_into().unwrap());
            for cpu in 0..count {eprintln!("{}",last_exit_line(cpu));}
            dump_guest_stack(index,rsp,cr3,ram as *const u8,bytes,&ctx.ram_gate);
            return Err(format!("LAPIC CPU{index} run deadline exceeded; RIP=0x{rip:x} flags=0x{flags:x} RSP=0x{rsp:x} CR3=0x{cr3:x} last_exit_reason=0x{:x}",last_exit_reason(index)));
        }
        {
        let mut fabric=ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
        sync_cr8(&ctx,&mut fabric[index as usize])?;
        {
            if fabric.stop {return Ok((0,halt_waits));}
            if let Some(observer)=observe.as_mut() {if observer(&mut fabric)? {fabric.stop=true;return Ok((0,halt_waits));}}
            // Fault-only scheduling: exercise BSP failure before service and AP
            // failure after service. Other CPUs leave pending work for that VP.
            let fault_turn=fabric.dma_failure.is_none_or(|failure|index==if dma_fault_after(failure) {count-1} else {0});
            if fault_turn&&fabric.disk.as_ref().is_some_and(|disk|disk.device.work_pending()) {
                // Every vCPU holds a shared gate ONLY while inside WHP Run.
                // Scheduling cancellation releases those guards; this exclusive
                // guard prevents reentry and waits for all CPUs to be stopped.
                // Callbacks never hold a gate while acquiring the fabric lock.
                let _exclusive=ctx.ram_gate.write().map_err(|_|"RAM rendezvous poisoned")?;
                let fault=fabric.dma_failure.take();
                let started=fabric.started_aps.iter().filter(|started|**started).count();
                if let Some(failure)=fault.filter(|failure|!dma_fault_after(*failure)) {inject_dma_fault(failure,index,count,started,0)?;}
                let disk=fabric.disk.as_mut().ok_or("Missing pending block device")?;
                let ram=unsafe {std::slice::from_raw_parts_mut(ctx.ram,ctx.bytes)};
                let mut memory=crate::guest_memory::GuestMemory::new(vec![crate::guest_memory::RamRegion{gpa:0,bytes:ram,writable:true}])?;
                let completed=disk.device.service(&mut memory,&mut disk.backend,256)?.len();
                disk.completions+=completed as u64;
                if let Some(failure)=fault {
                    if completed!=0 {inject_dma_fault(failure,index,count,started,completed)?;}
                    fabric.dma_failure=Some(failure); // wait for a nonempty queue service
                }
                fabric.dma_rendezvous+=1;
            }
            let gpu_pending=fabric.gpu.as_ref().is_some_and(|gpu|gpu.device.work_pending());
            let input_pending=if let Some(input)=&fabric.input {
                (input.notify||input.backend.apic_needs_service()?)&&std::time::Instant::now()>=input.next_poll
            } else {false};
            if gpu_pending||input_pending {
                // The exclusive RAM gate waits for every VP to leave WHP Run.
                // No emulator callback writes guest RAM and no stale events are replayed.
                let _exclusive=ctx.ram_gate.write().map_err(|_|"RAM rendezvous poisoned")?;
                let ram=unsafe {std::slice::from_raw_parts_mut(ctx.ram,ctx.bytes)};
                let mut memory=crate::guest_memory::GuestMemory::new(vec![crate::guest_memory::RamRegion{gpa:0,bytes:ram,writable:true}])?;
                if gpu_pending {if let Some(gpu)=&mut fabric.gpu {
                    // Keep pollers out while a queue batch can switch or
                    // disable scanout; publish only the final active state.
                    let mut snapshot=gpu.shared.as_ref().map(|s|s.lock().map_err(|_|"GPU snapshot lock poisoned")).transpose()?;
                    let backend: &mut dyn crate::virtio_gpu::GpuBackend=if let Some(dynamic)=&mut gpu.dynamic {dynamic} else {&mut gpu.backend};
                    gpu.completions+=gpu.device.service(&mut memory,backend,256)?.len() as u64;
                    let frame_changed=gpu.device.take_frame_changed();
                    let scanout_changed=gpu.device.take_scanout_changed();
                    if let (Some(dynamic),Some(published))=(&gpu.dynamic,snapshot.as_mut()) {
                        if frame_changed||scanout_changed {
                            **published=if gpu.device.scanout_enabled() {Some(dynamic.0.surface.clone())} else {None};
                            if frame_changed {gpu.scanout_commits+=1;}
                        }
                    } else if frame_changed {if let Some((address,length))=gpu.surface {
                        // All guest VPs are stopped under the exclusive RAM gate.
                        let output=unsafe {std::slice::from_raw_parts_mut(address as *mut u8,length)};
                        crate::virtio_gpu::copy_standard_scanout(&gpu.backend.surface,output)?;
                        gpu.scanout_commits+=1;
                    }}
                }}
                if input_pending {if let Some(input)=&mut fabric.input {
                    input.notify=false;
                    input.completions+=input.device.service(&mut memory,&mut input.backend,256)?.len() as u64;
                    // A full or empty guest ring must not stall all VPs with
                    // continuous exclusive RAM rendezvous while input waits.
                    input.next_poll=std::time::Instant::now()+std::time::Duration::from_millis(2);
                }}
            }
            let gpu_irq=fabric.gpu.as_ref().is_some_and(|gpu|gpu.device.irq_asserted());
            let input_irq=fabric.input.as_ref().is_some_and(|input|input.device.irq_asserted());
            fabric.io.set_line(7,gpu_irq)?;fabric.io.set_line(9,input_irq)?;
            let ApicState{cpus,io,platform,pit,epoch,disk,..}=&mut *fabric;
            platform.tick(epoch.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64);
            let before:[u64;8]=std::array::from_fn(|cpu|io.target_delivery_count(5,cpu).unwrap_or(0));
            let masks=platform.pic.masks();
            platform.route_ioapic(io,cpus,pit,disk.as_ref().is_some_and(|d|d.device.irq_asserted()))?;io.service(cpus)?;
            if masks==(0xff,0xff) {if let Some(disk)=disk.as_mut() {
                for (cpu,previous) in before.into_iter().enumerate().take(cpus.len()) {
                    let delta=io.target_delivery_count(5,cpu).unwrap_or(0).saturating_sub(previous);
                    if delta!=0 && disk.masked_pic_targets[cpu]==0 {
                        eprintln!("NATIVE_MASKED_PIC_BLOCK_ROUTE cpu={cpu} gsi=5 route=0x{:x} lapic_id={} ldr={} svr=0x{:x} master=ff slave=ff",io.redirection_entry(5).unwrap_or(0),cpus[cpu].read(0x20)?>>24,cpus[cpu].read(0xd0)?>>24,cpus[cpu].read(0xf0)?);
                    }
                    disk.masked_pic_targets[cpu]=disk.masked_pic_targets[cpu].saturating_add(delta);
                }
            }}
        }
        let sample_timer=fabric.timer_window_active&&timer_samples<64;
        let block_vector=if fabric.disk.is_some()&&fabric.platform.pic.masks()==(0xff,0xff) {
            fabric.io.redirection_entry(5).filter(|route|route&(1<<16)==0).map(|route|route as u8)
        } else {None};
        let local=&mut fabric[index as usize];
        let before_coalesced=local.timer_diagnostics().1;
        let before_service=local.timer_service_coalesced();
        // An ISR bit alone is not enough: we set it when WHP accepts an
        // injection, possibly before the guest actually receives it. A clear
        // pending-interruption register proves acceptance only at this stopped
        // VP observation; LocalApic additionally requires uninterrupted ISR
        // and timer state over the whole subsequent timer-advance interval.
        let delivered=if local.timer_in_service() {
            let name=0x80000000;let mut value=Register::scalar(0);
            let hr=unsafe {WHvGetVirtualProcessorRegisters(ctx.partition,index,&name,1,&mut value)};
            hr>=0&&u64::from_le_bytes(value.0[..8].try_into().unwrap())&1==0
        } else {false};
        let now=std::time::Instant::now();
        let elapsed=now.duration_since(ctx.timer_clock).as_nanos().min(u128::from(u64::MAX)) as u64;
        local.advance_ns_with_service_proof(elapsed,delivered)?;ctx.timer_clock=now;
        let coalesced=local.timer_diagnostics().1.saturating_sub(before_coalesced);
        if sample_timer&&coalesced!=0 {
            timer_samples+=1;
            let names=[0x11u32,0x80000001,0x80000000,0x80000002,0x10];let mut values=[Register::scalar(0);5];
            let hr=unsafe {WHvGetVirtualProcessorRegisters(ctx.partition,index,names.as_ptr(),names.len() as u32,values.as_mut_ptr())};
            let scalar=|n:usize|u64::from_le_bytes(values[n].0[..8].try_into().unwrap());
            // State is sampled after the elapsed interval, NEVER treated as
            // continuous IF/shadow state or as an oracle classification.
            eprintln!("NATIVE_TIMER_SAMPLE cpu={index} elapsed_ns={elapsed} coalesced={coalesced} service_proved={} hr=0x{:08x} flags=0x{:x} interrupt_state=0x{:x} pending_interruption=0x{:x} pending_exception=0x{:x} rip=0x{:x} timer_isr={} ppr=0x{:x} lvt=0x{:x} last_exit_kind={last_exit_kind} last_io_port={last_io_port:?}",
                local.timer_service_coalesced().saturating_sub(before_service),hr as u32,scalar(0),scalar(1),scalar(2),scalar(3),scalar(4),local.timer_in_service(),local.read(0xa0)?,local.read(0x320)?);
        }
        let mut want_window=0u64;
        if let Some(vector)=local.pending() {
            let names=[0x11,0x80000001,0x80000000,0x80000002];let mut values=[Register::scalar(0);4];
            unsafe {check(WHvGetVirtualProcessorRegisters(ctx.partition,index,names.as_ptr(),4,values.as_mut_ptr()),"LAPIC interrupt window")?;}
            let scalar=|n:usize|u64::from_le_bytes(values[n].0[..8].try_into().unwrap());
            if block_vector==Some(vector)&&block_window_samples<8 {
                block_window_samples+=1;
                eprintln!("NATIVE_BLOCK_IRQ_WINDOW cpu={index} vector=0x{vector:x} flags=0x{:x} shadow=0x{:x} pending=0x{:x} exception=0x{:x} notification=0x{:x} halted={halted}",scalar(0),scalar(1),scalar(2),scalar(3),window.armed);
            }
            if scalar(0)&0x200!=0&&scalar(1)&1==0&&scalar(2)&1==0&&scalar(3)&1==0 {
                let name=0x80000000;let value=Register::scalar(1|(u64::from(vector)<<16));
                unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,&name,1,&value),"LAPIC fixed interrupt injection")?;}
                let timer=local.read(0x320)? as u8==vector&&local.read(0x380)?!=0;
                local.acknowledge(vector)?;halted=false;fabric.injections+=1;if timer {fabric.timer_injections+=1;crate::clock_trace::record_sample(index,crate::clock_trace::Kind::Timer,read_guest_tsc(ctx.partition,index).ok(),u32::from(vector));}
                if index==0&&vector==fabric.io.redirection_entry(2).unwrap_or(0) as u8 {fabric.pit.injected+=1;}
            } else {
                // Ask WHP to exit immediately when IF / interrupt shadow
                // permits injection, rather than waiting for the 1ms pump.
                // A previously queued exception or interruption has separate
                // semantics and must not generate a notification spin loop.
                if scalar(2)&1==0&&scalar(3)&1==0&&(scalar(0)&0x200==0||scalar(1)&1!=0) {
                    want_window=2|(u64::from(vector>>4)<<2);
                }
                if index==0&&vector==fabric.io.redirection_entry(2).unwrap_or(0) as u8 {
                    if scalar(0)&0x200==0 {fabric.pit.window_if_blocked+=1;if last_exit_kind==0 {fabric.pit.window_if_uart+=1;}fabric.pit.window_if_exits[last_exit_kind]+=1;if last_exit_kind==1 {if let Some(port)=last_io_port {*fabric.pit.window_if_io_ports.entry(port).or_insert(0)+=1;}}} else {fabric.pit.window_other_blocked+=1;}
                }
            }
        }
        if window.supported&&window.armed!=want_window {
            let name=0x80000004u32;let value=Register::scalar(want_window);
            let hr=unsafe {WHvSetVirtualProcessorRegisters(ctx.partition,index,&name,1,&value)};
            if hr<0 {
                if window.armed!=0 {return Err(format!("Cannot clear armed interrupt notification HRESULT=0x{:08x}",hr as u32));}
                eprintln!("NATIVE_INTERRUPT_WINDOW_FALLBACK cpu={index} hr=0x{:08x}",hr as u32);window.supported=false;
            } else {window.armed=want_window;}
        }
        }
        if halted {std::thread::sleep(std::time::Duration::from_millis(1));continue;}
        let mut exit=ExitContext([0;224]);
        let run_started=std::time::Instant::now();
        {
            let _running=ctx.ram_gate.read().map_err(|_|"RAM rendezvous poisoned")?;
            unsafe {check(WHvRunVirtualProcessor(ctx.partition,index,exit.0.as_mut_ptr().cast(),224),"WHP indexed run")?;}
        }
        record_last_exit(index,&exit);
        record_exit_histogram(index,exit.reason(),run_started.elapsed());
        last_io_port=if exit.reason()==2 {crate::io::IoExit::decode(&exit.0).ok().map(|io|io.port)} else {None};
        last_exit_kind=match exit.reason() {
            2 if crate::io::IoExit::decode(&exit.0).is_ok_and(|io|(0x3f8..=0x3ff).contains(&io.port))=>0,
            2=>1,1=>2,0x2001=>3,0x1001=>4,_=>5,
        };
        if index==0 {
            let elapsed=run_started.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64;
            let mut fabric=ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
            fabric.pit.max_run_ns=fabric.pit.max_run_ns.max(elapsed);
            if exit.reason()==0x2001 {fabric.pit.cancel_exits+=1;}
        }
        if handle_cpuid(ctx.partition,index,count,true,&exit)? {continue;}
        if exit.reason()==0x2001 {continue;}
        if exit.reason()==7 {
            let name=0x80000004u32;let value=Register::scalar(0);
            unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,&name,1,&value),"clear interrupt window notification")?;}
            window.armed=0;
            if index==0 {ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?.pit.window_exits+=1;}
            continue;
        }
        if exit.reason()==0x1000 {
            let word=|at|u32::from_le_bytes(exit.0[at..at+4].try_into().unwrap());
            let msr=word(52);let write=word(48)&1!=0;
            let invariant_hwcr=msr==0xc0010015&&!write;
            let msr_value=u64::from(word(56))|(u64::from(word(64))<<32);
            if msr==0x3b||(msr==0x10&&write) {
                if !ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?.software_tsc {
                    return Err(format!("Native TSC backend unexpectedly exited for MSR 0x{msr:x}"));
                }
                let result={
                    let mut fabric=ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
                    let adjust=&mut fabric.tsc_adjust[index as usize];
                    if write {
                        let name=0x2000;let mut old=Register::scalar(0);
                        unsafe {check(WHvGetVirtualProcessorRegisters(ctx.partition,index,&name,1,&mut old),"Read TSC for MSR write")?;}
                        let current=u64::from_le_bytes(old.0[..8].try_into().unwrap());
                        let apply=|new| {let value=Register::scalar(new);unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,&name,1,&value),"Apply guest TSC MSR write")}};
                        if msr==0x3b {adjust.write_adjust(current,msr_value,apply)?;} else {adjust.write_tsc(current,msr_value,apply)?;}
                    }
                    adjust.value()
                };
                if !write {
                    let names=[0,2];let values=[Register::scalar(result&0xffff_ffff),Register::scalar(result>>32)];
                    unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,names.as_ptr(),2,values.as_ptr()),"TSC_ADJUST MSR read")?;}
                }
                let mode=crate::cpu::CpuMode::from_exit(&exit.0)?;
                let rip=u64::from_le_bytes(exit.0[32..40].try_into().unwrap());let name=0x10;
                let value=Register::scalar(mode.next_rip(rip,exit.0[10]&15)?);
                unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,&name,1,&value),"TSC MSR advance")?;}
                continue;
            }
            let fallback=ctx.power_msr.access(msr,if write {Some(msr_value)} else {None});
            if msr!=0x1b&&!invariant_hwcr&&fallback.is_none() {
                // Unsupported RDMSR/WRMSR architecturally faults at the current RIP.
                // Linux rdmsr_safe probes rely on #GP fixups, not invented values.
                let name=0x80000002;let value=Register::scalar(1|(1<<8)|(13<<16));
                unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,&name,1,&value),"Unsupported MSR #GP(0)")?;}
                continue;
            }
            let base=if invariant_hwcr {1<<24} else {0xfee00800u64|if index==0 {0x100} else {0}};
            if write {
                if fallback.is_none()&&msr_value!=base {return Err(format!("APIC base relocation/disable unsupported: 0x{msr_value:x}"));}
            } else {
                let result=fallback.unwrap_or(base);
                let names=[0,2];let values=[Register::scalar(result&0xffff_ffff),Register::scalar(result>>32)];
                unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,names.as_ptr(),2,values.as_ptr()),"APIC MSR read")?;}
            }
            let mode=crate::cpu::CpuMode::from_exit(&exit.0)?;
            let rip=u64::from_le_bytes(exit.0[32..40].try_into().unwrap());let rip=Register::scalar(mode.next_rip(rip,exit.0[10]&15)?);let name=0x10;
            unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,&name,1,&rip),"APIC base MSR advance")?;}
            continue;
        }
        if exit.reason()==2 {
            let io=crate::io::IoExit::decode(&exit.0)?;
            let mode=crate::cpu::CpuMode::from_exit(&exit.0)?;
            let response={
                let mut state=ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
                let now=state.epoch.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64;
                let response=state.platform.access(io,now)?;
                let block_irq=state.disk.as_ref().is_some_and(|d|d.device.irq_asserted());
                let ApicState{platform,io,cpus,pit,..}=&mut *state;
                platform.route_ioapic(io,cpus,pit,block_irq)?;
                response
            };
            let rip=Register::scalar(mode.next_rip(io.rip,io.instruction_len)?);
            if let Some(rax)=response {
                let names=[0,0x10];let values=[Register::scalar(rax),rip];
                unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,names.as_ptr(),2,values.as_ptr()),"APIC platform IN")?;}
            } else {let name=0x10;unsafe {check(WHvSetVirtualProcessorRegisters(ctx.partition,index,&name,1,&rip),"APIC platform OUT")?;}}
            continue;
        }
        if exit.reason()==8 {
            let names=[0x11,0x80000000];let mut state=[Register::scalar(0);2];
            unsafe {check(WHvGetVirtualProcessorRegisters(ctx.partition,index,names.as_ptr(),2,state.as_mut_ptr()),"LAPIC HLT state")?;}
            let flags=u64::from_le_bytes(state[0].0[..8].try_into().unwrap());
            let pending=u64::from_le_bytes(state[1].0[..8].try_into().unwrap());
            if flags&0x200==0 {
                let name=0x10;let mut rip=Register::scalar(0);
                let hr=unsafe {WHvGetVirtualProcessorRegisters(ctx.partition,index,&name,1,&mut rip)};
                let stopped=ctx.lapics.lock().map_err(|_|"LAPIC lock poisoned")?.stop;
                eprintln!("NATIVE_APIC_CLI_HLT cpu={index} rip_hr=0x{:08x} rip=0x{:x} flags=0x{flags:x} stop={stopped}",hr as u32,u64::from_le_bytes(rip.0[..8].try_into().unwrap()));
                // Record the stop state at the exit, not later in the worker:
                // a later stop must not reclassify an earlier unexpected halt.
                return Ok((if stopped {9} else {8},halt_waits));
            }
            // HLT already advanced RIP. A scheduling cancel is not a wake IRQ.
            // If WHP already has a queued event, resume it instead of sleeping.
            if pending&1==0 {halted=true;halt_waits+=1;}
            continue;
        }
        if exit.reason()!=1 {return Ok((exit.reason(),halt_waits));}
        let mut access=MemoryExit([0;40]);access.0.copy_from_slice(&exit.0[48..88]);let mut status=0;
        let hr=unsafe {WHvEmulatorTryMmioEmulation(emulator.handle,(&mut ctx as *mut ApicContext).cast(),exit.0[8..].as_ptr(),access.0.as_ptr(),&mut status)};
        if let Some(e)=ctx.error.take() {return Err(format!("{e}; RIP=0x{:x}",u64::from_le_bytes(exit.0[32..40].try_into().unwrap())));}check(hr,"APIC emulate")?;
        if status!=1 {return Err(format!("APIC instruction not emulated: {status:x}"));}
    }Err("APIC exit budget exceeded".into())
}
pub fn smp_smoke()->Result<(),String> {
    priority_cycle()?;
    tsc_control_probe()?;
    tsc_rate_probe()?;
    interrupt_window_probe()?;
    cpuid_clock_probe()?;
    hypervisor_leaf_probe()?;
    ap_halt_observation_fixture(false)?;
    ap_halt_observation_fixture(true)?;
    let mut halt_waits=0;for _ in 0..16 {halt_waits+=smp_cycle()?;}
    if halt_waits==0 {return Err("No actual LAPIC halt/wake exercised in startup batch".into());}Ok(())
}
// Capability evidence only: do not enable TSC_ADJUST emulation until both
// writes to IA32_TSC and accesses to IA32_TSC_ADJUST are interceptable and
// the virtual offset is demonstrably applied to guest RDTSC.
fn tsc_control_probe()->Result<(),String> {
    use crate::cpu;
    match create_machine_with_msr_probe(1,true,1) {
        Err(e)=>eprintln!("NATIVE_TSC_CONTROL_PROBE action_list=unavailable detail={e}"),
        Ok(partition)=>{
            let memory=allocate(&partition,cpu::RAM_BYTES)?;
            unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"TSC probe create VP")?;}
            let _vp=Processor(&partition,0);
            let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
            let code=[0xb9,0x3b,0,0,0,0x31,0xc0,0x31,0xd2,0x0f,0x30,0x0f,0x32,
                      0xb9,0x10,0,0,0,0x0f,0x30,0xf4];
            f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
            unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
            configure_fixture(&partition,&f)?;
            for (expected,write) in [(0x3bu32,true),(0x3b,false),(0x10,true)] {
                let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
                let msr=u32::from_le_bytes(exit.0[52..56].try_into().unwrap());
                let is_write=u32::from_le_bytes(exit.0[48..52].try_into().unwrap())&1!=0;
                if expired||exit.reason()!=0x1000||msr!=expected||is_write!=write {return Err(format!("TSC MSR action-list accepted but trap mismatch: reason={:x} msr={msr:x} write={is_write} timeout={expired}",exit.reason()));}
                let rip=u64::from_le_bytes(exit.0[32..40].try_into().unwrap());
                let mode=crate::cpu::CpuMode::from_exit(&exit.0)?;
                set_registers(&partition,&[0x10],&[Register::scalar(mode.next_rip(rip,exit.0[10]&15)?)])?;
            }
            let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
            if expired||exit.reason()!=8 {return Err("TSC MSR trap fixture did not reach HLT".into());}
            eprintln!("NATIVE_TSC_CONTROL_PROBE action_list=accepted adjust_read_write_exit=true tsc_write_exit=true");
        }
    }
    match create_machine_with_msr_probe(1,true,2) {
        Err(e)=>eprintln!("NATIVE_TSC_CONTROL_PROBE tsc_write_bitmap=unavailable detail={e}"),
        Ok(partition)=>{
            let memory=allocate(&partition,cpu::RAM_BYTES)?;
            unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"TSC bitmap probe create VP")?;}
            let _vp=Processor(&partition,0);
            let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
            let code=[0xb9,0x10,0,0,0,0x31,0xc0,0x31,0xd2,0x0f,0x30,0xf4];
            f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
            unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
            configure_fixture(&partition,&f)?;
            let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
            let msr=u32::from_le_bytes(exit.0[52..56].try_into().unwrap());
            let write=u32::from_le_bytes(exit.0[48..52].try_into().unwrap())&1!=0;
            if expired||exit.reason()!=0x1000||msr!=0x10||!write {return Err(format!("TSC bitmap accepted but failed to trap TSC write: reason={:x} msr={msr:x} timeout={expired}",exit.reason()));}
            eprintln!("NATIVE_TSC_CONTROL_PROBE tsc_write_bitmap=accepted guest_exit=true");
        }
    }
    match create_machine_with_msr_probe(1,true,2) {
        Err(e)=>eprintln!("NATIVE_TSC_CONTROL_PROBE adjust_bitmap=unavailable detail={e}"),
        Ok(partition)=>{
            let memory=allocate(&partition,cpu::RAM_BYTES)?;
            unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"TSC adjust bitmap probe create VP")?;}
            let _vp=Processor(&partition,0);
            let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
            let code=[0xb9,0x3b,0,0,0,0x31,0xc0,0x31,0xd2,0x0f,0x30,0x0f,0x32,0xf4];
            f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
            unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
            configure_fixture(&partition,&f)?;
            let mut trapped=0;
            for write in [true,false] {
                let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
                let msr=u32::from_le_bytes(exit.0[52..56].try_into().unwrap());
                let is_write=u32::from_le_bytes(exit.0[48..52].try_into().unwrap())&1!=0;
                if expired||exit.reason()!=0x1000||msr!=0x3b||is_write!=write {break;}
                trapped+=1;
                let rip=u64::from_le_bytes(exit.0[32..40].try_into().unwrap());
                let mode=crate::cpu::CpuMode::from_exit(&exit.0)?;
                set_registers(&partition,&[0x10],&[Register::scalar(mode.next_rip(rip,exit.0[10]&15)?)])?;
            }
            eprintln!("NATIVE_TSC_CONTROL_PROBE adjust_bitmap=accepted observed_adjust_exits={trapped}");
        }
    }
    for (label,target) in [("virtual_offset",0x2087u32),("tsc",0x2000u32)] {
    let partition=create_machine(1,true)?;
    let memory=allocate(&partition,cpu::RAM_BYTES)?;
    unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"TSC offset probe create VP")?;}
    let _vp=Processor(&partition,0);
    let name=0x2000u32;let mut initial=Register::scalar(0);
    unsafe {check(WHvGetVirtualProcessorRegisters(partition.0,0,&name,1,&mut initial),"TSC offset probe baseline")?;}
    let before=u64::from_le_bytes(initial.0[..8].try_into().unwrap());
    let shift=1u64<<40;let value=Register::scalar(if target==0x2000 {before.wrapping_add(shift)} else {shift});
    let hr=unsafe {WHvSetVirtualProcessorRegisters(partition.0,0,&target,1,&value)};
    if hr<0 {eprintln!("NATIVE_TSC_CONTROL_PROBE target={label} set=unavailable hr=0x{:08x}",hr as u32);continue;}
    let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
    let code=[0x0f,0x31,0xa3,0x00,0x80,0x01,0,0x89,0x15,0x04,0x80,0x01,0,0xfa,0xf4];
    f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    configure_fixture(&partition,&f)?;
    let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
    if expired||exit.reason()!=8 {return Err(format!("TSC offset probe guest failed reason={:x} timeout={expired}",exit.reason()));}
    let observed=unsafe {std::ptr::read_unaligned(memory.address.cast::<u8>().add(cpu::DATA).cast::<u64>())};
    let delta=observed.wrapping_sub(before);
    // The guest runs after the snapshot, and must include the offset plus a
    // bounded elapsed-time contribution. No assumptions about TSC absolute value.
    let margin=partition.1.saturating_mul(10);
    let applied=delta>=shift.saturating_sub(margin)&&delta<=shift.saturating_add(margin);
    eprintln!("NATIVE_TSC_CONTROL_PROBE target={label} set=accepted guest_rdtsc_shift_applied={applied} delta={delta} shift={shift} margin={margin}");
    if !applied {return Err(format!("WHP accepted {label} register but guest RDTSC did not reflect it"));}
    }
    Ok(())
}
// Bracket two guest RDTSC instructions by host monotonic timestamps while
// deliberately pausing the VP between them. The broad bounds include WHP
// entry/exit and scheduler latency; this is a rate observation on one VP,
// not proof of invariant TSC, cross-CPU synchronization or migration safety.
fn tsc_rate_probe()->Result<(),String> {
    use crate::cpu;
    let partition=create_machine(1,true)?;let memory=allocate(&partition,cpu::RAM_BYTES)?;
    unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"TSC rate probe VP")?;}
    let _vp=Processor(&partition,0);
    let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
    let mut code=vec![0x0f,0x31];store_pair(&mut code,0xa100);
    code.extend_from_slice(&[0x66,0xba,0xe9,0,0xee,0x0f,0x31]);store_pair(&mut code,0xa108);
    code.extend_from_slice(&[0xfa,0xf4]);
    f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    configure_fixture(&partition,&f)?;
    let t0=std::time::Instant::now();let (first,expired)=bounded(&partition,5000,||run_once(&partition))?;let t1=std::time::Instant::now();
    if expired||first.reason()!=2 {return Err(format!("TSC rate first probe exit={:x} timeout={expired}",first.reason()));}
    let io=crate::io::IoExit::decode(&first.0)?;
    if io.port!=0xe9||!io.write {return Err("TSC rate probe unexpected I/O".into());}
    let mode=cpu::CpuMode::from_exit(&first.0)?;
    set_registers(&partition,&[0x10],&[Register::scalar(mode.next_rip(io.rip,io.instruction_len)?)])?;
    std::thread::sleep(std::time::Duration::from_millis(250));
    let t2=std::time::Instant::now();let (last,expired)=bounded(&partition,5000,||run_once(&partition))?;let t3=std::time::Instant::now();
    if expired||last.reason()!=8 {return Err(format!("TSC rate second probe exit={:x} timeout={expired}",last.reason()));}
    let read=|at:usize|unsafe {std::ptr::read_unaligned(memory.address.cast::<u8>().add(at).cast::<u64>())};
    let cycles=read(0xa108).wrapping_sub(read(0xa100));
    let low=t2.duration_since(t1).as_nanos();let high=t3.duration_since(t0).as_nanos();
    let min_hz=(u128::from(cycles)*1_000_000_000).checked_div(high).unwrap_or(0);
    let max_hz=(u128::from(cycles)*1_000_000_000).checked_div(low).unwrap_or(0);
    eprintln!("NATIVE_TSC_RATE_PROBE guest_cycles={cycles} host_elapsed_min_ns={low} host_elapsed_max_ns={high} guest_rate_min_hz={min_hz} guest_rate_max_hz={max_hz} whp_reported_hz={}",partition.1);
    Ok(())
}
// Probe WHP's interrupt-window notification with a real guest. The guest
// stops at OUT with IF clear, then executes STI/NOP. This checks the exit
// before considering it as a replacement for periodic interrupt-window polls.
fn interrupt_window_probe()->Result<(),String> {
    use crate::cpu;
    let partition=create_machine(1,true)?;let memory=allocate(&partition,cpu::RAM_BYTES)?;
    unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"interrupt window probe VP")?;}
    let _vp=Processor(&partition,0);let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
    let code=[0xfa,0x66,0xba,0xe9,0,0xee,0xfb,0x90,0xfa,0xf4];
    f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    configure_fixture(&partition,&f)?;
    let (first,expired)=bounded(&partition,5000,||run_once(&partition))?;
    if expired||first.reason()!=2 {return Err(format!("interrupt window setup exit={:x} timeout={expired}",first.reason()));}
    let io=crate::io::IoExit::decode(&first.0)?;
    if io.port!=0xe9||!io.write {return Err("interrupt window probe unexpected I/O".into());}
    let mode=cpu::CpuMode::from_exit(&first.0)?;
    set_registers(&partition,&[0x10],&[Register::scalar(mode.next_rip(io.rip,io.instruction_len)?)])?;
    let name=0x80000004u32;let value=Register::scalar(2|(3<<2));
    let hr=unsafe {WHvSetVirtualProcessorRegisters(partition.0,0,&name,1,&value)};
    if hr<0 {eprintln!("NATIVE_INTERRUPT_WINDOW_PROBE available=false set_hr=0x{:08x}",hr as u32);return Ok(());}
    let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
    let mut flags=Register::scalar(0);let flag_name=0x11u32;
    unsafe {check(WHvGetVirtualProcessorRegisters(partition.0,0,&flag_name,1,&mut flags),"interrupt window probe flags")?;}
    let flags=u64::from_le_bytes(flags.0[..8].try_into().unwrap());
    let available=!expired&&exit.reason()==7&&flags&0x200!=0;
    eprintln!("NATIVE_INTERRUPT_WINDOW_PROBE available={available} exit=0x{:x} timeout={expired} flags=0x{flags:x}",exit.reason());
    Ok(())
}
// Observe the actual default guest-visible timing and hypervisor CPUID leaves.
// Recording a bit is not evidence that WHP honors it across scheduling/migration.
fn cpuid_clock_probe()->Result<(),String> {
    use crate::cpu;
    let partition=create_machine(1,true)?;let memory=allocate(&partition,cpu::RAM_BYTES)?;
    unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"CPUID clock probe VP")?;}
    let _vp=Processor(&partition,0);let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
    let leaves=[1u32,0x15,0x40000000,0x40000010,0x80000007];let mut code=Vec::new();
    for (i,leaf) in leaves.iter().enumerate() {
        code.push(0xb8);code.extend_from_slice(&leaf.to_le_bytes());code.extend_from_slice(&[0x31,0xc9,0x0f,0xa2]);
        let base=0xa200u32+i as u32*16;
        code.push(0xa3);code.extend_from_slice(&base.to_le_bytes());
        for (opcode,offset) in [(0x1d,4),(0x0d,8),(0x15,12)] {code.extend_from_slice(&[0x89,opcode]);code.extend_from_slice(&(base+offset).to_le_bytes());}
    }
    code.extend_from_slice(&[0xfa,0xf4]);f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    configure_fixture(&partition,&f)?;
    let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
    if expired||exit.reason()!=8 {return Err(format!("CPUID clock probe exit={:x} timeout={expired}",exit.reason()));}
    let mut results=Vec::new();let mut observed=Vec::new();
    for (i,leaf) in leaves.iter().enumerate() {
        let address=0xa200+i*16;let read=|offset|unsafe {std::ptr::read_unaligned(memory.address.cast::<u8>().add(address+offset).cast::<u32>())};
        let d=[read(0),read(4),read(8),read(12)];observed.push(d);
        results.push(format!("{leaf:08x}:{:08x},{:08x},{:08x},{:08x}",d[0],d[1],d[2],d[3]));
    }
    eprintln!("NATIVE_CPUID_PROBE whp_hz={} leaves={}",partition.1,results.join(";"));
    let expected=crate::tsc::hypervisor_frequency_leaves(partition.1)?;let a=&expected[0];let b=&expected[16];
    if observed[0][2]&(1<<31)==0||observed[2]!=[a.eax,a.ebx,a.ecx,a.edx]||observed[3]!=[b.eax,b.ebx,b.ecx,b.edx] {
        return Err("WHP guest-visible hypervisor timing CPUID mismatch".into());
    }
    Ok(())
}
// Disposable partition only: find out whether WHP actually allows and
// returns the candidate vendor-neutral frequency-leaf layout.
fn hypervisor_leaf_probe()->Result<(),String> {
    use crate::cpu;
    let partition=match create_machine_with_msr_probe(1,true,3) {
        Ok(p)=>p,Err(error)=>{eprintln!("NATIVE_HV_LEAF_PROBE available=false setup={error}");return Ok(());}
    };
    let memory=allocate(&partition,cpu::RAM_BYTES)?;
    unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"hypervisor leaf probe VP")?;}
    let _vp=Processor(&partition,0);let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;let mut code=Vec::new();
    for (i,leaf) in [0x40000000u32,0x40000010].iter().enumerate() {
        code.push(0xb8);code.extend_from_slice(&leaf.to_le_bytes());code.extend_from_slice(&[0x31,0xc9,0x0f,0xa2]);
        let base=0xa200u32+i as u32*16;code.push(0xa3);code.extend_from_slice(&base.to_le_bytes());
        for (opcode,offset) in [(0x1d,4),(0x0d,8),(0x15,12)] {code.extend_from_slice(&[0x89,opcode]);code.extend_from_slice(&(base+offset).to_le_bytes());}
    }
    code.extend_from_slice(&[0xfa,0xf4]);f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    configure_fixture(&partition,&f)?;
    let (exit,expired)=bounded(&partition,5000,||run_once(&partition))?;
    if expired||exit.reason()!=8 {return Err(format!("hypervisor leaf probe exit={:x} timeout={expired}",exit.reason()));}
    let read=|offset:usize|unsafe {std::ptr::read_unaligned(memory.address.cast::<u8>().add(0xa200+offset).cast::<u32>())};
    let expected=crate::tsc::hypervisor_frequency_leaves(partition.1)?;
    let actual=[read(0),read(4),read(8),read(12),read(16),read(20),read(24),read(28)];
    let a=&expected[0];let b=&expected[16];let matches=actual==[a.eax,a.ebx,a.ecx,a.edx,b.eax,b.ebx,b.ecx,b.edx];
    eprintln!("NATIVE_HV_LEAF_PROBE available={matches} whp_hz={} cpuid={actual:08x?}",partition.1);
    Ok(())
}
// A real AP runs a RAM-only loop inside WHvRun. The host observes the ready
// store, optionally records VM stop, then releases the guest to CLI;HLT. No
// timer pump can cancel the VP between the host's stop and its HLT exit.
fn ap_halt_observation_fixture(stop_before_halt:bool)->Result<(),String> {
    use crate::cpu;
    use std::sync::atomic::{AtomicU32,Ordering};
    let partition=create_machine(2,true)?;
    let memory=allocate(&partition,cpu::RAM_BYTES)?;
    let mut processors=Vec::new();
    for index in 0..2 {
        unsafe {check(WHvCreateVirtualProcessor(partition.0,index,0),"HLT fixture create VP")?;}
        processors.push(Processor(&partition,index));
    }
    let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
    let code=[0xc7,0x05,0x00,0x80,0x01,0,1,0,0,0, // ready = 1
              0x83,0x3d,0x04,0x80,0x01,0,0,0x74,0xf7, // wait for release
              0xfa,0xf4];
    f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    let code=Register::flat_segment(8,u32::MAX,f.code_attributes);
    let data=Register::flat_segment(16,u32::MAX,0xc093);
    registers_at(&partition,1,&[0x1c,0x1e,0x1f,0x2001,0x13,0x15,0x12,0x14,0x16,0x17,0x1b,0x1a,0x10,4,0x11,0],&[
        Register::scalar(f.cr0),Register::scalar(f.cr3),Register::scalar(f.cr4),Register::scalar(f.efer),
        code,data,data,data,data,data,Register::table(cpu::GDT as u64,23),Register::table(cpu::IDT as u64,f.idt_limit),
        Register::scalar(cpu::ENTRY as u64),Register::scalar(cpu::STACK),Register::scalar(2),Register::scalar(0)])?;
    let fabric=std::sync::Arc::new(std::sync::Mutex::new(ApicState{software_tsc:partition.4,tsc_adjust:vec![crate::tsc::Adjust::default();partition.2 as usize],dma_failure:None,started_aps:Vec::new(),ram_gate:std::sync::Arc::new(std::sync::RwLock::new(())),dma_rendezvous:0,disk:None,gpu:None,input:None,os:true,stop:false,timer_window_active:false,startup_routes:Vec::new(),injections:0,timer_injections:0,io_accesses:0,platform:crate::platform::EarlyPlatform::default(),pit:crate::platform::PitRouter::default(),epoch:std::time::Instant::now(),cpus:vec![crate::lapic::LocalApic::new(0),crate::lapic::LocalApic::new(1)],io:crate::ioapic::IoApic::new()}));
    let handle=partition.0 as usize;let ram=memory.address as usize;let bytes=memory.bytes;
    let ((result,ready),expired)=bounded(&partition,5000,||std::thread::scope(|scope| {
        let state=fabric.clone();
        let vp=scope.spawn(move ||run_index(handle,1,(ram,bytes),state,None,None,false));
        let ready=unsafe {&*((ram+cpu::DATA) as *const AtomicU32)};
        let release=unsafe {&*((ram+cpu::DATA+4) as *const AtomicU32)};
        let deadline=std::time::Instant::now()+std::time::Duration::from_secs(3);
        while ready.load(Ordering::SeqCst)==0&&std::time::Instant::now()<deadline {std::thread::yield_now();}
        let seen=ready.load(Ordering::SeqCst)==1;
        if stop_before_halt {fabric.lock().map_err(|_|"HLT fixture lock poisoned")?.stop=true;}
        release.store(1,Ordering::SeqCst);
        let result=vp.join().map_err(|_|"HLT fixture VP panicked")?;
        Ok((result,seen))
    }))?;
    let (reason,_)=result?;
    if expired||!ready||reason!=if stop_before_halt {9} else {8} {return Err(format!("AP HLT fixture failed stop={stop_before_halt} reason={reason} ready={ready} expired={expired}"));}
    let decision=crate::smp_halt::ap_halt(1,reason==9,true);
    if stop_before_halt {if decision!=Ok(true) {return Err("AP stopped HLT misclassified".into());}}
    else if decision.is_ok() {return Err("AP mid-run HLT was concealed".into());}
    eprintln!("NATIVE_AP_HALT_FIXTURE stop_before_halt={stop_before_halt} observed_reason={reason} os_accepts={}",decision.is_ok());
    Ok(())
}
fn smp_cycle()->Result<u64,String> {
    use crate::cpu;
    let partition=create_machine(2,true)?;
    let memory=allocate(&partition,cpu::RAM_BYTES)?;
    let mut processors=Vec::new();
    for index in 0..2 {
        unsafe {check(WHvCreateVirtualProcessor(partition.0,index,0),"WHP create SMP vCPU")?;}
        processors.push(Processor(&partition,index));
    }
    initialize_tsc_baseline(&partition)?;
    let mut f=cpu::fixture(cpu::CpuMode::Protected32)?;
    let tables=crate::firmware::mp_tables(2)?;
    f.ram[crate::firmware::MP_BASE..crate::firmware::MP_BASE+tables.len()].copy_from_slice(&tables);
    // BSP enables its APIC, targets APIC ID1, issues INIT followed by SIPI vector9.
    // The dormant AP receives its architectural CS:IP only after the guest SIPI.
    // Guest reads and parses MP discovery data before executing its CPUID/startup path.
    let mut code=vec![0xbe,0x00,0x00,0x0f,0x00,
        0x81,0x3e,0x5f,0x4d,0x50,0x5f,0x74,13,
        0x83,0xc6,16,0x81,0xfe,0,0,0x10,0,0x75,0xed,0xfa,0xf4,
        0x8b,0x06,0xa3,0x9c,0xa0,0x00,0x00,0x8b,0x7e,0x04,0x89,0xf8,0xa3,0x84,0xa0,0x00,0x00,0x31,0xc0,0xb9,0x10,0x00,0x00,0x00,0x02,0x06,0x46,0xe2,0xfb,0xa3,0x80,0xa0,0x00,0x00,0x89,0xfe,0x8b,0x06,0xa3,0xa0,0xa0,0x00,0x00,0x0f,0xb7,0x4e,0x04,0x31,0xc0,0x02,0x06,0x46,0xe2,0xfb,0xa3,0x88,0xa0,0x00,0x00,0x0f,0xb7,0x4f,0x22,0x8d,0x77,0x2c,0x31,0xd2,0x31,0xdb,0x80,0x3e,0x00,0x75,0x13,0xf6,0x46,0x03,0x01,0x74,0x08,0x42,0x0f,0xb6,0x46,0x01,0x0f,0xab,0xc3,0x83,0xc6,0x14,0xeb,0x10,0x80,0x3e,0x02,0x75,0x08,0x8b,0x46,0x04,0xa3,0x98,0xa0,0x00,0x00,0x83,0xc6,0x08,0xe2,0xd6,0x89,0x15,0x8c,0xa0,0x00,0x00,0x89,0x1d,0x90,0xa0,0x00,0x00,0x8b,0x47,0x24,0xa3,0x94,0xa0,0x00,0x00];
    // Verify the IOAPIC discovered in the MP table is the actual MMIO device.
    code.extend_from_slice(&[0x8b,0x1d,0x98,0xa0,0,0,
        0xc7,3,0,0,0,0,0x8b,0x43,0x10,0xc1,0xe8,24,0xa3,0xa4,0xa0,0,0,
        0xc7,3,1,0,0,0,0x8b,0x43,0x10,0xa3,0xa8,0xa0,0,0,
        0x8b,0x1d,0x94,0xa0,0,0,0x8b,0x43,0x20,0xa3,0xac,0xa0,0,0]);
    code.extend_from_slice(&[0xb8,1,0,0,0,0x31,0xc9,0x0f,0xa2,0x89,0x1d,0x10,0xa0,0,0,
        0xb8,0xb,0,0,0,0xb9,1,0,0,0,0x0f,0xa2,0x89,0x15,0x14,0xa0,0,0,0x89,0x1d,0x18,0xa0,0,0]);
    code.extend_from_slice(&[
        0xc7,0x05,0xf0,0x00,0xe0,0xfe,0xff,0x01,0x00,0x00,
        0xc7,0x05,0x10,0x03,0xe0,0xfe,0x00,0x00,0x00,0x01,
        0xc7,0x05,0x00,0x03,0xe0,0xfe,0x00,0x45,0x00,0x00,
        0xc7,0x05,0x00,0x03,0xe0,0xfe,0x09,0x46,0x00,0x00,
        0x80,0x3d,0x00,0xa0,0x00,0x00,0x5a,0x75,0xf7,0xf4,
    ]);
    code.pop(); // replace final HLT with STI/self-IPI/handler-return verification
    code.extend_from_slice(&[0xfb,0x90,
        0xc7,0x05,0x80,0,0xe0,0xfe,0x40,0,0,0,
        0xc7,0x05,0x00,0x03,0xe0,0xfe,0x40,0x00,0x04,0x00,
        0xa1,0x20,0x02,0xe0,0xfe,0xa3,0x38,0xa0,0,0,
        0xa1,0x20,0x01,0xe0,0xfe,0xa3,0x3c,0xa0,0,0,
        0xc7,0x05,0x80,0,0xe0,0xfe,0,0,0,0,
        0xa1,0x20,0x01,0xe0,0xfe,0xa3,0x34,0xa0,0,0,
        0xfa, // queue another self IPI with IF=0, then open IF without MMIO exits
        0xc7,0x05,0,3,0xe0,0xfe,0x40,0,4,0,
        0xfb,0x90,0x83,0x3d,0x30,0xa0,0,0,2,0x75,0xf7,
        0xc7,0x05,0x10,0x03,0xe0,0xfe,0,0,0,1,
        0xc7,0x05,0x00,0x03,0xe0,0xfe,0x41,0,0,0,
        0x66,0x83,0x3d,0x40,0xa0,0,0,1,0x75,0xf6,
        0xc7,0x05,0x00,0x03,0xe0,0xfe,0x41,8,0,0,
        0x66,0x83,0x3d,0x40,0xa0,0,0,2,0x75,0xf6,
        0xc7,0x05,0x20,3,0xe0,0xfe,0x40,0,0,0,
        0xc7,0x05,0xe0,3,0xe0,0xfe,0xb,0,0,0,
        0xc7,0x05,0x80,3,0xe0,0xfe,0xa0,0x86,1,0,
        0xfa,0x83,0x3d,0x30,0xa0,0,0,3,0x74,4,0xfb,0xf4,0xeb,0xf2,
        0xc7,0x05,0x20,3,0xe0,0xfe,0x40,0,2,0,
        0xc7,0x05,0x80,3,0xe0,0xfe,0x80,0x84,0x1e,0,
        0xfa,0x83,0x3d,0x30,0xa0,0,0,5,0x74,4,0xfb,0xf4,0xeb,0xf2,
        0xc7,0x05,0x80,3,0xe0,0xfe,0,0,0,0,
        0xc7,0x05,0,0,0xc0,0xfe,0x11,0,0,0,
        0xc7,0x05,0x10,0,0xc0,0xfe,0,0,0,0,
        0xc7,0x05,0,0,0xc0,0xfe,0x10,0,0,0,
        0xc7,0x05,0x10,0,0xc0,0xfe,0x42,0x80,0,0,
        0xfa,0x83,0x3d,0x50,0xa0,0,0,2,0x74,4,0xfb,0xf4,0xeb,0xf2]);
    // Route the actual platform PIT IRQ0 through GSI2/vector43, not a host flag.
    let io_write=|code:&mut Vec<u8>,register:u32,value:u32| {
        code.extend_from_slice(&[0xc7,0x05,0,0,0xc0,0xfe]);code.extend_from_slice(&register.to_le_bytes());
        code.extend_from_slice(&[0xc7,0x05,0x10,0,0xc0,0xfe]);code.extend_from_slice(&value.to_le_bytes());
    };
    io_write(&mut code,0x15,0);io_write(&mut code,0x14,0x43);
    code.extend_from_slice(&[0xb0,0x30,0xe6,0x43,0xb0,0x9c,0xe6,0x40,0xb0,0x2e,0xe6,0x40,
        0xfa,0x83,0x3d,0x60,0xa0,0,0,1,0x74,4,0xfb,0xf4,0xeb,0xf2]);
    // COM1 OUT2+THRE IRQ4, device IIR read clears the source before level EOI.
    io_write(&mut code,0x19,0);io_write(&mut code,0x18,0x8044);
    code.extend_from_slice(&[0x66,0xba,0xfc,3,0xb0,8,0xee,
        0x66,0xba,0xf9,3,0xb0,2,0xee,
        0xfa,0x83,0x3d,0x70,0xa0,0,0,1,0x74,4,0xfb,0xf4,0xeb,0xf2,
        0x66,0xba,0xf8,3,0xb0,0x55,0xee,
        0xfa,0x83,0x3d,0x70,0xa0,0,0,2,0x74,4,0xfb,0xf4,0xeb,0xf2,0xfa,0xf4]);
    code.truncate(code.len()-2); // replace final CLI/HLT with runtime reset tests
    for generation in 2..=4u8 {
        code.extend_from_slice(&[0xc7,0x05,0x10,3,0xe0,0xfe,0,0,0,1]);
        // Assert INIT, deassert it (not another reset), SIPI twice.
        for command in [0xc500u32,0x8500,0x4609,0x4609] {
            code.extend_from_slice(&[0xc7,0x05,0,3,0xe0,0xfe]);code.extend_from_slice(&command.to_le_bytes());
        }
        code.extend_from_slice(&[0x83,0x3d,0xc4,0xa0,0,0,generation,0x75,0xf7]);
    }
    code.extend_from_slice(&[0xfa,0xf4]);
    // Unknown MSR read/write must fault, preserve registers, and return via #GP fixup.
    let mut msr_probe=vec![0xb8,0x34,0x12,0,0,0xba,0x78,0x56,0,0,0xb9,0xef,0xbe,0xad,0xde,
        0x0f,0x32,0x0f,0x30,0xa3,0xb8,0xa0,0,0,0x89,0x15,0xbc,0xa0,0,0];
    msr_probe.extend_from_slice(&code);code=msr_probe;
    // Guest exercises real RDMSR/WRMSR exit handling, including high halves.
    // Do not treat this inert virtual interface as host frequency control.
    let mut power_probe=Vec::new();
    for (slot,msr) in [0x198u32,0x199,0x1ad].iter().enumerate() {
        let at=0xa0d0u32+(slot as u32)*16;
        power_probe.push(0xb9);power_probe.extend_from_slice(&msr.to_le_bytes());
        power_probe.extend_from_slice(&[0x0f,0x32,0xa3]);power_probe.extend_from_slice(&at.to_le_bytes());
        power_probe.extend_from_slice(&[0x89,0x15]);power_probe.extend_from_slice(&(at+4).to_le_bytes());
        power_probe.extend_from_slice(&[0xb8,0x78,0x56,0x34,0x12,0xba,0xef,0xcd,0xab,0x90,0x0f,0x30,
            0x31,0xc0,0x31,0xd2,0x0f,0x32,0xa3]);power_probe.extend_from_slice(&(at+8).to_le_bytes());
        power_probe.extend_from_slice(&[0x89,0x15]);power_probe.extend_from_slice(&(at+12).to_le_bytes());
    }
    power_probe.extend_from_slice(&code);code=power_probe;
    // Run through the production MSR handler, not a separate probe path.
    let mut clock_probe=clock_probe_code();clock_probe.extend_from_slice(&code);code=clock_probe;
    f.ram[cpu::IDT+0x68..cpu::IDT+0x70].copy_from_slice(&[0,0xba,8,0,0,0x8e,0,0]);
    let gp_handler=[0xff,0x05,0xb0,0xa0,0,0,0x50,0x8b,0x44,0x24,4,0xa3,0xb4,0xa0,0,0,0x58,
        0x83,0x44,0x24,4,2,0x83,0xc4,4,0xcf];
    f.ram[0xba00..0xba00+gp_handler.len()].copy_from_slice(&gp_handler);
    f.idt_limit=0x227;
    f.ram[cpu::IDT+0x218..cpu::IDT+0x220].copy_from_slice(&[0,0x9c,8,0,0,0x8e,0,0]);
    f.ram[cpu::IDT+0x220..cpu::IDT+0x228].copy_from_slice(&[0,0x9e,8,0,0,0x8e,0,0]);
    let pit_handler=[0xff,0x05,0x60,0xa0,0,0,0xc7,0x05,0xb0,0,0xe0,0xfe,0,0,0,0,0xcf];
    f.ram[0x9c00..0x9c00+pit_handler.len()].copy_from_slice(&pit_handler);
    let uart_handler=[0x50,0x52,0x66,0xba,0xfa,3,0xec,0x0f,0xb6,0xc0,0xa3,0x74,0xa0,0,0,
        0xff,0x05,0x70,0xa0,0,0,0xc7,0x05,0xb0,0,0xe0,0xfe,0,0,0,0,0x5a,0x58,0xcf];
    f.ram[0x9e00..0x9e00+uart_handler.len()].copy_from_slice(&uart_handler);
    f.ram[cpu::IDT+0x210..cpu::IDT+0x218].copy_from_slice(&[0,0x9a,8,0,0,0x8e,0,0]);
    f.ram[cpu::IDT+0x200..cpu::IDT+0x208].copy_from_slice(&[0,0x94,8,0,0,0x8e,0,0]);
    let handler=[0xff,0x05,0x30,0xa0,0,0,
        0x83,0x3d,0x30,0xa0,0,0,5,0x75,10,
        0xc7,0x05,0x20,3,0xe0,0xfe,0x40,0,3,0,
        0xc7,0x05,0xb0,0,0xe0,0xfe,0,0,0,0,0xcf];
    f.ram[0x9400..0x9400+handler.len()].copy_from_slice(&handler);
    let io_handler=[0xff,0x05,0x50,0xa0,0,0,
        0x83,0x3d,0x50,0xa0,0,0,2,0x75,20,
        0xc7,0x05,0,0,0xc0,0xfe,0x10,0,0,0,
        0xc7,0x05,0x10,0,0xc0,0xfe,0x42,0x80,1,0,
        0xc7,0x05,0xb0,0,0xe0,0xfe,0,0,0,0,0xcf];
    f.ram[0x9a00..0x9a00+io_handler.len()].copy_from_slice(&io_handler);
    f.ram[cpu::ENTRY..cpu::ENTRY+code.len()].copy_from_slice(&code);
    // AP startup in real mode: DS=0, address-size override selects 32-bit RAM GPA.
    let ap=[0x31,0xc0,0x8e,0xd8,0x8e,0xd0,0xbc,0,0x70,
        0x66,0xb8,1,0,0,0,0x66,0x31,0xc9,0x0f,0xa2,0x66,0x67,0x89,0x1d,0x20,0xa0,0,0,
        0x66,0xb8,0xb,0,0,0,0x66,0xb9,1,0,0,0,0x0f,0xa2,0x66,0x67,0x89,0x15,0x24,0xa0,0,0,
        0x66,0x67,0x89,0x1d,0x28,0xa0,0,0,
        0x0f,0x01,0x16,0,0x52, // LGDT [5200]
        0x0f,0x20,0xc0,0x66,0x83,0xc8,1,0x0f,0x22,0xc0,
        0x66,0xea,0,0x96,0,0,8,0]; // enter protected32 at 9600

    f.ram[0x9000..0x9000+ap.len()].copy_from_slice(&ap);
    // High LAPIC MMIO must not be accessed through real-mode 64KiB segments.
    // AP loads its GDT, sets PE and far-jumps before enabling interrupts/MMIO.
    f.ram[0x5200..0x5206].copy_from_slice(&[23,0,0,0x50,0,0]);
    f.ram[0x5300..0x5306].copy_from_slice(&[0x0f,2,0,0xb0,0,0]);
    let mut ap_protected=vec![0x66,0xb8,16,0,0x8e,0xd8,0x8e,0xd0,0xbc,0,0x70,0,0,
        0x0f,0x01,0x1d,0,0x53,0,0,
        0xc7,0x05,0xf0,0,0xe0,0xfe,0xff,1,0,0,
        0xc7,0x05,0xd0,0,0xe0,0xfe,0,0,0,1,0xfb,0x90,
        0xc6,0x05,0,0xa0,0,0,0x5a,
        0xfa,0x83,0x3d,0x40,0xa0,0,0,2,0x74,4,0xfb,0xf4,0xeb,0xf2,0xfa,0xf4];
    // After segment/stack/IDT setup, before enabling the reset LAPIC, check
    // defaults and aggregate any stale TPR/SVR bits over every restart.
    let probe=[0xa1,0x30,2,0xe0,0xfe,0x09,0x05,0xc8,0xa0,0,0,
        0xa1,0x30,1,0xe0,0xfe,0x09,0x05,0xc8,0xa0,0,0,
        0xa1,0x80,0,0xe0,0xfe,0x09,0x05,0xc8,0xa0,0,0,
        0xa1,0xf0,0,0xe0,0xfe,0x35,0xff,0,0,0,0x09,0x05,0xc8,0xa0,0,0,
        0xff,0x05,0xc0,0xa0,0,0];
    ap_protected.splice(20..20,probe);
    // Before each INIT generation increments the start count, verify the
    // previous adjustment survives. First startup must read zero; later
    // startups must read 2^40. Rewriting that same value must be a no-op.
    let mut ap_clock=vec![0xb9,0x3b,0,0,0,0x0f,0x32,
        0x83,0x3d,0xc0,0xa0,0,0,0,0x74,6,0x81,0xf2,0,1,0,0,
        0x09,0x05,0x38,0xa1,0,0,0x09,0x15,0x38,0xa1,0,0,
        0x31,0xc0,0xba,0,1,0,0,0x0f,0x30,0x0f,0x31];
    store_pair(&mut ap_clock,0xa140);
    ap_protected.splice(20..20,ap_clock);
    // Dirty the LAPIC before each final halt; INIT must discard this TPR.
    ap_protected.truncate(ap_protected.len()-2);
    ap_protected.extend_from_slice(&[0x83,0x3d,0xc0,0xa0,0,0,4,0x74,28,
        0xc7,0x05,0x80,0,0xe0,0xfe,0xf0,0,0,0,
        0xc7,0x05,0,3,0xe0,0xfe,0x60,0,4,0, // pending masked self-IPI must not survive INIT
        0xff,0x05,0xc4,0xa0,0,0,0xeb,0xfe, // publish dirty state, then active IF=0 spin
        0xff,0x05,0xc4,0xa0,0,0,0xfa,0xf4]); // last generation leaves a clean final halt
    f.ram[0x9600..0x9600+ap_protected.len()].copy_from_slice(&ap_protected);
    f.ram[0xb208..0xb210].copy_from_slice(&[0,0x98,8,0,0,0x8e,0,0]);
    let ap_handler=[0xff,0x05,0x40,0xa0,0,0,
        0xc7,0x05,0xb0,0,0xe0,0xfe,0,0,0,0,0xcf];
    f.ram[0x9800..0x9800+ap_handler.len()].copy_from_slice(&ap_handler);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    configure_fixture(&partition,&f)?;
    registers_at(&partition,1,&[0x1c,0x1e,0x1f,0x2001,0x13,0x15,0x12,0x14,0x10,0x11,0x1a],&[
        Register::scalar(0x60000010),Register::scalar(0),Register::scalar(0),Register::scalar(0),
        Register::segment(0x9b),Register::segment(0x93),Register::segment(0x93),Register::segment(0x93),
        Register::scalar(0),Register::scalar(2),Register::table(0,0x3ff)])?;
    let handle=partition.0 as usize;let ram=memory.address as usize;let bytes=memory.bytes;
    let lapics=std::sync::Arc::new(std::sync::Mutex::new(ApicState{software_tsc:partition.4,tsc_adjust:vec![crate::tsc::Adjust::default();partition.2 as usize],dma_failure:None,started_aps:Vec::new(),ram_gate:std::sync::Arc::new(std::sync::RwLock::new(())),dma_rendezvous:0,disk:None,gpu:None,input:None,os:false,stop:false,timer_window_active:false,startup_routes:Vec::new(),injections:0,timer_injections:0,io_accesses:0,platform:crate::platform::EarlyPlatform::default(),pit:crate::platform::PitRouter::default(),epoch:std::time::Instant::now(),cpus:vec![crate::lapic::LocalApic::new(0),crate::lapic::LocalApic::new(1)],io:crate::ioapic::IoApic::new()}));
    {let mut state=lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
        state.io.write(0,0)?;state.io.write(0x10,u32::from(crate::firmware::IOAPIC_ID)<<24)?;}
    // Test-only device source: hold IOAPIC input 0 high before guest unmasks it.
    // It must retrigger only after guest EOI, and stop when the handler masks it.
    lapics.lock().map_err(|_|"LAPIC lock poisoned")?.io.set_line(0,true)?;
    let ((bsp,ap,ap_halts),expired)=timer_pump(&partition,||bounded(&partition,5000,||std::thread::scope(|scope| {
        let _stop=StopApic(lapics.clone());
        let (tx,rx)=std::sync::mpsc::channel();
        {let mut state=lapics.lock().map_err(|_|"LAPIC lock poisoned")?;state.startup_routes=vec![None,Some(tx)];state.started_aps=vec![false;2];}
        let ap_lapics=lapics.clone();
        let ap=scope.spawn(move ||ap_worker(handle,1,ram,bytes,rx,ap_lapics,false));
        let bsp=run_index(handle,0,(ram,bytes),lapics.clone(),None,None,false);
        lapics.lock().map_err(|_|"LAPIC lock poisoned")?.stop=true;
        let ap_halts=ap.join().map_err(|_|"AP run thread panicked")??;
        Ok((bsp?.0,8,ap_halts))
    })))?;
    if expired||bsp!=8||ap!=8 {return Err(format!("SMP INIT/SIPI failed: BSP exit={bsp:x} AP exit={ap:x} timeout={expired}"));}
    // Both vCPUs have stopped and workers joined before accessing shared RAM.
    let marker=unsafe {*memory.address.cast::<u8>().add(0xa000)};
    if marker!=0x5a {return Err("AP startup marker missing".into());}
    let word=|at:usize|unsafe {std::ptr::read_unaligned(memory.address.cast::<u8>().add(at).cast::<u32>())};
    let qword=|at:usize|u64::from(word(at))|(u64::from(word(at+4))<<32);
    let (before,plus,after,latched,absolute,absolute_tsc)=(qword(0xa100),qword(0xa110),qword(0xa118),qword(0xa128),1u64<<44,qword(0xa130));
    let shift=1u64<<40;let margin=partition.1.saturating_mul(10);
    let delta=plus.wrapping_sub(before);
    let expected_adjust=absolute.wrapping_sub(after);
    if qword(0xa108)!=shift||qword(0xa120)!=0||delta<shift.saturating_sub(margin)||delta>shift.saturating_add(margin)
        ||after.wrapping_sub(before)>margin||absolute_tsc.wrapping_sub(absolute)>margin
        ||latched.abs_diff(expected_adjust)>margin {
        return Err(format!("TSC MSR guest mismatch before={before} shifted={plus} restored={after} adjust={latched} target={absolute} actual={absolute_tsc}"));
    }
    println!("NATIVE_TSC_MSR_COHERENCE_OK adjust_read_write=true rdtsc_shift=true tsc_write=true");
    for slot in 0..3 {let at=0xa0d0+slot*16;
        if [word(at),word(at+4),word(at+8),word(at+12)]!=[0,0,0x12345678,0x90abcdef] {
            return Err(format!("Power MSR guest latch mismatch slot={slot}"));
        }
    }
    println!("NATIVE_POWER_MSR_LATCH_OK msrs=198,199,1ad host_frequency_control=false");
    if word(0xa0b0)!=2||word(0xa0b4)!=0||word(0xa0b8)!=0x1234||word(0xa0bc)!=0x5678 {return Err("Unsupported RDMSR/WRMSR #GP recovery/preserved register verification failed".into());}
    if word(0xa080)!=0||word(0xa084)!=crate::firmware::CONFIG_BASE as u32||word(0xa088)!=0||word(0xa08c)!=2||word(0xa090)!=3||word(0xa094)!=crate::firmware::LAPIC_ADDRESS||word(0xa098)!=crate::firmware::IOAPIC_ADDRESS||word(0xa09c)!=u32::from_le_bytes(*b"_MP_")||word(0xa0a0)!=u32::from_le_bytes(*b"PCMP") {
        return Err("Guest MP table checksum/topology/controller enumeration mismatch".into());
    }
    if word(0xa0a4)!=u32::from(crate::firmware::IOAPIC_ID)||word(0xa0a8)!=0x170011||word(0xa0ac)!=0 {return Err("MP-discovered controller identity disagrees with actual MMIO device".into());}
    if word(0xa030)!=5||word(0xa034)!=0||word(0xa038)!=1||word(0xa03c)!=0||scalar_register(&partition,4)?!=cpu::STACK {
        return Err("Local IPI/timer handler/EOI/restored stack verification failed".into());
    }
    if word(0xa0c0)!=4||word(0xa0c4)!=4||word(0xa0c8)!=0 {return Err(format!("Runtime AP reset defaults/restart mismatch starts={} stops={} stale={:x}",word(0xa0c0),word(0xa0c4),word(0xa0c8)));}
    println!("NATIVE_AP_RESET_OK restarts=3 starts=4 stops=4 stale_lapic=0 duplicate_sipi_ignored=true active_reset=true");
    if word(0xa040)!=2 {return Err("Remote AP physical/logical IPI handlers did not run exactly twice".into());}
    let mut ap_stack=Register::scalar(0);let rsp=4;
    unsafe {check(WHvGetVirtualProcessorRegisters(partition.0,1,&rsp,1,&mut ap_stack),"AP restored stack")?;}
    if u64::from_le_bytes(ap_stack.0[..8].try_into().unwrap())!=0x7000 {return Err("AP interrupt stack was not restored".into());}
    let mut fabric=lapics.lock().map_err(|_|"LAPIC lock poisoned")?;
    let ap_delta=qword(0xa140).wrapping_sub(before);
    let mut adj=[0u64;2];
    for cpu in 0..2 {
        adj[cpu]=if fabric.software_tsc {fabric.tsc_adjust[cpu].value()} else {
            let name=0x2096;let mut value=Register::scalar(0);
            unsafe {check(WHvGetVirtualProcessorRegisters(partition.0,cpu as u32,&name,1,&mut value),"Fixture native TSC adjust")?;}
            u64::from_le_bytes(value.0[..8].try_into().unwrap())
        };
    }
    if adj[0]!=latched||adj[1]!=shift||word(0xa138)!=0
        ||ap_delta<shift.saturating_sub(margin)||ap_delta>shift.saturating_add(margin) {
        return Err(format!("TSC adjust per-vCPU INIT preservation failed ap_delta={ap_delta} errors={}",word(0xa138)));
    }
    println!("NATIVE_TSC_AP_INIT_OK adjustment_preserved=true rdtsc_shift=true independent=true");
    if word(0xa050)!=2 {return Err("IOAPIC held-level source did not deliver exactly two guest IRQs".into());}
    fabric.io.write(0,0x10)?;
    if fabric.io.read(0x10)?!=0x18042 {return Err("IOAPIC source not masked or remote IRR not cleared by guest EOI".into());}
    fabric.io.set_line(0,false)?;
    if word(0xa060)!=1||fabric.platform.pit0.edges!=1||fabric.pit.cursor!=1 {return Err("Real PIT source failed IOAPIC edge delivery".into());}
    if word(0xa070)!=2||word(0xa074)!=2||fabric.platform.uart.irq_asserted()||fabric.platform.uart.output!=b"U" {return Err("Real UART source failed IOAPIC level delivery/device ACK".into());}
    fabric.io.write(0,0x18)?;
    if fabric.io.read(0x10)?!=0x8044 {return Err("UART IOAPIC remote IRR remains after device ACK and EOI".into());}
    for local in fabric.iter() {
        if local.pending().is_some()||(0x100..=0x170).chain(0x200..=0x270).filter(|offset|offset%16==0).any(|offset|local.read(offset)!=Ok(0)) {return Err("IPI remains pending/in-service after guest EOI".into());}
    }
    if fabric[0].read(0x390)?!=0||fabric[0].read(0x320)?!=0x30040 {return Err("Guest periodic timer was not masked and stopped".into());}
    for (index,base) in [(0,0xa010),(1,0xa020)] {
        if word(base)>>24!=index||(word(base)>>16)&255!=2||word(base+4)!=index||word(base+8)!=2 {
            return Err(format!("Guest CPU{index} topology disagrees with allocated vCPUs"));
        }
    }
    Ok(ap_halts)
}

/// What the guest is told about its clocks (CPUID 0x15 and 0x40000010), to
/// compare with the TSC the guest actually observes.
fn cpuid_advertisement(hz:u64)->String {
    match (crate::tsc::frequency_leaf(hz),crate::tsc::hypervisor_frequency_leaves(hz)) {
        (Ok(leaf),Ok(leaves))=>{
            let hv=leaves.iter().find(|l|l.function==0x40000010).map(|l|(l.eax,l.ebx)).unwrap_or((0,0));
            let khz15=u64::from(leaf.ecx)*u64::from(leaf.ebx)/u64::from(leaf.eax.max(1))/1000;
            format!("CPUID_ADV hz={hz} tsc_early_khz={} leaf15_eax={} leaf15_ebx={} leaf15_ecx={} leaf15_khz={khz15} leaf40000010_eax_khz={} leaf40000010_ebx={}",hz/1000,leaf.eax,leaf.ebx,leaf.ecx,hv.0,hv.1)
        }
        _=>format!("CPUID_ADV hz={hz} unavailable"),
    }
}

/// Guest TSC of one vCPU, or the HRESULT WHP returned for the read.
fn read_guest_tsc(handle:*mut c_void,cpu:u32)->Result<u64,u32> {
    let name=0x2000u32;let mut value=Register::scalar(0);
    let hr=unsafe {WHvGetVirtualProcessorRegisters(handle,cpu,&name,1,&mut value)};
    if hr<0 {Err(hr as u32)} else {Ok(u64::from_le_bytes(value.0[..8].try_into().unwrap()))}
}

// Diagnostic observations, not a synchronization algorithm. TSC register
// samples are sequential; host timestamps bracket each API call so a reader
// cannot mistake API scheduling latency for measured vCPU TSC skew.
fn trace_tsc_registers(handle:*mut c_void,cpu:u32,epoch:std::time::Instant,phase:&str,hz:u64) {
    for (label,name) in [("tsc",0x2000u32),("virtual_offset",0x2087),("adjust",0x2096)] {
        let before=epoch.elapsed().as_nanos();let mut value=Register::scalar(0);
        let hr=unsafe {WHvGetVirtualProcessorRegisters(handle,cpu,&name,1,&mut value)};
        let after=epoch.elapsed().as_nanos();
        eprintln!("NATIVE_TSC_OBSERVE phase={phase} cpu={cpu} register={label} hr=0x{:08x} hv={} value=0x{:x} before_ns={before} after_ns={after} hz={hz}",hr as u32,crate::clock_trace::hv_status_name(hr as u32),u64::from_le_bytes(value.0[..8].try_into().unwrap()));
    }
}

struct ApicDevices {android_init:bool,android_observe:bool,disk:Option<crate::overlay::Overlay>,bridge:bool,dma_failure:Option<crate::kernel::DmaFailure>,gpu:bool,input:bool,player:Option<std::sync::Arc<crate::player::Session>>,surface:Option<(usize,usize)>,shared:Option<crate::virtio_gpu::SharedScanout>}
fn run_apic_os(partition:&Partition,memory:&Mapping<'_>,serial:&mut dyn std::io::Write,trace:&mut crate::timing::BootTrace,start:std::time::Instant,devices:ApicDevices)->Result<(),String> {
    let ApicDevices{android_init,android_observe,disk:backend,bridge:bridge_probe,dma_failure,gpu,input,player,surface,shared}=devices;
    let mut io=crate::ioapic::IoApic::new();io.write(0,0)?;io.write(0x10,u32::from(crate::firmware::IOAPIC_ID)<<24)?;
    let fabric=std::sync::Arc::new(std::sync::Mutex::new(ApicState{software_tsc:partition.4,tsc_adjust:vec![crate::tsc::Adjust::default();partition.2 as usize],dma_failure:None,started_aps:Vec::new(),ram_gate:std::sync::Arc::new(std::sync::RwLock::new(())),dma_rendezvous:0,disk:None,gpu:None,input:None,os:true,stop:false,timer_window_active:false,startup_routes:Vec::new(),injections:0,timer_injections:0,io_accesses:0,platform:crate::platform::EarlyPlatform::default(),pit:crate::platform::PitRouter::default(),epoch:std::time::Instant::now(),cpus:(0..partition.2).map(|id|crate::lapic::LocalApic::new(id as u8)).collect(),io}));
    let epoch=fabric.lock().map_err(|_|"LAPIC lock poisoned")?.epoch;
    for cpu in 0..partition.2 {trace_tsc_registers(partition.0,cpu,epoch,"created",partition.1);}
    fabric.lock().map_err(|_|"LAPIC lock poisoned")?.dma_failure=dma_failure;
    let live=std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
    struct WorkerCount(std::sync::Arc<std::sync::atomic::AtomicUsize>);
    impl Drop for WorkerCount {fn drop(&mut self) {self.0.fetch_sub(1,std::sync::atomic::Ordering::SeqCst);}}
    struct CleanupEvidence {enabled:bool,live:std::sync::Arc<std::sync::atomic::AtomicUsize>,gate:RamGate}
    impl Drop for CleanupEvidence {fn drop(&mut self) {if self.enabled {
        let released=!matches!(self.gate.try_write(),Err(std::sync::TryLockError::WouldBlock));
        eprintln!("NATIVE_APIC_CLEANUP ap_workers={} ram_gate_released={released}",self.live.load(std::sync::atomic::Ordering::SeqCst));
    }}}
    let _cleanup=CleanupEvidence{enabled:dma_failure.is_some(),live:live.clone(),gate:fabric.lock().map_err(|_|"LAPIC lock poisoned")?.ram_gate.clone()};
    if let Some(backend)=backend {
        let device=crate::virtio_mmio::BlockMmio::new(backend.disk_bytes()/512,false)?;
        fabric.lock().map_err(|_|"LAPIC lock poisoned")?.disk=Some(ApicDisk{device,backend,accesses:0,completions:0,masked_pic_targets:[0;8]});
    }
    if bridge_probe {fabric.lock().map_err(|_|"LAPIC lock poisoned")?.platform.bridge=Some(crate::bridge::Device::default());}
    {
        let mut state=fabric.lock().map_err(|_|"LAPIC lock poisoned")?;
        if gpu {
            let empty=||crate::virtio_gpu::ScanoutBackend{surface:crate::virtio_gpu::Surface{width:0,height:0,format:crate::virtio_gpu::FORMAT_XRGB8888,pitch:0,data:Vec::new()}};
            state.gpu=Some(ApicGpu{device:crate::virtio_gpu_mmio::GpuMmio::new(),backend:empty(),dynamic:shared.as_ref().map(|_|crate::virtio_gpu::DynamicScanoutBackend(empty())),shared:shared.clone(),surface,accesses:0,completions:0,scanout_commits:0});
        }
        if input||player.is_some() {state.input=Some(ApicInput{device:crate::virtio_input_mmio::InputMmio::new(),backend:if let Some(session)=&player {InputSource::Player(session.clone())} else {InputSource::Script(crate::virtio_input::ScriptedInputBackend::awaiting_guest_open(crate::virtio_input::ScriptedInputBackend::default_script()))},notify:false,next_poll:std::time::Instant::now(),accesses:0,completions:0});}
    }
    let mut emitted=0;let mut clock_observed=[false;3];let mut timer_window_observed=[false;2];let mut last_frame=std::time::Instant::now();
    trace.vm_ready_ms=Some(start.elapsed().as_millis() as u64);trace.vcpu_run_requested_ms=trace.vm_ready_ms;
    let mut observe=|state:&mut ApicState|->Result<bool,String> {
        if let Some(session)=&player {
            if session.stopped() {return Err("Player window closed; guest stopped safely".into());}
            if let Some((address,length))=surface {if last_frame.elapsed()>=std::time::Duration::from_millis(33) {
                // The mapped framebuffer is guest-writable as well: stop every
                // VP before borrowing it for the owned player snapshot.
                let _exclusive=state.ram_gate.write().map_err(|_|"RAM rendezvous poisoned")?;
                let snapshot=shared.as_ref().map(|s|s.lock().map(|v|v.clone()).map_err(|_|"GPU snapshot lock poisoned")).transpose()?.flatten();
                if let Some(frame)=snapshot {session.publish_gpu(&frame)?;} else {
                    let pixels=unsafe {std::slice::from_raw_parts(address as *const u8,length)};
                    session.publish(pixels)?;
                }
                last_frame=std::time::Instant::now();
            }}
            if state.platform.uart.can_receive() {if let Some(byte)=session.next_byte() {state.platform.uart.receive(byte)?;}}
            while let Some(sc)=session.next_scancode() {state.platform.i8042.inject_scancode(sc);}
            if let Some(bridge)=&mut state.platform.bridge {
                while let Some(command)=session.next_command() {bridge.client.push_command(&command)?;}
                if let Some(app)=bridge.client.app() {session.set_app(app)?;}
            }
        }
        let bytes=&state.platform.uart.output[emitted..];
        serial.write_all(bytes).map_err(|e|e.to_string())?;serial.flush().map_err(|e|e.to_string())?;
        trace.observe_serial(bytes,start.elapsed().as_millis() as u64);
        if state.platform.uart.output.split_inclusive(|byte|*byte==b'\n').any(|line|line.starts_with(b"NEXUS_VM_INIT_FAILED ")&&line.ends_with(b"\n")) {
            return Err("Experimental VM first-stage init reported failure".into());
        }
        if let Some(input)=&mut state.input {input.backend.observe_probe_serial(bytes);}
        emitted=state.platform.uart.output.len();
        // These snapshots are taken when the BSP observer sees the serial
        // marker, not when the kernel generated it. Compare stages within one
        // run; they do not measure a precise watchdog interval.
        for (i,(stage,marker)) in [("tsc_early",b"clocksource: Switched to clocksource tsc-early".as_slice()),
             ("watchdog",b"Marking clocksource 'tsc-early' as unstable".as_slice()),
             ("ready",b"NEXUS_USERSPACE_READY".as_slice())].iter().enumerate() {
            if !clock_observed[i]&&state.platform.uart.output.windows(marker.len()).any(|window|window==*marker) {
                clock_observed[i]=true;
                eprintln!("NATIVE_PIT_SNAPSHOT stage={stage} host_ns={} generated={} coalesced_in_poll={} ioapic_deliveries={} irr_collisions={} coalesced_active={} pulses={} route=0x{:x}",
                    state.epoch.elapsed().as_nanos(),state.platform.pit0.edges,state.platform.pit0.coalesced,
                    state.io.delivery_count(2)?,state.io.edge_collisions(2)?,state.pit.coalesced_active,state.pit.pulses,state.io.redirection_entry(2).unwrap_or(0));
                let route=state.io.redirection_entry(2).unwrap_or(0);let vector=route as u8;
                let (mode,reload,armed)=state.platform.pit0.diagnostic_state();
                eprintln!("NATIVE_PIT_STATE stage={stage} mode={mode:?} reload={reload} armed={armed} pic_irq0_masked={} ioapic_masked={} active_generated={} blocked_generated={} inactive_generated={} cpu0_irr={} cpu0_isr={} cpu0_highest_isr={:?} cpu0_tpr=0x{:x} cpu0_ppr=0x{:x} cpu0_svr=0x{:x} cpu0_lvt=0x{:x} cpu0_timer_initial={} cpu0_timer_current={} pit_injected={} if_blocked={} if_blocked_after_uart={} if_exit_kinds_uart_io_mmio_cancel_cpuid_other={:?} if_other_io_ports={:?} window_blocked={} max_run_ns={} cancel_exits={} notification_exits={}",
                    state.platform.pic.irq0_masked(),state.io.pit_masked(),state.pit.generated_active,state.pit.generated_blocked,state.pit.generated_inactive,
                    state[0].edge_pending(vector),state[0].read(0x100+u32::from(vector/32)*16)?&(1<<u32::from(vector%32))!=0,state[0].service_vector(),state[0].read(0x80)?,state[0].read(0xa0)?,state[0].read(0xf0)?,state[0].read(0x320)?,state[0].read(0x380)?,state[0].read(0x390)?,state.pit.injected,state.pit.window_if_blocked,state.pit.window_if_uart,state.pit.window_if_exits,state.pit.window_if_io_ports,state.pit.window_other_blocked,state.pit.max_run_ns,state.pit.cancel_exits,state.pit.window_exits);
            }
        }
        // Serial-observer boundaries bracket, rather than coincide exactly
        // with, the guest's timestamp reads. Counts include marker printing.
        for (i,(stage,marker)) in [("begin",b"NEXUS_CLOCK_INTERVAL_BEGIN".as_slice()),
                                   ("end",b"NEXUS_CLOCK_INTERVAL ns0=".as_slice())].iter().enumerate() {
            if !timer_window_observed[i]&&state.platform.uart.output.windows(marker.len()).any(|window|window==*marker) {
                timer_window_observed[i]=true;
                state.timer_window_active=i==0;
                let expirations=state.cpus.iter().map(|cpu|cpu.timer_diagnostics().0.to_string()).collect::<Vec<_>>().join(",");
                let coalesced=state.cpus.iter().map(|cpu|cpu.timer_diagnostics().1.to_string()).collect::<Vec<_>>().join(",");
                let service=state.cpus.iter().map(|cpu|cpu.timer_service_coalesced().to_string()).collect::<Vec<_>>().join(",");
                eprintln!("NATIVE_TIMER_WINDOW stage={stage} host_ns={} cpus={} pit_periodic={} pit_periodic_starts={} pit_coalesced={} lapic_lvt=0x{:x} lapic_initial={} lapic_expirations={expirations} lapic_coalesced={coalesced} lapic_service={service}",
                    state.epoch.elapsed().as_nanos(),state.cpus.len(),state.platform.pit0.is_periodic(),state.platform.pit0.periodic_starts,state.pit.coalesced_active,state[state.cpus.len()-1].read(0x320)?,state[state.cpus.len()-1].read(0x380)?);
                let batch=state.cpus.iter().map(|cpu|cpu.timer_coalescing_causes().0.to_string()).collect::<Vec<_>>().join(",");
                let pending=state.cpus.iter().map(|cpu|cpu.timer_coalescing_causes().1.to_string()).collect::<Vec<_>>().join(",");
                eprintln!("NATIVE_TIMER_WINDOW_CAUSES stage={stage} lapic_batch={batch} lapic_pending={pending}");
            }
        }
        if let Some(bridge)=&mut state.platform.bridge {bridge.tick()?;}
        Ok(if android_init { !android_observe && trace.android_init_second_stage_ms.is_some() } else { trace.linux_userspace_ready_ms.is_some()&&state.platform.bridge.as_ref().is_none_or(|b|b.client.complete()) })
    };
    let handle=partition.0 as usize;let ram=memory.address as usize;let bytes=memory.bytes;
    // The APIC Android path has its own bound, separate from run_platform's.
    // An observe run gets 600 s: the framework's own start does not begin until
    // ~260-450 s of guest uptime here, so a shorter cap ends the run mid-init and
    // reports nothing about system_server. Init-only probes keep the short bound
    // because they stop at second-stage init.
    let apic_limit=if android_observe {
        // The same clock as timing::apic_run_deadline_seconds, and the one that
        // actually bounds the run: raising only the other one changed nothing,
        // because this is the bound passed to the APIC loop. Both read
        // NEXUS_ANDROID_RUN_SECONDS so they cannot disagree.
        crate::timing::apic_run_deadline_seconds(true,true)*1000
    } else if android_init {180000} else {30000};
    let result=timer_pump(partition,||bounded(partition,apic_limit,||std::thread::scope(|scope| {
        let _stop=StopApic(fabric.clone());
        let mut workers=Vec::new();let mut routes=vec![None];
        for index in 1..partition.2 {
            registers_at(partition,index,&[0x1c,0x1e,0x1f,0x2001,0x13,0x15,0x12,0x14,0x10,0x11,0x1a],&[
                Register::scalar(0x60000010),Register::scalar(0),Register::scalar(0),Register::scalar(0),
                Register::segment(0x9b),Register::segment(0x93),Register::segment(0x93),Register::segment(0x93),
                Register::scalar(0),Register::scalar(2),Register::table(0,0x3ff)])?;
            let (tx,rx)=std::sync::mpsc::channel();routes.push(Some(tx));let state=fabric.clone();
            let live=live.clone();
            workers.push(scope.spawn(move || {
                live.fetch_add(1,std::sync::atomic::Ordering::SeqCst);let _count=WorkerCount(live);
                let result=ap_worker(handle,index,ram,bytes,rx,state.clone(),android_init).map(|_|());
                if result.is_err() {if let Ok(mut state)=state.lock() {state.stop=true;}}
                result
            }));
        }
        {let mut state=fabric.lock().map_err(|_|"LAPIC lock poisoned")?;
            state.startup_routes=routes;state.started_aps=vec![false;partition.2 as usize];}
        let bsp=run_index(handle,0,(ram,bytes),fabric.clone(),Some(&mut observe),None,android_init);
        fabric.lock().map_err(|_|"LAPIC lock poisoned")?.stop=true;
        for worker in workers {worker.join().map_err(|_|"Linux AP worker panicked")??;}
        bsp
    })));
    let state=fabric.lock().map_err(|_|"LAPIC lock poisoned")?;
    observe_serial_tail(&state.platform.uart.output,emitted,serial,trace,start)?;
    if result.is_err() {
        // Capture endpoint state after all workers stopped. This can distinguish
        // pending IRQs from device/service inactivity but is not a timeline.
        for pin in [3usize,5,7,9] {
            let route=state.io.redirection_entry(pin).unwrap_or(0);let vector=route as u8;
            let lapics=state.cpus.iter().enumerate().map(|(i,c)|format!("{}:irr={} isr={} pending={:?}",i,c.edge_pending(vector),c.read(0x100+u32::from(vector/32)*16).unwrap_or(0)&(1<<u32::from(vector%32))!=0,c.pending())).collect::<Vec<_>>().join(";");
            eprintln!("NATIVE_DEVICE_IRQ_SNAPSHOT gsi={pin} route=0x{route:x} line_edge_owners_vector={:?} deliveries={} collisions={} cpus={lapics}",state.io.diagnostic_line(pin),state.io.delivery_count(pin).unwrap_or(0),state.io.edge_collisions(pin).unwrap_or(0));
        }
        if let Some(bridge)=&state.platform.bridge {eprintln!("NATIVE_COM2_SNAPSHOT uart={:?} client={:?}",bridge.uart.diagnostic(),bridge.client.diagnostic());}
        if let Some(disk)=&state.disk {
            eprintln!("NATIVE_BLOCK_SNAPSHOT accesses={} completions={} pending={} irq={}",disk.accesses,disk.completions,disk.device.work_pending(),disk.device.irq_asserted());
            eprintln!("NATIVE_BLOCK_SYNC_SNAPSHOT {:?}",disk.backend.sync_metrics());
        }
        if let Some(gpu)=&state.gpu {eprintln!("NATIVE_GPU_SNAPSHOT accesses={} completions={} scanout_commits={} {}",gpu.accesses,gpu.completions,gpu.scanout_commits,gpu.device.diagnostic());}
    }
    for line in crate::clock_trace::report_all() {eprintln!("{line}");}
    for line in exit_histogram_lines() {eprintln!("{line}");}
    eprintln!("{}",cpuid_advertisement(partition.1));
    let ((reason,waits),expired)=result.map_err(|error|format!("{error}; APIC_DIAG injections={} pit_programs={} pit_edges={} pit_coalesced={} pit_ioapic_deliveries={} pit_irr_collisions={} pit_active_coalesced={} pit_pulses={} cursor={} SVR={:x?} TPR={:x?} LDR={:x?} pending={:?} timer_injections={} {}",state.injections,state.platform.pit0.programs,state.platform.pit0.edges,state.platform.pit0.coalesced,state.io.delivery_count(2).unwrap_or(0),state.io.edge_collisions(2).unwrap_or(0),state.pit.coalesced_active,state.pit.pulses,state.pit.cursor,state[0].read(0xf0),state[0].read(0x80),state[0].read(0xd0),state[0].pending(),state.timer_injections,apic_vector_summary(&state)))?;trace.halt_waits=waits;
    if android_init {
        if android_observe {return Err("Android APIC observation ended; no Home success claimed".into());}
        if trace.android_init_second_stage_ms.is_none()||expired||reason!=0||state.io_accesses==0||state.injections==0 {return Err(format!("APIC Android init checkpoint incomplete reason=0x{reason:x} expired={expired} io_mmio={} injections={}",state.io_accesses,state.injections));}
        if let Some(disk)=&state.disk {if disk.completions==0||state.io.delivery_count(5)?==0 {return Err("APIC Android init without block completion/IRQ5".into());}}
        println!("NATIVE_APIC_ANDROID_SECOND_STAGE cpus={} android_init_ms={:?}; not framework, graphics, Home or APK verification",partition.2,trace.android_init_second_stage_ms);
        return Ok(());
    }
    if trace.linux_userspace_ready_ms.is_none()||expired||reason!=0||state.io_accesses==0||state.injections==0||state.timer_injections==0 {return Err(format!("APIC OS checkpoint incomplete reason=0x{reason:x} expired={expired} io_mmio={} injections={}",state.io_accesses,state.injections));}
    if let Some(bridge)=&state.platform.bridge {
        if !bridge.client.complete()||state.io.delivery_count(3)?==0 {return Err("APIC COM2 query/interrupt incomplete".into());}
        println!("NATIVE_APIC_BRIDGE_OK app={} ioapic_gsi3_deliveries={}",bridge.client.app().unwrap_or("-"),state.io.delivery_count(3)?);
    }
    if let Some(disk)=&state.disk {
        if disk.completions==0||disk.accesses==0||state.io.delivery_count(5)?==0 {return Err("APIC disk checkpoint completed without real block work".into());}
        println!("NATIVE_APIC_DISK_OK completions={} mmio_accesses={} ioapic_gsi5_deliveries={} dma_rendezvous={}",disk.completions,disk.accesses,state.io.delivery_count(5)?,state.dma_rendezvous);
        println!("NATIVE_APIC_BLOCK_MASKED_PIC_TARGETS counts={}",disk.masked_pic_targets[..partition.2 as usize].iter().map(u64::to_string).collect::<Vec<_>>().join(","));
    }
    for pin in [3usize,5,7,9] {
        let counts=(0..partition.2 as usize).map(|cpu|state.io.target_delivery_count(pin,cpu).unwrap_or(0).to_string()).collect::<Vec<_>>().join(",");
        println!("NATIVE_APIC_IRQ_TARGETS gsi={pin} route=0x{:x} queued_by_cpu={counts}",state.io.redirection_entry(pin).unwrap_or(0));
    }
    if let Some(gpu)=&state.gpu {
        if gpu.accesses==0||gpu.completions==0||state.io.delivery_count(7)?==0 {return Err("APIC GPU checkpoint completed without GPU work and IRQ7".into());}
        println!("NATIVE_APIC_GPU_TRANSPORT_DIAG accesses={} completions={} gsi7_deliveries={}",gpu.accesses,gpu.completions,state.io.delivery_count(7)?);
        if gpu.scanout_commits>0 {println!("NATIVE_APIC_GPU_SCANOUT_COMMITTED count={}",gpu.scanout_commits);}
    }
    if let Some(input)=&state.input {
        if input.accesses==0||input.completions==0||state.io.delivery_count(9)?==0 {return Err("APIC input checkpoint completed without input work and IRQ9".into());}
        println!("NATIVE_APIC_INPUT_OK accesses={} completions={} gsi9_deliveries={}",input.accesses,input.completions,state.io.delivery_count(9)?);
    }
    eprintln!("NATIVE_PIT_DIAG generated={} coalesced_in_poll={} ioapic_deliveries={} irr_collisions={} active_generated={} coalesced_active={} inactive_generated={} pulses={}",state.platform.pit0.edges,state.platform.pit0.coalesced,state.io.delivery_count(2)?,state.io.edge_collisions(2)?,state.pit.generated_active,state.pit.coalesced_active,state.pit.generated_inactive,state.pit.pulses);
    println!("NATIVE_APIC_OS_PID1_OK cpus={} ram_bytes={} io_mmio={} injections={} lapic_timer_irqs={} pit_edges={}; not Android certification",partition.2,memory.bytes,state.io_accesses,state.injections,state.timer_injections,state.platform.pit0.edges);
    Ok(())
}
fn observe_serial_tail(output:&[u8],emitted:usize,serial:&mut dyn std::io::Write,trace:&mut crate::timing::BootTrace,start:std::time::Instant)->Result<(),String> {
    serial.write_all(&output[emitted..]).map_err(|e|e.to_string())?;serial.flush().map_err(|e|e.to_string())?;
    trace.observe_serial(&output[emitted..],start.elapsed().as_millis() as u64);Ok(())
}

// Actual long-mode MOV CR8 / xAPIC TPR alias and deferred self-IPI acceptance.
fn priority_cycle()->Result<(),String> {
    let partition=create_machine(1,true)?;
    let memory=allocate(&partition,crate::cpu::RAM_BYTES)?;
    unsafe {check(WHvCreateVirtualProcessor(partition.0,0,0),"Create priority vCPU")?;}
    let _processor=Processor(&partition,0);
    let mut f=crate::cpu::fixture(crate::cpu::CpuMode::Long64)?;
    // Map the LAPIC's high MMIO page (2MiB mapping); WHP handles unmapped GPA.
    f.ram[0x2018..0x2020].copy_from_slice(&0x7003u64.to_le_bytes());
    f.ram[0x7fb8..0x7fc0].copy_from_slice(&0xfee00083u64.to_le_bytes());
    let code=[0xbb,0x0,0x0,0xe0,0xfe,0xc7,0x83,0xf0,0x0,0x0,0x0,0xff,0x1,0x0,0x0,0xc7,0x83,0x80,0x0,0x0,0x0,0x7,0x0,0x0,0x0,0x48,0xc7,0xc0,0x4,0x0,0x0,0x0,0x44,0xf,0x22,0xc0,0xfb,0x90,0xc7,0x83,0x0,0x3,0x0,0x0,0x40,0x0,0x4,0x0,0x8b,0x83,0x80,0x0,0x0,0x0,0x89,0x4,0x25,0x4,0xa0,0x0,0x0,0x8b,0x83,0x20,0x2,0x0,0x0,0x89,0x4,0x25,0x8,0xa0,0x0,0x0,0x8b,0x4,0x25,0x0,0xa0,0x0,0x0,0x89,0x4,0x25,0xc,0xa0,0x0,0x0,0x48,0xc7,0xc0,0x3,0x0,0x0,0x0,0x44,0xf,0x22,0xc0,0x83,0x3c,0x25,0x0,0xa0,0x0,0x0,0x1,0x75,0xf6,0xc7,0x83,0x80,0x0,0x0,0x0,0x5b,0x0,0x0,0x0,0x44,0xf,0x20,0xc0,0x89,0x4,0x25,0x10,0xa0,0x0,0x0,0xfa,0xf4];
    f.ram[crate::cpu::ENTRY..crate::cpu::ENTRY+code.len()].copy_from_slice(&code);
    let handler=[0xff,0x04,0x25,0,0xa0,0,0,0xc7,0x83,0xb0,0,0,0,0,0,0,0,0x48,0xcf];
    f.ram[0x9000..0x9000+handler.len()].copy_from_slice(&handler);
    let gate=[0,0x90,8,0,0,0x8e,0,0,0,0,0,0,0,0,0,0];
    f.ram[crate::cpu::IDT+0x400..crate::cpu::IDT+0x410].copy_from_slice(&gate);
    unsafe {std::ptr::copy_nonoverlapping(f.ram.as_ptr(),memory.address.cast::<u8>(),f.ram.len());}
    configure_fixture(&partition,&f)?;
    let fabric=std::sync::Arc::new(std::sync::Mutex::new(ApicState{software_tsc:partition.4,tsc_adjust:vec![crate::tsc::Adjust::default();partition.2 as usize],dma_failure:None,started_aps:Vec::new(),ram_gate:std::sync::Arc::new(std::sync::RwLock::new(())),dma_rendezvous:0,disk:None,gpu:None,input:None,os:false,stop:false,timer_window_active:false,startup_routes:Vec::new(),injections:0,timer_injections:0,io_accesses:0,platform:crate::platform::EarlyPlatform::default(),pit:crate::platform::PitRouter::default(),epoch:std::time::Instant::now(),cpus:vec![crate::lapic::LocalApic::new(0)],io:crate::ioapic::IoApic::new()}));
    let ((reason,_),expired)=timer_pump(&partition,||bounded(&partition,5000,||run_index(partition.0 as usize,0,(memory.address as usize,memory.bytes),fabric,None,None,false)))?;
    let mut evidence=[0u32;5];
    unsafe {std::ptr::copy_nonoverlapping(memory.address.cast::<u8>().add(0xa000).cast::<u32>(),evidence.as_mut_ptr(),5);}
    if expired||reason!=8||evidence!=[1,0x47,1,0,5] {return Err(format!("CR8/TPR deferred IPI failed: reason={reason} expired={expired} evidence={evidence:x?}"));}
    println!("NATIVE_CR8_TPR_OK masked_irr=1 premature_delivery=0 delivered_after_lower=1 tpr_read=47 cr8_read=5");Ok(())
}

fn ap_worker(handle:usize,index:u32,ram:usize,bytes:usize,rx:std::sync::mpsc::Receiver<StartupEvent>,state:ApicFabric,android:bool)->Result<u64,String> {
    let mut initialized=false;let mut reset_pending=false;let mut waits=0;
    loop {
        if state.lock().map_err(|_|"LAPIC lock poisoned")?.stop {return Ok(waits);}
        let event=if reset_pending {reset_pending=false;StartupEvent::Init} else {
            match rx.recv_timeout(std::time::Duration::from_millis(10)) {
                Ok(event)=>event,
                Err(std::sync::mpsc::RecvTimeoutError::Timeout)=>continue,
                Err(_)=>return Err("AP startup channel disconnected".into()),
            }
        };
        match event {
            StartupEvent::Init=>{
                // No WHvRun is active on this VP. Recreate it to discard stale
                // architectural, pending-event and translation state together.
                let mut fabric=state.lock().map_err(|_|"LAPIC lock poisoned")?;
                let adjust=if fabric.software_tsc {fabric.tsc_adjust[index as usize].value()} else {
                    let name=0x2096;let mut value=Register::scalar(0);
                    unsafe {check(WHvGetVirtualProcessorRegisters(handle as *mut c_void,index,&name,1,&mut value),"INIT read native TSC_ADJUST")?;}
                    u64::from_le_bytes(value.0[..8].try_into().unwrap())
                };
                unsafe {
                    check(WHvDeleteVirtualProcessor(handle as *mut c_void,index),"INIT delete inactive VP")?;
                    check(WHvCreateVirtualProcessor(handle as *mut c_void,index,0),"INIT recreate VP")?;
                }
                fabric[index as usize]=crate::lapic::LocalApic::new(index as u8);
                // WHP recreation resets the VP clock to the common partition
                // baseline. INIT is not a cold reset: preserve guest adjustment.
                if adjust!=0 {
                    let name=0x2000;let mut base=Register::scalar(0);
                    unsafe {check(WHvGetVirtualProcessorRegisters(handle as *mut c_void,index,&name,1,&mut base),"INIT read new TSC")?;}
                    let value=Register::scalar(u64::from_le_bytes(base.0[..8].try_into().unwrap()).wrapping_add(adjust));
                    unsafe {check(WHvSetVirtualProcessorRegisters(handle as *mut c_void,index,&name,1,&value),"INIT restore TSC adjustment")?;}
                    if !fabric.software_tsc {
                        let name=0x2096;let value=Register::scalar(adjust);
                        unsafe {check(WHvSetVirtualProcessorRegisters(handle as *mut c_void,index,&name,1,&value),"INIT restore native TSC_ADJUST")?;}
                    }
                }
                if fabric.os {trace_tsc_registers(handle as *mut c_void,index,fabric.epoch,"after_init",0);}
                let names=[0x1c,0x1e,0x1f,0x2001,0x20,0x13,0x15,0x12,0x14,0x10,0x11,0x1a];
                let values=[Register::scalar(0x60000010),Register::scalar(0),Register::scalar(0),Register::scalar(0),Register::scalar(0),
                    Register::segment(0x9b),Register::segment(0x93),Register::segment(0x93),Register::segment(0x93),
                    Register::scalar(0),Register::scalar(2),Register::table(0,0x3ff)];
                unsafe {check(WHvSetVirtualProcessorRegisters(handle as *mut c_void,index,names.as_ptr(),names.len() as u32,values.as_ptr()),"INIT reset entry")?;}
                initialized=true;
            }
            StartupEvent::Sipi(vector) if initialized=>{
                let mut cs=Register::segment(0x9b);
                cs.0[..8].copy_from_slice(&(u64::from(vector)<<12).to_le_bytes());
                cs.0[12..14].copy_from_slice(&(u16::from(vector)<<8).to_le_bytes());
                let names=[0x13,0x10];let values=[cs,Register::scalar(0)];
                unsafe {check(WHvSetVirtualProcessorRegisters(handle as *mut c_void,index,names.as_ptr(),2,values.as_ptr()),"Guest SIPI restart entry")?;}
                initialized=false;
                let (reason,halt_waits)=run_index(handle,index,(ram,bytes),state.clone(),None,Some(&rx),android)?;waits+=halt_waits;
                match reason {
                    0=>return Ok(waits),
                    0x3000=>reset_pending=true,
                    8|9=>{
                        let os=state.lock().map_err(|_|"LAPIC lock poisoned")?.os;
                        if crate::smp_halt::ap_halt(index,reason==9,os)? {return Ok(waits);}
                    },
                    _=>return Err(format!("AP CPU{index} unexpected exit 0x{reason:x}")),
                }
            }
            StartupEvent::Sipi(_)=>{}, // SIPIs outside wait-for-SIPI are ignored
        }
    }
}


#[cfg(test)]
mod stack_walk_tests {
    use super::*;
    fn put(ram:&mut [u8],at:u64,value:u64) {let at=at as usize;ram[at..at+8].copy_from_slice(&value.to_le_bytes());}
    #[test] fn walks_four_level_tables_and_two_megabyte_pages() {
        let mut ram=vec![0u8;0x900000];
        put(&mut ram,0x1000,0x2000|1);
        put(&mut ram,0x2000,0x3000|1);
        put(&mut ram,0x3000+2*8,0x4000|1);
        put(&mut ram,0x4000+8,0x5000|1);
        put(&mut ram,0x3000+3*8,0x800000|1|(1<<7));
        assert_eq!(guest_virtual_to_physical(&ram,0x1000,0x401234),Some(0x5234));
        assert_eq!(guest_virtual_to_physical(&ram,0x1000,0x601234),Some(0x801234));
        assert_eq!(guest_virtual_to_physical(&ram,0x1000,0x800000),None);
        assert_eq!(guest_qword(&ram,0x8fffff),None);
    }
}
