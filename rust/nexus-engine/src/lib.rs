//! Independent engine foundation. Does not use or launch QEMU.
//! Android boot and accelerated guest graphics are not implemented yet.
pub mod image;
pub mod ata;
pub mod overlay;
pub mod guest_memory;
pub mod virtqueue;
pub mod virtio_block;
pub mod virtio_net;
pub mod virtio_net_mmio;
pub mod virtio_audio;
pub mod virtio_audio_mmio;
pub mod virtio_mmio;
pub mod virtio_gpu;
pub mod virtio_gpu_2d;
pub mod virtio_gpu_mmio;
pub mod virtio_input;
pub mod virtio_input_mmio;
#[cfg(test)]
mod virtio_mmio_tests;
pub mod gpio;
pub mod i2c;
pub mod spi;
pub mod kernel;
pub mod framebuffer;
pub mod live_scanout_capture;
pub mod uart;
pub mod pit;
pub mod pit0;
pub mod pic;
pub mod rtc;
pub mod platform;
pub mod pci;
pub mod timing;
pub mod cpu;
pub mod boot;
pub mod io;
pub mod i8042;
pub mod whp;
pub mod clock_trace;

#[cfg(all(windows,not(target_arch="x86_64")))]
compile_error!("The direct WHP engine currently supports Windows x64 only");

#[cfg(test)]
mod virtio_block_tests;

pub mod player;
pub mod graphics;
pub mod bridge;
pub mod sha256;

pub mod tsc;
pub mod power_msr;
pub mod smp_halt;

pub mod topology;

pub mod lapic;

pub mod ioapic;

pub mod firmware;
