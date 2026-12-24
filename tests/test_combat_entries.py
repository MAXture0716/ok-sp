"""#145 四个入口（独立战斗、独立历练、一键日常历练、旅馆）跑同一组提示序列。合成测试，不连接客户端。

四套默认设置各用各的；调用参数只有三组，独立历练和一键日常历练经同一处调用。进入战斗前的导航不参与。
真实代码：各任务的默认设置、各入口调用 run_combat 的参数、run_combat、Player.step、Decision、AttackHold、
_controller、send_action 和 hold_keys。只替换取帧、模板命中、旅馆 OCR、时钟和最底层的系统接口。
按键派发不代表实机格挡或闪避成功。
"""
import ast
import importlib.util
from itertools import product
from pathlib import Path
from random import Random
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    import numpy as np
    from src.daily_flow.modules import combat
    from src.daily_flow.window_retry import RetryExhausted, WindowTemporarilyBlocked
    from tests.test_combat_parry_timing import DT, Sim, frames
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    combat = None

HAS_OK = combat is not None and importlib.util.find_spec('ok') is not None
ROOT = Path(__file__).resolve().parents[1]
# 入口 -> (提供设置的任务类, 实际调用 run_combat 的文件)
ENTRIES = {'独立战斗': ('CombatTask', 'src/tasks/CombatTask.py'),
           '独立历练': ('TrainingTask', 'src/daily_flow/modules/training_run.py'),
           '一键日常历练': ('DailyUnifiedTask', 'src/daily_flow/modules/training_run.py'),
           '旅馆': ('HotelTask', 'src/daily_flow/modules/hotel.py')}
DEFENCE = {'right': 'P', 'shift': 'D'}


# 各文件唯一一处 run_combat 调用的完整写法。参数有增减或改写都要先核对本文件的对照是否仍成立。
COMMON = ['native', 'lease', 'journal']
CALLS = {'src/tasks/CombatTask.py': (['self', *COMMON], {}),
         'src/daily_flow/modules/training_run.py': (['task', *COMMON], {'training': 'True'}),
         'src/daily_flow/modules/hotel.py': (['task', *COMMON], {
             'extra_objective': 'boss', 'allow_manual_skills': 'False', 'hotel': 'True'})}


def read_call(source):
    """(位置参数, 关键字参数) 的源码写法；** 展开记在 None 键下，不会被漏掉。"""
    calls = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)
             and getattr(n.func, 'attr', getattr(n.func, 'id', None)) == 'run_combat']
    assert len(calls) == 1, f'有 {len(calls)} 处 run_combat 调用'
    return [ast.unparse(a) for a in calls[0].args], {k.arg: ast.unparse(k.value) for k in calls[0].keywords}


def call_options(path):
    found = read_call((ROOT / path).read_text(encoding='utf-8'))
    assert found == CALLS[path], f'{path} 的 run_combat 调用已变化：{found}'
    # boss 是旅馆识别首领标题的对象；对照序列都显示普通目标，用不到它。
    return {k: ast.literal_eval(v) for k, v in found[1].items() if k != 'extra_objective'}


def settings(entry, **switches):
    """该入口任务类的默认设置；只改用例明确给出的开关。"""
    from tests.test_task_settings import make
    config = dict(make(ENTRIES[entry][0]).default_config)
    keys = {'attack': combat.ATTACK, 'parry': combat.OPTIONAL['parry'],
            'dodge': combat.HOTEL_DODGE if entry == '旅馆' else combat.OPTIONAL['dodge']}
    assert all(config.get(key) is True for key in keys.values()), f'{entry} 的默认开关已变化'
    config.update({keys[name]: value for name, value in switches.items()})
    return config


class Info(dict):
    """信息栏。history 另记每次写入，用来核对只提示一次。"""
    def __init__(self):
        super().__init__()
        self.history = []

    def show(self, key, value):
        self[key] = value
        self.history.append((key, value))


HUD = {'combat_clock': (930, 177), 'combat_objective': (160, 270), 'combat_e_key': (1768, 897),
       'combat_shift_key': (1823, 634)}  # 右侧 Shift 说明常驻
PARRY = {'combat_parry_icon': (960, 705), 'combat_parry_text': (960, 737)}
DODGE = {'combat_dodge_key': (960, 705), 'combat_dodge_text': (960, 735)}
SCENES = {
    'A': HUD,                                                       # 战斗，无提示
    'L': {**HUD, 'combat_lock_hint': (1820, 550)},                  # 右侧有锁敌说明
    'P': {**HUD, **PARRY}, 'D': {**HUD, **DODGE}, 'B': {**HUD, **PARRY, **DODGE},
    'K': {**HUD, 'combat_parry_icon': (960, 705)},                  # 普通右键图标，没有「化解」
    'S': {**HUD, 'combat_dodge_key': (960, 705)},                   # 中央常驻 Shift 键帽，没有「闪避」
    'N': {**PARRY, **DODGE},                                        # 非战斗页面上的同款图标
    'U': {}, 'C': {},                                               # 画面不明；战后选卡
    'W': {'combat_objective_done': (100, 270)},                     # 目标完成
}
# 倒计时已消失，其余战斗画面和目标行「击败所有敌人：…」还在。count 由 play 画出笔画并当作文字识别结果。
SCENES.update({kind: {**{k: v for k, v in HUD.items() if k != 'combat_clock'}, 'count': count}
               for kind, count in (('T', '10/10'), ('H', '9/10'), ('V', '5/5'))})
SCENES['G'] = {**HUD, 'count': '10/10'}  # 数字刚到齐，倒计时还在


def scene_score(found):
    """frame_hit 的 score：模板须整体落在搜索区内，这里按中心相差不超过 3.5 像素判断。"""
    def score(name, x, y, r, b):
        at = found.get(name, ())
        if isinstance(at, Exception):
            return 0.
        return at[2] if len(at) > 2 and abs(at[0]-(x+r)/2) <= 3.5 and abs(at[1]-(y+b)/2) <= 3.5 else 0.
    return score


