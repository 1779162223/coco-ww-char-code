"""收录玩家投稿的刷声骸路线, 生成 coco-ww 读的索引 routes.json。只用标准库, 由 .github/workflows/routes.yml 跑。

  routes.py collect <known> <event.json> <reply.md>  收一条投稿(GitHub 的 issues 事件), 回复写进 reply.md, 再生成索引
  routes.py build <known>                            只生成索引(手动加、删了 routes/ 里的文件以后)

known: 一个文件夹, 放着 coco-ww 的 sets.json 和 maps.json(有哪些套装、哪些地图)。
投稿谁都能交, 全当不可信的: 附件只从 GitHub 自己的附件地址下, 格式照 coco-ww 导入时的规矩查
(src/mapoverlay/trails.py 的 parse, 上限要跟着它改), 存的是查过的值重新写出来的, 不存原文件。
"""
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
MOST_EACH, MOST_A_DAY, DAY = 100, 20, 86400  # 一个 GitHub 账号最多几条、一天最多几条

ATTACHMENT = re.compile(r'https://github\.com/user-attachments/files/\d{1,20}/[\w.%+-]{1,200}', re.ASCII)
LINK = re.compile(r'https?:|www\.|\w\.(?:com|cn|net|org|top|xyz|cc|vip|me|io)\b', re.IGNORECASE)
VERSION = re.compile(r'\d{1,3}(\.\d{1,3}){1,2}', re.ASCII)
FILE_NAME = re.compile(r'[A-Za-z0-9_-]{1,60}\.json')
EMPTY = '_No response_'  # 表单里没填的, GitHub 写成这样


class Refused(Exception):
    """收不了, 内容是说给投稿的人听的。里面不放他写的字。"""


# --- 查 -----------------------------------------------------------------------------------

def read_known(folder):
    """(套装名 -> 编号, 有哪几张地图)。"""
    sets, maps = (json.loads((Path(folder) / file).read_text(encoding='utf-8')) for file in ('sets.json', 'maps.json'))
    return {row['name']: row['id'] for row in sets}, {row['id'] for row in maps}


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


def collect(event, known):
    """收一条, 存进 routes/<套装编号>-<投稿编号>.json; 改了投稿再来就换掉原来那条。返回给他的回复, 没变化是空的。"""
    issue = event['issue']
    number, by, body = int(issue['number']), str(issue['user']['login']), issue['body'] or ''
    filled, links = answers(body), set(ATTACHMENT.findall(body))
    if len(links) != 1:
        raise Refused('一次只能交一条, 只留一个文件。' if links else '没看到路线文件。编辑这条投稿, 把导出的 .json 拖进去。')
    route = {**check(download(links.pop()), known), 'note': clean(filled.get('一句话说明'), MOST_NOTE), 'by': by,
             'time': _seconds(issue['updated_at'])}
    if LINK.search(route['author']) or LINK.search(route['note']):
        raise Refused('作者和说明里不能放链接。')
    route['author'] = route['author'] or clean(by, MOST_AUTHOR)
    file = f"{known[0][route['set']]}-{number}.json"
    others = routes(known)
    old = {name: others.pop(name) for name in list(others) if name.endswith(f'-{number}.json')}
    if old.keys() == {file} and {**old[file], 'time': 0} == {**route, 'time': 0}:
        return ''
    if any((other['set'], other['points']) == (route['set'], route['points']) for other in others.values()):
        raise Refused('工坊里已经有一模一样的路线了。')
    mine = [other['time'] for other in others.values() if other['by'].lower() == by.lower()]
    if len(mine) >= MOST_EACH or sum(time > route['time'] - DAY for time in mine) >= MOST_A_DAY:
        raise Refused(f'交得太多了: 一天最多 {MOST_A_DAY} 条, 一共最多 {MOST_EACH} 条。')
    for name in old:
        (ROOT / 'routes' / name).unlink()
    write_route(ROOT / 'routes' / file, route)
    version = f" v{route['version']}" if route['version'] else ''
    return (f"已收录: {route['set']}{version}, {len(route['points'])} 个点。几分钟后在 coco-ww 的路线工坊里就能看到。\n\n"
            '想换成新的, 编辑这条投稿、换掉文件就行。')


def _seconds(text):
    from datetime import datetime
    return int(datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp())


def main(what, folder, *rest):
    known = read_known(folder)
    (ROOT / 'routes').mkdir(exist_ok=True)
    if what == 'collect':
        event, reply = rest
        try:
            text, accepted = collect(json.loads(Path(event).read_text(encoding='utf-8')), known), True
        except Refused as error:
            text, accepted = f'没收录: {error}\n\n改好后编辑这条投稿, 会自动再收一次。', False
        except URLError as error:
            raise SystemExit(f'附件没下载下来: {error}')
        Path(reply).write_text(text, encoding='utf-8')
        print(text or '和已经收录的一样')
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
                output.write(f'accepted={str(accepted).lower()}\n')
    build(known)


if __name__ == '__main__':
    main(*sys.argv[1:])
