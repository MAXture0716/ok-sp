import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import numpy as np

from src.daily_flow.modules import hotel_entry as entry
from src.daily_flow.modules import hotel_difficulty as difficulty


class HotelEntryTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080,1920,3),np.uint8)
        self.task = SimpleNamespace(ocr=Mock(return_value=[]))
        self.words = {}
        self.enterContext(patch.object(entry,'_text',side_effect=lambda f,t,b:self.words.get(b,'')))

    def read(self):
        return entry.entry_action(self.frame,self.task,lambda *a,**k:None)

    def test_room_start_fallback_needs_exact_key_action_and_objective(self):
        self.words.update({(1050,537,1300,590):'开启战斗',(72,287,365,328):'与目标交互后开启战斗',
                           (870,505,1310,610):'F开启战斗'})
        self.assertTrue(entry.room_start(self.frame,self.task))
        for box,value in (((913,533,983,599),'E'),((870,505,1310,610),'F钩索'),
                          ((870,505,1310,610),'开启战斗'),((72,287,365,328),'交互后结算本局'),
                          ((1050,537,1300,590),'开启事件')):
            with patch.dict(self.words,{box:value}):
                self.assertFalse(entry.room_start(self.frame,self.task))

    def test_lobby_requires_hotel_layer_and_weekly_context(self):
        self.words[(100,29,297,98)] = entry.HOTEL
        self.words[(1115,947,1350,1011)] = entry.LAYER
        self.assertIsNone(self.read())
        self.words[(72,285,235,356)] = '每周报酬1700/3000'
        self.assertEqual(self.read(),('选择辉煌岁月层级',(1235,981)))

    def registration(self, selected=0, highest=2):
        self.frame.fill(0)
        self.words.update({(100,29,297,98):entry.HOTEL+entry.LAYER,
                          (1430,97,1650,138):entry.LAYER,
                          (1539,953,1742,1026):'登记入住',
                          (119,955,279,1008):'难度Xgx',  # 指针挡住末尾
                          (1430,132,1565,174):'难度'+difficulty.TIERS[selected]})
        self.frame[969:1007,1510:1770] = (145,195,210)
        for i,x in enumerate(difficulty.CENTERS):
            if i <= highest:
                self.frame[945:990,x-4:x+4] = 230
                self.frame[973:992,x+34:x+58] = 210
            else:
                self.frame[961:969,x+66:x+76] = 95
                self.frame[970:986,x+60:x+62] = self.frame[970:986,x+81:x+83] = 95
            if i == selected:
                self.frame[1003:1006,x:x+120] = 220
                self.frame[1009:1017,x-25:x+125,0] = 74
                for j in range(i+1):
                    self.frame[146:162,1490+9*j:1493+9*j] = 170

    def test_tier_without_a_team_is_never_taken_for_a_registration(self):
        """退出一局后停在最高档；那一档没配队时按钮是「配置阵容」：不是目标档就换档，是目标档就报没配队。"""
        self.registration(2)
        self.words[(1539,953,1742,1026)] = '配置阵容'
        self.assertEqual(self.read(),('选择难度I',(116,959)))
        self.registration(0)
        self.words[(1539,953,1742,1026)] = '配置阵容'
        self.assertEqual(self.read(),(entry.NO_TEAM + 'I',(1518,988)))
        self.words[(1430,132,1565,174)] = ''
        self.assertIsNone(self.read())

    def test_outside_run_needs_a_finished_register_page_or_the_world(self):
        def outside():
            return entry.outside_run(self.frame,self.task,lambda *a,**k:None)
        self.assertFalse(outside())
        for button, expected in (('登记入住',True),('配置阵容',True),('',False)):
            self.registration(2)
            self.words[(1539,953,1742,1026)] = button
            with self.subTest(button):
                self.assertIs(outside(),expected)
        self.words[(1635,953,1850,1026)] = '续订客房'  # 只是保留了进度
        self.assertFalse(outside())
        self.words.clear()
        with patch.object(entry,'entry_action',return_value=('打开主菜单','esc')):
            self.assertTrue(outside())
        with patch.object(entry,'entry_action',return_value=('续订客房',(1742,988))):
            self.assertFalse(outside())

    def test_register_uses_highlight_and_title_not_cursor_or_particles(self):
        self.registration(2)
        self.assertEqual(self.read(),('选择难度I',(116,959)))
        self.registration()
        self.assertEqual(self.read(),('登记入住难度I',(1518,988)))
        self.frame[146:162,1499:1502] = 180  # 截断的 II
        self.assertIsNone(self.read())
        self.registration()
        self.frame[1000:1018] = 0
        self.assertIsNone(self.read())
        self.registration()
        self.frame[969:1007,1510:1770] = 80
        self.assertIsNone(self.read())

    def test_three_modes_lock_boundary_and_offset(self):
        self.task.config = {difficulty.MODE:'最高'}
        self.registration(2)
        self.assertEqual(self.read()[0],'登记入住难度III')
        self.words[(1430,132,1565,174)] = '难度II'
        self.assertIsNone(self.read())
        self.words[(1430,132,1565,174)] = '难度IIIII'
        self.words[(1430,136,1524,169)] = '难度III'
        self.assertEqual(self.read()[0],'登记入住难度III')
        self.frame[142:168,1505:1524] = 0
        self.assertIsNone(self.read())
        self.registration()
        self.assertEqual(self.read(),('选择难度III',(683,959)))
        self.task.config[difficulty.MODE] = '最高-X'
        self.assertEqual(self.read(),('选择难度II',(400,959)))
        self.registration(1)
        self.assertEqual(self.read()[0],'登记入住难度II')
        self.task.config[difficulty.OFFSET] = 4
        self.assertEqual(self.read()[0],'选择难度I')
        self.task.config[difficulty.OFFSET] = -1
        self.assertIsNone(self.read())
        self.task.config = {difficulty.MODE:'最高'}
        self.registration(4,4)
        self.assertEqual(self.read()[0],'登记入住难度V')
        self.frame[940:998,900:1080] = 0  # 黑块不等于锁
        self.assertIsNone(self.read())

    def test_first_room_f_requires_progress_target_and_matching_hotel_layer(self):
        self.words.update({(1050,537,1300,590):'开启战斗',(913,533,983,599):'F',
                          (49,111,160,187):'进度1/12',
                          (50,238,370,276):entry.LAYER+'难度III',
                          (72,287,365,328):'与目标交互后开启战斗'})
        self.assertEqual(self.read(),('第一房开启战斗','f'))
        for box in ((913,533,983,599),(49,111,160,187),(50,238,370,276),(72,287,365,328)):
            old = self.words.pop(box)
            self.assertIsNone(self.read())
            self.words[box] = old
        self.words[(49,111,160,187)] = '进度11/12'
        self.assertIsNone(self.read())
        self.words[(49,111,160,187)] = '进度1/12'
        self.words[(1050,537,1300,590)] = '钩索'
        self.assertIsNone(self.read())

    def test_old_event_page_never_triggers_any_hotel_action(self):
        self.assertFalse(hasattr(entry, 'same_event_list'))
        self.words.update({
            (103, 43, 241, 91): '城中大事',
            (1620, 169, 1890, 218): entry.HOTEL,
            (1560, 953, 1735, 1026): '前往',
        })
        self.frame[969:1007, 1490:1810] = 240
        self.assertIsNone(self.read())

    def test_main_menu_opens_todo_reusing_roam_entry_and_ocr_fallback(self):
        def hit_template(key, *a, **kw):
            return {'menu_anchor': (350, 310), 'roam_entry': (559, 481)}.get(key)
        self.assertEqual(entry.entry_action(self.frame, self.task, hit_template), ('打开待办事项', (559, 481)))

        # 模板未命中时，仅在确认主菜单上下文且精准读到「待办事项」时使用 OCR 中心坐标。
        self.words[(402, 582, 502, 622)] = '城中动向'
        self.task.ocr = Mock(return_value=[
            SimpleNamespace(name='待办事项', x=516, y=467, width=82, height=27),
        ])
        self.assertEqual(self.read(), ('打开待办事项', (557, 480)))

        # 无主菜单上下文时绝不误点。
        self.words.pop((402, 582, 502, 622))
        self.assertIsNone(self.read())

    def test_todo_page_switches_from_any_default_tab_and_waits_for_card_ready(self):
        self.words[(90, 22, 260, 68)] = '待办事项'
        tab_boxes = [
            SimpleNamespace(name='城中漫游', x=302, y=220, width=148, height=34),
            SimpleNamespace(name='1历练', x=614, y=220, width=102, height=36),
            SimpleNamespace(name=entry.HOTEL, x=904, y=224, width=138, height=28),
            SimpleNamespace(name='假想实验', x=1212, y=224, width=96, height=28),
            SimpleNamespace(name='作战范式', x=1500, y=224, width=98, height=28),
        ]
        card_boxes = []

        def fake_ocr(*, frame, x, y, to_x, to_y, threshold):
            self.assertEqual(frame.shape[:2], (1080, 1920))
            if round(y * 1080) <= 200:
                return tab_boxes
            return card_boxes

        self.task.ocr = fake_ocr

        # 任意默认页签（城中漫游 / 历练 / 假想实验 / 作战范式）均动态点击希尔伯特旅馆页签。
        for default_tab in ('城中漫游', '历练', '假想实验', '作战范式'):
            with self.subTest(default_tab=default_tab):
                self.words[(90, 52, 290, 102)] = default_tab
                self.assertEqual(self.read(), ('切换希尔伯特旅馆页签', (973, 238)))

        # 左边的小图标被读成一个字粘在前面：照样认得，点的位置不跟着文字框左边跑。
        for name, x in (('à'+entry.HOTEL, 884), (entry.HOTEL, 858)):
            tab_boxes[2] = SimpleNamespace(name=name, x=x, y=224, width=1042-x, height=28)
            with self.subTest(name):
                self.assertEqual(self.read(), ('切换希尔伯特旅馆页签', (973, 238)))
        tab_boxes[2] = SimpleNamespace(name='前往酒馆'+entry.HOTEL, x=804, y=224, width=238, height=28)
        self.assertIsNone(self.read())
        tab_boxes[2] = SimpleNamespace(name=entry.HOTEL, x=904, y=224, width=138, height=28)

        # 刚切换页签但亮底未稳定 -> 返回 None 并给出拒绝原因，禁止提前点卡片。
        self.words[(90, 52, 290, 102)] = entry.HOTEL
        self.words[(100, 29, 297, 98)] = '待办事项' + entry.HOTEL
        self.assertIsNone(self.read())
        self.assertIn('过渡中', entry.todo_entry_reject_reason(self.frame, self.task))

        # 亮底已选中，但卡片内容还在加载 -> 耐心等待，不盲点。
        self.frame[218:258, 888:1058] = 225
        self.assertIsNone(self.read())
        self.assertIn('加载中', entry.todo_entry_reject_reason(self.frame, self.task))

        # 卡片文本已出但画面仍纯黑遮挡 -> 拒绝盲点。
        card_boxes[:] = [
            SimpleNamespace(name='每周积分230/3000', x=316, y=337, width=190, height=37),
            SimpleNamespace(name=entry.HOTEL, x=498, y=677, width=150, height=28),
            SimpleNamespace(name='积分兑换', x=388, y=754, width=66, height=22),
        ]
        self.assertIsNone(self.read())

        # 卡片画作纹理渲染完成 -> 返回动态主画作中心，严格远离底部「积分兑换」。
        rng = np.random.default_rng(7)
        self.frame[380:660, 420:740] = rng.integers(30, 180, size=(280, 320, 3), dtype=np.uint8)
        act = self.read()
        self.assertIsNotNone(act)
        self.assertEqual(act[0], '点击希尔伯特旅馆卡片')
        cx, cy = act[1]
        self.assertEqual(cx, 573)
        self.assertLessEqual(cy, 754 - 80)
        self.assertTrue(440 <= cy <= 600)

    def test_overworld_needs_three_marks(self):
        """夜里左上角半透明的 H 只有 0.836：三处都认到就算大世界，少一处不算。"""
        scores = {'hud_h':.836, 'hud_tab':.818, 'hud_j':.831, 'hud_alt':.955, 'hud_esc':.639}
        def read(**changed):
            now = {**scores, **changed}
            return entry.entry_action(self.frame, self.task,
                                      lambda key,x,y,r,b,threshold=.90: (x,y) if now.get(key,0) >= threshold else None)
        self.assertEqual(read(), ('打开主菜单', 'esc'))
        self.assertEqual(read(hud_tab=.3), ('打开主菜单', 'esc'))
        self.assertEqual(read(hud_alt=.6, hud_esc=.9), ('打开主菜单', 'esc'))
        for gone in ({'hud_h':.6}, {'hud_tab':.3, 'hud_j':.3}, {'hud_alt':.6}):
            with self.subTest(gone):
                self.assertIsNone(read(**gone))

    def test_page_open_finds_the_close_mark_wherever_it_is(self):
        import cv2
        mark = cv2.imread('assets/templates/sp_auto_settings_close_1920x1080_1815_30.png')
        self.assertFalse(entry.page_open(self.frame, self.task))
        loaded = {}
        def exists(name):  # 和框架一样，用到才加载
            loaded[name] = SimpleNamespace(mat=mark)
            return True
        self.task.executor = SimpleNamespace(feature_set=SimpleNamespace(feature_dict=loaded, feature_exists=exists))
        rng = np.random.default_rng(3)
        self.frame[:] = rng.integers(0, 90, self.frame.shape, np.uint8)
        self.assertFalse(entry.page_open(self.frame, self.task))
        for x, y in ((1815,30), (1815,36), (1383,280)):  # 全屏页、地图侧栏、公告弹窗
            page = self.frame.copy()
            page[y:y+mark.shape[0], x:x+mark.shape[1]] = mark
            with self.subTest((x,y)):
                self.assertTrue(entry.page_open(page, self.task))
        light = np.full_like(self.frame, 170)  # 会员特权那页是浅灰底
        light[30:30+mark.shape[0], 1815:1815+mark.shape[1]] = np.where(mark.max(axis=2, keepdims=True) > 90, mark, 170)
        self.assertTrue(entry.page_open(light, self.task))

    def test_nearby_hotel_f_beats_overworld_hud_and_supports_full_bar_fallback(self):
        def overworld_hit(key, *a, **kw):
            return {'hud_h': (335, 54), 'hud_tab': (1842, 1038)}.get(key)

        self.words[(1050,537,1300,590)] = entry.HOTEL
        self.assertIsNone(self.read())
        self.words[(870, 505, 1310, 610)] = 'F' + entry.HOTEL
        self.assertEqual(entry.entry_action(self.frame, self.task, overworld_hit), ('进入希尔伯特旅馆', 'f'))
        self.words[(913, 533, 983, 599)] = 'E'
        self.assertIsNone(self.read())
        self.words[(913,533,983,599)] = 'F'
        self.assertEqual(entry.entry_action(self.frame, self.task, overworld_hit), ('进入希尔伯特旅馆', 'f'))
        self.assertIsNone(entry.entry_action(np.zeros((720,1280,3),np.uint8),self.task,Mock()))

    def test_entry_falls_back_to_renew_when_saved_run_exists(self):
        self.frame.fill(0)
        self.words.update({
            (100, 29, 297, 98): entry.HOTEL + entry.LAYER,
            (1430, 97, 1650, 138): entry.LAYER,
            (1539, 953, 1742, 1026): '终止并结算',
            (1635, 953, 1850, 1026): '续订客房',
            (1430, 132, 1565, 174): '难度IV',
        })
        self.frame[972:1004, 1520:1580, :3] = (40, 40, 40)
        self.frame[972:1004, 1648:1688, :3] = (150, 195, 220)
        self.frame[972:1004, 1792:1832, :3] = (150, 195, 220)
        self.assertEqual(self.read(), ('续订客房', (1742, 988)))
