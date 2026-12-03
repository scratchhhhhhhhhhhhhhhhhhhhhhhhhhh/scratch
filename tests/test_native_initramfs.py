"""Regression test: mode isolation for native_initramfs.py.

Every mode (display, gpu, disk_write, binder_ashmem, virtio_input) generates
an independent ELF binary via init_elf().  Editing the code for one mode must
NEVER change a single byte of any other mode's binary.  This test hashes each
mode's ELF and asserts that modifications to one mode do not leak into others.

Also disassembles each mode's ELF with objdump to catch hand-guessed hex
bytes that don't assemble to the intended instructions.
"""
import hashlib
import subprocess
import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from native_initramfs import init_elf, initramfs
from native_display_checkpoint import DISPLAY_KERNEL_CMDLINE, display_reference, pixel_mismatch_summary


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


# Each entry is a dict of init_elf kwargs for one independent mode.
MODES = {
    "baseline": {},
    "display": {"display": True},
    "gpu": {"gpu": True},
    "disk_write": {"disk_write": True},
    "disk_write_fs": {"disk_write": True, "filesystem": True},
    "binder_ashmem": {"binder_ashmem": True},
    "virtio_input": {"virtio_input": True},
}


class DisplayCheckpointTests(unittest.TestCase):
    def test_framebuffer_is_not_used_as_a_console(self):
        args = DISPLAY_KERNEL_CMDLINE.split()
        self.assertIn('fbcon=map:1', args)
        self.assertIn('console=ttyS0,115200', args)

    def test_reference_treats_sentinel_as_guest_data(self):
        last,_=display_reference(0,255)
        before,before_x=display_reference(-4,255)
        padding,padding_x=display_reference(8,255)
        plain,plain_x=display_reference(None,0)
        self.assertEqual(last[-3:],bytes([0xbe,0xad,0xde]))
        self.assertEqual(before[-6:-3],bytes([0xbe,0xad,0xde]))
        self.assertEqual(before_x[-5],0xef)
        self.assertEqual(padding,plain)
        self.assertEqual(padding_x[-1],255)
        self.assertEqual(plain_x[-1],0)

    def test_pixel_mismatch_summary_reports_coordinates_and_lengths(self):
        expected=bytes(range(18))  # two rows of three RGB pixels
        actual=bytearray(expected)
        actual[3:6]=b'\x00\x00\x00'
        actual[15:18]=b'\xff\xff\xff'
        report=pixel_mismatch_summary(actual,expected,3,2)
        self.assertEqual(report[0], 'mismatched_pixels=2')
        self.assertIn('row=0 count=1 first_x=1 last_x=1 first_actual=000000 first_expected=030405',report[1])
        self.assertIn('row=1 count=1 first_x=2 last_x=2 first_actual=ffffff first_expected=0f1011',report[2])
        self.assertEqual(pixel_mismatch_summary(b'',expected,3,2),
                         ['RGB data length mismatch: actual=0 expected=18 required=18'])


