"""Milestone 1 checkpoint: boot directly from the packaged `guest.zlag` artifact.

Proves `nexus-engine` boots the verified Linux 6.6 kernel with the packaged
`guest.zlag` rootfs disk attached as virtio-blk and reaches the diagnostic
userspace checkpoint (`NEXUS_USERSPACE_READY`). The guest.zlag is the artifact
produced by scripts/build_guest_zlag.py; this test proves the engine boots it
end-to-end, NOT that Android or a full distribution is ready.
"""
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from native_initramfs import initramfs  # noqa: E402


def notice(text: str) -> None:
    print("::notice::" + text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A"), flush=True)


def main() -> int:
    exe = str((ROOT / "rust/nexus-engine/target/release/nexus-engine.exe").resolve())
    kernel = ROOT / "kernel-artifact/bzImage"
    manifest = json.loads((ROOT / "guest-zlag-manifest.json").read_text())
    guest_zlag = ROOT / "guest.zlag"

    # Prove the artifact on disk is exactly the packaged guest.zlag.
    digest = hashlib.sha256(guest_zlag.read_bytes()).hexdigest()
    assert digest == manifest["guest_zlag_sha256"], (
        "guest.zlag sha256 mismatch", digest, manifest["guest_zlag_sha256"])
    assert hashlib.sha256(kernel.read_bytes()).hexdigest() == manifest["kernel_sha256"]

    cmd = ('earlyprintk=serial,ttyS0,115200 console=ttyS0,115200 nokaslr noapic '
           'nolapic acpi=off pci=off maxcpus=1 panic=-1 virtio_mmio.device=4K@0xd0000000:5')
    rd = ROOT / "guest-zlag-checkpoint-initramfs.cpio"
    rd.write_bytes(initramfs())
    assert hashlib.sha256(rd.read_bytes()).hexdigest() == manifest["initramfs_sha256"]

    cow = ROOT / "guest-zlag-checkpoint.cow"
    for stale in (cow,):
        if stale.exists():
            stale.unlink()

    samples = []
    for index in range(2):
        log = ROOT / (f"guest-zlag-serial-{index+1}.log")
        command = [exe, "boot-kernel-disk-create" if index == 0 else "boot-kernel-disk-open",
                   str(kernel), str(log), cmd, str(rd), str(guest_zlag), str(cow)]
        start = time.perf_counter_ns()
        p = subprocess.run(command, capture_output=True, text=True, timeout=60)
        launch_to_exit_ms = (time.perf_counter_ns() - start) / 1_000_000
        serial = log.read_text(errors="replace") if log.exists() else ""
        timing = Path(str(log) + ".timing.json")
        metrics = json.loads(timing.read_text()) if timing.exists() else {}
        sample = {
            "sample": index + 1,
            "engine_exit": p.returncode,
            "guest_zlag_sha256": digest,
            "kernel_sha256": manifest["kernel_sha256"],
            "initramfs_sha256": manifest["initramfs_sha256"],
            "serial_sha256": hashlib.sha256(log.read_bytes()).hexdigest() if log.exists() else None,
            "launch_to_engine_exit_ms": launch_to_exit_ms,
            "metrics": metrics,
            "stderr": p.stderr,
        }
        samples.append(sample)
        (ROOT / "guest-zlag-checkpoint.json").write_text(
            json.dumps({"verified": False, "samples": samples}, indent=2))
        notice("GUEST_ZLAG_SAMPLE=" + json.dumps(sample))
        notice("GUEST_ZLAG_SERIAL_TAIL=" + serial[-3500:])

        assert p.returncode == 0, ("engine exit", p.stderr, serial[-3500:])
        assert "Linux version 6.6.0" in serial, ("Linux banner not reached", p.stderr, serial[-1800:])
        assert "NEXUS_USERSPACE_READY" in serial, ("No userspace READY", p.stderr, serial[-3500:])
        assert "virtio_blk virtio0: [vda]" in serial, ("No virtio-blk vda discovery", p.stderr, serial[-3000:])
        assert metrics.get("linux_userspace_ready_ms") is not None, metrics
        assert metrics["total_boot_verified"] is False, metrics
        # The packaged guest.zlag is the disk the kernel booted; base must be unchanged.
        assert hashlib.sha256(guest_zlag.read_bytes()).hexdigest() == digest

    result = {
        "verified": True,
        "scope": "nexus-engine boots the packaged guest.zlag (verified Linux 6.6 kernel + "
                 "ext4 rootfs) to NEXUS_USERSPACE_READY with virtio-blk vda; NOT Android or "
                 "a completed distribution boot.",
        "guest_zlag_sha256": digest,
        "kernel_sha256": manifest["kernel_sha256"],
        "initramfs_sha256": manifest["initramfs_sha256"],
        "kernel_features": manifest["kernel_features"],
        "samples": samples,
    }
    (ROOT / "guest-zlag-checkpoint.json").write_text(json.dumps(result, indent=2))
    notice("GUEST_ZLAG_ACCEPTANCE=" + json.dumps({
        "verified": True,
        "guest_zlag_sha256": digest,
        "boots_to_userspace_ready": True,
        "virtio_blk_vda": True,
        "android_home": False,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
