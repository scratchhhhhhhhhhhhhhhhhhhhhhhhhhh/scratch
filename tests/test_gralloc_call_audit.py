import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('gralloc_audit', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_gralloc_calls.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class GrallocCallAuditTests(unittest.TestCase):
    def test_selects_direct_calls_not_unrelated_labels(self):
        text = ('0000 <open@plt>:\n' + 'outside\n' * 15 +
                '  41: e8 00 call 123 <drmSetMaster@plt>\n' + 'post\n' * 9 + 'unrelated\n')
        result = module.call_context(text)
        self.assertIn('drmSetMaster@plt', result)
        self.assertNotIn('0000 <open@plt>:', result)
        self.assertNotIn('unrelated', result)

    def test_no_calls_is_not_claim_of_absence(self):
        self.assertIn('no matching', module.call_context('open@plt'))


if __name__ == '__main__':
    unittest.main()
