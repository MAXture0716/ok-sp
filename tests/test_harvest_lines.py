"""全部点位、坐标和组合为合成测试；不读取外部地图包、不运行游戏。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from src.daily_flow.modules import harvest_lines as lines, harvest_run as hr
from src.daily_flow.modules.exploration import pack


def point(key, u, material='合成材料甲'):
    return dict(id=key, u=u, v=0., x=u*hr.harvest_nav.UNIT*100, y=0., z=0.,
                name=material, region='fixture', title=key, code=key)


def step(a,b):
    return [[float(x),0.] for x in range(a,b+1)]


class LocalMapLines(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.source = self.root/'harvest_lines.json'
        self.raw = {'map_version':pack.SUPPORTED_VERSION, 'lines':{
            '甲':{'entry':'a','material':'合成材料甲','stops':[['p',step(0,4)]]},
            '乙':{'entry':'a','material':'合成材料甲','stops':[['q',step(0,8)]],
                 'link':{'from':'甲','path':step(4,8)}},
            '丙':{'entry':'b','material':'合成材料乙','stops':[['r',step(20,24)]]},
        }, 'combos':{'组合':['甲','乙','丙']}}
        self.ports=[(point('a',0),(0.,0.)),(point('b',20),(20.,0.))]
        self.materials={'合成材料甲':[point('p',4),point('q',8)],
                        '合成材料乙':[point('r',24,'合成材料乙')]}
        self.unit=hr.harvest_nav.UNIT

    def load(self, raw=None):
        self.source.write_text(json.dumps(self.raw if raw is None else raw), encoding='utf-8')
        return lines.catalog(self.source,root=self.root)

    def test_combo_selection_and_linked_route_order(self):
        data=self.load()
        self.assertEqual(data.options(), ['组合','甲','乙','丙'])
        self.assertEqual(lines.selection(data,['组合','甲','丙']),['甲','乙','丙'])
        result=lines.plans(data,['组合'],self.ports,self.materials,self.unit)
        self.assertEqual(len(result),2)
        a,b=result[0].candidate.legs
        self.assertEqual(a.approach_uv,b.start_uv)
        self.assertEqual(a.approach_uv,b.path_uv[0])
        self.assertEqual([x.target['id'] for x in result[1].candidate.legs],['r'])
        self.assertEqual([x.target['id'] for x in lines.plans(data,['乙'],self.ports,self.materials,self.unit)[0].candidate.legs],['q'])

    def test_links_do_not_reorder_non_adjacent_or_reversed_choices(self):
        for chosen, expected in ((['甲', '丙', '乙'], ['p', 'r', 'q']), (['乙', '甲'], ['q', 'p'])):
            with self.subTest(chosen=chosen):
                r, data, _ = self.runner()
                data.combos['组合'] = chosen
                plans = r.line_plans(data, ['组合', '甲'])
                r.collect_lines(plans)
                self.assertEqual([v[1] for v in r.visits], expected)
                self.assertEqual(r.jump.call_count, len(chosen))

    def test_duplicate_or_chained_links_are_rejected_even_when_not_adjacent(self):
        self.materials['合成材料甲'].append(point('s', 10))
        for source in ('甲', '乙'):
            with self.subTest(source=source):
                raw = deepcopy(self.raw)
                raw['lines']['丙'] = dict(entry='a', material='合成材料甲', stops=[['s', step(0, 10)]],
                                           link={'from': source, 'path': step(4 if source == '甲' else 8, 10)})
                with self.assertRaisesRegex(ValueError, '衔接重复'):
                    lines.plans(self.load(raw), ['乙', '丙', '甲'], self.ports, self.materials, self.unit)

    def test_overdense_second_route_or_link_fails_before_first_teleport(self):
        r, _, _ = self.runner()
        # 原路长度很短，但每个非零小段至少占一个执行点，还要留出落地偏移。
        for linked, count in ((False, 2001), (False, 1999), (True, 2001)):
            with self.subTest(linked=linked, count=count):
                raw = deepcopy(self.raw)
                start = 4 if linked else 20
                path = [[start + 4*i/(count-1), 0.] for i in range(count)]
                if linked:
                    raw['lines']['乙']['link']['path'] = path
                else:
                    raw['lines']['丙']['stops'][0][1] = path
                with self.assertRaisesRegex(ValueError, '地图路线点位或路径无效'):
                    r.line_plans(self.load(raw), ['组合'])
                r.jump.assert_not_called()
                r.walk_target.assert_not_called()

    def test_preflight_counts_resampled_steps_and_reserves_the_landing_gap(self):
        from src.daily_flow.modules import harvest_walk
        # 每次折返 4 像素，约 1.56 米，执行时拆成两个点。总长度仍低于上限。
        path = [[4*i/1896, 0.] for i in range(1897)] + [[0., 0.], [4., 0.]] * 25
        self.raw['lines']['甲']['stops'][0][1] = path
        self.ports[0] = (self.ports[0][0], (-.1/self.unit, 0.))
        plan, = lines.plans(self.load(), ['甲'], self.ports, self.materials, self.unit)
        leg, = plan.candidate.legs
        mover = harvest_walk.Walker(None, None, None, None, Mock())
        mover.go = Mock(return_value=True)
        points = [(-2.1, 0.), *((u*self.unit, -v*self.unit) for u, v in leg.path_uv)]
        self.assertTrue(mover.follow(points, (4*self.unit, 0.), lines.RADIUS))
        self.assertEqual(len(mover.go.call_args.kwargs['trail'].path), harvest_walk.MAX_FOLLOW_POINTS)
        path.extend([[0., 0.], [4., 0.]])
        self.assertLess(len(path), harvest_walk.MAX_FOLLOW_POINTS)
        with self.assertRaisesRegex(ValueError, '地图路线点位或路径无效'):
            lines.plans(self.load(), ['甲'], self.ports, self.materials, self.unit)

    def test_invalid_catalog_or_selection_fails_closed(self):
        with self.assertRaisesRegex(ValueError,'缺少本机'):
            lines.catalog(self.source,root=self.root)
        for edit in (
            lambda raw:raw.update(map_version='old'),
            lambda raw:raw['combos'].update(错误=['不存在']),
            lambda raw:raw['lines']['甲']['stops'][0][1].append([True,0]),
            lambda raw:raw['lines']['甲']['stops'][0][1].append([float('nan'),0])):
            raw=deepcopy(self.raw);edit(raw)
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                self.load(raw)
        data=self.load()
        for names in ('甲',[],['不存在'],[1]):
            with self.subTest(names=names),self.assertRaises(ValueError):
                lines.selection(data,names)
        self.source.write_text('{"map_version":1,"map_version":2}',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'重复字段'):
            lines.catalog(self.source,root=self.root)

    def test_local_file_cannot_follow_links_or_escape(self):
        data=self.load()
        with self.assertRaises(ValueError):
            lines.catalog(self.source,root=self.root/'nope')
        alias=self.root/'alias.json'
        try:
            alias.symlink_to(self.source)
        except OSError:
            self.skipTest('当前系统不允许创建符号链接')
        with self.assertRaises(ValueError):
            lines.catalog(alias,root=self.root)
        self.assertEqual(lines.catalog(self.source,root=self.root).digest,data.digest)

    def test_preflight_requires_current_ports_targets_and_contiguous_paths(self):
        data=self.load()
        for ports, materials in (([],self.materials),(self.ports,{})):
            with self.assertRaises(ValueError):
                lines.plans(data,['组合'],ports,materials,self.unit)
        for edit in (
            lambda raw:raw['lines']['甲']['stops'][0].__setitem__(1,[[0,0],[100,0],[4,0]]),
            lambda raw:raw['lines']['乙']['link'].__setitem__('path',step(1,8)),
            lambda raw:raw['lines']['丙'].__setitem__('entry','missing'),
            lambda raw:raw['lines']['甲'].update(link={'from':'乙','path':step(0,4)}),
            lambda raw:raw['lines']['甲']['stops'].append(['p',[[4,0]]])):
            raw=deepcopy(self.raw);edit(raw)
            data=self.load(raw)
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                lines.plans(data,['组合'],self.ports,self.materials,self.unit)

    def runner(self):
        data=self.load()
        r=hr.Run.__new__(hr.Run)
        r.native,r.lease,r.frame,r.ground=Mock(),Mock(),None,None
        r.task=NS(sleep=Mock(),info_set=Mock())
        r.unit,r.ports,r.visits,r.excluded=self.unit,self.ports,[],set()
        r.check,r.note,r.show_plan=Mock(),Mock(),Mock()
        r.pose=(0.,0.,0.)
        r.sample=lambda:(r.pose[0]*r.unit,-r.pose[1]*r.unit,r.pose[2])
        def jump(target,choices):
            entry,pos=choices[0]
            r.pose=(*pos,0.)
            return entry['title']
        def walk(mover,target,radius,path,*,planned):
            self.assertTrue(planned)
            r.pose=(*path[-1],0.)
            return True
        r.jump=Mock(side_effect=jump)
        r.walk_target=Mock(side_effect=walk)
        r.record=lambda p,via,reached:r.visits.append((p['name'],p['id'],via,reached))
        self.enterContext(patch.object(hr.harvest_materials,'breakthrough_materials',return_value=self.materials))
        self.enterContext(patch.object(hr.harvest_walk,'Walker'))
        query=self.enterContext(patch.object(hr.harvest_nav,'plan_auto',side_effect=AssertionError('不能替换选定路线')))
        return r, data, query

    def test_preset_preflight_and_landing_allow_the_same_offsets(self):
        run, _, query = self.runner()
        for end_gap, landing in ((1.5000005, 0.), (0., 1.95)):
            with self.subTest(end_gap=end_gap, landing=landing):
                # 入口前 0.1 米容差和实际落点漂移是两段不同的距离。
                path = [[(.1 + i)/self.unit, 0.] for i in range(111)]
                self.raw['lines']['甲']['stops'][0][1] = path
                self.materials['合成材料甲'][0]['u'] = path[-1][0] + end_gap/self.unit
                plan, = lines.plans(self.load(), ['甲'], self.ports, self.materials, self.unit)
                leg, = plan.candidate.legs
                here = (-landing/self.unit, 0.)
                checked, why, _ = run._plan_leg(plan, leg, here, 0., lines.RADIUS, 100.)
                self.assertIsNotNone(checked, why)
                self.assertEqual(checked[0], here)
                self.assertEqual(checked[-1], tuple(path[-1]))
        query.assert_not_called()

    def test_full_runner_visits_mixed_combination_in_order_and_never_plans(self):
        r,data,query=self.runner()
        selected=r.line_plans(data,['组合','甲'])
        r.collect_lines(selected)
        self.assertEqual(r.jump.call_count,2)
        self.assertEqual([v[1] for v in r.visits],['p','q','r'])
        self.assertTrue(all(v[-1] for v in r.visits))
        self.assertIn('实际拾取以游戏为准',r.note.call_args.args[0])
        query.assert_not_called()

    def test_batch_preflight_rejects_bad_second_route_before_any_input(self):
        r,data,_=self.runner()
        r.ports=self.ports[:1]
        with self.assertRaises(ValueError):
            r.line_plans(data,['组合'])
        r.jump.assert_not_called()
        r.walk_target.assert_not_called()

    def test_drift_or_blocked_stops_remaining_routes(self):
        for drift in (True,False):
            with self.subTest(drift=drift):
                r,data,query=self.runner()
                if drift:
                    def jump(*args):
                        r.pose=(50.,0.,0.)
                        return '确认'
                    r.jump.side_effect=jump
                else:
                    r.walk_target.side_effect=None
                    r.walk_target.return_value=False
                with self.assertRaisesRegex(RuntimeError,'停止剩余路线'):
                    r.collect_lines(r.line_plans(data,['组合']))
                self.assertEqual(r.jump.call_count,1)
                self.assertEqual(r.walk_target.call_count,0 if drift else 1)
                self.assertFalse(r.visits[0][-1])
                query.assert_not_called()
