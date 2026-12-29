"""玩家投稿的刷声骸路线: 查格式, 仓库主人审核通过了才收, 生成 coco-ww 读的索引 routes.json。只用标准库, 由 .github/workflows/routes.yml 跑。

  routes.py submit <known> <event.json> <reply.md>  有人投稿、改了投稿(GitHub 的 issues 事件): 只查格式, 回复写进 reply.md, 什么都不存
  routes.py review <known> <event.json> <reply.md>  主人点了回复里的方框(issue_comment 事件): 通过就存进 routes/, 再生成索引
  routes.py build <known>                           只生成索引(手动加、删了 routes/ 里的文件以后)

submit 和 review 的结果写成输出 state: pending 等审核 / same 和收着的一样 / refused 格式不对 / accepted / rejected / stale 审核时又改过 / ignored

known: 一个文件夹, 放着 coco-ww 的 sets.json 和 maps.json(有哪些套装、哪些地图)。
投稿谁都能交, 全当不可信的: 附件只从 GitHub 自己的附件地址下, 格式照 coco-ww 导入时的规矩查
(src/mapoverlay/trails.py 的 parse, 上限要跟着它改), 存的是查过的值重新写出来的, 不存原文件。
"""
import hashlib
import json
import os
import re
import sys
import urllib.request
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]

FORMAT = 'coco_map_route'
MOST_POINTS, MOST_BYTES, FARTHEST = 1000, 1 << 20, 1e6
KINDS, LEVELS, WORLD = range(1, 7), (-1, 0, 1), 8  # 标记图标 / 地下、没标、高处 / 以前导出的没写地图, 算大世界
MOST_AUTHOR, MOST_NOTE = 20, 60
MOST_EACH = 100  # 一个 GitHub 账号最多几条
YES, NO = '通过, 收进工坊', '不收'  # 等待审核的回复里的两个方框
BOT = 'github-actions[bot]'
MARK = re.compile(r'<!-- coco-route ([0-9a-f]{64}) -->')
SHOWN = 'set', 'points', 'author', 'version', 'note'

ATTACHMENT = re.compile(r'https://github\.com/user-attachments/files/\d{1,20}/[\w.%+-]{1,200}', re.ASCII)
LINK = re.compile(r'https?:|www\.|\w\.(?:com|cn|net|org|top|xyz|cc|vip|me|io)\b', re.IGNORECASE)
VERSION = re.compile(r'\d{1,3}(\.\d{1,3}){1,2}', re.ASCII)
FILE_NAME = re.compile(r'[A-Za-z0-9_-]{1,60}\.json')
EMPTY = '_No response_'  # 表单里没填的, GitHub 写成这样


class Refused(Exception):
    """收不了, 内容是说给投稿的人听的。里面不放他写的字。"""


# --- 查 -----------------------------------------------------------------------------------

def read_known(folder):
    """(套装名 -> 编号, 地图 -> 名字)。"""
    sets, maps = (json.loads((Path(folder) / file).read_text(encoding='utf-8')) for file in ('sets.json', 'maps.json'))
    return {row['name']: row['id'] for row in sets}, {row['id']: row['name'] for row in maps}


def check(content, known):
    """content: 文件的字节。返回 {set 套装名, points [[x, y, 图标, 高低, 地图]], author, version}, 不对就 Refused。

    作者和版本是导出时填的; 以前导出的没有, 写得不对的也当没有, 是空的。
    """
    sets, maps = known
    try:
        data = json.loads(content.decode('utf-8-sig')) if len(content) <= MOST_BYTES else {}
        title, points = data['set'], [[row['x'], row['y'], row['kind'], row['level'], row.get('map', WORLD)]
                                      for row in data['points']]
        right = data[FORMAT] == 1 and isinstance(title, str) and 0 < len(points) <= MOST_POINTS and all(
            all(type(place) in (int, float) and abs(place) < FARTHEST for place in point[:2])
            and all(type(value) is int for value in point[2:]) and point[2] in KINDS and point[3] in LEVELS
            for point in points)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        right = False
    if not right:
        raise Refused('这不是 coco-ww 导出的路线文件, 或者文件坏了。在「悬浮大地图」页选中路线, 点「导出 / 上传」, 把那个 .json 拖进来。')
    if title == '全部标记':
        raise Refused('这是「全部标记」, 没分套装。先选一套, 点「用全部标记」, 再导出那一套的。')
    if title not in sets:
        raise Refused('没有这个声骸套装。')
    if any(point[4] not in maps for point in points):
        raise Refused('里面有不认识的地图。')
    version = clean(data.get('version'), 20).removeprefix('v').removeprefix('V')
    return {'set': title, 'points': [[round(x, 1), round(y, 1), *rest] for x, y, *rest in points],
            'author': clean(data.get('author'), MOST_AUTHOR), 'version': version if VERSION.fullmatch(version) else ''}


