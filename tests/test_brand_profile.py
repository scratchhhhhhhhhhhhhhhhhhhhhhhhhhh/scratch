import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path('guest-tools').resolve()))
from brand_profile import DEFAULT, load, validate
from make_boot_animation import build


class BrandProfileTest(unittest.TestCase):
    def test_example_and_animation(self):
        profile=load('guest-tools/brand-profile.example.json')
        self.assertEqual(profile['os_label'], 'EMU_BRAND OS')
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/'bootanimation.zip'
            build(out,profile)
            with zipfile.ZipFile(out) as z:
                self.assertEqual(z.read('desc.txt'),b'960 540 12\np 0 0 part0\n')
                self.assertEqual(len(z.namelist()),25)
                self.assertTrue(all(i.compress_type==zipfile.ZIP_STORED for i in z.infolist()))
            with self.assertRaises(FileExistsError): build(out,profile)

    def test_requested_icon_is_used_as_animation_badge(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/'boot.zip'
            build(out, load('guest-tools/brand-profile.example.json'), Path('assets/nexus-engine.png'))
            with zipfile.ZipFile(out) as z:
                self.assertTrue(z.read('part0/00000.png').startswith(b'\x89PNG\r\n\x1a\n'))
                self.assertEqual(len(z.namelist()),25)

    def test_invalid_input_never_creates_output(self):
        for field, value in [('brand','../bad'),('os_label','\n'),('schema_version',True)]:
            profile=copy.deepcopy(DEFAULT);profile[field]=value
            with tempfile.TemporaryDirectory() as tmp:
                out=Path(tmp)/'bootanimation.zip'
                with self.assertRaises(ValueError): build(out,profile)
                self.assertFalse(out.exists())
        for field,value in [('accent','#fff'),('badge_letter','AB')]:
            profile=copy.deepcopy(DEFAULT);profile['boot'][field]=value
            with self.assertRaises(ValueError): validate(profile)
        profile=copy.deepcopy(DEFAULT);profile['extra']='unexpected'
        with self.assertRaises(ValueError): validate(profile)

    def test_loader_rejects_oversized(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'profile.json';path.write_text(' '*8193)
            with self.assertRaises(ValueError): load(path)


if __name__=='__main__': unittest.main()
