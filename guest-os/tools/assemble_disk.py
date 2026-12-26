"""Assemble an experimental MBR disk from three existing ext4 images.

No mounting, guest code execution, bootloader, initramfs or fstab is provided.
The output is a NEW disposable raw disk; it is not a certified bootable guest.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import struct

SECTOR=512
ALIGN=2048
CHUNK=1024*1024


def digest(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(CHUNK),b''): h.update(block)
    return h.hexdigest()


def align(n):
    return (n+ALIGN-1)//ALIGN*ALIGN


def layout(sizes):
    if len(sizes)!=3 or any(type(n) is not int or n<=0 or n%SECTOR for n in sizes):
        raise ValueError('Need three positive 512-byte-aligned image sizes')
    start=ALIGN
    result=[]
    for name,size in zip(('system','vendor','data'),sizes):
        sectors=align(size//SECTOR)
        if start+sectors>0xffffffff:
            raise ValueError('MBR capacity exceeded')
        result.append({'name':name,'start_sector':start,'sectors':sectors,'image_bytes':size})
        start+=sectors
    return result


def partition_table(parts):
    mbr=bytearray(SECTOR)
    for i,p in enumerate(parts):
        # Saturated CHS values; LBA fields are authoritative.
        struct.pack_into('<B3sB3sII',mbr,446+16*i,0,b'\xfe\xff\xff',0x83,b'\xfe\xff\xff',p['start_sector'],p['sectors'])
    mbr[510:]=b'\x55\xaa'
    return bytes(mbr)


def assemble(inputs, output):
    inputs=[Path(p) for p in inputs]
    output=Path(output)
    if len(inputs)!=3 or len({p.resolve() for p in inputs})!=3:
        raise ValueError('Expected three distinct images')
    for path in inputs:
        if path.is_symlink() or not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
            raise ValueError('Inputs must be regular files, not symlinks')
        with path.open('rb') as f:
            f.seek(1080)
            if f.read(2)!=b'\x53\xef': raise ValueError(f'Not a raw ext4 filesystem: {path}')
    parts=layout([p.stat().st_size for p in inputs])
    sizes=sum(p['sectors'] for p in parts)+ALIGN
    source_hashes=[digest(path) for path in inputs]
    # Exclusive creation avoids modifying an existing base or any input.
    with output.open('xb') as out:
        out.truncate(sizes*SECTOR)
        out.write(partition_table(parts))
        for part,path in zip(parts,inputs):
            out.seek(part['start_sector']*SECTOR)
            with path.open('rb') as src:
                while True:
                    block=src.read(CHUNK)
                    if not block: break
                    if any(block): out.write(block)
                    else: out.seek(len(block),os.SEEK_CUR)
        out.flush()
        os.fsync(out.fileno())
    if [digest(p) for p in inputs]!=source_hashes: raise ValueError('Input changed while building')
    for part,source_hash in zip(parts,source_hashes): part['source_sha256']=source_hash
    return {'schema':1,'sector_bytes':SECTOR,'disk_bytes':sizes*SECTOR,'partitions':parts,
            'raw_sha256':digest(output),'bootable':False,'android_home_verified':False,
            'note':'Diagnostic image only; no bootloader, ramdisk, fstab, labels or Android adaptation.'}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--system',required=True);parser.add_argument('--vendor',required=True)
    parser.add_argument('--data',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--manifest',required=True)
    args=parser.parse_args()
    # Never overwrite a report either; reserve it before starting.
    with open(args.manifest,'x') as report:
        result=assemble([args.system,args.vendor,args.data],args.output)
        json.dump(result,report,indent=2); report.write('\n')
    print(json.dumps(result,indent=2))