def clean(text, most):
    """只留一行看得见的字, 不是字就是空的。尖括号也去掉, 免得谁拿它当网页显示。"""
    if not isinstance(text, str):
        return ''
    text = ' '.join(''.join(char if char.isprintable() else ' ' for char in text).split())
    return re.sub('[<>]', '', text)[:most].strip()


def answers(body):
    """表单填的: 每一栏的名字 -> 内容。"""
    parts = re.split(r'^### (.+?)[ \t\r]*$', body, flags=re.MULTILINE)
    found = {}
    for title, text in zip(parts[1::2], parts[2::2]):
        found.setdefault(title.strip(), '' if text.strip() == EMPTY else text.strip())
    return found


# --- 下 -----------------------------------------------------------------------------------

class OnlyGitHub(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        place = urlsplit(url)
        if place.scheme != 'https' or not (place.hostname or '').endswith('.githubusercontent.com'):
            raise HTTPError(url, code, '附件跳到别的网站去了', headers, response)
        return super().redirect_request(request, response, code, message, headers, url)


def download(url):
    try:
        with urllib.request.build_opener(OnlyGitHub).open(url, timeout=30) as response:
            return response.read(MOST_BYTES + 1)
    except HTTPError as error:
        if error.code == 404:
            raise Refused('附件打不开, 重新拖一次试试。') from error
        raise


# --- 收 -----------------------------------------------------------------------------------

def routes(known):
    """routes/ 里现在的: 文件名 -> {set, points, author, version, note, by, time}。坏的跳过。"""
    found = {}
    for path in sorted((ROOT / 'routes').glob('*.json')):
        try:
            if not FILE_NAME.fullmatch(path.name) or path.is_symlink():
                raise ValueError('文件名不对')
            content = path.read_bytes()
            route, more = check(content, known), json.loads(content.decode('utf-8-sig'))
            time = more.get('time', 0)
            found[path.name] = {**route, 'note': clean(more.get('note'), MOST_NOTE), 'by': str(more.get('by', '')),
                                'time': time if type(time) is int else 0}
        except (OSError, ValueError, Refused) as error:
            print(f'跳过 {path.name!r}: {error!r}')
    return found


def write_route(path, route):
    points = [json.dumps(dict(zip(('x', 'y', 'kind', 'level', 'map'), point))) for point in route['points']]
    head = {FORMAT: 1, **{key: route[key] for key in ('set', 'author', 'version', 'note', 'by', 'time')}}
    path.write_text(json.dumps(head, ensure_ascii=False)[:-1] + ', "points": [\n' + ',\n'.join(points) + '\n]}\n',
                    encoding='utf-8', newline='\n')


def build(known):
    """生成 routes.json, 新的在前。"""
    rows = [{'file': file, **{key: route[key] for key in ('set', 'author', 'version', 'note', 'time')}, 'count': len(route['points']),
             'maps': [list(pair) for pair in sorted(Counter(point[4] for point in route['points']).items())]}
            for file, route in routes(known).items()]
    rows.sort(key=lambda row: (-row['time'], row['file']))
    lines = ',\n'.join(json.dumps(row, ensure_ascii=False) for row in rows)
    (ROOT / 'routes.json').write_text(f'{{"version": 1, "routes": [\n{lines}\n]}}\n', encoding='utf-8', newline='\n')
    print(f'routes.json: {len(rows)} 条')


def look(issue, known):
    """查一条投稿, 什么都不存。返回 (路线, 该存成哪个文件, 这条投稿现在收着的 {文件名: 路线}, 别人的 {文件名: 路线})。"""
    number, by, body = int(issue['number']), str(issue['user']['login']), issue['body'] or ''
    filled, links = answers(body), set(ATTACHMENT.findall(body))
    if len(links) != 1:
        raise Refused('一次只能交一条, 只留一个文件。' if links else '没看到路线文件, 把导出的 .json 拖进来。')
    route = {**check(download(links.pop()), known), 'note': clean(filled.get('一句话说明'), MOST_NOTE), 'by': by,
             'time': _seconds(issue['updated_at'])}
    if LINK.search(route['author']) or LINK.search(route['note']):
        raise Refused('作者和说明里不能放链接。')
    route['author'] = route['author'] or clean(by, MOST_AUTHOR)
    others = routes(known)
    old = {name: others.pop(name) for name in list(others) if name.endswith(f'-{number}.json')}
    if any((other['set'], other['points']) == (route['set'], route['points']) for other in others.values()):
        raise Refused('工坊里已经有一模一样的路线了。')
    return route, f"{known[0][route['set']]}-{number}.json", old, others


def stamp(route):
    """这一版的指纹, 记在等待审核的回复里: 主人点的时候内容得还是他看到的那版。"""
    return hashlib.sha256(json.dumps([route[key] for key in SHOWN], ensure_ascii=False).encode()).hexdigest()


def submit(event, known):
    """新投稿, 或者改了投稿: 只查, 不收。返回 (结果, 回复)。"""
    route, file, old, others = look(event['issue'], known)
    if old.keys() == {file} and stamp(old[file]) == stamp(route):
        return 'same', '和工坊里现在的一样, 不用再审核。'
    if sum(other['by'].lower() == route['by'].lower() for other in others.values()) >= MOST_EACH:
        raise Refused(f'交得太多了, 一个账号最多 {MOST_EACH} 条。')
    places = Counter(point[4] for point in route['points'])
    now = next(iter(old.values()), None)
    # 他写的字都放在代码块里, 不会变成链接、@人或者方框
    return 'pending', '\n'.join((
        '等待审核: 格式没问题, 仓库主人通过后才会进工坊。' + (f'通过前, 工坊里还是原来那版({brief(now)})。' if now else ''), '',
        '```text', f"套装: {route['set']}", f"作者: {route['author']}", f"版本: {route['version'] or '没写'}",
        f"点数: {len(route['points'])} ({', '.join(f'{known[1][place]} {count}' for place, count in sorted(places.items()))})",
        f"说明: {route['note'] or '没写'}", '```', '',
        f"@{event['repository']['owner']['login']} 点一个方框就行(别人点了不算)。想先看路线, 下载上面的文件, 在 coco-ww 里导入。", '',
        f'- [ ] {YES}', f'- [ ] {NO}', '', f'<!-- coco-route {stamp(route)} -->'))


def review(event, known):
    """有人改了评论: 只认仓库主人在机器人的回复里刚点上的方框。返回 (结果, 回复)。"""
    comment, issue = event['comment'], event['issue']
    seen = MARK.search(comment['body'] or '')
    chosen = ticked(comment['body']) - ticked(event.get('changes', {}).get('body', {}).get('from'))
    if (event['sender']['login'] != event['repository']['owner']['login'] or comment['user']['login'] != BOT
            or 'pull_request' in issue or not seen or len(chosen) != 1):
        return 'ignored', ''
    if chosen == {NO}:
        kept = any((ROOT / 'routes').glob(f"*-{int(issue['number'])}.json"))
        return 'rejected', ('审核没通过, 这条不收。' + '工坊里还是原来那版。' * kept +
                            '\n\n改好后直接编辑这条投稿, 会重新排队审核。')
    route, file, old, _ = look(issue, known)
    if stamp(route) != seen[1]:
        return 'stale', '没收: 投稿在审核的时候又改过了。等最新一版的回复出来, 在那条里点。'
    for name in old:
        (ROOT / 'routes' / name).unlink()
    write_route(ROOT / 'routes' / file, route)
    return 'accepted', (f"审核通过, 已收录: {route['set']} {brief(route)}。几分钟后在 coco-ww 的路线工坊里就能看到。\n\n"
                        '想换成新的, 编辑这条投稿、换掉文件, 审核通过后换上。')


def ticked(body):
    """点上了哪几个方框。"""
    return {match[1] for match in re.finditer(r'^- \[[xX]\] (.+?)\s*$', body or '', re.MULTILINE)} & {YES, NO}


def brief(route):
    return ', '.join(filter(None, (route['version'] and f"v{route['version']}", f"{len(route['points'])} 个点")))


def _seconds(text):
    from datetime import datetime
    return int(datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp())


def main(what, folder, *rest):
    known = read_known(folder)
    (ROOT / 'routes').mkdir(exist_ok=True)
    if what in ('submit', 'review'):
        event, reply = rest
        try:
            state, text = {'submit': submit, 'review': review}[what](json.loads(Path(event).read_text(encoding='utf-8')), known)
        except Refused as error:
            state, text = 'refused', f'没收录: {error}\n\n这条先关上, 改好后直接编辑它, 会重新检查。'
        except URLError as error:
            raise SystemExit(f'附件没下载下来: {error}')
        Path(reply).write_text(text, encoding='utf-8')
        print(state, text, sep='\n')
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
                output.write(f'state={state}\n')
        if state != 'accepted':
            return
    build(known)


if __name__ == '__main__':
    main(*sys.argv[1:])
