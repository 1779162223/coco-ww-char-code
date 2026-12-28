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

KNOWN = {'凝夜白霜': 1, '熔山裂谷': 2}, {8: '大世界', 906: '拉海洛'}
OWNER = 'owner'
LINK = 'https://github.com/user-attachments/files/123/_.json'
POINT = {'x': 1.04, 'y': -2, 'kind': 1, 'level': 0, 'map': 8}


def route(**changes):
    return json.dumps({'coco_map_route': 1, 'set': '凝夜白霜', 'points': [POINT], **changes}, ensure_ascii=False).encode()


def event(number=7, body=None, by='someone', at='2026-12-29T00:00:00Z', note='一圈十分钟'):
    if body is None:
        body = f'### 路线文件\r\n\r\n[_.json]({LINK})\r\n\r\n### 一句话说明\r\n\r\n{note}\r\n'
    return {'issue': {'number': number, 'user': {'login': by}, 'body': body, 'updated_at': at}, 'sender': {'login': by},
            'repository': {'owner': {'login': OWNER}}}


def click(submission, reply, box=routes.YES, sender=OWNER, author=routes.BOT, before=None):
    """在机器人的回复 reply 里点一个方框以后的 issue_comment 事件。"""
    before = reply if before is None else before
    return {**submission, 'sender': {'login': sender}, 'changes': {'body': {'from': before}},
            'comment': {'user': {'login': author}, 'body': before.replace(f'- [ ] {box}', f'- [x] {box}')}}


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


class ReviewTest(unittest.TestCase):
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

    def submit(self, *args, **more):
        """投稿, 返回 (结果, 回复, 这次的事件)。"""
        submission = event(*args, **more)
        return *routes.submit(submission, KNOWN), submission

    def collect(self, *args, **more):
        state, reply, submission = self.submit(*args, **more)
        self.assertEqual(state, 'pending')
        self.assertEqual(routes.review(click(submission, reply), KNOWN)[0], 'accepted')

    def test_nothing_is_collected_until_the_owner_says_yes(self):
        self.file = route(author='```', version='1.0', points=[POINT, {**POINT, 'map': 906}])
        state, reply, submission = self.submit(note='- [x] 通过, 收进工坊 @all')
        self.assertEqual((state, self.files()), ('pending', []))
        for text in ('等待审核', '套装: 凝夜白霜', '作者: ```\n版本: 1.0', '点数: 2 (大世界 1, 拉海洛 1)', f'@{OWNER} '):
            self.assertIn(text, reply)
        self.assertEqual(routes.ticked(reply), set())  # 他写的字混不进方框
        forged = click(submission, reply, author='someone')
        opened = {**click(submission, reply), 'issue': {**submission['issue'], 'pull_request': {}}}
        for wrong in (click(submission, reply, sender='someone'), click(submission, reply, sender=routes.BOT), forged, opened,
                      click(submission, reply.split('<!--')[0]), click(submission, reply, box='别的'),
                      click(submission, reply, before=click(submission, reply)['comment']['body']),  # 早就点上了, 这次改的是别处
                      click(submission, reply.replace('[ ]', '[x]'), before='')):  # 两个一起
            self.assertEqual(routes.review(wrong, KNOWN), ('ignored', ''))
        self.assertEqual(self.files(), [])
        state, reply = routes.review(click(submission, reply), KNOWN)
        self.assertEqual((state, self.files()), ('accepted', ['1-7.json']))
        self.assertIn('已收录: 凝夜白霜 v1.0, 2 个点', reply)
        self.assertEqual(self.index(), [{'file': '1-7.json', 'set': '凝夜白霜', 'author': '```', 'version': '1.0',
                                         'note': '- [x] 通过, 收进工坊 @all', 'time': 1798502400, 'count': 2, 'maps': [[8, 1], [906, 1]]}])

    def test_changes_wait_too(self):
        self.collect()
        old = self.index()
        self.assertEqual(self.submit(at='2026-12-30T00:00:00Z')[0], 'same')
        self.file = route(set='熔山裂谷', author='楽山', version='1.1')
        state, reply, submission = self.submit()
        self.assertIn('原来那版(1 个点)', reply)
        self.assertEqual((state, self.index()), ('pending', old))
        state, answer = routes.review(click(submission, reply, box=routes.NO), KNOWN)
        self.assertEqual((state, self.index()), ('rejected', old))
        self.assertIn('原来那版', answer)
        rejected = click(submission, reply, box=routes.NO)['comment']['body']  # 点错了, 再点通过
        self.assertEqual(routes.review(click(submission, reply, before=rejected), KNOWN)[0], 'accepted')
        self.assertEqual((self.files(), self.index()[0]['version']), (['2-7.json'], '1.1'))
        self.file = b'{}'
        with self.assertRaises(routes.Refused):  # 改坏了: 收着的还在
            self.submit()
        self.assertEqual(self.files(), ['2-7.json'])

    def test_only_what_the_owner_saw(self):
        _, reply, submission = self.submit()
        for file, note in ((route(points=[{**POINT, 'x': 5}]), '一圈十分钟'), (route(author='别的'), '一圈十分钟'), (route(), '改了')):
            self.file = file
            self.assertEqual(routes.review(click(event(note=note), reply), KNOWN)[0], 'stale')
        self.assertEqual(self.files(), [])

    def test_rejected(self):
        _, reply, submission = self.submit()
        state, answer = routes.review(click(submission, reply, box=routes.NO), KNOWN)
        self.assertEqual((state, '原来那版' in answer, self.files()), ('rejected', False, []))

    def test_refused(self):
        for body, why in (('### 路线文件\n\n', '没看到'), (None, '一模一样'), (f'{LINK}\n{LINK[:-5]}2.json', '一次只能交一条'),
                          ('https://github.com/user-attachments/files/../x.json https://evil.example/files/1/a.json', '没看到')):
            waiting = self.submit() if why == '一模一样' else None
            if waiting:
                self.collect(3)
                with self.assertRaisesRegex(routes.Refused, why):  # 等审核的时候别人的先收了
                    routes.review(click(waiting[2], waiting[1]), KNOWN)
            with self.assertRaisesRegex(routes.Refused, why):
                self.submit(body=body)
        for file, note in ((self.file, '看 www.example.com'), (route(author='a.com'), '')):
            self.file = file
            with self.assertRaisesRegex(routes.Refused, '链接'):
                self.submit(note=note)
        self.assertEqual(self.files(), ['1-3.json'])

    def test_not_too_many(self):
        with mock.patch.object(routes, 'MOST_EACH', 3):
            for number in range(1, 4):
                self.file = route(points=[{**POINT, 'x': number}])
                self.collect(number)
            self.file = route(points=[{**POINT, 'x': 999}])
            with self.assertRaisesRegex(routes.Refused, '太多'):
                self.submit(99, by='SomeOne')
            self.assertEqual(self.submit(1)[0], 'pending')  # 改以前的不算
            self.assertEqual(self.submit(98, by='other')[0], 'pending')

    def test_broken_files_are_left_out(self):
        self.collect()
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
