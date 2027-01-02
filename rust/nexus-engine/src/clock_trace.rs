//! Per-vCPU comparison of guest TSC against host monotonic time, sampled at
//! each LAPIC timer re-arm (TMICT write) and each timer delivery (vector 0xec).
//! Diagnostics only: nothing here changes guest-visible state.
use std::collections::BTreeMap;
use std::sync::{Mutex, OnceLock};
use std::time::Instant;

/// Samples kept per vCPU for the recent-window view. Whole-run figures use
/// the first and latest timer deliveries and do not depend on this size.
const RING: usize = 64;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Tmict,
    Timer,
}

#[derive(Clone, Copy, Debug)]
pub struct Sample {
    pub kind: Kind,
    pub tsc: Option<u64>,
    pub host_ns: u64,
    pub value: u32,
}

/// Kilohertz of guest TSC between two (tsc, host_ns) points. One cycle per
/// nanosecond is 1 GHz, which is 1e6 kHz.
pub fn rate_khz(tsc0: u64, ns0: u64, tsc1: u64, ns1: u64) -> Option<f64> {
    if ns1 <= ns0 || tsc1 < tsc0 {
        return None;
    }
    Some((tsc1 - tsc0) as f64 / (ns1 - ns0) as f64 * 1e6)
}

/// Host time origin shared by every vCPU, so host_ns values compare across CPUs.
fn epoch() -> Instant {
    static EPOCH: OnceLock<Instant> = OnceLock::new();
    *EPOCH.get_or_init(Instant::now)
}

fn host_ns_now() -> u64 {
    Instant::now().duration_since(epoch()).as_nanos().min(u128::from(u64::MAX)) as u64
}

pub struct ClockTrace {
    cpu: u32,
    ring: Vec<Sample>,
    next: usize,
    tmict: u64,
    timer: u64,
    tsc_failures: u64,
    first_timer: Option<(u64, u64)>,
    last_timer: Option<(u64, u64)>,
}

impl ClockTrace {
    pub fn new(cpu: u32) -> Self {
        Self {
            cpu,
            ring: Vec::with_capacity(RING),
            next: 0,
            tmict: 0,
            timer: 0,
            tsc_failures: 0,
            first_timer: None,
            last_timer: None,
        }
    }

    /// `tsc` is `None` when WHP refused the TSC read; the sample is still
    /// counted so a refusal shows up as a gap rather than a silent omission.
    pub fn record(&mut self, kind: Kind, tsc: Option<u64>, value: u32) {
        let host_ns = host_ns_now();
        match kind {
            Kind::Tmict => self.tmict += 1,
            Kind::Timer => self.timer += 1,
        }
        let sample = Sample { kind, tsc, host_ns, value };
        if self.ring.len() < RING {
            self.ring.push(sample);
        } else {
            self.ring[self.next] = sample;
        }
        self.next = (self.next + 1) % RING;
        match tsc {
            None => self.tsc_failures += 1,
            Some(t) if kind == Kind::Timer => {
                if self.first_timer.is_none() {
                    self.first_timer = Some((t, host_ns));
                }
                self.last_timer = Some((t, host_ns));
            }
            Some(_) => {}
        }
    }

    /// Whole-run rate: first timer delivery to the latest one on this vCPU.
    pub fn whole_run_khz(&self) -> Option<f64> {
        let (t0, n0) = self.first_timer?;
        let (t1, n1) = self.last_timer?;
        rate_khz(t0, n0, t1, n1)
    }

    /// Ring samples oldest first.
    fn ordered(&self) -> impl Iterator<Item = &Sample> {
        self.ring[self.next..].iter().chain(self.ring[..self.next].iter())
    }

    /// Consecutive timer-delivery rates inside the ring: (min, max) in kHz.
    pub fn window_min_max_khz(&self) -> Option<(f64, f64)> {
        let timers: Vec<(u64, u64)> = self
            .ordered()
            .filter(|s| s.kind == Kind::Timer)
            .filter_map(|s| s.tsc.map(|t| (t, s.host_ns)))
            .collect();
        let mut rates = timers.windows(2).filter_map(|w| rate_khz(w[0].0, w[0].1, w[1].0, w[1].1));
        let first = rates.next()?;
        Some(rates.fold((first, first), |(lo, hi), r| (lo.min(r), hi.max(r))))
    }

    /// The most recent `count` samples, oldest first, one line each.
    pub fn tail(&self, count: usize) -> Vec<String> {
        let all: Vec<&Sample> = self.ordered().collect();
        let start = all.len().saturating_sub(count);
        all[start..]
            .iter()
            .map(|s| {
                let tsc = match s.tsc {
                    Some(t) => format!("0x{t:x}"),
                    None => "refused".to_string(),
                };
                let kind = match s.kind {
                    Kind::Tmict => "tmict",
                    Kind::Timer => "timer",
                };
                format!(
                    "CLOCK_TRACE_SAMPLE cpu={} kind={kind} tsc={tsc} host_ns={} value=0x{:x}",
                    self.cpu, s.host_ns, s.value
                )
            })
            .collect()
    }

