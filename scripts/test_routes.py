"""python -m unittest scripts/test_routes.py"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location('routes', Path(__file__).with_name('routes.py'))
routes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(routes)

KNOWN = {'凝夜白霜': 1, '熔山裂谷': 2}, {8, 906}
LINK = 'https://github.com/user-attachments/files/123/_.json'
POINT = {'x': 1.04, 'y': -2, 'kind': 1, 'level': 0, 'map': 8}


def route(**changes):
    return json.dumps({'coco_map_route': 1, 'set': '凝夜白霜', 'points': [POINT], **changes}, ensure_ascii=False).encode()


def event(number=7, body=None, by='someone', at='2026-12-29T00:00:00Z', note='一圈十分钟'):
    if body is None:
        body = f'### 路线文件\r\n\r\n[_.json]({LINK})\r\n\r\n### 一句话说明\r\n\r\n{note}\r\n'
    return {'issue': {'number': number, 'user': {'login': by}, 'body': body, 'updated_at': at}}


class CheckTest(unittest.TestCase):
    def test_good(self):
        self.assertEqual(routes.check(route(), KNOWN), {'set': '凝夜白霜', 'points': [[1.0, -2, 1, 0, 8]],
                                                              'author': '', 'version': ''})
        for author, version, right in (('楽山 ', 'v1.0', ('楽山', '1.0')), (['x'], 1.0, ('', '')), (None, '1.0; rm', ('', ''))):
            data = routes.check(route(author=author, version=version), KNOWN)
            self.assertEqual((data['author'], data['version']), right)
        old = {key: value for key, value in POINT.items() if key != 'map'}
        self.assertEqual(routes.check(b'\xef\xbb\xbf' + route(points=[old]), KNOWN)['points'][0][4], 8)

    def test_bad(self):
        for bad in (b'', b'[]', b'null', b'\xff\xfe', b'[' * 200000, route(points=[]), route(points=[POINT] * 1001),
                    route(coco_map_route=2), route(set=['凝夜白霜']), route(points=['8']), b' ' * routes.MOST_BYTES + route(),
                    *(route(points=[{**POINT, key: value}]) for key, value in (
                        ('x', float('nan')), ('x', float('inf')), ('x', 1e6), ('x', '1'), ('x', True), ('kind', 7), ('kind', True),
                        ('kind', [1]), ('level', 2), ('map', '8'), ('map', 8.0)))):
            with self.subTest(bad[:60]), self.assertRaisesRegex(routes.Refused, '不是 coco-ww 导出'):
                routes.check(bad, KNOWN)
        for bad, why in ((route(set='全部标记'), '没分套装'), (route(set='@someone'), '没有这个声骸套装'),
                         (route(points=[{**POINT, 'map': 5}]), '地图')):
            with self.assertRaisesRegex(routes.Refused, why) as caught:
                routes.check(bad, KNOWN)
            self.assertNotIn('@', str(caught.exception))

    def test_clean(self):
        self.assertEqual(routes.clean(' 甲\n乙\u202e<b>丙\x00 ', 20), '甲 乙 b丙')
        self.assertEqual(routes.clean('一二三四', 3), '一二三')


class CollectTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'routes').mkdir()
        self.file = route()
        for patch in (mock.patch.object(routes, 'ROOT', self.root), mock.patch('builtins.print'),
                      mock.patch.object(routes, 'download', lambda url: self.file)):
            patch.start()
            self.addCleanup(patch.stop)

    def index(self):
        routes.build(KNOWN)
        return json.loads((self.root / 'routes.json').read_text(encoding='utf-8'))['routes']

    def files(self):
        return sorted(path.name for path in (self.root / 'routes').iterdir())

    def test_collect_then_change(self):
        self.assertIn('凝夜白霜, 1 个点', routes.collect(event(), KNOWN))
        self.assertEqual(self.index(), [{'file': '1-7.json', 'set': '凝夜白霜', 'author': 'someone', 'version': '', 'note': '一圈十分钟',
                                         'time': 1798502400, 'count': 1, 'maps': [[8, 1]]}])
        self.assertEqual(routes.collect(event(at='2026-12-30T00:00:00Z'), KNOWN), '')  # 只改了标题之类的
        self.assertEqual(self.index()[0]['time'], 1798502400)
        self.file = route(author='楽山', version='1.0')  # 点没变, 只补了作者和版本
        self.assertIn('凝夜白霜 v1.0, 1 个点', routes.collect(event(), KNOWN))
        self.assertEqual((self.index()[0]['author'], self.index()[0]['version']), ('楽山', '1.0'))
        self.file = route(set='熔山裂谷', points=[POINT, {**POINT, 'map': 906}], author='楽山', version='1.1')
        routes.collect(event(), KNOWN)
        self.assertEqual((self.files(), self.index()[0]['version'], self.index()[0]['maps']),
                         (['2-7.json'], '1.1', [[8, 1], [906, 1]]))
        self.file = b'{}'
        with self.assertRaises(routes.Refused):  # 改坏了: 原来的还在
            routes.collect(event(), KNOWN)
        self.assertEqual(self.files(), ['2-7.json'])

    def test_refused(self):
        for body, why in (('### 路线文件\n\n', '没看到'), (None, '一模一样'), (f'{LINK}\n{LINK[:-5]}2.json', '一次只能交一条'),
                          ('https://github.com/user-attachments/files/../x.json https://evil.example/files/1/a.json', '没看到')):
            if why == '一模一样':
                routes.collect(event(3), KNOWN)
            with self.assertRaisesRegex(routes.Refused, why):
                routes.collect(event(body=body), KNOWN)
        for file, note in ((self.file, '看 www.example.com'), (route(author='a.com'), '')):
            self.file = file
            with self.assertRaisesRegex(routes.Refused, '链接'):
                routes.collect(event(note=note), KNOWN)
        self.assertEqual(self.files(), ['1-3.json'])

    def test_not_too_many(self):
        for number in range(1, routes.MOST_A_DAY + 1):
            self.file = route(points=[{**POINT, 'x': number}])
            routes.collect(event(number), KNOWN)
        self.file = route(points=[{**POINT, 'x': 999}])
        with self.assertRaisesRegex(routes.Refused, '太多'):
            routes.collect(event(99, by='SomeOne'), KNOWN)
        routes.collect(event(1), KNOWN)  # 改以前的不算
        self.file = route(points=[{**POINT, 'x': 998}])
        routes.collect(event(98, by='other'), KNOWN)
        self.file = route(points=[{**POINT, 'x': 997}])
        routes.collect(event(97, at='2026-12-31T00:00:00Z'), KNOWN)

    def test_broken_files_are_left_out(self):
        routes.collect(event(), KNOWN)
        (self.root / 'routes' / '坏的.json').write_bytes(self.file)
        (self.root / 'routes' / '1-8.json').write_bytes(route(set='没有的'))
        (self.root / 'routes' / '1-9.json').write_bytes(route(points=[{**POINT, 'x': 5}], author=['<b>'], time='x'))
        self.assertEqual([(row['file'], row['author'], row['time']) for row in self.index()],
                         [('1-7.json', 'someone', 1798502400), ('1-9.json', '', 0)])


class RedirectTest(unittest.TestCase):
    def test_only_github(self):
        handler, request = routes.OnlyGitHub(), routes.urllib.request.Request('https://github.com/a')
        good = 'https://objects.githubusercontent.com/a'
        self.assertEqual(handler.redirect_request(request, None, 302, '', {}, good).full_url, good)
        for bad in ('http://objects.githubusercontent.com/a', 'https://githubusercontent.com.evil.example/a', 'file:///etc/passwd'):
            with self.assertRaises(routes.HTTPError):
                handler.redirect_request(request, None, 302, '', {}, bad)


if __name__ == '__main__':
    unittest.main()
