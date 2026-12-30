"""把已提交的回归图片留在 Git 历史中。测试按固定提交和 SHA-256 复原，发布校验不豁免图片。"""

import argparse
import hashlib
import json
import re
import subprocess
import time
import urllib.request
from pathlib import Path

INDEX = 'tools/test-images.json'
IMAGE = re.compile(r'tests/(?:fixtures|classic)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:png|jpg|jpeg|webp)')
LIMIT = 8 * 1024 * 1024


def _git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.PIPE)


def _catalog(root):
    entries = json.loads((root / INDEX).read_text(encoding='utf-8'))
    if not isinstance(entries, dict):
        raise ValueError('测试图索引格式错误')
    for path, entry in entries.items():
        if (
            not IMAGE.fullmatch(path)
            or not isinstance(entry, dict)
            or not re.fullmatch('[0-9a-f]{40}', str(entry.get('commit')))
            or not re.fullmatch('[0-9a-f]{64}', str(entry.get('sha256')))
        ):
            raise ValueError('测试图索引有无效路径、提交或摘要')
    return entries


def stage(root):
    """仅在准备版本及按主线重算版本时调用。只从索引移除未改动的已提交测试图，磁盘原件保留。"""
    commit = _git(root, 'rev-parse', 'HEAD').decode().strip()
    tree = _git(root, 'ls-tree', '-rz', commit, '--', 'tests/fixtures', 'tests/classic')
    if not tree:
        return
    entries = _catalog(root)
    images = []
    for item in tree.split(b'\0')[:-1]:
        metadata, raw = item.split(b'\t', 1)
        path = raw.decode('utf-8')
        if not IMAGE.fullmatch(path):
            continue
        if not metadata.startswith(b'100644 blob ') or (root / path).resolve() != root / path:
            raise ValueError(f'测试图不是普通文件 {path}')
        data = _git(root, 'cat-file', 'blob', f'{commit}:{path}')
        if not 0 < len(data) <= LIMIT or (root / path).read_bytes() != data:
            raise ValueError(f'测试图大小异常或检出内容不一致 {path}')
        entries[path] = {'commit': commit, 'sha256': hashlib.sha256(data).hexdigest()}
        images.append(path)
    if not images:
        return
    _git(root, 'diff', '--quiet', 'HEAD', '--', INDEX, *images)
    _git(root, 'diff', '--cached', '--quiet', '--', INDEX, *images)
    _git(root, 'rm', '--cached', '--', *images)
    (root / INDEX).write_text(json.dumps(entries, indent=2, sort_keys=True) + '\n', encoding='utf-8', newline='\n')
    _git(root, 'add', '--', INDEX)
    print(f'已分离 {len(images)} 张测试图片，原件保留于 {commit}。')


def _fetch(commit, path):
    url = f'https://raw.githubusercontent.com/Xicheng-Z/ok-sp/{commit}/{path}'
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=20) as response:
                return response.read(LIMIT + 1)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def restore(root, *, fetch=False):
    """只为测试准备样本。优先读取本地历史，浅克隆和解压后的测试副本可显式联网。"""
    for path, entry in _catalog(root).items():
        target = root / path
        if target.resolve() != target.absolute() or target.is_symlink():
            raise ValueError(f'测试图路径包含链接 {path}')
        exists = target.exists()
        if exists:
            data = target.read_bytes()
        else:
            try:
                if not (root / '.git').exists():
                    raise FileNotFoundError('测试副本无 Git 历史')
                data = _git(root, 'cat-file', 'blob', f'{entry["commit"]}:{path}')
            except (FileNotFoundError, subprocess.CalledProcessError) as exc:
                if not fetch:
                    raise ValueError(f'缺少本地测试图 {path}，请补齐 Git 历史或使用 restore --fetch') from exc
                data = _fetch(entry['commit'], path)
        if not 0 < len(data) <= LIMIT or hashlib.sha256(data).hexdigest() != entry['sha256']:
            raise ValueError(f'测试图校验失败 {path}')
        if not exists:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as stream:
                stream.write(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('stage', 'restore'))
    parser.add_argument('--fetch', action='store_true', help='本地历史不可用时允许读取固定提交的测试图片')
    args = parser.parse_args()
    checkout = Path(__file__).resolve().parents[1]
    if args.command == 'stage':
        stage(checkout)
    else:
        restore(checkout, fetch=args.fetch)
