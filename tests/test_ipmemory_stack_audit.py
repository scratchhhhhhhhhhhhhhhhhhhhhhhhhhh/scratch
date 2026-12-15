import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('audit_ipmemory', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_ipmemory_stack.py')
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class IpMemoryAuditTests(unittest.TestCase):
    def test_exact_class_definition_and_callback_required(self):
        text = ("Class #0 -\n  Class descriptor  : 'Lother/Type;'\n"
                + audit.TARGET + "\n  name : 'lambda$fetchIpMemoryStore$3'\n"
                + "Class #1 -\n  Class descriptor  : '" + audit.TARGET + "'\n"
                + "  name : 'lambda$fetchIpMemoryStore$3'\n  code : throw v0\n"
                + "  name : 'anotherMethod'\n  code : return-void\n")
        found = audit.extract_method(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(len(found[0]['methods']), 1)
        self.assertIn('throw v0', found[0]['methods'][0]['disassembly'])
        self.assertNotIn('anotherMethod', found[0]['methods'][0]['disassembly'])

    def test_truncation_and_nonmatching_classes(self):
        self.assertEqual(audit.extract_method("Class #0 -\n  Class descriptor  : 'Lwrong;'\n"), [])
        text = ("Class #0 -\n  Class descriptor  : '" + audit.TARGET + "'\n"
                + " name : 'fetchIpMemoryStore'\n" + 'x' * 21000)
        self.assertTrue(audit.extract_method(text)[0]['methods'][0]['truncated'])


if __name__ == '__main__':
    unittest.main()
