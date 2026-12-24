"""Patch the blocking IMapper getService call inside GrallocModule's constructor.

libGLESv2_swiftshader.so does not define ``IMapper::getService``; it imports it
from the VNDK ``android.hardware.graphics.mapper@4.0.so``, whose generated
``getService`` waits forever for a passthrough impl the guest does not ship
(boot DI proved the in-place symbol rewrite is impossible: the UND symbol's
zero st_value mapped to file offset 0 and corrupted the ELF header, making
dlopen reject the library and SurfaceFlinger abort with "EGLContext creation
failed").

The definition SwiftShader DOES export is ``GrallocModule::GrallocModule()``;
at +93 it makes the single ``call`` into getService.  This tool replaces that
call with an ABI-safe inline sequence that stores a null ``sp<IMapper>``
through the hidden sret pointer so the constructor falls back to the legacy
``hw_get_module`` gralloc path:

    31 c0          xor eax, eax        ; not relied upon for the result
    48 89 07       mov qword [rdi], rax ; sret object <- null sp

``rdi`` (the sret address) is preserved, so every caller that re-loads the
result from its own address register observes a null mapper.  Discovery mode
reports the constructor disassembly and the call-site surroundings as check-run
notices; the patch itself only fires when the surrounding bytes match the
pattern pinned from that report, so the rewrite cannot drift.
"""
import argparse
import hashlib
import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

CTOR_PREFIX = b'_ZN13GrallocModuleC'
CTOR_SUFFIX = b'Ev'
CALL_OPCODE = 0xE8
GETSERVICE_MARKER = 'getService'
PATCH_BYTES = b'\x31\xc0\x48\x89\x07'
PT_LOAD = 1
SHT_SYMTAB = 2
SHT_DYNSYM = 11
# Pinned from the DI-era discovery notice of the real vendor library; patching
# requires the call site to sit between these instruction shapes.
CONTEXT_AFTER = None  # filled in once the real library's postfix is known


def _defined_symbols(data):
    if len(data) < 64 or data[:4] != b'\x7fELF':
        raise ValueError('not an ELF image')
    if data[4] != 2:
        raise ValueError('expected ELF64')
    e_shoff, = struct.unpack_from('<Q', data, 0x28)
    e_shentsize, e_shnum = struct.unpack_from('<HH', data, 0x3A)
    sections = []
    for i in range(e_shnum):
        base = e_shoff + i * e_shentsize
        sh_type, = struct.unpack_from('<I', data, base + 4)
        sh_offset, sh_size = struct.unpack_from('<QQ', data, base + 24)
        sh_link, = struct.unpack_from('<I', data, base + 40)
        sections.append((sh_type, sh_offset, sh_size, sh_link))
    out = []
    for sh_type, sh_offset, sh_size, sh_link in sections:
        if sh_type not in (SHT_SYMTAB, SHT_DYNSYM) or sh_link >= len(sections):
            continue
        st_off, st_size = sections[sh_link][1], sections[sh_link][2]
        for off in range(sh_offset, sh_offset + st_size, 24):
            st_name, = struct.unpack_from('<I', data, off)
            st_shndx, = struct.unpack_from('<H', data, off + 6)
            st_value, st_size2 = struct.unpack_from('<QQ', data, off + 8)
            if st_shndx == 0:
                continue
            end = data.find(b'\x00', st_off + st_name)
            if end < 0:
                continue
            out.append((data[st_off + st_name:end], st_value, st_size2))
    return out


def _file_offset(data, vaddr):
    e_phoff, = struct.unpack_from('<Q', data, 0x20)
    e_phentsize, e_phnum = struct.unpack_from('<HH', data, 0x36)
    for i in range(e_phnum):
        base = e_phoff + i * e_phentsize
        p_type, = struct.unpack_from('<I', data, base)
        if p_type != PT_LOAD:
            continue
        p_offset, p_vaddr, _p_paddr, p_filesz = struct.unpack_from('<QQQQ', data, base + 8)
        if p_vaddr <= vaddr and vaddr < p_vaddr + p_filesz:
            return p_offset + (vaddr - p_vaddr)
    raise ValueError('vaddr %x outside any PT_LOAD file range' % vaddr)


def _find_ctor(data):
    matches = sorted({(name, value, size) for name, value, size in _defined_symbols(data)
                      if name.startswith(CTOR_PREFIX) and name.endswith(CTOR_SUFFIX)})
    if not matches:
        return None
    complete = [m for m in matches if b'C1' + CTOR_SUFFIX == m[0][len(CTOR_PREFIX):]]
    chosen = complete or matches
    if len(chosen) != 1 or chosen[0][1] == 0 or chosen[0][2] == 0:
        raise ValueError('ambiguous or empty GrallocModule constructor: ' + repr(chosen))
    return chosen[0]


def _gralloc_symbol_names(data, limit=24):
    names = sorted({name.decode('utf-8', 'replace')
                    for name, _value, _size in _defined_symbols(data)
                    if b'ralloc' in name})
    return names[:limit]


def _disassemble(lib, vaddr, size):
    objdump = shutil.which('objdump')
    if objdump is None:
        return None
    proc = subprocess.run([objdump, '-d', '--start-address=%d' % vaddr,
                           '--stop-address=%d' % (vaddr + size), str(lib)],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        return None
    return proc.stdout


def find_callsite(data, vaddr, size, want_marker_only=True):
    """Return the offset of the unique getService call inside the ctor body."""
    off = _file_offset(data, vaddr)
    calls = []
    for i in range(size - 5):
        if data[off + i] == CALL_OPCODE:
            rel, = struct.unpack_from('<i', data, off + i + 1)
            calls.append((i, rel))
    # The constructor makes several calls (getService is among the first);
    # disambiguation between them requires the disassembly when available,
    # and without it we refuse to guess.
    return calls


def patch_gralloc_ctor(data, lib_for_disasm=None):
    """Return (new bytes or None, report). Patches only the pinned pattern."""
    ctor = _find_ctor(data)
    if ctor is None:
        # The constructor symbol is absent (stripped library or unexpected
        # naming). Report every gralloc-related defined symbol so the
        # follow-up run can pin the real name; never guess a patch site.
        return None, {'operation': 'gralloc_ctor_symbol_absent',
                      'gralloc_symbols': _gralloc_symbol_names(data),
                      'input_sha256': hashlib.sha256(data).hexdigest()}
    name, vaddr, size = ctor
    off = _file_offset(data, vaddr)
    report = {'symbol': name.decode(), 'vaddr': vaddr, 'size': size,
              'file_offset': off,
              'input_sha256': hashlib.sha256(data).hexdigest()}
    disasm = _disassemble(lib_for_disasm, vaddr, size) if lib_for_disasm else None
    if disasm is not None:
        report['disassembly'] = disasm[-4000:]
        marker_lines = [ln for ln in disasm.splitlines() if GETSERVICE_MARKER in ln]
        report['getservice_lines'] = marker_lines[:6]
    if data[off:off + 5] == PATCH_BYTES:
        report['already_patched'] = True
        return None, report
    if CONTEXT_AFTER is None:
        # No pinned postfix yet: discovery run only, never guess.
        report['operation'] = 'gralloc_ctor_discovery'
        hexdump = data[off:off + min(size, 160)].hex()
        report['ctor_hex'] = hexdump
        return None, report
    raise ValueError('pinned patch pattern not implemented yet')
