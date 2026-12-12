//! 24-input IOAPIC: fixed delivery, physical/flat logical destinations.
//! Remote IRR prevents level redelivery until the destination EOIs.
use crate::lapic::{LocalApic,send_fixed,send_fixed_logical};
pub struct IoApic {select:u8,id:u8,entries:[u64;24],lines:[bool;24],edges:[bool;24],owners:[u8;24],vectors:[u8;24],deliveries:[u64;24],delivery_targets:[[u64;8];24],edge_collisions:[u64;24]}
impl Default for IoApic {fn default()->Self {Self::new()}}
impl IoApic {
    pub fn new()->Self {Self{select:0,id:0,entries:[1<<16;24],lines:[false;24],edges:[false;24],owners:[0;24],vectors:[0;24],deliveries:[0;24],delivery_targets:[[0;8];24],edge_collisions:[0;24]}}
    pub fn delivery_count(&self,pin:usize)->Result<u64,String> {self.deliveries.get(pin).copied().ok_or_else(||"Invalid IOAPIC input".into())}
    /// IOAPIC requests queued by target. This is not a guest handler count.
    pub fn target_delivery_count(&self,pin:usize,cpu:usize)->Option<u64> {
        self.delivery_targets.get(pin).and_then(|row|row.get(cpu)).copied()
    }
    /// Number of selected destination IRRs already set at edge delivery. This
    /// is separate from PIT poll coalescing and counts destinations, not IRQs.
    pub fn edge_collisions(&self,pin:usize)->Result<u64,String> {self.edge_collisions.get(pin).copied().ok_or_else(||"Invalid IOAPIC input".into())}
    /// An unmasked, active-high fixed/lowest-priority edge route. Resolve
    /// destinations exactly as service() does, and do not send another pulse
    /// until every selected IRR bit is clear. A disabled target is not yet a
    /// clock receiver and must not accumulate catch-up debt.
    pub fn pit_edge_route(&self,cpus:&[LocalApic])->Option<(u64,bool)> {
        let e=self.entries[2];
        if e&((1<<16)|(1<<15)|(1<<13))!=0 || (e as u8)<16 || (e&0x700)>0x100 {return None;}
        let dest=(e>>56) as u8;let logical=e&(1<<11)!=0;
        let mut selected=Vec::new();
        for (index,cpu) in cpus.iter().enumerate() {
            let identity=if logical {((cpu.read(0xd0).ok()?>>24) as u8)&dest!=0}
                         else {((cpu.read(0x20).ok()?>>24) as u8)==dest};
            if identity {selected.push(index);}
        }
        if selected.is_empty() {return None;}
        if e&0x700==0x100 {
            let best=*selected.iter().min_by_key(|&&index|cpus[index].read(0xa0).unwrap_or(u32::MAX))?;
            selected.clear();selected.push(best);
        }
        if selected.iter().any(|&index|cpus[index].read(0xf0).unwrap_or(0)&0x100==0) {return None;}
        Some((e,self.owners[2]==0&&!self.edges[2]&&selected.iter().all(|&index|!cpus[index].edge_pending(e as u8))))
    }
    pub fn pit_masked(&self)->bool {self.entries[2]&(1<<16)!=0}
    pub fn redirection_entry(&self,pin:usize)->Option<u64> {self.entries.get(pin).copied()}
    /// Electrical/IRR bookkeeping snapshot, not proof of when delivery occurred.
    pub fn diagnostic_line(&self,pin:usize)->Option<(bool,bool,u8,u8)> {
        (pin<24).then(||(self.lines[pin],self.edges[pin],self.owners[pin],self.vectors[pin]))
    }
    pub fn read(&self,offset:u32)->Result<u32,String> {
        match offset {0=>Ok(u32::from(self.select)),0x10=>match self.select {
            0=>Ok(u32::from(self.id)<<24),1=>Ok(0x00170011),2=>Ok(u32::from(self.id)<<24),
            0x10..=0x3f=>{let n=usize::from((self.select-0x10)/2);let shift=(self.select%2)*32;
                let value=self.entries[n]|if self.owners[n]!=0 {1<<14} else {0};Ok((value>>shift) as u32)},
            _=>Err("Unsupported IOAPIC register".into())},_=>Err("Invalid IOAPIC MMIO offset".into())}
    }
    pub fn write(&mut self,offset:u32,value:u32)->Result<(),String> {
        match offset {
            0 if value<=255=>{self.select=value as u8;Ok(())},
            0x10=>match self.select {
                0=>{self.id=(value>>24) as u8&15;Ok(())},
                0x10..=0x3f=>{let n=usize::from((self.select-0x10)/2);let previous=self.entries[n];
                    if self.select%2==1 {self.entries[n]=(self.entries[n]&0xffffffff)|(u64::from(value&0xff000000)<<32);}
                    else {
                        // Fixed and lowest-priority are supported; active NMI/ExtINT are not.
                        if (value&0x700>0x100&&value&(1<<16)==0)||value&!0x1efff!=0 {return Err(format!("Unsupported IOAPIC delivery mode/reserved bits: reg=0x{:x} value=0x{value:x}",self.select));}
                        if value&255<16&&value&(1<<16)==0 {return Err("Invalid IOAPIC fixed vector".into());}
                        self.entries[n]=(self.entries[n]&!0xffffffff)|u64::from(value&0x1afff);
                    }
                    // A PIT edge not yet accepted by service belongs to the
                    // old redirection. Never resurrect it after a route/mask
                    // change; already delivered LAPIC IRR/ISR is unaffected.
                    if n==2&&previous!=self.entries[n] {self.edges[n]=false;}
                    Ok(())},
                _=>Err("Read-only or unsupported IOAPIC register".into())},
            _=>Err("Invalid IOAPIC MMIO write".into())}
    }
    /// Input is an electrical level; polarity bit determines active state.
    pub fn set_line(&mut self,pin:usize,high:bool)->Result<(),String> {
        if pin>=24 {return Err("Invalid IOAPIC input".into());}
        let low=self.entries[pin]&(1<<13)!=0;
        let was=self.lines[pin]^low;let active=high^low;
        if active&&!was {self.edges[pin]=true;}
        self.lines[pin]=high;Ok(())
    }
    pub fn service(&mut self,cpus:&mut [LocalApic])->Result<(),String> {
        if cpus.len()>8 {return Err("IOAPIC supports at most eight destinations".into());}
        for pin in 0..24 {
            let e=self.entries[pin];let level=e&(1<<15)!=0;
            let active=self.lines[pin]^(e&(1<<13)!=0);
            if e&(1<<16)!=0||self.owners[pin]!=0||if level {!active} else {!self.edges[pin]} {continue;}
            let destination=(e>>56) as u8;let logical=e&(1<<11)!=0;
            let mut owners=0;
            for (index,cpu) in cpus.iter().enumerate() {
                let selected=if logical {(cpu.read(0xd0)?>>24) as u8&destination!=0} else {(cpu.read(0x20)?>>24) as u8==destination};
                if selected {owners|=1<<index;}
            }
            if owners==0 {continue;}
            if e&0x700==0x100 {
                let mut best=None;
                for (index,cpu) in cpus.iter().enumerate() {if owners&(1<<index)!=0 {
                    let priority=cpu.read(0xa0)?;
                    if best.is_none_or(|(_,p)|priority<p) {best=Some((index,priority));}
                }}
                owners=1<<best.ok_or("Lowest-priority route has no destination")?.0;
            } else if e&0x700!=0 {return Err("Unsupported active IOAPIC delivery mode".into());}
            if !level {
                for (index,cpu) in cpus.iter().enumerate() {
                    if owners&(1<<index)!=0 && cpu.edge_pending(e as u8) {
                        self.edge_collisions[pin]=self.edge_collisions[pin].saturating_add(1);
                    }
                }
            }
            if level||e&0x700==0x100 {
                for (index,cpu) in cpus.iter_mut().enumerate() {if owners&(1<<index)!=0 {if level {cpu.request_level(e as u8)?;} else {cpu.request_edge(e as u8)?;}}}
            } else if logical {send_fixed_logical(cpus,0,destination,0,e as u8)?;} else {send_fixed(cpus,0,destination,0,e as u8)?;}
            for (index,count) in self.delivery_targets[pin].iter_mut().enumerate().take(cpus.len()) {
                if owners&(1<<index)!=0 {*count=count.saturating_add(1);}
            }
            self.deliveries[pin]=self.deliveries[pin].saturating_add(1);
            self.edges[pin]=false;if level {self.owners[pin]=owners;self.vectors[pin]=e as u8;}
        }Ok(())
    }
    /// Bus EOI carries a vector, not a destination ownership acknowledgement.
    /// Match the vector captured at delivery, even if software rewrote the route.
    pub fn eoi(&mut self,vector:u8) {
        for pin in 0..24 {if self.vectors[pin]==vector {self.owners[pin]=0;}}
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn reg(io:&mut IoApic,r:u8,v:u32) {io.write(0,u32::from(r)).unwrap();io.write(0x10,v).unwrap();}
    fn cpus()->Vec<LocalApic> {(0..2).map(|i|{let mut c=LocalApic::new(i);c.write(0xf0,0x1ff).unwrap();c}).collect()}
    #[test] fn pit_route_tracks_logical_lowest_priority_destination() {
        let mut io=IoApic::new();let mut c=cpus();
        c[0].write(0xd0,1<<24).unwrap();c[1].write(0xd0,2<<24).unwrap();c[0].write(0x80,0x50).unwrap();
        reg(&mut io,0x15,3<<24);reg(&mut io,0x14,0x941);
        assert!(io.pit_edge_route(&c).unwrap().1);
        io.set_line(2,true).unwrap();io.set_line(2,false).unwrap();io.service(&mut c).unwrap();
        assert_eq!(c[1].pending(),Some(0x41));assert!(!io.pit_edge_route(&c).unwrap().1);
        c[1].acknowledge(0x41).unwrap();assert!(io.pit_edge_route(&c).unwrap().1);
    }
    #[test] fn pit_unserviced_edge_is_discarded_on_mask_or_route_change() {
        let mut io=IoApic::new();let mut c=cpus();reg(&mut io,0x14,0x41);
        io.set_line(2,true).unwrap();io.set_line(2,false).unwrap();
        reg(&mut io,0x14,0x10041);reg(&mut io,0x14,0x41);io.service(&mut c).unwrap();
        assert_eq!(c[0].pending(),None);assert_eq!(io.delivery_count(2).unwrap(),0);
        io.set_line(2,true).unwrap();io.set_line(2,false).unwrap();reg(&mut io,0x14,0x42);io.service(&mut c).unwrap();
        assert_eq!(c[0].pending(),None);assert_eq!(io.delivery_count(2).unwrap(),0);
        io.set_line(2,true).unwrap();io.set_line(2,false).unwrap();io.service(&mut c).unwrap();
        assert_eq!(c[0].pending(),Some(0x42));assert_eq!(io.delivery_count(2).unwrap(),1);
    }
    #[test] fn irq_targets_track_all_apic_destinations_not_just_cpu0() {
        let mut io=IoApic::new();
        let mut c:Vec<_>=(0..4).map(|i|{let mut c=LocalApic::new(i);c.write(0xf0,0x1ff).unwrap();c}).collect();
        for (pin,target) in [(3u8,1u8),(5,2),(7,3),(9,3)] {
            let vector=0x40+pin;
            reg(&mut io,0x11+2*pin,u32::from(target)<<24);reg(&mut io,0x10+2*pin,u32::from(vector));
            io.set_line(pin as usize,true).unwrap();io.service(&mut c).unwrap();
            for cpu in 0..4 {assert_eq!(io.target_delivery_count(pin as usize,cpu),Some(u64::from(cpu==usize::from(target))));}
            assert_eq!(c[target as usize].pending(),Some(vector));
            c[target as usize].acknowledge(vector).unwrap();c[target as usize].eoi();io.set_line(pin as usize,false).unwrap();
        }
        assert_eq!(io.target_delivery_count(24,0),None);assert_eq!(io.target_delivery_count(0,8),None);
    }
    #[test] fn com2_and_block_edge_irqs_follow_ap_destination_not_bsp() {
        let mut io=IoApic::new();let mut c=cpus();
        for (pin,vector) in [(3u8,0x43u8),(5,0x45)] {
            reg(&mut io,0x11+2*pin,1<<24);reg(&mut io,0x10+2*pin,u32::from(vector));
            io.set_line(pin as usize,true).unwrap();io.service(&mut c).unwrap();
            assert_eq!(c[0].pending(),None);assert_eq!(c[1].pending(),Some(vector));
            assert_eq!(io.delivery_count(pin as usize).unwrap(),1);
            c[1].acknowledge(vector).unwrap();io.set_line(pin as usize,false).unwrap();c[1].eoi();
        }
    }
    #[test] fn edge_collision_counts_pending_irr_not_in_service() {
        let mut io=IoApic::new();let mut c=cpus();reg(&mut io,0x14,0x41);
        for _ in 0..2 {io.set_line(2,true).unwrap();io.set_line(2,false).unwrap();io.service(&mut c).unwrap();}
        assert_eq!(io.delivery_count(2).unwrap(),2);assert_eq!(io.edge_collisions(2).unwrap(),1);
        c[0].acknowledge(0x41).unwrap(); // ISR alone is not an IRR collision
        io.set_line(2,true).unwrap();io.set_line(2,false).unwrap();io.service(&mut c).unwrap();
        assert_eq!(io.edge_collisions(2).unwrap(),1);
        io.set_line(2,true).unwrap();io.set_line(2,false).unwrap();io.service(&mut c).unwrap();
        assert_eq!(io.edge_collisions(2).unwrap(),2);
        assert!(io.edge_collisions(24).is_err());
    }
    #[test] fn level_remote_irr_eoi_reassert_and_mask() {
        let mut io=IoApic::new();let mut c=cpus();reg(&mut io,0x11,1<<24);reg(&mut io,0x10,0x8041);
        io.set_line(0,true).unwrap();io.service(&mut c).unwrap();assert_eq!(c[0].pending(),None);assert_eq!(c[1].pending(),Some(0x41));
        assert_ne!(io.read(0x10).unwrap()&(1<<14),0);
        c[1].acknowledge(0x41).unwrap();io.service(&mut c).unwrap();c[1].eoi();
        io.eoi(0x42);io.service(&mut c).unwrap();assert_eq!(c[1].pending(),None);
        io.eoi(0x41);io.service(&mut c).unwrap();assert_eq!(c[1].pending(),Some(0x41));
        c[1].acknowledge(0x41).unwrap();io.set_line(0,false).unwrap();c[1].eoi();io.eoi(0x41);io.service(&mut c).unwrap();assert_eq!(c[1].pending(),None);
        reg(&mut io,0x10,0x18041);io.set_line(0,true).unwrap();io.service(&mut c).unwrap();assert_eq!(c[1].pending(),None);
        reg(&mut io,0x10,0x8041);io.service(&mut c).unwrap();assert_eq!(c[1].pending(),Some(0x41));
    }
    #[test] fn lowest_priority_selects_one_logical_destination_by_ppr() {
        let mut io=IoApic::new();let mut c=cpus();
        c[0].write(0xd0,1<<24).unwrap();c[1].write(0xd0,2<<24).unwrap();c[0].write(0x80,0x50).unwrap();
        reg(&mut io,0x11,3<<24);reg(&mut io,0x10,0x8940);
        io.set_line(0,true).unwrap();io.service(&mut c).unwrap();assert_eq!(c[0].pending(),None);assert_eq!(c[1].pending(),Some(0x40));
        c[1].acknowledge(0x40).unwrap();io.set_line(0,false).unwrap();c[1].eoi();io.eoi(0x40);
        c[0].write(0x80,0).unwrap();c[1].write(0x80,0x60).unwrap();io.set_line(0,true).unwrap();io.service(&mut c).unwrap();
        assert_eq!(c[0].pending(),Some(0x40));assert_eq!(c[1].pending(),None);
    }
    #[test] fn reprogramming_preserves_inflight_eoi_vector() {
        let mut io=IoApic::new();let mut c=cpus();reg(&mut io,0x10,0x8040);
        io.set_line(0,true).unwrap();io.service(&mut c).unwrap();
        c[0].acknowledge(0x40).unwrap();assert!(c[0].in_service_level(0x40));
        assert_eq!(c[0].read(0x1a0).unwrap(),1);
        reg(&mut io,0x10,0x8041);io.eoi(0x41);io.service(&mut c).unwrap();assert_eq!(c[0].pending(),None);
        c[0].eoi();assert_eq!(c[0].read(0x1a0).unwrap(),0);
        io.eoi(0x40);io.service(&mut c).unwrap();assert_eq!(c[0].pending(),Some(0x41));
    }
    #[test] fn edge_logical_polarity_and_validation() {
        let mut io=IoApic::new();let mut c=cpus();c[1].write(0xd0,2<<24).unwrap();
        reg(&mut io,0x11,2<<24);reg(&mut io,0x10,0x2842); // active-low logical edge
        io.set_line(0,true).unwrap();io.set_line(0,false).unwrap();io.service(&mut c).unwrap();assert_eq!(c[1].pending(),Some(0x42));
        c[1].acknowledge(0x42).unwrap();c[1].eoi();io.service(&mut c).unwrap();assert_eq!(c[1].pending(),None);
        assert!(io.write(0x10,0x242).is_err());assert!(io.set_line(24,true).is_err());assert!(io.read(4).is_err());
        io.write(0,1).unwrap();assert_eq!(io.read(0x10).unwrap(),0x170011);
    }
}
