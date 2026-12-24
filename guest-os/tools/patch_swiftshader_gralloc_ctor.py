"""Make SwiftShader's imported IMapper 4.0 getService return a null sp.

``libGLESv2_swiftshader.so`` imports ``IMapper::getService`` from the VNDK
``android.hardware.graphics.mapper@4.0.so``; the generated implementation waits
forever for a passthrough mapper impl the guest does not ship, so the first
``eglSwapBuffers`` never returns and the launcher never draws (boot DF ANR
trace). The library is stripped of local symbols, so the constructor cannot be
addressed by name (boot DK proved ``GrallocModule`` is absent from the symbol
tables).

This tool anchors on relocations instead:

1. Find the ``R_X86_64_JUMP_SLOT`` relocation whose dynsym name is the
   getService mangling -> the GOT slot vaddr.
2. Scan the executable segment for the PLT stub that jumps through that slot
   (``[f2] ff 25 disp32`` reaching the slot).
3. Rewrite the stub with an ABI-correct null-returning sequence:

       48 89 f8                mov rax, rdi           ; sret pointer as return
       48 c7 07 00 00 00 00    mov qword [rdi], 0     ; sp<IMapper> = null
       c3                      ret

   ``rdi`` still holds the hidden sret address when the stub is entered, so
   every caller observes a null mapper and ``GrallocModule`` falls back to the
   legacy ``hw_get_module`` gralloc path (``gralloc.gbm.so``), which the
   composer already proves works in this guest.

The rewrite is idempotent and fails closed unless the stub bytes and the
relocation target match exactly. Direct ``call *GOT`` callers (compiled
-fno-plt) are reported and left untouched; the real library uses the PLT.
"""
import argparse
import hashlib
import json
import struct
from pathlib import Path

SERVICE_SYMBOL_PREFIX = b'_ZN7android8hardware8graphics6mapper4V4_07IMapper10getServiceE'
STUB_SEQUENCE = b'\x48\x89\xf8\x48\xc7\x07\x00\x00\x00\x00\xc3'
PT_LOAD = 1
PF_X = 1
SHT_RELA = 4
SHT_SYMTAB = 2
SHT_DYNSYM = 11
R_X86_64_JUMP_SLOT = 7


def _section_table(data):
    if len(data) < 64 or data[:4] != b'\x7fELF':
        raise ValueError('not an ELF image')
    if data[4] != 2:
        raise ValueError('expected ELF64')
    e_shoff, = struct.unpack_from('<Q', data, 0x28)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from('<HHH', data, 0x3A)
    raw = []
    for i in range(e_shnum):
        base = e_shoff + i * e_shentsize
        sh_name, sh_type = struct.unpack_from('<II', data, base)
        sh_flags, sh_addr = struct.unpack_from('<QQ', data, base + 8)
        sh_offset, sh_size = struct.unpack_from('<QQ', data, base + 24)
        sh_link, sh_info = struct.unpack_from('<II', data, base + 40)
        sh_entsize, = struct.unpack_from('<Q', data, base + 56)
        raw.append({'name_off': sh_name, 'type': sh_type, 'addr': sh_addr,
                    'offset': sh_offset, 'size': sh_size, 'link': sh_link,
                    'info': sh_info, 'entsize': sh_entsize})
    strtab = raw[e_shstrndx] if e_shstrndx < len(raw) else None
    if strtab:
        blob = data[strtab['offset']:strtab['offset'] + strtab['size']]
        for sec in raw:
            end = blob.find(b'\x00', sec['name_off'])
            sec['name'] = blob[sec['name_off']:end].decode('utf-8', 'replace')
    return raw


def _symbol_at(data, sections, index):
    for sec in sections:
        if sec['type'] not in (SHT_SYMTAB, SHT_DYNSYM) or sec['entsize'] < 24:
            continue
        count = sec['size'] // 24
        if index >= count or sec['link'] >= len(sections):
            continue
        stroff = sections[sec['link']]['offset']
        strsize = sections[sec['link']]['size']
        off = sec['offset'] + index * 24
        st_name, = struct.unpack_from('<I', data, off)
        st_shndx, = struct.unpack_from('<H', data, off + 6)
        end = data.find(b'\x00', stroff + st_name)
        if end < 0:
            continue
        return data[stroff + st_name:end], st_shndx
    return None, 0


def _jump_slot_vaddrs(data, sections):
    """GOT slot vaddrs of getService JUMP_SLOT relocations (dynsym names only)."""
    slots = []
    for sec in sections:
        if sec['type'] != SHT_RELA or sec['entsize'] < 24:
            continue
        for off in range(sec['offset'], sec['offset'] + sec['size'], 24):
            r_offset, r_info = struct.unpack_from('<QQ', data, off)
            if r_info & 0xFFFFFFFF != R_X86_64_JUMP_SLOT:
                continue
            name, _shndx = _symbol_at(data, sections, r_info >> 32)
            if name is not None and name.startswith(SERVICE_SYMBOL_PREFIX):
                slots.append(r_offset)
    unique = sorted(set(slots))
    if len(unique) != 1:
        raise ValueError('expected exactly one getService JUMP_SLOT relocation; '
                         'found ' + str(len(unique)))
    return unique[0]