def play(entry, sequence, *, config=None, ocr_cost=.02, missing=(), local=(), at=None, event=None,
         covers=(), fail_release=0):
    """返回 (sim, 结束信息或异常, 信息栏)。

    event 自 at 秒起发生：focus/f10/takeover/identity/pause/window/error。covers：[(起, 止)] 光标处被其他窗口遮挡。
    fail_release：前几次松键抛出异常。
    """
    sim = Sim()
    pending = iter(sequence)
    scene = ['A']
    shown = Info()
    window = SimpleNamespace(hwnd=7)
    config = config or settings(entry)
    happened = lambda name: event == name and sim.now >= at
    covered = lambda: any(start <= sim.now < end for start, end in covers)
    present = lambda key: key.removeprefix('sp_auto_') not in missing and (
        not key.endswith('_prompt') or key.removeprefix('sp_auto_') in local)
    features = SimpleNamespace(feature_exists=present, check_size=lambda frame: True, feature_dict={
        'sp_auto_'+name: SimpleNamespace(x=900, y=680, width=100, height=80) for name in local})
    executor = SimpleNamespace(feature_set=features, method=SimpleNamespace(hwnd_window=window),
                               check_enabled=lambda check_pause=True: None, _last_frame_time=1., paused=False)

    def check():
        if happened('focus') or happened('f10'):
            raise (WindowTemporarilyBlocked('失焦') if event == 'focus' else RuntimeError('按下 F10'))
        if happened('identity'):
            raise RuntimeError('窗口、进程或客户区发生变化')

    def clickable():
        check()
        assert not sim.down, f'{sim.down} 仍按住时又要按键'  # 与真实 clickable 相同：有键按下即拒绝
        if happened('takeover'):
            raise RuntimeError('检测到按键或鼠标按下')

    def sleep(seconds):
        executor.paused = executor.paused or happened('pause_now')
        # 循环末尾的短等待已由帧时间表示；其余是遮挡复核的等待，需要让时钟前进。
        if seconds not in (.002, .065):
            if happened('error'):
                raise RuntimeError('等待异常')
            sim.advance(sim.now + seconds)

    failures = [fail_release]

    def release(button):
        if failures[0]:
            failures[0] -= 1
            raise OSError('松键失败')
        sim.release(button)

    device = SimpleNamespace(press=sim.press, release=release)
    native = SimpleNamespace(hwnd_window=window, target=7, size=(1920, 1080), point=None, check=check,
                             clickable=clickable, _wait_keys_clear=lambda guard, **_: clickable(),
                             _key_controller=lambda key: (device, key),
                             get_mouse_button=lambda key: key)

    def next_frame():
        try:
            moment, scene[0] = next(pending)
            if sim.now - moment > 1:  # 等待复核期间的画面已经过去
                while moment < sim.now:
                    moment, scene[0] = next(pending)
            sim.advance(moment)
        except StopIteration:
            end = 'C' if entry == '旅馆' else 'W'
            if scene[0] == end:
                sim.advance(sim.now + DT)  # 旅馆每 0.4 秒才复核一次选卡，末帧之后时钟也要前进
            scene[0] = end
        if happened('error'):
            raise RuntimeError('取帧异常')
        if happened('window'):
            window.hwnd = 8
        executor.paused = happened('pause')
        executor._last_frame_time += 1
        frame = np.zeros((1080, 1920, 3), np.uint8)
        if 'combat_dodge_text' in SCENES[scene[0]] or 'combat_parry_text' in SCENES[scene[0]]:
            frame[694:716, 940:980:3] = frame[727:745, 944:976:3] = 220  # 供 OCR 前的笔画预检
        if 'count' in SCENES[scene[0]]:
            frame[258:282, 78:280:6] = 220  # 供读目标行前的笔画预检
        return frame

    def ocr(**_):
        sim.advance(sim.now + ocr_cost)
        if 'count' in SCENES[scene[0]]:
            return [SimpleNamespace(name='击败所有敌人：'+SCENES[scene[0]]['count'], x=8)]
        if 'combat_dodge_text' not in SCENES[scene[0]]:
            return ()
        return [SimpleNamespace(name='Shift', x=110, y=62, width=100, height=40, center=lambda: (160, 82)),
                SimpleNamespace(name='闪避', x=120, y=124, width=80, height=40, center=lambda: (160, 144))]

    def frame_hit(frame, _):
        found = SCENES[scene[0]]

        def hit(name, x, y, r, b, threshold=.90, scale=1.0):
            point = found.get(name) if scale == 1.0 and present('sp_auto_'+name) else None
            if isinstance(point, Exception):  # 场景可指定读取出错，如多处匹配
                raise type(point)(*point.args)  # 每次新建，避免同一实例的回溯一直引用整帧画面
            if not point or not (x <= point[0] < r and y <= point[1] < b):
                return None
            # 场景可给第三项匹配分；不给则任何门槛都算命中。
            return point[:2] if len(point) < 3 or point[2] >= threshold else None
        hit.scaled = True
        hit.score = scene_score(found)
        return hit

    system = {'win32api': SimpleNamespace(GetAsyncKeyState=lambda _: 0),
              'win32gui': SimpleNamespace(GetCursorPos=lambda: (960, 540), ScreenToClient=lambda h, p: p,
                                          WindowFromPoint=lambda p: 99 if covered() else 7),
              'pynput': SimpleNamespace(mouse=SimpleNamespace(Controller=lambda: device))}
    task = SimpleNamespace(executor=executor, config=config, sleep=sleep, next_frame=next_frame,
                           ocr=ocr, info_set=shown.show)
    hold = combat.AttackHold(timer_factory=sim.timer)
    with patch.dict('sys.modules', system), patch('time.monotonic', side_effect=lambda: sim.now), \
            patch('src.daily_flow.key_runtime.monotonic', side_effect=lambda: sim.now), \
            patch('src.daily_flow.key_runtime.sleep', side_effect=lambda s: sim.advance(sim.now+s)), \
            patch.object(combat, 'AttackHold', return_value=hold), \
            patch.object(combat, 'frame_hit', new=frame_hit), \
            patch.object(combat, '_hotel_handoff', new=lambda *_: '看到战后选卡标题' if scene[0] == 'C' else None):
        try:
            result = combat.run_combat(task, native, SimpleNamespace(assert_valid=lambda: None),
                                       SimpleNamespace(assert_clear=lambda: None),
                                       **call_options(ENTRIES[entry][1]))
        except RuntimeError as error:
            result = error
    sim.advance(sim.now + 1)  # 剩余计时器到点也不得再按下
    return sim, result, shown


