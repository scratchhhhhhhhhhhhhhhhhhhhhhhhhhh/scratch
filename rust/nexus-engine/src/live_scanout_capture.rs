//! Opt-in continuous polling of the already published host-owned scanout.
//! This is diagnostic evidence, not proof that a desktop was presented.
use std::{path::PathBuf, sync::{Arc, atomic::{AtomicBool, Ordering}, mpsc}, thread::{self, JoinHandle}, time::Duration};

pub struct LiveCapture {
    alive: Arc<AtomicBool>,
    stop: mpsc::Sender<()>,
    worker: Option<JoinHandle<()>>,
}

impl LiveCapture {
    pub fn start(shared: crate::virtio_gpu::SharedScanout, request: PathBuf, output: PathBuf, status: PathBuf) -> Self {
        Self::start_with_interval(shared, request, output, status, Duration::from_secs(2))
    }

    fn start_with_interval(shared: crate::virtio_gpu::SharedScanout, request: PathBuf, output: PathBuf, status: PathBuf, interval: Duration) -> Self {
        let alive = Arc::new(AtomicBool::new(true));
        let running = alive.clone();
        let (stop, rx) = mpsc::channel();
        let worker = thread::spawn(move || {
            loop {
                match rx.recv_timeout(Duration::from_millis(100)) {
                    Ok(()) | Err(mpsc::RecvTimeoutError::Disconnected) => break,
                    Err(mpsc::RecvTimeoutError::Timeout) => {}
                }
                if !request.is_file() { continue; }
                // Samples are published by rename only after the full PPM is
                // flushed, so a host reader cannot mistake a partial frame for
                // evidence. No legacy framebuffer fallback is permitted.
                let started = std::time::Instant::now();
                let mut index = 0u64;
                loop {
                    if !running.load(Ordering::Acquire) { break; }
                    let snapshot = shared.lock().ok().and_then(|guard| guard.clone());
                    let sampled_ms = started.elapsed().as_millis();
                    let path = if index == 0 {output.clone()} else {
                        output.with_file_name(format!("{}-{:02}.ppm",
                            output.file_stem().unwrap_or_default().to_string_lossy(), index))
                    };
                    let partial = path.with_extension("ppm.partial");
                    let result = match snapshot {
                        None => Err("no active scanout snapshot".to_string()),
                        Some(frame) => std::fs::OpenOptions::new().write(true).create_new(true).open(&partial)
                            .map_err(|e| e.to_string())
                            .and_then(|mut file| crate::framebuffer::write_gpu_capture(&mut file, &frame))
                            .and_then(|_| std::fs::rename(&partial, &path).map_err(|e| e.to_string())),
                    };
                    let message = match result { Ok(()) => format!("captured index={index} elapsed_ms={sampled_ms}\n"), Err(e) => format!("unavailable index={index} elapsed_ms={sampled_ms}: {e}\n") };
                    eprintln!("NATIVE_LIVE_SCANOUT_SAMPLE {message}");
                    if let Err(e) = std::fs::write(&status, message) { eprintln!("NATIVE_LIVE_SCANOUT_STATUS_ERROR {e}"); }
                    index += 1;
                    let next = interval.saturating_mul(index.min(u64::from(u32::MAX)) as u32);
                    let wait = next.saturating_sub(started.elapsed());
                    match rx.recv_timeout(wait) {
                        Ok(()) | Err(mpsc::RecvTimeoutError::Disconnected) => break,
                        Err(mpsc::RecvTimeoutError::Timeout) => {}
                    }
                }
                break;
            }
        });
        Self { alive, stop, worker: Some(worker) }
    }
}

impl Drop for LiveCapture {
    fn drop(&mut self) {
        self.alive.store(false, Ordering::Release);
        let _ = self.stop.send(());
        if let Some(worker) = self.worker.take() {
            if worker.join().is_err() { eprintln!("NATIVE_LIVE_SCANOUT_WORKER_PANIC"); }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::virtio_gpu::{Surface, FORMAT_XRGB8888};
    use std::{fs, sync::Mutex, time::{SystemTime, UNIX_EPOCH}};

    #[test]
    fn missing_scanout_never_fabricates_a_frame() {
        let dir = std::env::temp_dir().join(format!("nexus-live-empty-{}-{}", std::process::id(), SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir(&dir).unwrap();
        let request = dir.join("request"); let output = dir.join("frame.ppm"); let status = dir.join("status");
        let shared = Arc::new(Mutex::new(None));
        let capture = LiveCapture::start(shared, request.clone(), output.clone(), status.clone());
        fs::write(request, b"capture").unwrap();
        for _ in 0..100 { if status.exists() { break; } thread::sleep(Duration::from_millis(20)); }
        assert!(fs::read_to_string(&status).unwrap().contains("no active scanout"));
        assert!(!output.exists());
        drop(capture); fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn polling_captures_new_frames_and_stops_on_drop() {
        let dir = std::env::temp_dir().join(format!("nexus-live-poll-{}-{}", std::process::id(), SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir(&dir).unwrap();
        let request = dir.join("request"); let output = dir.join("frame.ppm"); let status = dir.join("status");
        let surface = Surface::allocate(1, 1, FORMAT_XRGB8888, 4).unwrap();
        let shared = Arc::new(Mutex::new(Some(surface)));
        let capture = LiveCapture::start_with_interval(shared.clone(), request.clone(), output.clone(), status, Duration::from_millis(150));
        fs::write(request, b"capture").unwrap();
        for _ in 0..100 { if output.exists() { break; } thread::sleep(Duration::from_millis(20)); }
        assert_eq!(fs::read(&output).unwrap(), b"P6\n1 1\n255\n\0\0\0");
        shared.lock().unwrap().as_mut().unwrap().data.copy_from_slice(&[3, 2, 1, 0]);
        let second = dir.join("frame-01.ppm");
        for _ in 0..200 { if second.exists() { break; } thread::sleep(Duration::from_millis(20)); }
        assert_eq!(fs::read(second).unwrap(), b"P6\n1 1\n255\n\x01\x02\x03");
        let later = dir.join("frame-16.ppm");
        for _ in 0..200 { if later.exists() { break; } thread::sleep(Duration::from_millis(20)); }
        assert!(later.exists(), "capture must continue beyond the old 16-sample limit");
        let before = std::time::Instant::now();
        drop(capture);
        assert!(before.elapsed() < Duration::from_secs(1));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn capture_waits_for_request_and_preserves_geometry_and_pixels() {
        let dir = std::env::temp_dir().join(format!("nexus-live-{}-{}", std::process::id(), SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir(&dir).unwrap();
        let request = dir.join("request"); let output = dir.join("frame.ppm"); let status = dir.join("status");
        let mut surface = Surface::allocate(2, 1, FORMAT_XRGB8888, 8).unwrap();
        surface.data.copy_from_slice(&[3, 2, 1, 0, 0, 0, 0, 0]);
        let shared = Arc::new(Mutex::new(Some(surface)));
        let capture = LiveCapture::start(shared, request.clone(), output.clone(), status.clone());
        assert!(!output.exists());
        fs::write(request, b"capture").unwrap();
        for _ in 0..100 { if status.exists() { break; } thread::sleep(Duration::from_millis(20)); }
        assert!(fs::read_to_string(&status).unwrap().starts_with("captured index=0 elapsed_ms="));
        assert_eq!(fs::read(&output).unwrap(), b"P6\n2 1\n255\n\x01\x02\x03\x00\x00\x00");
        drop(capture); fs::remove_dir_all(dir).unwrap();
    }
}
