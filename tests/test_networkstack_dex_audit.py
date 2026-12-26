import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('audit', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_networkstack_dex.py')
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class AuditTests(unittest.TestCase):
    def test_only_real_class_definitions_are_selected(self):
        text = ("Class #0 -\n  Class descriptor  : 'Lnot/Target;'\n"
                "invoke: Landroid/net/ConnectivityModuleConnector;\n"
                "Class #1 -\n  Class descriptor  : 'Landroid/net/ConnectivityModuleConnector$ModuleServiceConnection;'\n"
                " name : 'onServiceDisconnected'\n")
        result = audit.selected_classes(text)
        self.assertEqual(len(result), 1)
        self.assertIn('onServiceDisconnected', result[0]['disassembly'])
        self.assertFalse(result[0]['truncated'])

    def test_truncation_is_explicit(self):
        text = "Class #0 -\n  Class descriptor  : 'Landroid/net/ConnectivityModuleConnector;'\n" + 'x' * 40000
        self.assertTrue(audit.selected_classes(text)[0]['truncated'])


if __name__ == '__main__':
    unittest.main()
