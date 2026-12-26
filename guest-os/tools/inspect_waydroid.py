"""Read-only inventory of the chosen Waydroid image pair, not a boot test."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import struct
import sys
import zipfile

LIMIT=8*1024**3


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def extract(archive, name, output):
    with zipfile.ZipFile(archive) as z:
        members=[i for i in z.infolist() if i.filename==name and not i.is_dir()]
        if len(members)!=1 or not 0<members[0].file_size<=LIMIT:
            raise ValueError(f'Expected one bounded {name} at archive root')
        with z.open(members[0]) as source, output.open('xb') as target:
            shutil.copyfileobj(source,target,1024*1024)
    with output.open('rb') as f: magic=f.read(4)
    if magic==b'\x3a\xff\x26\xed':
        with output.open('rb') as f: header=f.read(28)
        if len(header)!=28: raise ValueError('Truncated sparse header')
        _,major,_,file_header,chunk_header,block_size,total_blocks,_,_=struct.unpack('<IHHHHIIII',header)
        if major!=1 or file_header<28 or chunk_header<12 or not block_size or block_size*total_blocks>LIMIT:
            raise ValueError('Invalid or oversized sparse image')
        raw=output.with_suffix('.raw')
        subprocess.run(['simg2img',str(output),str(raw)],check=True,timeout=600)
        return raw
    return output


def debug(image,command):
    proc=subprocess.run(['debugfs','-R',command,str(image)],capture_output=True,text=True,timeout=30)
    return {'returncode':proc.returncode,'stdout':proc.stdout[-60000:], 'stderr':proc.stderr[-10000:]}


def main():
    if len(sys.argv)!=4: raise SystemExit('usage: inspect_waydroid.py SYSTEM.zip VENDOR.zip NEW-OUTPUT-DIR')
    system,vendor=map(Path,sys.argv[1:3]);out=Path(sys.argv[3]);out.mkdir(exist_ok=False)
    metadata={'schema':1,'provenance':'SourceForge Waydroid release; fingerprint is not publisher authentication',
              'archives':{p.name:{'bytes':p.stat().st_size,'sha256':sha(p)} for p in (system,vendor)},
              'android_boot_tested':False,'home_verified':False,'redistribution_cleared':False}
    (out/'source.json').write_text(json.dumps(metadata,indent=2))
    for path,name in ((system,'system.img'),(vendor,'vendor.img')):
        image=extract(path,name,out/name)
        with image.open('rb') as f:
            f.seek(1080); magic=f.read(2)
        if magic!=b'\x53\xef': raise ValueError(f'{name} is not an ext filesystem')
        audit={'image':str(image), 'bytes':image.stat().st_size,'sha256':sha(image),'commands':{}}
        cmds=['stats','ls -p /','ls -p /system','ls -p /bin','ls -p /system/bin',
              'ls -p /lib64/hw','ls -p /vendor/lib64/hw','ls -p /etc/init','ls -p /system/etc/init',
              'ls -p /lib64/egl','ls -p /vendor/lib64/egl','ls -p /odm/lib64/hw','ls -p /odm/lib64/egl',
              'stat /init','stat /system/bin/init','stat /bin/init',
              'stat /system/bin/ueventd','stat /bin/ueventd',
              'stat /system/bin/servicemanager','stat /bin/servicemanager',
              'stat /system/bin/hwservicemanager','stat /bin/hwservicemanager',
              'stat /system/bin/vndservicemanager','stat /bin/vndservicemanager',
              'stat /system/etc/NOTICE.html.gz','stat /etc/NOTICE.html.gz',
              'cat /system/build.prop','cat /build.prop']
        for cmd in cmds: audit['commands'][cmd]=debug(image,cmd)
        (out/(name+'.audit.json')).write_text(json.dumps(audit,indent=2))
        print('::notice::WAYDROID_INVENTORY '+json.dumps({'name':name,'bytes':audit['bytes'],'sha256':audit['sha256']}),flush=True)
    (out/'inspection-complete').write_text('Image inventory only; runtime, licenses and compatibility unverified.\n')


if __name__=='__main__': main()
