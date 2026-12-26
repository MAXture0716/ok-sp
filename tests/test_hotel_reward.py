"""旅馆住宿激励的单次领奖和按局计数。只替换画面文字和输入，不连接游戏。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules import hotel, hotel_fight, hotel_reward as reward, hotel_special as special
from src.daily_flow.modules.hotel_progress import HotelRound
from tests import test_hotel_flow as flows

SINGLE, DOUBLE = special.REWARD_MULT_OPTIONS


def offer(energy=179, **changes):
    page = {special.MODAL_TITLE: '住宿激励', reward.BODY: '消耗精力获得住宿激励', reward.GIVE_UP: '放弃'}
    for name, (cost, price, button) in reward.BUTTONS.items():
        page[price], page[button] = f'x{cost}', name
    names = {'title': special.MODAL_TITLE, 'body': reward.BODY, 'price': reward.BUTTONS[SINGLE][1],
             'button': reward.BUTTONS[SINGLE][2]}
    page.update({names[key]: value for key, value in changes.items()})
    return {**page, 'energy': f'{energy}/240'}


def energy(value):
    return {'energy': f'{value}/240'}


GOT = {reward.RECEIVED: '已获得'}


class ClaimOnceTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = ActionJournal(Path(folder.name)/'pending.json', Path(folder.name)/'estate.txt')
        self.pressed = []
        self.native = NS(point=None, click_client=Mock(side_effect=self.click))
        self.config = {special.CFG_CLAIM_REWARD: True}

    def click(self, label, point, guard):
        """照真实输入的顺序：先核对，光标落稳后再核对一次，都过了才按下。"""
        self.native.point = None
        guard()
        self.native.point = point
        guard()
        self.pressed.append((label, point))

    def claim(self, *pages, last=None, seconds=.125):
        """依次给出各帧；用完后一直停在 last。"""
        shown = [*pages, last or {}]
        order = iter(range(len(pages)))

        self.frames = 0

        def read():
            if self.pressed:
                self.frames += 1
            return np.broadcast_to(np.uint8(100+next(order, len(pages))), (1080, 1920, 3))   # 亮度就是第几帧

        def line(crop, det):
            self.assertFalse(det)
            return [[(shown[crop[0, 0, 0]-100].get('energy', ''), .99)]]
        task = NS(config=self.config, sleep=Mock(), executor=NS(ocr_lib=lambda name: NS(ocr=line)))
        with patch.object(reward, 'monotonic', new=lambda: self.frames*seconds), \
             patch.object(reward, '_read', new=lambda frame, _, *box: tuple(
                filter(None, [shown[frame[0, 0, 0]-100].get(box, '')]))):
            return reward.claim_once(task, self.native, self.journal, read, Mock())

    def test_single_and_double_with_deduction_and_receipt(self):
        for name, cost, x in ((SINGLE, 60, 1007), (DOUBLE, 120, 1355)):
            with self.subTest(name):
                self.config[special.CFG_REWARD_MULT] = name
                self.pressed.clear()
                # 弹窗淡入时先漏读一帧；按下前再核对一帧；点击后旧数字还会留一两帧，领取期间也可能恢复 1 点。
                self.assertEqual(self.claim({}, *[offer()]*4, energy(179), {}, energy(180-cost), GOT, GOT), (cost, ''))
                self.assertEqual(self.pressed, [('hotel_'+name, (x, 760))])
                self.assertFalse(self.journal.has_pending())

    def test_receipt_confirms_even_if_the_deduction_was_missed(self):
        """奖励页盖住了余额，读不到；或者只读错过一次、几次读到的都不一样，后来又读对了。"""
        for after in ([GOT, GOT], [energy(59), GOT, GOT], [energy(59), energy(58), energy(59), GOT, GOT],
                      [energy(119) | GOT, GOT], [energy(59), energy(59), energy(119), GOT, GOT], [GOT, energy(59) | GOT, GOT]):
            with self.subTest(after=after):
                self.pressed.clear()
                self.assertEqual(self.claim(*[offer()]*4, *after), (60, ''))
                self.assertEqual(self.frames, len(after))
                self.assertEqual(len(self.pressed), 1)
                self.assertFalse(self.journal.has_pending())
            self.journal.path.unlink(missing_ok=True)

    def test_slow_reader_catches_the_receipt_before_timeout(self):
        self.assertEqual(self.claim(*[offer()]*4, *[{}]*37, GOT, GOT, seconds=.25), (60, ''))
        self.assertEqual(len(self.pressed), 1)
        self.assertFalse(self.journal.has_pending())

    def test_popup_that_changes_after_the_check_gets_no_click(self):
        """三帧核对过以后、真正按下之前，弹窗关了或内容变了：一次都不按，也不留待核记录。"""
        for name, now in (('弹窗关了', {}), ('换成别的弹窗', offer(title='客房寻珍')), ('费用变了', offer(price='x80')),
                          ('按钮变了', offer(button='')), ('精力少了', offer(119)), ('精力多出不止 1 点', offer(181))):
            with self.subTest(name):
                self.native.click_client.reset_mock()
                spent, reason = self.claim(*[offer()]*3, now, last={})
                self.assertEqual((spent, self.pressed, self.native.click_client.call_count), (0, [], 1))
                self.assertIn('没有核对上，未领取', reason)
                self.assertFalse(self.journal.has_pending())

    def test_one_point_of_recovery_before_the_click_is_fine(self):
        self.assertEqual(self.claim(*[offer(179)]*3, offer(180), energy(180), energy(120), last=GOT), (60, ''))
        self.assertEqual(len(self.pressed), 1)

    def test_a_frame_misread_at_the_last_moment_only_starts_the_check_again(self):
        ready = [offer()]*3
        self.assertEqual(self.claim(*ready, offer(price=''), *ready, offer(), energy(119), last=GOT), (60, ''))
        self.assertEqual((len(self.pressed), self.native.click_client.call_count), (1, 2))
        self.pressed.clear()
        spent, reason = self.claim(*[*ready, {}]*3, last=offer())     # 一直在变：三次以后停下
        self.assertEqual((spent, self.pressed), (0, []))
        self.assertIn('一直在变，没有点击', reason)
        self.assertFalse(self.journal.has_pending())

    def test_record_that_cannot_be_withdrawn_stops_the_claim(self):
        with patch.object(self.journal, 'withdraw_unsent', return_value=False), \
             self.assertRaisesRegex(RuntimeError, '记录未能撤回'):
            self.claim(*[offer()]*3, last={})
        self.assertEqual(self.pressed, [])
        self.assertTrue(self.journal.has_pending())

    def test_unknown_price_button_or_page_is_never_clicked(self):
        for changes in ({'price': 'x80'}, {'price': ''}, {'price': 'x600'}, {'button': '领取'}, {'button': ''},
                        {'title': '客房寻珍'}, {'body': '确认购买'}):
            with self.subTest(changes):
                spent, reason = self.claim(last=offer(**changes))
                self.assertEqual(spent, 0)
                self.assertIn('没有核对上，未领取', reason)
        self.assertEqual(self.claim(last={**offer(), 'energy': '179'})[0], 0)  # 读不出精力
        self.native.click_client.assert_not_called()
        self.assertFalse(self.journal.has_pending())

    def test_every_digit_is_inside_the_strip_that_is_read(self):
        """数字靠右排：位数多一位就往左多伸十来个像素，左边的图标不能截进来。"""
        seen = []
        ocr = lambda strip, det: seen.append(strip) or [[('150/240', .99)]]
        task = NS(executor=NS(ocr_lib=lambda name: NS(ocr=ocr)))
        for digits, icon, text in ((2, 1718, 1760), (3, 1705, 1750), (4, 1693, 1738)):
            for light in (230, 120):        # 淡出时字变暗
                with self.subTest(digits=digits, light=light):
                    frame = np.zeros((1080, 1920, 3), np.uint8)
                    frame[46:72, icon:icon+31] = frame[46:72, 1844:1862] = light
                    frame[46:72, text:1830:8] = frame[46:72, text+1:1830:8] = light
                    self.assertEqual(reward.energy(frame, task), 150)
                    strip = seen.pop()
                    self.assertEqual(strip.shape[1], 1841-text+6)
                    self.assertFalse(strip[:, :6].any())
        self.assertIsNone(reward.energy(np.zeros((1080, 1920, 3), np.uint8), task))
        self.assertFalse(seen)

    def test_not_enough_energy_is_reported_without_a_click(self):
        self.config[special.CFG_REWARD_MULT] = DOUBLE
        self.assertEqual(self.claim(last=offer(119)), (None, '精力 119 不够双倍领取的 120，未领取住宿激励'))
        self.native.click_client.assert_not_called()

    def test_giving_up_repeats_a_lost_click_and_never_touches_another_button(self):
        for lost, closed in ((0, True), (2, True), (3, False)):
            with self.subTest(lost=lost):
                clicks = []
                native = NS(click_client=lambda label, point, guard: (guard(), clicks.append((label, point))))
                with patch.object(reward, 'popup', side_effect=lambda *a: len(clicks) <= lost), \
                     patch.object(reward, '_text', side_effect=lambda f, t, box: '放弃' if len(clicks) <= lost else ''):
                    self.assertEqual(reward.decline(NS(sleep=lambda s: None), native, lambda: None, lambda: None), closed)
                self.assertEqual(clicks, [('hotel_放弃', (620, 760))]*min(lost+1, 3))

    def test_unclear_result_keeps_the_record_and_is_never_resent(self):
        ready = [offer()]*4
        for after, last, frames, cause in (
                ([], offer(), 80, '未读到精力扣减'),
                ([energy(59), {}, energy(59)], energy(59), 4, '精力变为 59，与费用不符'),
                # 明明白白读到了不对的余额：「已获得」同时出现、在它前面或后面出现，都不能算领到
                ([], energy(59) | GOT, 2, '精力变为 59，与费用不符'),
                ([GOT], energy(59) | GOT, 3, '精力变为 59，与费用不符'),
                ([energy(59), energy(59)], GOT, 4, '精力变为 59，与费用不符'),
                ([GOT, *[energy(59)]*3], GOT, 4, '精力变为 59，与费用不符'),
                ([energy(119), GOT, {}, GOT], {}, 80, '未读到连续两帧「已获得」')):
            with self.subTest(cause, after=after, last=last):
                self.pressed.clear()
                with self.assertRaisesRegex(RuntimeError, '结果不明，已保留记录，不重试') as error:
                    self.claim(*ready, *after, last=last)
                self.assertEqual(str(error.exception.__cause__), cause)
                self.assertEqual(self.frames, frames)
                self.assertIn('住宿激励领奖未核验', self.journal._read()['uncertain'])
                with self.assertRaises(PendingOperationError):
                    self.claim(*ready, energy(119), last=GOT)
                self.assertEqual(len(self.pressed), 1)
            self.journal.path.unlink(missing_ok=True)

    def test_setting_changed_before_the_click_sends_nothing(self):
        def click(label, point, guard):
            self.config[special.CFG_REWARD_MULT] = DOUBLE
            guard()
            self.fail('设置已变化，不应继续点击')
        self.native.click_client.side_effect = click
        with self.assertRaisesRegex(RuntimeError, '结果不明'):
            self.claim(*[offer()]*3, energy(119), last=GOT)


def after_popup(result):
    """领奖替身：读到弹窗关掉为止，再给出结果。"""
    def claim_once(task, native, journal, read, guard):
        while read()[0] == 'popup':
            pass
        if isinstance(result, Exception):
            raise result
        return result
    return Mock(side_effect=claim_once)


class RoundTests(TestCase):
    """第四层精英房（5/12）从进门到退出。画面、战斗和领奖结果都是替身。"""
    QUIT = [('pause', None), ('confirm', None), ('ended', None), ('unknown', None), ('register', None)]

    def setUp(self):
        self.decline = Mock(return_value=True)

    def play(self, after, *, claim=True, claimed=(60, ''), battle='看到战斗胜利横幅，已松键，交回旅馆复核', walk_in=True):
        scene, room, case = flows.scene, (5, 12), flows.HotelFlowTests()

        def direction(frame, *args, track=None, **kwargs):
            if frame[0] == 'door' and frame[1] == (4, 12):
                if track is not None:
                    track.kind, track.x, track.y = '精英门', 950, 230
                return '靠近精英门', 'w'

        def chest(frame, task):
            return ('领取宝箱奖励', 'f') if frame[0] == 'chest' else None
        case.near = {'住宿激励': ('chest',)}
        self.receipt, self.claims = HotelRound(), after_popup(claimed)
        config = {special.CFG_FOUR_FLOOR: True, special.CFG_CLAIM_REWARD: claim}
        scenes = [scene('door', (4, 12), 'I')]*walk_in + [scene('start', room, 'I')] + [
            scene(kind, room if where else None, 'I' if where else None) for kind, where in after]
        real, case.direction = hotel.run_hotel, direction
        with patch.object(hotel, 'run_hotel', lambda *a: real(*a, self.receipt)), \
             patch.object(special, 'reward_interact_action', side_effect=chest), \
             patch.object(special, 'reward_hud_visible', side_effect=lambda f, *a: f[0] in ('chest', 'seen')), \
             patch.object(special, 'pause_quit_action', side_effect=lambda f, *a: f[0] == 'pause' and ('退出战斗', (210, 987))), \
             patch.object(special, 'quit_confirm_action', side_effect=lambda f, *a: f[0] == 'confirm' and ('确认', (1130, 760))), \
             patch.object(special, 'abort_summary_exit', side_effect=lambda f, *a: f[0] == 'ended' and special.ABORT_EXIT), \
             patch.object(hotel.hotel_reward, 'popup', side_effect=lambda f, *a: f[0] == 'popup'), \
             patch.object(hotel.hotel_reward, 'claim_once', self.claims), \
             patch.object(hotel.hotel_reward, 'decline', self.decline):
            result = case.simulate(scenes, config=config, battle_result=battle)
            self.info = case.info
            return result

    def test_elite_claim_and_confirmed_exit_is_one_round(self):
        message, actions = self.play([('battle', None), ('chest', 1), ('popup', None), ('seen', 1), *self.QUIT])
        self.assertIn('四层速刷完成', message)
        self.assertEqual(actions, ['w', 'f', 'combat', 'f', 'esc', 'hotel_退出战斗', 'hotel_确认退出战斗', 'hotel_四层速刷退出'])
        self.assertEqual((self.receipt.won, self.receipt.claimed, self.receipt.skipped), ({(5, 12)}, {(5, 12): 60}, set()))
        self.assertTrue(self.receipt.complete)
        self.claims.assert_called_once()
        self.info.assert_any_call('旅馆奖励', '5/12 住宿激励已领取，费用为 60 精力')

    def test_walks_to_the_chest_before_claiming(self):
        message, actions = self.play([('battle', None), ('seen', 1), ('chest', 1), ('popup', None), ('seen', 1), *self.QUIT])
        self.assertIn('四层速刷完成', message)
        self.assertEqual(actions[2:6], ['combat', ('to', '住宿激励'), 'f', 'esc'])
        self.assertTrue(self.receipt.complete)

    def test_started_inside_the_elite_room_it_still_leaves_after_the_claim(self):
        message, actions = self.play([('battle', None), ('chest', 1), ('popup', None), ('seen', 1), *self.QUIT],
                                     walk_in=False)
        self.assertIn('四层速刷完成', message)
        self.assertEqual(actions[:4], ['f', 'combat', 'f', 'esc'])
        self.assertTrue(self.receipt.complete)

    def test_claim_switched_off_is_recorded_as_skipped(self):
        message, actions = self.play([('battle', None), ('chest', 1), ('seen', 1), *self.QUIT], claim=False)
        self.assertIn('四层速刷完成', message)
        self.assertEqual((self.receipt.claimed, self.receipt.skipped), ({}, {(5, 12)}))
        self.assertTrue(self.receipt.complete)
        self.claims.assert_not_called()

    def test_full_run_counts_after_leaving_the_checkout_page(self):
        for gift in ((), (flows.scene('gift'),)):     # 首次通关先弹一页「已获得」，关掉才是结算页
            with self.subTest(gift=len(gift)):
                self.leave_checkout(gift)

    def test_free_rewards_only_after_proven_checkout(self):
        def collect(task, native, journal, read, guard):
            self.assertEqual(read()[0], 'register')
            return '没认出旅馆大厅，未领免费奖励'
        with patch.object(hotel.hotel_free, 'collect', collect):
            self.leave_checkout((), collect_free=True)

    def leave_checkout(self, gift, collect_free=False):
        scene, room, case = flows.scene, (12, 12), flows.HotelFlowTests()
        receipt, real = HotelRound(collect_free=collect_free), hotel.run_hotel
        with patch.object(hotel, 'run_hotel', lambda *a: real(*a, receipt)), \
             patch.object(special, 'reward_interact_action', side_effect=lambda f, *a, **k: (
                 ('领取宝箱奖励', 'f') if f[0] == 'chest' else None)), \
             patch.object(special, 'checkout_prompt', side_effect=lambda f, *a: f[0] in ('chest', 'check')), \
             patch.object(special, 'reward_hud_visible', side_effect=lambda f, *a: f[0] == 'chest'), \
             patch.object(special, 'checkout_action', side_effect=lambda f, *a, **k: f[0] == 'check' and ('退房离店', 'f')), \
             patch.object(special, 'summary_exit', side_effect=lambda f, *a: f[0] == 'end' and special.SUMMARY_EXIT), \
             patch.object(special, 'blank_overlay_action', side_effect=lambda f, *a: f[0] == 'gift' and special.BLANK_CONTINUE), \
             patch.object(hotel.hotel_reward, 'popup', side_effect=lambda f, *a: f[0] == 'popup'), \
             patch.object(hotel.hotel_reward, 'claim_once', after_popup((60, ''))):
            message, actions = case.simulate(
                [scene('start', room, 'I'), scene('battle'), scene('chest', room, 'I'), scene('popup')]
                + [scene('check', room, 'I'), *gift, scene('end'), scene('unknown'), scene('register')],
                config={special.CFG_CLAIM_REWARD: True})
        self.assertEqual(message, '旅馆已完成，没认出旅馆大厅，未领免费奖励。住宿激励已领取 1 次。' if collect_free else
                         '已点击退房结算页退出，住宿激励已领取 1 次，未重新挑战。')
        self.assertEqual(actions, ['f', 'combat', 'f', 'f'] + ['hotel_点击空白处关闭']*len(gift) + ['hotel_退出退房结算'])
        self.assertEqual((receipt.won, receipt.claimed, receipt.complete), ({room}, {room: 60}, True))

    def test_battle_timeout_is_not_a_win(self):
        message, actions = self.play([('battle', None)]*4 + [('unknown', 1)]*60, battle=hotel_fight.HUD_TIMEOUT)
        self.assertIn('停止', message)
        self.assertNotIn('hotel_退出战斗', actions)
        self.assertEqual((self.receipt.won, self.receipt.complete), (set(), False))

    def test_chest_out_of_reach_only_saves_the_run_to_come_back(self):
        message, actions = self.play([('battle', None)] + [('seen', 1)]*40)
        self.assertIn('无法保留进度重进', message)
        self.assertEqual(actions[:5], ['w', 'f', 'combat', ('to', '住宿激励'), 'esc'])
        self.assertEqual((self.receipt.won, self.receipt.complete), ({(5, 12)}, False))

    def test_too_little_energy_goes_on_but_is_no_complete_round(self):
        pages, short = [('battle', None), ('chest', 1), ('popup', None), ('seen', 1), *self.QUIT], '精力 19 不够单倍领取的 60，未领取住宿激励'
        message, actions = self.play(pages, claimed=(None, short))
        self.assertEqual(message, f'四层速刷完成：{short}，已退出结算页。')
        self.assertEqual(actions[-3:], ['hotel_退出战斗', 'hotel_确认退出战斗', 'hotel_四层速刷退出'])
        self.assertEqual((self.receipt.left, self.receipt.claimed, self.receipt.complete), (True, {}, False))
        self.decline.return_value = False       # 弹窗关不掉，就停在弹窗前
        message, actions = self.play(pages, claimed=(None, short))
        self.assertIn(short, message)
        self.assertEqual((actions[-1], self.receipt.left), ('f', False))

    def test_refused_or_unclear_claim_stops_the_round(self):
        pages = [('battle', None), ('chest', 1), ('popup', None), ('seen', 1), *self.QUIT]
        message, actions = self.play(pages, claimed=(0, '住宿激励的倍率、费用或精力没有核对上，未领取，请手动处理'))
        self.assertIn('没有核对上', message)
        self.assertEqual((actions[-1], self.receipt.complete), ('f', False))
        self.decline.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, '结果不明'):
            self.play(pages, claimed=RuntimeError('住宿激励领奖结果不明，已保留记录，不重试'))
        self.assertEqual((self.receipt.claimed, self.receipt.complete), ({}, False))

    def test_popup_we_did_not_open_is_left_alone(self):
        message, _ = self.play([('battle', None), ('door', 1), ('popup', None)])
        self.assertEqual(message, special.MODALS['住宿激励'])
        self.claims.assert_not_called()

    def test_exit_must_reach_a_page_outside_the_run(self):
        message, _ = self.play([('battle', None), ('chest', 1), ('popup', None), ('seen', 1), ('pause', None),
                                ('confirm', None), ('ended', None)] + [('unknown', None)]*90)
        self.assertIn('未确认回到旅馆或大世界，本局不计入完成', message)
        self.assertFalse(self.receipt.complete)
