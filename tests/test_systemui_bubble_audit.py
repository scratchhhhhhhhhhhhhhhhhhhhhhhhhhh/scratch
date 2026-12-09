import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('bubble_audit', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_systemui_bubbles.py')
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class BubbleAuditTests(unittest.TestCase):
    def test_extracts_only_requested_methods(self):
        data = '''Class #0            -
  Class descriptor  : 'Lcom/android/systemui/bubbles/BubbleDataRepository;'
    name          : '<init>'
    type          : '()V'
0000: invoke-static {v0}, Lkotlinx/coroutines/Dispatchers;.getIO:()V
    name          : 'addBubble'
    type          : '()V'
0001: unrelated
Class #1            -
  Class descriptor  : 'Lother/Other;'
    name          : '<init>'
0002: unrelated
'''
        result = audit.select_methods(data.splitlines(keepends=True))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['method'], '<init>')
        self.assertIn('Dispatchers', result[0]['disassembly'])
        self.assertNotIn('unrelated', result[0]['disassembly'])

    def test_captures_exact_keyguard_entry_points(self):
        data = ("Class #0 -\n  Class descriptor  : 'Lcom/android/systemui/keyguard/KeyguardService;'\n"
                "    name          : 'onCreate'\n0001: startServicesIfNeeded\n"
                "    name          : 'unrelated'\n0002: ignore\n")
        result = audit.select_methods(data.splitlines(keepends=True))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['method'], 'onCreate')
        self.assertIn('startServicesIfNeeded', result[0]['disassembly'])
        self.assertNotIn('ignore', result[0]['disassembly'])

    def test_startup_resource_selection_stays_in_resource_block(self):
        data = ('resource 0x7f010000 array/config_systemUIServiceComponents:\n'
                '  value: service A\n  value: service B\n'
                'resource 0x7f010001 bool/unrelated:\n  value: ignored\n'
                'resource 0x7f010002 bool/config_enableKeyguardService:\n  value: true\n')
        out = audit.select_startup_resources(data)
        self.assertIn('service A', out)
        self.assertIn('service B', out)
        self.assertIn('config_enableKeyguardService', out)
        self.assertNotIn('ignored', out)

    def test_only_matching_resource_names_and_context(self):
        text = 'resource x bool/unrelated\nresource x bool/config_enableBubbles\n  value false\nother\n'
        result = audit.select_bubble_resources(text)
        self.assertIn('config_enableBubbles', result)
        self.assertIn('value false', result)
        self.assertNotIn('bool/unrelated', result)
        self.assertEqual(audit.select_bubble_resources('nothing here\n'), '')


if __name__ == '__main__':
    unittest.main()
