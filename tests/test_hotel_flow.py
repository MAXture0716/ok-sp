import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.daily_flow.modules import hotel
from src.daily_flow.modules.hotel_door import parse_progress
from src.daily_flow.modules.hotel_progress import HotelProgress


def scene(kind, progress=None, tier=None):
    return (kind, progress, tier)


class HotelFlowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(hotel.fight_icon, 'visible', return_value=False))

    def simulate(self, scenes, *, count=5, lose_on_move=False, config=None, enable_step_turn=False, battle_result="返回观察", courtesy_slot=2, screenshot=None,
                 evidence=lambda f, *a: f[1:]):
        frames = iter(frame for stage in scenes for frame in [stage] * count)
        now = [0]
        actions = []
        window = SimpleNamespace(hwnd=17)
        task = SimpleNamespace(
            config=config or {}, executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=lambda: next(frames, scene('unknown')),
            sleep=lambda n: now.__setitem__(0, now[0]+n),
            check_exit_policy=lambda: None, info_set=Mock(),
        )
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
            if keys in (('w','a'), ('w','d')):
                self.assertLessEqual(seconds, .12)
            record(keys if len(keys)>1 else keys[0], check)

        native = SimpleNamespace(size=(1920,1080), hwnd_window=window, target=17, check=check,
                                 send_reward_esc=lambda check: record('esc',check),
                                  hotel_scroll=lambda check,n,verify:record(('scroll',n),check) or n,
                                 click_client=lambda label,point,check:record(label,check),
                                  activity_keys=keys,
                                 hotel_turn=lambda direction,check:record(direction,check) or 'turned')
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
        battle = Mock(side_effect=lambda *a, **kw: actions.append('combat') or battle_result)
        patches = [
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda frame,*a,**kw:frame)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel.battle_mode, 'available', return_value=True),
            patch.object(hotel.battle_mode, 'ensure_simple'),
            patch.object(hotel.battle_mode, 'classify', return_value=('in_combat',None)),
            patch.object(hotel.hotel_entry, 'entry_action', side_effect=lambda f,*a: entries.get(f[0])),
            patch.object(hotel.hotel_entry, 'room_start', side_effect=lambda f,*a: f[0]=='start'),
            patch.object(hotel.hotel_cards, 'cards_action', side_effect=lambda f,*a,**kw: cards.get(f[0])),
            patch.object(hotel.hotel_cards, 'group_names', side_effect=lambda f,t,k:
                         (('火欧珀','猛火油','日出红') if f[0].endswith('2') else ('千层山','猫眼晶','斜长晶'))
                         if k == '催化剂' else (('弹奏竖琴','开幕鸣铳','鸢盾与骑枪') if f[0].endswith('2')
                                             else ('火海流淌','火中锻剑','盾上家徽'))),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=evidence),
            patch.object(hotel.hotel_door, 'room_prompt', side_effect=lambda f,*a,**kw: f[0] in ('door','turn','hook','lost','seen')),
            patch.object(hotel.hotel_door, 'door_action', side_effect=self.direction),
            patch.object(hotel.hotel_door.DoorTrack, 'follow', side_effect=self.direction),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f,*a:
                         hotel.hotel_special.SHOP_PAGE if f[0]=='shop' else
                         '非免费，停止' if f[0]=='paid' else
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
        return {'door':('靠近战斗门','w'), 'turn':('对准战斗门','left_small')}.get(frame[0])

    def test_track_follows_turn_but_never_starts_walk_on_disappearing_prompt(self):
        turn = scene('turn',(1,10),'I')
        door = scene('door',(1,10),'I')
        _, actions = self.simulate([turn]*4+[door]*2+[scene('paid')]*2, count=1)
        self.assertEqual(actions,['left_small','w'])
        _, actions = self.simulate([turn]*4+[door]+[scene('paid')]*2, count=1)
        self.assertEqual(actions,['left_small'])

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
    def test_walking_budget_resets_only_in_new_room(self):
        msg, actions = self.simulate([scene('door',(1,10),'I')]*3)
        self.assertIn('停止移动',msg)
        self.assertEqual(actions,['w','w','w'])
        _, actions = self.simulate([scene('door',(1,10),'I'),scene('door',(2,10),'I')],count=7)
        self.assertEqual(actions,['w']*4)

    def test_resume_requires_two_new_matches_and_rejects_changed_prompt_or_direction(self):
        action = ('靠近战斗门','w')
        now = [0.]
        task = SimpleNamespace(sleep=lambda n: now.__setitem__(0,now[0]+n))
        def resume(frames, reason='取帧超时'):
            track = SimpleNamespace(portal=None,reason='房号、难度或选门提示变化',
                                    follow=Mock(side_effect=frames))
            with patch.object(hotel,'monotonic',side_effect=lambda:now[0]):
                return hotel._reacquire(task, lambda:(object(),None), track, action, reason)
        self.assertTrue(resume([action,action]))
        self.assertFalse(resume([action,None]))
        self.assertFalse(resume([action,('对准战斗门','left_small')]))
        self.assertFalse(resume([], '门标不唯一'))

    def test_highest_carries_verified_tier_across_rooms_and_blocks_conflict(self):
        mode = {'旅馆难度':'最高'}
        msg, actions = self.simulate([scene('hard')]*4 + [scene('start',(1,9),'III'),scene('battle'),
                    scene('door',(1,9),'III'),scene('battle'),scene('start',(2,9),'II')],config=mode)
        self.assertEqual(actions.count('hotel_登记入住难度III'),1)
        self.assertEqual(actions.count('combat'),2)
        self.assertIn('目标难度 III',msg)
        msg, actions = self.simulate([scene('start',(1,9),'III')],config=mode)
        self.assertIn('最高已解锁',msg)
        self.assertEqual(actions,[])

    def test_retry_only_reversible_operations(self):
        msg, actions = self.simulate([scene('tier')]*22+[scene('register')]*8+[scene('lobby')]*3)
        self.assertEqual(actions,['hotel_选择难度I']*4+['hotel_登记入住难度I'])
        self.assertIn('未重复提交',msg)

    def test_opening_free_buffs_before_room_number(self):
        _, actions = self.simulate([scene(k) for k in (
            'register','cc','c','lc','cc','cc','c','cc','l','lc','paid')])
        self.assertEqual(actions, ['hotel_登记入住难度I','hotel_选择催化剂','f','2','f'])

    def test_opening_buff_takeover_then_first_room(self):
        _, actions = self.simulate([scene('c'),scene('cc'),scene('start',(1,8),'I'),
                                    scene('c'),scene('cc'),scene('paid')])
        self.assertEqual(actions, ['hotel_选择催化剂','f','f','hotel_选择催化剂','f'])

    def test_courtesy_slot_shortcut_then_confirm(self):
        for slot in (1,2,3):
            with self.subTest(slot=slot):
                _, actions = self.simulate([scene('start',(2,8),'I'),scene('l'),scene('lc'),scene('paid')],
                                           courtesy_slot=slot)
                self.assertEqual(actions, ['f',str(slot),'f'])

    def test_card_confirmation_requires_own_selection_and_same_kind(self):
        _, act = self.simulate([scene('start',(1,8),'I')] +
                               [scene(k) for k in ('lc', 'cc', 'c', 'lc', 'cc', 'paid')])
        self.assertEqual(act, ['f','hotel_选择催化剂','f'])

    def test_different_free_buff_pages_work_in_either_order(self):
        for sequence, first, second in (
                (('c','cc','l','lc'), '催化剂','礼宾卡'),
                (('l','lc','c','cc'), '礼宾卡','催化剂')):
            with self.subTest(sequence=sequence):
                _, act = self.simulate([scene('start',(2,8),'I')] +
                                       [scene(k) for k in (*sequence, *sequence, 'paid')])
                self.assertEqual(act, ['f', ('2' if first == '礼宾卡' else 'hotel_选择催化剂'), 'f', ('2' if second == '礼宾卡' else 'hotel_选择催化剂'), 'f'])

    def test_missed_confirmation_can_move_on_only_to_new_unselected_kind(self):
        for sequence, first, second in (
                (('c','lc','l','lc'), '催化剂','礼宾卡'),
                (('l','cc','c','cc'), '礼宾卡','催化剂')):
            with self.subTest(sequence=sequence):
                _, act = self.simulate([scene('start',(2,8),'I')] +
                                       [scene(k) for k in (*sequence, 'paid')])
                self.assertEqual(act, ['f',('2' if first == '礼宾卡' else 'hotel_选择催化剂'),('2' if second == '礼宾卡' else 'hotel_选择催化剂'),'f'])

    def test_catalyst_second_group_not_swallowed_or_replayed(self):
        _, act = self.simulate([scene('start',(5,9),'I')] + [scene(k) for k in (
            'c','cc','cc','unknown','c','cc','c2','cc2','c','cc','c2','cc2','paid')])
        self.assertEqual(act, ['f'] + ['hotel_选择催化剂','f']*2)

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
                for kind, count in [('催化剂', 2), ('礼宾卡', 1)]:
                    selected = [i for i, name in enumerate(actions) if name == ('2' if kind == '礼宾卡' else 'hotel_选择催化剂')]
                    self.assertEqual(len(selected), count)
                    self.assertTrue(all(actions[i+1] == 'f' for i in selected))
                self.assertEqual(actions.count('hotel_登记入住难度I'),1)
                self.assertIn('非免费',message)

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
                                    scene('start',room,'I'), scene('door',room,'I'), scene('paid')])
        self.assertEqual(actions, ['esc','w'])
        msg, actions = self.simulate([scene('unknown',room,'I'), scene('shop'), scene('shop')])
        self.assertEqual(actions, ['esc'])
        self.assertIn('未重复按 Esc', msg)

    def test_shop_rechecks_before_escape_and_requires_hotel_on_resume(self):
        with patch.object(hotel.hotel_special,'hotel_shop_identity',return_value=False):
            _, actions = self.simulate([scene('shop')])
            self.assertEqual(actions, [])
        with patch.object(hotel.hotel_special,'hotel_shop_identity',return_value=True):
            _, actions = self.simulate([scene('shop'),scene('door',(4,8),'I'),scene('paid')])
            self.assertEqual(actions,['esc','w'])
            _, actions = self.simulate([scene('shop')]*2+[scene('paid')]*2,count=1)
            self.assertEqual(actions, [])

    def test_left_curtain_only_turns_once_after_card_never_walks(self):
        room = (1,8)
        left = scene('left_edge',room,'I')
        with patch.object(hotel.hotel_door, 'left_curtain',
                          side_effect=lambda f: (336,444) if f[0]=='left_edge' else None):
            _, actions = self.simulate([left, scene('c',room,'I'),scene('cc',room,'I'),
                                        left,left,scene('paid')], enable_step_turn=True)
        self.assertEqual(actions,['hotel_选择催化剂','f',('step',-320)])

    def test_left_edge_survives_prompt_loss_after_card(self):
        room = (5,8)
        def left(frame):
            return (208,343) if frame[0] in ('lost','left_edge') else None
        with patch.object(hotel.hotel_door, 'left_curtain', side_effect=left):
            _, actions = self.simulate([scene('c',room,'I')]*5 + [scene('cc',room,'I')]*5 +
                    [scene('lost',room,'I')]*2 + [scene('left_edge',room,'I')]*6 +
                    [scene('paid')]*3, count=1,enable_step_turn=True)
        self.assertEqual(actions,['hotel_选择催化剂','f',('step',-600)])

    def test_after_courtesy_supply_marker_can_replace_unreadable_prompt(self):
        def direction(frame,*args,track=None,**kwargs):
            if frame[0] != 'supply':
                return None
            if track:
                track.kind, track.x, track.y = '补给门',930,270
                track.door_stage = '首次锁定门标'
            return '靠近补给门', 'w'
        with patch.object(self,'direction',side_effect=direction):
            _, actions = self.simulate([scene('unknown',(3,8),'I'),scene('supply',(3,8),'I'),
                                        scene('l'),scene('lc'),scene('supply',(3,8),'I'), scene('paid')])
        self.assertEqual(actions,['2','f','w'])

    def test_supply_room_bypasses_interaction_and_resumes_after_door(self):
        def direction(frame,*args,track=None,**kwargs):
            if frame[0] == 'door':
                if track:
                    track.kind, track.x, track.y = ('补给门' if frame[1][0]==3 else '战斗门'),950,230
                return '靠近补给门' if frame[1][0]==3 else '靠近战斗门', 'w'
        with patch.object(self,'direction',side_effect=direction):
            _, actions = self.simulate([scene('door',(3,8),'I'), scene('start',(4,8),'I'),
                                        scene('door',(4,8),'I'), scene('start',(5,8),'I')])
        self.assertEqual(actions,['w','w','f'])

    def test_checkout_after_boss_only_once_then_stop(self):
        special = hotel.hotel_special
        def decide(frame,task,**kw):
            return {'blue':('靠近退房离店','checkout_walk'),'check':('退房离店','f')}.get(frame[0])
        with patch.object(special,'checkout_action',side_effect=decide), \
             patch.object(special,'checkout_marker',return_value=(937,292,68)), \
             patch.object(special,'summary_exit',side_effect=lambda f,*a:special.SUMMARY_EXIT if f[0]=='end' else None):
            result,actions=self.simulate([scene('unknown',(8,8),'I'),scene('battle'),
                scene('blue',(8,8),'I'),scene('check',(8,8),'I'),scene('check',(8,8),'I'),
                scene('end'),scene('register')],enable_step_turn=True)
            self.assertEqual(actions,['combat','w','w','f','hotel_退出退房结算'])
            self.assertIn('退出',result)
            _,actions=self.simulate([scene('check',(7,8),'I'),scene('paid')],enable_step_turn=True)
            self.assertEqual(actions,[])

    def test_phone_to_souvenir_then_boss_door(self):
        special = hotel.hotel_special
        event = {'align':('对准事件电话','phone_right'), 'walk':('靠近随机事件','event_step'),
                 'side':('横移靠近电话','phone_d'), 'phone':('电话开启随机事件','f')}
        lines = ['接听','午餐介绍','显示套餐选项','食肉者狂欢','答复','备餐','用餐']
        def dialogue(frame,*args):
            if frame[0] in lines:
                return '电话对白·'+frame[0], (1430,521) if frame[0]=='食肉者狂欢' else (960,1004)
        def boss(frame,*args,track=None,**kw):
            if frame[0]=='door':
                if track:
                    track.kind,track.x,track.y = '首领门',900,230
                return '靠近首领门','w'
        with patch.object(special,'event_target',side_effect=lambda f,t:event.get(f[0])), \
             patch.object(special,'phone_marker',return_value=(200,30)), \
             patch.object(special,'phone_dialogue',side_effect=dialogue), \
             patch.object(self,'direction',side_effect=boss):
            _,actions = self.simulate([scene(k,(7,8),'I') for k in event]+
                [scene(k) for k in lines+['souvenir','souvenir_ok']]+
                [scene('door',(7,8),'I'),scene('paid',(8,8),'I')],enable_step_turn=True)
        self.assertEqual(actions,[('step',500),'w','d','f']+
                         ['hotel_电话对白·'+k for k in lines]+['1','f','w'])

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
        self.assertEqual(actions, ['f'])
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
            msg, act = self.simulate([scene('door',(2,12),'I'),scene('battle',bad,'I')])
            self.assertNotIn('combat',act)
            self.assertIn('房号',msg)

    def test_unverified_hook_sends_no_turn_or_interaction(self):
        msg, actions = self.simulate([scene('hook',(1,12),'I')]*50)
        self.assertEqual(actions, ['right']*hotel.MAX_SCANS)
        self.assertNotIn('f', actions)
        self.assertNotIn('w', actions)
        self.assertIn('停止', msg)

    def test_no_visible_door_scans_then_locks_and_advances(self):
        def direction(frame, *args, track=None, **kwargs):
            if frame[0] == 'seen':
                return None
            if frame[0] == 'door':
                if track is not None and not track.kind:
                    track.kind, track.x, track.y, track.scale = '战斗门', 1100, 300, 1
                    track.template_reads = 0
                return '靠近战斗门', 'w'
        with patch.object(self, 'direction', side_effect=direction):
            msg, actions = self.simulate([scene('seen',(1,8),'I')]*10 +
                                         [scene('door',(1,8),'I')]*4 +
                                         [scene('paid')]*2, count=1)
        self.assertIn('right', actions)
        self.assertEqual(actions[-1], 'w')
        self.assertEqual(actions, ['right','right','w'])
        self.assertIn('非免费', msg)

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

    def test_lost_focus_releases_flow_without_dispatch(self):
        with self.assertRaisesRegex(RuntimeError,'lost focus'):
            self.simulate([scene('unknown')]*3+[scene('door',(1,12),'I')],lose_on_move=True)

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


    def test_midpoint_rechecks_door_corrects_once_and_stops_on_changed_page(self):
        def direction(frame, *args, track=None, **kwargs):
            nonlocal current
            if frame[0] not in ('door','turn'):
                return None
            if track is not None:
                current = track
                track.kind = '战斗门'
            current.y = 200
            current.x = 845 if frame[0] == 'turn' else 876
            return current.direction()

        def walk(native, guard, track, action, seconds, **kwargs):
            durations.append(seconds)
            native.activity_keys(('w',), seconds, guard, release_when=lambda:False)
            return '达到本段时限'

        current = None
        door, turn, stop = scene('door',(2,8),'I'), scene('turn',(2,8),'I'), scene('paid')
        with patch.object(self,'direction',side_effect=direction), patch.object(hotel,'_walk',side_effect=walk):
            durations = []
            _, actions = self.simulate([door]*4+[turn]*3+[door]*2+[stop]*2,count=1,enable_step_turn=True)
            self.assertEqual(durations, [2.,6.])
            self.assertEqual([actions[0],actions[-1]], ['w','w'])
            self.assertEqual(len(actions),3)
            self.assertEqual(actions[1][0], 'step')
            self.assertLess(actions[1][1],0)
            durations.clear()
            _, actions = self.simulate([door]*4+[stop]*2,count=1,enable_step_turn=True)
            self.assertEqual(durations, [2.])
            self.assertEqual(actions,['w'])

    def test_near_door_strafe_then_recheck_and_walk(self):
        def direction(frame, *args, track=None, **kwargs):
            if frame[0] == 'door':
                if track:
                    track.kind, track.x, track.y = '战斗门', 691, 56
                    track.close_approach = True
                return '靠近战斗门','w'

        def portal(track, frame):
            track.x, track.y = (x if not track.side_steps or stuck else 720), 718
            track.portal = (track.x, track.y, 220)
            return track._portal_direction()

        for x, key, stuck in ((625,'a',False),(815,'d',False),(625,'a',True)):
            with self.subTest(x=x, stuck=stuck), patch.object(self, 'direction', side_effect=direction), \
                    patch.object(hotel.hotel_door.DoorTrack,'follow_portal',portal):
                msg, actions = self.simulate([scene('door',(2,8),'I')]*4 +
                                             [scene('lost',(2,8),'I')]*(24 if stuck else 6) +
                                             [scene('paid')]*2, count=1, enable_step_turn=True)
                self.assertEqual(actions, ['w','w',('w',key),('w',key),('w',key)] if stuck else ['w','w'])
                if stuck:
                    self.assertIn('横移后仍未对准', msg)

    def test_walk_through_portal_never_steers(self):
        action = ('靠近战斗门','w')
        track = SimpleNamespace(portal=(663,718,219), x=663, y=718, reason='偏离门洞中线',
                                follow=Mock(side_effect=[action,None]))
        def keys(keys, seconds, guard, release_when):
            self.assertEqual(keys, ('w',))
            self.assertFalse(release_when())
            self.assertTrue(release_when())
        native = SimpleNamespace(activity_keys=keys, hotel_steer=Mock(), capture=Mock(),size=(1920,1080))
        with patch.object(hotel, 'FrameGate'):
            self.assertEqual(hotel._walk(native, lambda:None, track, action, 2.), '偏离门洞中线')
        native.hotel_steer.assert_not_called()

    @staticmethod
    def stalled_walk(native, guard, track, action, seconds, **kw):
        native.activity_keys(('w',), 1.2, guard, release_when=lambda: False)
        track.correct_stall = True
        return '门槛与两侧场景未移动，疑似卡墙'

    def test_failed_crossing_with_visible_door_backs_up_then_enters(self):
        def door(frame, *args, track=None, **kwargs):
            if frame[0] == 'door':
                if track:
                    track.kind, track.x, track.y = '补给门', 720, 700
                    track.portal = (720,700,210)
                    track.close_approach = True
                    track.recovering_lock = False
                return '靠近补给门','w'
        with patch.object(self, 'direction', side_effect=door), patch.object(
                hotel.hotel_door.DoorTrack,'follow_portal',return_value=('靠近补给门','w')):
            msg, actions = self.simulate([scene('door',(3,8),'I')]*9 +
                    [scene('paid')]*3, count=1, enable_step_turn=True)
            self.assertNotIn('s', actions)
            with patch.object(hotel, '_walk', side_effect=self.stalled_walk):
                msg, actions = self.simulate([scene('door',(3,8),'I')]*9 +
                        [scene('paid')]*3, count=1, enable_step_turn=True)
            self.assertEqual(actions[:3], ['w','s','w'])
            self.assertIn('非免费',msg)
            with patch.object(hotel, '_walk', side_effect=self.stalled_walk):
                msg, actions = self.simulate([scene('door',(3,8),'I')]*4 +
                        [scene('lost',(4,8),'I')]*2 + [scene('paid')]*3, count=1, enable_step_turn=True)
            self.assertNotIn('s',actions)

    def test_retreat_checks_side_once_and_does_not_walk_on_a_hint(self):
        def door(frame, *args, track=None, **kwargs):
            if frame[0] == 'door':
                if track:
                    track.kind, track.x, track.y = '补给门', 825, 90
                    track.close_approach = True
                return '靠近补给门','w'
        with patch.object(hotel, '_walk', side_effect=self.stalled_walk), patch.object(self, 'direction', side_effect=door), patch.object(
                hotel.hotel_door.DoorTrack,'follow_portal',return_value=None), patch.object(
                hotel.hotel_door,'displaced_exit_side',return_value='left_small'):
            msg, actions = self.simulate([scene('door',(3,8),'I')]*4 +
                    [scene('lost',(3,8),'I')]*22, count=1, enable_step_turn=True)
            self.assertEqual(actions, ['w','s',('step',-hotel.TURN_FIRST_MAX_STEP)])
            self.assertIn('近门连续丢失',msg)

    def test_logged_close_loss_never_restarts_a_full_scan(self):
        def direction(frame, *args, track=None, **kwargs):
            if frame[0] == 'door':
                if track:
                    track.kind, track.x, track.y = '战斗门', 691, 56
                    track.close_approach = True
                return '靠近战斗门','w'
        with (patch.object(self, 'direction', side_effect=direction),
              patch.object(hotel.hotel_door.DoorTrack,'follow_portal',return_value=None)):
            msg, actions = self.simulate([scene('door',(2,8),'I')]*4 +
                                         [scene('lost',(2,8),'I')]*16, count=1, enable_step_turn=True)
        # 近门连续丢失 2 帧后允许受限短退 S 脱遮复核；不得盲目冲门或转头，最终仍须安全停机。
        self.assertEqual(actions, ['w', 's'])
        self.assertLessEqual(actions.count('s'), hotel.MAX_CLOSE_BACKUPS)
        self.assertTrue(all(a in ('w', 's') for a in actions))
        self.assertIn('近门连续丢失', msg)

    def test_close_loss_backup_s_recovers_memory_and_reenters_portal(self):
        backed_up = [False]
        relocked_with_memory = [False]

        def direction(frame, *args, track=None, **kwargs):
            if frame[0] == 'door':
                if track is not None:
                    track.kind, track.x, track.y = '战斗门', 691, 56
                    track.close_approach = True
                    track.recovering_lock = False
                    track.last_seen_x = 691
                    track.last_seen_kind = '战斗门'
                return '靠近战斗门', 'w'
            if frame[0] == 'lost':
                if track is not None and track.recovering_lock:
                    self.assertEqual((track.last_seen_kind, track.last_seen_x), ('战斗门', 691))
                    backed_up[0] = True
                    track.kind, track.x, track.y = '战斗门', 710, 120
                    track.close_approach = True
                    track.recovering_lock = False
                    relocked_with_memory[0] = True
                    return '靠近战斗门', 'w'
                if backed_up[0]:
                    return '靠近战斗门', 'w'
            return None

        def stall_once(native, guard, track, action, seconds, **kw):
            if not backed_up[0]:
                return self.stalled_walk(native, guard, track, action, seconds, **kw)
            native.activity_keys(('w',), .6, guard, release_when=lambda: False)
            return '房号、难度或选门提示变化'

        with (patch.object(hotel, '_walk', side_effect=stall_once),
              patch.object(self, 'direction', side_effect=direction),
              patch.object(hotel.hotel_door.DoorTrack, 'follow_portal', return_value=None)):
            msg, actions = self.simulate(
                [scene('door', (2, 8), 'I')] * 4 +
                [scene('lost', (2, 8), 'I')] * 8 +
                [scene('paid')] * 4,
                count=1, enable_step_turn=True,
            )
        self.assertEqual(actions, ['w', 's', 'w'])
        self.assertTrue(backed_up[0])
        self.assertTrue(relocked_with_memory[0])
        self.assertIn('非免费', msg)

    def test_old_centered_portal_cannot_trigger_blind_nudge_or_backup(self):
        def direction(frame, *args, track=None, **kwargs):
            if frame[0] == 'door' and track is not None:
                track.kind, track.x, track.y = '战斗门', 720, 680
                track.close_approach = True
                track.portal = (720, 680, 220)
                track.last_portal = (720, 680, 220)
                return '靠近战斗门', 'w'
            return None
        with (patch.object(self, 'direction', side_effect=direction),
              patch.object(hotel.hotel_door.DoorTrack, 'follow_portal', side_effect=lambda f: ('靠近战斗门','w') if f[0]=='door' else None)):
            msg, actions = self.simulate(
                [scene('door', (2, 8), 'I')] * 4 +
                [scene('lost', (2, 8), 'I')] * 20,
                count=1, enable_step_turn=True,
            )
        # 允许受限短退 S 拉开视距重新观察，但不得盲目短冲 W，最终仍须安全停机。
        self.assertEqual(actions, ['w', 's'])
        self.assertLessEqual(actions.count('s'), hotel.MAX_CLOSE_BACKUPS)
        self.assertIn('近门连续丢失', msg)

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

    def test_lost_door_search_turns_twice_then_waits_for_actual_recovery(self):
        def direction(frame, *args, track=None, **kwargs):
            if frame[0] == 'seen' and track:
                track.kind, track.x, track.y = '战斗门', 834, 133
            if frame[0] == 'door':
                return '靠近战斗门', 'w'
        with patch.object(self, 'direction', side_effect=direction):
            _, actions = self.simulate([scene('seen',(1,8),'I')] +
                                       [scene('lost',(1,8),'I')]*12 +
                                       [scene('door',(1,8),'I'),scene('paid')])
        self.assertEqual(actions, ['left_small','left_small','w'])

    def test_stale_transition_lock_resets_and_relocks_visible_door(self):
        seen_tracks = []
        relocked = False

        def direction(frame, *args, track=None, **kwargs):
            nonlocal relocked
            if frame[0] == 'seen':
                seen_tracks.append(track)
                track.kind, track.x, track.y, track.scale = '战斗门', 1100, 300, 1
                track.template_reads = 0
                track.block_search = True
                track.door_counts = (1, 0)
                track.door_stage = '只看到其他门，原锁定门不在局部'
                return None
            if frame[0] == 'door':
                if track is not None:
                    seen_tracks.append(track)
                if track is not None and not track.kind:
                    relocked = True
                    track.kind, track.x, track.y, track.scale = '战斗门', 1100, 300, 1
                    track.template_reads = 0
                return '靠近战斗门', 'w'
        with patch.object(self, 'direction', side_effect=direction):
            msg, actions = self.simulate(
                [scene('seen',(1,8),'I')]*5 + [scene('door',(1,8),'I')]*4 +
                [scene('paid')]*2, count=1)
        self.assertEqual(actions, ['w'])
        self.assertEqual(len({id(t) for t in seen_tracks}), 2)
        self.assertTrue(relocked)
        self.assertIn('非免费', msg)

    def test_walk_then_marker_mismatch_relocks_and_resumes_advance(self):
        for stage in ('门标失配', '门标图案未确认'):
            with self.subTest(stage=stage):
                seen_tracks = []
                relocked = False

                def direction(frame, *args, track=None, **kwargs):
                    nonlocal relocked
                    if frame[0] == 'seen':
                        seen_tracks.append(track)
                        track.block_search = True
                        track.door_counts = (1, 0)
                        track.door_stage = stage
                        return None
                    if frame[0] == 'door':
                        if track is not None:
                            seen_tracks.append(track)
                        if track is not None and not track.kind:
                            if len({id(t) for t in seen_tracks}) > 1:
                                relocked = True
                            track.kind, track.x, track.y, track.scale = '战斗门', 960, 256, 1
                            track.template_reads = 0
                        return '靠近战斗门', 'w'
                    return None

                with patch.object(self, 'direction', side_effect=direction):
                    msg, actions = self.simulate(
                        [scene('door',(1,8),'I')]*4 +
                        [scene('seen',(1,8),'I')]*4 +
                        [scene('door',(1,8),'I')]*3 +
                        [scene('paid')]*2, count=1)
                self.assertEqual(actions, ['w', 'w'])
                self.assertEqual(len({id(t) for t in seen_tracks}), 2)
                self.assertTrue(relocked)
                self.assertIn('非免费', msg)

    def test_turn_controller_calibrates_gain_and_damps_overshoot(self):
        ctrl = hotel._TurnController()
        # 未校准首转受限于安全探针上限 TURN_FIRST_MAX_STEP (350)
        self.assertEqual(ctrl.compute_step(-600), -hotel.TURN_FIRST_MAX_STEP)
        # 实机标定：左转 -200 鼠标单位使门标右移 +84px -> measured = 0.42，平滑到 ~0.38
        ctrl.observe(678, 762, -200)
        self.assertTrue(ctrl.calibrated)
        self.assertAlmostEqual(ctrl.px_per_unit, 0.38, places=2)
        # 校准后允许更大步长快速收敛，且过冲时自动降低阻尼幅度
        normal = abs(ctrl.compute_step(-280))
        damped = abs(ctrl.compute_step(-280, overshot=True))
        self.assertGreater(normal, hotel.TURN_FIRST_MAX_STEP)
        self.assertLess(damped, normal)
        # 同向漂移或极小位移不污染增益
        ctrl.observe(762, 700, -200)
        ctrl.observe(762, 768, -200)
        self.assertAlmostEqual(ctrl.px_per_unit, 0.38, places=2)
        # 扫视步长随灵敏度自适应
        self.assertEqual(ctrl.scan_step(), round(hotel.SCAN_SHIFT_PX / ctrl.px_per_unit))
        ctrl.observe(960, 760, 200)  # measured=1.0 -> smoothed ~0.69
        self.assertLess(ctrl.scan_step(), 800)

    def test_step_turn_scans_continuously_stops_on_door_and_aligns_to_walk(self):
        door_x = [None]
        active_track = [None]

        def direction(frame, *args, track=None, **kwargs):
            if track is not None:
                active_track[0] = track
            if frame[0] == 'seen':
                if track is not None:
                    track.door_counts = (0, 0)
                return None
            if frame[0] == 'door_right':
                t = track if track is not None else active_track[0]
                if t is not None:
                    if not t.kind:
                        t.kind, t.x, t.y, t.scale = '战斗门', 1260, 260, 1
                        t.template_reads = 0
                        door_x[0] = 1260
                    t.door_counts = (1, 0)
                    t.x = door_x[0]
                return t.direction()
            return None

        def step_side_effect(step, check):
            check()
            if door_x[0] is not None:
                door_x[0] -= round(step * 0.42)
            return 'turned'

        with patch.object(self, 'direction', side_effect=direction):
            frames = (
                [scene('seen', (1, 8), 'I')] * 5 +      # 2帧确认房号 + 2帧miss触发扫视 + 1帧扫视未见门
                [scene('door_right', (1, 8), 'I')] * 10 +  # 第2步扫视见门停扫 -> 比例对准 -> 无缝按 W
                [scene('paid')] * 2
            )
            now = [0]
            actions = []
            window = SimpleNamespace(hwnd=17)
            it = iter(frames)
            task = SimpleNamespace(
                config={}, executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
                next_frame=lambda: next(it, scene('paid')),
                sleep=lambda n: now.__setitem__(0, now[0]+n),
                check_exit_policy=lambda: None, info_set=Mock(),
            )
            def keys(k, seconds, check, release_when=None):
                check()
                task.sleep(seconds)
                actions.append(k[0])
            def step_turn(step, check):
                res = step_side_effect(step, check)
                actions.append(('step', step))
                return res
            native = SimpleNamespace(
                size=(1920, 1080), hwnd_window=window, target=17, check=lambda: None,
                send_reward_esc=lambda check: None,
                hotel_scroll=lambda check, n, verify: n,
                click_client=lambda label, point, check: None,
                activity_keys=keys,
                hotel_turn=lambda d, check: actions.append(d) or 'turned',
                hotel_turn_step=step_turn,
            )
            patches = [
                patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
                patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
                patch.object(hotel, 'check_key_runtime'),
                patch.object(hotel.battle_mode, 'available', return_value=True),
                patch.object(hotel.battle_mode, 'ensure_simple'),
                patch.object(hotel.battle_mode, 'classify', return_value=('in_combat', None)),
                patch.object(hotel.hotel_entry, 'entry_action', return_value=None),
                patch.object(hotel.hotel_entry, 'room_start', return_value=False),
                patch.object(hotel.hotel_cards, 'cards_action', return_value=None),
                patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: f[1:]),
                patch.object(hotel.hotel_door, 'room_prompt', side_effect=lambda f, *a, **kw: f[0] in ('seen', 'door_right')),
                patch.object(hotel.hotel_door, 'door_action', side_effect=direction),
                patch.object(hotel.hotel_door.DoorTrack, 'follow', side_effect=direction),
                patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a: '非免费，停止' if f[0] == 'paid' else None),
                patch.object(hotel.combat, 'Player', return_value=SimpleNamespace(step=lambda f, *a: {'page': 'unknown'})),
            ]
            for p in patches:
                p.start()
            try:
                msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
            finally:
                for p in reversed(patches):
                    p.stop()
        # 先有2次大步幅连续扫视(1500)，见门即停，随后比例对准到右越肩补偿目标x(~886±55)并直接按 'w'
        step_vals = [a[1] for a in actions if isinstance(a, tuple) and a[0] == 'step']
        self.assertGreaterEqual(len(step_vals), 3)
        self.assertEqual(step_vals[:2], [hotel.SCAN_MAX_STEP, hotel.SCAN_MAX_STEP])
        self.assertTrue(all(0 < v <= hotel.TURN_MAX_STEP for v in step_vals[2:]))
        self.assertEqual(actions[-1], 'w')
        expected_aim = hotel.hotel_door.aim_x_for(260)
        self.assertLessEqual(abs(door_x[0] - expected_aim), hotel.TURN_CENTER_PX)
        self.assertIn('非免费', msg)

    def test_step_turn_scan_retries_transient_missing_room_ocr(self):
        def run_case(miss_count):
            scan_calls = [0]
            seen_after_scan = [0]
            actions = []
            now = [0.]
            window = SimpleNamespace(hwnd=17)

            def direction(frame, *args, track=None, **kwargs):
                if track is not None:
                    track.door_counts = (0, 0)
                return None

            def fake_evidence(frame, *args):
                return frame[1:]

            frames = (
                [scene('seen', (1, 8), 'I')] * 4 +      # 确认房号并触发扫视
                [scene('seen', None, None)] * miss_count +  # 扫视后瞬时/连续漏读房号
                [scene('seen', (1, 8), 'I')] * 1 +      # 恢复后继续扫视
                [scene('paid')] * 2
            )
            it = iter(frames)
            task = SimpleNamespace(
                config={}, executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
                next_frame=lambda: next(it, scene('paid')),
                sleep=lambda n: now.__setitem__(0, now[0] + n),
                check_exit_policy=lambda: None, info_set=Mock(),
            )
            def step_turn(step, check):
                check()
                scan_calls[0] += 1
                actions.append(('step', step))
                return 'turned'
            native = SimpleNamespace(
                size=(1920, 1080), hwnd_window=window, target=17, check=lambda: None,
                send_reward_esc=lambda check: None,
                hotel_scroll=lambda check, n, verify: n,
                click_client=lambda label, point, check: None,
                activity_keys=lambda k, s, check, release_when=None: actions.append(k[0]),
                hotel_turn=lambda d, check: actions.append(d) or 'turned',
                hotel_turn_step=step_turn,
            )
            patches = [
                patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
                patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
                patch.object(hotel, 'check_key_runtime'),
                patch.object(hotel.battle_mode, 'available', return_value=True),
                patch.object(hotel.battle_mode, 'ensure_simple'),
                patch.object(hotel.battle_mode, 'classify', return_value=('in_combat', None)),
                patch.object(hotel.hotel_entry, 'entry_action', return_value=None),
                patch.object(hotel.hotel_entry, 'room_start', return_value=False),
                patch.object(hotel.hotel_cards, 'cards_action', return_value=None),
                patch.object(hotel.hotel_door, 'room_evidence', side_effect=fake_evidence),
                patch.object(hotel.hotel_door, 'room_prompt', side_effect=lambda f, *a, **kw: f[0] == 'seen' and f[1] is not None),
                patch.object(hotel.hotel_door, 'door_action', side_effect=direction),
                patch.object(hotel.hotel_door.DoorTrack, 'follow', side_effect=direction),
                patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a: '非免费，停止' if f[0] == 'paid' else None),
                patch.object(hotel.combat, 'Player', return_value=SimpleNamespace(step=lambda f, *a: {'page': 'unknown'})),
            ]
            for p in patches:
                p.start()
            try:
                msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
            finally:
                for p in reversed(patches):
                    p.stop()
            return msg, [a for a in actions if isinstance(a, tuple) and a[0] == 'step']

        # 单帧或双帧漏读：重试后恢复并继续扫视
        msg1, steps1 = run_case(1)
        self.assertIn('非免费', msg1)
        self.assertGreaterEqual(len(steps1), 2)
        # 连续 3 帧漏读：仍然安全退出扫视循环（只扫 1 步）
        msg3, steps3 = run_case(3)
        self.assertIn('非免费', msg3)
        self.assertEqual(len(steps3), 1)

    def test_tier_flicker_does_not_drop_move_confirmation(self):
        # 房号已授权后，难度文字在 'I' 和 None 间闪烁不应导致同一移动动作被判不一致
        frames = [
            scene('door', (1, 8), 'I'),
            scene('door', (1, 8), 'I'),
            scene('door', (1, 8), None),
            scene('door', (1, 8), 'I'),
            scene('paid'),
            scene('paid'),
        ]
        msg, actions = self.simulate(frames, count=1)
        self.assertEqual(actions, ['w'])
        self.assertIn('非免费', msg)

    def test_wrong_door_backup_s_unlocks_after_three_frames_and_enters_new_door(self):
        rejected_tracks = []
        seen_tracks = []
        active_track = [None]
        walk_count = [0]

        def direction(frame, *args, track=None, **kwargs):
            if track is not None:
                active_track[0] = track
                seen_tracks.append(track)
            t = track if track is not None else active_track[0]
            if frame[0] == 'door' and t is not None:
                t.kind, t.x, t.y = '补给门', 825, 90
                t.close_approach = True
                t.door_counts = (0, 1)
                t.other_counts = (0, 0)
                t.door_stage = '首次锁定门标'
                return '靠近补给门', 'w'
            if frame[0] == 'lost' and t is not None:
                t.door_counts = t.other_counts = (0, 0)
                return None
            if frame[0] == 'seen' and t is not None:
                if t.recovering_lock:
                    rejected_tracks.append(t)
                    t.block_search = True
                    t.door_counts = (1, 0)
                    t.other_counts = (0, 0)
                    t.door_stage = '退后未确认原门，拒绝改选其他门'
                    return None
                t.kind, t.x, t.y = '战斗门', 792, 150
                t.close_approach = False
                t.block_search = False
                t.door_counts = (1, 0)
                t.other_counts = (0, 0)
                t.door_stage = '首次锁定门标'
                return '靠近战斗门', 'w'
            return None

        def walk_once_stalled(native, guard, track, action, seconds, **kw):
            walk_count[0] += 1
            if walk_count[0] == 1:
                return self.stalled_walk(native, guard, track, action, seconds, **kw)
            native.activity_keys(('w',), seconds, guard, release_when=lambda: False)
            return '房号、难度或选门提示变化'

        with (patch.object(hotel, '_walk', side_effect=walk_once_stalled),
              patch.object(self, 'direction', side_effect=direction),
              patch.object(hotel.hotel_door.DoorTrack, 'follow_portal', return_value=None)):
            msg, actions = self.simulate(
                [scene('door', (2, 8), 'I')] * 4 +
                [scene('lost', (2, 8), 'I')] * 4 +
                [scene('seen', (2, 8), 'I')] * 6 +
                [scene('start', (3, 8), 'I')] * 6 +
                [scene('paid')] * 2,
                count=1, enable_step_turn=True,
            )
        self.assertEqual(actions, ['w', 's', 'w', 'f'])
        self.assertEqual(len(rejected_tracks), 3)
        self.assertGreaterEqual(len({id(t) for t in seen_tracks}), 2)
        self.assertFalse(seen_tracks[-1].recovering_lock)
        self.assertIn('非免费', msg)

    def test_post_backup_displaced_side_doorway_recovers_and_enters_room(self):
        portal_x = [777]
        slid = [False]
        backed_up = [False]
        turned_once = [False]
        active_track = [None]

        def follow_portal(track, frame):
            if portal_x[0] is None:
                track.reason = '近门不再可见'
                return None
            track.kind = track.kind or '光幕'
            track.portal = (portal_x[0], 610, 340)
            track.x, track.y = portal_x[0], 610
            track.close_approach = True
            track.recovering_lock = False
            track.reason = ''
            return hotel.hotel_door.DoorTrack._portal_direction(track)

        def direction(frame, *args, track=None, **kwargs):
            if track is not None:
                active_track[0] = track
            t = track if track is not None else active_track[0]
            if frame[0] == 'door' and t is not None:
                t.kind, t.x, t.y = '战斗门', 777, 57
                t.close_approach = True
                t.portal = (777, 610, 220)
                t.door_counts = (1, 0)
                t.other_counts = (0, 0)
                t.door_stage = '首次锁定门标'
                return '靠近战斗门', 'w'
            if frame[0] == 'lost' and t is not None:
                t.door_counts = (0, 0)
                t.other_counts = (0, 0)
                if t.recovering_lock and t.checked_side and portal_x[0] is not None:
                    t.kind = '光幕'
                    t.portal = (portal_x[0], 610, 340)
                    t.x, t.y = portal_x[0], 610
                    t.close_approach = True
                    t.recovering_lock = False
                    t.door_stage = '选门页唯一近景光幕'
                    return follow_portal(t, frame)
                if t.kind == '光幕' and t.portal:
                    return follow_portal(t, frame)
            return None

        def walk_lose_then_enter(native, guard, track, action, seconds, **kw):
            native.activity_keys(('w',), min(seconds, 1.35), guard, release_when=lambda: False)
            if not slid[0]:
                slid[0] = True
                portal_x[0] = None
                return '近门不再可见'
            return '房号、难度或选门提示变化'

        def wrap_simulate():
            frames = (
                [scene('door', (2, 8), 'I')] * 4 +
                [scene('lost', (2, 8), 'I')] * 13 +
                [scene('start', (3, 8), 'I')] * 4 +
                [scene('paid')] * 2
            )
            it = iter(frames)
            now = [0]
            actions = []
            window = SimpleNamespace(hwnd=17)
            task = SimpleNamespace(
                config={}, executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
                next_frame=lambda: next(it, scene('paid')),
                sleep=lambda n: now.__setitem__(0, now[0] + n),
                check_exit_policy=lambda: None, info_set=Mock(),
            )
            def keys(k, seconds, check, release_when=None):
                check()
                if k == ('w',):
                    task.sleep(seconds)
                if k == ('s',):
                    backed_up[0] = True
                    portal_x[0] = 310
                actions.append(k if len(k) > 1 else k[0])
            def step_turn(step, check):
                check()
                actions.append(('step', step))
                if backed_up[0] and portal_x[0] is not None:
                    if not turned_once[0]:
                        turned_once[0] = True
                        portal_x[0] = 450
                    else:
                        portal_x[0] -= round(step * 0.42)
                return 'turned'
            native = SimpleNamespace(
                size=(1920, 1080), hwnd_window=window, target=17, check=lambda: None,
                send_reward_esc=lambda check: None,
                hotel_scroll=lambda check, n, verify: n,
                click_client=lambda label, point, check: None,
                activity_keys=keys,
                hotel_turn=lambda d, check: actions.append(d) or 'turned',
                hotel_turn_step=step_turn,
            )
            patches = [
                patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
                patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
                patch.object(hotel, 'check_key_runtime'),
                patch.object(hotel, '_walk', side_effect=walk_lose_then_enter),
                patch.object(hotel.battle_mode, 'available', return_value=True),
                patch.object(hotel.battle_mode, 'ensure_simple'),
                patch.object(hotel.battle_mode, 'classify', return_value=('in_combat', None)),
                patch.object(hotel.hotel_entry, 'entry_action', return_value=None),
                patch.object(hotel.hotel_entry, 'room_start', side_effect=lambda f, *a: f[0] == 'start'),
                patch.object(hotel.hotel_cards, 'cards_action', return_value=None),
                patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: f[1:]),
                patch.object(hotel.hotel_door, 'room_prompt', side_effect=lambda f, *a, **kw: f[0] in ('door', 'lost')),
                patch.object(hotel.hotel_door, 'door_action', side_effect=direction),
                patch.object(hotel.hotel_door.DoorTrack, 'follow', side_effect=direction),
                patch.object(hotel.hotel_door.DoorTrack, 'follow_portal', follow_portal),
                patch.object(hotel.hotel_door, 'displaced_exit_side',
                             side_effect=lambda f: 'left_small' if backed_up[0] and f[0] == 'lost' else None),
                patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a: '非免费，停止' if f[0] == 'paid' else None),
                patch.object(hotel.combat, 'Player', return_value=SimpleNamespace(step=lambda f, *a: {'page': 'unknown'})),
            ]
            for p in patches:
                p.start()
            try:
                msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
            finally:
                for p in reversed(patches):
                    p.stop()
            return msg, actions

        msg, actions = wrap_simulate()
        step_actions = [a for a in actions if isinstance(a, tuple) and a[0] == 'step']
        self.assertEqual(actions[:2], ['w', 's'])
        self.assertGreaterEqual(len(step_actions), 2)
        self.assertEqual(step_actions[0], ('step', -hotel.TURN_FIRST_MAX_STEP))
        self.assertTrue(all(v < 0 for _, v in step_actions))
        self.assertEqual(actions[-2:], ['w', 'f'])
        self.assertIn('非免费', msg)

    def test_close_approach_without_recovering_lock_still_checks_displaced_exit_side(self):
        slid = [False]
        active_track = [None]

        def direction(frame, *args, track=None, **kwargs):
            if track is not None:
                active_track[0] = track
            t = track if track is not None else active_track[0]
            if frame[0] == 'door' and t is not None:
                if t.correct_stall:
                    return None
                t.kind, t.x, t.y = '补给门', 825, 90
                t.close_approach = True
                return '靠近补给门', 'w'
            if frame[0] == 'turn' and t is not None:
                if t.correct_stall:
                    return None
                t.kind, t.x, t.y = '补给门', 720, 657
                t.portal = (720, 657, 220)
                t.close_approach = True
                t.recovering_lock = False
                return '靠近补给门', 'w'
            if frame[0] == 'lost' and t is not None:
                t.door_counts = t.other_counts = (0, 0)
                return None
            if frame[0] == 'seen' and t is not None:
                if t.side_steps:
                    slid[0] = True
                    return None
                t.kind, t.x, t.y = '补给门', 815, 657
                t.portal = (815, 657, 220)
                t.close_approach = True
                t.recovering_lock = False
                return '横移对准门洞', 'd'
            return None

        def follow_portal(track, frame):
            if frame[0] == 'turn' and not track.correct_stall:
                return '靠近补给门', 'w'
            if frame[0] == 'seen' and not track.side_steps:
                return '横移对准门洞', 'd'
            if frame[0] == 'lost' and track.side_steps:
                slid[0] = True
            return None

        def walk_forward_or_side(native, guard, track, action, seconds, **kw):
            side = kw.get('side')
            if side:
                native.activity_keys(('w', side), .09, guard, release_when=lambda: False)
                slid[0] = True
                return '达到本段时限'
            return self.stalled_walk(native, guard, track, action, seconds, **kw)

        with (patch.object(hotel, '_walk', side_effect=walk_forward_or_side),
              patch.object(self, 'direction', side_effect=direction),
              patch.object(hotel.hotel_door.DoorTrack, 'follow_portal', follow_portal),
              patch.object(hotel.hotel_door, 'displaced_exit_side',
                           side_effect=lambda f: 'left_small' if slid[0] and f[0] == 'lost' else None)):
            msg, actions = self.simulate(
                [scene('door', (3, 8), 'I')] * 4 +
                [scene('lost', (3, 8), 'I')] * 2 +
                [scene('turn', (3, 8), 'I')] * 3 +
                [scene('lost', (3, 8), 'I')] * 2 +
                [scene('seen', (3, 8), 'I')] * 3 +
                [scene('lost', (3, 8), 'I')] * 18,
                count=1, enable_step_turn=True,
            )
        self.assertEqual(actions, ['w', 's', 'w', 's', ('w', 'd'), ('step', -hotel.TURN_FIRST_MAX_STEP)])
        self.assertIn('近门连续丢失', msg)

    @staticmethod
    def _make_hotel_frame(marker_pos=None):
        import cv2
        import numpy as np
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[150:180, 60:90:4] = 220
        frame[245:270, 60:260:5] = 205
        frame[295:320, 80:300:6] = 215
        if marker_pos is not None:
            x, y = marker_pos
            frame[y - 40:y - 20, x - 20:x] = 220
            frame[y - 40:y - 20, x:x + 20] = (50, 50, 180)
            cv2.putText(frame, 'AB', (x - 17, y + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
        return frame

    def test_post_backup_portal_turn_over_150px_recovers_without_stalling(self):
        for ocr_reappears in (False, True):
            with self.subTest(ocr_reappears=ocr_reappears):
                state = {'phase': 'init', 'portal_x': 777, 'steps': 0}
                now = [0.]
                actions = []
                window = SimpleNamespace(hwnd=17)
                init_frame = self._make_hotel_frame((777, 150))
                blank_frame = self._make_hotel_frame()

                def current_frame():
                    state['steps'] += 1
                    if state['steps'] > 80:
                        return blank_frame
                    if state['phase'] == 'init':
                        return init_frame
                    if state['phase'] == 'jumped' and ocr_reappears:
                        return self._make_hotel_frame((state['portal_x'], 150))
                    return blank_frame

                task = SimpleNamespace(
                    config={}, executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
                    next_frame=current_frame,
                    sleep=lambda n: now.__setitem__(0, now[0] + n),
                    check_exit_policy=lambda: None, info_set=Mock(), ocr=Mock(return_value=[]),
                )

                def keys(k, seconds, check, release_when=None):
                    check()
                    if k == ('w',):
                        task.sleep(seconds)
                    if k == ('s',):
                        state['phase'] = 'backed_up'
                        state['portal_x'] = 310
                    if k == ('f',) and state['phase'] == 'next_room':
                        state['phase'] = 'paid'
                    actions.append(k if len(k) > 1 else k[0])

                def step_turn(step, check):
                    check()
                    actions.append(('step', step))
                    if state['phase'] == 'backed_up':
                        state['phase'] = 'side_portal'
                        state['portal_x'] = 518
                    elif state['phase'] == 'side_portal' and step < 0:
                        state['phase'] = 'jumped'
                        state['portal_x'] = 684
                    elif state['phase'] == 'jumped':
                        state['portal_x'] -= round(step * 0.42)
                    return 'turned'

                def fake_walk(native, guard, track, action, seconds, **kw):
                    native.activity_keys(('w',), min(seconds, 1.35), guard, release_when=lambda: False)
                    if state['phase'] == 'init':
                        state['phase'] = 'lost'
                        state['portal_x'] = None
                        return '近门不再可见'
                    state['phase'] = 'next_room'
                    return '房号、难度或选门提示变化'

                def fake_read_doors(frame, task_arg, left, top, right, groups, **kw):
                    if state['phase'] == 'init' and left <= 777 <= right and not groups['战斗门']:
                        groups['战斗门'].append((777, 150))
                    elif state['phase'] == 'jumped' and ocr_reappears and left <= state['portal_x'] <= right and not groups['战斗门']:
                        groups['战斗门'].append((state['portal_x'], 150))

                def fake_portal(frame, *, threshold=False, after_side=False):
                    if state['phase'] == 'init':
                        return (777, 610, 220)
                    if state['phase'] in ('side_portal', 'jumped') and state['portal_x'] is not None:
                        return (state['portal_x'], 610, 340)
                    return None

                native = SimpleNamespace(
                    size=(1920, 1080), hwnd_window=window, target=17, check=lambda: None,
                    send_reward_esc=lambda check: None,
                    hotel_scroll=lambda check, n, verify: n,
                    click_client=lambda label, point, check: None,
                    activity_keys=keys,
                    hotel_turn=lambda d, check: actions.append(d) or 'turned',
                    hotel_turn_step=step_turn,
                )
                patches = [
                    patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
                    patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
                    patch.object(hotel, 'check_key_runtime'),
                    patch.object(hotel, '_walk', side_effect=fake_walk),
                    patch.object(hotel.battle_mode, 'available', return_value=True),
                    patch.object(hotel.battle_mode, 'ensure_simple'),
                    patch.object(hotel.battle_mode, 'classify', return_value=('in_combat', None)),
                    patch.object(hotel.hotel_entry, 'entry_action', return_value=None),
                    patch.object(hotel.hotel_entry, 'room_start', side_effect=lambda f, *a: state['phase'] == 'next_room'),
                    patch.object(hotel.hotel_cards, 'cards_action', return_value=None),
                    patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a:
                                 ((3, 8), 'I') if state['phase'] in ('next_room', 'paid') else ((2, 8), 'I')),
                    patch.object(hotel.hotel_door, 'room_prompt', side_effect=lambda f, *a, **kw:
                                 state['phase'] in ('init', 'lost', 'backed_up', 'side_portal', 'jumped')),
                    patch.object(hotel.hotel_door, '_read_doors', side_effect=fake_read_doors),
                    patch.object(hotel.hotel_door, 'find_near_portal', side_effect=fake_portal),
                    patch.object(hotel.hotel_door, '_lit_portal', return_value=None),
                    patch.object(hotel.hotel_door, 'displaced_exit_side', side_effect=lambda f:
                                 'left_small' if state['phase'] == 'backed_up' else None),
                    patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a:
                                 '非免费，停止' if (state['phase'] == 'paid' or state['steps'] > 80) else None),
                    patch.object(hotel.combat, 'Player', return_value=SimpleNamespace(step=lambda f, *a: {'page': 'unknown'})),
                ]
                for p in patches:
                    p.start()
                try:
                    msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
                finally:
                    for p in reversed(patches):
                        p.stop()
                self.assertEqual(actions.count('s'), 1)
                self.assertNotIn('近门连续丢失', msg)
                self.assertIn('非免费', msg)
                self.assertEqual(actions[-2:], ['w', 'f'])

    def test_close_portal_missing_with_offset_ocr_does_not_deadlock(self):
        state = {'phase': 'init', 'steps': 0}
        now = [0.]
        actions = []
        window = SimpleNamespace(hwnd=17)
        init_frame = self._make_hotel_frame((750, 150))
        offset_frame = self._make_hotel_frame((870, 180))
        blank_frame = self._make_hotel_frame()

        def current_frame():
            state['steps'] += 1
            if state['steps'] > 80:
                return blank_frame
            if state['phase'] == 'init':
                return init_frame
            if state['phase'] == 'offset_ocr':
                return offset_frame
            return blank_frame

        task = SimpleNamespace(
            config={}, executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=current_frame,
            sleep=lambda n: now.__setitem__(0, now[0] + n),
            check_exit_policy=lambda: None, info_set=Mock(), ocr=Mock(return_value=[]),
        )

        def keys(k, seconds, check, release_when=None):
            check()
            if k == ('w',):
                task.sleep(seconds)
            if k == ('f',) and state['phase'] == 'next_room':
                state['phase'] = 'paid'
            actions.append(k if len(k) > 1 else k[0])

        def fake_walk(native, guard, track, action, seconds, **kw):
            native.activity_keys(('w',), min(seconds, 1.35), guard, release_when=lambda: False)
            if state['phase'] == 'init':
                state['phase'] = 'offset_ocr'
                return '近门不再可见'
            state['phase'] = 'next_room'
            return '房号、难度或选门提示变化'

        def fake_read_doors(frame, task_arg, left, top, right, groups, **kw):
            if state['phase'] == 'init' and left <= 750 <= right and not groups['战斗门']:
                groups['战斗门'].append((750, 150))
            elif state['phase'] == 'offset_ocr' and left <= 870 <= right and not groups['战斗门']:
                groups['战斗门'].append((870, 180))

        native = SimpleNamespace(
            size=(1920, 1080), hwnd_window=window, target=17, check=lambda: None,
            send_reward_esc=lambda check: None,
            hotel_scroll=lambda check, n, verify: n,
            click_client=lambda label, point, check: None,
            activity_keys=keys,
            hotel_turn=lambda d, check: actions.append(d) or 'turned',
            hotel_turn_step=lambda step, check: actions.append(('step', step)) or 'turned',
        )
        patches = [
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel, '_walk', side_effect=fake_walk),
            patch.object(hotel.battle_mode, 'available', return_value=True),
            patch.object(hotel.battle_mode, 'ensure_simple'),
            patch.object(hotel.battle_mode, 'classify', return_value=('in_combat', None)),
            patch.object(hotel.hotel_entry, 'entry_action', return_value=None),
            patch.object(hotel.hotel_entry, 'room_start', side_effect=lambda f, *a: state['phase'] == 'next_room'),
            patch.object(hotel.hotel_cards, 'cards_action', return_value=None),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a:
                         ((3, 8), 'I') if state['phase'] in ('next_room', 'paid') else ((2, 8), 'I')),
            patch.object(hotel.hotel_door, 'room_prompt', side_effect=lambda f, *a, **kw:
                         state['phase'] in ('init', 'offset_ocr')),
            patch.object(hotel.hotel_door, '_read_doors', side_effect=fake_read_doors),
            patch.object(hotel.hotel_door, 'find_near_portal', side_effect=lambda f, **kw:
                         (750, 610, 210) if state['phase'] == 'init' else None),
            patch.object(hotel.hotel_door, '_lit_portal', return_value=None),
            patch.object(hotel.hotel_door, 'displaced_exit_side', return_value=None),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a:
                         '非免费，停止' if (state['phase'] == 'paid' or state['steps'] > 80) else None),
            patch.object(hotel.combat, 'Player', return_value=SimpleNamespace(step=lambda f, *a: {'page': 'unknown'})),
        ]
        for p in patches:
            p.start()
        try:
            msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
        finally:
            for p in reversed(patches):
                p.stop()
        self.assertNotIn('近门连续丢失', msg)
        self.assertNotEqual(actions, ['w'])
        self.assertGreaterEqual(actions.count('w'), 2)
        self.assertEqual(actions[-2:], ['w', 'f'])
        self.assertIn('非免费', msg)

    def test_side_check_failure_stage_counts_as_stale_lock(self):
        self.assertTrue(hotel._is_stale_lock_stage(
            '横移复核失败，门标x=656，原门洞x=754，本帧门洞x=744与门标x=656不一致'
        ))
