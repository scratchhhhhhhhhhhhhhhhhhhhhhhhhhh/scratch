//! CPUID.15H ratio from the hypervisor's actual processor clock frequency.
//! Do not substitute host nominal/max CPU MHz or host wall-clock measurements.
#[repr(C)]
#[derive(Debug,PartialEq)]
pub struct CpuidResult {pub function:u32,pub reserved:[u32;3],pub eax:u32,pub ebx:u32,pub ecx:u32,pub edx:u32}
pub fn frequency_leaf(hz:u64)->Result<CpuidResult,String> {
    if !(1_000_000..=20_000_000_000).contains(&hz) {return Err("WHP processor clock frequency outside supported range".into());}
    // CPUID TSC Hz = crystal Hz * EBX / EAX. Reduce the rational exactly.
    let crystal=100_000_000u64;
    let (mut a,mut b)=(hz,crystal);while b!=0 {let r=a%b;a=b;b=r;}
    let numerator=u32::try_from(hz/a).map_err(|_|"WHP clock ratio exceeds CPUID register size")?;
    Ok(CpuidResult{function:0x15,reserved:[0;3],eax:(crystal/a) as u32,ebx:numerator,ecx:crystal as u32,edx:0})
}
/// Extend an older basic CPUID range only with explicit zero-feature leaves.
/// Otherwise undefined leaves may alias the native maximum and invent features.
pub fn frequency_leaves(hz:u64,native:[u32;4])->Result<Vec<CpuidResult>,String> {
    let mut leaves=vec![frequency_leaf(hz)?];
    if native[0]<0x15 {
        leaves.push(CpuidResult{function:0,reserved:[0;3],eax:0x15,ebx:native[1],ecx:native[2],edx:native[3]});
        for function in native[0]+1..0x15 {
            leaves.push(CpuidResult{function,reserved:[0;3],eax:0,ebx:0,ecx:0,edx:0});
        }
    }
    Ok(leaves)
}
/// VMware-compatible frequency leaf layout under our own vendor signature.
/// No VMware/KVM/Hyper-V interfaces are advertised or implied. The values
/// report this partition's WHP rate (rounded down to kHz) and software LAPIC
/// bus rate; they do not assert invariant TSC or migration safety.
pub fn hypervisor_frequency_leaves(hz:u64)->Result<Vec<CpuidResult>,String> {
    frequency_leaf(hz)?;
    let khz=u32::try_from(hz/1000).map_err(|_|"TSC kHz exceeds CPUID register size")?;
    let entry=|function,eax,ebx,ecx,edx|CpuidResult{function,reserved:[0;3],eax,ebx,ecx,edx};
    let mut leaves=vec![entry(0x40000000,0x40000010,u32::from_le_bytes(*b"Nexu"),u32::from_le_bytes(*b"sNex"),u32::from_le_bytes(*b"usVM"))];
    for function in 0x40000001..0x40000010 {leaves.push(entry(function,0,0,0,0));}
    // LAPIC is a software 100 MHz bus (10ns per undivided count).
    leaves.push(entry(0x40000010,khz,100_000,0,0));Ok(leaves)
}
/// Architectural IA32_TSC_ADJUST arithmetic. The backend TSC update must
/// succeed before committing the latch; all arithmetic wraps at 64 bits.
#[derive(Debug,Default,Clone,Copy,PartialEq,Eq)]
pub struct Adjust {value:u64}
impl Adjust {
    pub fn value(self)->u64 {self.value}
    pub fn write_adjust(&mut self,current_tsc:u64,new:u64,apply:impl FnOnce(u64)->Result<(),String>)->Result<(),String> {
        let next=current_tsc.wrapping_add(new.wrapping_sub(self.value));
        apply(next)?;self.value=new;Ok(())
    }
    pub fn write_tsc(&mut self,current_tsc:u64,new:u64,apply:impl FnOnce(u64)->Result<(),String>)->Result<(),String> {
        let adjusted=self.value.wrapping_add(new.wrapping_sub(current_tsc));
        apply(new)?;self.value=adjusted;Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn adjust_and_tsc_writes_are_modular_and_transactional() {
        let mut a=Adjust::default();let mut b=Adjust::default();let mut actual=100u64;
        a.write_adjust(actual,30,|v|{actual=v;Ok(())}).unwrap();assert_eq!((a.value(),actual),(30,130));
        a.write_adjust(actual,5,|v|{actual=v;Ok(())}).unwrap();assert_eq!((a.value(),actual),(5,105));
        a.write_tsc(actual,90,|v|{actual=v;Ok(())}).unwrap();assert_eq!((a.value(),actual),(u64::MAX-9,90));
        assert!(a.write_adjust(actual,0,|_|Err("backend rejected write".into())).is_err());
        assert_eq!((a.value(),actual),(u64::MAX-9,90));assert_eq!(b.value(),0);
        b.write_adjust(u64::MAX,2,|v|{assert_eq!(v,1);Ok(())}).unwrap();assert_eq!(b.value(),2);
    }
    #[test] fn exact_clock_ratios_not_nominal_cpu_mhz() {
        assert_eq!(std::mem::size_of::<CpuidResult>(),32);
        for hz in [1_000_000,999_999_937,2_400_000_000,2_600_000_000,3_579_545_000,20_000_000_000] {
            let leaf=frequency_leaf(hz).unwrap();assert_eq!(leaf.function,0x15);
            assert_eq!(u64::from(leaf.ecx)*u64::from(leaf.ebx)/u64::from(leaf.eax),hz);
            assert_eq!((leaf.reserved,leaf.edx),([0;3],0));
        }
    }
    #[test] fn old_cpuid_ranges_are_extended_without_inventing_features() {
        let leaves=frequency_leaves(2_600_000_000,[0xd,1,2,3]).unwrap();
        assert_eq!(leaves.len(),9);assert_eq!(leaves[1].function,0);
        assert_eq!((leaves[1].eax,leaves[1].ebx,leaves[1].ecx,leaves[1].edx),(0x15,1,2,3));
        for (n,leaf) in leaves[2..].iter().enumerate() {
            assert_eq!(leaf.function,0xe+n as u32);assert_eq!((leaf.eax,leaf.ebx,leaf.ecx,leaf.edx),(0,0,0,0));
        }
        assert_eq!(frequency_leaves(2_600_000_000,[0x20,1,2,3]).unwrap().len(),1);
    }
    #[test] fn hypervisor_leaf_has_consistent_vendor_and_bus_rate() {
        let leaves=hypervisor_frequency_leaves(2_445_422_833).unwrap();
        assert_eq!(leaves.len(),17);assert_eq!(leaves[0].eax,0x40000010);
        assert_eq!([leaves[0].ebx.to_le_bytes(),leaves[0].ecx.to_le_bytes(),leaves[0].edx.to_le_bytes()].concat(),b"NexusNexusVM");
        assert!(leaves[1..16].iter().all(|l|[l.eax,l.ebx,l.ecx,l.edx]==[0;4]));
        assert_eq!((leaves[16].function,leaves[16].eax,leaves[16].ebx,leaves[16].ecx,leaves[16].edx),(0x40000010,2_445_422,100_000,0,0));
        assert!(hypervisor_frequency_leaves(0).is_err());
    }
    #[test] fn invalid_or_unrepresentable_clocks_are_not_silently_rounded() {
        for hz in [0,999_999,20_000_000_001,u64::MAX,9_999_999_967] {assert!(frequency_leaf(hz).is_err());}
    }
}
