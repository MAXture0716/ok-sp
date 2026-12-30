"""#191 合成两区路线、临时存档，使用 #189 的假画面和假键盘。"""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules.exploration import chest_progress as cp
from src.daily_flow.modules.exploration.chest_open import Outcome, RECEIVED, SHOWN
from src.daily_flow.modules.exploration.chest_progress import ChestProgress, ProgressError, Status
from src.daily_flow.modules.exploration.route import MapResourceRef, Route, RoutePoint, RouteSegment, RouteStop
from tests import test_chest_open as scenes


def route(area, *targets):
    points = tuple(RoutePoint(5 * i, 5) for i in range(len(targets)))
    stops = tuple(RouteStop(target, '合成', 'chest_interact', point.u, point.v, 's', i)
                  for i, (point, target) in enumerate(zip(points, targets)))
    return Route(area, MapResourceRef('world', region_id=area), points[0],
                 (RouteSegment('s', points),), stops, route_id=area)


WEST = route('west', 'box-2', 'mechanism')
EAST = route('east', 'box-3')
ORDINARY = {'box-2', 'box-3'}


def load(root, routes=(WEST, EAST), **options):
    args = dict(profile='slot-A', map_digest='a' * 64, ordinary=ORDINARY)
    return ChestProgress(routes, journal=root, **{**args, **options})


def visit(progress, route=WEST, **callbacks):
    args = dict(locate=lambda: route.resource, walk=lambda r, stop: stop,
                check=lambda: None, open_once=Mock(side_effect=AssertionError('不应交互')))
    return progress.visit(route.route_id, route.stops[0].stop_id, **{**args, **callbacks})


class GatewayTests(scenes.Scene):
    def test_confirmed_only_after_open_once_and_not_again_on_reload(self):
        progress = load(self.root)

        def open_once(**kw):
            recovered = load(self.root)
            self.assertTrue(recovered.filters()['pending_review'])
            self.assertEqual(recovered.report()[Status.PENDING], ['box-2'])
            return self.play([scenes.READY], [scenes.after(reward=RECEIVED)], **kw)

        self.assertEqual(visit(progress, open_once=open_once), Status.CONFIRMED)
        self.assertEqual(progress.confirmed_this_run, {'box-2'})
        self.assertEqual(self.record_at_send['action_id'], 'open-box-2')
        self.assert_released()
        resumed = load(self.root, routes=(EAST, WEST))
        self.assertFalse(resumed.confirmed_this_run)
        self.assertEqual(resumed.report('west')[Status.CONFIRMED], ['box-2'])
        self.assertEqual(resumed.report('east')[Status.UNTRIED], ['box-3'])
        self.assertEqual(resumed.filters(), dict(blocked=set(), pending_review=False,
                                                excluded={('west', 'mechanism'), ('west', 'box-2')}))
        with self.assertRaises(ProgressError):
            visit(resumed, open_once=open_once)
        self.assertEqual(visit(resumed, EAST, open_once=lambda **kw: self.play(
            [scenes.READY], [scenes.after(reward=RECEIVED)], **kw)), Status.CONFIRMED)
        self.assertEqual(resumed.confirmed_this_run, {'box-3'})
        self.assertEqual(set(resumed.report()[Status.CONFIRMED]), ORDINARY)
        self.assertEqual(self.presses, ['f', 'f'])

    def test_native_pending_blocks_every_region_and_is_never_cleared(self):
        progress = load(self.root)
        self.assertEqual(visit(progress, open_once=lambda **kw: self.play(
            [scenes.READY], [scenes.after()], **kw)), Status.PENDING)
        self.assert_released()
        original = self.journal.path.read_bytes()
        for profile in ('slot-A', 'slot-B'):
            resumed = load(self.root, profile=profile)
            self.assertTrue(resumed.filters()['pending_review'])
            with self.assertRaises(PendingOperationError):
                visit(resumed, EAST)
            with self.assertRaises(PendingOperationError):
                resumed.skip_after_review('box-2', reviewed=True)
        self.assertEqual(self.journal.path.read_bytes(), original)

    def test_previously_open_and_restricted_are_not_new_receipts(self):
        progress = load(self.root)
        for r, state, expected in ((WEST, scenes.O, Status.ALREADY_OPEN), (EAST, scenes.R, Status.SKIPPED)):
            self.assertEqual(visit(progress, r, open_once=lambda **kw: self.play(
                [scenes.view(scenes.U, state, scenes.U)], **kw)), expected)
        self.assertFalse(self.presses or progress.confirmed_this_run)
        self.assertEqual(load(self.root).report()[Status.ALREADY_OPEN], ['box-2'])
        self.assertEqual(load(self.root).report()[Status.SKIPPED], ['box-3'])

    def test_crash_between_journal_confirmation_and_progress_replace(self):
        def interrupted(**kw):
            result = self.play([scenes.READY], [scenes.after(reward=RECEIVED)], **kw)
            self.assertFalse(self.journal.has_pending())
            writer.side_effect = OSError('disk full')
            return result

        progress = load(self.root)
        with patch.object(cp, 'atomic_write_bytes', wraps=cp.atomic_write_bytes) as writer:
            with self.assertRaises(OSError):
                visit(progress, open_once=interrupted)
        self.assert_released()
        self.assertFalse(progress.confirmed_this_run)
        resumed = load(self.root)
        with self.assertRaises(PendingOperationError):
            visit(resumed, EAST)
        for target, reviewed in [('box-3', True), ('box-2', False)]:
            with self.assertRaises(ProgressError):
                resumed.skip_after_review(target, reviewed=reviewed)
        resumed.skip_after_review('box-2', reviewed=True)
        self.assertFalse(resumed.filters()['pending_review'])
        self.assertEqual(load(self.root).report()[Status.SKIPPED], ['box-2'])
        with self.assertRaises(ProgressError):
            visit(resumed)


class ProgressTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.root = ActionJournal(self.folder / 'daily-pending.json', self.folder / 'legacy.txt')

    def test_unverified_never_enters_walk_or_open(self):
        progress = load(self.root)
        self.assertEqual(progress.report()[Status.UNSUPPORTED], ['mechanism'])
        check = Mock()
        for rid, target in [('west', 'mechanism'), ('west', 'box-3'), ('west', 'unknown')]:
            with self.assertRaises(ProgressError):
                progress.visit(rid, target, check=check, locate=self.fail, walk=self.fail, open_once=self.fail)
        self.assertFalse(list(self.folder.iterdir()))

    def test_preflight_post_arrival_and_resume_check_location_again(self):
        progress = load(self.root)
        with self.assertRaises(ProgressError):
            visit(progress, locate=lambda: None, walk=self.fail)
        self.assertEqual(progress.report('west')[Status.UNTRIED], ['box-2'])
        with self.assertRaises(ProgressError):
            visit(progress, locate=Mock(side_effect=[WEST.resource, EAST.resource]))
        self.assertEqual(progress.report()[Status.MISSED], ['box-2'])
        with self.assertRaises(ProgressError):
            visit(load(self.root), locate=lambda: EAST.resource, walk=self.fail)
        with self.assertRaises(ProgressError):
            visit(load(self.root), walk=lambda *_: EAST.stops[0])
        self.assertFalse(load(self.root).filters()['pending_review'])

    def test_interrupted_walk_budget_persists_and_blocks_only_this_stop(self):
        with self.assertRaises(scenes.Stopped):
            visit(load(self.root), walk=Mock(side_effect=scenes.Stopped))
        self.assertEqual(visit(load(self.root), walk=lambda *_: None), Status.MISSED)
        progress = load(self.root)
        self.assertIn(('west', 'box-2'), progress.filters()['excluded'])
        self.assertEqual(progress.report()[Status.MISSED], ['box-2'])
        self.assertFalse(progress.filters()['blocked'])
        with self.assertRaises(ProgressError):
            visit(progress, walk=self.fail)
        self.assertEqual(visit(progress, EAST, walk=lambda *_: Status.BLOCKED), Status.BLOCKED)
        self.assertEqual(load(self.root).filters()['blocked'], {('east', 's')})
        self.assertEqual(load(self.root).report()[Status.BLOCKED], ['box-3'])

    def test_timeout_on_arrival_cannot_begin_interaction(self):
        stopped = False

        def walk(r, stop):
            nonlocal stopped
            stopped = True
            return stop

        def check():
            if stopped:
                raise TimeoutError

        locate = Mock(return_value=WEST.resource)
        with self.assertRaises(TimeoutError):
            visit(load(self.root), locate=locate, walk=walk, check=check)
        locate.assert_called_once()
        resumed = load(self.root)
        self.assertFalse(resumed.filters()['pending_review'])
        self.assertEqual(resumed.report()[Status.MISSED], ['box-2'])

    def test_pending_write_failure_prevents_call_and_keeps_previous_snapshot(self):
        with patch.object(cp, 'atomic_write_bytes', wraps=cp.atomic_write_bytes) as writer:
            def arrive(r, stop):
                writer.side_effect = OSError('disk full')
                return stop

            with self.assertRaises(OSError):
                visit(load(self.root), walk=arrive)
        self.assertEqual(load(self.root).report()[Status.MISSED], ['box-2'])

    def test_modified_file_during_walk_is_not_overwritten(self):
        def arrive(r, stop):
            path, = self.folder.glob('chest-progress-*.json')
            path.write_bytes(b'changed')
            return stop

        with self.assertRaises(ProgressError):
            visit(load(self.root), walk=arrive)
        path, = self.folder.glob('chest-progress-*.json')
        self.assertEqual(path.read_bytes(), b'changed')

    def test_missed_arrival_detects_new_progress_immediately(self):
        def miss(r, stop):
            visit(load(self.root), EAST, walk=lambda *_: None)
            return None

        with self.assertRaisesRegex(ProgressError, '重新载入'):
            visit(load(self.root), walk=miss)
        self.assertEqual(set(load(self.root).report()[Status.MISSED]), ORDINARY)

    def other_process(self, mode):
        code = """
import os
from pathlib import Path
import sys
from tests.test_chest_progress import ActionJournal, EAST, ProgressError, load, visit

folder = Path(sys.argv[1])
progress = load(ActionJournal(folder / 'daily-pending.json', folder / 'legacy.txt'))
if sys.argv[2] == 'crash':
    Path.replace = lambda *args: os._exit(21)
try:
    visit(progress, EAST, walk=lambda *_: None)
except ProgressError as error:
    print(error)
"""
        return subprocess.run([sys.executable, '-S', '-B', '-X', 'utf8', '-c', code, str(self.folder), mode],
                              cwd=Path(__file__).resolve().parents[1], timeout=15, capture_output=True, encoding='utf8')

    def test_competing_writer_after_final_check_cannot_replace_snapshot(self):
        visit(load(self.root), EAST, walk=lambda *_: None)
        path, = self.folder.glob('chest-progress-*.json')
        initial = path.read_bytes()
        replace_file = Path.replace
        attempted = []

        def contend(tmp, destination):
            # atomic_write_bytes 已完成 before_replace 校验，临时文件即将替换正式文件。
            if destination == path and not attempted:
                attempted.append(tmp)
                with self.assertRaisesRegex(ProgressError, '写锁'):
                    visit(load(self.root), EAST, walk=self.fail)
                visit(load(self.root, profile='slot-B'), EAST, walk=lambda *_: None)
                peer = self.other_process('write')
                self.assertEqual(peer.returncode, 0, peer.stderr)
                self.assertIn('写锁', peer.stdout)
                self.assertEqual(path.read_bytes(), initial)
            return replace_file(tmp, destination)

        with patch.object(Path, 'replace', contend):
            visit(load(self.root), walk=lambda *_: None)
        self.assertEqual(len(attempted), 1)
        self.assertEqual(set(load(self.root).report()[Status.MISSED]), ORDINARY)
        self.assertNotIn(('east', 'box-3'), load(self.root).filters()['excluded'])

    def test_writer_crash_before_replace_preserves_snapshot_and_releases_lock(self):
        visit(load(self.root), walk=lambda *_: None)
        path, = self.folder.glob('chest-progress-*.json')
        initial = path.read_bytes()
        peer = self.other_process('crash')
        self.assertEqual(peer.returncode, 21, peer.stderr)
        self.assertEqual(path.read_bytes(), initial)
        self.assertEqual(visit(load(self.root), EAST, walk=lambda *_: None), Status.MISSED)

    def test_stop_and_storage_failures_propagate_before_input(self):
        progress = load(self.root)
        with self.assertRaises(TimeoutError):
            visit(progress, check=Mock(side_effect=TimeoutError), walk=self.fail)
        with patch.object(cp, 'atomic_write_bytes', side_effect=OSError):
            with self.assertRaises(OSError):
                visit(progress, walk=self.fail)
        lock, = self.folder.iterdir()
        self.assertEqual((lock.suffix, lock.read_bytes()), ('.lock', b''))
        with self.assertRaises(scenes.Stopped):
            visit(progress, open_once=Mock(side_effect=scenes.Stopped))
        self.assertTrue(load(self.root).filters()['pending_review'])

    def test_unmatched_partial_or_uncommitted_outcomes_freeze_even_without_native_pending(self):
        good = Outcome('box-2', True, True, RECEIVED)
        for i, result in enumerate([replace(good, opened=False), replace(good, pressed=False),
                                    replace(good, reward=SHOWN), replace(good, pending=True),
                                    replace(good, target_id='box-3'), None, good]):
            def reply(*, target_id, done):
                if result is not good:  # 最后一例缺 #189 写入 done 的证据
                    done.add(target_id)
                return result

            with self.subTest(result=result):
                profile = f'slot-{i}'
                progress = load(self.root, profile=profile)
                self.assertEqual(visit(progress, open_once=reply), Status.PENDING)
                self.assertFalse(progress.confirmed_this_run)
                with self.assertRaises(PendingOperationError):
                    visit(load(self.root, profile=profile), EAST)

    def test_profiles_are_separate_and_old_instances_cannot_overwrite(self):
        stale = load(self.root)
        visit(load(self.root), walk=lambda *_: Status.BLOCKED)
        with self.assertRaises(ProgressError):
            visit(stale, walk=self.fail)
        second = load(self.root, profile='slot-B')
        self.assertEqual(second.report('west')[Status.UNTRIED], ['box-2'])
        visit(second, EAST, walk=lambda *_: None)
        self.assertEqual(load(self.root).report()[Status.BLOCKED], ['box-2'])
        self.assertEqual(load(self.root).report()[Status.UNTRIED], ['box-3'])
        self.assertEqual(len(list(self.folder.glob('chest-progress-*.json'))), 2)

    def test_bad_inputs_and_duplicate_targets(self):
        for routes, args in [((WEST, WEST), {}), ((WEST, route('east', 'box-2', 'box-3')), {}),
                             ((WEST, EAST), dict(ordinary={'other'})), ((WEST, EAST), dict(profile='../')),
                             ((WEST, EAST), dict(map_digest='unknown')),
                             ((route('west', '123456'),), dict(ordinary={'123456'}))]:
            with self.assertRaises(ValueError):
                load(self.root, routes, **args)
        self.assertFalse(list(self.folder.iterdir()))

    def test_version_changes_or_point_edits_preserve_original_and_never_fork_file(self):
        visit(load(self.root), walk=lambda *_: None)
        path, = self.folder.glob('chest-progress-*.json')
        original = path.read_bytes()
        for routes, args in [((WEST, EAST), dict(map_digest='b' * 64)),
                             ((WEST, EAST), dict(ordinary={'box-2'})),
                             ((route('west', 'box-2'), EAST), {}),
                             ((WEST, route('east', 'box-3', 'new')), {}),
                             ((WEST, replace(EAST, start=RoutePoint(.00001, 5))), {}),
                             ((WEST, replace(EAST, resource=replace(EAST.resource, coord_version='new'))), {})]:
            with self.assertRaises(ProgressError):
                load(self.root, routes, **args)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(set(self.folder.iterdir()), {path, path.with_suffix('.lock')})
        self.assertEqual(load(self.root).report()[Status.MISSED], ['box-2'])

    def test_corruption_never_resets_the_slot(self):
        visit(load(self.root), walk=lambda *_: None)
        path, = self.folder.glob('chest-progress-*.json')
        good = path.read_bytes()
        fake = json.loads(good)
        fake['rows']['box-2'][1] = True
        fake['digest'] = cp._digest([fake['scope'], fake['rows']])
        for raw in [b'', b'{}', good[:-2], good.replace(b'missed', b'confirmed'),
                    good.replace(b'{"box-2"', b'{"box-2":null,"box-2"'), cp._encode(fake)]:
            path.write_bytes(raw)
            with self.assertRaises(ProgressError):
                load(self.root)
            self.assertEqual(path.read_bytes(), raw)
