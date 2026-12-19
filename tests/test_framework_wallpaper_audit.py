import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
import zipfile

from PIL import Image

spec = importlib.util.spec_from_file_location('wallpaper', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_framework_wallpaper.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class WallpaperAuditTests(unittest.TestCase):
    def test_image_and_invalid_asset_are_reported_not_assumed_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = Path(directory) / 'framework.apk'
            data = io.BytesIO()
            Image.new('RGB', (2, 2), (255, 0, 0)).save(data, format='PNG')
            with zipfile.ZipFile(apk, 'w') as archive:
                archive.writestr('res/drawable-nodpi/default_wallpaper.png', data.getvalue())
                archive.writestr('res/drawable/default_wallpaper.jpg', b'bad')
                archive.writestr('res/drawable/other.png', data.getvalue())
            records = module.inspect_apk(apk)
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0]['dimensions'], [2, 2])
            self.assertAlmostEqual(records[0]['mean_rgb_percent'], 100 / 3)
            self.assertTrue(records[0]['valid_image'])
            self.assertFalse(records[1]['valid_image'])


if __name__ == '__main__':
    unittest.main()
