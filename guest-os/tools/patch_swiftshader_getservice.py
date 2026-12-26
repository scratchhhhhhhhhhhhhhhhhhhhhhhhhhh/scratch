"""Patch SwiftShader's blocking IMapper 4.0 getService into a null-returning stub.

Android 11 SwiftShader's ``GrallocModule`` constructor calls
``android::hardware::graphics::mapper::V4_0::IMapper::getService`` before it
considers the legacy ``hw_get_module`` fallback.  HIDL ``getService`` waits
forever for the ``android.hardware.graphics.mapper@4.0::IMapper/default``
interface; the disposable guest ships no ``mapper@4.0-impl.so``, so the first
``eglSwapBuffers`` on a framebuffer-backed surface never returns and the
launcher never draws.  The boot-DF ANR trace pinned the hang at
``GrallocModule::GrallocModule()+93 -> getServiceInternal``.

This rewrites the *definition* of that exported symbol in
``libGLESv2_swiftshader.so`` with ``mov qword [rdi], 0; ret``: the hidden
sret pointer receives a null ``sp<IMapper>``, every call site observes
``nullptr``, and the constructor falls back to ``hw_get_module`` which resolves
``gralloc.gbm.so`` -- the same legacy module the composer already uses.

The patch is byte-exact, in-place, and idempotent; it does not touch ELF
metadata beyond the eight patched bytes.  It fails closed when the symbol is
missing or ambiguous, because a disk built without it cannot display.
"""
import argparse
import hashlib
import json
import struct
from pathlib import Path

SERVICE_STUB = b'\x48\xc7\x07\x00\x00\x00\x00\xc3'
SYMBOL_PREFIX = b'_ZN7android8hardware8graphics6mapper4V4_07IMapper10getServiceE'
PT_LOAD = 1
SHT_SYMTAB = 2
SHT_DYNSYM = 11


def _symbols(data):
    if len(data) < 64 or data[:4] != b'\x7fELF':
        raise ValueError('not an ELF image')
    if data[4] != 2:
        raise ValueError('expected ELF64')
    e_shoff, = struct.unpack_from('<Q', data, 0x28)
    e_shentsize, e_shnum = struct.unpack_from('<HH', data, 0x3A)
    sections = []
    for i in range(e_shnum):
        base = e_shoff + i * e_shentsize
        if base + 64 > len(data):
            raise ValueError('section headers truncated')
        sh_type, = struct.unpack_from('<I', data, base + 4)
        sh_offset, sh_size = struct.unpack_from('<QQ', data, base + 24)
        sh_link, = struct.unpack_from('<I', data, base + 40)
        sh_entsize, = struct.unpack_from('<Q', data, base + 56)
        sections.append((sh_type, sh_offset, sh_size, sh_link, sh_entsize))
    out = []
    for sh_type, sh_offset, sh_size, sh_link, sh_entsize in sections:
        if sh_type not in (SHT_SYMTAB, SHT_DYNSYM) or sh_entsize < 24:
            continue
        if sh_link >= len(sections):
            raise ValueError('symtab string table link out of range')
        st_off, st_size = sections[sh_link][1], sections[sh_link][2]
        for off in range(sh_offset, sh_offset + sh_size, 24):
            st_name, = struct.unpack_from('<I', data, off)
            st_shndx, = struct.unpack_from('<H', data, off + 6)
            st_value, = struct.unpack_from('<Q', data, off + 8)
            if st_shndx == 0:
                # SHN_UNDEF: an import reference. Its st_value is 0 and its
                # name collides with the definition in the providing library;
                # patching "at" it would corrupt the file header.
                continue
            end = data.find(b'\x00', st_off + st_name)
            if end < 0:
                continue
            out.append((data[st_off + st_name:end], st_value))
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
        if p_vaddr <= vaddr and vaddr + 8 <= p_vaddr + p_filesz:
            return p_offset + (vaddr - p_vaddr)
    raise ValueError('symbol vaddr %x outside any PT_LOAD file range' % vaddr)


def _find_service_symbol(data):
    matches = [(name, value) for name, value in _symbols(data)
               if name.startswith(SYMBOL_PREFIX)]
    unique = sorted(set(matches))
    if len(unique) != 1:
        raise ValueError('expected exactly one SwiftShader IMapper getService '
                         'symbol; found ' + str(len(unique)))
    return unique[0][1]


def patch_swiftshader_getservice(data):
    """Return (new bytes or None when already patched, report dict)."""
    vaddr = _find_service_symbol(data)
    off = _file_offset(data, vaddr)
    if off + 8 > len(data):
        raise ValueError('symbol code outside file')
    original = data[off:off + 8]
    if original == SERVICE_STUB:
        return None, {'symbol_vaddr': vaddr, 'file_offset': off,
                      'already_patched': True, 'operation': 'swiftshader_getservice_null'}
    if original[0] == 0xC3 or original == b'\x00' * 8:
        raise ValueError(' getService symbol does not look like function code: '
                         + original.hex())
    work = bytearray(data)
    work[off:off + 8] = SERVICE_STUB
    report = {'symbol_vaddr': vaddr, 'file_offset': off,
              'original_bytes': original.hex(),
              'patched_bytes': SERVICE_STUB.hex(),
              'operation': 'swiftshader_getservice_null'}
    return bytes(work), report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    data = args.input.read_bytes()
    patched, report = patch_swiftshader_getservice(data)
    if patched is None:
        args.output.write_bytes(data)
    else:
        args.output.write_bytes(patched)
    report['input_sha256'] = hashlib.sha256(data).hexdigest()
    if args.report:
        args.report.write_text(json.dumps(report, indent=2))
    print(json.dumps(report))


if __name__ == '__main__':
    main()
