import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'guest-os/tools'))
import patch_wifi_ipmemory as patch


def original():
    lines = patch.original_expected()
    return ('# before\n' + patch.HEADER + '\n    .registers 3\n\n'
            '    :try_start_0\n    ' + lines[0] + '\n    :try_end_0\n'
            '    .catch Landroid/os/RemoteException; {:try_start_0 .. :try_end_0} :catch_0\n'
            '    ' + lines[1] + '\n    :catch_0\n    ' + '\n    '.join(lines[2:]) +
            '\n.end method\n# after\n')


class WifiIpMemoryTests(unittest.TestCase):
    def test_patch_preserves_normal_call_and_logs_exception(self):
        result = patch.patch_smali(original())
        _, method = patch.method_parts(result)
        patch.assert_shape(method, patched=True)
        self.assertTrue(result.startswith('# before\n'))
        self.assertTrue(result.endswith('\n# after\n'))
        self.assertNotIn('throw p1', method)

    def test_fail_closed_on_drift_and_duplicate(self):
        for text in (original().replace('throw p1', 'return-void'),
                     original().replace('RemoteException', 'Exception'),
                     original().replace(':try_end_0\n', ':try_end_0\n    nop\n', 1),
                     original() + original()):
            with self.subTest(text=text), self.assertRaises(ValueError):
                patch.patch_smali(text)

    def test_wrong_range_is_rejected(self):
        with self.assertRaises(ValueError):
            patch.patch_smali(original().replace(':try_start_0 .. :try_end_0', ':try_start_0 .. :catch_0'))


if __name__ == '__main__':
    unittest.main()
