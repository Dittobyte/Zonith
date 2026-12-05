"""tools/settings_manifest.py still reads the settings menu as the game draws it.

    python tests/settings_manifest_test.py

Fails when a row of runtime/ui/menu.cpp ("TOTK_<KEY>" and its label) is missing from the manifest (a helper the tabs'
calls no longer reach, a call shape the reader does not know), when a metas[] key is left out, when a row lacks its
English label or description, or when the manifest says other than runtime/cfg.c about a key's default, values or
timing. No game files, no build.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import settings_manifest  # noqa: E402


class ManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = settings_manifest.build(ROOT)
        cls.by_key = {s['key']: s for s in cls.m['settings']}
        cls.cfg = (ROOT / 'runtime' / 'cfg.c').read_text(encoding='utf-8')
        cls.menu = (ROOT / 'runtime' / 'ui' / 'menu.cpp').read_text(encoding='utf-8')

    def test_every_metas_key_once(self):
        metas = settings_manifest.META.findall(settings_manifest.block(self.cfg, 'static const CfgMeta metas[]'))
        self.assertEqual(sorted(s['key'] for s in self.m['settings']), sorted(k.lower() for k, *_ in metas))
        for key, default, values, live in metas:
            s = self.by_key[key.lower()]
            self.assertEqual((s['default'], s['applies']), (default, 'live' if live == 'LIVE' else 'restart'), key)
            for c in s.get('choices', []):
                self.assertIn(c['value'], [''] + values.split('|'), key)

    def test_every_row_of_the_menu_is_read(self):
        # every page of the menu, also those in files of their own (a row there would need reading too)
        pages = ''.join(p.read_text(encoding='utf-8') for p in sorted((ROOT / 'runtime' / 'ui').glob('*.cpp')))
        shown = set(re.findall(r'"TOTK_([A-Z0-9_]+)"\s*,\s*UI_[A-Z0-9_]+', pages))
        found = {s['key'].upper() for s in self.m['settings'] if s['menu']}
        self.assertEqual(found, shown)
        self.assertGreater(len(found), 100)

    def test_rows_have_text_in_english(self):
        for s in self.m['settings']:
            if s['menu']:
                self.assertTrue(s['label']['en'] and s['help']['en'], s['key'])
                self.assertIn(s['tab'], [t['id'] for t in self.m['tabs']])
        self.assertEqual([t['label']['en'] for t in self.m['tabs'][:2]], ['Screen', 'Game'])
        self.assertEqual(self.m['languages'][0], 'en')

    def test_known_rows(self):
        s = self.by_key['fullscreen']
        self.assertEqual((s['type'], s['default'], s['tab'], s['label']['en'], s['section']),
                         ('bool', '0', 'screen', 'Fullscreen', 'display'))
        self.assertEqual(s['device_defaults'], {'deck': '1', 'gos': '1'})
        s = self.by_key['vk_present']
        self.assertEqual([(c['value'], c['label']['en']) for c in s['choices']],
                         [('mailbox', 'Mailbox'), ('fifo', 'VSync'), ('immediate', 'Immediate')])
        s = self.by_key['color_gamma']
        self.assertEqual((s['type'], s['range'], s['step'], s['group']), ('float', [0.8, 1.2], 0.02, 'color'))
        s = self.by_key['flight_spike_ms']   # the slider spans less than totk.ini accepts
        self.assertEqual((s['range'], s['slider']), ([0, 60000], [20, 1000]))
        s = self.by_key['astc_bc']   # an empty default: the first name is the key unset
        self.assertEqual([c['value'] for c in s['choices']], ['', '0', '1'])
        self.assertEqual((self.by_key['walk_key']['type'], self.by_key['fps60']['menu']), ('string', False))

    def test_c_strings(self):
        self.assertEqual(settings_manifest.c_string(r'"a\"b" "\x41\n"'), 'a"bA\n')
        self.assertEqual(settings_manifest.expand('#define F "x"\n#define G(a, b) b a F\n[I] = G("1", "2"),'),
                         '\n\n[I] = "2" "1" "x",')


if __name__ == '__main__':
    unittest.main()
