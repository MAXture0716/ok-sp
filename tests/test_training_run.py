"""仅用替身验证历练动作顺序、费用开关与待核保护。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.journal import ActionJournal

try:
    from src.daily_flow.modules import training_run as tr
except ModuleNotFoundError as exc:
    if exc.name != 'numpy':
        raise
    tr = None


@unittest.skipIf(tr is None, '需要 NumPy')
class TrainingRunTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.journal = ActionJournal(root/'pending.json',root/'legacy.txt')
        self.task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.DOUBLE, tr.SPEND: tr.SPEND_ALL},
                                    info_set=Mock(), sleep=Mock())
        self.moves = []
        self.clicks = []
        self.first = tr.Scene('enter', (1675,987),240,4)

    def test_small_energy_regen_during_battle_is_accepted(self):
        receipt = tr.TrainingReceipt()
        self.play(self.first, 'regen', receipt=receipt)
        self.assertTrue(receipt.verified)
        self.assertEqual(receipt.energy_before, 241)
        for outcome in ('regen_big', 'drop'):
            with self.subTest(outcome=outcome):
                self.moves.clear()
                self.assertIn('基线不一致', self.play(self.first, outcome))
                self.assertNotIn('training_confirm', self.moves)

    def test_small_energy_regen_before_entry_is_accepted(self):
        # 列表读到 169，走到入口时自然恢复成 170：照常入场，按 170 核对领奖。
        start = tr.Scene('list', (1400, 500), 169)
        self.first = tr.replace(self.first, energy=170)
        receipt = tr.TrainingReceipt()
        self.play(start, energy=170, receipt=receipt)
        self.assertTrue(receipt.verified)
        self.assertEqual(receipt.energy_before, 170)
        for seen in (168, 172):
            with self.subTest(seen=seen):
                self.moves.clear()
                self.first = tr.replace(self.first, energy=seen)
                self.assertEqual(self.play(start, energy=seen), '入场前未确认精力与授权，未进入')
                self.assertNotIn('training_enter', self.moves)

    def play(self, start, outcome=None, *, initial='single', energy=240, policy=None, receipt=None,
             direct_only=True, guard=lambda: None, exit_to_world=False):
        state = [start]
        flicker = [0]
        regen_delta = {'regen': 1, 'regen_big': 3, 'drop': -1, 'natural_regen': 1}.get(outcome, 0)
        charged = [None]
        def one():
            return tr.Scene('single',(1132,762),
                            180 if outcome == 'changed' else 29 if outcome == 'low_reward'
                            else energy + regen_delta,
                            alternate=(1314,611))
        def two():
            return tr.Scene('double',(1132,762),29 if outcome == 'low_reward' else energy + regen_delta,
                            alternate=(1314,477))
        def badge_now():
            # 到账角标跟随本场实际选中的倍率（一键日常由领奖页余额决定，预设倍率不参与）。
            if policy is not None and policy.verify_each:
                current = charged[0] or (60 if energy >= 60 else 30)
            elif policy is not None:
                current = policy.cost
            else:
                current = 30 if self.task.config.get(tr.RATE) == tr.SINGLE else 60
            return outcome == 'conflict' or (outcome != 'no_badge' and current == 60)

        def send(name, point, guard):
            nonlocal energy
            guard()
            self.moves.append(name)
            self.clicks.append((name, point))
            if name == 'training_confirm':
                self.assertTrue(self.journal.has_pending())
                if outcome == 'interrupt':
                    raise RuntimeError('interrupted')
                # 一键日常在领奖页按实际余额选倍率：≥60 用双倍 60，30–59 用单倍 30；
                # 独立历练按预选倍率。真正扣款发生在点「领取」时（结算页读不到余额）。
                if policy is not None and policy.verify_each:
                    charged[0] = 60 if energy >= 60 else 30
                elif policy is not None:
                    charged[0] = policy.cost
                if policy is not None and outcome != 'wrong_deduction':
                    energy -= charged[0] + (10 if outcome == 'extra_deduction' else 0)
            if name == 'training_result' and outcome == 'revoke':
                self.task.config[tr.RATE] = 0
            if name == 'training_retry':
                self.assertTrue(self.journal.has_pending())
                if outcome != 'retry_uncertain':
                    daily = policy is not None and policy.verify_each
                    if daily:
                        # 实测：一键日常的「再来一次」不预扣 30；下一场领奖页按实读余额选倍率。
                        pass
                    elif outcome == 'retry_charged':
                        energy -= 60
                    elif outcome != 'wrong_deduction':
                        energy -= 30
                    state[0] = tr.Scene('battle')
                return
            # 结算页是否显示「再来一次」：独立历练沿用测试设定的 outcome；
            # 一键日常的结算页总会显示该按钮，是否点击由 execute 按余额和授权决定。
            retry_shown = (policy is not None and policy.verify_each) or outcome in ('retry','retry_charged','retry_uncertain')
            state[0] = {'training_list': tr.Scene('travel',(1624,986)),
                        'training_difficulty': self.first,
                        'training_travel': tr.Scene('gate_walk'),
                        'training_enter': tr.Scene('battle'),
                        'training_single': two(),
                        'training_double': one(),
                        'training_confirm': tr.Scene('result',(708,988),double_badge=badge_now(),
                            retry_point=(1214,989) if retry_shown else None,
                            retry_label_cost=30 if retry_shown else None),
                        'training_result': tr.Scene('world') if exit_to_world else tr.Scene('open_prompt')}[name]

        def keys(buttons, seconds, guard, release_when=None):
            guard()
            self.moves.append(buttons[0])
            if outcome == 'flash_walk' and buttons[0] == 'w':
                state[0]=tr.Scene('reward_prompt')
                return
            if outcome == 'prompt_flash' and buttons[0] == 'f':
                state[0] = one()
                return
            state[0] = {'gate_walk': tr.Scene('open_prompt'),
                        'open_prompt': tr.replace(self.first, energy=energy) if policy else self.first,
                        'reward_walk': tr.Scene('reward_prompt'),
                        'reward_prompt': one() if initial == 'single' else two()
                        }[state[0].page]

        def combat(*args, training):
            self.assertTrue(training)
            self.moves.append('combat')
            if outcome == 'switch_rate':
                self.task.config[tr.RATE] = tr.DOUBLE
            state[0] = tr.Scene({'turn':'reward_right','sweep':'reward_world','sweep_cap':'reward_search_world',
                                 'sweep_prompt':'reward_world','sweep_edge':'reward_world',
                                 'sweep_flash':'reward_world','flash_walk':'reward_right_edge',
                                 'unknown_after_combat':'unknown',
                                 'retry_left':'reward_left_edge','retry_unknown':'reward_left_edge',
                                 'turn_flicker':'reward_left_far'
                                 }.get(outcome,'reward_walk'))
            if outcome == 'turn_flicker':
                state[0] = tr.Scene('reward_left_far',reward_marker=(419,311))
            if outcome in ('halve','halve_limit','halve_center'):
                state[0]=tr.Scene('reward_right_far',reward_marker=(1500,294))
            return '模拟战斗结束'

        def turn(direction, guard, *, divisor=1):
            guard()
            if outcome in ('halve','halve_limit','halve_center'):
                label=f'{direction}:{divisor}'
                self.moves.append(label)
                if outcome=='halve_center':
                    state[0]=tr.Scene('reward_walk',reward_marker=(942,288))
                    return 'turned'
                if label=='left_far:2' and self.moves.count(label)==1:
                    return 'recentered'
                side = 'left' if direction.startswith('right') else 'right'
                if divisor == 16 and outcome =='halve':
                    state[0]=tr.Scene('reward_prompt')
                else:
                    state[0]=tr.Scene('reward_'+side+'_far',
                                      reward_marker=(500 if side=='left' else 1500,276))
                return 'turned'
            self.moves.append(direction)
            if outcome == 'turn_flicker':
                if direction == 'left_far':
                    flicker[0] = 1
                    state[0] = tr.Scene('reward_left_far',reward_marker=(419,311))
                    return 'turned'
                # 从左侧发现过冲到右侧：按上一转幅度的一半回转（1/2步）。
                self.assertEqual((direction,divisor),('right_far',2))
                flicker[0] = 0
                state[0] = tr.Scene('reward_walk',reward_marker=(975,330))
                return 'turned'
            if outcome in ('retry_left','retry_unknown'):
                if direction == 'left_edge':
                    self.assertEqual(direction,'left_edge')
                    if self.moves.count('left_edge') == 4:
                        state[0]=tr.Scene() if outcome == 'retry_unknown' else tr.Scene('reward_world')
                elif outcome == 'retry_left':
                    self.assertEqual(direction,'left_far')
                    state[0]=tr.Scene('reward_walk')
                return 'turned'
            if outcome == 'sweep_edge':
                if direction == 'right_far':
                    state[0]=tr.Scene('reward_left_edge')
                    return 'turned'
                self.assertEqual(direction,'left_edge')
                raise RuntimeError('方向交接已核验，未取得箱标')
            if outcome == 'sweep_flash':
                self.assertEqual(direction,'right_far')
                if self.moves.count(direction) == 2:
                    state[0]=tr.Scene('reward_prompt')
                return 'turned'
            if outcome == 'flash_walk':
                if direction == 'right_edge':
                    state[0]=tr.Scene('reward_right_far',reward_marker=(1384,252))
                    return 'turned'
                self.assertEqual(direction,'right_far')
                state[0]=tr.Scene('reward_walk',reward_marker=(896,282))
                return 'turned'
            if outcome in ('sweep','sweep_cap','sweep_prompt'):
                self.assertEqual(direction,'right_far')
                count=self.moves.count(direction)
                if outcome == 'sweep' and count == 2:
                    state[0]=tr.Scene('reward_walk')
                if outcome == 'sweep_prompt':
                    state[0]=tr.Scene('reward_prompt')
                if count == 1 and outcome != 'sweep_prompt':
                    return 'recentered'
                return 'turned'
            state[0] = tr.Scene('reward_right_small' if direction == 'right' else 'reward_walk')

        seen = {}
        flashed = [False]
        def sample(reward):
            if outcome == 'turn_flicker' and flicker[0]:
                flicker[0] += 1
                if flicker[0] == 2:
                    # 转向后镜头尚在跟随：旧画面给出一帧 reward_walk。
                    return tr.Scene('reward_walk',reward_marker=(844,327))
                if flicker[0] % 2:
                    # 镜头停稳后实际标记在右侧；HUD/遮挡使每隔一帧闪断为 reward_world。
                    state[0] = tr.Scene('reward_right_small',reward_marker=(1263,318))
                    return state[0]
                return tr.Scene('reward_world')
            if outcome == 'retry_left' and self.moves.count('left_edge') == 4 and 'left_far' not in self.moves:
                seen['retry_frames'] = seen.get('retry_frames',0)+1
                frame = seen['retry_frames']
                if frame in (3,4):
                    return tr.Scene()
                if frame % 2:
                    return tr.Scene('reward_search_world')
            if outcome == 'sweep_flash' and self.moves.count('right_far') == 1 and not flashed[0]:
                flashed[0] = True
                return tr.Scene('reward_walk',reward_marker=(950,330))
            if (outcome == 'flash_walk' and state[0].page == 'reward_walk'
                    and state[0].reward_marker is not None):
                flash=state[0]
                state[0]=tr.Scene('reward_world')
                return flash
            if outcome == 'prompt_flash' and state[0].page == 'reward_walk' and not flashed[0]:
                # 战后直接出现一帧 F 提示、下一帧退回 reward_world：不要求先看到宝箱中线。
                flashed[0] = True
                state[0] = tr.Scene('reward_world')
                return tr.Scene('reward_prompt')
            if outcome == 'late_prompt' and state[0].page == 'open_prompt' and self.moves[-1] == 'training_result':
                shown = seen.setdefault(('exit', len(self.moves)), self.clock()+self.prompt_delay())
                if self.clock() < shown:
                    return tr.Scene('world')
            page = state[0].page
            seen[page] = seen.get(page, 0)+1
            if outcome == 'approach' and seen[page] == 3:
                if page == 'gate_walk':
                    state[0] = tr.Scene('open_prompt')
                if page == 'reward_walk':
                    state[0] = tr.Scene('reward_prompt')
                    return tr.Scene()  # 模拟 F 尚未完全出现
            if state[0].page == 'battle':
                self.assertFalse(reward)
            if state[0].page.startswith('reward_'):
                self.assertTrue(reward)
            return state[0]

        driver = SimpleNamespace(click_client=send, activity_keys=keys, training_turn=turn)
        def prepare(*args):
            self.moves.append('prepare')
            state[0] = tr.Scene('list',(872,458),energy)
        with patch.object(tr.combat,'run_combat',side_effect=combat):
            if policy is not None:
                if direct_only:
                    # 真实一键日常配置始终带自动历练开关与已选副本；测试按需补齐调度门槛。
                    self.task.config.setdefault(tr.training_options.AUTO, True)
                    self.task.config.setdefault(tr.TARGET, '日常筹备')
                    self.task.config.setdefault('日常筹备', tr.EXERCISE)
                return tr.run_rounds(policy,self.task,driver,Mock(),self.journal,sample,guard,
                                     target=tr.EXERCISE,direct_only=direct_only,auto_rate=direct_only,receipt=receipt,
                                     prepare=prepare if exit_to_world else None)
            return tr.execute(self.task,driver,Mock(),self.journal,sample,lambda: None,receipt=receipt)

    def test_daily_chain_retries_from_result_and_rereads_actual_balance_each_round(self):
        # 新语义：一键日常不读 RUNS/BUDGET/RESERVE；领奖时按领奖页实读余额选倍率并扣款，
        # 结算页点「消耗：30 再来一次」立刻再付续战费 30 并原地进入下一场战斗。
        # 240：双倍60＋续战30 → 150；150：双倍60＋续战30 → 60；60：双倍60 后不足续战门槛 → 退出。
        self.task.config.update({tr.RUNS:1,tr.BUDGET:60,tr.RESERVE:180})
        receipt=tr.TrainingReceipt()
        message=self.play(tr.Scene('list',(872,458),240),None,
                  policy=tr.RunPolicy.read(self.task,daily=True),receipt=receipt)
        self.assertEqual(self.moves.count('training_travel'),1)
        # 只传送并进入一次；之后每场由结算页的「再来一次」直接接上战斗。
        self.assertEqual(self.moves.count('training_enter'),1)
        self.assertEqual(self.moves.count('training_confirm'),4)
        self.assertEqual(self.moves.count('training_retry'),3)
        # 只剩最后一场的退出才点结果页空白处（training_result）。
        self.assertEqual(self.moves.count('training_result'),1)
        # energy_before 记的是每场领奖页实读余额（扣本场领奖费之前），不是沿用预计值。
        self.assertEqual([r.energy_before for r in receipt.rounds],[240,180,120,60])
        self.assertEqual([r.charged for r in receipt.rounds],[60,60,60,60])
        self.assertEqual([r.retry_cost for r in receipt.rounds],[None,None,None,None])
        self.assertEqual([r.restarted for r in receipt.rounds],[True,True,True,False])
        self.assertTrue(all(r.entered and r.verified and r.exited for r in receipt.rounds))
        self.assertTrue(receipt.limit_reached)
        self.assertIn('剩余精力不足以领取下一场，已停止',message)
        self.assertEqual(message.count('通过「再来一次」进入下一场'),3)
        self.assertIn('已显示双倍奖励并退出',message)
        # 前 2 场：结算 → 再来一次 → 立刻下一场战斗，不重新传送、不重新读入口。
        retries=[i for i,m in enumerate(self.moves) if m=='training_retry']
        for index in retries:
            self.assertEqual(self.moves[index-1:index+2],['training_confirm','training_retry','combat'])
        # 第 3 场结算后余额 0：续战和下一场都不够，直接退出，不再点「再来一次」。
        self.assertEqual(self.moves[-2:],['training_confirm','training_result'])
        self.assertFalse(self.journal.has_pending())

    def test_daily_uses_double_from_60_and_single_from_30_to_59(self):
        self.task.config.update({tr.RUNS:1,tr.BUDGET:30,tr.RESERVE:60,tr.RATE:tr.SINGLE})
        receipt=tr.TrainingReceipt()
        message=self.play(tr.Scene('list',(872,458),90),None,energy=90,
                  policy=tr.RunPolicy.read(self.task,daily=True),receipt=receipt)
        self.assertEqual([r.energy_before for r in receipt.rounds],[90,30])
        self.assertEqual([r.charged for r in receipt.rounds],[60,30])
        # 首场 90：双倍 60 后实剩 30；点「再来一次」不预扣，下一场领奖页实读 30 → 单倍。
        self.assertEqual([r.restarted for r in receipt.rounds],[True,False])
        self.assertEqual([r.retry_cost for r in receipt.rounds],[None,None])
        self.assertEqual([r.verified and r.exited for r in receipt.rounds],[True,True])
        # 首场 90≥60：从默认单倍切到双倍（一次选项点击）并付 60；
        # 预计 30 仍够单场，回到入口重新入场；次场领奖页实读 30：单倍直接确认并付 30。
        self.assertEqual(self.moves.count('training_single'),1)
        self.assertEqual(self.moves.count('training_double'),0)
        self.assertEqual(self.moves.count('training_confirm'),2)
        self.assertEqual(self.moves.count('training_travel'),1)
        self.assertEqual(self.moves.count('training_enter'),1)
        self.assertEqual(self.moves.count('training_retry'),1)
        self.assertEqual(self.moves.count('training_result'),1)
        self.assertIn('已按单倍提交',message)
        self.assertIn('已核验双倍奖励，通过「再来一次」进入下一场',message)
        self.assertTrue(receipt.limit_reached)
        self.assertFalse(self.journal.has_pending())

    def test_daily_switches_double_to_single_between_30_and_59(self):
        self.task.config[tr.RATE]=tr.SINGLE
        receipt=tr.TrainingReceipt()
        message=self.play(tr.Scene('list',(872,458),45),None,initial='double',energy=45,
                  policy=tr.RunPolicy.read(self.task,daily=True),receipt=receipt)
        self.assertEqual([r.energy_before for r in receipt.rounds],[45])
        self.assertEqual([r.charged for r in receipt.rounds],[30])
        self.assertEqual([r.restarted for r in receipt.rounds],[False])
        self.assertEqual(self.moves.count('training_double'),1)
        self.assertEqual(self.moves.count('training_confirm'),1)
        # 45<60 直接单倍付 30，结算后只剩 15，不够下一场 30：不点「再来一次」。
        self.assertEqual(self.moves.count('training_retry'),0)
        self.assertEqual(self.moves.count('training_result'),1)
        self.assertIn('已按单倍提交',message)
        self.assertTrue(receipt.limit_reached)
        self.assertFalse(self.journal.has_pending())

    def test_daily_stops_on_reward_page_when_balance_below_30(self):
        for rate in (tr.SINGLE,tr.DOUBLE):
            with self.subTest(rate=rate):
                self.moves.clear()
                self.task.config[tr.RATE]=rate
                receipt=tr.TrainingReceipt()
                with self.assertRaisesRegex(tr.TrainingSkip,'不足单倍 30'):
                    self.play(tr.Scene('list',(872,458),240),'low_reward',
                              policy=tr.RunPolicy.read(self.task,daily=True),receipt=receipt)
                self.assertEqual(self.moves.count('training_enter'),1)
                self.assertTrue(receipt.entered)
                for move in ('training_single','training_double','training_confirm','training_result','training_retry'):
                    self.assertNotIn(move,self.moves)
                self.assertFalse(receipt.submitted)
                self.assertEqual(receipt.rounds,(receipt,))
                self.assertFalse(self.journal.has_pending())

    def test_lateral_near_reward_uses_left_right_cap_pause_and_rechecks_f(self):
        # absent：按键后标记原位不动，连续 3 次无进展即停止，不再用满 5 次。
        for direction, mode, expected in (('d','prompt',2), ('a','prompt',2),
                                          ('d','lost',1), ('a','absent',tr.NEAR_STALL_CAP), ('d','recover',2)):
            with self.subTest(direction=direction,mode=mode):
                now=[0.]
                marker=(1182 if direction=='d' else 738,193)
                scene=[self.first]
                moved=[]
                advances=[]
                hidden=[None]
                self.task.sleep=lambda n:now.__setitem__(0,now[0]+n)
                def click(name,point,guard):
                    guard()
                    if name == 'training_enter':
                        scene[0]=tr.Scene('battle')
                    elif name == 'training_confirm':
                        scene[0]=tr.Scene('result',(708,988),double_badge=True)
                    elif name == 'training_result':
                        scene[0]=tr.Scene('world')
                    else:
                        self.fail(name)
                def keys(keys, duration, guard, release_when=None):
                    guard()
                    if keys == ('w',):
                        advances.append(keys)
                        scene[0]=tr.Scene('reward_adjacent',reward_marker=marker)
                    elif keys == ('f',):
                        self.assertIn(mode,('prompt','recover'))
                        self.assertEqual(len(moved),2)
                        scene[0]=tr.Scene('double',(1132,762),240)
                    else:
                        self.assertEqual(keys,(direction,))
                        self.assertEqual(duration,.12)
                        moved.append(now[0])
                        if mode in ('prompt','recover') and len(moved)==2:
                            scene[0]=tr.Scene('reward_prompt')
                        elif mode in ('lost','recover'):
                            scene[0]=tr.Scene('reward_world')
                            hidden[0]=now[0]
                def sample(_):
                    if mode=='recover' and hidden[0] is not None and now[0]-hidden[0]>=2.5:
                        scene[0]=tr.Scene('reward_adjacent',reward_marker=marker)
                        hidden[0]=None
                    return scene[0]
                def combat(*args,**kw):
                    scene[0]=tr.Scene('reward_walk')
                native=SimpleNamespace(click_client=click,activity_keys=keys)
                with patch.object(tr,'monotonic',side_effect=lambda:now[0]), \
                        patch.object(tr.combat,'run_combat',side_effect=combat):
                    if mode in ('prompt','recover'):
                        msg=tr.execute(self.task,native,Mock(),self.journal,sample,lambda:None)
                        self.assertIn('已显示双倍奖励',msg)
                    else:
                        with self.assertRaisesRegex(RuntimeError,'连续 5 秒' if mode=='lost' else '近点横移'):
                            tr.execute(self.task,native,Mock(),self.journal,sample,lambda:None)
                self.assertEqual(len(advances),1)
                self.assertEqual(len(moved),expected)
                self.assertTrue(all(y-x>=2 for x,y in zip(moved,moved[1:])))
                self.assertFalse(self.journal.has_pending())

    def test_approach_separate_direction_budgets_and_centered_forward(self):
        now = [0.]
        self.task.sleep = lambda dt: now.__setitem__(0, now[0]+dt)
        state = [self.first]
        result = []
        # 每次横移都向中心靠近 6 像素（有进展、不增长）；A、D 之间隔一次前进，不构成横移跨过目标。
        def marker(key, dist, i=0):
            return tr.Scene('reward_walk', reward_marker=({'a':790+6*i,'d':1120-6*i,'w':947}[key],332),
                            reward_distance=dist)
        keys_ = 'aaaaawdddddw'
        route = [(key,13,i%6) for i,key in enumerate(keys_)] + [(key,4,i%6) for i,key in enumerate(keys_)]
        durations = [tr.CONTINUOUS_HOLD_SECONDS if key == 'w' else .12 for key, *_ in route]
        def click(name, point, guard):
            guard()
            state[0] = {'training_enter': tr.Scene('battle'),
                        'training_confirm': tr.Scene('result',(708,988),double_badge=True),
                        'training_result': tr.Scene('world')}[name]
        def combat(*args, **kw):
            state[0] = marker(*route[0])
        def keys(keys, duration, guard, release_when=None):
            guard()
            key = keys[0]
            if key == 'f':
                self.assertEqual(len(result), len(route))
                state[0] = tr.Scene('double',(1132,762),240)
                return
            expected = route[len(result)][0]
            self.assertEqual((key, duration), (expected,durations[len(result)]))
            result.append((key, now[0]))
            state[0] = (marker(*route[len(result)]) if len(result) < len(route)
                        else tr.Scene('reward_prompt'))
        native = SimpleNamespace(click_client=click,activity_keys=keys)
        with patch.object(tr,'monotonic',side_effect=lambda:now[0]), patch.object(tr.combat,'run_combat',side_effect=combat):
            tr.execute(self.task,native,Mock(),self.journal,lambda _:state[0],lambda:None)
        self.assertEqual([key for key,_ in result], [key for key,*_ in route])
        self.assertTrue(all(y-x>=2 for (k,x),(_,y) in zip(result,result[1:]) if k in ('a','d')))
        self.assertFalse(self.journal.has_pending())

    def test_post_combat_looks_around_without_direction_then_uses_existing_navigation(self):
        self.play(self.first,'sweep')
        self.assertEqual(self.moves[:7],['training_enter','combat','right_far','right_far','w','f','training_single'])
        self.assertFalse(self.journal.has_pending())

    def test_post_combat_sweep_stops_at_f_or_bound_and_never_on_unknown(self):
        for mode, turns in (('sweep_prompt',1),('sweep_cap',25),('unknown_after_combat',0)):
            with self.subTest(mode=mode):
                self.moves.clear()
                now=[0.]
                self.task.sleep=lambda dt: now.__setitem__(0,now[0]+dt)
                with patch.object(tr,'monotonic',side_effect=lambda:now[0]):
                    if mode=='sweep_prompt':
                        self.play(self.first,mode)
                        self.assertEqual(self.moves[:4],['training_enter','combat','right_far','f'])
                    else:
                        with self.assertRaisesRegex(RuntimeError,'达到上限' if turns else '未确认战后大世界'):
                            self.play(self.first,mode)
                        self.assertNotIn('f',self.moves)
                        self.assertNotIn('w',self.moves)
                self.assertEqual(self.moves.count('right_far'),turns)
                self.assertFalse(self.journal.has_pending())

    def test_post_combat_sweep_hands_off_edge_without_walking_or_accepting_single_frame(self):
        with self.assertRaisesRegex(RuntimeError,'方向交接'):
            self.play(self.first,'sweep_edge')
        self.assertEqual(self.moves,['training_enter','combat','right_far','left_edge'])
        self.assertFalse(self.journal.has_pending())
        self.moves.clear()
        clock=[0.]
        self.task.sleep=lambda dt: clock.__setitem__(0,clock[0]+dt)
        with patch.object(tr,'monotonic',side_effect=lambda:clock[0]):
            self.play(self.first,'sweep_flash')
        self.assertEqual(self.moves[:5], ['training_enter','combat','right_far','right_far','f'])

    def test_post_combat_single_frame_prompt_claims_without_icon_alignment(self):
        self.play(self.first, 'prompt_flash')
        self.assertEqual(self.moves[:3], ['training_enter', 'combat', 'f'])
        self.assertNotIn('w', self.moves)
        self.assertIn('training_single', self.moves)
        self.assertFalse(self.journal.has_pending())

    def test_post_turn_retries_transient_miss_and_persistent_unknown_has_no_input(self):
        for mode in ('retry_left','retry_unknown'):
            with self.subTest(mode=mode):
                self.moves.clear()
                now=[0.]
                self.task.sleep=lambda dt: now.__setitem__(0,now[0]+dt)
                with patch.object(tr,'monotonic',side_effect=lambda:now[0]):
                    if mode=='retry_left':
                        self.play(self.first,mode)
                        self.assertEqual(self.moves[:9], ['training_enter','combat']+['left_edge']*4+['left_far','w','f'])
                    else:
                        with self.assertRaisesRegex(RuntimeError,'实际转向=4/24，对准转向=4.*末帧=unknown'):
                            self.play(self.first,mode)
                        self.assertEqual(self.moves,['training_enter','combat']+['left_edge']*4)
                self.assertFalse(self.journal.has_pending())

    def test_overshoot_halves_actual_motion_four_times_only_recenter_does_not_count(self):
        expected=['right_far:1','left_far:2','left_far:2','right_far:4','left_far:8','right_far:16']
        for mode in ('halve','halve_limit'):
            with self.subTest(mode=mode):
                self.moves.clear()
                if mode == 'halve_limit':
                    with self.assertRaisesRegex(RuntimeError,'已完成 4 次过冲'):
                        self.play(self.first,mode)
                    self.assertEqual(self.moves,['training_enter','combat']+expected)
                else:
                    self.play(self.first,mode)
                    self.assertEqual(self.moves[:9],['training_enter','combat']+expected+['f'])
                self.assertFalse(self.journal.has_pending())

    def test_sign_change_into_center_skips_correction_and_walks(self):
        self.play(self.first,'halve_center')
        self.assertEqual(self.moves[:5], ['training_enter','combat','right_far:1','w','f'])
        self.assertFalse(any('过冲' in str(call) for call in self.task.info_set.call_args_list))

    def test_daily_retry_ignores_legacy_runs_budget_reserve(self):
        # 一键日常不受旧 RUNS/BUDGET/RESERVE 限制：每场领奖页实读余额、按实选倍率扣款；
        # 结算后还够「续战费 30 + 下一场 30」才点「再来一次」，否则退出并由循环层按预计余额停止。
        # 240：双倍60 + 续战30 → 150；150：双倍60 + 续战30 → 60；60：双倍60 → 0，退出后不足下一场。
        for legacy in ({},{tr.RUNS:3,tr.BUDGET:180},{tr.RUNS:1,tr.BUDGET:60,tr.RESERVE:60}):
            with self.subTest(legacy=legacy):
                self.moves.clear()
                self.task.config.update({tr.RUNS:3,tr.BUDGET:180})
                self.task.config.update(legacy)
                policy=tr.RunPolicy.read(self.task,daily=True)
                self.assertEqual((policy.runs,policy.budget,policy.reserve),(999,999*30,0))
                receipt=tr.TrainingReceipt()
                message=self.play(tr.Scene('list',(872,458),240),'retry',
                          policy=policy,receipt=receipt)
                self.assertEqual(self.moves.count('training_travel'),1)
                self.assertEqual(self.moves.count('training_enter'),1)
                self.assertEqual(self.moves.count('training_confirm'),4)
                self.assertEqual(self.moves.count('training_result'),1)
                self.assertEqual(self.moves.count('training_retry'),3)
                self.assertEqual([r.energy_before for r in receipt.rounds],[240,180,120,60])
                self.assertEqual([r.charged for r in receipt.rounds],[60,60,60,60])
                self.assertEqual([r.retry_cost for r in receipt.rounds],[None,None,None,None])
                self.assertEqual([r.restarted for r in receipt.rounds],[True,True,True,False])
                self.assertTrue(all(r.entered and r.verified and r.exited for r in receipt.rounds))
                self.assertTrue(receipt.limit_reached)
                self.assertIn('剩余精力不足以领取下一场，已停止',message)
                self.assertFalse(self.journal.has_pending())

    def test_standalone_restart_uncertain_is_not_sent_twice_and_remains_pending(self):
        # 「再来一次」现在是独立入口的旧流程；结果未明时只点一次并留下待核验记录。
        now=[0.]
        self.task.sleep=lambda dt: now.__setitem__(0,now[0]+dt)
        with patch.object(tr,'monotonic',side_effect=lambda:now[0]), self.assertRaisesRegex(RuntimeError,'未重复点击'):
            self.standalone(tr.SINGLE,3,180,outcome='retry_uncertain')
        self.assertEqual(self.moves.count('training_retry'),1)
        self.assertEqual(self.moves.count('training_confirm'),1)
        self.assertTrue(self.journal.has_pending())

    def test_restart_recognition_needs_button_and_known_cost(self):
        import numpy as np
        frame=np.zeros((1080,1920,3),np.uint8)
        frame[978:1005,1092:1133,:]=215
        with patch.object(tr,'read_region_words',side_effect=[('再来一次',),('消耗:', '-30')]):
            self.assertEqual(tr._retry_cta(frame,self.task),((1214,989),30))
        with patch.object(tr,'read_region_words',side_effect=[('再来一次',),('消耗:', '60')]):
            self.assertEqual(tr._retry_cta(frame,self.task),(None,None))
        frame[:]=0
        with patch.object(tr,'read_region_words') as read:
            self.assertEqual(tr._retry_cta(frame,self.task),(None,None))
        read.assert_not_called()

    def test_one_round_only_and_no_second_payment(self):
        result = self.play(tr.Scene('list',(872,458),240))
        self.assertIn('已显示双倍奖励', result)
        self.assertEqual(self.moves, ['training_list','training_travel','w','f','training_enter',
                                     'combat','w','f','training_single','training_confirm','training_result'])
        self.assertFalse(self.journal.has_pending())

    def test_select_highest_and_recheck_before_entry(self):
        self.play(tr.Scene('difficulty',(210,388),240,4))
        self.assertEqual(self.moves[:2],['training_difficulty','training_enter'])
        self.moves.clear()
        self.play(tr.Scene('difficulty',(210,550),240,6))
        self.assertEqual(self.moves,['training_difficulty'])

    def test_walk_rechecks_prompt_before_moving(self):
        self.play(tr.Scene('list',(872,458),240), 'approach')
        self.assertNotIn('w', self.moves)
        self.assertEqual(self.moves.count('f'), 2)
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertEqual(self.moves.count('combat'), 1)

    def test_visual_turn_then_move_then_f(self):
        self.play(self.first, 'turn')
        self.assertEqual(self.moves[:6], ['training_enter','combat','right','right_small','w','f'])
        self.assertEqual(self.moves.count('training_confirm'), 1)

    def test_single_walk_frame_never_authorizes_blind_walk(self):
        # 转向后只闪出一帧 reward_walk 就恢复 reward_world，不能凭“高置信”直接按 W：
        # 可能是镜头尚未跟完的旧视角。只允许原地重读、有界补找，最终无输入停止。
        with self.assertRaisesRegex(RuntimeError, '原地补找达到上限'):
            self.play(self.first, 'flash_walk')
        self.assertNotIn('w', self.moves)
        self.assertNotIn('f', self.moves)
        self.assertNotIn('training_confirm', self.moves)
        self.assertFalse(self.journal.has_pending())

    def test_turn_flicker_does_not_walk_on_stale_single_frame_and_uses_stable_turn(self):
        """转向后先见到的 reward_walk 可能只是镜头尚未转完的旧帧。

        用户实机（2026-12-23）：转向后先见一帧 reward_walk(844,327)，随后
        稳定为 reward_right_small(1263,318) 且中间闪断；旧逻辑把第一帧
        当锚点，坚持等它重现，5 秒后报“连续未重获同一领奖标记”。应重新
        对准并继续到战斗→领奖，不能在错误方向按 W。
        """
        result = self.play(self.first, 'turn_flicker', initial='double')
        self.assertIn('已显示双倍奖励', result)
        self.assertEqual(self.moves[:4], ['training_enter','combat','left_far','right_far'])
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertEqual(self.moves.count('training_retry'), 0)
        self.assertTrue(any('原地重读确认指引：reward_right_small' in str(call)
                            for call in self.task.info_set.call_args_list))

    def test_low_contrast_right_arrow_requires_shape_and_strong_side_icon(self):
        import numpy as np
        frame = np.zeros((1080,1920,3),np.uint8)
        x, y = 1658, 468
        weights = {'hud_h': .99, 'hud_alt': .99, 'training_reward_side': .94,
                   'training_reward_right': .664}
        points = {'hud_h': (336,54), 'hud_alt': (1838,104),
                  'training_reward_side': (x,y), 'training_reward_right': (1690,464)}
        def hit(name, *args):
            return points.get(name) if weights.get(name,0) >= args[-1] else None
        def read():
            return tr.recognize(frame,self.task,hit,True).page
        roi = frame[y-23:y+12,x+20:x+47]
        arms = [(6+min(i,12-i), i) for i in range(13)]
        for col, row in arms:
            roi[13+row,col:col+3] = 250
        self.assertEqual(read(), 'reward_right_edge')
        weights['training_reward_side'] = .85  # 普通命中不足以启用兜底
        self.assertEqual(read(), 'reward_search_world')
        weights['training_reward_side'] = .94
        roi[:] = roi[:, ::-1].copy()
        self.assertEqual(read(), 'reward_search_world')
        roi[:] = 0
        roi[13:27,10:13] = 250  # 白竖线也有足够亮像素
        self.assertEqual(read(), 'reward_search_world')

    def test_jitter_is_navigation_only(self):
        def scene(page,x=500,energy=180):
            return tr.Scene(page,(x,300),energy)
        self.assertTrue(tr._same_view(scene('travel'),scene('travel',504)))
        self.assertFalse(tr._same_view(scene('travel'),scene('travel',505)))
        self.assertFalse(tr._same_view(scene('list'),scene('list',501,120)))
        self.assertFalse(tr._same_view(scene('list'),scene('travel',501)))
        for page in ('difficulty','enter','single','double','result'):
            self.assertFalse(tr._same_view(scene(page),scene(page,501)))

    def test_marker_and_clock_gate_movement(self):
        import numpy as np
        frame = np.zeros((1080,1920,3),np.uint8)
        frame[420:426,1671:1677] = 252
        hints = {'hud_h': (335,54), 'hud_alt': (1838,104), 'training_reward_side': (1644,430)}
        def hit(name, *a, **kw):
            return hints.get(name)
        def read():
            return tr.recognize(frame,self.task,hit,True).page
        self.assertEqual(read(), 'reward_search_world')
        hints['training_reward_arrow'] = (1675,423)
        self.assertEqual(read(), 'reward_right_edge')
        hints['combat_clock'] = (915,177)
        hints['training_reward_f'] = (944,566)
        hints['training_take'] = (1103,566)
        self.assertNotEqual(read(), 'reward_prompt')
        del hints['combat_clock']
        self.assertEqual(read(), 'reward_prompt')

    def test_preview_of_locked_level_selects_previous_unlocked_row(self):
        import numpy as np
        from src.daily_flow.modules import training_level
        image = np.zeros((1080,1920,3), np.uint8)
        anchors = {'training_return_enemy','training_return_preview'}
        def hit(name,*a,**kw):
            return (1,1) if name in anchors else None
        for width, index, number in [(120,4,'四'),(265,5,'五')]:
            image[970:978,1480:1480+width,2] = 218
            with patch.object(training_level,'read_levels',return_value=(index,3)), \
                    patch.object(tr,'_read',side_effect=[[SimpleNamespace(text=value)] for value in
                                 ('实战锻炼','实战锻炼·'+number+'阶')]), \
                    patch.object(tr,'_balance',return_value=135):
                self.assertEqual(tr.recognize(image,self.task,hit),tr.Scene('difficulty',(210,307),135,3))
        anchors.clear()
        self.assertIsNone(tr.recognize(image,self.task,hit).point)

    def test_clipped_decay_scrolls_once_and_requires_a_new_visible_target(self):
        scroll = tr.Scene('scroll',(1160,672),240)
        clock=[0.]
        self.task.sleep=lambda dt:clock.__setitem__(0,clock[0]+dt)
        native = Mock()
        with patch.object(tr,'monotonic',side_effect=lambda:clock[0]), self.assertRaises(tr.TrainingSkip):
            tr.execute(self.task,native,Mock(),self.journal,lambda _:scroll, lambda:None,
                       target='腐化实验', direct_only=True, auto_rate=True)
        native.training_scroll.assert_called_once()
        native.click_client.assert_not_called()

    def test_default_single_and_no_legacy_authorization(self):
        standalone = SimpleNamespace(default_config={}, config_type={}, config_description={})
        tr.configure(standalone)
        self.assertIs(standalone.default_config[tr.ALLOW], False)
        self.assertEqual(standalone.default_config[tr.RATE], tr.SINGLE)
        self.assertEqual((standalone.default_config[tr.RUNS], standalone.default_config[tr.BUDGET],
                          standalone.default_config[tr.RESERVE]), (1, 0, 0))
        self.assertEqual(standalone.config_type[tr.RUNS], {'min': 1, 'max': 8})
        self.assertEqual(standalone.config_type[tr.BUDGET], {'min': 0, 'max': 480})
        daily = SimpleNamespace(default_config={}, config_type={}, config_description={})
        tr.configure(daily, daily=True)
        self.assertIs(daily.default_config[tr.ALLOW], False)
        self.assertEqual((daily.default_config[tr.SPEND], daily.default_config[tr.RATE],
                          daily.default_config[tr.BUDGET], daily.default_config[tr.RESERVE]),
                         (tr.SPEND_ALL, tr.SINGLE, 180, 0))
        self.assertNotIn(tr.RUNS, daily.default_config)
        self.assertEqual(daily.config_type[tr.RATE]['options'], [tr.SINGLE, tr.DOUBLE])
        self.assertEqual(daily.config_type[tr.SPEND]['options'], [tr.SPEND_ALL, tr.SPEND_PART])
        self.assertEqual(daily.config_type[tr.SPEND]['sub_configs'],
                         {tr.SPEND_PART: [tr.RATE, tr.BUDGET, tr.RESERVE]})
        self.assertIs(daily.default_config[tr.training_options.AUTO], False)
        self.assertEqual(daily.config_type[tr.training_options.AUTO]['sub_configs'],
                         {True: [tr.TARGET, tr.SPEND, tr.ALLOW]})
        self.assertNotIn('本轮精力上限', daily.default_config)
        # 独立入口与一键日常都保留「允许消耗精力领奖」授权门槛，旧文案键不能代替它。
        task = SimpleNamespace(default_config={}, config_type={}, config_description={})
        tr.configure(task)
        task.config = {tr.ALLOW: False, tr.RATE: tr.DOUBLE, '允许双倍领奖（消耗60精力）': True, '本轮精力上限': 60}
        self.assertFalse(tr.authorized(task))
        task.config[tr.ALLOW] = True
        self.assertTrue(tr.authorized(task))
        daily_task = SimpleNamespace(config={tr.SPEND: tr.SPEND_ALL, tr.RATE: tr.DOUBLE,
                                             tr.training_options.AUTO: True, tr.ALLOW: True,
                                             tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE})
        self.assertTrue(tr.authorized(daily_task))
        daily_task.config[tr.ALLOW] = False
        self.assertFalse(tr.authorized(daily_task))
        daily_task.config.update({tr.ALLOW: True, tr.SPEND: tr.SPEND_PART, tr.RATE: 'bad'})
        self.assertFalse(tr.authorized(daily_task))

    def test_exact_single_cost_and_both_initial_selections(self):
        self.task.config[tr.RATE] = tr.SINGLE
        entry = tr.Scene('enter', (1675,987),30,4)
        self.assertIn('未核实实际倍率', self.play(entry, energy=30))
        self.assertEqual(self.clicks[1:], [('training_confirm',(1132,762)), ('training_result',(708,988))])
        self.clicks.clear()
        self.play(entry, initial='double', energy=30)
        self.assertEqual(self.clicks[1:], [('training_double',(1314,477)),
                                          ('training_confirm',(1132,762)), ('training_result',(708,988))])
        self.assertFalse(self.journal.has_pending())

    def test_no_input_when_energy_is_short_and_no_payment_on_changed_rate(self):
        for rate, amount in ((tr.SINGLE, 29), (tr.DOUBLE, 59)):
            self.task.config[tr.RATE] = rate
            self.play(tr.Scene('list',(872,458),amount))
            self.play(tr.Scene('enter',(1675,987),amount,4))
            self.assertEqual(self.moves, [])
        self.task.config[tr.RATE] = tr.SINGLE
        self.play(self.first, 'switch_rate')
        self.assertNotIn('training_confirm', self.moves)

    def test_single_refuses_conflicting_double_receipt(self):
        self.task.config[tr.RATE] = tr.SINGLE
        with self.assertRaisesRegex(RuntimeError, '双倍标记'):
            self.play(self.first, 'conflict')
        self.assertTrue(self.journal.has_pending())
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertNotIn('training_result', self.moves)

    def test_payout_requires_both_prices_and_corresponding_lit_radio(self):
        import numpy as np
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[746:780, 1028:1070] = 220
        frame[472:483, 1309:1320] = 200
        marks = {'payout', 'confirm', 'confirm_text', 'x1', 'x2'}

        def hit(name, x, y, r, b, threshold):
            key = name.removeprefix('training_')
            if key in marks or (key == 'selected' and y < 500) or (key == 'clear' and y > 500):
                return (x+r)//2, (y+b)//2

        def inspect(price):
            text = ([SimpleNamespace(text=price)], [SimpleNamespace(text='x60获取2倍奖励')])
            with patch.object(tr, '_read', side_effect=text), patch.object(tr, '_balance', return_value=30):
                return tr.recognize(frame, self.task, hit, in_run=True)

        self.assertEqual(inspect('x30获取奖励').page, 'single')
        self.assertEqual(inspect('x60获取奖励').page, 'unknown')
        frame[606:617, 1309:1320] = 200
        self.assertEqual(inspect('x30获取奖励').page, 'unknown')
        frame[472:617, 1309:1320] = 0
        self.assertEqual(inspect('x30获取奖励').page, 'unknown')

    def test_double_requires_positive_badge(self):
        clock = [0.]
        self.task.sleep = lambda dt: clock.__setitem__(0, clock[0]+dt)
        with patch.object(tr, 'monotonic', side_effect=lambda: clock[0]), self.assertRaises(RuntimeError):
            self.play(self.first, 'no_badge', initial='double')
        self.assertTrue(self.journal.has_pending())
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertNotIn('training_double', self.moves)

    def test_budget_and_entry_balance_required(self):
        # 无效倍率/读不清精力时不发任何输入；旧周本领奖开关不再能否决历练。
        for rate in (0, '60', 'true'):
            self.task.config.update({tr.ALLOW: False, tr.RATE: rate})
            self.play(self.first)
            self.assertEqual(self.moves, [])
        self.task.config.update({tr.ALLOW: False, tr.RATE: tr.DOUBLE})
        self.play(tr.Scene('battle'))
        self.assertEqual(self.moves,['combat'])
        self.moves.clear()
        # 领奖页余额低于入场前余额：独立入口仍拒绝提交，不按被改小的读数扣费。
        result, receipt = self.standalone(tr.DOUBLE, 1, 60, outcome='changed')
        self.assertIn('未提交领取', result)
        self.assertNotIn('training_confirm', self.moves)
        self.assertFalse(receipt.submitted)
        self.assertFalse(self.journal.has_pending())

    def test_uncertain_submission_prevents_new_round(self):
        with self.assertRaisesRegex(RuntimeError,'interrupted'):
            self.play(self.first,'interrupt')
        self.assertTrue(self.journal.has_pending())
        with self.assertRaises(RuntimeError):
            self.play(self.first)
        self.assertEqual(self.moves.count('training_confirm'),1)

    def test_cost_estimate_never_exceeds_budget_and_matches_run_policy(self):
        target = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.training_options.AUTO: True,
                  tr.ALLOW: True, tr.SPEND: tr.SPEND_ALL}
        # 一键日常不再由倍率/场数/预算/预留配置推导预计：统一按 999 场上限、双倍 60/场展示。
        for legacy in ({}, {tr.RATE: tr.SINGLE, tr.RUNS: 1, tr.BUDGET: 30, tr.RESERVE: 120},
                       {tr.RATE: tr.DOUBLE, tr.RUNS: 8, tr.BUDGET: 480}):
            config = {**target, **legacy}
            with self.subTest(legacy=legacy):
                plan = tr.estimate(config, daily=True)
                self.assertIsNone(plan.reason)
                self.assertEqual((plan.max_runs, plan.max_energy), (999, 999*60))
                self.assertEqual((plan.rate, plan.cost, plan.runs, plan.budget),
                                 (tr.DOUBLE, 60, 999, 30*999))
                self.assertIn('双倍优先', plan.text())
                self.assertIn('低于 30 停止', plan.text())
                self.assertNotIn('预计最多', plan.text())
                # 实际策略：精力充足、每场都核对通过时，run_rounds 实际开打的场数与预计一致。
                self.task.config = dict(config)
                policy = tr.RunPolicy.read(self.task, daily=True)
                self.assertEqual(policy, tr.RunPolicy(30, 999, 30*999, 0, True))
                self.assertTrue(policy.verify_each)
                calls = []
                def done(*args, receipt, **kwargs):
                    calls.append(receipt)
                    receipt.submitted = receipt.verified = receipt.exited = True
                    receipt.energy_before = 60000-len(calls)*60
                    receipt.charged = 60
                    return '模拟结算'
                with patch.object(tr, 'execute', side_effect=done):
                    tr.run_rounds(policy, self.task, Mock(), Mock(), self.journal, Mock(), lambda: None,
                                  target=tr.EXERCISE, direct_only=True, auto_rate=True)
                self.assertEqual(len(calls), 999)
        denied = tr.estimate({**target, tr.ALLOW: False}, daily=True)
        self.assertIn('未授权', denied.reason)
        self.assertEqual((denied.max_runs, denied.max_energy), (0, 0))
        for rate, energy in ((tr.SINGLE, 30), (tr.DOUBLE, 60)):
            # 独立入口旧配置没有场数和预算键：按单场估计。
            plan = tr.estimate({tr.ALLOW: True, tr.RATE: rate})
            self.assertEqual((plan.runs, plan.max_runs, plan.max_energy), (1, 1, energy))
            self.assertIn(f'最多 1 场、{energy} 精力', plan.text())

    def test_daily_mixes_charged_rates_by_actual_balance_and_stops_when_next_round_short(self):
        # 消耗全部模式：实选倍率只由领奖页余额决定；RATE/RUNS/BUDGET/RESERVE 不参与。
        self.task.config.update({tr.ALLOW: True, tr.SPEND: tr.SPEND_ALL, tr.RATE: tr.SINGLE,
                                 tr.RUNS: 1, tr.BUDGET: 30, tr.RESERVE: 120,
                                 tr.training_options.AUTO: True, tr.TARGET: '日常筹备',
                                 '日常筹备': tr.EXERCISE})
        policy = tr.RunPolicy.read(self.task, daily=True)
        self.assertEqual(policy, tr.RunPolicy(30, 999, 30*999, 0, True))
        for removed in ('fallback_single','next_cost'):
            self.assertFalse(hasattr(policy, removed))
        plan = tr.estimate({**self.task.config, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE}, daily=True)
        self.assertIn('余额 ≥60 精力用双倍 60', plan.text())
        self.assertIn('余额 30–59 自动用单倍 30', plan.text())
        calls = []

        def done(*args, **kwargs):
            receipt = kwargs['receipt']
            self.assertNotIn('round_cost', kwargs)
            self.assertNotIn('daily_fallback', kwargs)
            index = len(calls)
            charged, before = ((60, 180), (30, 120), (60, 90), (30, 30))[index]
            calls.append((charged, kwargs['expected_energy']))
            receipt.submitted = receipt.verified = receipt.exited = True
            receipt.energy_before = before
            receipt.charged = charged
            return '模拟结算'

        with patch.object(tr, 'execute', side_effect=done):
            result = tr.run_rounds(policy, self.task, Mock(), Mock(), self.journal, Mock(), lambda: None,
                                   target=tr.EXERCISE, direct_only=True, auto_rate=True, receipt=tr.TrainingReceipt())
        self.assertEqual(calls, [(60, None), (30, 120), (60, 90), (30, 30)])
        self.assertIn('第 1 场：模拟结算', result)
        self.assertIn('第 4 场：模拟结算', result)
        self.assertNotIn('第 5 场', result)
        self.assertTrue(result.endswith('剩余精力不足以领取下一场，已停止'))
        self.assertFalse(self.journal.has_pending())

    def test_standalone_policy_reads_runs_and_old_config_stays_single(self):
        task = SimpleNamespace(default_config={}, config_type={}, config_description={})
        tr.configure(task)
        self.assertEqual((task.default_config[tr.RUNS], task.default_config[tr.BUDGET]), (1, 0))
        self.assertEqual(task.config_type[tr.RUNS], {'min': 1, 'max': 8})
        self.assertEqual(task.config_type[tr.BUDGET], {'min': 0, 'max': 480})
        for rate, fee in ((tr.SINGLE, 30), (tr.DOUBLE, 60)):
            # 旧独立配置没有场数和预算键；OK 补入默认 1 场、预算 0，两种情况都只打一场。
            for saved in ({}, {tr.RUNS: 1, tr.BUDGET: 0}):
                self.task.config = {tr.ALLOW: True, tr.RATE: rate, **saved}
                self.assertEqual(tr.RunPolicy.read(self.task), tr.RunPolicy(fee, 1, fee))
        self.task.config = {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 60}
        self.assertEqual(tr.RunPolicy.read(self.task), tr.RunPolicy(30, 3, 60))
        for runs, budget, reason in ((3, 0, '总精力预算'), (9, 60, '无效'), (3, 481, '无效'), ('3', 60, '无效')):
            self.task.config.update({tr.RUNS: runs, tr.BUDGET: budget})
            with self.subTest(runs=runs, budget=budget), self.assertRaisesRegex(tr.TrainingSkip, reason):
                tr.RunPolicy.read(self.task)
        # 未授权：不读取场数和预算，只保留接手当前战斗的单场策略。
        self.task.config.update({tr.ALLOW: False, tr.RUNS: 3, tr.BUDGET: 60})
        self.assertEqual(tr.RunPolicy.read(self.task), tr.RunPolicy(30, 1, 30))

    def test_daily_default_uses_full_stamina_capacity(self):
        task = SimpleNamespace(default_config={}, config_type={}, config_description={})
        tr.configure(task, daily=True)
        self.assertEqual((task.default_config[tr.SPEND], task.default_config[tr.RATE],
                          task.default_config[tr.BUDGET], task.default_config[tr.RESERVE]),
                         (tr.SPEND_ALL, tr.SINGLE, 180, 0))
        self.assertIs(task.default_config[tr.ALLOW], False)
        self.assertNotIn(tr.RUNS, task.default_config)
        self.assertEqual(task.config_type[tr.BUDGET], {'min': 0, 'max': 480})
        self.assertIn(tr.RESERVE, task.config_type)
        self.assertIn(tr.BUDGET, task.config_tooltip)
        self.assertEqual(task.config_type[tr.RATE]['options'], [tr.SINGLE, tr.DOUBLE])
        self.assertIs(task.default_config[tr.training_options.AUTO], False)
        self.assertEqual(task.config_type[tr.training_options.AUTO]['sub_configs'],
                         {True: [tr.TARGET, tr.SPEND, tr.ALLOW]})
        self.assertIn(tr.training_options.AUTO, task.config_description)

    def test_standalone_estimate_follows_runs_and_budget(self):
        for rate, runs, budget, count, energy in ((tr.SINGLE, 3, 60, 2, 60), (tr.DOUBLE, 3, 120, 2, 120),
                                                  (tr.SINGLE, 1, 0, 1, 30), (tr.DOUBLE, 8, 480, 8, 480)):
            with self.subTest(rate=rate, runs=runs, budget=budget):
                plan = tr.estimate({tr.ALLOW: True, tr.RATE: rate, tr.RUNS: runs, tr.BUDGET: budget})
                self.assertEqual((plan.max_runs, plan.max_energy), (count, energy))
        plan = tr.estimate({tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 0})
        self.assertIn('总精力预算', plan.reason)
        plan = tr.estimate({tr.ALLOW: True, tr.RATE: tr.DOUBLE, tr.RUNS: 1, tr.BUDGET: 30})
        self.assertIn('低于单场', plan.reason)

    def standalone(self, rate, runs, budget, start=None, outcome=None, **kwargs):
        self.moves.clear()
        self.task.config.update({tr.ALLOW: True, tr.RATE: rate, tr.RUNS: runs, tr.BUDGET: budget})
        receipt = tr.TrainingReceipt()
        result = self.play(start or tr.Scene('list',(872,458),240), outcome, direct_only=False,
                           policy=tr.RunPolicy.read(self.task), receipt=receipt, **kwargs)
        return result, receipt

    def test_standalone_budget_includes_first_round(self):
        for rate, budget, initial in ((tr.SINGLE, 60, 'single'), (tr.DOUBLE, 120, 'double')):
            with self.subTest(rate=rate, budget=budget):
                result, receipt = self.standalone(rate, 3, budget, initial=initial)
                self.assertEqual(self.moves.count('training_confirm'), 2)
                self.assertEqual(self.moves.count('training_enter'), 2)
                self.assertEqual(self.moves.count('training_travel'), 1)
                self.assertEqual(receipt.planned_runs, 3)
                self.assertEqual(sum(r.verified and r.exited for r in receipt.rounds), 2)
                self.assertIn('预算或剩余精力不足', result)
                self.assertFalse(self.journal.has_pending())

    def test_standalone_retry_continues_and_last_round_exits(self):
        result, receipt = self.standalone(tr.SINGLE, 3, 90, outcome='retry')
        self.assertEqual(self.moves.count('training_retry'), 2)
        self.assertEqual(self.moves.count('training_confirm'), 3)
        self.assertEqual(self.moves.count('training_result'), 1)
        # 独立入口仍是旧预算策略；「消耗：30 再来一次」本身也是一次实付续战费：
        # 240 → 领奖30 → 210 → 续战30 → 180 → 领奖30 → 150 → 续战30 → 120（下一场领奖页实读）。
        self.assertEqual([r.energy_before for r in receipt.rounds], [240, 180, 120])
        self.assertEqual([r.retry_cost for r in receipt.rounds], [30, 30, None])
        self.assertFalse(receipt.rounds[-1].restarted)
        self.assertEqual(result.count('已核验'), 2)
        self.assertFalse(self.journal.has_pending())

    def test_standalone_retry_uses_estimate_then_checks_actual_balance_before_claim(self):
        # 原地续战按预计余额决定；实际多扣时下一场打完也不提交领取。
        result, receipt = self.standalone(tr.SINGLE, 3, 90, outcome='retry_charged')
        self.assertEqual(self.moves.count('training_retry'), 1)
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertIn('未提交领取', result)
        self.assertFalse(receipt.rounds[1].submitted)
        self.assertFalse(self.journal.has_pending())
        # 预计余额不够下一场时不点「再来一次」。
        result, receipt = self.standalone(tr.SINGLE, 3, 90, start=tr.replace(self.first, energy=50),
                                          outcome='retry', energy=50)
        self.assertEqual(self.moves.count('training_retry'), 0)
        self.assertEqual(self.moves.count('training_confirm'), 1)

    def test_standalone_allows_one_point_of_natural_recovery_before_claim(self):
        result, receipt = self.standalone(tr.SINGLE, 1, 30, outcome='natural_regen')
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertTrue(receipt.verified)
        self.assertIn('已按单倍提交', result)

    def test_standalone_takeover_mid_battle_never_claims_or_continues(self):
        result, receipt = self.standalone(tr.SINGLE, 3, 90, start=tr.Scene('battle'))
        self.assertEqual(self.moves, ['combat'])
        self.assertEqual(len(receipt.rounds), 1)
        self.assertFalse(receipt.submitted)
        self.assertIn('未领取或放弃奖励', result)

    def test_standalone_chain_stops_without_resubmitting(self):
        # 扣减异常：下一场入场前读数不符，不再入场。
        result, receipt = self.standalone(tr.SINGLE, 3, 90, outcome='wrong_deduction')
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertEqual(self.moves.count('training_enter'), 1)  # 退回入口再进：入场前核对
        self.assertIn('扣减不符', result)
        # 余额不足：首场后剩余不够一场。
        result, receipt = self.standalone(tr.SINGLE, 3, 90, start=tr.replace(self.first, energy=50), energy=50)
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertIn('剩余精力不足', result)
        # 授权变化：下一场不再发送任何输入。
        result, receipt = self.standalone(tr.SINGLE, 3, 90, outcome='revoke')
        self.assertEqual(self.moves[-1], 'training_result')
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertIn('授权', result)
        # 回执不明：保留待核记录，不重试。
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            self.standalone(tr.SINGLE, 3, 90, outcome='interrupt')
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertTrue(self.journal.has_pending())

    def test_standalone_window_loss_or_stop_between_rounds_does_not_resubmit(self):
        def guard():
            if 'training_result' in self.moves:
                raise RuntimeError('历练窗口或客户区变化')
        with self.assertRaisesRegex(RuntimeError, '窗口'):
            self.standalone(tr.SINGLE, 3, 90, guard=guard)
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertFalse(self.journal.has_pending())

    def test_cost_estimate_gives_reason_instead_of_promise(self):
        base = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.training_options.AUTO: True,
                tr.ALLOW: True, tr.SPEND: tr.SPEND_ALL, tr.RATE: tr.DOUBLE}
        cases = (
            ({tr.TARGET: tr.OFF}, '未启用'), ({tr.training_options.AUTO: False}, '未启用'),
            ({tr.training_options.AUTO: 'true'}, '未启用'),
            ({tr.TARGET: '重案回顾', '重案回顾': '永恒与瞬息'}, '重案回顾'),
            ({'日常筹备': '请选择副本'}, '副本'), ({tr.TARGET: '不存在的分类'}, '副本'))
        for change, reason in cases:
            with self.subTest(change=change):
                plan = tr.estimate({**base, **change}, daily=True)
                self.assertIn(reason, plan.reason)
                self.assertEqual((plan.max_runs, plan.max_energy), (0, 0))
                self.assertIn('不消耗精力', plan.text())
                self.assertNotIn('最多', plan.text())
        # 消耗全部模式不读取旧预算/场数/预留/倍率；授权关闭则明确不消耗。
        for legacy in ({tr.RUNS: 9}, {tr.RUNS: '3'}, {tr.BUDGET: -1}, {tr.BUDGET: 0}, {tr.BUDGET: 29},
                       {tr.RESERVE: 9999},
                       {tr.RATE: '60'}, {tr.RATE: 0}):
            with self.subTest(legacy=legacy):
                plan = tr.estimate({**base, **legacy}, daily=True)
                self.assertIsNone(plan.reason)
                self.assertEqual((plan.max_runs, plan.max_energy), (999, 999*60))
                self.assertIn('双倍优先', plan.text())
        for denied in (False, 'true'):
            plan = tr.estimate({**base, tr.ALLOW: denied}, daily=True)
            self.assertIn('未授权', plan.reason)
            self.assertEqual((plan.max_runs, plan.max_energy), (0, 0))
        # 独立入口同样必须明确授权；未授权时即使倍率/预算看似可用也不承诺消费。
        plan = tr.estimate({tr.ALLOW: False, tr.RATE: tr.DOUBLE})
        self.assertIn('未授权', plan.reason)
        self.assertNotIn('最多', plan.text())
        for config, reason in (({tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 0}, '总精力预算'),
                               ({tr.ALLOW: True, tr.RATE: tr.DOUBLE, tr.RUNS: 1, tr.BUDGET: 30}, '低于单场')):
            plan = tr.estimate(config)
            self.assertIn(reason, plan.reason)
            self.assertIn('不消耗精力', plan.text())
            self.assertNotIn('最多', plan.text())
