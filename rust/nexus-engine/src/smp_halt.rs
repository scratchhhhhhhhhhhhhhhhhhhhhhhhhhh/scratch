//! AP CLI/HLT classification uses the stop state recorded when observed, not
//! a later worker join state. A concurrent stop is not evidence of guest health.
pub fn ap_halt(cpu:u32,stop_observed:bool,os:bool)->Result<bool,String> {
    if stop_observed {Ok(true)}
    else if os {Err(format!("AP CPU{cpu} unexpected exit 0x8 before VM stop"))}
    else {Ok(false)}
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn late_stop_cannot_reclassify_an_earlier_halt() {
        let observation=false;
        let _stop_at_join=true;
        assert!(ap_halt(2,observation,true).unwrap_err().contains("before VM stop"));
        assert!(ap_halt(2,true,true).unwrap());
        assert!(!ap_halt(2,false,false).unwrap());
    }
}
