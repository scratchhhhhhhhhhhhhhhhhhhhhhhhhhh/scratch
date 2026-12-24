"""Synthetic ELF tests for the SwiftShader getService null-return patch."""
import struct
import unittest

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'guest-os' / 'tools'))

from patch_swiftshader_getservice import (
    SERVICE_STUB,
    patch_swiftshader_getservice,
)

MANGLED = (b'_ZN7android8hardware8graphics6mapper4V4_07IMapper10getServiceERKNSt3__11'
           b'2basic_stringIcNS5_11char_traitsIcESaIcEEE\x00')


def build_elf(prologue=b'\x55\x48\x89\xe5\x53\x50\x48\x89\xf3\x5b\x5d\xc3', extra_names=()):
    """Minimal ELF64: one PT_LOAD, one dynsym + strtab, text at vaddr 0x1000."""
    text_off = 0x1000
    text_vaddr = 0x1000
    strtab_off = 0x1100
    # strtab: [0]=0, [1]=MANGLED
    strtab = b'\x00' + MANGLED
    for name in extra_names:
        strtab += name + b'\x00'
    sym_off = 0x1200
    symbols = [
        (0, 0, 0),                                  # STN_UNDEF
        (1, text_vaddr, 24),                        # getService -> text
    ]
    extra_off = len(symbols)
    for _ in extra_names:
        symbols.append((0, text_vaddr, 8))          # placeholder, name patched below
    dynsym = b''.join(struct.pack('<IBBHQQ', n, 0x12, 0, 1, v, s)
                      for n, v, s in symbols)
    # patch st_name of extras: names start after MANGLED
    name_cursor = 1 + len(MANGLED)
    dynsym = bytearray(dynsym)
    for i in range(len(extra_names)):
        struct.pack_into('<I', dynsym, (extra_off + i) * 24, name_cursor)
        name_cursor += len(extra_names[i]) + 1
    dynsym = bytes(dynsym)

    ehdr = bytearray(64)
    ehdr[0:4] = b'\x7fELF'
    ehdr[4] = 2                                   # ELFCLASS64
    struct.pack_into('<Q', ehdr, 0x20, 64)        # e_phoff
    struct.pack_into('<H', ehdr, 0x36, 56)        # e_phentsize
    struct.pack_into('<H', ehdr, 0x38, 1)         # e_phnum
    struct.pack_into('<Q', ehdr, 0x28, 64 + 56)   # e_shoff
    struct.pack_into('<H', ehdr, 0x3A, 64)        # e_shentsize
    struct.pack_into('<H', ehdr, 0x3C, 4)         # e_shnum: null,strtab,dynsym,text
    struct.pack_into('<H', ehdr, 0x3E, 3)         # e_shstrndx

    phdr = struct.pack('<IIQQQQQQ', 1, 5, 0, 0, 0, 0x2000, 0x2000, 0x1000)

    def shdr(sh_type, off, size, link, entsize):
        return struct.pack('<IIQQQQIIQQ', 0, sh_type, 0, 0, off, size, link,
                           0, 1, entsize)

    sections = b''.join([
        shdr(0, 0, 0, 0, 0),                      # SHT_NULL
        shdr(3, strtab_off, len(strtab), 0, 1),   # SHT_STRTAB (link target for dynsym)
        shdr(11, sym_off, len(dynsym), 1, 24),    # SHT_DYNSYM, link=1
        shdr(1, text_off, 0x100, 0, 1),           # SHT_PROGBITS text
    ])

    image = bytearray(0x2000)
    image[0:64] = ehdr
    image[64:64 + 56] = phdr
    image[64 + 56:64 + 56 + len(sections)] = sections
    image[text_off:text_off + len(prologue)] = prologue
    image[strtab_off:strtab_off + len(strtab)] = strtab
    image[sym_off:sym_off + len(dynsym)] = dynsym
    return bytes(image)


class TestPatch(unittest.TestCase):
    def test_patches_service_symbol_in_place(self):
        image = build_elf()
        patched, report = patch_swiftshader_getservice(image)
        self.assertIsNotNone(patched)
        self.assertEqual(report['patched_bytes'], SERVICE_STUB.hex())
        self.assertEqual(patched[report['file_offset']:report['file_offset'] + 8],
                         SERVICE_STUB)
        self.assertNotEqual(image[report['file_offset']:report['file_offset'] + 8],
                            SERVICE_STUB)
        # everything outside the 8 patched bytes stays byte-identical
        before = bytearray(image)
        after = bytearray(patched)
        before[report['file_offset']:report['file_offset'] + 8] = after[report['file_offset']:report['file_offset'] + 8]
        self.assertEqual(bytes(before), bytes(patched))

    def test_idempotent(self):
        image = build_elf()
        patched, _ = patch_swiftshader_getservice(image)
        again, report = patch_swiftshader_getservice(patched)
        self.assertIsNone(again)
        self.assertTrue(report['already_patched'])

    def test_missing_symbol_fails_closed(self):
        image = build_elf()
        stripped = image.replace(MANGLED, b'not_the_service_symbol\x00\x00\x00', 1)
        with self.assertRaises(ValueError):
            patch_swiftshader_getservice(stripped)

    def test_ambiguous_symbol_fails_closed(self):
        image = build_elf(extra_names=(MANGLED.rstrip(b'\x00') + b'_dup\x00'.replace(b'\x00', b''),))
        with self.assertRaises(ValueError):
            patch_swiftshader_getservice(image)


if __name__ == '__main__':
    unittest.main()
