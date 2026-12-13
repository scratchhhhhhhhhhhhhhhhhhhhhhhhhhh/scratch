//! Opt-in one-shot capture of the already published host-owned scanout.
//! This is diagnostic evidence, not proof that a desktop was presented.
use std::{path::PathBuf, sync::{Arc, atomic::{AtomicBool, Ordering}, mpsc}, thread::{self, JoinHandle}, time::Duration};

pub struct LiveCapture {
    alive: Arc<AtomicBool>,
    stop: mpsc::Sender<()>,
    worker: Option<JoinHandle<()>>,
}

impl LiveCapture {
    pub fn start(shared: crate::virtio_gpu::SharedScanout, request: PathBuf, output: PathBuf, status: PathBuf) -> Self {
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
                // Clone while synchronized with the GPU publisher. Never use the
                // legacy framebuffer as a substitute for an absent scanout.
                let snapshot = shared.lock().ok().and_then(|guard| guard.clone());
                if !running.load(Ordering::Acquire) { break; }
                let result = match snapshot {
                    None => Err("no active scanout snapshot".to_string()),
                    Some(frame) => std::fs::OpenOptions::new().write(true).create_new(true).open(&output)
                        .map_err(|e| e.to_string())
                        .and_then(|mut file| crate::framebuffer::write_gpu_capture(&mut file, &frame)),
                };
                let message = match result { Ok(()) => "captured\n".to_string(), Err(e) => format!("unavailable: {e}\n") };
                if let Err(e) = std::fs::write(&status, message) { eprintln!("NATIVE_LIVE_SCANOUT_STATUS_ERROR {e}"); }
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
        assert_eq!(fs::read_to_string(&status).unwrap(), "captured\n");
        assert_eq!(fs::read(&output).unwrap(), b"P6\n2 1\n255\n\x01\x02\x03\x00\x00\x00");
        drop(capture); fs::remove_dir_all(dir).unwrap();
    }
}
