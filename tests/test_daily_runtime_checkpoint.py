"""一键日常实际运行时断点落盘测试（Part of #376）。

所有用例使用独立临时目录和替身模块/模拟输入，不连接真实游戏、不使用真实账号、不花费行程或精力。
本文件与独立模块 src/daily_flow/daily_checkpoint_runtime.py 配合，不修改开放中的 #435 / #448 / #449 占用文件。
"""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from src.daily_flow import daily_order, extras
from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan, EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.daily_checkpoint_runtime import (
    RuntimeCheckpointRecorder,
    checkpoint_path_for,
    create_recorder_for_task,
    plan_order_and_digest,
    stop_reason_for,
)
from src.daily_flow.daily_resume import (
    BudgetSnapshot,
    CheckpointStore,
    from_daily_report,
    preview_resume,
)
from src.daily_flow.failure import Failure, Kind
from src.daily_flow.journal import ActionJournal
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import DailyReport
from src.daily_flow.window_retry import INTERRUPTIONS, blocked, hard_stop

HAS_OK = all(importlib.util.find_spec(name) for name in ('ok', 'numpy', 'PySide6'))


class _ScriptModule:
    def __init__(self, module_id, title, config_key, order, fn):
        self.module_id = module_id
        self.title = title
        self.config_key = config_key
        self.order = order
        self.evidence_level = EvidenceLevel.LIVE_VERIFIED
        self._fn = fn

    def run(self, task, lease, gateway):
        return self._fn(task, lease, gateway)


def _ok_result(module_id, title, *, actions=1, verified=1, note='已核验'):
    return ModuleResult(
        module_id,
        ModuleStatus.COMPLETED,
        title,
        EvidenceLevel.LIVE_VERIFIED,
        actions=actions,
        verified_actions=verified,
        returned_home=True,
        note=note,
    )


