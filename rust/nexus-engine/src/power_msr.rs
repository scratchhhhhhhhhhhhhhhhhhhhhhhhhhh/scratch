//! Inert compatibility registers for unhandled guest power MSRs.
//!
//! CPUID does not advertise power management. These per-vCPU latches do not
//! read or change host frequencies, turbo state, performance counters or clocks.
//! They only prevent old guest drivers from faulting on these three MSRs. This
//! is not a hardware P-state implementation and must not be used as one.
#[derive(Debug,Default)]
pub struct PowerMsrs {perf_status:u64,perf_ctl:u64,turbo_ratio:u64}
impl PowerMsrs {
    /// Return the synthetic value for recognized reads/writes. An unknown MSR
    /// remains an architectural fault at the call site.
    pub fn access(&mut self,number:u32,write:Option<u64>)->Option<u64> {
        let target=match number {
            0x198=>&mut self.perf_status,
            0x199=>&mut self.perf_ctl,
            0x1ad=>&mut self.turbo_ratio,
            _=>return None,
        };
        if let Some(value)=write {*target=value;}
        Some(*target)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn inert_latches_are_isolated_per_cpu_and_per_register() {
        let mut a=PowerMsrs::default();let mut b=PowerMsrs::default();
        for (msr,value) in [(0x198,0x1122334455667788),(0x199,0x8877665544332211),(0x1ad,0xdeadbeef12345678)] {
            assert_eq!(a.access(msr,None),Some(0));
            assert_eq!(a.access(msr,Some(value)),Some(value));
            assert_eq!(a.access(msr,None),Some(value));
            assert_eq!(b.access(msr,None),Some(0));
        }
        assert_eq!(a.access(0x3b,Some(7)),None); // never fake TSC adjust
        assert_eq!(b.access(0xffffffff,None),None);
        b=PowerMsrs::default();assert_eq!(b.access(0x199,None),Some(0));
    }
}
