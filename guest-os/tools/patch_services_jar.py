"""Patch the two in-process binder callbacks that block framework bring-up.

Android 11's `services.jar` starts `StorageManagerService` and
`RollbackManagerService` on the main thread.  Both call back into their own
process before returning:

* `StorageManagerService.snapshotAndMonitorLegacyStorageAppOp` registers a
  `PackageMonitor`, which reaches `ActivityManagerService.
  registerReceiverWithFeature` -- a method of the service it is calling from.
* `RollbackManagerServiceImpl.registerUserCallbacks` registers a session
  callback with `PackageInstaller`, which reaches
  `PackageInstallerService$Callbacks.register` in the same process.

Neither call is on a property, dexopt filter or timeout path.  They are the
two self-deadlock shapes seen in the Watchdog dumps; the sanctioned fix is to
skip the callbacks entirely in this disposable guest.

This rewrites the two method bodies to a bare `return-void`, keeping the rest
of the jar byte-for-byte.  It does not decompile or recompile Java, and it
does not touch the framework image format beyond the one file it installs.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib

DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'
SERVICE_CANDIDATES = ('/system/framework/services.jar', '/framework/services.jar')

# descriptor, method name, proto descriptor.
TARGETS = (
    ('Lcom/android/server/StorageManagerService;',
     'snapshotAndMonitorLegacyStorageAppOp',
     '(Landroid/os/UserHandle;)V'),
    ('Lcom/android/server/rollback/RollbackManagerServiceImpl;',
     'registerUserCallbacks',
     '(Landroid/os/UserHandle;)V'),
)
DEX_HEADER_SIZE = 112
DEX_ENDIAN_TAG = 0x12345678
RET_VOID = b'\x0e\x00'


def _uleb128(data, offset):
    result = 0
    shift = 0
    read = 0
    while True:
        if offset + read >= len(data):
            raise ValueError('unterminated uleb128 in DEX')
        byte = data[offset + read]
        read += 1
        result |= (byte & 0x7f) << shift
        if byte & 0x80 == 0:
            return result, offset + read
        shift += 7
        if shift > 35:
            raise ValueError('uleb128 exceeds five bytes in DEX')


def _sleb128(data, offset):
    result = 0
    shift = 0
    for _ in range(5):
        if offset >= len(data):
            raise ValueError('unterminated sleb128 in DEX')
        byte = data[offset]
        offset += 1
        result |= (byte & 0x7f) << shift
        shift += 7
        if not byte & 0x80:
            if byte & 0x40:
                result -= 1 << shift
            return result, offset
    raise ValueError('sleb128 exceeds five bytes in DEX')


def _load_dex(data, targets=TARGETS):
    targets = _target_keys(targets)
    if len(data) < DEX_HEADER_SIZE:
        raise ValueError('DEX is shorter than its header')
    if data[:8] not in (b'dex\n035\x00', b'dex\n036\x00', b'dex\n037\x00',
                        b'dex\n038\x00', b'dex\n039\x00'):
        raise ValueError('not a DEX file: bad magic')
    def u32(offset):
        return struct.unpack_from('<I', data, offset)[0]

    file_size, header_size, endian_tag = u32(32), u32(36), u32(40)
    string_ids_size, string_ids_off = u32(56), u32(60)
    type_ids_size, type_ids_off = u32(64), u32(68)
    proto_ids_size, proto_ids_off = u32(72), u32(76)
    method_ids_size, method_ids_off = u32(88), u32(92)
    class_defs_size, class_defs_off = u32(96), u32(100)
    if endian_tag != DEX_ENDIAN_TAG:
        raise ValueError('DEX endian tag is not little-endian')
    if file_size != len(data):
        raise ValueError('DEX file size header does not match the buffer')
    if header_size != DEX_HEADER_SIZE:
        raise ValueError('unexpected DEX header size')
    if not string_ids_size or not type_ids_size or not proto_ids_size:
        raise ValueError('DEX is missing required string/type/proto tables')
    if not method_ids_size or not class_defs_size:
        raise ValueError('DEX has no methods or class definitions')

    string_offsets = [struct.unpack_from('<I', data, string_ids_off + i * 4)[0]
                      for i in range(string_ids_size)]
    # Keep MUTF-8 strings as bytes. The table can contain surrogate and overlong
    # encodings Python's strict UTF-8 decoder rejects, and the patch only needs
    # to compare the ASCII target identifiers.
    strings = []
    for offset in string_offsets:
        if offset >= len(data):
            raise ValueError('string offset is outside the DEX')
        _, start = _uleb128(data, offset)
        end = data.index(b'\x00', start)
        strings.append(data[start:end])

    type_descriptors = []
    for i in range(type_ids_size):
        idx = struct.unpack_from('<I', data, type_ids_off + i * 4)[0]
        if idx >= len(strings):
            raise ValueError('type descriptor index is outside the string table')
        type_descriptors.append(strings[idx])

    proto_descriptors = []
    for i in range(proto_ids_size):
        base = proto_ids_off + i * 12
        shorty_idx, return_type_idx, parameters_off = struct.unpack_from('<III', data, base)
        if shorty_idx >= len(strings) or return_type_idx >= len(type_descriptors):
            raise ValueError('proto id is outside its table')
        return_descriptor = type_descriptors[return_type_idx]
        parameters = []
        if parameters_off:
            size = struct.unpack_from('<I', data, parameters_off)[0]
            parameters_off += 4
            for p in range(size):
                tidx = struct.unpack_from('<H', data, parameters_off + p * 2)[0]
                if tidx >= len(type_descriptors):
                    raise ValueError('proto parameter type is outside the type table')
                parameters.append(type_descriptors[tidx])
        proto_descriptors.append(b'(' + b''.join(parameters) + b')' + return_descriptor)

    wanted = set(targets)
    target_methods = {}
    for i in range(method_ids_size):
        base = method_ids_off + i * 8
        class_idx, proto_idx, name_idx = struct.unpack_from('<HHI', data, base)
        if class_idx >= len(type_descriptors) or proto_idx >= len(proto_descriptors):
            raise ValueError('method id is outside its table')
        if name_idx >= len(strings):
            raise ValueError('method name index is outside the string table')
        descriptor = (type_descriptors[class_idx], strings[name_idx],
                      proto_descriptors[proto_idx])
        if descriptor in set(targets):
            target_methods.setdefault(descriptor, []).append(i)

    return (string_ids_size, type_descriptors, class_defs_size,
            class_defs_off, target_methods)


def _display_bytes(value):
    return value.decode('ascii', 'replace') if isinstance(value, bytes) else str(value)


def _diagnose_targets(data, targets):
    """Return compact structural facts about target methods in one DEX."""
    wanted_targets = _target_keys(targets)
    out = []
    try:
        _, type_descriptors, class_defs_size, class_defs_off, target_methods = \
            _load_dex(data, wanted_targets)
    except Exception as error:
        return [f'parse:{type(error).__name__}:{error}']
    for key, indexes in sorted(target_methods.items(), key=lambda item: _display_target(item[0])):
        class_name, method_name, proto_name = _display_target(key)
        out.append(f'target ids={indexes} {class_name}.{method_name}{proto_name}')
    target_classes = {key[0] for key in wanted_targets}
    for class_def in _class_defs(data, class_defs_size, class_defs_off):
        class_idx = class_def[0]
        if class_idx >= len(type_descriptors):
            out.append(f'bad-class-idx={class_idx}')
            continue
        descriptor = type_descriptors[class_idx]
        if descriptor not in target_classes:
            continue
        try:
            methods = list(_class_methods(data, class_def, class_defs_size, class_defs_off))
        except Exception as error:
            out.append(f'class={_display_bytes(descriptor)} error={type(error).__name__}:{error}')
            continue
        compact = ','.join(f'{method}:{code_off}' for method, code_off in methods)
        out.append(f'class={_display_bytes(descriptor)} data={class_def[6]} methods={compact or "none"}')
    return out[:24]


def _class_defs(data, class_defs_size, class_defs_off):
    for i in range(class_defs_size):
        base = class_defs_off + i * 32
        values = struct.unpack_from('<IIIIIIII', data, base)
        yield values


def _class_methods(data, class_def, class_defs_size, class_defs_off):
    """Yield (method_idx, code_off) for direct and virtual methods."""
    class_idx, access_flags, superclass_idx, interfaces_off, source_file_idx, \
        annotations_off, class_data_off, static_values_off = class_def
    if class_data_off == 0:
        return
    if class_data_off >= len(data):
        raise ValueError('class data offset is outside the DEX')
    offset = class_data_off
    static_fields_size, offset = _uleb128(data, offset)
    instance_fields_size, offset = _uleb128(data, offset)
    direct_methods_size, offset = _uleb128(data, offset)
    virtual_methods_size, offset = _uleb128(data, offset)
    for _ in range(static_fields_size + instance_fields_size):
        _, offset = _uleb128(data, offset)   # field_idx_diff
        _, offset = _uleb128(data, offset)   # access_flags
    for size in (direct_methods_size, virtual_methods_size):
        method_idx = 0  # encoded method indices restart for each list
        for _ in range(size):
            diff, offset = _uleb128(data, offset)
            _, offset = _uleb128(data, offset)  # access_flags
            code_off, offset = _uleb128(data, offset)
            method_idx += diff
            yield method_idx, code_off


def _patch_code(data, code_off):
    if code_off == 0:
        raise ValueError('target method has no code')
    if code_off + 16 > len(data):
        raise ValueError('code item is outside the DEX')
    registers_size, ins_size, outs_size, tries_size = struct.unpack_from('<HHHH', data, code_off)
    debug_info_off, insns_size = struct.unpack_from('<II', data, code_off + 8)
    insns_size = int(insns_size)
    if registers_size == 0 and ins_size == 0:
        raise ValueError('code item has no registers')
    start = code_off + 16
    end = start + insns_size * 2
    if end > len(data):
        raise ValueError('insns are outside the DEX')
    updated = bytearray(data)
    # Preserve the complete code_item footprint, including try/catch data and
    # debug metadata: the DEX map describes a packed sequence of code items.
    # Clearing tries_size would make ART misparse the next item's header.
    # Keep move-exception opcodes at handler entries so the verifier still sees
    # valid handlers even though execution returns before entering the try block.
    handlers = []
    if tries_size:
        table = end + (2 if insns_size & 1 else 0)
        cursor = table + tries_size * 8
        count, cursor = _uleb128(data, cursor)
        for _ in range(count):
            size, cursor = _sleb128(data, cursor)
            for _ in range(abs(size)):
                _, cursor = _uleb128(data, cursor)
                addr, cursor = _uleb128(data, cursor)
                handlers.append(addr)
            if size <= 0:
                addr, cursor = _uleb128(data, cursor)
                handlers.append(addr)
    updated[start:end] = b'\x00' * (end - start)
    for addr in handlers:
        if addr >= insns_size:
            raise ValueError('catch handler is outside the instruction stream')
        pos = start + addr * 2
        if data[pos] == 0x0d:  # move-exception, including its destination register
            updated[pos:pos + 2] = data[pos:pos + 2]
    updated[start:start + 2] = RET_VOID
    return bytes(updated), {'code_off': code_off, 'insns_size': insns_size,
                            'tries_size': tries_size, 'debug_info_off': debug_info_off}


def _target_keys(targets):
    normalized = []
    for descriptor, method, proto in targets:
        def one(value):
            return value if isinstance(value, bytes) else value.encode('ascii')
        normalized.append((one(descriptor), one(method), one(proto)))
    return tuple(normalized)


def _display_target(item):
    result = []
    for value in item:
        result.append(value.decode('ascii', 'replace') if isinstance(value, bytes)
                      else str(value))
    return tuple(result)


def patch_dex(data, targets=TARGETS, require=True):
    wanted_targets = _target_keys(targets)
    (_, type_descriptors, class_defs_size, class_defs_off,
     target_methods) = _load_dex(data, wanted_targets)
    original = data
    if not target_methods:
        if require:
            raise ValueError('none of the target methods exist in this DEX')
        # A multidex jar can contain a large unrelated classes.dex; the caller
        # aggregates the multidex jar as a whole.
        return data, []
    # Map class descriptor -> class_def entries index.
    target_descriptors = {c for c, _, _ in wanted_targets}
    patched = []
    work = bytearray(data)
    for class_def in _class_defs(original, class_defs_size, class_defs_off):
        class_idx = class_def[0]
        if class_idx >= len(type_descriptors):
            raise ValueError('class definition is outside the type table')
        descriptor = type_descriptors[class_idx]
        if descriptor not in target_descriptors:
            continue
        for method_idx, code_off in _class_methods(original, class_def, class_defs_size,
                                                     class_defs_off):
            # Resolve the exact target for this method index.
            target = None
            for descriptor_key, methods in target_methods.items():
                if method_idx in methods:
                    target = descriptor_key
                    break
            if target is None:
                continue
            # Only patch a method whose class matches its method id's class.
            method_class = target[0]
            if method_class != descriptor:
                continue
            work, info = _patch_code(bytes(work), code_off)
            class_name, method_name, proto_name = _display_target(target)
            patched.append({'class': class_name, 'method': method_name,
                            'proto': proto_name, **info})
    found = {(p['class'], p['method'], p['proto']) for p in patched}
    wanted = {_display_target(item) for item in wanted_targets}
    missing = wanted - found
    if missing and require:
        candidates = _diagnose_targets(original, targets)
        raise ValueError('patch did not find: ' + ', '.join('.'.join(item) for item in sorted(missing))
                         + '; ' + (' | '.join(candidates) or 'no diagnostics'))
    if not patched:
        return data, []
    updated = _fix_dex_checksum(bytes(work))
    return updated, patched


def _fix_dex_checksum(data):
    updated = bytearray(data)
    updated[12:32] = hashlib.sha1(updated[32:]).digest()
    updated[8:12] = struct.pack('<I', zlib.adler32(updated[12:]))
    return bytes(updated)


def validate_jar(jar_bytes, dexdump=None):
    """Validate root DEX entries, integrity and the SystemServer class definition.

    Structural checks are not a substitute for ART verification. If provided,
    dexdump is also run on every DEX as an independent parser.
    """
    with zipfile.ZipFile(io.BytesIO(jar_bytes)) as jar:
        entries = jar.infolist()
        names = [entry.filename for entry in entries]
        if len(names) != len(set(names)):
            raise ValueError('services.jar has duplicate entries')
        if 'classes.dex' not in names:
            raise ValueError('services.jar is missing root classes.dex')
        dex_entries = []
        for entry in entries:
            if not entry.filename.endswith('.dex'):
                continue
            if not re.fullmatch(r'classes(?:[2-9]|[1-9][0-9]+)?\.dex', entry.filename):
                raise ValueError('unexpected or nested DEX entry: ' + entry.filename)
            if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError('unsupported DEX compression: ' + entry.filename)
            data = jar.read(entry)  # also verifies the ZIP CRC
            if data[12:32] != hashlib.sha1(data[32:]).digest() or \
                    data[8:12] != struct.pack('<I', zlib.adler32(data[12:])):
                raise ValueError('DEX checksum mismatch: ' + entry.filename)
            _, types, count, offset, _ = _load_dex(data, ())
            definitions = []
            for item in _class_defs(data, count, offset):
                if item[0] >= len(types):
                    raise ValueError('class definition index outside type table')
                definitions.append(types[item[0]])
            if entry.filename == 'classes.dex':
                if b'Lcom/android/server/SystemServer;' not in definitions:
                    raise ValueError('SystemServer is not defined in root classes.dex')
            if dexdump:
                with tempfile.TemporaryDirectory(prefix='services-dexdump-') as directory:
                    dex = Path(directory) / entry.filename
                    dex.write_bytes(data)
                    result = subprocess.run([str(dexdump), str(dex)], capture_output=True,
                                            text=True, errors='replace', timeout=300)
                    if result.returncode:
                        raise ValueError('dexdump failed for ' + entry.filename + ': ' + result.stderr[-2000:])
                    if entry.filename == 'classes.dex' and 'Lcom/android/server/SystemServer;' not in result.stdout:
                        raise ValueError('dexdump did not confirm SystemServer')
            # Uncompressed DEX must be aligned for Android's direct mmap.
            if entry.compress_type == zipfile.ZIP_STORED:
                offset = entry.header_offset
                if jar_bytes[offset:offset + 4] != b'PK\x03\x04':
                    raise ValueError('invalid ZIP local header')
                name_len, extra_len = struct.unpack_from('<HH', jar_bytes, offset + 26)
                if (offset + 30 + name_len + extra_len) % 4:
                    raise ValueError('unaligned stored DEX: ' + entry.filename)
            dex_entries.append(entry.filename)
        numbers = sorted(1 if name == 'classes.dex' else int(name[7:-4]) for name in dex_entries)
        if numbers != list(range(1, len(numbers) + 1)):
            raise ValueError('services.jar has a multidex numbering gap')
        return {'dex_entries': dex_entries, 'system_server': 'classes.dex',
                'dexdump_verified': bool(dexdump)}


# Diagnostic-only: avoid the early fallback wallpaper bind, while retaining
# creation of the WallpaperData object. It may leave fallback connection null;
# multi-display wallpaper behavior is not certified.
WALLPAPER_INIT = ('Lcom/android/server/wallpaper/WallpaperManagerService;',
                  'initializeFallbackWallpaper', '()V')
WALLPAPER_BIND = ('Lcom/android/server/wallpaper/WallpaperManagerService;',
                  'bindWallpaperComponentLocked',
                  '(Landroid/content/ComponentName;ZZLcom/android/server/wallpaper/'
                  'WallpaperManagerService$WallpaperData;Landroid/os/IRemoteCallback;)Z')


def patch_wallpaper_fallback(data):
    """NOP only the unused-result fallback bind call in its defining method."""
    targets = (WALLPAPER_INIT, WALLPAPER_BIND)
    _, types, count, class_off, ids = _load_dex(data, targets)
    keys = _target_keys(targets)
    if not all(key in ids for key in keys):
        return data, []
    if any(len(ids[key]) != 1 for key in keys):
        raise ValueError('ambiguous wallpaper method ids')
    init_id, bind_id = (ids[key][0] for key in keys)
    code_offsets = []
    for cls in _class_defs(data, count, class_off):
        if cls[0] >= len(types):
            raise ValueError('wallpaper class index outside type table')
        if types[cls[0]] == keys[0][0]:
            code_offsets.extend(off for method, off in _class_methods(data, cls, count, class_off)
                                if method == init_id)
    if len(code_offsets) != 1 or not code_offsets[0]:
        raise ValueError('wallpaper initializer is missing or ambiguous')
    code = code_offsets[0]
    if code + 16 > len(data):
        raise ValueError('wallpaper code header outside DEX')
    count_insns = struct.unpack_from('<I', data, code + 12)[0]
    start, end = code + 16, code + 16 + count_insns * 2
    if end > len(data):
        raise ValueError('wallpaper instructions outside DEX')
    # Both invoke-direct and invoke-virtual forms have a 16-bit method id as
    # the second of three code units. Require exactly one matching call site.
    # Refuse if the result is consumed; source-family code ignores the result.
    calls = []
    for off in range(start, end - 5, 2):
        if data[off] in (0x6e, 0x70, 0x74, 0x76) and struct.unpack_from('<H', data, off + 2)[0] == bind_id:
            calls.append(off)
    if len(calls) != 1:
        raise ValueError('expected one fallback wallpaper bind invocation; found ' + str(len(calls)))
    off = calls[0]
    if off + 6 < end and data[off + 6] in (0x0a, 0x0b, 0x0c):
        raise ValueError('fallback bind return value is consumed')
    work = bytearray(data)
    work[off:off + 6] = b'\x00' * 6
    return _fix_dex_checksum(bytes(work)), [{'class': WALLPAPER_INIT[0],
            'method': WALLPAPER_INIT[1], 'proto': WALLPAPER_INIT[2],
            'operation': 'nop_unused_fallback_bind', 'code_off': code,
            'invoke_off': off, 'bind_method_idx': bind_id}]


# Diagnostic-only: extend the two inlined uses of Watchdog.DEFAULT_TIMEOUT.
# The 30-second polling interval remains unchanged. The static final field's
# encoded metadata remains 60000, so reflective reads are not changed.
WATCHDOG_TARGETS = (
    ('Lcom/android/server/Watchdog;', '<init>', '()V'),
    ('Lcom/android/server/Watchdog;', 'addThread', '(Landroid/os/Handler;)V'),
)


def patch_watchdog_timeout(data):
    keys = _target_keys(WATCHDOG_TARGETS)
    _, types, count, class_off, ids = _load_dex(data, WATCHDOG_TARGETS)
    definitions = [cls for cls in _class_defs(data, count, class_off)
                   if cls[0] < len(types) and types[cls[0]] == keys[0][0]]
    # Other DEX files may contain references to only one Watchdog method but
    # not define the class. They must not be mistaken for a partial definition.
    if not definitions:
        return data, []
    if len(definitions) != 1 or any(key not in ids or len(ids[key]) != 1 for key in keys):
        raise ValueError('Watchdog target methods missing or ambiguous')
    work = bytearray(data)
    report = []
    for key in keys:
        offsets = []
        for cls in _class_defs(data, count, class_off):
            if cls[0] >= len(types):
                raise ValueError('Watchdog class index outside type table')
            if types[cls[0]] == key[0]:
                offsets.extend(off for mid, off in _class_methods(data, cls, count, class_off)
                               if mid == ids[key][0])
        if len(offsets) != 1 or not offsets[0] or offsets[0] + 16 > len(data):
            raise ValueError('Watchdog method code missing or ambiguous')
        code = offsets[0]
        count_insns = struct.unpack_from('<I', data, code + 12)[0]
        start, end = code + 16, code + 16 + count_insns * 2
        if end > len(data):
            raise ValueError('Watchdog code outside DEX')
        # const-wide/32 vAA, 60000 is a 3-code-unit instruction. Require a
        # single occurrence in each known method, with its exact original value.
        matches = [off for off in range(start, end - 5, 2)
                   if data[off] == 0x17 and data[off + 2:off + 6] == struct.pack('<i', 60000)]
        if len(matches) != 1:
            raise ValueError('expected one Watchdog timeout literal in ' +
                             _display_bytes(key[1]) + '; found ' + str(len(matches)))
        off = matches[0]
        struct.pack_into('<i', work, off + 2, 300000)
        report.append({'class': _display_bytes(key[0]), 'method': _display_bytes(key[1]),
                       'proto': _display_bytes(key[2]), 'operation': 'diagnostic_watchdog_timeout',
                       'instruction_off': off, 'from_ms': 60000, 'to_ms': 300000})
    return _fix_dex_checksum(bytes(work)), report


# The candidate's audited getCompletionStateLocked uses six code units to
# load mWaitMax and divide it by two. Replace those units in place with fixed
# wide constants, retaining all branch offsets and register assignments. This
# deliberately changes custom per-checker timeouts too, and is diagnostic
# only; isOverdueLocked is patched separately to the same overdue threshold.
HANDLER_CHECKER_TARGET = (
    'Lcom/android/server/Watchdog$HandlerChecker;', 'getCompletionStateLocked', '()I',
)
HANDLER_CHECKER_ORIGINAL = bytes.fromhex(
    '53621de0 bc20 53621ee0 16040200 9e040204 31040004 3b040400'
)
HANDLER_CHECKER_REPLACEMENT = bytes.fromhex(
    '53621de0 bc20 1702e0930400 1704f0490200 31040004 3b040400'
)


def patch_handler_checker_timeout(data):
    key = _target_keys((HANDLER_CHECKER_TARGET,))[0]
    _, types, count, class_off, ids = _load_dex(data, (HANDLER_CHECKER_TARGET,))
    definitions = [cls for cls in _class_defs(data, count, class_off)
                   if cls[0] < len(types) and types[cls[0]] == key[0]]
    if not definitions:
        return data, []
    if len(definitions) != 1 or len(ids.get(key, [])) != 1:
        raise ValueError('HandlerChecker completion method missing or ambiguous')
    offsets = [off for mid, off in _class_methods(data, definitions[0], count, class_off)
               if mid == ids[key][0]]
    if len(offsets) != 1 or not offsets[0] or offsets[0] + 16 > len(data):
        raise ValueError('HandlerChecker completion code missing or ambiguous')
    code = offsets[0]
    units = struct.unpack_from('<I', data, code + 12)[0]
    start, end = code + 16, code + 16 + units * 2
    if end > len(data):
        raise ValueError('HandlerChecker code outside DEX')
    matches = [off for off in range(start, end - len(HANDLER_CHECKER_ORIGINAL) + 1, 2)
               if data[off:off + len(HANDLER_CHECKER_ORIGINAL)] == HANDLER_CHECKER_ORIGINAL]
    if len(matches) != 1:
        raise ValueError('HandlerChecker completion bytecode differs from audited guest')
    off = matches[0]
    work = bytearray(data)
    work[off:off + len(HANDLER_CHECKER_ORIGINAL)] = HANDLER_CHECKER_REPLACEMENT
    return _fix_dex_checksum(bytes(work)), [{
        'class': HANDLER_CHECKER_TARGET[0], 'method': HANDLER_CHECKER_TARGET[1],
        'proto': HANDLER_CHECKER_TARGET[2], 'operation': 'diagnostic_handler_checker_timeout',
        'instruction_off': off + 6, 'half_ms': 150000, 'overdue_ms': 300000,
    }]


# In the pinned DEX, isOverdueLocked has 21 code units and exactly one
# alignment-padding code unit before the next code_item. Consume that padding
# to compare elapsed uptime against the same 300000ms threshold used by the
# completion method. mWaitMax itself remains unchanged: this is an equivalent
# comparison patch, not a claim that the stored field was updated.
HANDLER_OVERDUE_TARGET = (
    'Lcom/android/server/Watchdog$HandlerChecker;', 'isOverdueLocked', '()Z',
)
HANDLER_OVERDUE_ORIGINAL = bytes.fromhex(
    '556016e0 39001100 7100922e0000 0b00 53621de0 53641ee0 bb42 '
    '31000002 3d000400 1210 2802 1200 0f00'
)
HANDLER_OVERDUE_REPLACEMENT = bytes.fromhex(
    '556016e0 39001200 7100922e0000 0b00 53621de0 bc20 1702e0930400 '
    '31000002 3b000400 1210 2802 1200 0f00'
)


def patch_handler_overdue_timeout(data):
    key = _target_keys((HANDLER_OVERDUE_TARGET,))[0]
    _, types, count, class_off, ids = _load_dex(data, (HANDLER_OVERDUE_TARGET,))
    definitions = [cls for cls in _class_defs(data, count, class_off)
                   if cls[0] < len(types) and types[cls[0]] == key[0]]
    if not definitions:
        return data, []
    if len(definitions) != 1 or len(ids.get(key, [])) != 1:
        raise ValueError('HandlerChecker overdue method missing or ambiguous')
    offsets = [off for mid, off in _class_methods(data, definitions[0], count, class_off)
               if mid == ids[key][0]]
    if len(offsets) != 1 or not offsets[0] or offsets[0] + 16 > len(data):
        raise ValueError('HandlerChecker overdue code missing or ambiguous')
    code = offsets[0]
    registers, ins, outs, tries, debug_off, units = struct.unpack_from('<HHHHII', data, code)
    start = code + 16
    end = start + len(HANDLER_OVERDUE_ORIGINAL)
    if (registers, ins, outs, tries, units) != (7, 1, 0, 0, 21) or end + 2 > len(data):
        raise ValueError('HandlerChecker overdue code header differs from audited guest')
    if (data[start:end] != HANDLER_OVERDUE_ORIGINAL or data[end:end + 2] != b'\x00\x00'
            or end % 4 != 2):
        raise ValueError('HandlerChecker overdue bytecode or alignment differs from audited guest')
    work = bytearray(data)
    work[start:end + 2] = HANDLER_OVERDUE_REPLACEMENT
    struct.pack_into('<I', work, code + 12, 22)
    return _fix_dex_checksum(bytes(work)), [{
        'class': HANDLER_OVERDUE_TARGET[0], 'method': HANDLER_OVERDUE_TARGET[1],
        'proto': HANDLER_OVERDUE_TARGET[2], 'operation': 'diagnostic_handler_overdue_timeout',
        'code_off': code, 'overdue_ms': 300000, 'stored_wait_max_changed': False,
    }]


# This diagnostic deliberately suppresses only the observed disconnect callback.
# It is NOT a reconnect implementation: cached clients may use a dead binder.
NETWORK_DISCONNECT_TARGET = (
    'Landroid/net/ConnectivityModuleConnector$ModuleServiceConnection;',
    'onServiceDisconnected', '(Landroid/content/ComponentName;)V',
)
# Exact original instructions from the pinned guest services.jar audit.
NETWORK_DISCONNECT_INSTRUCTIONS = bytes.fromhex(
    '5423b7075420b6071a01234e7130f91d13000e00')


def patch_network_disconnect(data):
    key = _target_keys((NETWORK_DISCONNECT_TARGET,))[0]
    _, types, count, class_off, ids = _load_dex(data, (NETWORK_DISCONNECT_TARGET,))
    definitions = [cls for cls in _class_defs(data, count, class_off)
                   if cls[0] < len(types) and types[cls[0]] == key[0]]
    if not definitions:
        return data, []
    if len(definitions) != 1 or len(ids.get(key, [])) != 1:
        raise ValueError('network disconnect target missing or ambiguous')
    offsets = [off for mid, off in _class_methods(data, definitions[0], count, class_off)
               if mid == ids[key][0]]
    if len(offsets) != 1 or not offsets[0] or offsets[0] + 16 > len(data):
        raise ValueError('network disconnect code missing or ambiguous')
    code = offsets[0]
    registers, ins, outs, tries, debug, size = struct.unpack_from('<HHHHII', data, code)
    start = code + 16
    if ((registers, ins, outs, tries, size) != (4, 2, 3, 0, 10) or
            data[start:start + size * 2] != NETWORK_DISCONNECT_INSTRUCTIONS):
        raise ValueError('network disconnect bytecode differs from audited guest')
    work, detail = _patch_code(data, code)
    return _fix_dex_checksum(work), [{'class': NETWORK_DISCONNECT_TARGET[0],
        'method': NETWORK_DISCONNECT_TARGET[1], 'proto': NETWORK_DISCONNECT_TARGET[2],
        'operation': 'diagnostic_suppress_network_disconnect_fatal', **detail}]


HANDLER_CONSTRUCTOR_DECL = (
    '.method constructor <init>(Lcom/android/server/Watchdog;Landroid/os/Handler;Ljava/lang/String;J)V'
)
HANDLER_WAITMAX_SMALI = re.compile(
    r'(?m)^(?P<indent>[ \t]*)iput-wide\s+(?P<value>p4|v4),\s*(?:p0|v0),\s*'
    r'Lcom/android/server/Watchdog\$HandlerChecker;->mWaitMax:J\s*$'
)


def patch_handler_constructor_smali(text):
    """Insert a fixed long immediately before the audited mWaitMax store."""
    start = text.find(HANDLER_CONSTRUCTOR_DECL)
    if start < 0 or text.find(HANDLER_CONSTRUCTOR_DECL, start + 1) >= 0:
        raise ValueError('HandlerChecker constructor missing or ambiguous')
    end = text.find('.end method', start)
    if end < 0:
        raise ValueError('HandlerChecker constructor is unterminated')
    body = text[start:end]
    matches = list(HANDLER_WAITMAX_SMALI.finditer(body))
    if len(matches) != 1:
        raise ValueError('HandlerChecker mWaitMax store missing or ambiguous')
    match = matches[0]
    replacement = match.group('indent') + 'const-wide/32 ' + match.group('value') + ', 0x493e0\n' + match.group(0)
    body = body[:match.start()] + replacement + body[match.end():]
    return text[:start] + body + text[end:]


def reassemble_handler_constructor(data, smali_dir):
    """Diagnostic only: rebuild the containing DEX with pinned smali tools."""
    tools = Path(smali_dir)
    checks = {'baksmali-2.5.2.jar': 'd3116248cce4f82ec5a31eb7f95ee75daff42ddf6eed0ab573973dc53fbad2e5',
              'smali-2.5.2.jar': '9544299578b16f771d8aa8eaefe0d3718ca03478c16f3c356f2fcf1366bfb116'}
    for name, digest in checks.items():
        if hashlib.sha256((tools / name).read_bytes()).hexdigest() != digest:
            raise ValueError('smali tool hash mismatch: ' + name)
    with tempfile.TemporaryDirectory(prefix='handler-smali-') as td:
        root = Path(td)
        dex, output, directory = root / 'input.dex', root / 'output.dex', root / 'smali'
        dex.write_bytes(data)
        subprocess.run(['java', '-Xmx4g', '-jar', str(tools / 'baksmali-2.5.2.jar'),
                        'disassemble', '--api', '30', '-o', str(directory), str(dex)],
                       check=True, timeout=900)
        target = directory / 'com/android/server/Watchdog$HandlerChecker.smali'
        before = target.read_text()
        target.write_text(patch_handler_constructor_smali(before))
        subprocess.run(['java', '-Xmx4g', '-jar', str(tools / 'smali-2.5.2.jar'),
                        'assemble', '--api', '30', '-o', str(output), str(directory)],
                       check=True, timeout=900)
        rebuilt = output.read_bytes()
        _load_dex(rebuilt, (HANDLER_CHECKER_TARGET,))
        return rebuilt



INPUT_POLICY_CLASS = 'Lcom/android/server/policy/PhoneWindowManager;'
INPUT_POINTER_CLASS = 'Lcom/android/server/wm/PointerEventDispatcher;'
INPUT_POLICY_SIGNATURE = 'interceptKeyBeforeDispatching(Landroid/os/IBinder;Landroid/view/KeyEvent;I)J'
INPUT_POINTER_SIGNATURE = 'onInputEvent(Landroid/view/InputEvent;)V'
INPUT_HELPER = 'nexusObserveInput'


def patch_input_observer_smali(text, kind):
    """Insert an isolated observer; these markers do not prove app delivery."""
    if kind == 'policy':
        cls, signature, arg = INPUT_POLICY_CLASS, INPUT_POLICY_SIGNATURE, 'p2'
        helper = """    invoke-virtual {p0}, Landroid/view/KeyEvent;->getKeyCode()I
    move-result v0
    const/4 v1, 0x3
    if-ne v0, v1, :done
    const-string v0, "NexusInputVerifier"
    const-string v1, "NEXUS_INPUT_DELIVERED type=POLICY_KEY key=3"
    invoke-static {v0, v1}, Landroid/util/Log;->i(Ljava/lang/String;Ljava/lang/String;)I
    :done
    return-void