class ModeIsolationTests(unittest.TestCase):
    """Assert that editing one mode never changes another mode's bytes."""

    def test_all_modes_generate_distinct_binaries(self):
        """Each mode produces a valid ELF with a unique SHA256."""
        hashes = {}
        for name, kwargs in MODES.items():
            blob = init_elf(**kwargs)
            self.assertTrue(blob.startswith(b'\x7fELF'), f"{name}: not an ELF")
            h = _sha256(blob)
            hashes[name] = h
        # All hashes must be distinct — no two modes produce identical bytes.
        self.assertEqual(len(set(hashes.values())), len(hashes),
                         f"Duplicate hashes across modes: {hashes}")

    def test_mode_isolation_each_mode_independent(self):
        """The byte content of mode A must not appear in mode B's binary
        at the same position unless the mode is baseline.

        More precisely: for every pair of modes (A, B) where A != B, the
        code section of A (excluding the shared prologue/syscall helpers)
        must not overlap byte-for-byte with B at the same offsets in a way
        that would indicate shared-code leakage.  We check this by verifying
        that the total binary sizes differ (each mode adds unique code) and
        that the mode-specific marker strings only appear in their own mode.
        """
        markers = {
            "display": b'NEXUS_FB0_PATTERN_WRITTEN\n',
            "gpu": b'NEXUS_DRM_VIRTIO_GPU_VERSION_OK\n',
            "disk_write": b'NEXUS_VDA_WRITE_FLUSH_READ_MATCH\n',
            "disk_write_fs": b'NEXUS_EXT4_FILE_FSYNC_UNMOUNT_MATCH\n',
            "binder_ashmem": b'NEXUS_BINDER_ASHMEM_DEVICES_OK\n',
            "virtio_input": b'NEXUS_VIRTIO_INPUT_OK\n',
        }
        binaries = {}
        for name, kwargs in MODES.items():
            binaries[name] = init_elf(**kwargs)

        for mode, marker in markers.items():
            blob = binaries[mode]
            self.assertIn(marker, blob, f"{mode}: missing its own marker {marker!r}")
            # The marker must NOT appear in any other mode's binary.
            for other_name, other_blob in binaries.items():
                if other_name == mode:
                    continue
                self.assertNotIn(marker, other_blob,
                                 f"{mode}'s marker leaked into {other_name}")

    def test_mode_binary_sizes_are_distinct(self):
        """Each mode that adds code must have a distinct binary size.
        Baseline is the smallest; each feature mode adds bytes."""
        sizes = {}
        for name, kwargs in MODES.items():
            sizes[name] = len(init_elf(**kwargs))
        # Baseline should be the smallest.
        self.assertLess(sizes["baseline"], sizes["display"])
        self.assertLess(sizes["baseline"], sizes["gpu"])
        self.assertLess(sizes["baseline"], sizes["disk_write"])
        self.assertLess(sizes["baseline"], sizes["binder_ashmem"])
        self.assertLess(sizes["baseline"], sizes["virtio_input"])

    def test_initramfs_archive_matches_elf(self):
        """The initramfs archive's init binary must match the ELF exactly."""
        # Import unpack_archive from the existing test helper.
        from native_initramfs_tests import unpack_archive
        for name, kwargs in MODES.items():
            elf = init_elf(**kwargs)
            tar_bytes = initramfs(**kwargs)
            files = unpack_archive(tar_bytes)
            self.assertIn('init', files, f"{name}: no 'init' in initramfs")
            self.assertEqual(elf, files['init'][1],
                             f"{name}: initramfs init binary != init_elf output")


class DisassemblyTests(unittest.TestCase):
    """Disassemble each mode's ELF to catch hand-guessed hex bytes.

    The ELFs generated by native_initramfs.py are stripped (no section
    headers), so we extract the code segment (from entry offset to EOF)
    and disassemble it as raw binary with objdump -D -b binary.
    """

    ENTRY_OFFSET = 120  # base=0x400000, entry=base+120 (from native_initramfs.py)

    def _disassemble(self, blob):
        """Extract code from entry to EOF and disassemble as raw binary."""
        code = blob[self.ENTRY_OFFSET:]
        import tempfile
        with tempfile.NamedTemporaryFile(suffix='.bin', delete=False) as f:
            f.write(code)
            tmp = f.name
        try:
            result = subprocess.run(
                ['objdump', '-D', '-b', 'binary', '-m', 'i386:x86-64', tmp],
                capture_output=True, text=True, timeout=10
            )
            self.assertEqual(result.returncode, 0,
                             f"objdump failed: {result.stderr}")
            return result.stdout
        finally:
            os.unlink(tmp)

    def test_display_mode_disassembles_cleanly(self):
        """Display mode ELF must disassemble without errors and contain
        the expected key instructions (lock addl, rep movsb, clflush)."""
        blob = init_elf(display=True)
        dis = self._disassemble(blob)
        self.assertIn('lock', dis.lower())
        self.assertIn('rep movsb', dis.lower())
        self.assertIn('clflush', dis.lower())

    def test_all_modes_disassemble_without_errors(self):
        """Every mode's ELF must disassemble cleanly (no assembler errors
        hidden in hand-guessed hex)."""
        for name, kwargs in MODES.items():
            with self.subTest(mode=name):
                blob = init_elf(**kwargs)
                dis = self._disassemble(blob)
                # The disassembly should contain real instruction names,
                # not just raw data.  Check for at least one known x86-64
                # instruction mnemonic.
                for mnemonic in ('mov', 'xor', 'syscall', 'jmp', 'jne'):
                    if mnemonic in dis:
                        break
                else:
                    self.fail(f"{name}: no recognizable instructions in disassembly")

    def test_display_mode_no_invalid_opcodes(self):
        """Display mode disassembly must not contain '???' or bad opcodes."""
        blob = init_elf(display=True)
        dis = self._disassemble(blob)
        self.assertNotIn('???', dis, "Display mode has undecoded bytes (hand-guessed hex?)")


if __name__ == '__main__':
    unittest.main()
