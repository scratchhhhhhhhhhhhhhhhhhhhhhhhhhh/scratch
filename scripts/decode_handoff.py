#!/usr/bin/env python3
"""Decode GZ_<NAME>_<n>=<base64> chunks from a check-run annotation dump.

Usage: decode_handoff.py ANNOTATIONS_TXT OUTPUT_PREFIX

Reads the annotation messages (one per line, as produced by
`gh api repos/OWNER/REPO/check-runs/ID/annotations --paginate --jq '.[]|.message'`),
reassembles each named chunk series in index order, gunzips it, and writes
OUTPUT_PREFIX_NAME.txt. Standard library only, so it survives a sandbox reset.
"""
import base64
import collections
import re
import sys
import zlib


def decode(src, prefix):
    text = open(src, encoding='utf-8', errors='replace').read()
    chunks = collections.defaultdict(dict)
    for m in re.finditer(r'GZ_([A-Z_]+?)_(\d+)=([A-Za-z0-9+/=]+)', text):
        chunks[m.group(1)][int(m.group(2))] = m.group(3)
    results = {}
    for name, parts in sorted(chunks.items()):
        b64 = ''.join(parts[k] for k in sorted(parts))
        raw = base64.b64decode(b64 + '=' * (-len(b64) % 4))
        try:
            out = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw)
        except zlib.error as exc:
            out = b'ERR ' + str(exc).encode()
        with open(f'{prefix}_{name}.txt', 'wb') as fh:
            fh.write(out)
        results[name] = (len(parts), len(out))
    return results


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    for name, (n, size) in decode(sys.argv[1], sys.argv[2]).items():
        print(name, n, size)
