"""Bounded range downloader for experimental upstream ZIPs, without executing them.

Transport integrity only: output SHA-256 is a fingerprint, not publisher proof.
The server must return exact 206 Content-Range responses for every chunk.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import urllib.request

MAX=2_000_000_000
CHUNK=8*1024*1024
HEADERS={'User-Agent':'Nexus-Android11-candidate/1.0','Accept-Encoding':'identity'}


def request(url,start,end):
    req=urllib.request.Request(url,headers={**HEADERS,'Range':f'bytes={start}-{end}'})
    with urllib.request.urlopen(req,timeout=60) as response:
        if response.status!=206: raise ValueError('Server did not honor Range')
        header=response.headers.get('Content-Range','')
        match=re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',header)
        if not match or (int(match[1]),int(match[2]))!=(start,end): raise ValueError('Invalid Content-Range')
        total=int(match[3])
        if total>end and total<=MAX:
            data=response.read(end-start+2)
            if len(data)!=end-start+1: raise ValueError('Wrong chunk length')
            return total,data
        raise ValueError('Invalid or excessive source length')


def download(url,path):
    path=Path(path)
    total,_=request(url,0,0)
    with path.open('xb') as out:
        out.truncate(total)
        def block(start):
            end=min(start+CHUNK,total)-1
            last=None
            for _ in range(3):
                try:
                    size,data=request(url,start,end)
                    if size!=total: raise ValueError('Source size changed')
                    written=os.pwrite(out.fileno(),data,start)
                    if written!=len(data): raise OSError('Short write')
                    return
                except (OSError,ValueError) as error: last=error
            raise last
        with ThreadPoolExecutor(max_workers=6) as pool:
            for _ in pool.map(block,range(0,total,CHUNK)): pass
        out.flush();os.fsync(out.fileno())
    return total


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url');parser.add_argument('output')
    args=parser.parse_args()
    print('Downloaded bytes:',download(args.url,args.output),flush=True)