"""
        parameter = 'Landroid/view/KeyEvent;'
    elif kind == 'pointer':
        cls, signature, arg = INPUT_POINTER_CLASS, INPUT_POINTER_SIGNATURE, 'p1'
        helper = """    instance-of v0, p0, Landroid/view/MotionEvent;
    if-eqz v0, :done
    check-cast p0, Landroid/view/MotionEvent;
    invoke-virtual {p0}, Landroid/view/MotionEvent;->getActionMasked()I
    move-result v0
    if-eqz v0, :log
    const/4 v1, 0x1
    if-ne v0, v1, :done
    :log
    const-string v0, "NexusInputVerifier"
    const-string v1, "NEXUS_INPUT_DELIVERED type=POINTER_TOUCH"
    invoke-static {v0, v1}, Landroid/util/Log;->i(Ljava/lang/String;Ljava/lang/String;)I
    :done
    return-void
"""
        parameter = 'Landroid/view/InputEvent;'
    else:
        raise ValueError('unknown input observer kind')
    if INPUT_HELPER in text:
        raise ValueError('input observer already exists')
    if not re.search(r'(?m)^\.class\s+[^\n]*\s' + re.escape(cls) + r'\s*$', text):
        raise ValueError('unexpected input observer class')
    pattern = re.compile(r'(?m)^\.method\s+[^\n]*\s' + re.escape(signature) + r'\s*$')
    methods = list(pattern.finditer(text))
    if len(methods) != 1:
        raise ValueError('input observer method missing or ambiguous: ' + signature)
    method = methods[0]
    end = text.find('.end method', method.end())
    if end < 0:
        raise ValueError('unterminated input observer method')
    body = text[method.end():end]
    registers = list(re.finditer(r'(?m)^\s*\.(?:locals|registers)\s+\d+\s*$', body))
    if len(registers) != 1:
        raise ValueError('input observer register directive missing or ambiguous')
    where = method.end() + registers[0].end()
    call = ('\n    invoke-static/range {' + arg + ' .. ' + arg + '}, ' + cls +
            '->' + INPUT_HELPER + '(' + parameter + ')V\n')
    result = text[:where] + call + text[where:]
    return result + ('\n.method private static ' + INPUT_HELPER + '(' + parameter + ')V\n'
                     '    .locals 2\n\n' + helper + '.end method\n')



def audit_input_observer_smali(original, rebuilt, kind):
    """Verify the host register frame and instruction sequence survived rebuild.

    This is a structural DEX audit, not an ART runtime verifier. Labels and
    debug directives can be relocated by assembly, so compare opcode order
    rather than their offsets; the helper call must be the sole new opcode.
    """
    if kind == 'policy':
        signature, arg = INPUT_POLICY_SIGNATURE, 'p2'
    elif kind == 'pointer':
        signature, arg = INPUT_POINTER_SIGNATURE, 'p1'
    else:
        raise ValueError('unknown input observer kind')

    def method(text):
        match = re.search(r'(?m)^\.method\s+[^\n]*\s' + re.escape(signature) + r'\s*$', text)
        if not match:
            raise ValueError('input observer method not found in audit')
        end = text.find('.end method', match.end())
        if end < 0:
            raise ValueError('unterminated input observer audit method')
        return text[match.end():end]

    def registers(body):
        match = re.findall(r'(?m)^\s*\.(locals|registers)\s+(\d+)\s*$', body)
        if len(match) != 1:
            raise ValueError('input observer audit register directive missing or ambiguous')
        return match[0]

    def instructions(body):
        return [line.strip() for line in body.splitlines()
                if re.match(r'^\s+[a-z][a-z0-9_/-]*(?:\s|$)', line)]

    before, after = method(original), method(rebuilt)
    if registers(before) != registers(after):
        raise ValueError('input observer modified host register frame')
    old, new = instructions(before), instructions(after)
    if not new or not re.match(r'invoke-static/range\s+\{' + arg + r'\s*\.\.\s*' + arg + r'\}', new[0]) or '->' + INPUT_HELPER + '(' not in new[0]:
        raise ValueError('input observer call missing or uses wrong argument')
    # Skip labels, not operations: branches can be renumbered after insertion.
    if [line.split()[0] for line in old] != [line.split()[0] for line in new[1:]]:
        raise ValueError('input observer changed host instruction sequence')
    marker = 'type=POLICY_KEY key=3' if kind == 'policy' else 'type=POINTER_TOUCH'
    if rebuilt.count('->' + INPUT_HELPER + '(') != 1 or rebuilt.count(marker) != 1:
        raise ValueError('input observer helper or marker missing or ambiguous')

def reassemble_input_observers(data, smali_dir, kinds):
    """Rebuild and independently disassemble DEX to audit observer packaging."""
    tools = Path(smali_dir)
    checks = {'baksmali-2.5.2.jar': 'd3116248cce4f82ec5a31eb7f95ee75daff42ddf6eed0ab573973dc53fbad2e5',
              'smali-2.5.2.jar': '9544299578b16f771d8aa8eaefe0d3718ca03478c16f3c356f2fcf1366bfb116'}
    for name, digest in checks.items():
        if hashlib.sha256((tools / name).read_bytes()).hexdigest() != digest:
            raise ValueError('smali tool hash mismatch: ' + name)
    paths = {'policy': 'com/android/server/policy/PhoneWindowManager.smali',
             'pointer': 'com/android/server/wm/PointerEventDispatcher.smali'}
    with tempfile.TemporaryDirectory(prefix='input-observer-') as td:
        root = Path(td)
        dex, rebuilt, directory, audit = root / 'in.dex', root / 'out.dex', root / 'smali', root / 'audit'
        dex.write_bytes(data)
        subprocess.run(['java', '-Xmx4g', '-jar', str(tools / 'baksmali-2.5.2.jar'),
                        'disassemble', '--api', '30', '-o', str(directory), str(dex)], check=True, timeout=900)
        originals = {}
        for kind in kinds:
            target = directory / paths[kind]
            originals[kind] = target.read_text()
            target.write_text(patch_input_observer_smali(originals[kind], kind))
        subprocess.run(['java', '-Xmx4g', '-jar', str(tools / 'smali-2.5.2.jar'),
                        'assemble', '--api', '30', '-o', str(rebuilt), str(directory)], check=True, timeout=900)
        result = rebuilt.read_bytes()
        _load_dex(result, ())
        subprocess.run(['java', '-Xmx4g', '-jar', str(tools / 'baksmali-2.5.2.jar'),
                        'disassemble', '--api', '30', '-o', str(audit), str(rebuilt)], check=True, timeout=900)
        for kind in kinds:
            text = (audit / paths[kind]).read_text()
            audit_input_observer_smali(originals[kind], text, kind)
        return result

def patch_jar(jar_bytes, wallpaper_fallback=False, watchdog_timeout=False, network_disconnect=False, smali_dir=None):
    with zipfile.ZipFile(io.BytesIO(jar_bytes)) as source:
        entries = source.infolist()
        names = [e.filename for e in entries]
        if len(names) != len(set(names)):
            raise ValueError('services.jar has duplicate entries')
        dex_names = [n for n in names if re.fullmatch(r'classes(?:\d+)?\.dex', n)]
        if not dex_names:
            raise ValueError('services.jar has no classes*.dex entries')
        payloads = {e.filename: source.read(e) for e in entries}
        infos = {e.filename: e for e in entries}
        source_comment = source.comment
    original_dexs = {name: payloads[name] for name in dex_names}
    patched = []
    for name in dex_names:
        payloads[name], found = patch_dex(payloads[name], TARGETS, require=False)
        patched.extend(found)
    wanted = {_display_target(item) for item in _target_keys(TARGETS)}
    found = {(p['class'], p['method'], p['proto']) for p in patched}
    missing = wanted - found
    if missing:
        diagnostics = []
        for name in dex_names:
            try:
                details = _diagnose_targets(original_dexs[name], TARGETS)
            except Exception as error:
                details = [f'diagnostic:{type(error).__name__}:{error}']
            if details:
                diagnostics.append(f'{name}[' + '; '.join(details) + ']')
        raise ValueError('patch did not find: ' + ', '.join('.'.join(item) for item in sorted(missing))
                         + '; ' + (' | '.join(diagnostics) or 'no diagnostics'))
    if wallpaper_fallback:
        wallpaper_report = []
        for name in dex_names:
            payloads[name], found_wallpaper = patch_wallpaper_fallback(payloads[name])
            wallpaper_report.extend(found_wallpaper)
        if len(wallpaper_report) != 1:
            raise ValueError('expected exactly one fallback wallpaper initializer; found ' + str(len(wallpaper_report)))
        patched.extend(wallpaper_report)
    if watchdog_timeout:
        watchdog_report = []
        for name in dex_names:
            payloads[name], found_watchdog = patch_watchdog_timeout(payloads[name])
            watchdog_report.extend(found_watchdog)
        if len(watchdog_report) != len(WATCHDOG_TARGETS):
            raise ValueError('expected both Watchdog timeout sites; found ' + str(len(watchdog_report)))
        patched.extend(watchdog_report)
        checker_report = []
        for name in dex_names:
            payloads[name], found_checker = patch_handler_checker_timeout(payloads[name])
            checker_report.extend(found_checker)
        if len(checker_report) != 1:
            raise ValueError('expected exactly one HandlerChecker completion method; found ' + str(len(checker_report)))
        patched.extend(checker_report)
        overdue_report = []
        for name in dex_names:
            payloads[name], found_overdue = patch_handler_overdue_timeout(payloads[name])
            overdue_report.extend(found_overdue)
        if len(overdue_report) != 1:
            raise ValueError('expected exactly one HandlerChecker overdue method; found ' + str(len(overdue_report)))
        patched.extend(overdue_report)
    if network_disconnect:
        network_report = []
        for name in dex_names:
            payloads[name], found_network = patch_network_disconnect(payloads[name])
            network_report.extend(found_network)
        if len(network_report) != 1:
            raise ValueError('expected exactly one audited network disconnect callback; found ' + str(len(network_report)))
        patched.extend(network_report)
    if smali_dir is not None and not watchdog_timeout:
        raise ValueError('smali rebuild requires watchdog timeout diagnostic')
    if smali_dir is not None:
        matched = []
        for name in dex_names:
            _, types, _, _, _ = _load_dex(payloads[name], (HANDLER_CHECKER_TARGET,))
            if _target_keys((HANDLER_CHECKER_TARGET,))[0][0] in types:
                # A type reference can occur in a second DEX; only rebuild
                # the DEX which actually defined the patched method.
                _, checker = patch_handler_checker_timeout(original_dexs[name])
                if checker:
                    matched.append(name)
        if len(matched) != 1:
            raise ValueError('expected exactly one HandlerChecker DEX for smali rebuild')
        name = matched[0]
        payloads[name] = reassemble_handler_constructor(payloads[name], smali_dir)
        patched.append({'class': HANDLER_CHECKER_TARGET[0], 'method': '<init>',
                        'operation': 'diagnostic_store_handler_wait_max', 'to_ms': 300000,
                        'dex': name, 'tool': 'smali-2.5.2'})
        # Locate class definitions, not mere type references, across all DEXes.
        grouped = {}
        for kind, descriptor in (('policy', INPUT_POLICY_CLASS), ('pointer', INPUT_POINTER_CLASS)):
            matches = []
            for dex_name in dex_names:
                _, types, count, offset, _ = _load_dex(payloads[dex_name], ())
                if any(types[definition[0]] == descriptor.encode('ascii')
                       for definition in _class_defs(payloads[dex_name], count, offset)):
                    matches.append(dex_name)
            if len(matches) != 1:
                raise ValueError('expected exactly one input observer class: ' + descriptor)
            grouped.setdefault(matches[0], []).append(kind)
        for dex_name, kinds in grouped.items():
            payloads[dex_name] = reassemble_input_observers(payloads[dex_name], smali_dir, kinds)
            for kind in kinds:
                patched.append({'class': INPUT_POLICY_CLASS if kind == 'policy' else INPUT_POINTER_CLASS,
                                'operation': 'diagnostic_input_observation_not_window_delivery',
                                'dex': dex_name, 'tool': 'smali-2.5.2'})

    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as dest:
        dest.comment = source_comment
        for name in names:
            original = infos[name]
            info = zipfile.ZipInfo(name, date_time=original.date_time)
            info.compress_type = original.compress_type
            info.create_system = original.create_system
            info.create_version = original.create_version
            info.extract_version = original.extract_version
            info.flag_bits = original.flag_bits
            info.internal_attr = original.internal_attr
            info.external_attr = original.external_attr
            info.extra = original.extra
            if re.fullmatch(r'classes(?:\d+)?\.dex', name) and info.compress_type == zipfile.ZIP_STORED:
                # zipfile rewrites local headers; the original alignment is no
                # longer guaranteed. Add a valid padding extra field.
                base = out.tell() + 30 + len(name.encode('utf-8')) + len(info.extra)
                padding = (-base) % 4
                if padding:
                    info.extra += struct.pack('<HH', 0xd935, padding) + bytes(padding)
            info.comment = original.comment
            dest.writestr(info, payloads[name])
    return out.getvalue(), patched


def _run_debugfs(image, command, write=False):
    proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', command, str(image)],
                          capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL)
    if write and proc.returncode != 0:
        raise ValueError(f'debugfs failed for {command!r}: ' +
                         (proc.stdout + proc.stderr).strip())
    text = proc.stdout
    if any(token in text.lower() for token in
           ('filesystem full', 'not enough space', 'allocation failed')):
        raise ValueError(f'debugfs failed for {command!r}: ' + text.strip())
    return text


def _kind(image, guest):
    text = _run_debugfs(image, 'stat ' + guest)
    if 'Inode:' not in text:
        return 'absent'
    match = re.search(r'Type:\s*(\w+)', text)
    return match.group(1) if match else 'other'


def locate(image):
    for guest in SERVICE_CANDIDATES:
        kind = _kind(image, guest)
        if kind == 'regular':
            return guest
        if kind == 'symlink':
            match = re.search(r'Fast link dest:\s*"([^"]+)"',
                              _run_debugfs(image, 'stat ' + guest))
            if match:
                dest = match.group(1)
                if not dest.startswith('/'):
                    dest = str(Path(guest).parent / dest)
                if _kind(image, dest) == 'regular':
                    return dest
    raise ValueError('system image has no services.jar at a known path')


def install_on_image(image, scratch=None, wallpaper_fallback=False, watchdog_timeout=False, network_disconnect=False, smali_dir=None):
    image = Path(image)
    if scratch is None:
        scratch = Path(tempfile.mkdtemp(prefix='nexus-services-jar-'))
        cleanup = True
    else:
        scratch = Path(scratch)
        cleanup = False
    try:
        path = locate(image)
        original = scratch / 'services.jar'
        _run_debugfs(image, f'dump {path} {original}')
        if not original.is_file() or not original.read_bytes():
            raise ValueError('cannot read ' + path)
        original_bytes = original.read_bytes()
        patched_bytes, patched = patch_jar(original_bytes, wallpaper_fallback=wallpaper_fallback,
                                           watchdog_timeout=watchdog_timeout, network_disconnect=network_disconnect,
                                           smali_dir=smali_dir)
        label = scratch / 'services.jar.label'
        _run_debugfs(image, f'ea_get -f {label} {path} security.selinux')
        if not label.is_file() or not label.read_bytes():
            raise ValueError('missing SELinux label on ' + path)
        payload = scratch / 'services-patched.jar'
        payload.write_bytes(patched_bytes)
        _run_debugfs(image, f'rm {path}', True)
        _run_debugfs(image, f'write {payload} {path}', True)
        _run_debugfs(image, f'set_inode_field {path} mode 0100644', True)
        _run_debugfs(image, f'set_inode_field {path} uid 0', True)
        _run_debugfs(image, f'set_inode_field {path} gid 0', True)
        _run_debugfs(image, f'ea_set -f {label} {path} security.selinux', True)
        readback = scratch / 'services-readback.jar'
        _run_debugfs(image, f'dump {path} {readback}')
        if readback.read_bytes() != patched_bytes:
            raise ValueError('services.jar readback differs')
        verified_label = scratch / 'services-readback.label'
        _run_debugfs(image, f'ea_get -f {verified_label} {path} security.selinux')
        if not verified_label.is_file() or verified_label.read_bytes() != label.read_bytes():
            raise ValueError('services.jar SELinux label readback differs')
        info = _run_debugfs(image, 'stat ' + path)
        if not re.search(r'Mode:\s*0?644\b', info):
            raise ValueError('services.jar mode is not 0644')
        if not re.search(r'User:\s*0\b', info) or not re.search(r'Group:\s*0\b', info):
            raise ValueError('services.jar owner/group is not root:root')
        return {'target': path, 'patched': patched,
                'original_sha256': hashlib.sha256(original_bytes).hexdigest(),
                'patched_sha256': hashlib.sha256(patched_bytes).hexdigest(),
                'bytes': len(patched_bytes)}
    finally:
        if cleanup:
            shutil.rmtree(scratch, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, help='system image to inspect or patch')
    parser.add_argument('--verify-only', action='store_true',
                        help='patch in memory and report, without changing the image')
    args = parser.parse_args()
    scratch = Path(tempfile.mkdtemp(prefix='nexus-services-jar-'))
    try:
        if args.verify_only:
            path = locate(args.image)
            original = scratch / 'services.jar'
            _run_debugfs(args.image, f'dump {path} {original}')
            patched, report = patch_jar(original.read_bytes())
            print(json.dumps({'target': path, 'patched': report,
                              'patched_bytes': len(patched)}, indent=2))
        else:
            print(json.dumps(install_on_image(args.image, scratch), indent=2))
    except Exception as error:
        print(f'::error::SERVICES_PATCH_FAILURE={type(error).__name__}: {error}',
              file=sys.stderr)
        raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == '__main__':
    main()
