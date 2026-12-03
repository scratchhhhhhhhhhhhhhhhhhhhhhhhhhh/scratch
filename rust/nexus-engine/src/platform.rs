//! Early bring-up platform; not a complete PC chipset. Host ports never exposed.
use crate::{ata::AtaPio,io::IoExit,i8042::I8042,pit::Pit2,pit0::Pit0,pic::PicPair,rtc::Rtc,uart::EarlyUart};
/// Bounded catch-up of elapsed PIT periods for an active, fixed/lowest-priority edge GSI2
/// route. This is a virtual timer delivery policy (real IRR bits coalesce),
/// not a claim about physical 8254 hardware. Masking, reprogramming and route
/// changes discard debt so stale interrupts are not injected into a new route.
#[derive(Default)]
pub struct PitRouter {pub cursor:u64,pub pending:u64,pub replayed:u64,generation:u64,route:Option<u64>,
    pub generated_active:u64,pub generated_blocked:u64,pub generated_inactive:u64,
    pub window_if_blocked:u64,pub window_other_blocked:u64,pub injected:u64}
#[derive(Default)]
pub struct EarlyPlatform {pub bridge:Option<crate::bridge::Device>,pub pci:crate::pci::EmptyPci,pub uart:EarlyUart,pub pit:Pit2,pub pit0:Pit0,pub pic:PicPair,pub rtc:Rtc,pub ata:Option<AtaPio>,pub i8042:I8042}
impl EarlyPlatform {
    pub fn tick(&mut self,now_ns:u64) {
        if let Some(bridge)=&self.bridge {self.pic.set_irq3(bridge.uart.irq_asserted());}
        self.pic.set_irq4(self.uart.irq_asserted());
        self.pic.set_irq1(self.i8042.irq1());
        if self.pit0.poll(now_ns) {self.pic.raise_irq0();}
    }
    /// Mirror real platform sources into the APIC profile. PIC state may still
    /// observe them for legacy mode, but the runner must inject from ONE profile.
    /// Conventional PC override: ISA IRQ0 -> GSI2; COM2/COM1 -> GSI3/GSI4.
    pub fn route_ioapic(&self,io:&mut crate::ioapic::IoApic,cpus:&[crate::lapic::LocalApic],pit:&mut PitRouter,block_irq:bool)->Result<(),String> {
        let generated=self.pit0.edges.saturating_sub(pit.cursor);
        let route=if self.pit0.is_periodic() {io.pit_edge_route(cpus)} else {None};
        if let Some((key,ready))=route {
            pit.generated_active=pit.generated_active.saturating_add(generated);
            if !ready {pit.generated_blocked=pit.generated_blocked.saturating_add(generated);}
            if pit.generation!=self.pit0.generation||pit.route!=Some(key) {
                // Prior generation/route counts cannot be attributed here.
                pit.pending=0;
            } else {
                pit.pending=pit.pending.checked_add(generated).ok_or("PIT backlog overflow")?;
                if pit.pending>10_000 {return Err("PIT backlog exceeds bounded catch-up limit".into());}
            }
            pit.generation=self.pit0.generation;pit.route=Some(key);pit.cursor=self.pit0.edges;
            if ready&&pit.pending!=0 {
                io.set_line(2,false)?;io.set_line(2,true)?;io.set_line(2,false)?;
                pit.pending-=1;pit.replayed=pit.replayed.saturating_add(1);
            }
        } else {
            // Preserve the existing one-shot/unsupported-route behavior. Never
            // carry periodic catch-up across a masked or reconfigured route.
            pit.generated_inactive=pit.generated_inactive.saturating_add(generated);
            pit.pending=0;pit.generation=self.pit0.generation;pit.route=None;
            if generated!=0&&(!self.pit0.is_periodic()||!io.pit_masked()) {
                io.set_line(2,false)?;io.set_line(2,true)?;io.set_line(2,false)?;
            }
            pit.cursor=self.pit0.edges;
        }
        io.set_line(1,self.i8042.irq1())?;
        io.set_line(3,self.bridge.as_ref().is_some_and(|bridge|bridge.uart.irq_asserted()))?;
        io.set_line(4,self.uart.irq_asserted())?;
        io.set_line(5,block_irq)?;Ok(())
    }
    pub fn access(&mut self,io:IoExit,now_ns:u64)->Result<Option<u64>,String> {
        self.tick(now_ns);
        if (0x2f8..=0x2ff).contains(&io.port) {if let Some(bridge)=&mut self.bridge {return bridge.access(io);}}
        if io.port==0xcf8||(0xcfc..=0xcff).contains(&io.port) {return self.pci.access(io);}
        if (0x1f0..=0x1f7).contains(&io.port)||io.port==0x3f6 {
            if let Some(ata)=&mut self.ata {return ata.access(io);}
            if (io.port==0x1f0&&io.size==2)||(io.port!=0x1f0&&io.size==1) {
                return Ok(if io.write {None} else {Some(io.input_register(if io.size==2 {0xffff} else {0xff}))});
            }
            return Err("Unsupported ATA access width".into());
        }
        if io.port==0x40||(io.port==0x43&&io.write&&(io.rax as u8)>>6==0) {
            if io.size!=1 {return Err("PIT channel0 accesses must be bytes".into());}
            return self.pit0.access(io.port,io.write,io.rax as u8,now_ns).map(|value|value.map(|b|io.input_register(u32::from(b))));
        }
        if [0x42,0x43,0x61].contains(&io.port) {
            if io.size!=1 {return Err("PIT/control accesses must be bytes".into());}
            return self.pit.access(io.port,io.write,io.rax as u8,now_ns).map(|value|value.map(|b|io.input_register(u32::from(b))));
        }
        if [0x20,0x21,0xa0,0xa1,0x4d0,0x4d1].contains(&io.port) {
            if io.size!=1 {return Err("PIC accesses must be bytes".into());}
            return self.pic.access(io.port,io.write,io.rax as u8).map(|value|value.map(|b|io.input_register(u32::from(b))));
        }
        if [0x70,0x71].contains(&io.port) {
            if io.size!=1 {return Err("RTC accesses must be bytes".into());}
            return self.rtc.access(io.port,io.write,io.rax as u8,now_ns).map(|value|value.map(|b|io.input_register(u32::from(b))));
        }
        // No ISA DMA device is present. Linux i8237A probes PAGE_0 for 0xff.
        // These are absent-device reads, not a DMA transfer implementation.
        if [0x81,0x82,0x83,0x87,0x89,0x8a,0x8b,0x8f].contains(&io.port)&&!io.write&&io.size==1 {
            return Ok(Some(io.input_register(0xff)));
        }
        // i8042 PS/2 keyboard controller.
        if [0x60,0x64].contains(&io.port)&&io.size==1 {
            if io.port==0x60 {
                if io.write {
                    self.i8042.write_data(io.rax as u8);
                    return Ok(None);
                }
                return Ok(Some(io.input_register(u32::from(self.i8042.read_data_with_pending()))));
            }
            if io.write {
                self.i8042.write_command(io.rax as u8)?;
                return Ok(None);
            }
            return Ok(Some(io.input_register(u32::from(self.i8042.read_status()))));
        }
        // Only COM1 is populated; absent COM2/3/4 ports have open-bus reads.
        if ((0x2f8..=0x2ff).contains(&io.port)||(0x3e8..=0x3ef).contains(&io.port)||(0x2e8..=0x2ef).contains(&io.port))&&io.size==1 {
            return Ok(if io.write {None} else {Some(io.input_register(0xff))});
        }
        // Port 0x0 (motherboard system control): the Linux kernel's early
        // real-mode setup reads this during boot. Open-bus read returns 0xFF.
        if io.port==0x0&&!io.write {
            return Ok(Some(io.input_register(0xff)));
        }
        self.uart.access(io)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn io(port:u16,size:u8,write:bool,rax:u64)->IoExit {
        IoExit{port,size,write,rax,rip:0x100000,instruction_len:1}
    }
    fn route(io:&mut crate::ioapic::IoApic,pin:u32,low:u32) {
        io.write(0,0x10+pin*2).unwrap();io.write(0x10,low).unwrap();
    }
    #[test] fn pit_ioapic_edge_is_not_duplicated_by_repeated_routing() {
        let mut bus=EarlyPlatform::default();let mut ioapic=crate::ioapic::IoApic::new();let mut edges=PitRouter::default();
        let mut cpus=vec![crate::lapic::LocalApic::new(0)];cpus[0].write(0xf0,0x1ff).unwrap();
        route(&mut ioapic,2,0x43);
        bus.access(io(0x43,1,true,0x30),0).unwrap();bus.access(io(0x40,1,true,0xa9),0).unwrap();bus.access(io(0x40,1,true,4),0).unwrap();
        bus.tick(1_000_000);bus.route_ioapic(&mut ioapic,&cpus,&mut edges,false).unwrap();ioapic.service(&mut cpus).unwrap();
        assert_eq!(cpus[0].pending(),Some(0x43));cpus[0].acknowledge(0x43).unwrap();assert!(!cpus[0].in_service_level(0x43));cpus[0].eoi();
        for _ in 0..100 {bus.tick(2_000_000);bus.route_ioapic(&mut ioapic,&cpus,&mut edges,false).unwrap();ioapic.service(&mut cpus).unwrap();}
        assert_eq!(edges.cursor,1);assert_eq!(cpus[0].pending(),None);
    }
    #[test] fn periodic_pit_backlog_drains_without_irr_collision_and_drops_on_mask() {
        let mut bus=EarlyPlatform::default();let mut io=crate::ioapic::IoApic::new();let mut pit=PitRouter::default();
        let mut cpus=vec![crate::lapic::LocalApic::new(0)];cpus[0].write(0xf0,0x1ff).unwrap();route(&mut io,2,0x43);
        bus.access(io_exit(0x43,true,0x34),0).unwrap();bus.access(io_exit(0x40,true,0xa9),0).unwrap();bus.access(io_exit(0x40,true,4),0).unwrap();
        bus.route_ioapic(&mut io,&cpus,&mut pit,false).unwrap();
        bus.tick(10_000_000);bus.route_ioapic(&mut io,&cpus,&mut pit,false).unwrap();io.service(&mut cpus).unwrap();
        assert_eq!(pit.pending,9);assert_eq!(cpus[0].pending(),Some(0x43));
        for _ in 0..9 {
            // Do not send a second edge into the same pending IRR bit.
            bus.route_ioapic(&mut io,&cpus,&mut pit,false).unwrap();io.service(&mut cpus).unwrap();
            assert_eq!(io.edge_collisions(2).unwrap(),0);
            cpus[0].acknowledge(0x43).unwrap();cpus[0].eoi();
            bus.route_ioapic(&mut io,&cpus,&mut pit,false).unwrap();io.service(&mut cpus).unwrap();
        }
        assert_eq!(pit.pending,0);assert_eq!(io.delivery_count(2).unwrap(),10);
        cpus[0].acknowledge(0x43).unwrap();cpus[0].eoi();
        bus.tick(20_000_000);bus.route_ioapic(&mut io,&cpus,&mut pit,false).unwrap();io.service(&mut cpus).unwrap();assert_eq!(pit.pending,9);
        route(&mut io,2,0x10043);bus.route_ioapic(&mut io,&cpus,&mut pit,false).unwrap();assert_eq!(pit.pending,0);
        route(&mut io,2,0x43);bus.route_ioapic(&mut io,&cpus,&mut pit,false).unwrap();assert_eq!(pit.pending,0);
    }
    #[test] fn masked_periods_are_not_replayed_on_unmask() {
        let mut bus=EarlyPlatform::default();let mut controller=crate::ioapic::IoApic::new();let mut pit=PitRouter::default();
        let mut cpus=vec![crate::lapic::LocalApic::new(0)];cpus[0].write(0xf0,0x1ff).unwrap();
        for (port,val) in [(0x43,0x34),(0x40,0xa9),(0x40,4)] {bus.access(io_exit(port,true,val),0).unwrap();}
        bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();
        bus.tick(10_000_000);bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();controller.service(&mut cpus).unwrap();
        route(&mut controller,2,0x43);bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();controller.service(&mut cpus).unwrap();
        assert_eq!(pit.pending,0);assert_eq!(cpus[0].pending(),None);assert_eq!(controller.delivery_count(2).unwrap(),0);
        bus.tick(11_000_000);bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();controller.service(&mut cpus).unwrap();
        assert_eq!(cpus[0].pending(),Some(0x43));assert_eq!(controller.delivery_count(2).unwrap(),1);
    }
    #[test] fn reprogramming_cancels_old_periodic_debt() {
        let mut bus=EarlyPlatform::default();let mut controller=crate::ioapic::IoApic::new();let mut pit=PitRouter::default();
        let mut cpus=vec![crate::lapic::LocalApic::new(0)];cpus[0].write(0xf0,0x1ff).unwrap();route(&mut controller,2,0x43);
        for (port,val) in [(0x43,0x34),(0x40,0xa9),(0x40,4)] {bus.access(io_exit(port,true,val),0).unwrap();}
        bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();
        bus.tick(10_000_000);bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();controller.service(&mut cpus).unwrap();
        assert_eq!(pit.pending,9);
        bus.access(io_exit(0x43,true,0x34),10_000_000).unwrap();
        bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();assert_eq!(pit.pending,0);
        bus.access(io_exit(0x40,true,0xa9),10_000_000).unwrap();bus.access(io_exit(0x40,true,4),10_000_000).unwrap();
        bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();
        cpus[0].acknowledge(0x43).unwrap();cpus[0].eoi();
        bus.tick(11_000_000);bus.route_ioapic(&mut controller,&cpus,&mut pit,false).unwrap();controller.service(&mut cpus).unwrap();
        assert_eq!(controller.delivery_count(2).unwrap(),2);assert_eq!(pit.pending,0);
    }
    fn io_exit(port:u16,write:bool,value:u64)->IoExit {io(port,1,write,value)}
    #[test] fn block_source_deassert_before_eoi_does_not_retrigger() {
        let bus=EarlyPlatform::default();let mut ioapic=crate::ioapic::IoApic::new();let mut edges=PitRouter::default();
        let mut cpus=vec![crate::lapic::LocalApic::new(0)];cpus[0].write(0xf0,0x1ff).unwrap();route(&mut ioapic,5,0x8045);
        bus.route_ioapic(&mut ioapic,&cpus,&mut edges,true).unwrap();ioapic.service(&mut cpus).unwrap();cpus[0].acknowledge(0x45).unwrap();
        assert!(cpus[0].in_service_level(0x45));bus.route_ioapic(&mut ioapic,&cpus,&mut edges,false).unwrap();
        cpus[0].eoi();ioapic.eoi(0x45);ioapic.service(&mut cpus).unwrap();assert_eq!(cpus[0].pending(),None);
    }
    #[test] fn chipset_reads_preserve_upper_rax_and_do_not_touch_uart() {
        let mut bus=EarlyPlatform::default();
        assert_eq!(bus.access(io(0xa1,1,false,0x123400),0).unwrap(),Some(0x1234ff));
        bus.access(io(0x70,1,true,0x0d),0).unwrap();
        assert_eq!(bus.access(io(0x71,1,false,0xab00),0).unwrap(),Some(0xab80));
        assert!(bus.uart.output.is_empty());assert_eq!(bus.pic.accesses,1);
    }
    #[test] fn absent_isa_dma_probes_never_expose_host_hardware() {
        let mut bus=EarlyPlatform::default();
        for port in [0x81,0x82,0x83,0x87,0x89,0x8a,0x8b,0x8f] {
            assert_eq!(bus.access(io(port,1,false,0x1200),0).unwrap(),Some(0x12ff));
            assert!(bus.access(io(port,1,true,0),0).is_err());
            assert!(bus.access(io(port,2,false,0),0).is_err());
        }
    }
    #[test] fn chipset_rejects_wide_io_and_unknown_ports() {
        let mut bus=EarlyPlatform::default();
        for port in [0x20,0x21,0xa0,0xa1,0x70,0x71,0x40,0x42,0x43,0x61] {
            for size in [2,4] {assert!(bus.access(io(port,size,true,0),0).is_err());}
        }
        assert_eq!(bus.pic.accesses,0);assert_eq!(bus.rtc.accesses,0);assert_eq!(bus.pit.accesses,0);
        assert!(bus.access(io(0x123,1,false,0),0).is_err());
    }
}
