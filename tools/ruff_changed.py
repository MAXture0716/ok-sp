"""用 Ruff 分析完整 Python 文件，仅报告新增或修改行上的问题。"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HUNK = re.compile(rb'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@', re.MULTILINE)
PYTHON = ('.py', '.pyi', '.pyw')


def git(*args: str) -> bytes:
    return subprocess.check_output(['git', *args], cwd=ROOT)


def changes(base: str | None) -> Iterator[tuple[str, str, list[range] | None]]:
    """返回新路径、Git 对象 ID 和新增行区间。None 表示检查整个新文件。"""
    revisions = [f'{base}...HEAD'] if base else ['--cached', '--ita-invisible-in-index']
    # 用 NUL 分隔的原始路径和对象 ID，不解析带引号的补丁文件名，也不读取未暂存的内容。
    raw = git('diff', '--raw', '-z', '--no-abbrev', '--find-renames', '--diff-filter=AMRT', *revisions, '--')
    entries = iter(raw.split(b'\0')[:-1])
    for record in entries:
        old_mode, mode, old, new, status = record.split()
        source = os.fsdecode(next(entries))
        path = os.fsdecode(next(entries)) if status.startswith(b'R') else source
        if not mode.startswith(b'100') or not path.lower().endswith(PYTHON):
            continue
        if not old_mode.startswith(b':100') or not source.lower().endswith(PYTHON):
            yield path, new.decode(), None
        elif old != new:
            patch = git(
                'diff',
                '--no-ext-diff',
                '--no-textconv',
                '--no-color',
                '--text',
                '--ignore-cr-at-eol',
                '-U0',
                old.decode(),
                new.decode(),
            )
            lines = [
                range(int(start), int(start) + int(count or 1)) for start, count in HUNK.findall(patch) if count != b'0'
            ]
            if lines:
                yield path, new.decode(), lines


def lint(path: str, blob: str) -> list[dict]:
    result = subprocess.run(
        [
            sys.executable,
            '-I',
            '-m',
            'ruff',
            'check',
            '--config',
            'ruff.toml',
            '--no-cache',
            '--no-fix',
            '--output-format=json',
            f'--stdin-filename=./{path}',
            '-',
        ],
        cwd=ROOT,
        input=git('cat-file', 'blob', blob),
        stdout=subprocess.PIPE,
    )
    if result.returncode not in (0, 1):
        result.check_returncode()
    return json.loads(result.stdout)


def escape(text: str) -> str:
    return text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def report(path: str, issue: dict) -> None:
    row, column = issue['location']['row'], issue['location']['column']
    text = f'{issue["code"]} {issue["message"]}'
    if os.getenv('GITHUB_ACTIONS') == 'true':
        filename = escape(path).replace(':', '%3A').replace(',', '%2C')
        print(f'::error file={filename},line={row},col={column}::{escape(text)}')
    else:
        print(f'{path}:{row}:{column}: {text}')


def check(base: str | None) -> int:
    files = errors = 0
    for path, blob, lines in changes(base):
        files += 1
        for issue in lint(path, blob):
            if lines is None or any(issue['location']['row'] in span for span in lines):
                report(path, issue)
                errors += 1
    print(f'Ruff 增量检查涉及 {files} 个 Python 文件，发现 {errors} 个问题。')
    return int(errors > 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--base', help='从该版本与 HEAD 的共同祖先检查到 HEAD')
    group.add_argument('--staged', action='store_true', help='只检查暂存区')
    args = parser.parse_args()
    sys.exit(check(args.base))
