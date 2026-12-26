"""扫描生产模块之间的循环，保留每条导入的文件、行号和符号。"""
import ast
from collections import Counter, deque
from importlib.util import resolve_name
from pathlib import Path
import unittest

from tests.test_architecture import MODULES, ROOT, imports
from tests.test_reward_imports import ALLOWED


def runtime_imports(tree, package):
    """沿用架构检查的相对导入解析，另查模块名写在调用里的动态导入。"""
    for node in ast.walk(tree):
        if (isinstance(node, ast.If) and isinstance(node.test, (ast.Name, ast.Attribute))
                and ast.unparse(node.test) in ('TYPE_CHECKING', 'typing.TYPE_CHECKING')):
            node.body = []  # 类型检查分支不会执行，else 仍需检查。
    yield from imports(tree, package)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        name = node.args[0]
        if not isinstance(name, ast.Constant) or not isinstance(name.value, str):
            continue
        if (not isinstance(node.func, (ast.Name, ast.Attribute))
                or ast.unparse(node.func) not in ('import_module', 'importlib.import_module', '__import__')):
            continue
        target = name.value
        if target.startswith('.'):
            if len(node.args) < 2:
                continue
            base = node.args[1]
            if isinstance(base, ast.Name) and base.id == '__package__':
                target = resolve_name(target, package)
            elif isinstance(base, ast.Constant) and isinstance(base.value, str):
                target = resolve_name(target, base.value)
            else:
                continue
        yield node.lineno, target


def graph_of(files):
    """from 包 import 子模块 优先连到子模块；导入成员则连到定义所在模块。"""
    modules = {'.'.join(path.with_suffix('').parts).removesuffix('.__init__'): path for path in files}
    graph = {}
    for source, path in modules.items():
        tree = ast.parse(files[path], filename=path.as_posix())
        package = '.'.join(path.parts[:-1])
        graph[source] = []
        for line, symbol in sorted(runtime_imports(tree, package), key=lambda item: item[0]):
            target = symbol if symbol in modules else symbol.rpartition('.')[0]
            if target in modules and (target != source or symbol == source):
                graph[source].append((target, symbol, f'{path.as_posix()}:{line} [{symbol}]'))
    return graph


def route(graph, start, end):
    if start == end:
        return ()
    queue = deque([(start, ())])
    seen = {start}
    while queue:
        current, path = queue.popleft()
        for target, _, step in graph[current]:
            if target == end:
                return (*path, step)
            if target not in seen:
                seen.add(target)
                queue.append((target, (*path, step)))


def new_cycles(graph, known=()):
    # 旧引用只能抵扣自身一次。找返回路径时保留所有边，避免漏掉经由旧引用的新环。
    remaining = Counter(known)
    for source in sorted(graph):
        for target, symbol, step in graph[source]:
            edge = source, symbol
            if remaining[edge]:
                remaining[edge] -= 1
                continue
            back = route(graph, target, source)
            if back is not None:
                yield ' -> '.join((step, *back))


def pending_reward_imports():
    # #441 复用原本逐项核对的符号，排除不在原环中的分页、新增读取器等模块。
    rewards = {'detective', 'mail', 'pc_cycle', 'pc_ui', 'reward_cycle', 'reward_ui', 'roam', 'signin'}
    for name in rewards:
        for symbol in ALLOWED.get(name, '').split():
            if symbol.split('.')[0] in rewards:
                yield MODULES + '.' + name, MODULES + '.' + symbol


class ProductionImportTests(unittest.TestCase):
    def test_no_new_cycles(self):
        paths = [ROOT / 'main.py', *sorted((ROOT / 'src').rglob('*.py'))]
        graph = graph_of({p.relative_to(ROOT): p.read_bytes() for p in paths})
        errors = list(new_cycles(graph, pending_reward_imports()))
        if errors:
            self.fail('发现新的循环导入，请检查调用方向\n' + '\n'.join(errors))

    def test_explicit_self_import_has_a_single_location(self):
        graph = graph_of({Path('src/a.py'): 'import src.a'})
        self.assertEqual(list(new_cycles(graph)), ['src/a.py:1 [src.a]'])

    def test_relative_reexport_and_local_import_show_the_shortest_path(self):
        graph = graph_of({
            Path('a/__init__.py'): 'from . import b',
            Path('a/b.py'): 'def run():\n    from .c import read',
            Path('a/c.py'): 'from a import start',
        })
        self.assertIn('a/b.py:2 [a.c.read] -> a/c.py:1 [a.start] -> a/__init__.py:1 [a.b]',
                      list(new_cycles(graph)))

    def test_known_symbols_cannot_cover_a_new_symbol_duplicate_or_detour(self):
        graph = graph_of({
            Path('a.py'): 'from b import old, new\nfrom b import old',
            Path('b.py'): 'import a\nimport other',
            Path('other.py'): 'import a',
        })
        errors = list(new_cycles(graph, [('a', 'b.old'), ('b', 'a')]))
        self.assertEqual(errors, [
            'a.py:1 [b.new] -> b.py:1 [a]',
            'a.py:2 [b.old] -> b.py:1 [a]',
            'b.py:2 [other] -> other.py:1 [a] -> a.py:1 [b.old]',
            'other.py:1 [a] -> a.py:1 [b.old] -> b.py:2 [other]',
        ])

    def test_type_only_import_is_ignored_but_else_and_literal_dispatch_count(self):
        graph = graph_of({
            Path('app/a.py'): 'if typing.TYPE_CHECKING:\n    from . import b\nelse:\n    from . import c',
            Path('app/b.py'): 'import app.a',
            Path('app/c.py'): 'import_module(".a", __package__)',
        })
        errors = list(new_cycles(graph))
        self.assertEqual(len(errors), 2)
        self.assertIn('app/a.py:4 [app.c] -> app/c.py:1 [app.a]', errors)

    def test_old_child_imports_cannot_return_after_transport_split(self):
        files = {
            Path('src/child_start.py'): 'from src import child_session_runtime',
            Path('src/child_session_runtime.py'): 'from .child_start import GameStart',
        }
        graph = graph_of(files)
        self.assertEqual(len(list(new_cycles(graph, pending_reward_imports()))), 2)

    def test_new_reader_in_a_known_cycle_is_reported(self):
        graph = graph_of({
            Path('src/daily_flow/modules/mail.py'): 'from .reward_cycle import RewardModule',
            Path('src/daily_flow/modules/reward_cycle.py'): 'from . import extra_reader',
            Path('src/daily_flow/modules/extra_reader.py'): 'importlib.import_module("src.daily_flow.modules.mail")',
        })
        errors = list(new_cycles(graph, pending_reward_imports()))
        self.assertEqual(len(errors), 2)
        self.assertIn('extra_reader.py:1', errors[0])
        self.assertIn('mail.py:1', errors[0])
        self.assertIn('reward_cycle.py:1', errors[0])
