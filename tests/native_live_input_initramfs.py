"""Construct a diagnostic PID1 cpio from a separately compiled static Linux ELF.

This does not run a guest and must not be used as evidence of input delivery.
"""
import argparse
from pathlib import Path
import struct
from native_initramfs import newc


def initramfs(elf):
    if len(elf) < 64 or elf[:7] != b'\x7fELF\x02\x01\x01':
        raise ValueError('PID1 must be a 64-bit little-endian ELF')
    kind, machine = struct.unpack_from('<HH', elf, 16)
    phoff = struct.unpack_from('<Q', elf, 32)[0]
    phentsize, phnum = struct.unpack_from('<HH', elf, 54)
    if kind != 2 or machine != 62 or phentsize < 56 or not phnum:
        raise ValueError('PID1 must be an x86-64 executable')
    if phoff > len(elf) or phnum > (len(elf) - phoff) // phentsize:
        raise ValueError('truncated ELF program headers')
    program_types = [struct.unpack_from('<I', elf, phoff + n * phentsize)[0]
                     for n in range(phnum)]
    if 2 in program_types or 3 in program_types or 1 not in program_types:
        raise ValueError('PID1 must be static and contain a load segment')
    return (newc('dev', 0o40755, inode=1)
            + newc('dev/console', 0o20600, rmajor=5, rminor=1, inode=2)
            + newc('init', 0o100755, elf, inode=3)
            + newc('TRAILER!!!', 0, inode=4))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('static_elf', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.write_bytes(initramfs(args.static_elf.read_bytes()))
