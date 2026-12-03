"""Export one MBR partition from a stopped ZLAG + NXCOW001 diagnostic overlay.

The files are never modified. The result is a new gzip-compressed raw partition,
not a repaired filesystem or a boot image. SHA-256 must be supplied independently
from the inventory; overlay CRCs detect corruption, not malicious modification.
"""
import argparse
import gzip
import hashlib
from pathlib import Path
import struct
import zlib

SECTOR = 512
HEADER = 64
RECORD = 536
CHUNK = 1024 * 1024
MAX_PARTITION = 2 * 1024**3
MAX_COW = 4 * 1024**3


def checksum(data):
    return zlib.crc32(data) & 0xffffffff


def hash_file(stream):
    stream.seek(0)
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(CHUNK), b''):
        digest.update(chunk)
    return digest.hexdigest()


def export_partition(base_path, cow_path, output_path, expected_sha256, partition=3):
    base_path, cow_path, output_path = map(Path, (base_path, cow_path, output_path))
    if any(p.is_symlink() or not p.is_file() for p in (base_path, cow_path)):
        raise ValueError('inputs must be regular files and not symlinks')
    if not 1 <= partition <= 4 or not isinstance(expected_sha256, str) or len(expected_sha256) != 64:
        raise ValueError('invalid partition or expected hash')
    if output_path.resolve() in (base_path.resolve(), cow_path.resolve()):
        raise ValueError('output aliases an input')
    with base_path.open('rb') as base, cow_path.open('rb') as cow:
        if hash_file(base) != expected_sha256.lower():
            raise ValueError('base SHA-256 mismatch')
        base.seek(0)
        z = base.read(HEADER)
        if len(z) != HEADER or z[:8] != b'ZLAGIMG\0' or struct.unpack_from('<III', z, 8) != (1, 64, SECTOR):
            raise ValueError('unsupported ZLAG header')
        disk_bytes = struct.unpack_from('<Q', z, 24)[0]
        payload_crc = struct.unpack_from('<I', z, 32)[0]
        if (z[20:24] != bytes(4) or z[36:60] != bytes(24) or checksum(z[:60]) != struct.unpack_from('<I', z, 60)[0]
                or not disk_bytes or disk_bytes % SECTOR or base_path.stat().st_size != HEADER + disk_bytes):
            raise ValueError('invalid ZLAG header or length')
        c = cow.read(HEADER)
        expected = bytearray(HEADER)
        expected[:8] = b'NXCOW001'
        struct.pack_into('<IIQI', expected, 8, 1, SECTOR, disk_bytes, payload_crc)
        struct.pack_into('<I', expected, 60, checksum(expected[:60]))
        if c != expected:
            raise ValueError('COW header does not match base')
        length = cow_path.stat().st_size
        if length < HEADER or length > MAX_COW or (length - HEADER) % RECORD:
            raise ValueError('COW too large or incomplete; not repaired')
        # Validate every complete record, including overwritten records.
        cow_hash = hash_file(cow)
        cow.seek(HEADER)
        latest = {}
        for sequence in range(1, (length - HEADER) // RECORD + 1):
            offset = cow.tell()
            record = cow.read(RECORD)
            seq, lba = struct.unpack_from('<QQ', record)
            if (seq != sequence or lba >= disk_bytes // SECTOR or record[532:] != b'CMIT'
                    or checksum(record[:528]) != struct.unpack_from('<I', record, 528)[0]):
                raise ValueError('corrupt COW record, sequence or LBA')
            latest[lba] = offset + 16
        base.seek(HEADER)
        mbr = base.read(SECTOR)
        if 0 in latest:
            cow.seek(latest[0]); mbr = cow.read(SECTOR)
        if len(mbr) != SECTOR or mbr[510:] != b'\x55\xaa':
            raise ValueError('invalid MBR')
        entry = mbr[446 + (partition - 1)*16:462 + (partition - 1)*16]
        start, sectors = struct.unpack_from('<II', entry, 8)
        if entry[4] != 0x83 or not start or not sectors or sectors * SECTOR > MAX_PARTITION or (start + sectors) * SECTOR > disk_bytes:
            raise ValueError('invalid or oversized Linux partition')
        changes = sorted((lba, offset) for lba, offset in latest.items() if start <= lba < start + sectors)
        with output_path.open('xb') as raw_out:
            with gzip.GzipFile(fileobj=raw_out, mode='wb', compresslevel=1, mtime=0) as out:
                index = 0
                for sector_offset in range(0, sectors, CHUNK // SECTOR):
                    count = min(CHUNK // SECTOR, sectors - sector_offset)
                    lba0 = start + sector_offset
                    base.seek(HEADER + lba0 * SECTOR)
                    chunk = bytearray(base.read(count * SECTOR))
                    if len(chunk) != count * SECTOR:
                        raise ValueError('truncated base payload')
                    while index < len(changes) and changes[index][0] < lba0 + count:
                        lba, at = changes[index]
                        cow.seek(at)
                        payload = cow.read(SECTOR)
                        if len(payload) != SECTOR:
                            raise ValueError('COW changed during read')
                        chunk[(lba-lba0)*SECTOR:(lba-lba0+1)*SECTOR] = payload
                        index += 1
                    out.write(chunk)
        if hash_file(base) != expected_sha256.lower():
            raise ValueError('base changed during export')
        if cow_path.stat().st_size != length or hash_file(cow) != cow_hash:
            raise ValueError('COW changed during export')
    return {'partition': partition, 'start_sector': start, 'sectors': sectors,
            'overlay_records': (length-HEADER)//RECORD, 'changed_partition_sectors': len(changes),
            'base_sha256': expected_sha256.lower(), 'repaired': False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('base', type=Path); p.add_argument('cow', type=Path)
    p.add_argument('output', type=Path); p.add_argument('--base-sha256', required=True)
    p.add_argument('--partition', type=int, default=3)
    args = p.parse_args()
    print(export_partition(args.base, args.cow, args.output, args.base_sha256, args.partition), flush=True)


if __name__ == '__main__':
    main()
