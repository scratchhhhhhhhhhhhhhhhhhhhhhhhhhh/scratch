"""Build the packaged `guest.zlag` image from the verified Linux 6.6 kernel artifacts.

Milestone 1 (Master Completion & Maximum-FPS Plan): package the verified Linux 6.6
kernel (virtio-blk, virtio-gpu, ext4, binder, ashmem) and its rootfs into a single
`guest.zlag` disk-container artifact that `nexus-engine` can boot directly.

The engine loads the bzImage directly from a file (no BIOS/disk boot for the kernel
itself); the `guest.zlag` packages the ext4 rootfs disk that the kernel attaches as
virtio-blk `/dev/vda`. This script:

  1. Reads the kernel build artifacts (bzImage, filesystem.ext4, kernel.config,
     SHA256SUMS.txt) produced by the `kernel` job.
  2. Builds the diagnostic initramfs (the init ELF that prints NEXUS_USERSPACE_READY)
     via tests/native_initramfs.py.
  3. Packages filesystem.ext4 into `guest.zlag` via `nexus-engine import-raw`.
  4. Verifies the container with `nexus-engine verify`.
  5. Writes `guest-zlag-manifest.json` with sha256 digests and the kernel feature
     set, so the checkpoint can prove it booted the packaged artifact.

This is a build/packaging step, NOT a boot test. The boot proof is the companion
checkpoint tests/native_guest_zlag_checkpoint.py.
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from native_initramfs import initramfs  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def notice(text: str) -> None:
    print("::notice::" + text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A"), flush=True)


def required_features(config: str) -> dict:
    """Extract the verified kernel feature set from the kernel.config."""
    features = {}
    for name in [
        "VIRTIO", "VIRTIO_MMIO", "VIRTIO_MMIO_CMDLINE_DEVICES", "VIRTIO_BLK",
        "DRM", "DRM_VIRTIO_GPU", "EXT4_FS", "FB", "FB_SIMPLE", "SYSFB_SIMPLEFB",
        "ANDROID_BINDER_IPC", "ASHMEM", "INPUT", "INPUT_EVDEV", "VIRTIO_INPUT",
    ]:
        features[name] = f"CONFIG_{name}=y" in config
    return features


def main() -> int:
    exe = str((ROOT / "rust/nexus-engine/target/release/nexus-engine.exe").resolve())
    kernel_dir = ROOT / "kernel-artifact"
    bzimage = kernel_dir / "bzImage"
    ext4 = kernel_dir / "filesystem.ext4"
    config_path = kernel_dir / "kernel.config"
    sums_path = kernel_dir / "SHA256SUMS.txt"

    for p in (bzimage, ext4, config_path, sums_path):
        if not p.is_file():
            print(f"Missing required artifact: {p}", file=sys.stderr)
            return 1

    # Verify the kernel checksums match the build's SHA256SUMS.txt.
    checksums = {line.split()[1]: line.split()[0] for line in sums_path.read_text().splitlines()}
    if hashlib.sha256(bzimage.read_bytes()).hexdigest() != checksums["bzImage"]:
        print("bzImage sha256 does not match SHA256SUMS.txt", file=sys.stderr)
        return 1
    if hashlib.sha256(ext4.read_bytes()).hexdigest() != checksums["filesystem.ext4"]:
        print("filesystem.ext4 sha256 does not match SHA256SUMS.txt", file=sys.stderr)
        return 1

    config = config_path.read_text()
    features = required_features(config)
    # The packaged guest.zlag must carry the verified foundation features.
    for name in ["VIRTIO", "VIRTIO_MMIO", "VIRTIO_BLK", "DRM", "DRM_VIRTIO_GPU",
                 "EXT4_FS", "ANDROID_BINDER_IPC", "ASHMEM"]:
        if not features[name]:
            print(f"Kernel config missing required feature CONFIG_{name}=y", file=sys.stderr)
            return 1

    # Build the diagnostic initramfs (prints NEXUS_USERSPACE_READY).
    initrd = ROOT / "guest-zlag-initramfs.cpio"
    initrd.write_bytes(initramfs())
    initrd_sha = sha256(initrd)

    # Package the ext4 rootfs into a guest.zlag disk container.
    guest_zlag = (ROOT / "guest.zlag").resolve()
    for stale in (guest_zlag,):
        if stale.exists():
            stale.unlink()
    subprocess.run([exe, "import-raw", str(ext4), str(guest_zlag)],
                   check=True, capture_output=True)
    # Verify the container integrity.
    verified = subprocess.run([exe, "verify", str(guest_zlag)],
                              capture_output=True, text=True)
    if verified.returncode != 0:
        print(f"guest.zlag verify failed: {verified.stderr}", file=sys.stderr)
        return 1

    manifest = {
        "schema": 1,
        "artifact": "guest.zlag",
        "format": "ZLAG disk-container v1",
        "kernel_sha256": checksums["bzImage"],
        "rootfs_ext4_sha256": checksums["filesystem.ext4"],
        "initramfs_sha256": initrd_sha,
        "guest_zlag_sha256": sha256(guest_zlag),
        "guest_zlag_bytes": guest_zlag.stat().st_size,
        "kernel_features": features,
        "scope": "Packaged verified Linux 6.6 kernel + ext4 rootfs into a bootable "
                 "guest.zlag disk container; NOT Android or a completed boot.",
    }
    (ROOT / "guest-zlag-manifest.json").write_text(json.dumps(manifest, indent=2))
    notice("GUEST_ZLAG_BUILD=" + json.dumps({
        "guest_zlag_sha256": manifest["guest_zlag_sha256"],
        "guest_zlag_bytes": manifest["guest_zlag_bytes"],
        "initramfs_sha256": initrd_sha,
        "kernel_sha256": manifest["kernel_sha256"],
        "features_all_present": all(features.values()),
    }))
    print("guest.zlag built and verified:", guest_zlag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
