import gzip
import importlib.util
from pathlib import Path
import tempfile
import unittest
import zipfile

spec=importlib.util.spec_from_file_location('stage',Path('guest-os/branding/stage.py'))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
PROFILE=Path('guest-tools/brand-profile.example.json').resolve()


def fixtures(root):
    source=root/'source';(source/'system/etc').mkdir(parents=True);(source/'vendor').mkdir()
    (source/'system/build.prop').write_text('# upstream\nro.build.version.release=11\nro.build.version.sdk=30\nro.product.brand=Old\n')
    (source/'vendor/build.prop').write_text('vendor.old=keep\n')
    (source/'default.prop').write_text('ro.secure=1\n')
    (source/'system/etc/NOTICE.html.gz').write_bytes(gzip.compress(b'<html>Upstream notices</html>'))
    animation=root/'boot.zip'
    with zipfile.ZipFile(animation,'x',compression=zipfile.ZIP_STORED) as z:
        z.writestr('desc.txt','960 540 12\np 0 0 part0\n');z.writestr('part0/00000.png',b'\x89PNG\r\n\x1a\nfixture')
    return source,animation


class BrandingTest(unittest.TestCase):
    def test_staging_only_preserves_sources_and_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source,animation=fixtures(root)
            before={p:p.read_bytes() for p in source.rglob('*') if p.is_file()}
            result=m.stage(source,root/'overlay',PROFILE,animation)
            self.assertFalse(result['installed']);self.assertFalse(result['notice_completeness_verified'])
            self.assertEqual(before,{p:p.read_bytes() for p in source.rglob('*') if p.is_file()})
            for name in m.FILES:
                values=m.props((root/'overlay'/name).read_bytes())
                self.assertEqual(values['ro.build.display.id'],'EMU_BRAND OS 1.0')
                self.assertEqual(values['ro.product.model'],'EMU_BRAND Player')
                self.assertEqual(values['ro.build.version.sdk'],'30')
                self.assertIn('Based on Android 11',values['ro.custom.version'])
            self.assertFalse((root/'overlay'/m.NOTICE).exists())
            with self.assertRaises(FileExistsError):m.stage(source,root/'overlay',PROFILE,animation)

    def test_refuses_wrong_version_duplicates_and_output_in_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source,animation=fixtures(root);system=source/'system/build.prop'
            system.write_text('ro.build.version.release=12\nro.build.version.sdk=30\n')
            with self.assertRaises(ValueError):m.stage(source,root/'out',PROFILE,animation)
            self.assertFalse((root/'out').exists())
            system.write_text('ro.build.version.release=11\nro.build.version.sdk=30\nro.build.version.sdk=30\n')
            with self.assertRaises(ValueError):m.stage(source,root/'out',PROFILE,animation)
            with self.assertRaises(ValueError):m.stage(source,source/'overlay',PROFILE,animation)

    def test_wallpaper_is_staged_for_android_default_without_claiming_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source,animation=fixtures(root)
            image=root/'wall.png'; image.write_bytes(b'\x89PNG\r\n\x1a\nfixture')
            result=m.stage(source,root/'overlay',PROFILE,animation,image)
            path=root/'overlay/system/etc/default_wallpaper.png'
            self.assertEqual(path.read_bytes(), image.read_bytes())
            self.assertEqual(m.props((root/'overlay/system/build.prop').read_bytes())['ro.config.wallpaper'], '/system/etc/default_wallpaper.png')
            self.assertTrue(result['wallpaper_configured'])
            self.assertFalse(result['wallpaper_runtime_verified'])
            self.assertFalse(result['boot_verified'])

    def test_missing_optional_default_prop_is_skipped_not_invented(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source,animation=fixtures(root)
            (source/'default.prop').unlink()
            result=m.stage(source,root/'overlay',PROFILE,animation)
            self.assertNotIn('default.prop',result['files'])
            self.assertIn('system/build.prop',result['files'])
            self.assertFalse((root/'overlay'/'default.prop').exists())

    def test_missing_upstream_notice_is_reported_not_invented(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source,animation=fixtures(root)
            (source/'system/etc/NOTICE.html.gz').unlink()
            result=m.stage(source,root/'overlay',PROFILE,animation)
            self.assertFalse(result['notice_present_in_source'])
            self.assertIsNone(result['original_notice_sha256'])
            self.assertFalse((root/'overlay'/m.NOTICE).exists())
            self.assertFalse(result['notice_completeness_verified'])

    def test_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source,animation=fixtures(root)
            default=source/'default.prop';default.unlink();default.symlink_to(source/'vendor/build.prop')
            with self.assertRaises(ValueError):m.stage(source,root/'out',PROFILE,animation)


if __name__=='__main__':unittest.main()
