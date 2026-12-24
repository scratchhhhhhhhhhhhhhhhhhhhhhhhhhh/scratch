"""Synthetic ELF tests for the getService PLT-stub null patch."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'guest-os' / 'tools'))

from patch_swiftshader_gralloc_ctor import (
    SERVICE_SYMBOL_PREFIX,
    STUB_SEQUENCE,
    patch_swiftshader_getservice_stub,
)

SERVICE_NAME = SERVICE_SYMBOL_PREFIX + b'ERKNSt3__112basic_stringIcNS5_11char_traitsIcESaIcEEES5_bE\x00'
OTHER_NAME = b'_ZN7android8hardware7details8waitForServiceE\x00'


def build_elf(plt_entry=b'\xf2\xff\x25\x10\x00\x00\x00\x66\x0f\x1f\x44\x00\x00\x00\x00\x00',
              slot_vaddr=0x3000, extra_relocs=True):
    """ELF64 with dynsym+dynstr+rela.dyn (JUMP_SLOTs) + exec PLT at 0x2000.

    PLT entry at vaddr 0x2000 (16-byte aligned).  The disp32 inside the entry
    is rewritten so the jmp reaches slot_vaddr, whatever its value.
    """
    text_off = 0x2000
    text_vaddr = 0x2000
    strtab_off = 0x2100
    strtab = b'\x00' + SERVICE_NAME + OTHER_NAME
    dynsym_off = 0x2200
    dynsym = struct.pack('<IBBHQQ', 0, 0, 0, 0, 0, 0)             # STN_UNDEF
    dynsym += struct.pack('<IBBHQQ', 1, 0x12, 0, 0, 0, 0)         # getService UND
    dynsym += struct.pack('<IBBHQQ', 1 + len(SERVICE_NAME), 0x12, 0, 0, 0, 0)
    rela_off = 0x2300
    rela = struct.pack('<QQq', slot_vaddr, (1 << 32) | 7, 0)      # JUMP_SLOT getService
    if extra_relocs:
        rela += struct.pack('<QQq', 0x4000, (2 << 32) | 7, 0)     # unrelated slot
    ehdr = bytearray(64)
    ehdr[0:4] = b'\x7fELF'
    ehdr[4] = 2
    struct.pack_into('<Q', ehdr, 0x20, 64)                        # e_phoff
    struct.pack_into('<H', ehdr, 0x36, 56)                        # e_phentsize
    struct.pack_into('<H', ehdr, 0x38, 1)                         # e_phnum
    struct.pack_into('<Q', ehdr, 0x28, 64 + 56)                   # e_shoff
    struct.pack_into('<H', ehdr, 0x3A, 64)                        # e_shentsize
    struct.pack_into('<H', ehdr, 0x3C, 6)                         # e_shnum
    struct.pack_into('<H', ehdr, 0x3E, 1)                         # e_shstrndx

    phdr = struct.pack('<IIQQQQQQ', 1, 5, 0, 0, 0, 0x3000, 0x3000, 0x1000)

    def shdr(sh_type, off, size, link, entsize, addr=None):
        return struct.pack('<IIQQQQIIQQ', 0, sh_type, 0,
                           addr if addr is not None else off,
                           off, size, link, 0, 1, entsize)

    shstr = b'\x00.dynstr\x00.dynsym\x00.rela.dyn\x00.text\x00.shstrtab\x00'
    shstr_off = 0x2400
    sections = b''.join([
        shdr(0, 0, 0, 0, 0),
        shdr(3, shstr_off, len(shstr), 0, 1),                     # .shstrtab
        shdr(3, strtab_off, len(strtab), 0, 1),                   # .dynstr
        shdr(11, dynsym_off, len(dynsym), 2, 24),                 # .dynsym -> .dynstr
        shdr(4, rela_off, len(rela), 3, 24),                      # .rela.dyn -> .dynsym
        shdr(1, text_off, 0x100, 0, 1, addr=text_vaddr),          # .text (exec)
    ])

    image = bytearray(0x3000)
    image[0:64] = ehdr
    image[64:64 + 56] = phdr
    image[64 + 56:64 + 56 + len(sections)] = sections
    image[strtab_off:strtab_off + len(strtab)] = strtab
    image[dynsym_off:dynsym_off + len(dynsym)] = dynsym
    image[rela_off:rela_off + len(rela)] = rela
    image[shstr_off:shstr_off + len(shstr)] = shstr
    # PLT entry: fix the disp32 so the ff 25 jmp lands on slot_vaddr.
    entry = bytearray(plt_entry)
    pos = plt_entry.find(b'\xff\x25')
    if pos >= 0:
        insn_vaddr = text_vaddr + pos
        struct.pack_into('<i', entry, pos + 2, slot_vaddr - (insn_vaddr + 6))
    image[text_off:text_off + 16] = entry
    return bytes(image)


class TestStubPatch(unittest.TestCase):
    def test_patches_bnd_prefixed_stub(self):
        image = build_elf()
        patched, report = patch_swiftshader_getservice_stub(image)
        self.assertIsNotNone(patched)
        self.assertEqual(report['plt_stub_count'], 1)
        self.assertEqual(report['entry_vaddr'], 0x2000)
        self.assertEqual(patched[0x2000], 0x90)
        self.assertEqual(patched[0x2001:0x200c], STUB_SEQUENCE)
        self.assertEqual(image[0x2000:0x2003], b'\xf2\xff\x25')

    def test_patches_endbr_prefixed_stub(self):
        entry = b'\xf3\x0f\x1e\xfa\xff\x25\x0c\x00\x00\x00\x00\x00\x00\x00\x00\x00'
        image = build_elf(plt_entry=entry)
        patched, report = patch_swiftshader_getservice_stub(image)
        self.assertIsNotNone(patched)
        self.assertEqual(report['entry_vaddr'], 0x2000)
        self.assertEqual(patched[0x2000:0x2004], b'\xf3\x0f\x1e\xfa')
        self.assertEqual(patched[0x2004:0x200f], STUB_SEQUENCE)

    def test_idempotent(self):
        image = build_elf()
        patched, _ = patch_swiftshader_getservice_stub(image)
        again, report = patch_swiftshader_getservice_stub(patched)
        self.assertIsNone(again)
        self.assertTrue(report['already_patched'])

    def test_missing_service_relocation_fails_closed(self):
        image = build_elf()
        stripped = image.replace(SERVICE_NAME, b'unrelated_mangled_name\x00', 1)
        with self.assertRaises(ValueError):
            patch_swiftshader_getservice_stub(stripped)

    def test_direct_calls_only_reports(self):
        # Replace the PLT with a direct indirect-call site (ff 15) to the slot.
        direct = bytearray(b'\x00' * 16)
        direct[0:6] = b'\xff\x15' + struct.pack('<i', 0x3000 - (0x2000 + 6))
        image = build_elf(plt_entry=bytes(direct))
        patched, report = patch_swiftshader_getservice_stub(image)
        self.assertIsNone(patched)
        self.assertTrue(report['operation'].endswith('_direct_only'))


if __name__ == '__main__':
    unittest.main()
