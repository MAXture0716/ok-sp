import itertools
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.modules import hotel
from src.daily_flow.modules.hotel_door import parse_progress
from src.daily_flow.modules.hotel_progress import HotelProgress
from src.daily_flow.modules.hotel_walk import PASSED, Door, Look
from src.daily_flow.modules.marker_walk import ARRIVED, Intent, stop

PROMPTED = 'door', 'lost', 'seen', 'chest'   # 读得到选门提示的画面
NO_DOOR = '换了几个地方环视，都没看到门标，已停下'


def scene(kind, progress=None, tier=None):
    return (kind, progress, tier)


class HotelFlowTests(unittest.TestCase):
    near = {}      # 走向哪样东西时，哪些画面算到了旁边
    offers = {}    # 哪些画面中间有交互提示，写着什么

    def visit(self, task, look, click, say, *, clock):
        say('看过货架')
        return ['玻璃人偶'], '剩下的买不起或不需要'

    def setUp(self):
        self.enterContext(patch.object(hotel.fight_icon, 'visible', return_value=False))

    def simulate(self, scenes, *, count=5, lose_on_move=False, config=None, enable_step_turn=False, battle_result="返回观察", courtesy_slot=2, screenshot=None,
                 evidence=lambda f, *a: f[1:], on_battle=lambda *a, **kw: None):
        """动作里的 'w' 表示走了一趟门。走门和认门都是替身，真的那两份各有自己的测试。"""
        frames = iter(frame for stage in scenes for frame in [stage] * count)
        now = [0]
        actions = []
        self.taken, self.walked = [], []     # 每次取帧的时间；每趟走门结束的时间
        window = SimpleNamespace(hwnd=17)

        def next_frame():
            self.taken.append(now[0])
            return next(frames, scene('unknown'))
        task = SimpleNamespace(
            config=config or {}, executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=next_frame,
            sleep=lambda n: now.__setitem__(0, now[0]+n),
            check_exit_policy=lambda: None, info_set=Mock(),
        )
        self.info = task.info_set
        if screenshot is not None:
            task.screenshot = screenshot
        def check():
            if lose_on_move and now[0] > .8:
                raise RuntimeError('lost focus')

        def record(target, guard):
            guard()
            actions.append(target)

        def keys(keys, seconds, check, release_when=None):
            if keys == ('w',):
                self.assertTrue(callable(release_when))
                self.assertLessEqual(seconds, 6.)
                task.sleep(seconds)
            record(keys[0], check)

        def eyes(capture, task, kind=None, ahead=None):
            room = None
            if kind:                                  # 房间里的东西：画面名就是它时算走到了，有 F 提示
                def thing(door=None):
                    nonlocal room
                    frame = capture()
                    room = room or frame[1]
                    return Look(now[0], len(self.taken), here=bool(room) and frame[1] == room, full=True,
                                prompt=frame[0] in self.near.get(kind, ()))
                return thing

            def see(door=None):
                nonlocal room
                frame = capture()
                room = room or frame[1]
                found = self.direction(frame)
                return Look(now[0], len(self.taken), here=frame[0] in PROMPTED+('supply', 'blind') and frame[1] == room,
                            doors=(Door(found[0][2:], 950, 230),) if found else (), full=door is None)
            return see

        def walk(native, see, guard, note):
            record('w', guard)
            door, missed = None, 0
            while (look := see(door)).here and missed < 3:
                missed = 0 if look.doors else missed+1
                door = look.doors[0] if look.doors else door
                note('走向门' if look.doors else '环视找门')
                task.sleep(.5)
                guard()
            self.walked.append(now[0])
            return stop(NO_DOOR) if look.here else Intent(PASSED, '已离开这间房')

        def walk_to(native, see, guard, kind, note, seconds):
            record(('to', kind), guard)
            for _ in range(6):
                look = see()
                if look.prompt:
                    return Intent(ARRIVED, '出现 F 提示')
                if not look.here:
                    break
                task.sleep(.5)
            return stop('走了 25 秒还没有出现 F 提示，已停下')

        native = SimpleNamespace(size=(1920,1080), hwnd_window=window, target=17, check=check,
                                 send_reward_esc=lambda check: record('esc',check),
                                 click_client=lambda label,point,check:record(label,check),
                                 activity_keys=keys, view_turn=lambda units, check: record(('turn', units), check),
                                 run=lambda keys, seconds, check, release_when: record(keys, check))
        if enable_step_turn:
            native.hotel_turn_step = lambda step, check: record(('step', step), check) or 'turned'
        journal = SimpleNamespace(assert_clear=lambda: None)
        lease = SimpleNamespace(assert_valid=lambda: None)
        entries = {'home':('打开主菜单','esc'), 'menu':('打开待办事项',(559,481)),
                   'todo_tab':('切换希尔伯特旅馆页签',(952,239)),
                   'todo_card':('点击希尔伯特旅馆卡片',(574,526)),
                   'wagon':('进入希尔伯特旅馆','f'),
                   'lobby':('选择辉煌岁月层级',(1235,981)), 'tier':('选择难度I',(116,959)),
                   'hard':('登记入住难度III',(1518,988)), 'register':('登记入住难度I',(1518,988))}
        cards = {'c':('选择催化剂',(960,512)), 'cc':('确认催化剂',(1638,989)),
                  'l':('选择礼宾卡',hotel.hotel_cards.CARD_CENTERS[courtesy_slot-1]), 'lc':('确认礼宾卡',(1638,989))}
        cards.update(l2=cards['l'], lc2=cards['lc'], c2=cards['c'], cc2=cards['cc'])
        battle = Mock(side_effect=lambda *a, **kw: actions.append('combat') or on_battle() or battle_result)
        patches = [
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda frame,*a,**kw:frame)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel, 'DoorEyes', autospec=True, side_effect=eyes),
            patch.object(hotel, 'walk_through', autospec=True, side_effect=walk),
            patch.object(hotel, 'walk_to', autospec=True, side_effect=walk_to),
            patch.object(hotel.hotel_special, 'offers', side_effect=lambda f, *a: self.offers.get(f[0], '')),
            patch.object(hotel.hotel_special, 'healed', side_effect=lambda f, *a: f[0] == 'healed'),
            patch.object(hotel.hotel_shop, 'is_open', side_effect=lambda f, *a: f[0] == 'shop'),
            patch.object(hotel.hotel_shop, 'visit', side_effect=self.visit),
            patch.object(hotel.battle_mode, 'available', return_value=True),
            patch.object(hotel.battle_mode, 'ensure_simple'),
            patch.object(hotel.battle_mode, 'classify', return_value=('in_combat',None)),
            patch.object(hotel.hotel_entry, 'entry_action', side_effect=lambda f,*a: entries.get(f[0])),
            patch.object(hotel.hotel_entry, 'room_start', side_effect=lambda f,*a: f[0]=='start'),
            patch.object(hotel.hotel_entry, 'outside_run', side_effect=lambda f,*a: f[0] in ('home','lobby','tier','register')),
            patch.object(hotel.hotel_cards, 'cards_action', side_effect=lambda f,*a,**kw: cards.get(f[0])),
            patch.object(hotel.hotel_cards, 'group_names', side_effect=lambda f,t,k:
                         (('火欧珀','猛火油','日出红') if f[0].endswith('2') else ('千层山','猫眼晶','斜长晶'))
                         if k == '催化剂' else (('弹奏竖琴','开幕鸣铳','鸢盾与骑枪') if f[0].endswith('2')
                                             else ('火海流淌','火中锻剑','盾上家徽'))),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=evidence),
            patch.object(hotel.hotel_door, 'room_prompt', side_effect=lambda f,*a,**kw:
                         f[0] in PROMPTED and bool(f[1]) and f[1][0] < f[1][1]),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f,*a:
                         hotel.hotel_special.SHOP_PAGE if f[0]=='shop' else
                         '非免费，停止' if f[0]=='paid' else
                         hotel.hotel_special.MODALS['住宿激励'] if f[0]=='popup' else
                         hotel.hotel_special.SOUVENIR_STOP if f[0].startswith('souvenir') else None),
            patch.object(hotel.hotel_special, 'free_souvenir', side_effect=lambda f,*a,**kw:
                         {'souvenir':('选择纪念品',(516,580)), 'souvenir_ok':('确认纪念品',(1638,989))}.get(f[0])),
            patch.object(hotel.combat, 'Player', return_value=SimpleNamespace(step=lambda f,*a:
                         {'page':'combat' if f[0]=='battle' else 'unknown'})),
            patch.object(hotel.combat, 'run_combat', battle),
            patch.object(hotel.fight_icon, 'visible', side_effect=lambda f: f[0] == 'soon'),
        ]
        for item in patches:
            item.start()
        try:
            message = hotel.run_hotel(task,native,lease,journal)
        finally:
            for item in reversed(patches):
                item.stop()
        if battle.called:
            self.assertTrue(all(not c.kwargs['allow_manual_skills'] for c in battle.call_args_list))
            self.assertTrue(all(c.kwargs['hotel'] for c in battle.call_args_list))
        return message, actions

    @staticmethod
    def direction(frame, *args, **kwargs):
        return {'door':('靠近战斗门','w')}.get(frame[0])

    def test_one_walk_leads_to_the_next_room_and_its_fight(self):
        door, room = scene('door',(1,10),'I'), scene('start',(2,10),'I')
        for name, after, expected in (('加载后读到新房号', [scene('unknown'), room, scene('battle')], ['w','f','combat']),
                                      ('进门就开打', [scene('battle'), scene('door',(2,10),'I'), scene('battle')],
                                       ['w','combat','w','combat'])):
            with self.subTest(name):
                _, actions = self.simulate([door, *after, scene('paid')])
                self.assertEqual(actions, expected)
                self.info.assert_any_call('旅馆寻路', '走向门')
                # 走完马上取新画面，中间不等待：刚进门就开打时晚一秒都会挨打。
                self.assertIn(self.walked[0], self.taken[self.taken.index(self.walked[0])+1:])

    def test_the_room_behind_the_door_counts_before_its_number_is_read_twice(self):
        """进门就开打时左上角没有房号：读到过一次就算，一次都没读到也按下一间记。"""
        door, room, fight = scene('door',(1,10),'I'), scene('unknown',(2,10),'I'), scene('battle')
        for name, between in (('闪过一次房号', [room]), ('完全没读到', []), ('先黑屏', [scene('unknown')])):
            with self.subTest(name):
                self.fought_in = None
                def result(*a, **kw):
                    self.fought_in = [c.args[1] for c in self.info.call_args_list if c.args[0] == '旅馆房间'][-1]
                _, actions = self.simulate([door]*8+between+[fight]*3+[scene('door',(2,10),'I')]*8+[scene('paid')]*3,
                                           count=1, on_battle=result)
                self.assertEqual(actions, ['w','combat','w'])
                self.assertEqual(self.fought_in, '2/10')

    def test_walk_needs_the_prompt_in_two_frames_in_a_row(self):
        empty, door = scene('unknown',(1,10),'I'), scene('door',(1,10),'I')
        _, actions = self.simulate([empty]*3+[door, empty, door, empty]+[scene('paid')]*2, count=1)
        self.assertEqual(actions, [])

    def test_stop_hands_raw_frame_to_task_screenshot(self):
        """ok-script 保存时会经 blur_area 模糊；这里交原始帧，不做预处理。"""
        paid = scene('paid')
        shot = Mock()
        msg, _ = self.simulate([paid], screenshot=shot)
        self.assertIn('停止', msg)
        shot.assert_called_once()
        self.assertEqual(shot.call_args.kwargs['name'], '旅馆待接手')
        # 交出的是本流程读到的帧对象本身（测试帧为元组，预先遮挡会改成数组或报错）。
        self.assertIn(shot.call_args.kwargs['frame'], (paid, scene('unknown')))
        self.assertIs(type(shot.call_args.kwargs['frame']), tuple)

    def test_passing_without_a_new_room_is_bounded(self):
        def again(room):
            return [scene('door',room,'I')]*4+[scene('unknown')]
        msg, actions = self.simulate(again((1,10))*6, count=1)
        self.assertEqual(actions, ['w']*hotel.MAX_PASSES+['esc','esc'])
        self.assertIn('未检测到暂停菜单', msg)
        self.info.assert_any_call('旅馆重进', '几次走过门口仍在原来的房间，已按 Esc 准备保留进度并续订重进（第 1/1 次）')
        _, actions = self.simulate(again((1,10))*2+again((2,10))*3, count=1)
        self.assertEqual(actions, ['w']*5+['esc','esc'])     # 换了房重新计数；最后一直等不到下一间才重进

    def test_long_walk_is_not_cut_by_the_room_limit(self):
        _, actions = self.simulate([scene('door',(1,10),'I')]*20+[scene('unknown')]*4+[scene('start',(2,10),'I')])
        self.assertGreater(self.walked[0], 40)
        self.assertEqual(actions[:2], ['w','f'])

    def test_waiting_for_the_next_room_is_bounded(self):
        for seen, when in ((3,'刚要走画面就换了'), (6,'走到一半画面换了')):
            with self.subTest(when):
                msg, actions = self.simulate([scene('door',(1,10),'I')]*seen, count=1)
                self.assertEqual(actions, ['w','esc','esc'])
                self.assertIn('未检测到暂停菜单', msg)

    def test_page_before_any_door_is_followed_can_still_be_handled(self):
        """刚要走就弹出选牌页：还没往门走，选完牌再走。"""
        _, actions = self.simulate([scene('door',(1,10),'I')]*3+[scene('c')]*6+[scene('cc')]*6
                                   +[scene('door',(1,10),'I')]*5+[scene('paid')]*3, count=1)
        self.assertEqual(actions, ['w','2','f','w'])

    def test_slipping_through_a_door_while_searching_counts_as_walked(self):
        """还没看到门标就退进了下一间：新房号照认，进门就开打也照打。"""
        search = [scene('door',(1,10),'I')]*3+[scene('lost',(1,10),'I')]*2
        for after, expected in ((scene('start',(2,10),'I'), 'f'), (scene('battle'), 'combat')):
            with self.subTest(expected):
                _, actions = self.simulate(search+[after]*6+[scene('paid')]*3, count=1)
                self.assertEqual(actions, ['w',expected])

    def test_no_walk_in_the_last_room(self):
        room = (10,10)
        _, actions = self.simulate([scene('c',room,'I'), scene('cc',room,'I'), scene('door',room,'I'), scene('paid')])
        self.assertEqual(actions, ['2','f'])

    def test_highest_carries_verified_tier_across_rooms_and_blocks_conflict(self):
        mode = {'旅馆难度':'最高'}
        msg, actions = self.simulate([scene('hard')]*4 + [scene('start',(1,9),'III'),scene('battle'),
                    scene('door',(1,9),'III'),scene('battle'),scene('start',(2,9),'II')],config=mode)
        self.assertEqual(actions.count('hotel_登记入住难度III'),1)
        self.assertEqual(actions.count('combat'),2)
        self.assertIn('目标难度 III',msg)
        msg, actions = self.simulate([scene('start',(1,9),'II'),scene('paid')],config=mode)  # 已经在房间里：接着这一局
        self.assertIn('非免费',msg)
        self.assertEqual(actions,['f'])

    def test_retry_only_reversible_operations(self):
        msg, actions = self.simulate([scene('tier')]*22+[scene('register')]*8+[scene('lobby')]*3)
        self.assertEqual(actions,['hotel_选择难度I']*4+['hotel_登记入住难度I'])
        self.assertIn('未重复提交',msg)

    def test_opening_free_buffs_before_room_number(self):
        _, actions = self.simulate([scene(k) for k in (
            'register','cc','c','lc','cc','cc','c','cc','l','lc','paid')])
        self.assertEqual(actions, ['hotel_登记入住难度I','2','f','2','f'])

    def test_opening_buff_takeover_then_first_room(self):
        _, actions = self.simulate([scene('c'),scene('cc'),scene('start',(1,8),'I'),
                                    scene('c'),scene('cc'),scene('paid')])
        self.assertEqual(actions, ['2','f','f','2','f'])

    def test_courtesy_slot_shortcut_then_confirm(self):
        for slot in (1,2,3):
            with self.subTest(slot=slot):
                _, actions = self.simulate([scene('start',(2,8),'I'),scene('l'),scene('lc'),scene('paid')],
                                           courtesy_slot=slot)
                self.assertEqual(actions, ['f',str(slot),'f'])

    def test_a_lost_key_on_a_card_page_is_pressed_again(self):
        for pages, expected in ((['c']*4+['cc'], ['2','2','f']), (['c']+['cc']*4, ['2','f','f']),
                                (['souvenir']*4+['souvenir_ok'], ['1','1','f']), (['c']*30, ['2']*4),
                                (['c']*4+['cc','c2','cc2'], ['2','2','f','2','f'])):
            with self.subTest(pages=pages):
                _, act = self.simulate([scene('start',(2,8),'I')] + [scene(k) for k in (*pages, 'paid')])
                self.assertEqual(act, ['f'] + expected)

    def test_a_pick_is_confirmed_when_the_glow_cannot_be_read(self):
        """蓝色纪念品选中后不发白：按钮已经能确认，看不清是哪张也不能停在这一页。"""
        class Page(tuple):
            shape = (1080, 1920, 3)

        for kind, name, key in (('souvenir', '纪念品', '1'), ('c', '催化剂', '2'), ('l', '礼宾卡', '2')):
            page = Page(scene('souvenir_blue' if kind == 'souvenir' else 'blue'))
            with self.subTest(kind=kind), patch.object(hotel.hotel_special, 'choice_button',
                                                       side_effect=lambda f, t, k: '确认' if k == name else None):
                _, act = self.simulate([scene('start',(2,8),'I'), scene(kind), page, page, page, scene('paid')])
                self.assertEqual(act, ['f', key, 'f'])

    def test_started_on_a_souvenir_page_or_a_reward_popup(self):
        """停下后重开时可能正好停在这两种页面，上面没有房号。"""
        class Page(np.ndarray):
            def __getitem__(self, key):
                return scene('gained')[key] if key in (0, 1) or key == slice(1, None) else np.asarray(self)[key]
        blank = hotel.hotel_special.BLANK_CONTINUE
        with patch.object(hotel.hotel_cards, 'picking', side_effect=lambda f, t: '纪念品' if f[0].startswith('souvenir') else None):
            _, act = self.simulate([scene('souvenir'), scene('souvenir_ok'), scene('unknown')])
            self.assertEqual(act, ['1', 'f'])
            with (patch.object(hotel.hotel_special, 'blank_overlay_action', return_value=blank),
                  patch('src.daily_flow.ocr._words', return_value=())):
                _, act = self.simulate([np.zeros((1080, 1920, 3), np.uint8).view(Page)], count=12)
            self.assertIn('hotel_' + blank[0], act)

    def test_card_confirmation_requires_own_selection_and_same_kind(self):
        _, act = self.simulate([scene('start',(1,8),'I')] +
                               [scene(k) for k in ('lc', 'cc', 'c', 'lc', 'cc', 'paid')])
        self.assertEqual(act, ['f','2','f'])

    def test_different_free_buff_pages_work_in_either_order(self):
        for sequence, first, second in (
                (('c','cc','l','lc'), '催化剂','礼宾卡'),
                (('l','lc','c','cc'), '礼宾卡','催化剂')):
            with self.subTest(sequence=sequence):
                _, act = self.simulate([scene('start',(2,8),'I')] +
                                       [scene(k) for k in (*sequence, *sequence, 'paid')])
                self.assertEqual(act, ['f', '2', 'f', '2', 'f'])

    def test_missed_confirmation_can_move_on_only_to_new_unselected_kind(self):
        for sequence, first, second in (
                (('c','lc','l','lc'), '催化剂','礼宾卡'),
                (('l','cc','c','cc'), '礼宾卡','催化剂')):
            with self.subTest(sequence=sequence):
                _, act = self.simulate([scene('start',(2,8),'I')] +
                                       [scene(k) for k in (*sequence, 'paid')])
                self.assertEqual(act, ['f','2','2','f'])

    def test_catalyst_second_group_not_swallowed_or_replayed(self):
        _, act = self.simulate([scene('start',(5,9),'I')] + [scene(k) for k in (
            'c','cc','cc','unknown','c','cc','c2','cc2','c','cc','c2','cc2','paid')])
        self.assertEqual(act, ['f'] + ['2','f']*2)

    def test_buff_groups_reject_reorder_single_title_change_or_unreadable(self):
        r = HotelProgress()
        r.buff_groups['礼宾卡'] = [('甲','乙','丙')]
        self.assertFalse(r.new_buff_group('礼宾卡',('丙','甲','乙')))
        self.assertFalse(r.new_buff_group('礼宾卡',('甲','乙','丁')))
        self.assertFalse(r.new_buff_group('礼宾卡', None))
        self.assertFalse(r.new_buff_group('催化剂',('丙','丁','戊')))
        self.assertTrue(r.new_buff_group('礼宾卡',('丙','丁','戊')))
        r.buff_groups['礼宾卡'].append(None)
        self.assertFalse(r.new_buff_group('礼宾卡',('丁','戊','己')))

    def test_two_distinct_courtesy_sets_in_one_room(self):
        _, act = self.simulate([scene('start',(5,9),'I')] + [
            scene(k) for k in ('l','lc','lc','unknown','l','lc','l2','lc2','l2','lc2','paid')])
        self.assertEqual(act, ['f']+['2','f']*2)

    def test_todo_entry_coordinates_allow_jitter_but_not_another_target(self):
        for label in ('打开待办事项', '切换希尔伯特旅馆页签', '点击希尔伯特旅馆卡片'):
            def item(x, y, name=label):
                return None, None, (name, (x, y)), None
            self.assertTrue(hotel._same_step(item(574, 526), item(578, 522)))
            self.assertFalse(hotel._same_step(item(574, 526), item(574, 620)))

    def test_todo_entry_full_path_slow_loading_blackscreen_and_no_duplicate_inputs(self):
        """完整待办事项路线：慢加载/黑屏/传送落地延迟出F/过场动画期间绝不重复点击卡片、连按F或重开菜单。"""
        scenes = (
            [scene('home')] * 6
            + [scene('menu')] * 4
            + [scene('todo_tab')] * 4
            + [scene('todo_card')] * 4
            + [scene('unknown')] * 320
            + [scene('home')] * 12
            + [scene('wagon')] * 4
            + [scene('unknown')] * 320
            + [scene('home')] * 5
            + [scene('lobby')] * 4
            + [scene('tier')] * 4
            + [scene('register')] * 4
            + [scene('paid')] * 4
        )
        msg, actions = self.simulate(scenes, count=1)
        self.assertIn('非免费', msg)
        self.assertEqual(actions, [
            'esc',
            'hotel_打开待办事项',
            'hotel_切换希尔伯特旅馆页签',
            'hotel_点击希尔伯特旅馆卡片',
            'f',
            'hotel_选择辉煌岁月层级',
            'hotel_选择难度I',
            'hotel_登记入住难度I',
        ])
        self.assertFalse(any(isinstance(a, tuple) and a[0] == 'scroll' for a in actions))

    def test_starts_from_any_page_by_closing_it_first(self):
        """停在地图、背包这些页面上启动：等一会儿还没有下一步就按 Esc 退一层，一层套一层也退得完。"""
        way = ['menu', 'todo_tab', 'todo_card', 'unknown', 'wagon', 'unknown', 'lobby', 'tier', 'register', 'paid']
        tail = ['hotel_打开待办事项', 'hotel_切换希尔伯特旅馆页签', 'hotel_点击希尔伯特旅馆卡片', 'f',
                'hotel_选择辉煌岁月层级', 'hotel_选择难度I', 'hotel_登记入住难度I']
        def run(kinds, **kw):
            with patch.object(hotel.hotel_entry, 'page_open', side_effect=lambda f,*a: f[0].startswith('page')):
                return self.simulate([frame for kind, n in kinds for frame in [scene(kind)]*n], count=1, **kw)
        for name, pages in (('一层', [('page',17)]), ('两层', [('page',17), ('page2',17)]),
                            ('中间黑一下', [('page',17), ('unknown',5), ('page2',17)])):
            with self.subTest(name):
                closing = sum(kind != 'unknown' for kind, _ in pages)
                _, actions = run(pages + [('home',6)] + [(kind,6) for kind in way])
                self.assertEqual(actions, ['esc']*closing + ['esc'] + tail)
        with self.subTest('点开后先出来「✕」、字还没出来'):
            _, actions = run([('home',6), ('menu',6), ('page',8)] + [(kind,6) for kind in way[1:]])
            self.assertEqual(actions, ['esc'] + tail)
        with self.subTest('点错页面，退回来重新走'):
            _, actions = run([('home',6), ('menu',6), ('page',17), ('home',6)] + [(kind,6) for kind in way])
            self.assertEqual(actions, ['esc', tail[0], 'esc', 'esc'] + tail)
        with self.subTest('退不掉'):
            message, actions = run([('page',900)])
            self.assertEqual(actions, ['esc']*hotel.MAX_PAGES)
            self.assertIn('未确认旅馆下一步', message)
        with self.subTest('什么都没认出来'):
            message, actions = run([('unknown',5)])
            self.assertEqual((message, actions), ('没有认出现在停在哪个画面，去不了旅馆，已停止。请回到大世界再启动。', []))
        with self.subTest('传送途中不按'):
            _, actions = run([('todo_card',6), ('page',60)])
            self.assertEqual(actions, ['hotel_点击希尔伯特旅馆卡片'])

    def test_highest_tier_setting_carries_on_with_the_round_she_is_in(self):
        """设成「最高」时在房间里启动：看不到解锁到哪档，连续两次读到同一难度就接着打；读不出来才停。"""
        highest = {hotel.hotel_difficulty.MODE:'最高'}
        door, dark = scene('door',(3,12),'III'), scene('door',(3,12))
        for name, seen, moves in (('直接接上', [door]*6, True), ('中间漏读一次', [door, dark]+[door]*5, True),
                                  ('一直读不出难度', [dark]*3, False)):
            with self.subTest(name):
                message, actions = self.simulate(seen + ([scene('battle',(4,12),'III')]*3 if moves else []),
                                                 count=1, config=highest)
                self.assertEqual(actions[:1], ['w'] if moves else [])
                if not moves:
                    self.assertIn('房间内无法核实最高已解锁档', message)
        with (self.subTest('先关掉暂停页'),
              patch.object(hotel.hotel_special, 'pause_save_action', side_effect=lambda f,*a: f[0] == 'pause')):
            _, actions = self.simulate([scene('pause')]*4 + [scene('unknown')]*2 + [door]*6 + [scene('paid')]*3,
                                       count=1, config=highest)
            self.assertEqual(actions, ['esc', 'w'])
            _, actions = self.simulate([scene('pause')]*200, count=1, config=highest)
            self.assertEqual(actions, ['esc']*4)

    def test_todo_entry_mid_route_takeover_from_any_stage(self):
        """支持从待办事项新路线任意中间页面启动接手，直达旅馆大厅并接回主线登记流程。"""
        tail = ['hotel_选择辉煌岁月层级', 'hotel_选择难度I', 'hotel_登记入住难度I']
        cases = [
            ('menu', ['hotel_打开待办事项', 'hotel_切换希尔伯特旅馆页签', 'hotel_点击希尔伯特旅馆卡片', 'f', *tail]),
            ('todo_tab', ['hotel_切换希尔伯特旅馆页签', 'hotel_点击希尔伯特旅馆卡片', 'f', *tail]),
            ('todo_card', ['hotel_点击希尔伯特旅馆卡片', 'f', *tail]),
            ('wagon', ['f', *tail]),
            ('lobby', tail),
        ]
        order = ['menu', 'todo_tab', 'todo_card', 'unknown', 'wagon', 'unknown', 'lobby', 'tier', 'register', 'paid']
        for start_stage, expected_actions in cases:
            with self.subTest(start_stage=start_stage):
                idx = order.index(start_stage)
                seq = [scene(s) for s in order[idx:]]
                msg, actions = self.simulate(seq, count=6)
                self.assertIn('非免费', msg)
                self.assertEqual(actions, expected_actions)

    def test_todo_entry_bounded_retries_and_no_repeat_after_leaving_page(self):
        """普通导航卡在原页最多重试3次（共4次）；离开卡片/马车进入过渡后绝不再重复点击或按F。"""
        _, actions_tab = self.simulate([scene('todo_tab')] * 260, count=1)
        self.assertEqual(actions_tab, ['hotel_切换希尔伯特旅馆页签'] * 4)

        # 点击卡片后直接黑屏超时 -> 仅点 1 次，文案准确提示“未重复点击”。
        msg_card_once, actions_card_once = self.simulate([scene('todo_card')] * 4, count=1)
        self.assertEqual(actions_card_once, ['hotel_点击希尔伯特旅馆卡片'])
        self.assertIn('未重复点击', msg_card_once)

        # 点击卡片已进入黑屏过渡，即使黑屏后偶发再闪回待办卡片也不重复点击
        _, actions_card = self.simulate(
            [scene('todo_card')] * 4 + [scene('unknown')] * 60 + [scene('todo_card')] * 60 + [scene('register')] * 4 + [scene('paid')] * 3,
            count=1,
        )
        self.assertEqual(actions_card.count('hotel_点击希尔伯特旅馆卡片'), 1)

        # 马车按 F 已进入黑屏过场，即使偶发再闪回马车提示也不重复按 F；单次按 F 超时提示“未重复按键”。
        msg_wagon_once, actions_wagon_once = self.simulate([scene('wagon')] * 4, count=1)
        self.assertEqual(actions_wagon_once, ['f'])
        self.assertIn('未重复按键', msg_wagon_once)

        # 马车持续未响应发生重试后超时 -> 最多 1+3=4 次，文案如实体现重试且不得显示“未重复按键”。
        msg_wagon_retry, actions_wagon_retry = self.simulate([scene('wagon')] * 650, count=1)
        self.assertEqual(actions_wagon_retry, ['f'] * 4)
        self.assertIn('重试 3/3', msg_wagon_retry)
        self.assertNotIn('未重复按键', msg_wagon_retry)

    def test_todo_entry_alternating_card_and_tab_cannot_bypass_retry_limit_or_refresh_timeout(self):
        """离线复现 ['todo_card', 'todo_tab'] * 8 交替识别：不回切页签、不绕过重试上限、不无限续期超时、文案不误报未重复点击。"""
        msg, actions = self.simulate([scene(k) for k in ['todo_card', 'todo_tab'] * 8], count=5)
        self.assertEqual(actions.count('hotel_切换希尔伯特旅馆页签'), 0)
        self.assertLessEqual(actions.count('hotel_点击希尔伯特旅馆卡片'), 2)
        self.assertGreaterEqual(actions.count('hotel_点击希尔伯特旅馆卡片'), 1)
        if actions.count('hotel_点击希尔伯特旅馆卡片') > 1:
            self.assertNotIn('未重复点击', msg)
            self.assertIn('重试', msg)

        # 超长持续交替也不得突破 1+3=4 次上限，且 75 秒内正常超时停机。
        msg_long, actions_long = self.simulate([scene(k) for k in ['todo_card', 'todo_tab'] * 80], count=5)
        self.assertEqual(actions_long.count('hotel_切换希尔伯特旅馆页签'), 0)
        self.assertEqual(actions_long.count('hotel_点击希尔伯特旅馆卡片'), 4)
        self.assertIn('重试 3/3', msg_long)
        self.assertNotIn('未重复点击', msg_long)

        # 前置阶段交替（menu <-> todo_tab）同样不允许倒退或绕过重试上限。
        _, actions_pre = self.simulate([scene(k) for k in ['todo_tab', 'menu'] * 30], count=5)
        self.assertEqual(actions_pre.count('hotel_打开待办事项'), 0)
        self.assertEqual(actions_pre.count('hotel_切换希尔伯特旅馆页签'), 4)

    def test_three_rooms_and_persistent_pages_use_one_run(self):
        initial = [scene(k) for k in ('home','menu','todo_tab','todo_card','wagon','lobby','tier','register')]
        for total in (10,12,15):
            with self.subTest(total=total):
                seen = initial+[scene('start',(1,total),'I'),scene('battle'),scene('battle'),
                                *[scene(k) for k in ('c','cc','cc','l','lc','lc')],
                                scene('door',(1,total),'I'),
                                # Incoming HUD was hidden in the supplied capture.
                                scene('battle'),scene('battle'),scene('c'),scene('cc'),
                                scene('door',(2,total),'I'),scene('battle'),scene('door',(3,total),'I'),
                                scene('paid')]
                message, actions = self.simulate(seen)
                self.assertEqual(actions.count('combat'),3)
                selected = [i for i, name in enumerate(actions) if name == '2']
                self.assertEqual(len(selected), 3)               # 催化剂两次、礼宾卡一次，都按牌下面的数字键
                self.assertTrue(all(actions[i+1] == 'f' for i in selected))
                self.assertEqual(actions.count('hotel_登记入住难度I'),1)
                self.assertIn('非免费',message)

    def test_start_device_is_walked_to_and_used(self):
        far, near = scene('far',(8,12),'I'), scene('start',(8,12),'I')
        with patch.object(self, 'near', {hotel.START: ('start',)}), \
             patch.object(hotel.hotel_entry, 'start_waiting', side_effect=lambda f,*a: f[0] == 'far'):
            _, actions = self.simulate([far, near, scene('battle'), scene('paid')])
            self.assertEqual(actions, [('to', hotel.START), 'f', 'combat'])
            _, actions = self.simulate([far, near, far, near, near, near, near, scene('battle'), scene('paid')])
            self.assertEqual(actions, [('to', hotel.START), 'f']*2+['combat'])        # 没按上就再走一趟、再按
            msg, actions = self.simulate([far]*60)
            self.assertEqual(actions[:2], [('to', hotel.START), 'esc'])               # 走不到就存好进度重进
            self.assertIn('停止', msg)

    def test_middle_entry_and_last_room_are_not_success(self):
        for total in (10,12,15):
            with self.subTest(total=total):
                result, actions = self.simulate([scene('start',(total,total),'I'),scene('battle'),scene('battle')])
                self.assertEqual(actions,['f','combat'])
                self.assertIn('未核实成功结算',result)

    def test_hud_timeout_allows_one_verified_reentry_only(self):
        start = [scene('start',(3,10),'I')]*5 + [scene('battle')]*2
        recovered = [scene('unknown'), scene('battle'), scene('battle')]
        _, actions = self.simulate(start + recovered*3, count=1,
                                   battle_result=hotel.combat.HOTEL_HUD_TIMEOUT)
        self.assertEqual(actions, ['f','combat','combat'])
        _, actions = self.simulate(start + [scene('unknown'), scene('battle'), scene('paid')], count=1,
                                   battle_result=hotel.combat.HOTEL_HUD_TIMEOUT)
        self.assertEqual(actions, ['f','combat'])

    def test_shop_escape_once_then_wait_for_exit_prompt(self):
        room = (4,8)
        _, actions = self.simulate([scene('unknown',room,'I'), scene('shop'), scene('shop'),
                                    scene('start',room,'I'), *[scene('door',room,'I')]*4, scene('paid')])
        self.assertEqual(actions, ['esc', ('to','恢复生命值'), ('to','补给商店'), 'w'])
        msg, actions = self.simulate([scene('unknown',room,'I'), scene('shop'), scene('shop')])
        self.assertEqual(actions, ['esc'])
        self.assertIn('未重复按 Esc', msg)

    def test_shop_rechecks_before_escape_and_requires_hotel_on_resume(self):
        with patch.object(hotel.hotel_special,'hotel_shop_identity',return_value=False):
            _, actions = self.simulate([scene('shop')])
            self.assertEqual(actions, [])
        with patch.object(hotel.hotel_special,'hotel_shop_identity',return_value=True):
            _, actions = self.simulate([scene('shop'),*[scene('door',(4,8),'I')]*4,scene('paid')])
            self.assertEqual(actions,['esc', ('to','恢复生命值'), ('to','补给商店'), 'w'])
            _, actions = self.simulate([scene('shop')]*2+[scene('paid')]*2,count=1)
            self.assertEqual(actions, [])

    def test_unreadable_prompt_and_door_after_cards_still_start_a_walk(self):
        """门名压在任务栏上时提示和门都读不到。打完、选完牌，等一会儿没有别的页面，也去找门。"""
        cards = [scene('c'), scene('cc')]
        blind = [scene('blind',(1,8),'I')]*25
        _, actions = self.simulate([scene('start',(1,8),'I'), scene('battle')]+cards+blind)
        self.assertEqual(actions[:5], ['f','combat','2','f','w'])
        self.assertGreater(self.walked[0], hotel.QUIET_SECONDS)
        # 进房先选牌、还没开打的，不能去找门。
        _, actions = self.simulate([scene('unknown',(1,8),'I')]+cards+blind+[scene('paid')])
        self.assertEqual(actions, ['2','f'])

    def test_after_courtesy_supply_marker_can_replace_unreadable_prompt(self):
        with patch.object(self,'direction',side_effect=lambda f: f[0] == 'supply' and ('靠近补给门','w')):
            _, actions = self.simulate([scene('unknown',(3,8),'I'),scene('supply',(3,8),'I'),
                                        scene('l'),scene('lc'),scene('supply',(3,8),'I'), scene('paid')])
        self.assertEqual(actions,['2','f','w'])

    def supply_room(self, *inside, count=5, after=1):
        """从第 3 间走补给门进第 4 间，做完补给房的事，再到第 5 间开打。"""
        def direction(frame):
            if frame[0] in ('door', 'supply'):
                return ('靠近补给门' if frame[1][0]==3 else '靠近战斗门'), 'w'
        with patch.object(self,'direction',side_effect=direction):
            _, actions = self.simulate([scene('door',(3,8),'I'), *(scene(k,(4,8) if k != 'shop' else None,'I') for k in inside),
                                        *[scene('start',(5,8),'I')]*after], count=count)
        return actions, [c.args[1] for c in self.info.call_args_list if c.args[0] == '旅馆补给']

    def test_supply_room_heals_and_shops_once_before_the_next_door(self):
        self.near = {'恢复生命值': ('table',), '补给商店': ('desk',)}
        self.offers = {'table': '恢复生命值', 'desk': '购买'}
        for exit_scene in ('door', 'supply'):                # 补给房里读不到选门提示、只看得到门标也一样
            with self.subTest(exit_scene):
                actions, said = self.supply_room(exit_scene, 'table', 'healed', 'desk', 'shop', exit_scene)
                self.assertEqual(actions, ['w', ('to','恢复生命值'), 'f', ('to','补给商店'), 'f', 'esc', 'w', 'f'])
                self.assertEqual(said[1:], ['已回血', '看过货架', '买了 1 件（玻璃人偶），离开商店：剩下的买不起或不需要'])

    def test_supply_room_goes_on_when_a_step_fails(self):
        self.offers = {'table': '恢复生命值', 'desk': '购买', 'both': '恢复生命值购买'}
        everything = {'恢复生命值': ('table',), '补给商店': ('desk', 'both')}
        table, desk, bought = ('to','恢复生命值'), ('to','补给商店'), '买了 1 件（玻璃人偶），离开商店：剩下的买不起或不需要'
        for name, near, inside, expected, note in (
                ('都没走到', {}, ['door']*6, [table, desk], '没打开商店，不买东西'),
                ('滑过头没按上，再走一次', everything, ['door','table']+['door']*3+['table','healed','desk','shop','door'],
                 [table, 'f', table, 'f', desk, 'f', 'esc'], bought),
                ('商店没打开', everything, ['door','table','healed']+['desk']*20+['door'],
                 [table, 'f']+[desk, 'f']*3, '没打开商店，不买东西'),
                ('餐桌没走到，商人那里两行提示', {'补给商店': ('both','desk')}, ['door']*2+['both']*5+['desk','shop','door'],
                 [table, desk, 'f', desk, 'f', 'esc'], bought)):
            with self.subTest(name):
                self.near = near
                actions, said = self.supply_room(*inside)
                self.assertEqual(actions, ['w', *expected, 'w', 'f'])
                self.assertEqual(said[-1], note)

    def test_leaving_the_supply_room_by_accident_is_the_next_room(self):
        actions, said = self.supply_room('door', count=4, after=3)       # 找餐桌时退过了门，画面换成下一间
        self.assertEqual(actions, ['w', ('to','恢复生命值'), 'f'])
        self.assertEqual(len(said), 1)

    def test_the_card_that_lives_on_coins_keeps_them(self):
        """先选到「挥金如土」，之后进补给房只回血、不花招待券。"""
        self.near, self.offers = {'恢复生命值': ('table',), '补给商店': ('desk',)}, {'table': '恢复生命值', 'desk': '购买'}
        real = hotel.hotel_cards.cards_action
        def direction(frame):
            if frame[0] == 'door':
                return ('靠近补给门' if frame[1][0]==3 else '靠近战斗门'), 'w'
        def picked(owner, *args):
            owner._hotel_last_choice = ('礼宾卡', 960, hotel.HOARD)
            return ()
        room, inside = (3,8), (4,8)
        with patch.object(self,'direction',side_effect=direction), \
             patch.object(hotel.hotel_strategy,'consume_selection_tags',side_effect=picked):
            _, actions = self.simulate([scene('unknown',room,'I'), scene('l'), scene('lc'), scene('l2'), scene('lc2'), scene('door',room,'I'),
                                        scene('door',inside,'I'), scene('table',inside,'I'), scene('healed',inside,'I'),
                                        scene('door',inside,'I'), scene('paid')])
        self.assertEqual(actions, ['2','f','2','f','w',('to','恢复生命值'),'f','w'])
        self.assertIn(hotel.HOARD, [c.args[1] for c in self.info.call_args_list if c.args[0] == '旅馆补给'][-1])

    def test_checkout_after_boss_only_once_then_stop(self):
        special = hotel.hotel_special
        def decide(frame,task):
            return {'far':('走向退房离店','checkout_walk'),'check':('退房离店','f')}.get(frame[0])
        self.near = {'退房离店': ('check',)}
        with patch.object(special,'checkout_action',side_effect=decide), \
             patch.object(special,'summary_exit',side_effect=lambda f,*a:special.SUMMARY_EXIT if f[0]=='end' else None):
            result,actions=self.simulate([scene('unknown',(8,8),'I'),scene('battle'),
                scene('far',(8,8),'I'),scene('check',(8,8),'I'),scene('check',(8,8),'I'),
                scene('end'),scene('register')])
            self.assertEqual(actions,['combat',('to','退房离店'),'f','hotel_退出退房结算'])
            self.assertIn('退出',result)
            _,actions=self.simulate([scene('check',(7,8),'I'),scene('paid')])
            self.assertEqual(actions,[])
            result,actions=self.simulate([scene('unknown',(8,8),'I'),scene('battle')]+[scene('far',(8,8),'I')]*4)
            self.assertIn('没有走到退房离店旁',result)
            self.assertEqual(actions,['combat',('to','退房离店')])

    def test_phone_to_souvenir_then_boss_door(self):
        special = hotel.hotel_special
        event = {'align':('对准事件电话','phone_right'), 'walk':('靠近随机事件','event_step'),
                 'side':('横移靠近电话','phone_d'), 'phone':('电话开启随机事件','f')}
        lines = ['接听','午餐介绍','显示套餐选项','食肉者狂欢','答复','备餐','用餐']
        def dialogue(frame,*args,**kw):
            if frame[0] in lines:
                return '电话对白·'+frame[0], (1430,521) if frame[0]=='食肉者狂欢' else (960,1004)
        with patch.object(special,'event_target',side_effect=lambda f,t:event.get(f[0])), \
             patch.object(special,'phone_marker',return_value=(200,30)), \
             patch.object(special,'phone_dialogue',side_effect=dialogue):
            _,actions = self.simulate([scene(k,(7,8),'I') for k in event]+
                [scene(k) for k in lines+['souvenir','souvenir_ok']]+
                [scene('door',(7,8),'I'),scene('paid',(8,8),'I')],enable_step_turn=True)
        self.assertEqual(actions,[('step',500),'w','d','f']+
                         ['hotel_电话对白·'+k for k in lines]+['1','f','w'])

    def test_a_lost_key_at_the_phone_is_pressed_again_until_the_talk_starts(self):
        special = hotel.hotel_special
        with patch.object(special,'event_target',side_effect=lambda f,t:
                          ('电话开启随机事件','f') if f[0]=='phone' else ('靠近随机事件','event_step') if f[0]=='walk' else None), \
             patch.object(special,'phone_dialogue',side_effect=lambda f,*a,**kw:
                          ('电话对白·接听',(960,1004)) if f[0]=='talk' else None):
            for pages, expected in ((['phone']*6+['talk'], ['f','f','hotel_电话对白·接听']), (['phone']*30, ['f']*4),
                                    (['phone','talk']+['phone']*6, ['f','hotel_电话对白·接听']),
                                    (['phone']+['walk']*6, ['f'])):
                with self.subTest(pages=pages):
                    _, actions = self.simulate([scene(k,(7,8),'I') for k in pages]+[scene('paid',(7,8),'I')],
                                               enable_step_turn=True)
                    self.assertEqual(actions, expected)

    def test_event_option_is_picked_although_its_text_box_wobbles(self):
        """选项按认出的文字定位，每次差一两个像素也算同一项；选完玩家自己说的那句照常推进。"""
        special = hotel.hotel_special
        wobble = itertools.cycle((0, 2, -1, 3))
        def dialogue(frame, task, room, *, begun=False):
            if frame[0] == 'option':
                shift = next(wobble)
                return '事件选项·躲在窗帘后', (1430+shift, 521-shift)
            if frame[0] == 'mine' and begun:
                return '事件对白·推进(某位侦探)', (960, 1004)
        with patch.object(special,'event_target',side_effect=lambda f,t:
                          ('电话开启随机事件','f') if f[0]=='phone' else None), \
             patch.object(special,'blank_overlay_action',side_effect=lambda f,t:
                          special.BLANK_CONTINUE if f[0]=='gained' else None), \
             patch.object(special,'phone_dialogue',side_effect=dialogue):
            _, actions = self.simulate([scene('phone',(3,12),'I'), scene('option'), scene('mine'), scene('gained'),
                                        scene('door',(3,12),'I'), scene('paid',(4,12),'I')], enable_step_turn=True)
        self.assertEqual(actions, ['f', 'hotel_事件选项·躲在窗帘后', 'hotel_事件对白·推进(某位侦探)',
                                   'hotel_点击空白处关闭', 'w'])
        self.assertFalse([c for c in self.info.call_args_list if '页面或目标发生变化' in str(c)])

    def test_dismiss_event_buff_once_only_after_our_confirmation(self):
        special = hotel.hotel_special
        with patch.object(special,'event_target',side_effect=lambda f,t:
                          ('电话开启随机事件','f') if f[0]=='phone' else None), \
             patch.object(special,'event_continue',side_effect=lambda f,t,**kw:
                          special.EVENT_CONTINUE if f[0]=='overlay' else None):
            scenes = [scene('souvenir'),scene('souvenir_ok')]+[scene('overlay')]*6+[scene('paid')]
            _,actions=self.simulate([scene('phone',(7,8),'I')]+scenes,enable_step_turn=True)
            self.assertEqual(actions,['f','1','f','hotel_关闭事件增益展示'])
            _,actions=self.simulate([scene('unknown',(7,8),'I')]+scenes,enable_step_turn=True)
            self.assertEqual(actions,['1','f'])

    def test_souvenir_without_our_selection_is_not_confirmed(self):
        _, actions = self.simulate([scene('start',(3,10),'I'), scene('battle'),
                                    scene('souvenir_ok'), scene('paid')])
        self.assertEqual(actions, ['f','combat'])

    def test_souvenir_animation_does_not_repeat_or_confirm_paid_dialog(self):
        msg, actions = self.simulate([scene('start',(3,10),'I'), scene('battle'),
                                      scene('souvenir'), scene('souvenir_ok'), scene('souvenir_flying'),
                                      scene('paid')])
        self.assertEqual(actions, ['f','combat','1','f'])
        self.assertIn('非免费',msg)

    def test_fight_starts_on_icons_alone_without_reading_any_text(self):
        """目标行一换成击败敌人就只等倒计时，倒计时一出来就开打，中间不读房号、提示和菜单文字。"""
        read = []
        note = lambda name, real: lambda f, *a, **kw: read.append((name, f[0])) or real(f)
        start, soon, battle = scene('start', (3,10), 'I'), scene('soon', (3,10), 'I'), scene('battle', (3,10), 'I')
        real = hotel.hotel_door.room_evidence
        with patch.object(hotel, '_read', side_effect=lambda f, *a, **kw: read.append(('文字', f[0])) or []):
            msg, actions = self.simulate([start]*6 + [soon]*20 + [battle]*2 + [soon]*3 + [scene('paid')]*2, count=1,
                                         evidence=note('房号', lambda f: f[1:]))
        self.assertEqual(actions, ['f', 'combat'])
        self.assertIn('非免费', msg)
        self.assertFalse([kind for name, kind in read if kind == 'battle'])
        self.assertEqual([kind for name, kind in read if kind == 'soon' and name == '房号'], ['soon']*3)  # 只在打完以后
        self.assertIs(hotel.hotel_door.room_evidence, real)

    def test_icon_without_a_clock_does_not_block_the_flow_forever(self):
        msg, actions = self.simulate([scene('start',(3,10),'I')]*6 + [scene('soon',(3,10),'I')]*400, count=1)
        self.assertEqual(actions[:2], ['f', 'esc'])                # 存好进度重进一次，那页没出来才停
        self.assertIn('停止', msg)

    def test_one_easy_read_then_missing_difficulty_does_not_authorize_entry(self):
        _,actions = self.simulate([scene('start',(2,10),'I')]+[scene('start',(2,10))]*5
                                  +[scene('battle')]*5, count=1)
        self.assertEqual(actions, [])

    def test_room_mismatch_or_wrong_tier_no_input(self):
        result, actions = self.simulate([scene('start',(1,15),'III')])
        self.assertEqual(actions,[])
        self.assertIn('难度 I',result)
        for bad in ((4,12),(2,15),(1,15)):
            msg, act = self.simulate([scene('door',(2,12),'I'),scene('start',bad,'I')])
            self.assertEqual(act, ['w'])
            self.assertIn('房号',msg)
            # 一进门就开打时先打，打完读到的房号对不上再停
            msg, act = self.simulate([scene('door',(2,12),'I'),scene('battle'),scene('start',bad,'I')])
            self.assertEqual(act, ['w','combat'])
            self.assertIn('房号',msg)

    def test_failed_walk_reenters_once_then_stops_with_its_reason(self):
        door, lost = scene('door',(2,12),'I'), scene('lost',(2,12),'I')
        frames = ([door]*5+[lost]*5+[scene('pause')]*5+[scene('renew')]*5
                  +[door]+[scene('c')]*5+[scene('cc')]*5     # 重进后又弹出选牌页，照样要选
                  +[door]*5+[lost]*9)
        with (patch.object(hotel.hotel_special, 'pause_save_action', side_effect=lambda f,*a:
                           ('保留进度',(210,898)) if f[0]=='pause' else None),
              patch.object(hotel.hotel_entry, 'renew_action', side_effect=lambda f,*a,**kw:
                           ('续订客房',(1742,988)) if f[0]=='renew' else None)):
            msg, actions = self.simulate(frames, count=1)
        self.assertEqual(actions, ['w','esc','hotel_保留进度','hotel_续订客房','2','f','w'])
        self.assertEqual(msg, NO_DOOR)
        self.info.assert_any_call('旅馆停止', NO_DOOR)

    def test_varying_room_count_uses_confirmed_progress_not_turn_count(self):
        for total in (8, 12, 15):
            r = HotelProgress()
            self.assertFalse(r.observe((total-2,total)))
            self.assertTrue(r.observe((total-2,total)))
            r.door_walked = True
            self.assertFalse(r.observe((total-1,total)))
            self.assertFalse(r.observe(None))
            self.assertFalse(r.observe((total-1,total)))
            self.assertTrue(r.observe((total-1,total)))
            self.assertEqual(r.room,(total-1,total))

    def test_seeing_the_door_passed_replaces_the_second_read_only_for_the_next_room(self):
        def at(room, passed=True):
            r = HotelProgress()
            r.observe(room), r.observe(room)
            r.door_walked, r.passed = True, passed
            return r
        self.assertTrue(at((8,12)).observe((9,12)))
        self.assertFalse(at((8,12), passed=False).observe((9,12)))
        for wrong in ((10,12), (9,15)):
            r = at((8,12))
            self.assertFalse(r.observe(wrong) or r.observe(wrong))
            self.assertTrue(r.conflict)
        r = at((8,12))
        self.assertFalse(r.observe((8,12)))              # 还在原来的房间，刚才没走过去
        self.assertFalse(r.enter_next() or r.observe((9,12)))
        r = at((8,12))
        self.assertTrue(r.enter_next())
        self.assertEqual((r.room, r.door_walked, r.passed), ((9,12), False, False))
        self.assertFalse(r.enter_next())                 # 只加一次
        self.assertFalse(r.observe((9,12)) or r.observe((9,12)) or r.conflict)
        self.assertFalse(at((12,12)).enter_next() or at((8,12), passed=False).enter_next())

    def test_lost_focus_ends_the_run_also_while_walking(self):
        for frames in ([scene('unknown')]*3+[scene('door',(1,12),'I')], [scene('door',(1,12),'I')]):
            with self.subTest(frames[0][0]), self.assertRaisesRegex(RuntimeError,'lost focus'):
                self.simulate(frames,lose_on_move=True)

    def test_progress_is_not_an_enemy_counter_and_requires_two_observations(self):
        self.assertEqual(parse_progress(('进度','10/15','辉煌岁月层级难度I')),(10,15))
        self.assertIsNone(parse_progress(('击败所有敌人','0/6')))
        self.assertIsNone(parse_progress(('进度','16/15','辉煌岁月层级难度I')))
        self.assertIsNone(parse_progress(('进度','2/15','3/15','辉煌岁月层级难度I')))
        r = HotelProgress()
        self.assertFalse(r.observe((1,12)))
        self.assertFalse(r.observe(None))
        self.assertFalse(r.observe((1,12)))
        self.assertTrue(r.observe((1,12)))
        r.door_walked = True
        r.begin_provisional()
        r.sent.add('combat')
        self.assertFalse(r.observe((2,12)))
        self.assertTrue(r.observe((2,12)))
        self.assertIn('combat',r.sent)
        self.assertIsNone(HotelProgress().room)  # New task starts a fresh session.

    def test_activity_keys_allows_bounded_s_only(self):
        from src.estate_live import LiveInput
        native = object.__new__(LiveInput)
        with self.assertRaisesRegex(RuntimeError, '不支持的操作'):
            native.activity_keys(('s',), 1.5, lambda: None)
        with self.assertRaisesRegex(RuntimeError, '不支持的操作'):
            native.activity_keys(('s',), 0., lambda: None)
        with (patch.object(native, 'clickable'),
              patch.object(native, '_wait_keys_clear'),
              patch('src.estate_live.win32api.GetAsyncKeyState', return_value=0),
              patch('src.daily_flow.key_runtime.hold_keys') as hold):
            native._key_controller = Mock()
            native.activity_keys(('s',), .90, lambda: None)
            hold.assert_called_once()
            self.assertEqual(hold.call_args.args[1:3], (('s',), .90))

    def test_tier_flicker_does_not_drop_move_confirmation(self):
        # 房号已授权后，难度文字在 'I' 和 None 间闪烁不应导致同一移动动作被判不一致
        frames = [scene('door',(1,8),tier) for tier in ('I','I',None,'I')]
        msg, actions = self.simulate(frames+[scene('paid')]*3, count=1)
        self.assertEqual(actions, ['w'])
        self.assertIn('非免费', msg)

    def _run_register_scenario(self, scene_fn, *, config=None, fail_fallback_hover=False):
        now = [0.]
        clicks = []
        infos = []
        window = SimpleNamespace(hwnd=17)
        task = SimpleNamespace(
            config=config or {},
            executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=lambda: scene_fn(now[0]),
            sleep=lambda n: now.__setitem__(0, now[0] + n),
            check_exit_policy=lambda: None,
            info_set=lambda k, v: infos.append((k, v)),
        )
        entries = {
            'register': ('登记入住难度I', (1518, 988)),
            'other_tier': ('登记入住难度III', (1518, 988)),
            'tier': ('选择难度I', (116, 959)),
            'lobby': ('选择辉煌岁月层级', (1235, 981)),
        }
        cards = {
            'c': ('选择催化剂', (960, 512)),
            'cc': ('确认催化剂', (1638, 989)),
        }

        def click_client(label, point, check):
            if fail_fallback_hover and point == hotel.REGISTER_FALLBACK_POINT:
                raise hotel._ChangedBeforeClick
            check()
            clicks.append((round(now[0], 2), label, point))

        native = SimpleNamespace(
            size=(1920, 1080), hwnd_window=window, target=17, point=(0, 0),
            check=lambda: None,
            send_reward_esc=lambda check: None,
            click_client=click_client,
            activity_keys=lambda ks, sec, check, release_when=None: (check(), clicks.append((round(now[0], 2), ks[0], None))),
        )
        with (
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel.hotel_entry, 'entry_action', side_effect=lambda f, *a: entries.get(f[0])),
            patch.object(hotel.hotel_cards, 'cards_action', side_effect=lambda f, *a, **kw: cards.get(f[0])),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: f[1:]),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a: '非免费，停止' if f[0] == 'paid' else None),
        ):
            msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
        return msg, clicks, infos

    def test_register_retries_at_most_twice_with_fallback_point_when_stuck(self):
        msg, clicks, infos = self._run_register_scenario(lambda t: scene('register'))
        reg_clicks = [(t, pt) for t, label, pt in clicks if label == 'hotel_登记入住难度I']
        self.assertEqual(len(reg_clicks), 1 + hotel.REGISTER_MAX_RETRIES)
        self.assertEqual([pt for _, pt in reg_clicks], [
            (1518, 988),
            (1518, 988),
            hotel.REGISTER_FALLBACK_POINT,
        ])
        self.assertGreaterEqual(reg_clicks[1][0] - reg_clicks[0][0], hotel.REGISTER_RETRY_WAIT)
        self.assertGreaterEqual(reg_clicks[2][0] - reg_clicks[1][0], hotel.REGISTER_RETRY_WAIT)
        self.assertIn('已点击并重试登记入住', msg)
        retry_logs = [v for k, v in infos if k == '旅馆重试']
        self.assertEqual(retry_logs, [
            '登记入住难度I 1/2（1518,988）',
            '登记入住难度I 2/2（1558,988）',
        ])

    def test_register_fallback_hover_change_falls_back_to_primary_point(self):
        msg, clicks, _ = self._run_register_scenario(lambda t: scene('register'), fail_fallback_hover=True)
        reg_clicks = [pt for _, label, pt in clicks if label == 'hotel_登记入住难度I']
        self.assertEqual(reg_clicks, [(1518, 988), (1518, 988), (1518, 988)])
        self.assertIn('已点击并重试登记入住', msg)

    def test_register_never_retries_on_loading_buff_room_or_mismatched_page(self):
        cases = {
            'loading': lambda t: scene('register') if t < 1 else scene('unknown'),
            'short_wait_then_room': lambda t: scene('register') if t < 4 else scene('paid', (1, 12), 'I'),
            'buff_after_wait': lambda t: scene('register') if t < 1 else (scene('c') if t < 10 else scene('paid', (1, 12), 'I')),
            'wrong_tier': lambda t: scene('register') if t < 1 else scene('other_tier'),
            'lobby': lambda t: scene('register') if t < 1 else scene('lobby'),
            'switch_tier': lambda t: scene('register') if t < 1 else scene('tier'),
        }
        for name, fn in cases.items():
            with self.subTest(case=name):
                _, clicks, _ = self._run_register_scenario(fn)
                reg_clicks = [label for _, label, _ in clicks if label == 'hotel_登记入住难度I']
                self.assertEqual(reg_clicks, ['hotel_登记入住难度I'])

    def test_register_retries_once_then_enters_room_without_extra_click(self):
        def fn(t):
            if t < 7.0:
                return scene('register')
            return scene('paid', (1, 12), 'I')

        msg, clicks, _ = self._run_register_scenario(fn)
        reg_clicks = [(t, pt) for t, label, pt in clicks if label == 'hotel_登记入住难度I']
        self.assertEqual(len(reg_clicks), 2)
        self.assertIn('非免费', msg)

    def test_register_retry_requires_roster_not_submitted(self):
        now = [0.]
        clicks = []
        window = SimpleNamespace(hwnd=17)
        team = hotel.hotel_roster.TeamState(active='cinderella', members=('cinderella', 'tinsley', None, None), source='hotel_slots', confidence=1.0)
        task = SimpleNamespace(
            config={},
            executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=lambda: scene('roster_done') if now[0] < 1.0 else scene('register'),
            sleep=lambda n: now.__setitem__(0, now[0] + n),
            check_exit_policy=lambda: None,
            info_set=Mock(),
        )
        native = SimpleNamespace(
            size=(1920, 1080), hwnd_window=window, target=17, point=(0, 0),
            check=lambda: None,
            send_reward_esc=lambda check: None,
            click_client=lambda label, pt, check: (check(), clicks.append(label)),
            activity_keys=lambda ks, sec, check, release_when=None: None,
        )
        with (
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel.hotel_roster, 'roster_action', side_effect=lambda f, *a, **kw:
                         hotel.hotel_roster.RosterDecision(True, 'register', ('选人登记入住', (1715, 988)), team=team, reason='完成')
                         if f[0] == 'roster_done' else None),
            patch.object(hotel.hotel_entry, 'entry_action', side_effect=lambda f, *a:
                         ('登记入住难度I', (1518, 988)) if f[0] == 'register' else None),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: f[1:]),
            patch.object(hotel.hotel_special, 'stop_reason', return_value=None),
        ):
            msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
        self.assertEqual(clicks, ['hotel_选人登记入住'])
        self.assertIn('未重复提交', msg)

    def test_catalyst_reforge_fires_after_provisional_combat_entry(self):
        # 进门没读到新房号就直接开打（run.door_walked 与 run.provisional 仍为 True），
        # 战后弹出「催化剂重塑」，必须正常按 F 确认而不是被 door_walked/provisional 拦住直到超时。
        special = hotel.hotel_special
        with patch.object(special, 'catalyst_reforge_action', side_effect=lambda f,*a:
                          special.CATALYST_REFORGE if f[0]=='reforge' else None):
            msg, actions = self.simulate([scene('door',(2,12),'I'), scene('battle'), scene('reforge'), scene('paid')])
        self.assertEqual(actions, ['w','combat','f'])
        self.assertIn('非免费', msg)
