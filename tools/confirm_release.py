"""仓库所有者批准机器人版本 PR 后，在可信的 main 检出中合并和创建标签。"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from tools import prepare_release as release
from tools import test_images

REPO = 'Xicheng-Z/ok-sp'
OWNER = REPO.split('/')[0]
BOT = 'github-actions[bot]'


def api(route, method='GET', **fields):
    args = ['gh', 'api', '--method', method, f'repos/{REPO}/{route}']
    if fields:
        args += ['--input', '-']
    return json.loads(subprocess.check_output(
        args, input=json.dumps(fields) if fields else None, encoding='utf-8'))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def candidate(event):
    pr, review = event['pull_request'], event['review']
    require(event['action'] == 'submitted' and review['state'].lower() == 'approved'
            and review['user']['login'] == event['sender']['login'] == OWNER
            and review['user']['type'] == 'User', '需要仓库所有者本人批准')
    require(event['repository']['full_name'] == pr['base']['repo']['full_name']
            == pr['head']['repo']['full_name'] == REPO and pr['base']['ref'] == 'main'
            and pr['user']['login'] == BOT and not pr['draft'] and pr['state'] == 'open',
            '只处理本仓库机器人准备的正式版 PR')
    version = pr['head']['ref'].removeprefix('release/')
    require(pr['head']['ref'] == 'release/' + version and re.fullmatch(release.STABLE, version)
            and (pr['body'] or '').startswith(f'<!-- ok-sp-cloud-release {version} -->'),
            '分支名或云端发布标记不符')
    head, base = pr['head']['sha'], pr['base']['sha']
    require(review['commit_id'] == head and all(re.fullmatch('[0-9a-f]{40}', s) for s in (head, base)),
            '批准的提交已过期，请重新核对最新版本')
    return pr['number'], version, head, base


def check_files(version, head, base):
    git = release.git
    require(git('rev-parse', 'HEAD', release.MAIN, 'refs/remotes/origin/release/' + version)
            == [base, base, head] and git('merge-base', base, head) == [base],
            '主线或版本分支已变化，请在 GitHub 同步版本分支、检查后重新批准')
    # 只用主线的脚本重算版本文件。PR 内容通过 Git 读取，不在有写权限的任务中运行。
    release.prepare(version, Path.cwd(), write=True)
    test_images.stage(Path.cwd())
    diff = subprocess.run(['git', 'diff', '--quiet', head, '--', '.', ':!CHANGELOG.md'])
    require(diff.returncode == 0, '版本分支与主线重算的版本文件不符，请检查是否混入其他改动')
    previous = git('show', base + ':CHANGELOG.md')
    current = git('show', head + ':CHANGELOG.md')
    header = ['# 发布记录', '', '## ' + version, '']
    tail = previous[2:]
    require(git('ls-tree', head, '--', 'CHANGELOG.md')[0].startswith('100644 blob ')
            and current[:4] == header and current[-len(tail):] == tail
            and any(line.strip() for line in current[4:-len(tail)])
            and not any(line.startswith('## ') for line in current[4:-len(tail)]),
            '只允许编辑本次发布说明，须保留版本标题和历史内容')
    return git('rev-parse', head + '^{tree}')[0]


def check_ci(number, version, head, base):
    # pr-tests.yml 的五组均强制检查实际合并提交的两个父提交。
    runs = api(f'actions/workflows/pr-tests.yml/runs?head_sha={head}&per_page=100')['workflow_runs']
    matching = [r for r in runs if r['head_sha'] == head and r['head_branch'] == 'release/' + version
                and (r['head_repository'] or {}).get('full_name') == REPO
                and r['event'] in ('pull_request', 'workflow_dispatch')
                and r['display_title'] == f'Release PR {number} @ {base}']
    require(matching and matching[0]['conclusion'] == 'success',
            '当前主线和批准提交的 Windows 检查尚未通过。检查通过后重新提交 Approve。')
    jobs = api(f"actions/runs/{matching[0]['id']}/jobs")['jobs']
    required = {'Windows x64 / Python 3.12', *(f'Windows 离线测试（第 {n} 组）' for n in range(1, 6))}
    require(required <= {j['name'] for j in jobs if j['conclusion'] == 'success'},
            '缺少成功的 Windows 测试组或汇总检查')


def confirm(event):
    number, version, head, base = candidate(event)
    tree = check_files(version, head, base)
    check_ci(number, version, head, base)
    path = f'pulls/{number}'
    review = api(f"{path}/reviews/{event['review']['id']}")
    require(review['user']['login'] == OWNER and review['commit_id'] == head
            and review['state'].lower() == 'approved', '批准已撤回或批准对象不符')
    pr = api(path)
    require(pr['state'] == 'open' and not pr['draft'] and pr['head']['sha'] == head
            and pr['base']['ref'] == 'main' and pr['head']['ref'] == 'release/' + version
            and (pr['body'] or '').startswith(f'<!-- ok-sp-cloud-release {version} -->')
            and pr['head']['repo']['full_name'] == REPO and pr['mergeable'] is True
            and api('git/ref/heads/main')['object']['sha'] == base,
            'PR 或主线已变化，请核对后重新批准')
    result = api(path + '/merge', 'PUT', merge_method='squash', sha=head,
                 commit_title=f'准备 {version} 正式版 (#{number})')
    require(result.get('merged'), '版本 PR 未合入，未创建标签')
    commit = result['sha']
    merged = api('git/commits/' + commit)
    require([p['sha'] for p in merged['parents']] == [base] and merged['tree']['sha'] == tree,
            '合并结果与批准版本不符，已停止打标签，请检查主线')
    # 只创建新标签，重名时 GitHub 会拒绝。GITHUB_TOKEN 的 push 不会另起一次发布。
    tag = api('git/refs', 'POST', ref='refs/tags/' + version, sha=commit)
    require(tag['object']['sha'] == commit, '标签与合并提交不符，停止发布')
    return version, commit


def main():
    version, commit = confirm(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8')))
    with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='utf-8') as output:
        print(f'tag={version}\ncommit={commit}', file=output)
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a', encoding='utf-8') as summary:
        print(f'已核对并合入 {commit}，已创建 {version} 标签。请等待 Windows 打包和包内检查。', file=summary)


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        message = f'云端发布未完成，{exc}'
        with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a', encoding='utf-8') as summary:
            print(message, file=summary)
        sys.exit(message)