def answers(sim):
    """防御键按下：[(时间, 键)]。"""
    return [(t, key) for t, kind, key in sim.events if kind == 'down' and key in DEFENCE]


def lefts(sim, kind='down'):
    return [t for t, k, key in sim.events if (k, key) == (kind, 'left')]


def measure(sim, prompts):
    """prompts：[(键, 起, 止)]，止为首个无提示帧。返回漏响应、误响应、重复次数和各段首次响应时间。"""
    left = answers(sim)
    first, repeats = [], 0
    for key, start, end in prompts:
        hits = [a for a in left if a[1] == key and start <= a[0] < end]
        left = [a for a in left if a not in hits]
        first.append(round(hits[0][0]-start, 3) if hits else None)
        repeats += max(0, len(hits)-1)
    return dict(missed=first.count(None), false=len(left), repeats=repeats, first=first)


def spans(spec):
    """按场景写法求提示段；同类提示中断不超过三帧算闪烁，仍属同一段。"""
    out = []
    for t, kind in frames(spec):
        key = {'P': 'right', 'D': 'shift'}.get(kind)
        if key and out and out[-1][0] == key and t - out[-1][2] < 4*DT-1e-6:
            out[-1][2] = round(t+DT, 3)
        elif key:
            out.append([key, t, round(t+DT, 3)])
    return [tuple(s) for s in out]


# 名称: (帧序列, OCR 单次耗时)。识别到的提示在四个入口完全相同。
SEQUENCES = {
    '持续化解': ('6A 8P 10A', .02),
    '持续闪避': ('6A 8D 10A', .02),
    '闪避（文字识别较慢）': ('6A 8D 10A', .2),
    '逐帧闪烁': ('4A P A P A P A P 10A', .02),
    '化解中断三帧': ('4A 3P 3A 3P 10A', .02),
    '闪避中断三帧': ('4A 3D 3A 3D 10A', .02),
    '先化解紧接闪避': ('4A 3P 3D 10A', .02),
    '先闪避隔两帧化解': ('4A 3D 2A 3P 10A', .02),
    '两种提示同帧': ('4A 5B 10A', .02),
    '常驻 Shift、右键图标、非战斗页': ('4A 6S 6K 4A 6N 10A', .02),
}