class DailyCheckpointRuntimeLogicTests(unittest.TestCase):
    """纯流程层逻辑测试（不依赖 OK 或 Qt，可在 Linux 与 Windows 同跑）。"""

    def setUp(self):
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.store = CheckpointStore(self.tmp / 'daily-resume.json')
        self.journal = ActionJournal(self.tmp / 'daily-pending.json', self.tmp / 'estate-pending.txt')

    def _seed_existing_checkpoint(self, run_id='old-valid-run') -> dict:
        rep = DailyReport.create()
        rep.run_id = run_id
        rep.modules.append(_ok_result('estate', '城市地产'))
        rep.finish('partial')
        cp = from_daily_report(
            rep,
            ('estate', 'mail'),
            cycle_key='',
            account_digest='',
            config_digest='seed1234567890ab',
            budget=BudgetSnapshot(enabled=True, confirmed=False, source='unconnected'),
            stop_reason='f10',
        )
        self.store.save(cp)
        return json.loads(self.store.path.read_text(encoding='utf-8'))

    def test_incremental_save_dedup_clicked_vs_verified_and_privacy_scrub(self):
        """每个模块确认后增量保存、相同快照去重、区分已点击与已核验、绝不落盘原始说明/路径/UID。"""
        cfg = {'城市地产': True, '邮件': True, '城中漫游/足迹': True, '保存执行报告': False}
        order, digest = plan_order_and_digest(cfg)
        rec = RuntimeCheckpointRecorder(self.store, order, digest)
        self.assertTrue(rec.try_begin())
        self.addCleanup(rec.close)

        rep = DailyReport.create()
        # 1. 第一个模块核验完成，且 note 故意夹带本机路径、UID 和 OCR 原文
        rep.modules.append(
            _ok_result(
                'estate', '城市地产', actions=1, verified=1,
                note=r'OCR原文=某玩家 UID 1234567890 路径 C:\Users\alice\secret\file.png',
            )
        )
        self.assertTrue(rec.on_progress(rep, activated=True))
        self.assertEqual(rec.save_count, 1)
        # 重复调用同一状态不得重复写盘
        self.assertFalse(rec.on_progress(rep, activated=True))
        self.assertEqual(rec.save_count, 1)

        # 2. 第二个模块「已点击但零核验」：即使误报 COMPLETED 也绝不能记成 done
        rep.modules.append(
            ModuleResult(
                'mail', ModuleStatus.COMPLETED, '邮件', EvidenceLevel.LIVE_PARTIAL,
                actions=2, verified_actions=0, returned_home=True, note='点击了领取但未核验',
            )
        )
        self.assertTrue(rec.on_progress(rep, activated=True))
        self.assertEqual(rec.save_count, 2)

        # 3. 核查磁盘 JSON：无原始说明、无路径、无 UID、无完整配置；且缺可靠依据保持未知
        raw_text = self.store.path.read_text(encoding='utf-8')
        for forbidden in ('alice', '1234567890', 'OCR原文', '点击了领取', 'C:\\', '保存执行报告'):
            self.assertNotIn(forbidden, raw_text)
        loaded = CheckpointStore(self.store.path).load()
        self.assertEqual(loaded.cycle_key, '')
        self.assertEqual(loaded.account_digest, '')
        self.assertIsNotNone(loaded.budget)
        self.assertFalse(loaded.budget.confirmed)
        by_id = {item.module_id: item for item in loaded.items}
        self.assertEqual(by_id['estate'].state, 'done')
        self.assertEqual(by_id['estate'].note, '')
        self.assertEqual(by_id['mail'].state, 'failed')  # 已点击未核验绝不算 done
        self.assertEqual(by_id['roam'].state, 'not_started')

    def test_duplicate_launch_unactivated_and_stale_callback_never_overwrite_valid_checkpoint(self):
        """并发重复启动、未获运行权及轮次结束后的过期回写均不得覆盖有效旧断点。"""
        before = self._seed_existing_checkpoint()
        order, digest = ('estate', 'mail'), 'abcd1234abcd1234'

        # 1. 未取得运行权（activated=False）：save 拒绝覆盖
        r1 = RuntimeCheckpointRecorder(self.store, order, digest)
        self.assertTrue(r1.try_begin())
        rep_unauth = DailyReport.create().finish('not_authorized')
        self.assertFalse(r1.save(rep_unauth))
        self.assertEqual(json.loads(self.store.path.read_text(encoding='utf-8')), before)

        # 2. 并发重复启动：r1 仍在运行时 r2.try_begin() 返回 False，绝不覆盖旧断点
        r2 = RuntimeCheckpointRecorder(self.store, order, digest)
        self.assertFalse(r2.try_begin())
        r2.activate()
        self.assertFalse(r2.activated)
        self.assertFalse(r2.save(DailyReport.create().finish('completed')))
        self.assertEqual(json.loads(self.store.path.read_text(encoding='utf-8')), before)

        # 3. r1 结束关闭后，过期回调不得回写覆盖后续新断点
        r1.close()
        r3 = RuntimeCheckpointRecorder(self.store, order, digest)
        self.assertTrue(r3.try_begin())
        self.addCleanup(r3.close)
        rep_new = DailyReport.create()
        rep_new.run_id = 'fresh-run'
        rep_new.modules.append(_ok_result('estate', '城市地产'))
        rep_new.modules.append(_ok_result('mail', '邮件'))
        rep_new.finish('completed')
        self.assertTrue(r3.on_progress(rep_new, activated=True))

        # 模拟 r1 的过期回调试图回写旧进度
        rep_stale = DailyReport.create()
        rep_stale.run_id = 'stale-run'
        rep_stale.modules.append(ModuleResult('estate', ModuleStatus.FAILED, '城市地产'))
        self.assertFalse(r1.on_progress(rep_stale, activated=True))
        self.assertEqual(CheckpointStore(self.store.path).load().run_id, 'fresh-run')

    def test_atomic_write_failure_keeps_old_checkpoint_and_leaves_no_temp_files(self):
        """原子写失败（os.replace 异常）不崩任务、不覆盖有效旧断点、不留临时文件。"""
        before = self._seed_existing_checkpoint()
        errors = []
        rec = RuntimeCheckpointRecorder(self.store, ('estate', 'mail'), 'abcd1234abcd1234', on_error=errors.append)
        self.assertTrue(rec.try_begin())
        self.addCleanup(rec.close)

        rep = DailyReport.create()
        rep.run_id = 'new-run-write-fail'
        rep.modules.append(_ok_result('estate', '城市地产'))
        rep.finish('partial')

        with patch('src.daily_flow.daily_resume.os.replace', side_effect=OSError('disk full')):
            self.assertFalse(rec.on_progress(rep, activated=True))

        self.assertEqual(len(errors), 1)
        self.assertEqual(rec.save_count, 0)
        self.assertEqual(json.loads(self.store.path.read_text(encoding='utf-8')), before)
        self.assertEqual(list(self.tmp.glob('.resume_*.tmp')), [])

    def test_orchestrator_f10_window_not_recovered_pending_and_lease_busy(self):
        """结合真实 DailyOrchestrator 验证：F10、窗口未恢复、待核未决、运行中待核与已占用（LeaseBusy）。"""
        # A. 已有有效旧断点，开跑前遇 LeaseBusy（未获运行权）-> 不覆盖旧断点
        before = self._seed_existing_checkpoint()
        lease_mgr = WindowLeaseManager()
        held = lease_mgr.acquire()
        try:
            rec_busy = RuntimeCheckpointRecorder(self.store, ('estate', 'mail'), 'abcd1234abcd1234')
            self.assertTrue(rec_busy.try_begin())
            try:
                gw = ActionGateway(SimpleNamespace(), self.journal)
                rep_busy = DailyOrchestrator(
                    SimpleNamespace(), [_ScriptModule('estate', '城市地产', '城市地产', 10, lambda *_: _ok_result('estate', '城市地产'))],
                    gw, config={'自动执行授权': True}, lease_manager=lease_mgr,
                ).run()
                self.assertEqual(rep_busy.overall_status, 'busy')
                self.assertFalse(rec_busy.save(rep_busy))
            finally:
                rec_busy.close()
        finally:
            held.release()
        self.assertEqual(json.loads(self.store.path.read_text(encoding='utf-8')), before)

        # B. F10 硬停：第一项核验完成，第二项按住 F10 -> 保留第一项 done、stop_reason='f10'
        def f10_step(*_):
            raise hard_stop('按下 F10，停止本次前台操作')

        rec_f10 = RuntimeCheckpointRecorder(self.store, ('estate', 'mail', 'roam'), 'abcd1234abcd1234')
        self.assertTrue(rec_f10.try_begin())
        try:
            gw = ActionGateway(SimpleNamespace(), self.journal)
            rep_f10 = DailyOrchestrator(
                SimpleNamespace(),
                [
                    _ScriptModule('estate', '城市地产', '城市地产', 10, lambda *_: _ok_result('estate', '城市地产')),
                    _ScriptModule('mail', '邮件', '邮件', 30, f10_step),
                    _ScriptModule('roam', '城中漫游/足迹', '城中漫游/足迹', 40, lambda *_: _ok_result('roam', '城中漫游/足迹')),
                ],
                gw, config={'自动执行授权': True}, lease_manager=WindowLeaseManager(),
            ).run()
            self.assertTrue(rec_f10.on_progress(rep_f10, activated=True))
        finally:
            rec_f10.close()
        cp_f10 = self.store.load()
        self.assertEqual(cp_f10.stop_reason, 'f10')
        self.assertEqual({i.module_id: i.state for i in cp_f10.items}, {'estate': 'done', 'mail': 'failed', 'roam': 'not_started'})

        # C. 窗口未恢复：弹窗遮挡且 wait_window_ready 返回 False -> stop_reason='window_not_recovered'
        INTERRUPTIONS.clear()

        def popup_step(*_):
            raise blocked('所选窗口不在前台，已停止输入。')

        rec_win = RuntimeCheckpointRecorder(self.store, ('estate', 'mail', 'roam'), 'abcd1234abcd1234')
        self.assertTrue(rec_win.try_begin())
        try:
            gw = ActionGateway(SimpleNamespace(), self.journal)
            rep_win = DailyOrchestrator(
                SimpleNamespace(wait_window_ready=lambda *_: False),
                [
                    _ScriptModule('estate', '城市地产', '城市地产', 10, lambda *_: _ok_result('estate', '城市地产')),
                    _ScriptModule('mail', '邮件', '邮件', 30, popup_step),
                    _ScriptModule('roam', '城中漫游/足迹', '城中漫游/足迹', 40, lambda *_: _ok_result('roam', '城中漫游/足迹')),
                ],
                gw, config={'自动执行授权': True}, lease_manager=WindowLeaseManager(),
            ).run()
            self.assertTrue(rec_win.on_progress(rep_win, activated=True))
        finally:
            rec_win.close()
        cp_win = self.store.load()
        self.assertEqual(cp_win.stop_reason, 'window_not_recovered')
        self.assertEqual({i.module_id: i.state for i in cp_win.items}, {'estate': 'done', 'mail': 'failed', 'roam': 'not_started'})

        # D. 运行中提交后待核未决：estate 完成、mail 写下真实作用域待核记录后结果不明 -> mail 为 pending、待核文件不被清除
        INTERRUPTIONS.clear()

        def claim_pending(_task, _lease, gateway):
            gateway.journal.begin(ActionPlan('mail', 'mail-1', 'reward_mail', 'mail_all', '领取全部邮件', mutating=True))
            return ModuleResult('mail', ModuleStatus.UNCERTAIN, '邮件', EvidenceLevel.LIVE_PARTIAL,
                                actions=1, verified_actions=0, returned_home=False, note='领取结果不明')

        rec_pend = RuntimeCheckpointRecorder(self.store, ('estate', 'mail', 'roam'), 'abcd1234abcd1234')
        self.assertTrue(rec_pend.try_begin())
        try:
            gw = ActionGateway(SimpleNamespace(), self.journal)
            rep_pend = DailyOrchestrator(
                SimpleNamespace(),
                [
                    _ScriptModule('estate', '城市地产', '城市地产', 10, lambda *_: _ok_result('estate', '城市地产')),
                    _ScriptModule('mail', '邮件', '邮件', 30, claim_pending),
                    _ScriptModule('roam', '城中漫游/足迹', '城中漫游/足迹', 40, lambda *_: _ok_result('roam', '城中漫游/足迹')),
                ],
                gw, config={'自动执行授权': True}, lease_manager=WindowLeaseManager(),
            ).run()
            self.assertTrue(rec_pend.on_progress(rep_pend, activated=True))
        finally:
            rec_pend.close()
        cp_pend = self.store.load()
        self.assertEqual(cp_pend.stop_reason, 'pending_locked')
        self.assertEqual({i.module_id: i.state for i in cp_pend.items}, {'estate': 'done', 'mail': 'pending', 'roam': 'not_started'})
        self.assertTrue((self.tmp / 'daily-pending-mail.json').is_file())  # 绝不自动清除待核记录

        # E. 开跑前已有全局待核记录时再次开跑（未取得租约直接返回 uncertain）-> 不覆盖上轮断点（estate=done 保持完好）
        self.journal.begin(ActionPlan('daily', 'claim', 'HOME', 'claim', '全局待核', mutating=True))
        saved_before_retry = json.loads(self.store.path.read_text(encoding='utf-8'))
        rec_blocked = RuntimeCheckpointRecorder(self.store, ('estate', 'mail', 'roam'), 'abcd1234abcd1234')
        self.assertTrue(rec_blocked.try_begin())
        try:
            gw = ActionGateway(SimpleNamespace(), self.journal)
            rep_blocked = DailyOrchestrator(
                SimpleNamespace(),
                [_ScriptModule('estate', '城市地产', '城市地产', 10, lambda *_: _ok_result('estate', '城市地产'))],
                gw, config={'自动执行授权': True}, lease_manager=WindowLeaseManager(),
            ).run()
            self.assertEqual(rep_blocked.overall_status, 'uncertain')
            # 未进入租约执行，不调用 activate -> save 拒绝覆盖有效旧断点
            self.assertFalse(rec_blocked.save(rep_blocked))
        finally:
            rec_blocked.close()
        self.assertEqual(json.loads(self.store.path.read_text(encoding='utf-8')), saved_before_retry)
        self.assertTrue(self.journal.has_pending())

    def test_config_and_spending_digest_and_cross_cycle_or_unknown_evidence_block_resume(self):
        """配置变化、消费授权变更、跨周期、账号/预算不明均不可静默续跑或消费。"""
        base_cfg = {
            '城市地产': True, '邮件': True, '自动历练': False, '允许消耗精力领奖': False,
            '每日送礼': True, '礼物不够就去买': False, '最多花多少古董币': 0,
            '跨任务共享预算': False, '共享精力上限': 0,
            '咖啡工坊': True, '保存执行报告': False, '总超时（秒）': 600,
        }
        order1, d1 = plan_order_and_digest(base_cfg, extra_configs={'extra_coffee': {'领取次数': 0}}, include_spending_keys=True)
        for label, changed_cfg, changed_extra in (
            ('礼物自动购买切换', {**base_cfg, '礼物不够就去买': True}, {'extra_coffee': {'领取次数': 0}}),
            ('送礼金额上限变更', {**base_cfg, '最多花多少古董币': 5000}, {'extra_coffee': {'领取次数': 0}}),
            ('精力领奖授权切换', {**base_cfg, '允许消耗精力领奖': True}, {'extra_coffee': {'领取次数': 0}}),
            ('共享预算开关/上限变更', {**base_cfg, '跨任务共享预算': True, '共享精力上限': 120}, {'extra_coffee': {'领取次数': 0}}),
            ('追加玩法领取次数变更', base_cfg, {'extra_coffee': {'领取次数': 2}}),
        ):
            with self.subTest(label=label):
                _, d2 = plan_order_and_digest(changed_cfg, extra_configs=changed_extra, include_spending_keys=True)
                self.assertNotEqual(d1, d2)

        # 默认保存（缺账号、缺周期、缺预算）-> preview_resume 明确标为不可续跑
        rec = RuntimeCheckpointRecorder(self.store, order1, d1)
        self.assertTrue(rec.try_begin())
        try:
            rep = DailyReport.create()
            rep.modules.append(_ok_result('estate', '城市地产'))
            rep.finish('partial')
            self.assertTrue(rec.on_progress(rep, activated=True))
        finally:
            rec.close()
        loaded = self.store.load()
        pv = preview_resume(
            loaded,
            current_cycle_key='',
            current_account_digest='',
            current_config_digest=d1,
            current_order=order1,
            journal=self.journal,
        )
        self.assertFalse(pv.can_resume)
        self.assertEqual(pv.reason_code, 'cycle_changed')

    def test_between_task_exit_extras_and_stop_reason_classification(self):
        """模块间退出、追加任务逐项确认与中途停手原因归类。"""
        class TaskDisabledException(Exception):
            pass

        class FinishedException(Exception):
            pass

        self.assertEqual(stop_reason_for(None, exc=TaskDisabledException()), 'task_disabled')
        self.assertEqual(stop_reason_for(None, exc=FinishedException()), 'exiting')

        # 追加任务逐项确认落盘
        hotel = '希尔伯特旅馆'
        bounty = '自动悬赏'
        cfg = {'邮件': True, hotel: True, bounty: True, '保存执行报告': False}
        order, digest = plan_order_and_digest(cfg)
        rec = RuntimeCheckpointRecorder(self.store, order, digest)
        self.assertTrue(rec.try_begin())
        self.addCleanup(rec.close)

        rep = DailyReport.create().finish('completed')
        rep.modules.append(_ok_result('mail', '邮件'))
        self.assertTrue(rec.on_progress(rep, activated=True))

        # 模拟追加任务 1 完成、追加任务 2 前 F10 停手
        class DummyExtra:
            def __init__(self, key, outcome):
                self.__class__ = type(extras.TASKS[key], (DummyExtra,), {})
                self.outcome, self.within, self._end = None, None, outcome

            def run(self):
                if callable(self._end):
                    self._end(self)
                else:
                    self.outcome = self._end

        def f10_extra(t):
            INTERRUPTIONS.hard_stop = '已按 F10 停止'
            t.outcome = Failure('任务', '步骤', Kind.TAKEOVER, '已按 F10 停止')
            raise RuntimeError('已按 F10 停止')

        daily = SimpleNamespace(
            executor=SimpleNamespace(onetime_tasks=[
                DummyExtra(hotel, Failure('旅馆', '结算', Kind.FINISHED, '完成')),
                DummyExtra(bounty, f10_extra),
            ]),
            manual_daily=True, info={}, running=True, config=cfg, check_runtime=MagicMock(),
        )
        daily.info_set = daily.info.__setitem__
        daily_order.forget(daily)
        daily_order.follow(daily, rep, [SimpleNamespace(module_id='mail')])
        with patch.object(extras, 'go_home'):
            done = extras.run(daily, rep, [hotel, bounty])
        self.assertFalse(done)
        self.assertTrue(rec.on_progress(rep, activated=True))

        cp = self.store.load()
        self.assertEqual(cp.stop_reason, 'f10')
        self.assertEqual({i.module_id: i.state for i in cp.items}, {
            'mail': 'done',
            'extra_hotel': 'done',
            'extra_bounty': 'failed',
        })


