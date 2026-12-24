"""读旅馆房号、难度和选门提示。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.modules import hotel_door


class HotelDoorTest(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080,1920,3), dtype=np.uint8)
        self.words = { (20,280,510,335):('选择一扇门进入下一房间',),
                       (30,108,395,281):('1/12','进度','250','辉煌岁月层级难度III') }
        self.task = SimpleNamespace(ocr=Mock(return_value=[]))
        self.enterContext(patch.object(hotel_door, '_read', side_effect=lambda f,t,*b:self.words.get(b,())))

    def test_prompt_needs_its_own_words(self):
        self.assertTrue(hotel_door.room_prompt(self.frame,self.task))
        self.words[(20,280,510,335)] = ('击败全部敌人',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task))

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

    def test_strokes_on_screen_decide_between_two_and_three(self):
        """OCR 都读成 III。只有正好两条干净的竖线才改成 II，三条、缺一条或分不清时照旧。"""
        for name, strokes, back, expected in (
                ('两条', (241, 248), 30, 'II'), ('整体偏一像素', (242, 249), 30, 'II'), ('三条', (241, 248, 255), 30, 'III'),
                ('三条缺中间', (241, 255), 30, 'III'), ('一条', (251,), 30, 'III'), ('看不到竖线', (), 30, 'III'),
                ('背景太亮', (241, 248), 215, 'III')):
            with self.subTest(name):
                self.frame[235:280, 200:400] = back
                for x in strokes:
                    self.frame[250:264, x:x+2] = (160, 222, 232)
                self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,12),expected))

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
        for words, expected in ((('进度','8/12'), (8,12)), (('进度','8/','/12'), (8,12)), (('进度','11','/12'), (11,12)),
                                ((), None), (('进度','/12'), None), (('C',), None), (('进度','击败所有敌人','0/6'), None)):
            with patch.object(hotel_door, '_read', return_value=words):
                self.assertEqual(hotel_door.counter(None, None), expected)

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

    def test_door_name_over_the_prompt_may_spoil_one_short_stretch(self):
        wide, line = (20,280,510,335), (65,284,340,332)
        for text, expected in (('选择一扇门进头下一房间',True), ('选择一扇门迸过下一房间',True), ('战斗一扇门进入下一房间',True),
                               ('选择一扇门进入下一战斗',True), ('选择一扇门战斗下一房间',True), ('选择一扇门进斗一房间',True),
                               ('战择一扇门进入下一房斗',False), ('选择一扇门',False), ('下一房间',False),
                               ('与目标交互后开启战斗',False), ('交互后结算本局',False), ('击败所有敌人',False), ('',False)):
            with self.subTest(text):
                self.words[wide] = self.words[line] = (text,)
                self.assertIs(hotel_door.room_prompt(self.frame,self.task,progress=(1,12)),expected)
        self.words[wide], self.words[line] = ('选择一扇门进头下一房间',), ('与目标交互后开启战斗',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(1,12)))

    def test_supply_name_overlaps_prompt_requires_clean_second_read(self):
        prompt = '选择一扇门进入下一房间'
        self.words[(20,280,510,335)] = (prompt,'补给商店')
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(3,8)))
        self.words[(65,284,340,332)] = (prompt,)
        self.assertTrue(hotel_door.room_prompt(self.frame,self.task,progress=(3,8)))

    def test_isolated_tier_bar_needs_both_titles_and_rejects_extra_strokes(self):
        self.words[(30,108,395,281)] = ('进度','3/8','辉煌岁月层级难度')
        self.words[(28,235,410,280)] = self.words[(30,240,290,275)] = ('辉煌岁月层级难度',)
        self.frame[248:265,251:254] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,8),'I'))
        self.frame[248:265,260:263] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,8),None))

    def test_event_interaction_requires_matching_objective_key_and_option(self):
        from src.daily_flow.modules import hotel_special as hs
        from unittest.mock import patch
        good = ['与目标交互后进行随机事件','F','开启事件','F开启事件']
        boxes = (72,287,365,328), (920,540,970,585), (1050,537,1300,590), (870,505,1310,610)
        for i,wrong in enumerate(['选择一扇门','E','商店','F购买','']):
            words = good.copy()
            if wrong:
                words[i] = wrong
            with patch.object(hs,'_read',side_effect=lambda f,t,*b,words=dict(zip(boxes,words)): (words[b],)):
                action = hs.event_target(self.frame,self.task)
                self.assertEqual(action,None if wrong else ('电话开启随机事件','f'))

    def test_tier_bar_in_front_of_wall(self):
        self.frame[248:265,241:288] = 0
        self.frame[248:265,251:253] = (167,229,241)
        self.frame[258:265,266] = (180,184,204)
        self.assertTrue(hotel_door.single_tier_bar(self.frame))
        self.frame[248:265,266] = (167,229,241)
        self.assertFalse(hotel_door.single_tier_bar(self.frame))

    def test_tier_one_is_proved_by_its_own_stroke(self):
        self.words[(30,108,395,281)] = ('2/8','进度','720','辉煌岁月层级难度1')
        self.words[(28,235,410,280)] = ('辉煌岁月层级难度',)
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度1',)
        self.frame[245:270,235:290] = 0
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((2,8),None))
        self.frame[248:265,251:254] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((2,8),'I'))