def _exec_ranges(data):
    e_phoff, = struct.unpack_from('<Q', data, 0x20)
    e_phentsize, e_phnum = struct.unpack_from('<HH', data, 0x36)
    ranges = []
    for i in range(e_phnum):
        base = e_phoff + i * e_phentsize
        p_type, p_flags = struct.unpack_from('<II', data, base)
        if p_type != PT_LOAD or not p_flags & PF_X:
            continue
        p_offset, p_vaddr, _p_paddr, p_filesz = struct.unpack_from('<QQQQ', data, base + 8)
        ranges.append((p_offset, p_vaddr, p_filesz))
    if not ranges:
        raise ValueError('no executable PT_LOAD segment')
    return ranges


def _off_to_vaddr(ranges, off):
    for p_offset, p_vaddr, p_filesz in ranges:
        if p_offset <= off < p_offset + p_filesz:
            return p_vaddr + (off - p_offset)
    return None


def _vaddr_to_off(ranges, vaddr):
    for p_offset, p_vaddr, p_filesz in ranges:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_offset + (vaddr - p_vaddr)
    return None


def _scan_for(data, ranges, pattern_builder, slot):
    """Yield (file offset, vaddr) of pattern_builder matches resolving to slot."""
    for p_offset, p_vaddr, p_filesz in ranges:
        window = data[p_offset:p_offset + p_filesz]
        start = 0
        while True:
            idx = window.find(pattern_builder(slot), start)
            if idx < 0:
                break
            insn_off = p_offset + idx
            disp, = struct.unpack_from('<i', window, idx + 2)
            target_vaddr = p_vaddr + idx + 6 + disp
            if target_vaddr == slot:
                yield insn_off, p_vaddr + idx
            start = idx + 1


def patch_swiftshader_getservice_stub(data):
    """Return (new bytes or None when already patched, report dict)."""
    sections = _section_table(data)
    slot = _jump_slot_vaddrs(data, sections)
    ranges = _exec_ranges(data)
    report = {'got_slot_vaddr': slot, 'operation': 'getservice_stub'}

    for p_offset, p_vaddr, p_filesz in ranges:
        idx = data.find(STUB_SEQUENCE, p_offset, p_offset + p_filesz)
        while idx >= 0:
            site_vaddr = p_vaddr + (idx - p_offset)
            # Either the stub sits at the aligned entry start (plain or
            # endbr64 rewrite) or one byte after a 0x90 nop that replaced
            # the BND prefix of the same entry.
            if site_vaddr % 16 == 0 or (idx > 0 and data[idx - 1] == 0x90):
                report['already_patched'] = True
                report['entry_vaddr'] = site_vaddr if site_vaddr % 16 == 0 else site_vaddr - 1
                return None, report
            idx = data.find(STUB_SEQUENCE, idx + 1, p_offset + p_filesz)
    stubs = list(_scan_for(data, ranges,
                           lambda slot: b'\xff\x25', slot))
    directs = list(_scan_for(data, ranges,
                             lambda slot: b'\xff\x15', slot))
    report['plt_stub_count'] = len(stubs)
    report['direct_call_count'] = len(directs)
    report['direct_calls'] = ['%x' % v for _o, v in directs[:8]]
    if directs and not stubs:
        report['operation'] += '_direct_only'
        return None, report
    if len(stubs) != 1:
        raise ValueError('expected exactly one PLT stub for getService; found '
                         + str(len(stubs)))
    insn_off, insn_vaddr = stubs[0]
    if data[insn_off - 1] == 0xF2:
        entry_off = insn_off - 1          # BND-prefixed stub: enter at the f2
    elif data[insn_off - 4:insn_off] == b'\xf3\x0f\x1e\xfa':
        entry_off = insn_off - 4          # endbr64 prefix (IBT)
    else:
        entry_off = insn_off
    entry_vaddr = _off_to_vaddr(ranges, entry_off)
    if entry_vaddr % 16 != 0:
        raise ValueError('PLT entry %x is not 16-byte aligned' % entry_vaddr)
    existing = data[entry_off:entry_off + 16]
    if not (existing[:1] == b'\xff' or
            (existing[:1] == b'\xf2' and existing[1:2] == b'\xff') or
            (existing[:4] == b'\xf3\x0f\x1e\xfa' and existing[4:5] == b'\xff')):
        raise ValueError('unexpected PLT entry bytes ' + existing[:8].hex())
    work = bytearray(data)
    if entry_off == insn_off - 1:
        # The BND prefix byte is never executed as such once the stub body
        # moves; turn it into a nop so the entry falls through cleanly.
        # (endbr64 entries keep their prefix: it precedes the patched site.)
        work[entry_off] = 0x90
    work[insn_off:insn_off + 11] = STUB_SEQUENCE
    report.update({'entry_vaddr': entry_vaddr, 'entry_offset': entry_off,
                   'patch_offset': insn_off, 'patch_vaddr': insn_vaddr,
                   'original_entry_hex': existing.hex()})
    return bytes(work), report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    data = args.input.read_bytes()
    patched, report = patch_swiftshader_getservice_stub(data)
    args.output.write_bytes(patched if patched is not None else data)
    report['input_sha256'] = hashlib.sha256(data).hexdigest()
    if args.report:
        args.report.write_text(json.dumps(report, indent=2))
    print(json.dumps(report))


if __name__ == '__main__':
    main()
