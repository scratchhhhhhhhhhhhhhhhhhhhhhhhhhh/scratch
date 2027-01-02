import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('assemble_disk',Path('guest-os/tools/assemble_disk.py'))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


def image(path, fill):
    data=bytearray(4096);data[1080:1082]=b'\x53\xef';data[2000:2004]=fill
    path.write_bytes(data)


class DiskTests(unittest.TestCase):
    def test_mbr_offsets_content_and_unchanged_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);inputs=[root/f'{i}.img' for i in range(3)]
            for path,fill in zip(inputs,(b'syst',b'vend',b'data')): image(path,fill)
            before=[p.read_bytes() for p in inputs];output=root/'disk.raw'
            manifest=m.assemble(inputs,output)
            self.assertFalse(manifest['bootable']);self.assertFalse(manifest['android_home_verified'])
            with output.open('rb') as f:
                header=f.read(512);self.assertEqual(header[510:512],b'\x55\xaa')
                for i,part in enumerate(manifest['partitions']):
                    entry=struct.unpack_from('<B3sB3sII',header,446+16*i)
                    self.assertEqual((entry[2],entry[4],entry[5]),(0x83,part['start_sector'],part['sectors']))
                    f.seek(part['start_sector']*512);self.assertEqual(f.read(4096),before[i])
            self.assertEqual(before,[p.read_bytes() for p in inputs])
            with self.assertRaises(FileExistsError):m.assemble(inputs,output)

    def test_invalid_rejected_before_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);paths=[root/f'{i}.img' for i in range(3)]
            for p in paths:image(p,b'test')
            paths[1].write_bytes(b'not ext4')
            with self.assertRaises(ValueError):m.assemble(paths,root/'disk')
            self.assertFalse((root/'disk').exists())
            with self.assertRaises(ValueError):m.layout([512,512,2**42])
            with self.assertRaises(ValueError):m.assemble([paths[0]]*3,root/'disk')


if __name__=='__main__':unittest.main()
