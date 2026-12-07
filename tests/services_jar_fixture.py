"""Minimal DEX fixture for the services.jar patch tests.

The fixture is deliberately tiny but is laid out as a real DEX: header,
string/type/proto/method/class-definition tables and aligned code items. It
does not try to be a compiler product; it exists so the offline patcher can be
tested without a framework image in the repository.
"""
import hashlib
import io
from pathlib import Path
import struct
import zipfile
import zlib

ULEB_PAD = b'\x00'


def _uleb128(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _align4(value):
    return (value + 3) & ~3


def _string_data(text):
    raw = text.encode('utf-8')
    utf16_length = len(text.encode('utf-16-le')) // 2
    return _uleb128(utf16_length) + raw + b'\x00'


def _encode_code(registers_size=1, ins_size=1, outs_size=0, tries_size=1,
                 debug_info_off=0, insns=b'\x1f\x00\x0e\x00'):
    header = struct.pack('<HHHHII', registers_size, ins_size, outs_size,
                         tries_size, debug_info_off, len(insns) // 2)
    return header + insns


def build_dex():
    strings = [
        'Lcom/android/server/StorageManagerService;',
        'Landroid/os/UserHandle;',
        'V',
        'Lcom/android/server/rollback/RollbackManagerServiceImpl;',
        'snapshotAndMonitorLegacyStorageAppOp',
        'registerUserCallbacks',
        'Lcom/android/server/SystemServer;',
    ]
    string_index = {s: i for i, s in enumerate(strings)}
    types = [
        string_index['Lcom/android/server/StorageManagerService;'],
        string_index['Landroid/os/UserHandle;'],
        string_index['V'],
        string_index['Lcom/android/server/rollback/RollbackManagerServiceImpl;'],
        string_index['Lcom/android/server/SystemServer;'],
    ]
    type_index = {descriptor: i for i, descriptor in enumerate((
        'Lcom/android/server/StorageManagerService;',
        'Landroid/os/UserHandle;',
        'V',
        'Lcom/android/server/rollback/RollbackManagerServiceImpl;',
        'Lcom/android/server/SystemServer;',
    ))}
    header_size = 112
    string_ids_off = header_size
    string_ids_size = len(strings)
    type_ids_off = string_ids_off + string_ids_size * 4
    type_ids_size = len(types)
    proto_ids_off = type_ids_off + type_ids_size * 4
    proto_ids_size = 2
    method_ids_off = proto_ids_off + proto_ids_size * 12
    method_ids_size = 2
    class_defs_off = method_ids_off + method_ids_size * 8
    class_defs_size = 3
    data_off = class_defs_off + class_defs_size * 32
    data_off = _align4(data_off)

    cursor = data_off
    string_offsets = []
    for text in strings:
        offset = _align4(cursor)
        cursor = offset
        string_offsets.append(offset)
        cursor += len(_string_data(text))

    proto_params_off = []
    for _ in range(proto_ids_size):
        offset = _align4(cursor)
        cursor = offset
        proto_params_off.append(offset)
        cursor += 4 + 2  # one parameter type

    code_offsets = []
    for _ in range(method_ids_size):
        offset = _align4(cursor)
        cursor = offset
        code_offsets.append(offset)
        cursor += len(_encode_code())

    class_data_offsets = []
    # method_idx_diff, access_flags, code_off. Each fixture class has exactly
    # one direct method, so the diff is the method's global index.
    for method_index, code_off in enumerate(code_offsets):
        offset = _align4(cursor)
        cursor = offset
        field_payload = _uleb128(0) + _uleb128(0)  # field_idx_diff, access_flags
        payload = _uleb128(method_index) + _uleb128(0x10000) + _uleb128(code_off)
        class_data_offsets.append(offset)
        # One synthetic instance field guards the two-value encoded_field parse.
        cursor += len(_uleb128(0) + _uleb128(1) + _uleb128(1) + _uleb128(0)
                      + field_payload + payload)

    file_size = cursor
    data = bytearray(file_size)

    def put(offset, payload):
        data[offset:offset + len(payload)] = payload

    put(0, b'dex\n035\x00')
    # Everything except magic/checksum/signature is already zero.
    put(36, struct.pack('<I', 112))
    put(40, struct.pack('<I', 0x12345678))
    put(52, struct.pack('<I', 0))  # map_off is not required by this fixture
    put(56, struct.pack('<I', string_ids_size))
    put(60, struct.pack('<I', string_ids_off))
    put(64, struct.pack('<I', type_ids_size))
    put(68, struct.pack('<I', type_ids_off))
    put(72, struct.pack('<I', proto_ids_size))
    put(76, struct.pack('<I', proto_ids_off))
    put(80, struct.pack('<I', 0))  # field_ids_size
    put(84, struct.pack('<I', 0))  # field_ids_off
    put(88, struct.pack('<I', method_ids_size))
    put(92, struct.pack('<I', method_ids_off))
    put(96, struct.pack('<I', class_defs_size))
    put(100, struct.pack('<I', class_defs_off))
    put(104, struct.pack('<I', file_size - data_off))
    put(108, struct.pack('<I', data_off))
    put(32, struct.pack('<I', file_size))

    for i, offset in enumerate(string_offsets):
        put(string_ids_off + i * 4, struct.pack('<I', offset))
        put(offset, _string_data(strings[i]))

    for i, descriptor_index in enumerate(types):
        put(type_ids_off + i * 4, struct.pack('<I', descriptor_index))

    # Two identical protos: (Landroid/os/UserHandle;)V.
    for i, params_off in enumerate(proto_params_off):
        put(proto_ids_off + i * 12,
            struct.pack('<III', string_index['V'], type_index['V'], params_off))
        put(params_off, struct.pack('<I', 1) + struct.pack('<H', type_index['Landroid/os/UserHandle;']))

    methods = [
        (type_index['Lcom/android/server/StorageManagerService;'], 0,
         string_index['snapshotAndMonitorLegacyStorageAppOp']),
        (type_index['Lcom/android/server/rollback/RollbackManagerServiceImpl;'], 1,
         string_index['registerUserCallbacks']),
    ]
    for i, (class_idx, proto_idx, name_idx) in enumerate(methods):
        put(method_ids_off + i * 8, struct.pack('<HHI', class_idx, proto_idx, name_idx))

    classes = [
        type_index['Lcom/android/server/StorageManagerService;'],
        type_index['Lcom/android/server/rollback/RollbackManagerServiceImpl;'],
    ]
    for i, (class_idx, code_off) in enumerate(zip(classes, code_offsets)):
        class_data_off = class_data_offsets[i]
        put(class_defs_off + i * 32,
            struct.pack('<IIIIIIII', class_idx, 0x00010008, type_index['V'],
                        0, 0, 0, class_data_off, 0))
        payload = _uleb128(0) + _uleb128(1) + _uleb128(1) + _uleb128(0) \
            + _uleb128(0) + _uleb128(0) \
            + _uleb128(i) + _uleb128(0x10000) + _uleb128(code_off)
        put(class_data_off, payload)
        put(code_offsets[i], _encode_code())

    put(class_defs_off + 2 * 32,
        struct.pack('<IIIIIIII', type_index['Lcom/android/server/SystemServer;'],
                    1, type_index['V'], 0, 0, 0, 0, 0))
    raw = bytes(data)
    raw = bytearray(raw)
    raw[12:32] = hashlib.sha1(raw[32:]).digest()
    raw[8:12] = struct.pack('<I', zlib.adler32(raw[12:]))
    return bytes(raw)


def build_services_jar():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as jar:
        for name, payload in (('classes.dex', build_dex()),
                              ('META-INF/MANIFEST.MF', b'Manifest-Version: 1.0\n')):
            info = zipfile.ZipInfo(name, date_time=(2021, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            jar.writestr(info, payload)
    return buffer.getvalue()


def build_services_jar_file(path):
    Path(path).write_bytes(build_services_jar())
    return Path(path)
