import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest

script = Path(__file__).resolve().parents[1]/'skills/token-focus/scripts/focus.py'
spec = importlib.util.spec_from_file_location('focus',script)
focus = importlib.util.module_from_spec(spec)
spec.loader.exec_module(focus)


class FocusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'example file.txt'
        self.path.write_text('hello\nfoo\nbar\nfoo\n')

    def test_excerpt(self):
        full,row = focus.excerpt(self.path,3,None,'foo',1)
        self.assertEqual(row['text'],'3 bar\n4 foo\n')
        self.assertEqual(row['through'],4)
        self.assertEqual(full,self.path.read_text())
        with self.assertRaises(ValueError):
            focus.excerpt(self.path,1,None,'missing',1)
        self.path.write_text('a'*200+'\n'+'b'*4900)
        self.assertEqual(focus.excerpt(self.path,1,2,None,1)[1]['through'],1)

    @unittest.skipUnless(shutil.which('rg'),'requires ripgrep')
    def test_literal(self):
        full,row = focus.search(self.path,'foo',0)
        self.assertEqual(row['counts'],[(str(self.path),2)])
        self.assertEqual(full,f'{self.path}:2:foo\n{self.path}:4:foo\n')
        self.assertEqual(focus.search(self.path,'f.o',0)[1]['matches'],0)
        self.path.write_text('abc\n'*300000)
        with self.assertRaises(ValueError):
            focus.search(self.path,'abc',0)
