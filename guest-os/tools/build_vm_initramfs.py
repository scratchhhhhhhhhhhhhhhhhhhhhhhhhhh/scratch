"""Pack a statically compiled experimental first-stage init as newc."""
import argparse
from pathlib import Path
import stat
import sys

root=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(root/'tests'))
from native_initramfs import newc


def build(init):
    if len(init)<20 or init[:4]!=b'\x7fELF' or init[4]!=2 or init[5]!=1 or init[18:20]!=b'\x3e\x00':
        raise ValueError('Expected x86-64 ELF')
    # PT_INTERP means the ELF requires a userspace dynamic linker.
    import struct
    offset=struct.unpack_from('<Q',init,32)[0];size,count=struct.unpack_from('<HH',init,54)
    if size<56 or offset+size*count>len(init): raise ValueError('Invalid ELF program headers')
    if any(struct.unpack_from('<I',init,offset+i*size)[0]==3 for i in range(count)):
        raise ValueError('init must be static')
    entries=[newc(name,stat.S_IFDIR|0o755,inode=i+1) for i,name in enumerate(('dev','proc','sys','newroot'))]
    entries.append(newc('init',stat.S_IFREG|0o755,init,inode=5))
    entries.append(newc('TRAILER!!!',0,inode=6))
    data=b''.join(entries)
    return data+bytes((-len(data))%512)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('init');p.add_argument('output');a=p.parse_args()
    Path(a.output).open('xb').write(build(Path(a.init).read_bytes()))