@unittest.skipUnless(HAS_OK, '需要 OK 和 Qt')
class DailyRuntimeEndToEndPreviewTests(unittest.TestCase):
    """临时目录完整链路：真实 DailyUnifiedTask 配置与入口 → 保存断点 → 重启重载 → #418 预览与 Overview。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def test_baseline_daily_unified_task_does_not_write_checkpoint_yet(self):
        """核对现状：未接入 #435/#448/#449 前，原 DailyUnifiedTask.run() 尚未落盘断点文件。"""
        from ok.util.config import Config
        from src.tasks import DailyUnifiedTask as mod

        with patch.object(Config, 'config_folder', str(self.tmp)), \
             patch.object(mod.og, 'my_app', MagicMock(), create=True), \
             patch.object(mod, 'ActionJournal', lambda: ActionJournal(self.tmp / 'daily-pending.json', self.tmp / 'estate-pending.txt')):
            executor = MagicMock(exit_event=MagicMock(is_set=lambda: False), exit_after_task=False)
            task = mod.DailyUnifiedTask(executor=executor, app=None)
            task.load_config()
            task.config['保存执行报告'] = False
            task.config['侦探行令'] = False
            task.config['城中漫游/足迹'] = False
            mods = [_ScriptModule('estate', '城市地产', '城市地产', 10, lambda *_: _ok_result('estate', '城市地产'))]
            with patch.object(task, 'build_modules', return_value=mods):
                task.run()
        self.assertFalse((self.tmp / 'daily-resume.json').exists())

    def test_end_to_end_task_entry_save_restart_reload_and_418_preview_consistency(self):
        """完整链路：真实 DailyUnifiedTask + 模拟输入执行（含关闭保存报告与 claim_again）→ 保存 → 重启读取 → #418 预览与 Overview。"""
        from ok.util.config import Config
        from src import daily_resume_dialog as rdialog
        from src.overview import Overview
        from src.tasks import DailyUnifiedTask as mod

        with patch.object(Config, 'config_folder', str(self.tmp)):
            executor = MagicMock(exit_event=MagicMock(is_set=lambda: False), exit_after_task=False)
            task = mod.DailyUnifiedTask(executor=executor, app=None)
            task.load_config()
            task.config['保存执行报告'] = False
            task.config['城市地产'] = True
            task.config['邮件'] = True
            task.config['城中漫游/足迹'] = True
            task.config['侦探行令'] = False
            task.config['自动历练'] = False

            # 验证与 #418 路径、顺序和摘要口径 100% 一致
            self.assertEqual(checkpoint_path_for(task.config.config_file), rdialog.checkpoint_path_for(task))
            rt_order, rt_digest = plan_order_and_digest(task.config)
            dlg_order, dlg_digest = rdialog.current_order_and_digest(task.config)
            self.assertEqual((rt_order, rt_digest), (dlg_order, dlg_digest))

            rec = create_recorder_for_task(task, task.config)
            self.assertTrue(rec.try_begin())
            try:
                journal = rdialog.journal_for(rec.store.path)
                gw = ActionGateway(task, journal)
                # 模拟执行：城市地产核验完成；邮件部分完成（后模拟 F10 中断）；漫游未开始
                def mail_f10(*_):
                    hard_stop('按下 F10，停止本次前台操作')
                    return ModuleResult('mail', ModuleStatus.PARTIAL, '邮件', EvidenceLevel.LIVE_PARTIAL,
                                        actions=1, verified_actions=1, returned_home=True, note='仅领部分后按 F10')

                modules = [
                    _ScriptModule('estate', '城市地产', '城市地产', 10, lambda *_: _ok_result('estate', '城市地产')),
                    _ScriptModule('mail', '邮件', '邮件', 30, mail_f10),
                    _ScriptModule('roam', '城中漫游/足迹', '城中漫游/足迹', 40, lambda *_: _ok_result('roam', '城中漫游/足迹')),
                ]
                report = DailyOrchestrator(
                    task, modules, gw, config={**task.config, '自动执行授权': True},
                    lease_manager=WindowLeaseManager(),
                ).run()
                self.assertTrue(rec.on_progress(report, activated=True))
            finally:
                rec.close()

            # 模拟重启：使用全新 CheckpointStore 重新读取断点文件，并送入 #418 inspect_resume 与 Overview
            restarted_store = CheckpointStore(self.tmp / 'daily-resume.json')
            reloaded = restarted_store.load()
            self.assertIsNotNone(reloaded)
            self.assertEqual(reloaded.config_digest, dlg_digest)
            self.assertEqual(reloaded.stop_reason, 'f10')
            self.assertEqual({i.module_id: i.state for i in reloaded.items}, {
                'estate': 'done',
                'mail': 'partial',
                'roam': 'not_started',
            })

            model = rdialog.inspect_resume(
                restarted_store,
                current_order=dlg_order,
                current_config_digest=dlg_digest,
                journal=rdialog.journal_for(restarted_store.path),
            )
            self.assertTrue(model.has_checkpoint)
            self.assertFalse(model.can_resume)             # 缺周期/账号可靠依据，保持只读不可续跑
            self.assertFalse(model.can_execute_spending)   # 缺预算依据，禁止消费
            self.assertFalse(model.auto_start)
            self.assertEqual(model.done_titles, ('城市地产',))
            self.assertEqual(model.recheck_titles, ('邮件',))
            self.assertEqual(model.runnable_titles, ('城中漫游/足迹',))

            view = Overview()
            self.addCleanup(view.deleteLater)
            view.pending_journal = rdialog.journal_for(restarted_store.path)
            view.resume_store = restarted_store
            view.show_observation(report.to_observation())
            self.app.processEvents()
            rendered = view.toPlainText()
            self.assertIn('断点恢复预览（只读 · 不自动开跑）', rendered)
            self.assertIn('已完成（跳过不重做）：城市地产', rendered)
            self.assertIn('需先核清状态：邮件', rendered)
            self.assertIn('城中漫游/足迹', rendered)
            self.assertIn('不会自动开跑', rendered)

    def test_claim_again_updates_checkpoint_for_verified_partial_and_pending_outcomes(self):
        """追加任务后执行 claim_again 二次补领：新领成、部分失败与待核均准确反映到断点。"""
        from ok.util.config import Config
        from src.tasks import DailyUnifiedTask as mod

        with patch.object(Config, 'config_folder', str(self.tmp)):
            executor = MagicMock(exit_event=MagicMock(is_set=lambda: False), exit_after_task=False)
            task = mod.DailyUnifiedTask(executor=executor, app=None)
            task.load_config()
            task.config['保存执行报告'] = False
            task.config['城市地产'] = False
            task.config['邮件'] = True
            task.config['城中漫游/足迹'] = True
            task.config['侦探行令'] = True

            rec = create_recorder_for_task(task, task.config)
            self.assertTrue(rec.try_begin())
            self.addCleanup(rec.close)

            rep = DailyReport.create().finish('completed')
            rep.modules += [
                _ok_result('mail', '邮件'),
                _ok_result('roam', '城中漫游/足迹'),
                ModuleResult('detective', ModuleStatus.SKIPPED_NO_WORK, '侦探行令', EvidenceLevel.LIVE_VERIFIED,
                             returned_home=True, note='首轮无可领'),
            ]
            self.assertTrue(rec.on_progress(rep, activated=True))

            # 模拟 claim_again：漫游二次补领失败降为 PARTIAL，侦探行令二次新领核验完成
            again = DailyReport.create().finish('partial')
            again.modules += [
                ModuleResult('roam', ModuleStatus.FAILED, '城中漫游/足迹', EvidenceLevel.LIVE_PARTIAL,
                             returned_home=True, note='二次补领未认出画面'),
                _ok_result('detective', '侦探行令'),
            ]
            again.returned_home = True
            again.verified_count = 1

            fake_mods = [
                _ScriptModule('roam', '城中漫游/足迹', '城中漫游/足迹', 40, lambda *_: _ok_result('roam', '城中漫游/足迹')),
                _ScriptModule('detective', '侦探行令', '侦探行令', 50, lambda *_: _ok_result('detective', '侦探行令')),
            ]
            with patch.object(task, 'build_modules', return_value=fake_mods), \
                 patch.object(mod, 'DailyOrchestrator', return_value=SimpleNamespace(run=lambda: again)), \
                 patch.object(mod, 'ActionJournal', lambda: ActionJournal(self.tmp / 'daily-pending.json', self.tmp / 'estate-pending.txt')):
                task.claim_again(task.config, rep)
            self.assertTrue(rec.save(rep))

            cp = CheckpointStore(self.tmp / 'daily-resume.json').load()
            self.assertEqual(cp.stop_reason, 'partial')
            self.assertEqual({i.module_id: i.state for i in cp.items}, {
                'mail': 'done',
                'roam': 'partial',
                'detective': 'done',
            })


if __name__ == '__main__':
    unittest.main()
