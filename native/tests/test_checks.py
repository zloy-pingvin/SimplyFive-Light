"""Make sure declaration/flag corruption is rejected before compilation."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import check_sources as check


class HeaderGuards(unittest.TestCase):
    def setUp(self):
        root=check.ROOT
        upstream = os.environ.get('SF_MESHOPT_SOURCE_DIR')
        if not upstream:
            raise RuntimeError('Run these checks through CTest, or set SF_MESHOPT_SOURCE_DIR')
        self.header=(Path(upstream)/'src/meshoptimizer.h').read_text(encoding='utf-8')
        self.binding=check.constants(root.parent/'SimplyFiveLight/native_build.py')
        self.flags=json.loads((root.parent/'SimplyFiveLight/meshopt_flags.json').read_text())
        self.cmake=(root/'CMakeLists.txt').read_text()

    def errors(self):
        return check.header_errors(self.header,self.binding,self.flags,self.cmake)

    def test_good(self):
        self.assertEqual(self.errors(),[])

    def test_return_type(self):
        self.header=self.header.replace('size_t meshopt_simplify(', 'int meshopt_simplify(')
        self.assertTrue(self.errors())

    def test_missing_declaration(self):
        self.header=self.header.replace('meshopt_simplify(', 'removed_simplify(')
        self.assertTrue(self.errors())

    def test_flag_bit(self):
        self.header=self.header.replace('meshopt_SimplifyPermissive = 1 << 5','meshopt_SimplifyPermissive = 1 << 4')
        self.assertTrue(self.errors())

    def test_flags_json(self):
        self.flags['permissive']=1
        self.assertTrue(self.errors())

    def test_export_list(self):
        self.cmake=self.cmake.replace('meshopt_simplifyWithUpdate','meshopt_missing')
        self.assertTrue(self.errors())

    def test_changed_source_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'lodgen_core').mkdir()
            source=root/'lodgen_core/example.cpp'
            source.write_text('original')
            (root/'sources.lock.json').write_text(json.dumps({'files':{'lodgen_core/example.cpp':check.digest(source)}}))
            source.write_text('changed')
            with mock.patch.object(check,'ROOT',root):
                with self.assertRaisesRegex(RuntimeError,'Release sources differ'):
                    check.verify()


if __name__=='__main__':
    unittest.main()
