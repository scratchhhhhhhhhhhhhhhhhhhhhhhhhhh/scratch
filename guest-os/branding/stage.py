"""Create a non-destructive branding overlay for an explicitly staged Android tree.

This does not mount, flash, sign, label, or repackage an image. Output must be
applied by a candidate-specific installer preserving SELinux metadata. Licence,
launcher, wallpaper and runtime-property correctness require separate evidence.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'guest-tools'))
from brand_profile import load

FILES=('system/build.prop','vendor/build.prop','default.prop')
# Android 10+ VM images frequently have no root /default.prop; it may be absent
# but is never ignored when present (symlinks and unreadable files still fail).
OPTIONAL={'default.prop'}
NOTICE='system/etc/NOTICE.html.gz'
KEY=re.compile(r'^([A-Za-z0-9_.-]+)=(.*)$')


def safe_input(root, relative):
    path=root
    for part in Path(relative).parts:
        path=path/part
        if path.is_symlink(): raise ValueError(f'Symlink refused: {path}')
    if not path.is_file(): raise ValueError(f'Missing regular input: {path}')
    if path.stat().st_size>16*1024*1024: raise ValueError(f'Oversized file: {path}')
    return path


def props(raw):
    text=raw.decode('utf-8')
    if '\x00' in text or '\r' in text: raise ValueError('Invalid property text')
    result={}
    for line in text.splitlines():
        match=KEY.fullmatch(line)
        if match:
            if match[1] in result: raise ValueError(f'Duplicate property: {match[1]}')
            result[match[1]]=match[2]
    return result


def rewrite(raw, values):
    existing=props(raw)
    for key in ('ro.build.version.release','ro.build.version.sdk'):
        if key in existing and key in values and existing[key]!=values[key]: raise ValueError(f'Conflicting Android version: {key}')
    lines=raw.decode('utf-8').splitlines()
    done=set()
    for i,line in enumerate(lines):
        match=KEY.fullmatch(line)
        if match and match[1] in values:
            lines[i]=match[1]+'='+values[match[1]];done.add(match[1])
    lines.extend(key+'='+value for key,value in values.items() if key not in done)
    return ('\n'.join(lines)+'\n').encode('utf-8')


def check_animation(path):
    with zipfile.ZipFile(path) as z:
        names=z.namelist()
        if len(names)!=len(set(names)) or 'desc.txt' not in names or not any(n.startswith('part0/') and n.endswith('.png') for n in names):
            raise ValueError('Unexpected animation archive')
        for info in z.infolist():
            if info.compress_type!=zipfile.ZIP_STORED or info.file_size>8*1024*1024 or info.filename.startswith('/') or '..' in Path(info.filename).parts:
                raise ValueError('Unsafe animation member')
        if sum(i.file_size for i in z.infolist())>128*1024*1024: raise ValueError('Animation too large')
        if len(z.read('desc.txt'))>4096: raise ValueError('Animation descriptor too large')
        frames=[n for n in names if n.startswith('part0/') and n.endswith('.png')]
        for frame in frames:
            with z.open(frame) as f:
                if f.read(8)!=b'\x89PNG\r\n\x1a\n': raise ValueError('Invalid PNG frame')
        bad=z.testzip()
        if bad: raise ValueError(f'Bad animation member: {bad}')


def stage(source, output, profile_path, animation, wallpaper=None):
    source=Path(source).resolve(strict=True);output=Path(output)
    if source==output.resolve() or source in output.resolve().parents: raise ValueError('Output must be outside source tree')
    profile=load(profile_path)
    brand=profile['brand']; label=profile['os_label']
    values={'ro.build.display.id':f'{label} 1.0','ro.product.brand':brand,
            'ro.product.model':f'{brand} Player','ro.build.version.release':'11',
            'ro.build.version.sdk':'30','ro.custom.version':f'{label} 1.0 · Based on Android 11 (API 30) · Open-source licenses'}
    if any(len(v.encode('utf-8'))>91 for v in values.values()): raise ValueError('Android property value exceeds 91 bytes')
    contents={}
    for name in FILES:
        try:
            contents[name]=safe_input(source,name).read_bytes()
        except ValueError as error:
            if name not in OPTIONAL or 'Missing regular input' not in str(error):
                raise
    original=props(contents[FILES[0]])
    if original.get('ro.build.version.release')!='11' or original.get('ro.build.version.sdk')!='30':
        raise ValueError('Source system is not explicitly Android 11 / API 30')
    if 'system/build.prop' not in contents: raise ValueError('Missing regular input: system/build.prop')
    transformed={name:rewrite(data,values) for name,data in contents.items()}
    notice=None
    try:
        notice=safe_input(source,NOTICE).read_bytes()
    except ValueError as error:
        # A candidate without an upstream NOTICE is reported, never fabricated;
        # this tool does not write or replace notices in any case.
        if 'Missing regular input' not in str(error): raise
    if notice is None:
        pass
    else:
        with gzip.GzipFile(fileobj=__import__('io').BytesIO(notice)) as f:
            if not f.read(1024): raise ValueError('Empty notice')
    animation=Path(animation)
    if animation.is_symlink() or not animation.is_file() or animation.stat().st_size>128*1024*1024: raise ValueError('Invalid animation')
    check_animation(animation)
    wallpaper_data = None
    if wallpaper is not None:
        wallpaper = Path(wallpaper)
        if wallpaper.is_symlink() or not wallpaper.is_file() or wallpaper.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('Invalid wallpaper')
        wallpaper_data = wallpaper.read_bytes()
        if not wallpaper_data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('Wallpaper must be PNG')
        transformed['system/build.prop'] = rewrite(transformed['system/build.prop'],
                                                   {'ro.config.wallpaper': '/system/etc/default_wallpaper.png'})
    # Prepare every validation before exclusive output directory creation.
    output.mkdir(parents=False,exist_ok=False)
    transformed['system/media/bootanimation.zip']=animation.read_bytes()
    if wallpaper_data is not None:
        transformed['system/etc/default_wallpaper.png'] = wallpaper_data
    # Do not replace or regenerate upstream notices. The manifest identifies the
    # original notice but does not claim complete third-party compliance.
    files={}
    for name,data in transformed.items():
        dest=output/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(data)
        files[name]={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)}
    report={'schema':1,'files':files,'values':values,
            'original_notice_sha256':hashlib.sha256(notice).hexdigest() if notice else None,
            'notice_present_in_source':notice is not None,
            'notice_preserved_in_source':notice is not None,'notice_completeness_verified':False,
            'wallpaper_configured':wallpaper_data is not None,'wallpaper_runtime_verified':False,'launcher_configured':False,'installed':False,'boot_verified':False,
            'warning':'Overlay only; candidate-specific installer must preserve SELinux labels, validate effective properties and retain complete upstream notices.'}
    (output/'branding-manifest.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--profile',required=True);parser.add_argument('--boot-animation',required=True)
    parser.add_argument('--wallpaper',help='PNG default wallpaper for fresh guest data')
    args=parser.parse_args()
    print(json.dumps(stage(args.source,args.output,args.profile,args.boot_animation,args.wallpaper),indent=2,ensure_ascii=False))