def table():
    """改动前后对比用：把本文件放到另一版源码上运行，即得同一组序列的统计。"""
    rows = []
    for name, (spec, cost) in SEQUENCES.items():
        for entry in ENTRIES:
            sim, _, _ = play(entry, frames(spec), ocr_cost=cost)
            rows.append(dict(sequence=name, entry=entry, **measure(sim, spans(spec))))
    return rows


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class FightEndTests(unittest.TestCase):
    """打完后倒计时先消失，目标行还写着「10/10」约 2 秒：连续两帧读到就结束，不等满 12 秒。"""
    def ended(self, entry, spec):
        """(结束信息, 结束时刻)。序列放完仍没结束时，由末尾的目标完成画面结束。"""
        sim, result, _ = play(entry, frames(spec))
        self.assertNotIsInstance(result, Exception, (entry, spec, result))
        self.assertEqual(sim.down, set(), entry)
        return result, sim.now-1

    def test_full_count_without_countdown_ends_within_a_moment(self):
        for entry in ('独立战斗', '独立历练', '一键日常历练'):
            with self.subTest(entry=entry):
                result, at = self.ended(entry, '6A 60T')
                self.assertEqual(result, '已识别目标完成，已停止单场任务')
                self.assertLess(at, 6*DT + .2)

    def test_anything_less_than_two_equal_looks_keeps_waiting(self):
        for spec in ('6A 60H', '6A '+'T H '*30, '6A '+'T V '*30, '6A '+'T U '*30, '6A '+'T A '*30):
            for entry in ('独立战斗', '独立历练', '一键日常历练'):
                with self.subTest(entry=entry, spec=spec[:10]):
                    self.assertGreaterEqual(self.ended(entry, spec)[1], len(frames(spec))*DT - .1)

    def test_line_is_not_read_while_the_countdown_shows_nor_in_the_hotel(self):
        with patch.object(combat.fight_icon, 'full', side_effect=AssertionError('不应读目标行')):
            for entry, spec in (('独立战斗', '6A 30G'), ('独立历练', '6A 30G'), ('一键日常历练', '6A 30G'),
                                ('旅馆', '6A 30G 30T')):
                with self.subTest(entry=entry):
                    self.ended(entry, spec)


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class SameSequenceTests(unittest.TestCase):
    def each(self, spec, **options):
        """四个入口各跑一遍。返回 [(入口, sim, 信息栏)]，供用例逐个入口核对。"""
        out = []
        for entry in ENTRIES:
            sim, result, shown = play(entry, frames(spec), **options)
            self.assertNotIsInstance(result, Exception, (entry, result))
            self.assertEqual(sim.down, set(), entry)
            out.append((entry, sim, shown))
        return out

    def test_every_sequence_is_answered_once_and_alike(self):
        for name, (spec, cost) in SEQUENCES.items():
            seen = {}
            for entry, sim, _ in self.each(spec, ocr_cost=cost):
                with self.subTest(sequence=name, entry=entry):
                    result = measure(sim, spans(spec))
                    self.assertEqual({k: result[k] for k in ('missed', 'false', 'repeats')},
                                     dict(missed=0, false=0, repeats=0), sim.events)
                    # 第二次看到提示的那一帧就要派发。
                    second = 2*DT if name == '逐帧闪烁' else DT
                    self.assertTrue(all(t <= second+1e-6 for t in result['first']), result)
                    seen[entry] = sim.events
            with self.subTest(sequence=name, check='四个入口按键序列相同'):
                self.assertEqual(len({tuple(e) for e in seen.values()}), 1, seen)

    def test_switches_decide_which_keys_are_sent(self):
        spec = '4A 4P 6A 4D 8A'
        for bits in range(8):
            parry, dodge, attack = (bool(bits & n) for n in (1, 2, 4))
            for entry in ENTRIES:
                with self.subTest(entry=entry, parry=parry, dodge=dodge, attack=attack):
                    sim, _, _ = play(entry, frames(spec), 
                                     config=settings(entry, parry=parry, dodge=dodge, attack=attack))
                    self.assertEqual({key for _, _, key in sim.events},
                                     {key for key, on in (('right', parry), ('shift', dodge), ('left', attack)) if on})
                    self.assertEqual(len(answers(sim)), parry + dodge)

    def test_conflict_releases_attack_and_clears_before_answering(self):
        for entry, sim, _ in self.each('4A 3B 4P 10A'):
            with self.subTest(entry=entry):
                # 同帧两种提示：先松左键，不响应；此后只剩一种且连续两帧才响应一次。
                self.assertEqual([key for _, key in answers(sim)], ['right'])
                self.assertGreaterEqual(answers(sim)[0][0], .32)
                self.assertAlmostEqual(lefts(sim, 'up')[0], .16)

    def test_same_prompt_after_a_real_pause_is_a_new_prompt(self):
        for entry, sim, _ in self.each('4A 3P 5A 3P 5A 3D 10A'):
            with self.subTest(entry=entry):
                self.assertEqual([key for _, key in answers(sim)], ['right', 'right', 'shift'])

    def test_rearm_boundary_between_flicker_and_new_prompt(self):
        # 录像最长漏检按 65 毫秒取帧会连漏两次（相隔 0.195 秒内），仍是同一提示；相隔 0.2 秒按新提示响应。
        for gap, expected in ((.13, 1), (.18, 1), (.19, 1), (.20, 2), (.30, 2)):
            for entry in ENTRIES:
                for kind in 'PD':
                    with self.subTest(entry=entry, gap=gap, kind=kind):
                        sequence = frames('4A 3'+kind)
                        last = sequence[-1][0]
                        sequence += [(round(last+gap*n/3, 4), 'A') for n in (1, 2)]
                        sequence += frames(f'3{kind} 10A', start=round(last+gap, 4))
                        sim, _, _ = play(entry, sequence)
                        self.assertEqual(len(answers(sim)), expected, sim.events)

    def test_prompt_after_page_loss_is_not_swallowed_by_an_ended_one(self):
        # 化解已确认消失（连续两帧且恢复普攻），随后短暂丢失画面，再来的化解是新提示。
        for entry, sim, _ in self.each('4A 3P 3A 3U 3P 10A'):
            with self.subTest(entry=entry):
                self.assertEqual([key for _, key in answers(sim)], ['right', 'right'])

    def test_misses_before_page_loss_do_not_end_the_prompt_early(self):
        # 40 毫秒一帧：漏检两帧时才 0.08 秒，未确认消失就丢失画面，之后仍是同一提示。
        for kind, key in (('P', 'right'), ('D', 'shift')):
            for entry, sim, _ in self.each(f'4A 2{kind} 2A 3U 2{kind} 10A'):
                with self.subTest(entry=entry, kind=kind):
                    self.assertEqual([k for _, k in answers(sim)], [key])

    def test_page_loss_inside_one_prompt_does_not_answer_twice(self):
        for entry, sim, _ in self.each('4A 3P 4U 3P 10A'):
            with self.subTest(entry=entry):
                self.assertEqual([key for _, key in answers(sim)], ['right'])

    def test_one_misread_frame_of_the_other_kind_does_not_answer_again(self):
        for spec, key in (('4A 3P D 3P 10A', 'right'), ('4A 3D P 3D 10A', 'shift')):
            for entry, sim, _ in self.each(spec):
                with self.subTest(entry=entry, spec=spec):
                    self.assertEqual([k for _, k in answers(sim)], [key])

    def test_attack_released_before_answer_and_resumed_after_prompt(self):
        for spec, key in (('6A 6P 10A', 'right'), ('6A 6D 10A', 'shift')):
            for entry, sim, _ in self.each(spec):
                with self.subTest(entry=entry):
                    start, end = .24, .48
                    pressed = answers(sim)[0][0]
                    self.assertLessEqual(lefts(sim, 'up')[0], pressed)
                    self.assertEqual([t for t in lefts(sim) if start <= t < end], [])
                    resumed = [t for t in lefts(sim) if t >= end]
                    self.assertTrue(resumed)
                    self.assertLessEqual(resumed[0]-end, .121)

    def test_second_prompt_after_an_answered_other_prompt_is_answered(self):
        # 中间已确认并响应了另一类提示，再来的同类提示是新提示。
        for spec, keys in (('4A 5P 3D 5P 8A', ['right', 'shift', 'right']),
                           ('4A 5D 3P 5D 8A', ['shift', 'right', 'shift'])):
            for entry, sim, shown in self.each(spec):
                with self.subTest(entry=entry, spec=spec):
                    self.assertEqual([key for _, key in answers(sim)], keys)
                    first = '格挡统计' if keys[0] == 'right' else '闪避统计'
                    self.assertIn('提示 2 段', shown[first])

    def test_prompt_starting_inside_the_flicker_window_is_not_blocked_for_life(self):
        # 中断三帧后重现：持续很短按闪烁处理；一直不消失则在重现 0.4 秒后按新提示补一次，至多一次。
        for kind, key in (('P', 'right'), ('D', 'shift')):
            for again, expected in ((8, 1), (13, 2), (60, 2)):
                for entry, sim, _ in self.each(f'4A 3{kind} 3A {again}{kind} 10A'):
                    with self.subTest(entry=entry, kind=kind, again=again):
                        self.assertEqual([k for _, k in answers(sim)], [key]*expected)
                        if expected == 2:
                            self.assertAlmostEqual(answers(sim)[1][0]-.4, .4, delta=DT+1e-6)

    def test_reappearance_broken_by_page_loss_starts_waiting_again(self):
        # 重现两帧后丢失画面 0.32 秒：不能把看不到的时间算进 0.4 秒。
        for entry, sim, _ in self.each('4A 3P 3A 2P 8U 3P 10A'):
            with self.subTest(entry=entry):
                self.assertEqual([key for _, key in answers(sim)], ['right'])

    def test_due_answer_is_not_lost_on_the_first_frame_after_page_loss(self):
        # 满 0.4 秒的那一帧恰在丢失一帧画面之后：该帧只作首个样本，下一帧补响应。
        for entry, sim, _ in self.each('4A 3P 3A 9P U 10P 10A'):
            with self.subTest(entry=entry):
                self.assertEqual(answers(sim), [(.20, 'right'), (.84, 'right')])

    def test_long_prompt_with_a_short_miss_is_answered_once(self):
        for spec in ('4A 5P A 40P 10A', '4A 40P 10A', '4A 5P 2U 40P 10A'):
            for entry, sim, _ in self.each(spec):
                with self.subTest(entry=entry, spec=spec):
                    self.assertEqual([key for _, key in answers(sim)], ['right'])

    def test_alternating_frames_are_counted_as_one_segment(self):
        for spec, dodge in (('4A P D P D P D 10A', 1), ('4A B P B P B P B P 10A', 0)):
            for entry, sim, shown in self.each(spec):
                with self.subTest(entry=entry, spec=spec):
                    self.assertEqual(answers(sim), [])
                    self.assertIn('提示 1 段', shown['格挡统计'])
                    self.assertIn(f'提示 {dodge} 段', shown['闪避统计'])

    def test_prompt_statistics_count_one_segment_for_a_flickering_prompt(self):
        for entry, _, shown in self.each('4A P A P A P A P 10A'):
            with self.subTest(entry=entry):
                self.assertEqual(shown['格挡统计'], '提示 1 段，右键派发 1 次，格挡结果未核验')

    def test_slow_frames_of_one_prompt_are_answered_once(self):
        # 帧距 0.2 秒：相邻两眼都看到就在第二眼响应，全程算同一段，只响应一次。
        for kind, key, name in (('P', 'right', '格挡'), ('D', 'shift', '闪避')):
            for entry in ENTRIES:
                with self.subTest(entry=entry, kind=kind):
                    sim, _, shown = play(entry, frames('4A') + [(.2, kind), (.4, kind), (.6, kind)] + frames('6A', start=.64))
                    self.assertEqual(answers(sim), [(.4, key)])
                    self.assertIn('提示 1 段', shown[name+'统计'])

    def test_slow_sightings_that_are_not_adjacent_still_need_the_short_gap(self):
        # 中间有一眼没看到：两次看到相隔 0.24 秒，不能当作同一次确认；单独一眼更不算。
        for sequence in ([(.2, 'P'), (.32, 'A'), (.44, 'P'), (.56, 'A')], [(.2, 'P'), (.4, 'A'), (.6, 'A')]):
            for entry in ENTRIES:
                with self.subTest(entry=entry, sequence=sequence):
                    sim, _, _ = play(entry, frames('4A') + sequence + frames('6A', start=.68))
                    self.assertEqual(answers(sim), [])

    def test_second_look_reads_only_the_prompts(self):
        # 看到提示后的下一眼只核对中央提示；提示没了、变了或同时出现两种，都改读整屏。
        for after, expected in (('P', True), ('A', False), ('D', False), ('B', False)):
            with self.subTest(after=after):
                player, scene, names = combat.Player(), ['P'], []
                task = SimpleNamespace(config=dict.fromkeys(combat.OPTIONAL.values(), True))

                def hit(name, x, y, r, b, threshold=.90, scale=1.0):
                    names.append(name)
                    point = SCENES[scene[0]].get(name) if scale == 1.0 else None
                    return point[:2] if point and x <= point[0] < r and y <= point[1] < b else None
                hit.scaled = True
                frame = np.zeros((1080, 1920, 3), np.uint8)
                first = player.step(frame, task, hit, 1.)
                self.assertTrue(first['parry'])
                names.clear()
                scene[0] = after
                second = player.step(frame, task, hit, 1.05)
                self.assertEqual('combat_clock' not in names, expected)
                if expected:
                    self.assertEqual({k: second[k] for k in ('page', 'parry', 'dodge', 'layout', 'timed')},
                                     {k: first[k] for k in ('page', 'parry', 'dodge', 'layout', 'timed')})
                    names.clear()  # 只省一眼，第三眼照常读整屏
                    player.step(frame, task, hit, 1.1)
                    self.assertIn('combat_clock', names)

    def test_hotel_swords_replace_the_long_strips(self):
        # 目标行的交叉剑还在：不逐张比对完成标记和目标文字，泛红画面上读不清目标文字也照常出招。
        from src.daily_flow.modules import fight_icon
        scene = {k: v for k, v in HUD.items() if k != 'combat_objective'}
        for swords, page in ((True, 'combat'), (False, 'unknown')):
            with self.subTest(swords=swords), patch.object(fight_icon, 'visible', return_value=swords), \
                    patch.object(fight_icon, 'cleared', side_effect=AssertionError('旅馆不看击败数字')):
                names = []

                def hit(name, x, y, r, b, threshold=.90, scale=1.0):
                    names.append(name)
                    point = scene.get(name)
                    return point if point and x <= point[0] < r and y <= point[1] < b else None
                state = combat.Player(timed_only=True).step(np.zeros((1080, 1920, 3), np.uint8), SimpleNamespace(config={}), hit, 1.)
                self.assertEqual(state['page'], page)
                self.assertEqual(any('objective' in n for n in names), not swords)

    def test_hotel_clock_hidden_for_a_moment_is_the_same_fight(self):
        # 倒计时常被火光、闪光或伤害数字盖住：本场认过一次以后，交叉剑还在、数字没到齐就照常打，化解提示也照常认。
        from src.daily_flow.modules import fight_icon
        task = SimpleNamespace(config=dict.fromkeys(combat.OPTIONAL.values(), True))
        for name, begun, swords, cleared, page in (
                ('盖住一下', True, True, False, 'combat'), ('还没认过倒计时', False, True, False, 'unknown'),
                ('交叉剑也没了', True, False, False, 'unknown'), ('数字到齐了', True, True, True, 'unknown')):
            with self.subTest(name), patch.object(fight_icon, 'visible', side_effect=lambda frame: icon[0]), \
                    patch.object(fight_icon, 'cleared', return_value=cleared):
                scene, icon, player = dict(SCENES['P']), [True], combat.Player(timed_only=True)

                def hit(name, x, y, r, b, threshold=.90, scale=1.0):
                    point = scene.get(name) if scale == 1.0 else None
                    return point[:2] if point and x <= point[0] < r and y <= point[1] < b else None
                hit.scaled = True
                frame = np.zeros((1080, 1920, 3), np.uint8)
                before = player.step(frame, task, hit, 1.) if begun else None
                del scene['combat_clock']
                icon[0] = swords
                state = player.step(frame, task, hit, 1.+combat.SECOND_LOOK+.01)
                self.assertEqual(state['page'], page)
                if page == 'combat':
                    self.assertEqual(state, before)

    def test_second_look_expires(self):
        player, names = combat.Player(), []
        task = SimpleNamespace(config=dict.fromkeys(combat.OPTIONAL.values(), True))

        def hit(name, x, y, r, b, threshold=.90, scale=1.0):
            names.append(name)
            point = SCENES['P'].get(name) if scale == 1.0 else None
            return point[:2] if point and x <= point[0] < r and y <= point[1] < b else None
        hit.scaled = True
        frame = np.zeros((1080, 1920, 3), np.uint8)
        player.step(frame, task, hit, 1.)
        names.clear()
        player.step(frame, task, hit, 1.+combat.SECOND_LOOK+.01)
        self.assertIn('combat_clock', names)


