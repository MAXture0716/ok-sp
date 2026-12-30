"""src/atomic_io.py 的纯离线单元测试与迁移点回归验证。"""
from contextlib import chdir
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.atomic_io import atomic_write_bytes, atomic_write_json, atomic_write_text


class AtomicIOTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_write_bytes_text_and_json_preserve_exact_format_and_lf(self):
        raw_path = self.root / 'nested' / 'bin.dat'
        self.assertEqual(atomic_write_bytes(str(raw_path), bytearray(b'\x00\x01\n\x02')), raw_path)
        self.assertEqual(raw_path.read_bytes(), b'\x00\x01\n\x02')
        self.assertEqual(atomic_write_bytes(raw_path, memoryview(b'updated')), raw_path)
        self.assertEqual(raw_path.read_bytes(), b'updated')

        txt_path = self.root / 'note.txt'
        atomic_write_text(txt_path, '第一行\n第二行\n')
        self.assertEqual(txt_path.read_bytes(), '第一行\n第二行\n'.encode('utf-8'))
        self.assertNotIn(b'\r\n', txt_path.read_bytes())

        json_path = self.root / 'data.json'
        payload = {'中文': 1, 'b': [2, 3], 'a': True}
        atomic_write_json(json_path, payload, indent=2, trailing_newline=True)
        expected = (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        self.assertEqual(json_path.read_bytes(), expected)

        compact_path = self.root / 'compact.json'
        atomic_write_json(compact_path, payload, separators=(',', ':'), suffix='.saving')
        self.assertEqual(
            compact_path.read_bytes(),
            json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8'),
        )
        self.assertEqual(
            sorted(p.name for p in self.root.iterdir()),
            ['compact.json', 'data.json', 'nested', 'note.txt'],
        )

    def test_bare_relative_path_writes_in_current_directory(self):
        with chdir(self.root):
            target = atomic_write_json('relative.json', {'ok': True})
            self.assertEqual(target, Path('relative.json'))
            self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'ok': True})
            self.assertEqual([p.name for p in self.root.iterdir()], ['relative.json'])

    def test_invalid_inputs_fail_before_touching_filesystem(self):
        missing_dir = self.root / 'never_created'
        target = missing_dir / 'out.json'
        with self.assertRaises(ValueError):
            atomic_write_json(target, {'bad': float('nan')}, allow_nan=False)
        with self.assertRaises(TypeError):
            atomic_write_json(target, {'bad': object()})
        with self.assertRaises(UnicodeEncodeError):
            atomic_write_text(target, '\ud800')
        with self.assertRaises(TypeError):
            atomic_write_text(target, b'not-str')
        with self.assertRaises(TypeError):
            atomic_write_bytes(target, 'not-bytes')
        self.assertFalse(missing_dir.exists())

    def test_fsync_flag_controls_os_fsync_and_cleans_temp_on_failure(self):
        target = self.root / 'synced.json'
        target.write_bytes(b'{"old":1}')

        with patch('os.fsync', wraps=os.fsync) as fsync:
            atomic_write_json(target, {'v': 1}, fsync=False)
            fsync.assert_not_called()
            atomic_write_json(target, {'v': 2}, fsync=True)
            fsync.assert_called_once()

        before = target.read_bytes()
        with patch('os.fsync', side_effect=OSError('fsync failed')):
            with self.assertRaises(OSError):
                atomic_write_json(target, {'v': 3}, fsync=True)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_before_replace_runs_after_close_and_aborts_cleanly(self):
        target = self.root / 'cas.json'
        target.write_bytes(b'{"v":1}')
        seen = []

        def check_ok():
            # 替换尚未发生，原文件仍是旧内容；临时文件已关闭且位于同目录
            seen.append(target.read_bytes())
            tmps = [p for p in self.root.iterdir() if p != target]
            self.assertEqual(len(tmps), 1)
            self.assertTrue(tmps[0].name.endswith('.tmp'))
            self.assertEqual(json.loads(tmps[0].read_bytes()), {'v': 2})

        atomic_write_json(target, {'v': 2}, before_replace=check_ok)
        self.assertEqual(seen, [b'{"v":1}'])
        self.assertEqual(json.loads(target.read_bytes()), {'v': 2})
        self.assertEqual(list(self.root.iterdir()), [target])

        def check_abort():
            raise ValueError('changed concurrently')

        with self.assertRaisesRegex(ValueError, 'changed concurrently'):
            atomic_write_json(target, {'v': 3}, before_replace=check_abort)
        self.assertEqual(json.loads(target.read_bytes()), {'v': 2})
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_replace_fdopen_and_base_exception_clean_temp_without_masking(self):
        target = self.root / 'keep.json'
        target.write_bytes(b'{"keep":true}')

        # 1. replace 抛 PermissionError 且 unlink 也失败时，绝不掩盖原始 PermissionError
        with (patch.object(Path, 'replace', side_effect=PermissionError('target locked')),
              patch.object(Path, 'unlink', side_effect=PermissionError('temp locked'))):
            with self.assertRaisesRegex(PermissionError, 'target locked'):
                atomic_write_json(target, {'keep': False})
        for p in list(self.root.iterdir()):
            if p != target:
                p.unlink()

        # 2. KeyboardInterrupt (BaseException) 在 before_replace 期间同样清理临时文件
        with self.assertRaises(KeyboardInterrupt):
            atomic_write_json(target, {'keep': False}, before_replace=lambda: (_ for _ in ()).throw(KeyboardInterrupt()))
        self.assertEqual(target.read_bytes(), b'{"keep":true}')
        self.assertEqual(list(self.root.iterdir()), [target])

        # 3. os.fdopen 失败时关闭 fd 并删除临时文件，不泄漏句柄或文件
        with patch('os.fdopen', side_effect=OSError('fdopen failed')), patch('os.close', wraps=os.close) as close:
            with self.assertRaisesRegex(OSError, 'fdopen failed'):
                atomic_write_bytes(target, b'new')
            close.assert_called_once()
        self.assertEqual(target.read_bytes(), b'{"keep":true}')
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_both_os_replace_and_path_replace_monkeypatches_intercept_once(self):
        target = self.root / 'patch.json'
        with patch('os.replace', wraps=os.replace) as os_rep:
            atomic_write_json(target, {'n': 1})
            os_rep.assert_called_once()

        seen = []
        real_replace = Path.replace

        def spy_replace(src, dst):
            seen.append(dst)
            return real_replace(src, dst)

        with patch.object(Path, 'replace', spy_replace):
            atomic_write_json(target, {'n': 2}, prefix='.custom_', suffix='.bak')
        self.assertEqual(seen, [target])
        self.assertEqual(json.loads(target.read_bytes()), {'n': 2})

    @unittest.skipUnless(os.name == 'nt', 'Windows 目标文件占用测试')
    def test_windows_open_target_raises_permission_error_without_temp_leak(self):
        target = self.root / 'locked.json'
        target.write_bytes(b'{"v":1}')
        with target.open('rb'):
            with self.assertRaises(PermissionError):
                atomic_write_json(target, {'v': 2})
        self.assertEqual(target.read_bytes(), b'{"v":1}')
        self.assertEqual(list(self.root.iterdir()), [target])


class MigratedSitesRegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_weekly_ledger_fsync_lf_and_no_temp_leak_on_error(self):
        from src.daily_flow.modules import weekly_review as wr

        tz = timezone(timedelta(hours=8))
        now = datetime(2026, 12, 21, 22, 0, tzinfo=tz)
        path = self.root / 'weekly-review.json'
        ledger = wr.WeeklyLedger(path)
        view = wr.WeeklyView('告别与焚毁', 0, 3)

        with patch('os.fsync', wraps=os.fsync) as fsync:
            ledger.record_exhausted('告别与焚毁', '三阶', view, now=now)
            fsync.assert_called_once()
        raw = path.read_bytes()
        self.assertTrue(raw.endswith(b'\n'))
        self.assertNotIn(b'\r\n', raw)

        with patch.object(Path, 'replace', side_effect=PermissionError('busy')):
            with self.assertRaises(PermissionError):
                ledger.clear_current_week(now=now)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(list(self.root.iterdir()), [path])

    @unittest.skipUnless(find_spec('numpy'), '需要 NumPy')
    def test_gather_routes_double_save_cas_and_no_temp_leak(self):
        from src.daily_flow.modules import gather_routes as gr
        from src.daily_flow.modules.street_ui import SPOTS

        path = self.root / 'gather-routes.json'
        routes = gr.Routes(path)
        routes.saved['测试路'] = {
            '巡逻点': str(SPOTS[0]),
            '日期': '2026-12-27 12:34:56',
            '轨迹': [{'位置': [0, 0]}, {'位置': [0, 2]}],
        }
        routes.save()
        first = path.read_bytes()
        routes.last['测试路'] = '2026-12-27 12:35:00'
        routes.save()
        second = path.read_bytes()
        self.assertNotEqual(first, second)
        self.assertNotIn(b'\r\n', second)

        with patch.object(Path, 'replace', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(RuntimeError, '无法保存采集路线'):
                routes.save()
        self.assertEqual(path.read_bytes(), second)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_gacha_records_fsync_compact_and_no_saving_leak(self):
        from src.gacha import GachaError, records

        store = records.Store(self.root)
        uid = '987654321'
        pull = {'pool': '2001', 'name': '示例', 'time': '2026-12-27 12:00:00', 'star': 5, 'up': True}
        with patch('os.fsync', wraps=os.fsync) as fsync:
            self.assertEqual(store.add(uid, [pull]), 1)
            fsync.assert_called_once()
        path = self.root / f'{uid}.json'
        raw = path.read_bytes()
        self.assertNotIn(b'\n', raw)
        self.assertNotIn(b': ', raw)

        with patch('src.gacha.records.os.replace', side_effect=PermissionError(13, 'locked', str(path))):
            with self.assertRaises(GachaError) as caught:
                store.add(uid, [dict(pull, time='2026-12-27 12:00:01')])
        self.assertEqual(caught.exception.kind, 'disk')
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_report_and_task_settings_no_temp_leak_on_replace_failure(self):
        from src import task_settings
        from src.daily_flow.report import DailyReport

        rep = DailyReport.create()
        saved = rep.save(self.root)
        first = saved.read_bytes()
        self.assertNotIn(b'\r\n', first)
        with patch.object(Path, 'replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                rep.save(self.root)
        self.assertEqual(saved.read_bytes(), first)
        self.assertEqual(list(self.root.iterdir()), [saved])

        cfg_dir = self.root / 'cfg'
        cfg_path = cfg_dir / 'Task.json'
        task_settings._write(cfg_path, {'中文': True})
        cfg_raw = cfg_path.read_bytes()
        self.assertEqual(cfg_raw, json.dumps({'中文': True}, ensure_ascii=False, indent=4).encode('utf-8'))
        with patch('os.replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                task_settings._write(cfg_path, {'中文': False})
        self.assertEqual(cfg_path.read_bytes(), cfg_raw)
        self.assertEqual(list(cfg_dir.iterdir()), [cfg_path])


if __name__ == '__main__':
    unittest.main()
