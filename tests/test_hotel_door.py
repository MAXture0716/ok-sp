"""旅馆选门导航的核心分支；不发送实际输入。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.modules import hotel_door


class DoorBox(SimpleNamespace):
    def center(self):
        return round(self.x+self.width/2), round(self.y+self.height/2)


class RegionOCR(Mock):
    """用原有裁区样例模拟 OK 的整帧返回坐标，Mock 只记录裁区。"""

    def __call__(self, *, frame, x, y, to_x, to_y, **kw):
        h, w = frame.shape[:2]
        left, top = round(x*w), round(y*h)
        crop = frame[top:round(to_y*h), left:round(to_x*w)]
        words = super().__call__(frame=crop, **kw)
        return [DoorBox(**{**vars(word), 'x': word.x+left, 'y': word.y+top})
                for word in words]


class HotelDoorTest(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080,1920,3), dtype=np.uint8)
        self.words = { (20,280,510,335):('选择一扇门进入下一房间',),
                       (30,108,395,281):('1/12','进度','250','辉煌岁月层级难度III') }
        self.task = SimpleNamespace(ocr=RegionOCR(return_value=[]))
        self.enterContext(patch.object(hotel_door, '_read', side_effect=lambda f,t,*b:self.words.get(b,())))

    def marker(self, center, text='战斗'):
        self.frame[200:220,center-20:center] = 220
        self.frame[200:220,center:center+20] = (50,50,180)
        return SimpleNamespace(name=text,x=center-340,y=110,width=40,height=26)

    def test_prompt_without_visible_target_is_not_navigation(self):
        self.assertTrue(hotel_door.room_prompt(self.frame,self.task))
        self.assertIsNone(hotel_door.door_action(self.frame,self.task))

    def test_missing_numerator_needs_consistent_independent_crops(self):
        self.words[30,108,395,281] = ('进度','/8','980','辉煌岁月层级难度1')
        self.words[38,108,329,278] = ('6/8','进度','980','辉煌岁月层级难度1')
        self.assertIsNone(hotel_door.read_progress(self.frame,self.task))
        self.words[40,110,162,217] = ('6/8','进度')
        self.assertEqual(hotel_door.read_progress(self.frame,self.task),(6,8))
        for box,words in (((40,110,162,217),('7/8','进度')),
                          ((30,108,395,281),('进度','/9','辉煌岁月层级难度1')),
                          ((30,108,395,281),('进度','7/8','6/8','辉煌岁月层级难度1')),
                          ((30,108,395,281),('击败敌人','/8','辉煌岁月层级难度1'))):
            with patch.dict(self.words,{box:words}):
                self.assertIsNone(hotel_door.read_progress(self.frame,self.task))

    def test_cropped_line_recovers_missing_or_truncated_tier(self):
        for wide in ('辉煌岁月层级难度', '辉煌岁月层级难度I'):
            self.words[(30,108,395,281)] = ('进度', '2/15', '400', wide)
            self.words[(28,235,410,280)] = ('辉煌岁月层级', '难度III')
            self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((2,15),'III'))

    def test_close_door_crop_recovers_hard_tier_but_never_grants_easy_alone(self):
        self.words[(30,108,395,281)] = ('4/12', '进度', '470', '辉煌岁月层级难度')
        self.words[(28,235,410,280)] = ('辉煌岁月层级难度',)
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度III',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((4,12),'III'))
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度I',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((4,12),None))

    def test_trailing_text_cannot_hide_a_hard_tier(self):
        self.words[(30,108,395,281)] = ('进度', '3/10', '辉煌岁月层级难度III', '其他')
        self.words[(28,235,410,280)] = self.words[(50,238,370,276)] = ('辉煌岁月层级难度I',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,10),'III'))
        self.words[(30,108,395,281)] = ('进度', '3/10', '辉煌岁月层级难度川')
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,10),None))
        self.words[(30,108,395,281)] = ('进度', '3/10', '辉煌岁月层级难度I')
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度III',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,10),'III'))

    def test_difficulty_one_needs_two_matching_reads_and_valid_progress(self):
        self.words[(30,108,395,281)] = ('进度1/10', '辉煌岁月层级难度I')
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,10),None))
        self.words[(28,235,410,280)] = ('辉煌岁月层级难度I',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,10),'I'))
        self.words[(30,108,395,281)] = ('1/10', '进度', '辉煌岁月层级难度')
        self.words[(50,238,370,276)] = ('辉煌岁月层级难度III',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,10),None))
        self.words[(50,238,370,276)] = ('辉煌岁月层级难度I',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,10),'I'))
        self.words[(30,108,395,281)] = ('进度', '辉煌岁月层级难度I')
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), (None,None))

    def test_centered_battle_door_advances(self):
        self.task.ocr.return_value = [self.marker(958)]
        self.assertEqual(hotel_door.door_action(self.frame,self.task), ('靠近战斗门','w'))

    def tracking_hud(self):
        self.frame[150:180,60:90:4] = 220
        self.frame[245:270,60:260:5] = 205
        self.frame[295:320,80:300:6] = 215

    def test_logged_first_room_alignment_starts_and_holds_forward(self):
        self.tracking_hud()
        self.task.ocr.return_value = [self.marker(847)]
        initial = hotel_door.DoorTrack(compensate=True)
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=initial)[1], 'left_small')
        self.frame[200:220] = 0
        self.task.ocr.return_value = [self.marker(911)]
        track = hotel_door.DoorTrack(compensate=True)
        forward = ('靠近战斗门', 'w')
        self.assertEqual(hotel_door.door_action(self.frame, self.task, track=track), forward)
        self.assertEqual(track.follow(self.frame), forward)
        self.assertEqual(track.follow(self.frame, walking=True), forward)
        track.x, track.y = 847, 204
        self.assertEqual(track.direction(), forward)
        track.midpoint_check = True
        self.assertEqual(track.direction()[1], 'left_small')
        track.x = 879
        self.assertEqual(track.direction(), forward)
        for x, expected in [(770, 'left_small'), (925, 'right_small')]:
            track.x = x
            self.assertEqual(track.direction()[1], expected)
            self.assertEqual(track.direction(walking=True), forward)
        track.x = 1010
        self.assertNotEqual(track.direction(walking=True), forward)

    def test_tracker_requires_same_room_prompt_and_unique_centered_marker(self):
        self.task.ocr.return_value = [self.marker(958)]
        self.tracking_hud()
        track = hotel_door.DoorTrack()
        action = hotel_door.door_action(self.frame,self.task,track=track)
        self.assertEqual(track.follow(self.frame), action)
        for start, end in ((140,185),(240,270),(290,325)):
            changed = self.frame.copy()
            changed[start:end,:320] = 0
            self.assertIsNone(track.follow(changed))
        moved = self.frame.copy()
        moved[:,320:] = np.roll(moved[:,320:], 55, axis=1)
        self.assertIsNone(track.follow(np.maximum(moved, self.frame)))
        self.assertEqual(track.follow(moved), action)
        moved[:,320:] = np.roll(moved[:,320:], 60, axis=1)
        self.assertEqual(track.follow(moved), ('对准战斗门','right_small'))
        moved[:,320:] = 0
        self.assertIsNone(track.follow(moved))
        self.assertEqual(self.task.ocr.call_count,1)

    def test_existing_battle_door_keeps_w_on_small_drift_only(self):
        self.tracking_hud()
        self.task.ocr.return_value = [self.marker(1035)]
        going = ('靠近战斗门', 'w')
        track = hotel_door.DoorTrack()
        self.assertEqual(hotel_door.door_action(self.frame, self.task, track=track), going)
        shifted = self.frame.copy()
        shifted[:,320:] = np.roll(shifted[:,320:], 28, axis=1)
        self.assertEqual(track.follow(shifted,walking=True), going)
        self.assertEqual(track.follow(shifted), ('对准战斗门', 'right_small'))
        farther = self.frame.copy()
        farther[:,320:] = np.roll(farther[:,320:], 55, axis=1)
        self.assertNotEqual(track.follow(farther, walking=True), going)
        missing = shifted.copy()
        missing[:,320:] = 0
        self.assertIsNone(track.follow(missing, walking=True))
        changed = shifted.copy()
        changed[:,:320] = 0
        self.assertIsNone(track.follow(changed, walking=True))

    def test_close_centered_label_can_reacquire_without_recognizing_hook(self):
        # User's near-door frame: centered label is around normalized Y=112.
        self.frame[73:95, 977:997] = 220
        self.frame[73:95, 997:1017] = (50,50,180)
        word = SimpleNamespace(name='战斗',x=997-320-22,y=112-65,width=44,height=24)
        hook = SimpleNamespace(**{**vars(word), 'name':'钩索'})
        self.task.ocr.side_effect = [[], [], [word], [], [], [hook], [], [], [], [word], []]
        self.assertEqual(hotel_door.door_action(self.frame,self.task),('靠近战斗门','w'))
        self.assertIsNone(hotel_door.door_action(self.frame,self.task))
        self.frame[73:95, 977:1017] = 0
        self.assertIsNone(hotel_door.door_action(self.frame,self.task))

    def test_walk_scales_original_text_and_stops_on_hidden_or_duplicate_marker(self):
        import cv2
        self.tracking_hud()
        self.task.ocr.return_value = [self.marker(960)]
        cv2.putText(self.frame, 'AB', (943,268), cv2.FONT_HERSHEY_SIMPLEX, .65, (255,255,255), 2)
        track = hotel_door.DoorTrack()
        action = hotel_door.door_action(self.frame,self.task,track=track)
        for scale in (1., 1.08, 1.16, 1.24, 1.32, 1.4):
            fresh = self.frame.copy()
            fresh[:,320:] = 0
            text = cv2.resize(self.frame[250:274,937:983], None, fx=scale, fy=scale)
            start = 960-text.shape[1]//2
            fresh[250:250+text.shape[0],start:start+text.shape[1]] = text
            self.assertIsNone(track.follow(fresh,walking=True))
            fresh[200:220,940:980] = self.frame[200:220,940:980]
            self.assertEqual(track.follow(fresh,walking=True),action)
        fresh[:,1000:1070] = fresh[:,925:995]
        self.assertIsNone(track.follow(fresh,walking=True))
        self.assertEqual(track.reason, '门标不唯一')

    def test_close_portal_needs_hud_both_sides_and_short_deadline(self):
        self.tracking_hud()
        self.frame[181:202,850:1070] = (60,95,126)
        self.frame[220:320,820:850] = self.frame[220:320,1070:1100] = (20,35,100)
        track = hotel_door.DoorTrack()
        track.lock(self.frame,960,200,'战斗门')
        self.assertIsNone(track.follow(self.frame,walking=True))
        track.portal = hotel_door._portal(self.frame,960,180)
        self.assertIsNotNone(track.portal)
        track.portal_until = 5
        with patch.object(hotel_door,'monotonic',return_value=4.9):
            self.assertIsNone(track.follow(self.frame))
            self.assertEqual(track.follow(self.frame,walking=True),('靠近战斗门','w'))
            for region in ((220,320,820,850),(180,205,850,1070),(290,325,0,320)):
                t,b,l,r = region
                changed = self.frame.copy()
                changed[t:b,l:r] = 0
                self.assertIsNone(track.follow(changed,walking=True))
        with patch.object(hotel_door,'monotonic',return_value=5.1):
            self.assertIsNone(track.follow(self.frame,walking=True))

    def test_split_prompt_requires_exact_text_and_a_remaining_room(self):
        self.words[(20,280,510,335)] = ('选择一扇门', '进入下一房间')
        for total in (9, 12, 17):
            self.words[(30,108,395,281)] = ('进度', f'{total-1}/{total}', '辉煌岁月层级难度III')
            self.assertTrue(hotel_door.room_prompt(self.frame,self.task))
            self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(total,total)))
        self.words[(20,280,510,335)] += ('其他',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task))

    def test_enemy_counter_does_not_replace_missing_room_number(self):
        self.assertIsNone(hotel_door.parse_progress(('进度','击败所有敌人','2/6','辉煌岁月层级难度III')))
        self.assertIsNone(hotel_door.parse_progress(('本周进度','2/6','辉煌岁月层级难度III')))

    def _route_ocr(self, hits, *, ordinary_left_crop_only=False):
        # 样例按裁区记录，RegionOCR 将坐标还原至整帧。
        crops = {(360,1560):(320,140), (380,1200):(350,120),
                 (165,1560):(320,65), (360,380):(240,140)}
        def read(frame, **kw):
            left,top = crops[frame.shape[:2]]
            w,h = frame.shape[1], frame.shape[0]
            return [SimpleNamespace(name=name,x=x-left-20,y=y-top,width=40,height=24)
                    for name,x,y in hits if left+20 <= x <= left+w-20 and top <= y < top+h-24
                    and not (ordinary_left_crop_only and name=='战斗' and left != 240)]
        self.task.ocr.side_effect = read

    def test_normal_beats_elite_and_all_special_doors_independent_of_order(self):
        self.tracking_hud()
        for x in (550,950):
            self.marker(x)
        hits = [('战斗',550,250),('精英战斗',950,250),('首领战斗',1150,250),
                ('随机事件',1360,250),('补给商店',1570,250)]
        for _,x,y in hits[2:]:
            self.draw_opening(x,y+60,85)
        self._route_ocr(hits)
        for _ in range(2):
            track = hotel_door.DoorTrack()
            self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track)[0],'对准战斗门')
            self.assertEqual((track.kind,track.x),('战斗门',550))
            self.assertEqual((track.door_counts,track.other_counts),((2,1),(1,1)))
            hits.reverse()

    def test_left_crop_checked_before_accepting_lone_central_nonbattle(self):
        self.tracking_hud()
        self.marker(362)
        self.draw_opening(960,310,85)
        self._route_ocr([('首领战斗',960,250),('战斗',362,250)], ordinary_left_crop_only=True)
        track = hotel_door.DoorTrack()
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track),('对准战斗门','left'))
        self.assertEqual(track.other_counts,(1,0))

    def test_hook_covers_swords_only_same_axis_opening_can_confirm(self):
        for name,kind in [('战斗','战斗门'),('精英战斗','精英门')]:
            with self.subTest(kind=kind):
                self.frame[:] = 0
                self.tracking_hud()
                self._route_ocr([(name,960,250),('F钩索',960,175)])
                self.frame[209:230,950:970] = (225,100,175)
                self.draw_opening(1230,310,85)
                track = hotel_door.DoorTrack()
                read = lambda: hotel_door.door_action(self.frame,self.task,track=track)
                self.assertIsNone(read())
                self.assertTrue(track.block_search)
                self.draw_opening(960,310,85)
                self.assertFalse(hotel_door._battle_marker(self.frame,960,250))
                self.assertEqual(read(),('靠近'+kind,'w'))
                self.assertFalse(track.block_search)
                self.assertEqual(read(),('靠近'+kind,'w'))

    def test_unverified_other_label_does_not_prove_a_single_exit(self):
        self.tracking_hud()
        self.draw_opening(960,310,85)
        self._route_ocr([('首领战斗',960,250),('战斗',700,250)])  # No battle icon yet.
        track = hotel_door.DoorTrack()
        self.assertIsNone(hotel_door.door_action(self.frame,self.task,track=track))
        self.assertIsNone(track.kind)
        self.assertTrue(track.block_search)
        self.marker(700)
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track),('对准战斗门','left_small'))

    def test_single_confirmed_door_is_approached_without_search_or_wild_guess(self):
        for name,kind in [('战斗','战斗门'),('补给商店','补给门'),('随机事件','事件门'),
                          ('首领战斗','首领门'),('菁英战斗','精英门')]:
            with self.subTest(name=name):
                self.frame[:] = 0
                self.tracking_hud()
                if kind in ('战斗门','精英门'):
                    self.marker(960)
                else:
                    self.draw_opening(960,310,85)
                self._route_ocr([(name,960,250)])
                track = hotel_door.DoorTrack()
                self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track),('靠近'+kind,'w'))
                self.assertEqual(track.kind,kind)

    def test_normal_replaces_tentative_special_only_before_confirmation(self):
        self.tracking_hud()
        hits = [('首领战斗',960,250)]
        self.draw_opening(960,310,85)
        import cv2
        cv2.putText(self.frame,'S',(948,267),cv2.FONT_HERSHEY_SIMPLEX,.65,(255,255,255),2)
        self._route_ocr(hits)
        stable, tentative = hotel_door.DoorTrack(), hotel_door.DoorTrack()
        for track in (stable,stable,tentative):
            self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track),('靠近首领门','w'))
        self.marker(690)
        hits.append(('战斗',690,250))
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=tentative),('对准战斗门','left_small'))
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=stable),('靠近首领门','w'))

    def test_elite_battle_door_beside_shop_does_not_use_interaction(self):
        self.task.ocr.return_value = [self.marker(675,'补给商店'),self.marker(1058,'精英战斗')]
        self.assertEqual(hotel_door.door_action(self.frame,self.task), ('对准精英门','right_small'))
        self.task.ocr.return_value = [self.marker(850,'补给商店'), self.marker(960,'F钩索')]
        self.assertIsNone(hotel_door.door_action(self.frame,self.task))

    def test_distant_battle_door_relocated_among_hard_door_and_reward(self):
        # 全宽读数漏掉远处的右门，第二次 OCR 坐标相对于局部裁区。
        wide = [self.marker(820,'战斗·困难'), self.marker(998,'住宿激励')]
        target = self.marker(1093)
        target.x -= 30
        target.y += 20
        self.task.ocr.side_effect = [wide, [target]]
        self.assertEqual(hotel_door.door_action(self.frame,self.task), ('对准战斗门','right_small'))

    def test_high_door_left_and_right_reacquire_with_exact_icon(self):
        self.tracking_hud()
        for x, side in ((720, 'left_small'), (1200, 'right_small')):
            with self.subTest(x=x):
                frame = self.frame.copy()
                frame[103:128,x-20:x] = 220
                frame[103:128,x:x+20] = (50,50,180)
                word = SimpleNamespace(name='战斗',x=x-340,y=133-65,width=40,height=23)
                self.task.ocr.side_effect = None
                self.task.ocr.return_value = [word]
                self.assertEqual(hotel_door.door_action(frame,self.task),('对准战斗门',side))
                frame[103:128,x-20:x+20] = 0
                self.assertIsNone(hotel_door.door_action(frame,self.task))

    def test_multiple_doors_keep_selected_target_until_room_reset(self):
        self.tracking_hud()
        off = self.marker(703)
        close = self.marker(986)
        track = hotel_door.DoorTrack()
        self.task.ocr.return_value = [off, close]
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track),('靠近战斗门','w'))
        self.assertEqual(track.x,986)
        self.task.ocr.return_value = [close,off]
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track),('靠近战斗门','w'))
        self.task.ocr.return_value = [off]
        self.assertIsNone(hotel_door.door_action(self.frame,self.task,track=track))
        self.assertTrue(track.block_search)
        self.assertEqual(track.door_stage, "只看到其他门，原锁定门不在局部")
        self.assertEqual(track.door_counts, (1, 0))
        self.assertEqual(track.x,986)
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=hotel_door.DoorTrack()),
                         ('对准战斗门','left_small'))

    def test_two_symmetric_battle_markers_choose_left_stably(self):
        self.task.ocr.return_value = [self.marker(840),self.marker(1080)]
        self.assertEqual(hotel_door.door_action(self.frame,self.task),
                         ('对准战斗门','left_small'))
        self.task.ocr.return_value = [self.marker(1080),self.marker(840)]
        self.assertEqual(hotel_door.door_action(self.frame,self.task),
                         ('对准战斗门','left_small'))
        self.task.ocr.return_value = [self.marker(840),self.marker(1000)]
        self.assertEqual(hotel_door.door_action(self.frame,self.task),
                         ('靠近战斗门','w'))

    def test_supply_door_requires_separate_marker_and_yields_to_battle(self):
        shop = SimpleNamespace(name='补给商店', x=590, y=110, width=80, height=26)
        self.frame[209:224,942:960] = (200,120,80)
        self.frame[225:238,942:960] = 210
        self.task.ocr.return_value = [shop]
        self.assertIsNone(hotel_door.door_action(self.frame,self.task))
        self.frame[211:220,991:1002] = (155,55,120)
        self.assertEqual(hotel_door.door_action(self.frame,self.task),('靠近补给门','w'))
        self.task.ocr.return_value = [shop, self.marker(740)]
        self.assertEqual(hotel_door.door_action(self.frame,self.task),('对准战斗门','left_small'))

    def test_floating_hook_does_not_hide_next_room_prompt(self):
        prompt = '选择一扇门进入下一房间'
        self.words[65,284,340,332] = (prompt,)
        for words in ((prompt,'F钩索'), ('F','钩索',prompt), (prompt+'钩索',)):
            self.words[20,280,510,335] = words
            self.assertTrue(hotel_door.room_prompt(self.frame,self.task,progress=(5,8)))
            self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(8,8)))
        self.words[20,280,510,335] = ('F钩索',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(5,8)))
        self.words[20,280,510,335] = (prompt,'F钩索')
        self.words[65,284,340,332] = ('选择一扇门',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(5,8)))

    def test_supply_name_overlaps_prompt_requires_clean_second_read(self):
        prompt = '选择一扇门进入下一房间'
        self.words[(20,280,510,335)] = (prompt,'补给商店')
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(3,8)))
        self.words[(65,284,340,332)] = (prompt,)
        self.assertTrue(hotel_door.room_prompt(self.frame,self.task,progress=(3,8)))

    def test_same_visible_battle_marker_does_not_block_near_portal(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,919,160,'战斗门')
        track.portal = (914,274,217)
        track.close_approach = True
        def read(frame,task,left,top,right,groups,**kw):
            groups['战斗门'] = [(919,92)]
        with patch.object(hotel_door,'_read_doors',read), patch.object(
                hotel_door,'find_near_portal',return_value=(909,683,316)):
            self.assertEqual(hotel_door.door_action(self.frame,self.task,verified_prompt=True,track=track),
                             ('靠近战斗门','w'))
            track.direct_cross_tried = True
            self.assertEqual(hotel_door.door_action(self.frame,self.task,verified_prompt=True,track=track),
                             ('横移对准门洞','d'))
            track.portal = (650,683,316)
            self.assertIsNone(hotel_door.door_action(self.frame,self.task,verified_prompt=True,track=track))
            self.assertTrue(track.block_search)

    def test_panel_lintel_requires_edge_and_floor(self):
        self.frame[72:86,452:633] = (60,142,195)
        self.frame[710:768,455:560] = (60,142,195)
        self.assertFalse(list(hotel_door._panel_openings(self.frame)))
        self.frame[86:317,442:449] = (60,142,195)
        self.assertEqual(list(hotel_door._panel_openings(self.frame)), [(542,710,210)])
        self.frame[610:] = 0
        self.assertFalse(list(hotel_door._panel_openings(self.frame)))

    def test_supply_after_hook_disappears_needs_scales_and_lit_threshold(self):
        self.frame[157:174,889:909] = (200,120,80)
        self.frame[175:189,889:909] = 210
        self.frame[550:569,854:960] = (60,142,195)
        self.assertTrue(hotel_door._supply_marker(self.frame,899,202))
        self.frame[370:540,854:960] = 160
        self.assertFalse(hotel_door._supply_marker(self.frame,899,202))

    def test_overlap_of_wide_and_narrow_shop_reads_is_a_single_target(self):
        self.tracking_hud()
        self.frame[209:224,942:960] = (200,120,80)
        self.frame[225:238,942:960] = 210
        self.frame[211:220,991:1002] = (155,55,120)
        def read(frame, **kw):
            if frame.shape[0] < 200:
                return []
            x,y = (590,110) if frame.shape[1] == 1560 else (562,131)
            return [SimpleNamespace(name='补给商店', x=x,y=y,width=80,height=26)]
        self.task.ocr.side_effect = read
        track = hotel_door.DoorTrack()
        for _ in range(2):
            self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track), ('靠近补给门','w'))
            self.assertEqual(track.door_counts,(0,1))

    def test_isolated_tier_bar_needs_both_titles_and_rejects_extra_strokes(self):
        self.words[(30,108,395,281)] = ('进度','3/8','辉煌岁月层级难度')
        self.words[(28,235,410,280)] = self.words[(30,240,290,275)] = ('辉煌岁月层级难度',)
        self.frame[248:265,251:254] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,8),'I'))
        self.frame[248:265,260:263] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,8),None))

    def test_shared_curtain_partial_panel_and_carpet(self):
        gold = (60,142,195)
        self.frame[:] = 30
        self.frame[260:270,920:974] = gold
        self.frame[260:418,969:974] = gold
        self.frame[398:418,920:974] = gold
        for kind in ('事件门','首领门','补给门'):
            self.assertTrue(hotel_door._marker(self.frame,943,223,kind))
        self.frame[:] = 30
        self.frame[416:438,824:933] = gold
        self.assertTrue(hotel_door._marker(self.frame,867,126,'首领门'))
        self.frame[300:400,810:945] = 155
        self.assertFalse(hotel_door._marker(self.frame,867,126,'首领门'))

    def test_event_interaction_requires_matching_objective_key_and_option(self):
        from src.daily_flow.modules import hotel_special as hs
        from unittest.mock import patch
        good = ['与目标交互后进行随机事件','F','开启事件','F开启事件']
        for i,wrong in enumerate(['选择一扇门','E','商店','F购买','']):
            words = good.copy()
            if wrong:
                words[i] = wrong
            with patch.object(hs,'_read',side_effect=[(word,) for word in words]):
                action = hs.event_target(self.frame,self.task)
                self.assertEqual(action,None if wrong else ('电话开启随机事件','f'))

    def test_tier_bar_in_front_of_wall_and_anonymous_high_glow(self):
        self.frame[248:265,241:288] = 0
        self.frame[248:265,251:253] = (167,229,241)
        self.frame[258:265,266] = (180,184,204)
        self.assertTrue(hotel_door.single_tier_bar(self.frame))
        self.frame[248:265,266] = (167,229,241)
        self.assertFalse(hotel_door.single_tier_bar(self.frame))
        from unittest.mock import patch
        track = hotel_door.DoorTrack(compensate=True)
        with patch.object(hotel_door,'find_near_portal',return_value=(625,145,200)):
            self.assertIsNone(track.resume_threshold(self.frame,self.task))
            self.assertFalse(track.kind)

    def test_resume_from_room_two_with_clipped_battle_icon(self):
        self.tracking_hud()
        self.words[(30,108,395,281)] = ('2/8','进度','720','辉煌岁月层级难度1')
        self.words[(28,235,410,280)] = ('辉煌岁月层级难度',)
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度1',)
        self.frame[245:270,235:290] = 0
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((2,8),None))
        self.frame[248:265,251:254] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((2,8),'I'))
        track = hotel_door.DoorTrack(compensate=True)
        self.frame[680:810,710:820] = (60,142,195)
        self.task.ocr.side_effect = lambda frame,**kw: (
            [SimpleNamespace(name='战斗',x=390,y=36,width=50,height=22)] if frame.shape[0]==155 else [])
        read = lambda: hotel_door.door_action(self.frame,self.task,verified_prompt=True,track=track)
        track.prompt_missing = True
        self.assertIsNone(read())
        track.prompt_missing = False
        self.assertEqual(read(), ('靠近光幕','w'))
        self.assertEqual(read(), ('靠近光幕','w'))
        self.assertEqual(track.follow_portal(self.frame), ('靠近光幕','w'))
        track.begin_crossing()
        self.assertEqual(track.follow(self.frame,walking=True), ('靠近光幕','w'))
        self.frame[610:] = 0
        self.assertIsNone(track.follow(self.frame,walking=True))
        self.frame[290:325,:310] = 0
        self.assertIsNone(track.follow(self.frame,walking=True))
        track.portal = (819,717,380)
        self.assertEqual(track._portal_direction()[1], 'w')

    def test_warm_wall_is_not_a_red_battle_icon(self):
        self.task.ocr.return_value = [self.marker(960)]
        self.frame[200:220,960:980] = (35,90,160)
        self.assertIsNone(hotel_door.door_action(self.frame,self.task))

    def test_near_left_door_uses_small_correction_and_ignores_hook(self):
        self.task.ocr.return_value = [self.marker(729),self.marker(1170,'F钩索')]
        self.assertEqual(hotel_door.door_action(self.frame,self.task), ('对准战斗门','left_small'))

    def test_battle_door_wins_over_random_event(self):
        self.task.ocr.return_value = [self.marker(783),self.marker(960,'随机事件')]
        self.assertEqual(hotel_door.door_action(self.frame,self.task), ('对准战斗门','left_small'))

    def test_far_right_door_turns_but_never_sends_hook_key(self):
        self.task.ocr.return_value = [self.marker(1530)]
        self.assertEqual(hotel_door.door_action(self.frame,self.task), ('对准战斗门','right'))

    def test_no_prompt_or_visual_marker_stops_navigation(self):
        self.task.ocr.return_value = [SimpleNamespace(name='战斗',x=618,y=110,width=40,height=26)]
        self.assertIsNone(hotel_door.door_action(self.frame,self.task))
        self.task.ocr.return_value = [self.marker(958)]
        self.words[(20,280,510,335)] = ('击败全部敌人',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task))
        self.assertIsNone(hotel_door.door_action(self.frame,self.task))


    def test_ocr_miss_only_recovers_prior_battle_door_for_small_turn(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack()
        self.task.ocr.return_value = [self.marker(834)]
        self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track)[1], 'left_small')
        self.task.ocr.return_value = []
        for _ in range(2):
            self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track)[1], 'left_small')
            self.assertEqual(track.door_stage, '局部补读找回同门')
        self.assertIsNone(hotel_door.door_action(self.frame,self.task,track=track))
        self.task.ocr.return_value = [self.marker(834)]
        self.assertIsNotNone(hotel_door.door_action(self.frame,self.task,track=track))
        centered = self.frame.copy()
        centered[:,320:] = np.roll(centered[:,320:], 62, axis=1)
        self.task.ocr.return_value = []
        self.assertIsNone(hotel_door.door_action(centered,self.task,track=track))
        self.assertTrue(track.block_search)
        self.assertEqual(track.x,896)

    def test_ocr_miss_does_not_fallback_to_other_door_or_changed_hud(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack()
        door = self.marker(834)
        self.task.ocr.return_value = [door]
        hotel_door.door_action(self.frame,self.task,track=track)
        self.task.ocr.return_value = [self.marker(1140)]
        self.assertIsNone(hotel_door.door_action(self.frame,self.task,track=track))
        self.assertTrue(track.block_search)
        self.assertEqual(track.template_reads,0)
        self.task.ocr.return_value = []
        frame = self.frame.copy()
        frame[150:180,:320] = 0
        self.assertIsNone(hotel_door.door_action(frame,self.task,track=track))


    def test_real_near_door_anchor_can_be_below_previous_105_pixel_floor(self):
        # The real frame has OCR y=98 (game client coordinates), off center.
        x, y = 892, 98
        self.frame[49:92,x-20:x] = 220
        self.frame[49:92,x:x+20] = (50,50,180)
        word = SimpleNamespace(name='战斗',x=x-340,y=y-65,width=40,height=24)
        self.task.ocr.side_effect = [[], [], [word]]
        self.assertEqual(hotel_door.door_action(self.frame,self.task),('靠近战斗门','w'))

    def test_walk_tracks_larger_scale_jump_up_to_two_steps(self):
        import cv2
        self.tracking_hud()
        self.task.ocr.return_value = [self.marker(960)]
        cv2.putText(self.frame, 'AB', (943,268), cv2.FONT_HERSHEY_SIMPLEX, .65, (255,255,255), 2)
        track = hotel_door.DoorTrack()
        action = hotel_door.door_action(self.frame,self.task,track=track)
        self.assertEqual(action, ('靠近战斗门', 'w'))
        self.assertEqual(len(track.labels), 20)
        for scale in (1.16, 1.32, 1.48, 1.64, 1.80):
            fresh = self.frame.copy()
            fresh[:,320:] = 0
            text = cv2.resize(self.frame[250:274,937:983], None, fx=scale, fy=scale)
            start = 960-text.shape[1]//2
            fresh[250:250+text.shape[0],start:start+text.shape[1]] = text
            fresh[200:220,940:980] = self.frame[200:220,940:980]
            self.assertEqual(track.follow(fresh,walking=True),action)

    def test_aim_x_shifts_left_as_door_approaches_to_clear_left_panel(self):
        far = hotel_door.aim_x_for(280)
        mid = hotel_door.aim_x_for(180)
        near = hotel_door.aim_x_for(80)
        portal = hotel_door.aim_x_for(None, portal_width=308)
        self.assertEqual(far, 932)
        self.assertLess(mid, far)
        self.assertLess(near, mid)
        self.assertLessEqual(portal, 780)
        self.assertGreaterEqual(portal, 750)

    def draw_opening(self, cx, y, width):
        left = cx - width//2
        self.frame[y:y+9, left:left+width] = (55,135,185)
        self.frame[y+2*width:y+2*width+25, left:left+width] = (60,142,195)

    def test_double_panel_without_brown_edges_can_follow_original_exit(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,691,56,'战斗门')
        self.draw_opening(732, 120, 320)
        self.assertEqual(track.follow_portal(self.frame), ('靠近战斗门','w'))
        self.assertEqual(track.follow(self.frame, walking=True), ('靠近战斗门','w'))
        self.frame[290:325,:310] = 0
        self.assertIsNone(track.follow_portal(self.frame))

    def test_portal_strafe_is_separate_from_forward_motion(self):
        track = hotel_door.DoorTrack(compensate=True)
        track.kind = '战斗门'
        for x, key in ((615, 'a'), (825, 'd')):
            track.portal = (x,718,220)
            track.direct_cross_tried = False
            self.assertEqual(track._portal_direction(), ('靠近战斗门', 'w'))
            track.direct_cross_tried = True
            self.assertEqual(track._portal_direction(), ('横移对准门洞', key))
            self.assertIsNone(track._portal_direction(walking=True))
        track.portal = (720,718,220)
        self.assertEqual(track._portal_direction(), ('靠近战斗门','w'))
        track.portal = (785,718,220)
        self.assertEqual(track._portal_direction(walking=True), ('靠近战斗门','w'))

    def test_split_threshold_restarts_after_stop_and_hands_off_before_label_loss(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame, 766, 55, '战斗门')
        track.close_approach = True
        self.frame[650:753,742:812] = (60,142,195)
        self.frame[676:700,659:671] = (60,142,195)
        self.assertIsNone(track.follow_portal(self.frame))  # 无门沿
        self.frame[370:750,819:823] = 45
        action = ('靠近战斗门', 'w')
        self.assertEqual(track.follow_portal(self.frame), action)
        self.assertEqual(track.portal, (738,650,210))
        self.assertEqual(track.follow_portal(self.frame), action)
        self.assertEqual(track.follow(self.frame, walking=True), action)
        self.assertTrue(track.crossing)
        track.lock(self.frame, 766, 55, '战斗门')
        with patch.object(track, '_locate', return_value=(1,766,55,1)), patch.object(
                hotel_door, '_marker', return_value=True):
            self.assertEqual(track.follow(self.frame, walking=True), action)
            self.assertTrue(track.crossing)
        self.frame[676:700,659:671] = 0
        self.assertIsNone(track.follow_portal(self.frame))  # 无左侧亮缝

    def test_stall_requires_static_textured_sides_and_threshold(self):
        from src.daily_flow.modules.hotel import _PortalMotion
        motion = _PortalMotion()
        portal = (760,650,210)
        self.assertFalse(motion.stalled(self.frame, portal, 0))
        self.assertFalse(motion.stalled(self.frame, portal, 1.2))
        self.frame[370:600,::8] = 160
        self.assertFalse(motion.stalled(self.frame, portal, 2.4))
        self.assertFalse(motion.stalled(self.frame, (760,690,210), 3.6))
        self.assertFalse(motion.stalled(self.frame, (760,690,210), 4.1))
        self.assertTrue(motion.stalled(self.frame, (760,690,210), 4.8))
        track = hotel_door.DoorTrack(compensate=True)
        track.kind = '战斗门'
        track.portal = portal
        self.assertEqual(track._portal_direction()[1], 'w')
        track.correct_stall = True
        self.assertEqual(track._portal_direction()[1], 'd')
        track.portal = (720,650,210)
        self.assertEqual(track._portal_direction()[1], 'w')

    def test_aligned_floor_glow_crosses_after_marker_leaves_top(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,775,58,'战斗门')
        track.close_approach = True
        self.frame[667:800,722:827] = (60,142,195)
        with patch.object(track,'_locate',return_value=None), patch.object(hotel_door,'monotonic',return_value=10):
            self.assertEqual(track.follow(self.frame,walking=True), ('靠近战斗门','w'))
            self.assertEqual(track.portal, (774,667,210))
            self.assertTrue(track.crossing)
            track.begin_crossing()
            rival = self.frame.copy()
            rival[667:800,1122:1227] = (60,142,195)
            self.assertIsNone(track.follow(rival, walking=True))
            self.assertEqual(track.reason, '门槛不唯一')
        self.frame[610:980] = 0
        with patch.object(hotel_door,'monotonic',return_value=10.7):
            self.assertEqual(track.follow(self.frame,walking=True), ('靠近战斗门','w'))
            changed = self.frame.copy()
            changed[290:325,:310] = 0
            self.assertIsNone(track.follow(changed,walking=True))
        with patch.object(hotel_door,'monotonic',return_value=11.61):
            self.assertIsNone(track.follow(self.frame,walking=True))

    def test_floor_glow_requires_near_lock_dark_sides_and_single_target(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,775,58,'战斗门')
        self.frame[667:800,722:827] = (60,142,195)
        self.assertIsNone(track.follow_portal(self.frame))
        track.close_approach = True
        self.frame[667:800,832:882] = 150
        self.assertIsNone(track.follow_portal(self.frame))
        self.frame[667:800,832:882] = 0
        self.frame[667:800,1100:1205] = (60,142,195)
        self.assertIsNone(track.follow_portal(self.frame))
        self.frame[667:800,1100:1205] = 0
        self.assertEqual(track.follow_portal(self.frame), ('靠近战斗门','w'))
        self.assertFalse(track.crossing)
        self.assertEqual(track.follow(self.frame,walking=True), ('靠近战斗门','w'))
        self.assertTrue(track.crossing)

    def test_fragmented_light_needs_tall_edge_and_two_separate_patches(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,683,59,'战斗门')
        track.close_approach = True
        self.frame[336:610,505:515] = (38,90,132)
        self.frame[769:807,565:578] = (60,142,195)
        self.assertIsNone(track.follow_portal(self.frame))
        self.frame[816:852,626:639] = (60,142,195)
        self.assertEqual(track.follow_portal(self.frame), ('靠近战斗门','w'))
        track.direct_cross_tried = True
        self.assertEqual(track.follow_portal(self.frame), ('横移对准门洞','a'))
        self.assertIsNone(track.follow(self.frame,walking=True))
        self.task.ocr.return_value = []
        with patch.object(track, '_locate', side_effect=AssertionError('门槛坐标不能用作门标')):
            self.assertIsNone(hotel_door.door_action(self.frame,self.task,verified_prompt=True,track=track))
        self.frame[336:610,505:515] = 0
        self.assertIsNone(track.follow_portal(self.frame))

    def test_walking_marker_hands_off_to_threshold_without_extending_deadline(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,721,55,'战斗门')
        track.close_approach = True
        self.frame[394:486,572:582] = (38,90,132)
        self.frame[656:754,738:777] = (60,142,195)
        with patch.object(track,'_locate',return_value=None), patch.object(hotel_door,'monotonic',return_value=1):
            self.assertEqual(track.follow(self.frame,walking=True), ('靠近战斗门','w'))
            self.assertEqual(track.portal,(677,656,200))
        with patch.object(hotel_door,'monotonic',return_value=3.3):
            self.assertIsNone(track.follow(self.frame,walking=True))
        track.portal = None
        track.x, track.y = 721,55
        self.frame[394:486,1040:1050] = (38,90,132)
        self.frame[656:754,1206:1245] = (60,142,195)
        with patch.object(track,'_locate',return_value=None):
            self.assertIsNone(track.follow(self.frame,walking=True))
        self.frame[290:325,:310] = 0
        self.assertIsNone(track.follow(self.frame,walking=True))

    def test_lit_floor_below_threshold_is_not_a_door_panel(self):
        self.frame[394:486,572:582] = (38,90,132)
        self.frame[656:754,738:777] = (60,142,195)
        self.frame[625:810,512:562] = 150
        self.assertEqual(list(hotel_door._threshold_openings(self.frame)), [(677,656,200)])
        self.frame[445:625,512:562] = 150
        self.assertEqual(list(hotel_door._threshold_openings(self.frame)), [])

    def test_split_door_occluded_top_and_floor_at_room_two(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,719,63,'战斗门')
        self.frame[379:517,550:558] = (38,90,132)
        self.frame[706:814,646:676] = (60,142,195)
        self.frame[718:839,714:773] = (60,142,195)
        self.assertIsNone(track.follow_portal(self.frame))  # 未靠近时不能只凭地面金光起步
        track.close_approach = True
        track.portal = (675,182,183)
        track.x, track.y = track.portal[:2]
        for _ in range(3):
            self.assertEqual(track.follow_portal(self.frame), ('靠近战斗门','w'))
        self.assertEqual(track.portal, (663,718,219))
        self.assertEqual(track.follow(self.frame, walking=True), ('靠近战斗门','w'))
        self.frame[379:517,550:558] = 0
        self.assertIsNone(track.follow(self.frame, walking=True))
        self.assertIsNone(track.follow_portal(self.frame))
        self.frame[379:517,550:558] = (38,90,132)
        self.frame[445:805,778:828] = 140
        self.assertIsNone(track.follow_portal(self.frame))
        self.frame[445:805,778:828] = 0
        self.frame[610:980] = 0
        self.assertIsNone(track.follow_portal(self.frame))

    def test_wrong_or_ambiguous_portal_never_takes_over(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,691,56,'补给门')
        self.draw_opening(1130,120,270)
        self.assertIsNone(track.follow_portal(self.frame))
        self.draw_opening(710,120,270)
        self.assertIsNone(track.follow_portal(self.frame))
        self.assertEqual(track.x,691)

    def test_left_battle_label_survives_pre_turn_recheck(self):
        self.tracking_hud()
        word = self.marker(336)
        word.x = 336-240-20
        self.task.ocr.side_effect = lambda frame,**kw: [word] if frame.shape[:2] == (360,380) else []
        track = hotel_door.DoorTrack(compensate=True)
        for _ in range(2):
            self.assertEqual(hotel_door.door_action(self.frame,self.task,verified_prompt=True,track=track),
                             ('对准战斗门','left'))
        self.assertEqual(track.follow(self.frame), ('对准战斗门','left'))

    def test_left_curtain_needs_independent_marks_and_unique_base(self):
        self.frame[444:455,299:373] = (60,142,195)
        self.assertIsNone(hotel_door.left_curtain(self.frame))
        for y in (349,380,420):
            self.frame[y:y+12,330:336] = (60,142,195)
        self.assertEqual(hotel_door.left_curtain(self.frame), (336,444))
        self.frame[:,499:573] = self.frame[:,299:373]
        self.assertIsNone(hotel_door.left_curtain(self.frame))

    def test_left_supply_curtain_needs_label_and_stable_room(self):
        import cv2
        self.tracking_hud()
        self.frame[290:325,:310] = 0
        self.frame[450:457,370:425] = (60,142,195)
        cv2.putText(self.frame,'S', (385,290), cv2.FONT_HERSHEY_SIMPLEX,.65,(255,255,255),2)
        self.task.ocr.side_effect = lambda frame, **kw: (
            [SimpleNamespace(name='补给商店',x=30,y=130,width=80,height=24)]
            if frame.shape[:2] == (360,1560) else [])
        track = hotel_door.DoorTrack(compensate=True)
        track.prompt_missing = True
        self.assertIsNone(hotel_door.door_action(self.frame,self.task,verified_prompt=True,track=track))
        for y in (360,392,426):
            self.frame[y:y+17,385:390] = (60,142,195)
        for _ in range(2):
            self.assertEqual(hotel_door.door_action(self.frame,self.task,verified_prompt=True,track=track),
                             ('对准补给门','left'))
        self.frame[145:185,:180] = 0
        self.assertIsNone(track.follow(self.frame))

    def test_other_exit_requires_matching_text_and_visible_door(self):
        import cv2
        for label, kind in [('随机事件','事件门'),('首领战斗','首领门'),('补给商店','补给门')]:
            with self.subTest(label=label):
                self.frame[:] = 0
                self.tracking_hud()
                self.task.ocr.side_effect = lambda frame, **kw: (
                    [SimpleNamespace(name=label,x=600,y=110,width=80,height=24)]
                    if frame.shape[1] == 1560 and frame.shape[0] == 360 else [])
                cv2.putText(self.frame,'S', (950,268), cv2.FONT_HERSHEY_SIMPLEX,.65,(255,255,255),2)
                track = hotel_door.DoorTrack()
                self.assertIsNone(hotel_door.door_action(self.frame,self.task,track=track))
                self.draw_opening(960,294,98)
                if kind == '补给门':
                    merchant = hotel_door.DoorTrack()
                    merchant.in_shop_room = True
                    self.assertIsNone(hotel_door.door_action(self.frame,self.task,track=merchant))
                    self.assertEqual(merchant.door_counts, (0,0))
                for _ in range(2):
                    self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track),
                                     ('靠近'+kind, 'w'))
                self.frame[460:] = 0
                self.assertIsNone(track.follow(self.frame,walking=True))

    def test_two_distinct_supply_doors_lock_nearest_even_if_order_changes(self):
        self.tracking_hud()
        self.draw_opening(956, 310, 90)
        self.draw_opening(1340, 310, 90)
        words = [self.marker(x,'补给商店') for x in (1340,956)]
        self.task.ocr.side_effect = lambda frame,**kw: words if frame.shape[0]==360 else []
        track = hotel_door.DoorTrack()
        for _ in range(2):
            self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track), ('靠近补给门','w'))
            self.assertEqual(track.x,956)
            words.reverse()

    def test_follow_portal_detects_glowing_near_door_and_steers_right_past_panel(self):
        self.tracking_hud()
        # 构造贴脸右侧金色光幕（中心 1130，宽 300）：顶部亮沿 + 双侧木框 + 底部金色光雾
        self.frame[72:96, 980:1280] = (60, 110, 155)
        self.frame[120:260, 950:980] = self.frame[120:260, 1280:1310] = (20, 45, 115)
        self.frame[480:820, 1000:1260] = (80, 145, 190)
        portal = hotel_door.find_near_portal(self.frame)
        self.assertIsNotNone(portal)
        self.assertAlmostEqual(portal[0], 1130, delta=15)
        track = hotel_door.DoorTrack()
        # 光幕偏右 (1130 vs target ~765) -> 应要求向右转对准光幕
        self.assertEqual(track.follow_portal(self.frame), ('对准近门光幕', 'right_small'))
        # 把整扇光幕左移到人物正前方 (~765) -> 应直接下发前进 'w'
        centered = self.frame.copy()
        centered[:, 320:] = np.roll(centered[:, 320:], -365, axis=1)
        self.assertEqual(track.follow_portal(centered), ('靠近战斗门', 'w'))
        self.assertIsNone(track.follow_portal(np.maximum(centered, self.frame)))

    def test_real_capture_single_and_double_doors_and_negative_samples(self):
        import os
        import cv2
        base = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'screenshots')
        def load(name):
            path = os.path.join(base, name)
            if not os.path.exists(path):
                self.skipTest(f'缺少真实截图样本: {name}')
            return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)

        positives = (
            ('2026-12-20_22-45-47-697_旅馆待接手_original.png', 698, 680),
            ('2026-12-20_22-28-41-790_旅馆待接手_original.png', 808, 641),
            ('2026-12-20_16-46-45-449_旅馆待接手_original.png', 770, 610),
        )
        for name, exp_x, exp_y in positives:
            with self.subTest(pos=name):
                img = load(name)
                portal = hotel_door.find_near_portal(img, threshold=True)
                self.assertIsNotNone(portal)
                self.assertAlmostEqual(portal[0], exp_x, delta=35)
                self.assertAlmostEqual(portal[1], exp_y, delta=45)
                # 模拟无隐私黑块，验证检测不依赖黑块
                clean = img.copy()
                black = clean[:340, :820].max(axis=2) == 0
                clean[:340, :820][black] = (45, 70, 95)
                self.assertEqual(hotel_door.find_near_portal(clean, threshold=True), portal)

        negatives = (
            '2026-12-20_16-52-51-350_旅馆待接手_original.png',
            '2026-12-20_16-45-36-233_旅馆待接手_original.png',
            '2026-12-20_21-48-57-754_旅馆待接手_original.png',
            '2026-12-20_21-55-41-281_旅馆待接手_original.png',
        )
        for name in negatives:
            with self.subTest(neg=name):
                img = load(name)
                self.assertIsNone(hotel_door.find_near_portal(img, threshold=True))

    def test_glass_double_panel_split_glow_needs_two_strong_slits_and_jamb(self):
        # 构造玻璃格双开门贴门场景：统一暗底（避免背景边界制造伪门框）、两道强金缝隙 (area>=500)、暗门扇与竖直门框边
        self.frame[:] = 30
        self.frame[680:770, 655:679] = (60, 142, 195)   # 24*90 = 2160
        self.frame[745:806, 719:741] = (60, 142, 195)   # 22*61 = 1342
        # 无强竖直门框边时必须拒绝
        self.assertEqual(list(hotel_door._threshold_openings(self.frame)), [])
        # 补右侧门框竖沿
        self.frame[400:780, 886:940] = 180
        self.assertEqual(list(hotel_door._threshold_openings(self.frame)), [(698, 680, 210)])
        # 镜像左侧门框同样有效
        self.frame[400:780, 886:940] = 30
        self.frame[400:780, 500:555] = 180
        self.assertEqual(list(hotel_door._threshold_openings(self.frame)), [(698, 680, 210)])
        # 多出一块强金光缝隙（不唯一）必须拒绝
        self.frame[700:780, 1020:1045] = (60, 142, 195)
        self.assertEqual(list(hotel_door._threshold_openings(self.frame)), [])

    def test_backup_reobserve_keeps_double_door_slot_against_rival_door(self):
        self.tracking_hud()
        left = self.marker(680)
        right = self.marker(1180)
        track = hotel_door.DoorTrack(compensate=True)
        # 初次锁定左门槽（模拟此前从左槽接近）
        track.lock(self.frame, 680, 200, '战斗门')
        track.begin_backup_reobserve()
        self.assertTrue(track.recovering_lock)
        self.assertIsNone(track.kind)
        self.assertEqual((track.last_seen_kind, track.last_seen_x), ('战斗门', 680))
        # 脱遮后两门槽同时可见且右门更靠近 960，仍须锁回原左门槽 680
        for order in ([right, left], [left, right]):
            track.begin_backup_reobserve()
            self.task.ocr.return_value = order
            hotel_door.door_action(self.frame, self.task, track=track)
            self.assertEqual((track.kind, track.x), ('战斗门', 680))
            self.assertFalse(track.recovering_lock)
            self.assertEqual(track.door_stage, '脱遮后重锁原门标')
        # 未处于 recovering_lock 的全新 DoorTrack 仍按距中线 960 最近选择（1180 比 680 近）
        fresh = hotel_door.DoorTrack(compensate=True)
        self.task.ocr.return_value = [left, right]
        hotel_door.door_action(self.frame, self.task, track=fresh)
        self.assertEqual(fresh.x, 1180)

    def test_close_approach_upward_label_hands_off_to_portal_not_blocked(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame, 849, 152, '首领门')
        track.close_approach = True
        # 模拟靠近时门标急升到 y=70（超出旧 y-55=97），且为唯一同轴门标
        def read_up(frame, task, left, top, right, groups, **kw):
            groups['首领门'] = [(835, 70)]
        with (patch.object(hotel_door, '_read_doors', read_up),
              patch.object(hotel_door, 'find_near_portal', return_value=(808, 641, 284))):
            action = hotel_door.door_action(self.frame, self.task, verified_prompt=True, track=track)
            self.assertEqual(action, ('靠近首领门', 'w'))
            self.assertFalse(track.block_search)
            self.assertEqual(track.portal, (808, 641, 284))
            track.direct_cross_tried = True
            action = hotel_door.door_action(self.frame, self.task, verified_prompt=True, track=track)
            self.assertEqual(action, ('横移对准门洞', 'd'))
            self.assertFalse(track.block_search)
            self.assertEqual(track.portal, (808, 641, 284))
        with (patch.object(hotel_door, '_read_doors', read_up),
              patch.object(hotel_door, 'find_near_portal', return_value=(760, 641, 284))):
            track.portal = None
            action = hotel_door.door_action(self.frame, self.task, verified_prompt=True, track=track)
            self.assertEqual(action, ('靠近首领门', 'w'))
            self.assertFalse(track.block_search)
            self.assertEqual(track.portal, (760, 641, 284))
        # 若只有远侧另一门槽出现，绝不接管并置 block_search=True
        track2 = hotel_door.DoorTrack(compensate=True)
        track2.lock(self.frame, 849, 152, '首领门')
        track2.close_approach = True
        def read_far(frame, task, left, top, right, groups, **kw):
            groups['首领门'] = [(1210, 70)]
        with patch.object(hotel_door, '_read_doors', read_far):
            self.assertIsNone(hotel_door.door_action(self.frame, self.task, verified_prompt=True, track=track2))
            self.assertTrue(track2.block_search)

    def test_recovering_lock_resumes_same_portal_or_rolls_back_on_hud_mismatch(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame, 738, 61, '战斗门')
        track.begin_backup_reobserve()
        self.task.ocr.return_value = []
        with patch.object(hotel_door, 'find_near_portal', return_value=(698, 680, 210)):
            bad = self.frame.copy()
            bad[150:180, :320] = 0
            self.assertIsNone(hotel_door.door_action(bad, self.task, verified_prompt=True, track=track))
            self.assertTrue(track.recovering_lock)
            self.assertIsNone(track.kind)
            self.assertEqual(hotel_door.door_action(self.frame, self.task, verified_prompt=True, track=track),
                             ('靠近战斗门', 'w'))
            self.assertEqual(track.kind, '战斗门')
            self.assertFalse(track.recovering_lock)
            self.assertEqual(track.door_stage, '脱遮后重见原门洞')

    def test_retreat_does_not_take_distant_or_wrong_kind_exit(self):
        self.tracking_hud()
        for kind, x in [('补给门', 800), ('战斗门', 1450)]:
            track = hotel_door.DoorTrack(compensate=True)
            track.lock(self.frame, 800, 170, '战斗门')
            track.begin_backup_reobserve()
            def read(*args, **kw):
                args[5][kind] = [(x, 170)]
            with patch.object(hotel_door, '_read_doors', side_effect=read):
                self.assertIsNone(hotel_door.door_action(self.frame,self.task,track=track))
                self.assertTrue(track.recovering_lock)

    def test_retreat_clears_old_motion_and_requires_fresh_alignment(self):
        tr = hotel_door.DoorTrack(compensate=True)
        tr.lock(self.frame,825,90,'补给门')
        tr.close_approach = True
        tr.portal = (825,654,210)
        tr._remember(825,654,'补给门',portal=tr.portal)
        tr.begin_crossing()
        self.assertTrue(tr.commit_until)
        tr.direct_cross_tried = True
        tr.begin_crossing()
        self.assertFalse(tr.commit_until)
        tr.side_steps = 3
        tr.correct_stall = True
        tr.begin_backup_reobserve()
        self.assertIsNone(tr.last_portal)
        self.assertEqual(tr.side_steps,0)
        self.assertFalse(tr.correct_stall)
        tr.lock(self.frame,hotel_door.aim_x_for(117)-31,117,'补给门')
        self.assertEqual(tr.direction()[1],'left_small')

    def test_displaced_door_needs_both_edges_and_base_without_rival(self):
        f = self.frame
        f[340:550,230:243] = (36,80,116)
        f[560:770,272:285] = (60,145,195)
        self.assertIsNone(hotel_door.displaced_exit_side(f))
        f[800:850,263:340] = (60,145,195)
        self.assertEqual(hotel_door.displaced_exit_side(f), 'left_small')
        self.assertEqual(hotel_door.displaced_exit_side(f[:,::-1]), 'right_small')
        self.assertIsNone(hotel_door.displaced_exit_side(np.maximum(f,f[:,::-1])))

    def test_far_left_opening_below_hud_only_proposes_camera_check(self):
        self.draw_opening(208,343,121)
        self.assertEqual(hotel_door.left_curtain(self.frame),(208,343))
        self.assertIsNone(hotel_door.find_near_portal(self.frame,threshold=True))
        self.frame[460:] = 0
        self.assertIsNone(hotel_door.left_curtain(self.frame))

    def test_after_strafe_recheck_uses_fresh_marker_and_lower_jamb(self):
        self.tracking_hud()
        self.frame[205:336,670:824] = 150
        self.frame[530:581,660:799] = (60,142,195)
        self.frame[355:530,798:804] = 45
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,825,100,'战斗门')
        track.close_approach = True
        track.portal = (825,610,210)
        track.side_steps = 1
        def read(*args, **kwargs):
            args[5]['战斗门'] = [(729,100)]
        with patch.object(hotel_door, '_read_doors', side_effect=read):
            for _ in range(2):
                self.assertEqual(hotel_door.door_action(self.frame,self.task,track=track),
                                 ('靠近战斗门','w'))
        self.assertEqual(track.portal[0],729)
        self.assertEqual(track.follow_portal(self.frame), ('靠近战斗门','w'))
        self.frame[355:530,798:804] = 0
        self.assertIsNone(track.follow_portal(self.frame))

    def test_after_strafe_rejects_mismatched_threshold(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,825,100,'战斗门')
        track.close_approach = True
        track.portal = (825,610,210)
        track.side_steps = 1
        def read(*args, **kwargs):
            args[5]['战斗门'] = [(710,100)]
        with patch.object(hotel_door, '_read_doors', side_effect=read), patch.object(
                hotel_door,'find_near_portal', return_value=(850,610,210)):
            self.assertIsNone(hotel_door.door_action(self.frame,self.task,track=track))
        self.assertEqual(track.portal,(825,610,210))

    def test_occluded_exit_after_right_step_uses_jambs_and_turns_back(self):
        import cv2
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame,699,95,'战斗门')
        track.close_approach = True
        track.portal = (699,610,210)
        track.x, track.y = track.portal[:2]
        cv2.line(self.frame,(452,340),(473,575),(42,105,156),6)
        cv2.line(self.frame,(756,340),(768,666),(80,92,110),10)
        self.frame[627:684,499:537] = (60,142,195)
        self.assertIsNone(track.follow_portal(self.frame))
        track.side_steps,track.last_side = 1,'d'
        for _ in range(2):
            self.assertEqual(track.follow_portal(self.frame), ('对准近门光幕','left_small'))
            self.assertAlmostEqual(track.x,622,delta=10)
        centered = self.frame.copy()
        centered[340:] = np.roll(centered[340:], 90, axis=1)
        self.assertEqual(track.follow_portal(centered), ('靠近战斗门','w'))
        self.assertAlmostEqual(track.x, 712, delta=10)
        self.frame[627:684,499:537] = 0
        self.assertIsNone(track.follow_portal(self.frame))
        self.frame[627:684,499:537] = (60,142,195)
        self.frame[:,740:780] = 0
        self.assertIsNone(track.follow_portal(self.frame))

    def test_real_capture_displaced_left_doorway_and_negative_samples(self):
        import os
        import cv2
        base = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'screenshots')

        def load(name):
            path = os.path.join(base, name)
            if not os.path.exists(path):
                self.skipTest(f'缺少真实截图样本: {name}')
            return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)

        pos_name = '2026-12-22_21-55-24-045_旅馆待接手_original.png'
        img = load(pos_name)
        clean = img.copy()
        black = clean[:340, :825].max(axis=2) == 0
        clean[:340, :825][black] = (45, 70, 95)
        portal = hotel_door.find_near_portal(img, threshold=True)
        for sample in (img, clean):
            self.assertEqual(hotel_door.displaced_exit_side(sample), 'left_small')
            found = hotel_door.find_near_portal(sample, threshold=True)
            self.assertIsNotNone(found)
            self.assertAlmostEqual(found[0], 310, delta=60)
            self.assertGreaterEqual(found[1], 610)
            self.assertEqual(found, portal)

        negatives = (
            '2026-12-20_16-52-51-350_旅馆待接手_original.png',
            '2026-12-20_16-45-36-233_旅馆待接手_original.png',
            '2026-12-20_21-48-57-754_旅馆待接手_original.png',
            '2026-12-20_21-55-41-281_旅馆待接手_original.png',
            '2026-12-22_19-46-44-305_旅馆待接手_original.png',
            '2026-12-22_19-55-18-480_旅馆待接手_original.png',
            '2026-12-22_20-27-03-279_旅馆待接手_original.png',
            '2026-12-22_21-42-14-386_旅馆待接手_original.png',
            os.path.join('error', '2026-12-20_21-41-39-087_error_HotelTask_RuntimeError_original.png'),
        )
        for name in negatives:
            with self.subTest(neg=name):
                neg = load(name)
                clean_neg = neg.copy()
                neg_black = clean_neg[:340, :825].max(axis=2) == 0
                clean_neg[:340, :825][neg_black] = (45, 70, 95)
                for sample in (neg, clean_neg):
                    self.assertIsNone(hotel_door.find_near_portal(sample, threshold=True))
                    self.assertIsNone(hotel_door.displaced_exit_side(sample))

    def test_begin_backup_reobserve_resets_checked_side(self):
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame, 777, 150, '战斗门')
        track.checked_side = True
        track.begin_backup_reobserve()
        self.assertFalse(track.checked_side)
        self.assertTrue(track.recovering_lock)
        self.assertIsNone(track.kind)
        self.assertEqual((track.last_seen_kind, track.last_seen_x), ('战斗门', 777))

    def test_close_portal_missing_falls_back_to_coaxial_ocr_without_blocking(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame, 771, 79, '战斗门')
        track.portal = (798, 610, 210)
        track.portal_until = 9999999999.
        track.close_approach = True
        track.x, track.y = 798, 610

        def read_coaxial(frame, task, left, top, right, groups, **kw):
            groups['战斗门'] = [(771, 79)]

        with (patch.object(hotel_door, '_read_doors', side_effect=read_coaxial),
              patch.object(hotel_door, 'find_near_portal', return_value=None),
              patch.object(hotel_door, '_lit_portal', return_value=None)):
            action = hotel_door.door_action(self.frame, self.task, verified_prompt=True, track=track)
        self.assertEqual(action, ('靠近战斗门', 'w'))
        self.assertIsNone(track.portal)
        self.assertFalse(track.close_approach)
        self.assertFalse(track.block_search)
        self.assertEqual((track.kind, track.x, track.y), ('战斗门', 771, 79))

    def test_recovering_lock_after_side_check_accepts_displaced_portal_and_turns(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame, 777, 150, '战斗门')
        track.begin_backup_reobserve()
        self.task.ocr.return_value = []
        with patch.object(hotel_door, 'find_near_portal', return_value=(310, 610, 340)):
            # 未经过侧面复核前，不得直接吸收远超 last_seen_x±220 的光幕。
            self.assertIsNone(hotel_door.door_action(self.frame, self.task, verified_prompt=True, track=track))
            self.assertTrue(track.recovering_lock)
            # 经过侧面转向复核后，接受唯一侧移光幕并触发对准转向。
            track.checked_side = True
            action = hotel_door.door_action(self.frame, self.task, verified_prompt=True, track=track)
        self.assertEqual(action, ('对准近门光幕', 'left_small'))
        self.assertEqual(track.kind, '光幕')
        self.assertFalse(track.recovering_lock)
        self.assertTrue(track.close_approach)
        self.assertEqual(track.portal, (310, 610, 340))

    def test_after_strafe_allows_90px_perspective_offset_and_hits_20261223_capture(self):
        import os
        import cv2
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame, 754, 150, '战斗门')
        track.close_approach = True
        track.portal = (754, 610, 218)
        track.side_steps = 1

        def read(*args, **kwargs):
            args[5]['战斗门'] = [(656, 150)]

        with (patch.object(hotel_door, '_read_doors', side_effect=read),
              patch.object(hotel_door, 'find_near_portal', return_value=(746, 610, 210))):
            action = hotel_door.door_action(self.frame, self.task, track=track)
        self.assertEqual(action, ('靠近战斗门', 'w'))
        self.assertEqual(track.portal, (746, 610, 210))

        base = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'screenshots')
        path = os.path.join(base, '2026-12-23_12-59-04-520_旅馆待接手_original.png')
        if not os.path.exists(path):
            self.skipTest('缺少真实截图样本: 2026-12-23_12-59-04-520_旅馆待接手_original.png')
        img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(hotel_door.find_near_portal(img, threshold=True, after_side=True), (688, 615, 210))

    def test_direct_cross_allows_152px_offset_and_keeps_w_on_occlusion_mismatch(self):
        self.tracking_hud()
        track = hotel_door.DoorTrack(compensate=True)
        track.lock(self.frame, 852, 124, '补给门')
        track.close_approach = True
        with (patch.object(hotel_door, '_threshold_openings', return_value=[(872, 610, 210)]),
              patch.object(hotel_door, '_floor_portals', return_value=[]),
              patch.object(hotel_door, 'monotonic', return_value=10.0)):
            # 13:28:36 现场偏移 872-720=+152px，不得差 1px 急刹；立即进入直冲窗口。
            self.assertEqual(track._continue_threshold(self.frame), ('靠近补给门', 'w'))
            self.assertTrue(track.crossing)
            self.assertAlmostEqual(track.cross_until, 11.6)
        # 遮挡时门槛碎成仍与原门水平重叠的短时偏移碎片（或窄碎片），直冲窗口内保持 W。
        for fragment in ((710, 620, 180), (800, 625, 130)):
            with (patch.object(hotel_door, '_threshold_openings', return_value=[fragment]),
                  patch.object(hotel_door, 'monotonic', return_value=10.5)):
                self.assertEqual(track.follow(self.frame, walking=True), ('靠近补给门', 'w'))
        # 若新帧识别出与原门明显远离/无重叠的独立开口（或纵坐标跳变），须立即松键复核。
        for unrelated in ((1260, 620, 210), (650, 620, 210), (872, 760, 210)):
            with (patch.object(hotel_door, '_threshold_openings', return_value=[unrelated]),
                  patch.object(hotel_door, 'monotonic', return_value=10.55)):
                self.assertIsNone(track.follow(self.frame, walking=True))
                self.assertEqual(track.reason, '光幕偏离原锁定门')
        # 但若真出现两扇分离的竞争门，仍须立即急停。
        with (patch.object(hotel_door, '_threshold_openings', return_value=[(710, 620, 180), (1100, 620, 180)]),
              patch.object(hotel_door, 'monotonic', return_value=10.6)):
            self.assertIsNone(track.follow(self.frame, walking=True))
            self.assertEqual(track.reason, '门槛不唯一')