@unittest.skipIf(combat is None, '需要 NumPy')
class PageLossSweepTests(unittest.TestCase):
    """提示、无提示的战斗帧、画面丢失、无提示的战斗帧、同类提示：帧距和各段长度的组合。"""
    def answered(self, kind, step, absent, lost, after):
        decision = combat.Decision()
        config = {combat.ATTACK: True, **dict.fromkeys(combat.OPTIONAL.values(), True)}
        base = dict(page='combat', timed=True, layout=0, parry=False, dodge=False,
                    ultimate_ready=False, skill_ready=False)
        seen = dict(base, **{kind: True})
        states = [base]*2 + [seen]*2 + [base]*absent + [{'page': 'unknown'}]*lost + [base]*after
        states += [seen]*2
        return [decision.next_action(s, config, i*step/1000) for i, s in enumerate(states)].count(kind)

    def test_only_confirmed_combat_frames_can_end_a_prompt(self):
        # 帧距避开恰好落在 0.10、0.195、0.50 秒边界上的取值，免受浮点误差影响。
        for kind in combat.OPTIONAL:
            for step in (16, 21, 27, 33, 41, 45, 53, 66, 81, 99):
                for absent, lost, after in product(range(9), range(13), range(4)):
                    gap = (absent+lost+after+1)*step  # 毫秒，前后两次看到提示的间隔
                    # 连续两帧确认的战斗画面看不到提示，且到该帧满 0.10 秒。画面丢失会打断连续计数。
                    before = absent if lost else absent+after
                    ended = (before >= 2 and before*step > 100
                             or after >= 2 and (absent+lost+after)*step > 100)
                    again = gap > 500 or ended and gap > 195
                    with self.subTest(kind=kind, step=step, absent=absent, lost=lost, after=after):
                        self.assertEqual(self.answered(kind, step, absent, lost, after), 2 if again else 1)


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class HotelSupplementTests(unittest.TestCase):
    """旅馆专用文字识别只作补充。"""
    def test_ocr_still_answers_when_packaged_dodge_marks_are_missing(self):
        sim, _, _ = play('旅馆', frames('4A 5D 10A'), missing=combat.DODGE_PARTS)
        self.assertEqual([key for _, key in answers(sim)], ['shift'])

    def test_local_warning_template_does_not_disable_the_packaged_marks(self):
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, _, _ = play(entry, frames('4A 5D 10A'), local=('combat_dodge_prompt',))
                self.assertEqual([key for _, key in answers(sim)], ['shift'])


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class ReleaseTests(unittest.TestCase):
    STOPS = {'focus': '失焦', 'f10': 'F10', 'pause': '暂停', 'window': '发生变化', 'identity': '发生变化', 'error': '取帧异常'}

    def test_stop_conditions_release_every_key_without_resuming(self):
        # 普攻按住时、右键按住时（0.20 秒派发，按住 0.045 秒）各中断一次。
        for spec, at in (('30A', .30), ('4A 8P 20A', .22), ('4A 8D 20A', .22)):
            for event, reason in self.STOPS.items():
                for entry in ENTRIES:
                    with self.subTest(entry=entry, spec=spec, event=event):
                        sim, result, _ = play(entry, frames(spec), at=at, event=event)
                        self.assertIsInstance(result, RuntimeError)
                        self.assertIn(reason, str(result))
                        self.assertEqual(sim.down, set())
                        self.assertEqual([e for e in sim.events if e[1] == 'down' and e[0] > at], [])
                        if spec == '30A':
                            self.assertLessEqual(lefts(sim, 'up')[-1]-at, DT)

    def test_fight_end_and_card_screen_release_and_do_not_resume(self):
        for entry in ENTRIES:
            for end in ('C', 'W'):
                if entry == '旅馆' and end == 'W':
                    continue
                with self.subTest(entry=entry, end=end):
                    sim, _, _ = play(entry, frames(f'6A 3P 4A 20{end}'))
                    self.assertEqual(sim.down, set())
                    self.assertEqual([e for e in sim.events if e[1] == 'down' and e[0] >= .52], [])

    def test_frozen_capture_needs_two_new_frames_before_attacking_again(self):
        sequence = frames('6A') + frames('6A', start=2.2)
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, _, _ = play(entry, sequence)
                resumed = [t for t in lefts(sim) if t > .3]
                self.assertEqual(resumed[:1], [round(2.2+DT, 3)])


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class CoverTests(unittest.TestCase):
    """光标处被其他窗口遮挡：立即松键，沿用 WindowRetry 每 2 秒看一次新画面、最多 3 次。"""
    LONG = 250  # 帧，10 秒

    def fight(self, entry, spec, covers, **options):
        sim, result, shown = play(entry, frames(spec), covers=covers, **options)
        self.assertEqual(sim.down, set())
        for t, kind, key in sim.events:
            if kind == 'down':
                self.assertFalse(any(a <= t < b for a, b in covers), f'遮挡期间按下 {key}：{sim.events}')
        downs, ups = ([key for _, kind, key in sim.events if kind == k] for k in ('down', 'up'))
        self.assertEqual(sorted(downs), sorted(ups), '每次按下恰好松开一次')
        return sim, result, shown

    def test_cover_durations(self):
        # 0.32 秒发现，此后约每 2 秒看一次新画面，确认两帧、按键前再查遮挡。
        for length, resumed in ((.1, 2.36), (.5, 2.36), (1, 2.36), (3, 4.40), (7, None)):
            for entry in ENTRIES:
                with self.subTest(entry=entry, length=length):
                    sim, result, shown = self.fight(entry, f'{self.LONG}A', [(.3, .3+length)])
                    self.assertAlmostEqual(lefts(sim, 'up')[0], .32)
                    if resumed is None:
                        self.assertIsInstance(result, RetryExhausted)
                        self.assertEqual(lefts(sim), [.04])
                        self.assertTrue(6.3 <= sim.now-1 <= 6.5, sim.now-1)  # play 结束前又走了 1 秒
                    else:
                        self.assertNotIsInstance(result, Exception, result)
                        self.assertAlmostEqual(lefts(sim)[1], resumed, delta=2*DT)
                        self.assertEqual(shown['窗口遮挡复核'], '已恢复，继续当前战斗')

    def test_cover_found_before_a_defence_key_also_waits(self):
        # 提示出现、普攻已松开时才遮挡：右键和 Shift 都不按，恢复后照常响应新提示。
        for kind, key in (('P', 'right'), ('D', 'shift')):
            for entry in ENTRIES:
                with self.subTest(entry=entry, kind=kind):
                    sim, result, _ = self.fight(entry, f'4A 5{kind} 70A 5{kind} 20A', [(.17, 1.2)])
                    self.assertNotIsInstance(result, Exception, result)
                    self.assertEqual([k for _, k in answers(sim)], [key])
                    self.assertGreater(answers(sim)[0][0], 3)

    def test_opening_lock_blocked_by_cover_is_sent_after_recovery(self):
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                config = dict(settings(entry), **{combat.LOCK_ONCE: True})
                sim, result, _ = self.fight(entry, '100L', [(0, 1.)], config=config)
                self.assertNotIsInstance(result, Exception, result)
                self.assertEqual([key for _, kind, key in sim.events if kind == 'down'][:2], ['middle', 'left'])

    def test_skill_blocked_by_cover_can_be_sent_later(self):
        for flag, option in combat.SkillEvidence.FLAGS.items():
            decision = combat.Decision()
            ready = dict(page='combat', timed=True, layout=0, parry=False, dodge=False,
                         ultimate_ready=False, skill_ready=False)
            ready[flag] = True
            sent = [decision.next_action(ready, {option: True}, t) for t in (0, .05)]
            decision.not_sent(flag)
            decision.interrupt()
            sent += [decision.next_action(ready, {option: True}, t) for t in (2.1, 2.15, 2.2)]
            self.assertEqual(sent, [None, flag, None, flag, None])

    def test_answered_prompt_is_not_repeated_by_a_cover(self):
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, result, _ = self.fight(entry, '4A 5P 100A', [(.5, 1.5)])
                self.assertNotIsInstance(result, Exception, result)
                self.assertEqual([k for _, k in answers(sim)], ['right'])

    def test_intermittent_cover(self):
        for entry in ENTRIES:
            with self.subTest(entry=entry, case='每次复核都碰上遮挡'):
                _, result, _ = self.fight(entry, f'{self.LONG}A', [(.3, 1.), (2., 3.), (4., 5.), (6., 7.)])
                self.assertIsInstance(result, RetryExhausted)
            with self.subTest(entry=entry, case='恢复并成功按键后重新计数'):
                covers = [(.3+3*i, 1.3+3*i) for i in range(5)]
                sim, result, _ = self.fight(entry, '450A', covers)
                self.assertNotIsInstance(result, Exception, result)
                self.assertEqual(len(lefts(sim)), 6)

    def test_stop_conditions_during_the_wait_stop_at_once(self):
        stops = {'f10': 'F10', 'takeover': '按键或鼠标', 'identity': '发生变化', 'focus': '失焦',
                 'pause_now': '暂停', 'error': '异常'}
        for event, reason in stops.items():
            for entry in ENTRIES:
                with self.subTest(entry=entry, event=event):
                    sim, result, _ = self.fight(entry, f'{self.LONG}A', [(.3, 1.3)], at=1., event=event)
                    self.assertIsInstance(result, RuntimeError)
                    self.assertIn(reason, str(result))
                    self.assertEqual(lefts(sim), [.04])
                    self.assertLessEqual(sim.now-1, 1.11)  # play 结束前又走了 1 秒

    def test_total_timeout_keeps_running_during_the_wait(self):
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                config = dict(settings(entry), **{'总超时（秒）': 10})
                sim, result, _ = self.fight(entry, '300A', [(8.5, 20)], config=config)
                self.assertIn('总超时', str(result))
                self.assertAlmostEqual(sim.now-1, 10, delta=.1)

    def test_fight_ending_while_covered_sends_nothing_more(self):
        for entry in ENTRIES:
            for until in (1.3, 20):  # 遮挡先消失，或一直都在
                with self.subTest(entry=entry, until=until):
                    end = 'C' if entry == '旅馆' else 'W'
                    sim, result, _ = self.fight(entry, f'15A {self.LONG}{end}', [(.3, until)])
                    self.assertNotIsInstance(result, Exception, result)
                    self.assertIn('选卡' if entry == '旅馆' else '完成', result)
                    self.assertEqual(lefts(sim), [.04])
                    self.assertLess(sim.now-1, 2.5)

    def test_failed_release_on_cover_is_retried_and_never_presses_again(self):
        sim, covered, calls = Sim(), [False], []

        def release(button):
            calls.append(button)
            if len(calls) == 1:
                raise OSError('松键失败')
            sim.release(button)

        def controller(button):
            return SimpleNamespace(press=sim.press, release=release), button
        controller.cursor_covered = lambda: covered[0]
        hold = combat.AttackHold(timer_factory=sim.timer)
        with patch('time.monotonic', side_effect=lambda: sim.now), \
                patch.object(combat, '_controller', return_value=controller):
            self.assertTrue(hold.start(None, lambda: None))
            covered[0] = True
            with self.assertRaises(WindowTemporarilyBlocked):
                hold.start(None, lambda: None)
            with self.assertRaisesRegex(RuntimeError, '释放失败'):
                hold.stop()  # 重试松键，仍报告异常：run_combat 随即停止，不进入复核
        sim.advance(1)
        self.assertEqual(sim.down, set())
        self.assertEqual([kind for _, kind, _ in sim.events], ['down', 'up'])

    def test_freeze_right_after_the_wait_is_not_taken_for_slow_capture(self):
        # 主动等待 2 秒后只有一帧，随即断帧 3 秒：断帧后仍要两帧确认。
        sequence = frames('9A') + [(2.33, 'A')] + frames('10A', start=5.33)
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, result, _ = play(entry, sequence, covers=[(.3, 1.3)])
                self.assertNotIsInstance(result, Exception, result)
                self.assertEqual(lefts(sim), [.04, 5.37])
                self.assertEqual(sim.down, set())

    def test_wait_is_not_counted_in_the_slow_capture_note(self):
        # 等待之后只有两次 0.2 秒间隔，不足三次，不提示取帧过慢。
        sequence = frames('9A') + [(2.33, 'A'), (2.53, 'A'), (2.73, 'A')] + frames('10A', start=2.77)
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                _, _, shown = play(entry, sequence, covers=[(.3, 1.3)])
                self.assertNotIn('取帧过慢', shown)
                self.assertIn('间隔超限 0 次', shown['旅馆战斗帧统计' if entry == '旅馆' else '战斗帧统计'])

    def test_failed_release_on_cover_stops_instead_of_waiting(self):
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, result, _ = self.fight(entry, '100A', [(.3, 1.3)], fail_release=1)
                self.assertIn('释放失败', str(result))
                self.assertLess(sim.now-1, .4)
                self.assertEqual(lefts(sim), [.04])

    def test_wait_does_not_count_as_a_lost_fight_or_a_slow_capture(self):
        # 约 4.4 秒复核结束，画面读不出直到 8.6 秒：不能把等待算进独立战斗 6 秒的丢失上限。
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, result, shown = self.fight(entry, '105A 110U 20A', [(.3, 3.)])
                self.assertNotIn('消失', str(result))
                self.assertGreater(lefts(sim)[-1], 8.5)
                self.assertNotIn('取帧过慢', shown)
                self.assertIn('间隔超限 0 次', shown['旅馆战斗帧统计' if entry == '旅馆' else '战斗帧统计'])


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class SlowCaptureTests(unittest.TestCase):
    """持续偏慢的取帧与一次性断帧不同：两帧连续新画面即可普攻。旅馆保留原有的 0.25 秒上限。"""
    def steady(self, entry, period, count=12):
        return play(entry, [(round(i*period, 3), 'A') for i in range(count)])

    def test_steady_slow_capture_still_attacks(self):
        for period in (.3, .45, .52, .6, 1.):
            for entry in ENTRIES:
                with self.subTest(entry=entry, period=period):
                    sim, _, _ = self.steady(entry, period)
                    self.assertEqual(len(lefts(sim)), 0 if entry == '旅馆' else 11 if period < .5 else 10)
                    self.assertEqual(sim.down, set())

    def test_freeze_during_slow_capture_is_reconfirmed(self):
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, _, _ = play(entry, [(t, 'A') for t in (0, .52, 1.04, 4., 4.04, 4.08)])
                self.assertEqual(lefts(sim), [4.04] if entry == '旅馆' else [1.04, 4.04])

    def test_only_comparable_intervals_are_steady(self):
        # 前两次相隔 0.6 秒。第三次不超过它的 1.5 倍才算同样偏慢。
        for last, attacks in ((.6, True), (.85, True), (.95, False), (1.8, False)):
            for entry in ENTRIES:
                if entry == '旅馆':
                    continue
                with self.subTest(entry=entry, last=last):
                    sim, _, _ = play(entry, [(t, 'A') for t in (0, .6, 1.2, 1.2+last)])
                    self.assertEqual(len(lefts(sim)), 1+attacks)

    def test_capture_that_becomes_slow_attacks_again(self):
        # 原本每 0.04 秒一帧，之后一直每 0.6 秒一帧：只有变慢的第一帧要重新确认。
        sequence = frames('6A') + [(round(.8+.6*n, 3), 'A') for n in range(6)]
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, _, _ = play(entry, sequence)
                self.assertEqual(len(lefts(sim)), 1 if entry == '旅馆' else 6)

    def test_jittery_slow_capture_still_attacks(self):
        for period in (.45, .52, .6, .8, 1.):
            for seed in range(5):
                random, sequence = Random(seed), [(0., 'A')]
                for _ in range(20):
                    sequence.append((round(sequence[-1][0] + period*random.uniform(.8, 1.2), 3), 'A'))
                for entry in ENTRIES:
                    if entry == '旅馆':
                        continue
                    with self.subTest(entry=entry, period=period, seed=seed):
                        self.assertGreaterEqual(len(lefts(play(entry, sequence)[0])), 18)

    def test_slow_capture_is_reported_once_with_the_gap_count(self):
        for entry in ENTRIES:
            for period in (.05, .52):
                with self.subTest(entry=entry, period=period):
                    _, _, shown = self.steady(entry, period)
                    notes = [value for key, value in shown.history if key == '取帧过慢']
                    self.assertEqual(len(notes), int(period > .5))
                    if notes:
                        self.assertIn('0.52', notes[0])
                        self.assertIn('不出招' if entry == '旅馆' else '普攻', notes[0])
                    stats = shown['旅馆战斗帧统计' if entry == '旅馆' else '战斗帧统计']
                    self.assertIn(f'间隔超限 {11 if period > .5 else 0} 次', stats)

    def test_each_isolated_freeze_is_reconfirmed_without_a_note(self):
        # 三次断帧之间取帧正常：每次都要两帧确认，不算持续偏慢，也不提示。
        starts = (0., 1.2, 2.4, 3.6)
        sequence = [item for start in starts for item in frames('6A', start=start)]
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                sim, _, shown = play(entry, sequence)
                self.assertEqual(lefts(sim), [round(start+DT, 3) for start in starts])
                self.assertNotIn('取帧过慢', shown)


class CallReadingTests(unittest.TestCase):
    @unittest.skipIf(combat is None, '需要 NumPy')
    def test_every_entry_call_is_exactly_as_expected(self):
        for path in CALLS:
            with self.subTest(path=path):
                call_options(path)

    @unittest.skipIf(combat is None, '需要 NumPy')
    def test_non_literal_and_expanded_arguments_are_not_dropped(self):
        self.assertEqual(read_call('run_combat(task, hotel=flag, **extra)'),
                         (['task'], {'hotel': 'flag', None: 'extra'}))


if __name__ == '__main__':
    unittest.main()