    pub fn summary(&self) -> String {
        let fmt = |v: Option<f64>| v.map_or("none".to_string(), |r| format!("{r:.1}"));
        let (lo, hi) = match self.window_min_max_khz() {
            Some((lo, hi)) => (Some(lo), Some(hi)),
            None => (None, None),
        };
        format!(
            "CLOCK_TRACE cpu={} tmict={} timer={} tsc_refused={} whole_run_khz={} window_min_khz={} window_max_khz={}",
            self.cpu,
            self.tmict,
            self.timer,
            self.tsc_failures,
            fmt(self.whole_run_khz()),
            fmt(lo),
            fmt(hi),
        )
    }
}

/// One trace per vCPU for the whole run. The run loop is re-entered every few
/// seconds, so a trace owned by one call would restart its counts each time.
static REGISTRY: OnceLock<Mutex<BTreeMap<u32, ClockTrace>>> = OnceLock::new();

fn registry() -> &'static Mutex<BTreeMap<u32, ClockTrace>> {
    REGISTRY.get_or_init(|| Mutex::new(BTreeMap::new()))
}

/// Records one sample for `cpu` in the run-wide trace.
pub fn record_sample(cpu: u32, kind: Kind, tsc: Option<u64>, value: u32) {
    if let Ok(mut map) = registry().lock() {
        map.entry(cpu).or_insert_with(|| ClockTrace::new(cpu)).record(kind, tsc, value);
    }
}

/// Summary and the last samples for every vCPU, for the end-of-run report.
pub fn report_all() -> Vec<String> {
    let Ok(map) = registry().lock() else {
        return vec!["CLOCK_TRACE unavailable=lock_poisoned".to_string()];
    };
    let mut lines = Vec::new();
    for trace in map.values() {
        lines.push(trace.summary());
        lines.extend(trace.tail(8));
    }
    lines
}

/// Names HRESULTs in the user-mode hypervisor facility (0x035) that WHP reports.
/// Codes follow the Windows SDK list; anything else is reported as unlisted.
pub fn hv_status_name(hr: u32) -> &'static str {
    match hr {
        0x0000_0000 => "S_OK",
        0xC035_0002 => "ERROR_HV_INVALID_HYPERCALL_CODE",
        0xC035_0003 => "ERROR_HV_INVALID_HYPERCALL_INPUT",
        0xC035_0004 => "ERROR_HV_INVALID_ALIGNMENT",
        0xC035_0005 => "ERROR_HV_INVALID_PARAMETER",
        0xC035_0006 => "ERROR_HV_ACCESS_DENIED",
        0xC035_0007 => "ERROR_HV_INVALID_PARTITION_STATE",
        0xC035_0011 => "ERROR_HV_INVALID_PORT_ID",
        0xC035_0012 => "ERROR_HV_INVALID_CONNECTION_ID",
        0xC035_1000 => "ERROR_HV_NOT_PRESENT",
        _ => "unlisted",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rate_is_cycles_per_nanosecond_in_khz() {
        // 2,445,407 cycles in 1 ms is 2.445407 GHz.
        let r = rate_khz(0, 0, 2_445_407_000, 1_000_000_000).unwrap();
        assert!((r - 2_445_407.0).abs() < 0.5, "{r}");
        assert!(rate_khz(10, 5, 9, 5).is_none());
        assert!(rate_khz(5, 10, 9, 20).is_some());
        assert!(rate_khz(9, 10, 5, 20).is_none());
    }

    #[test]
    fn whole_run_and_window_use_timer_deliveries_only() {
        let mut t = ClockTrace::new(2);
        for i in 0..200u64 {
            // TMICT samples carry a wrong TSC on purpose; they must not move the rate.
            t.record(Kind::Tmict, Some(i * 7), 15);
            t.record(Kind::Timer, Some(i * 1000), 0xec);
        }
        // Host time is the wall clock of the test, so the whole-run rate only
        // needs to be finite and positive; the window must stay in the ring.
        assert!(t.whole_run_khz().is_some_and(|r| r.is_finite() && r > 0.0));
        assert!(t.window_min_max_khz().is_some());
        assert_eq!(t.tail(100).len(), RING.min(100));
        assert!(t.summary().starts_with("CLOCK_TRACE cpu=2 tmict=200 timer=200 tsc_refused=0"));
    }

    #[test]
    fn refused_tsc_reads_are_counted_not_dropped() {
        let mut t = ClockTrace::new(0);
        t.record(Kind::Tmict, None, 15);
        t.record(Kind::Timer, None, 0xec);
        assert!(t.summary().contains("tsc_refused=2"));
        assert!(t.summary().contains("whole_run_khz=none"));
        assert!(t.tail(8)[1].contains("refused"));
    }

    #[test]
    fn invalid_parameter_is_named() {
        assert_eq!(hv_status_name(0xC035_0005), "ERROR_HV_INVALID_PARAMETER");
        assert_eq!(hv_status_name(0x0000_0000), "S_OK");
        assert_eq!(hv_status_name(0xC035_9999), "unlisted");
    }
}
