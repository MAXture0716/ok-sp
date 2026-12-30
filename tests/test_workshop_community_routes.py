"""工坊路线导入、下载和投稿。目录与凭证均隔离，HTTP 只返回内存中的测试响应。"""
from contextlib import contextmanager
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from src import workshop_cloud as cloud, workshop_page as page, workshop_route_data as schema
from src import workshop_routes as routes
from src.daily_flow.modules import atlas_points, gather_route
from tests.test_workshop_cloud import record


def shared(**changes):
    data = dict(map_version=schema.SUPPORTED_VERSION, material='材料甲', destination='测试入口 · 12',
                line_number=7, start_world_xy=[10000, 20000], atlas_heading=-90,
                points=[[0, 0], [0, 2], [0, 4]], actions=[[1, 'jump', 0, 2, 80], [2, 'sprint', 0, 4, 300]])
    return dict(data, **changes)


def package(data, **changes):
    item = dict(kind='gather_route', schema=2, data=data)
    return json.dumps(dict(item, **changes), separators=(',', ':')).encode()


def metadata(raw, **changes):
    fields = dict(kind='gather_route', schema=2, bytes=len(raw), hash=sha256(raw).hexdigest())
    return record(**(fields | changes))


@contextmanager
def response(payload, status=200):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    yield SimpleNamespace(status_code=status, iter_content=lambda size: (raw[:size], raw[size:]))


class RouteFormatTests(TestCase):
    def test_strict_fields_numbers_and_coordinates(self):
        for changes in [
                dict(events=[]), dict(origin={'data': 'image'}), dict(checks=[]), dict(version=2),
                dict(map_version='different'), dict(material='..'), dict(destination='x\ny'),
                dict(line_number=True), dict(start_world_xy=[0, float('inf')]),
                dict(atlas_heading=float('nan')), dict(atlas_heading=180),
                dict(points=[[0, 0], [0, 1], [0, -float('inf')]]),
                dict(points=[[0, 0], [6.1, 0], [7, 0]]), dict(points=[[1, 1], [1, 2], [1, 3]])]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                schema.validate(shared(**changes))

    def test_only_bounded_actions_at_corresponding_points(self):
        invalid = [[True, 'jump', 0, 2, 80], [1, 'space', 0, 2, 80], [1, 'jump', 0, 2, 0],
                   [1, 'jump', 0, 2, 1201], [2, 'sprint', 0, 4, 10001], [1, 'jump', 2, 2, 80],
                   [1, 'jump', 0, float('nan'), 80], [3, 'jump', 0, 4, 80], [1, 'jump', 0, 2, False]]
        for action in invalid:
            with self.subTest(action=action), self.assertRaises(ValueError):
                schema.validate(shared(actions=[action]))
        for actions in [shared()['actions'][::-1], [[1, 'jump', 0, 2, 80]]*1025]:
            with self.assertRaises(ValueError):
                schema.validate(shared(actions=actions))


@skipUnless(find_spec('cv2') and find_spec('numpy') and find_spec('requests'), '需要视觉库及 HTTP 客户端')
class CommunityRouteTests(TestCase):
    def setUp(self):
        from src.daily_flow.modules import atlas_icons
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(gather_route, 'ROOT', self.root/'采集路线'))
        self.path = self.root/'导入.json'
        ports = {'测试入口 · 12': dict(x=10000, y=20000), '其他入口': dict(x=20000, y=30000)}
        self.enterContext(patch.object(atlas_points, 'selectable', return_value=ports))
        self.enterContext(patch.object(routes, 'catalog', return_value=({'材料甲', '材料乙'}, set(ports))))
        self.template = self.enterContext(patch.object(atlas_icons, 'has_template', return_value=True))
        self.http = self.enterContext(patch('requests.request', side_effect=AssertionError('未预期的 HTTP 请求')))
        self.client = cloud.Client('https://workshop.invalid', self.root/'模拟登录', previews=page.PREVIEWS)

    def reply(self, *responses):
        self.http.reset_mock()
        self.http.side_effect = responses

    def recording(self):
        import numpy as np
        from src.daily_flow.modules import gather_track, street_ground
        image = np.random.default_rng(51).integers(0, 150, street_ground.INSIDE.shape, dtype=np.uint8)
        anchor = gather_track._pack((image, street_ground.INSIDE))
        data = shared()
        events = [dict(type='press', action=name, route_index=i, position=[0, 2*i],
                       duration_ms=ms, time_ms=500*i, physical_key='private-key')
                  for i, name, ms in [(0, 'move_forward', 1000), (1, 'jump', 80), (2, 'sprint', 300)]]
        return dict(version=2, complete=True, points=data['points'], origin=anchor, events=events,
                    checks=[dict(index=1, pose=[0, 2, 0], anchor=anchor)], window_resolution=[1920, 1080],
                    trajectory=[dict(x=0, y=0, source='private-trajectory')], duration_ms=1500,
                    line_number=7, destination=data['destination'], material=data['material'],
                    atlas_heading=270, start_world_xyz=[10000, 20000, None], end_world_xyz=[9600, 20000, None])

    def test_share_uses_only_portable_fields_and_preserves_local_recording(self):
        local = self.recording()
        original = routes.encode(local)
        payload = routes.share_package(local)
        self.assertEqual(json.loads(payload), dict(kind='gather_route', schema=2, data=shared()))
        self.assertNotIn(b'private-', payload)
        self.assertNotIn(local['origin']['data'].encode(), payload)
        self.assertEqual(routes.encode(local), original)
        self.path.write_bytes(payload)
        self.assertEqual(routes.read(self.path), shared())
        self.path.write_bytes(original)
        self.assertEqual(routes.read(self.path)['events'], local['events'])
        with self.assertRaises(ValueError):
            routes.share_package(dict(local, start_world_xyz=None))
        self.http.assert_not_called()

    def test_import_rejects_damaged_or_disguised_shared_documents(self):
        raw = package(shared())
        for invalid in [raw[:-1], b'\xff', raw.replace(b'"schema":2', b'"schema":2,"schema":2'),
                        package(shared(), script='no'), package(shared(), kind='plugin'),
                        package(shared(), schema=1), package(shared(), schema=True),
                        routes.encode(shared()), package(shared(atlas_heading=float('nan'))),
                        raw.replace(b'"atlas_heading":-90', b'"atlas_heading":1e999')]:
            with self.subTest(prefix=invalid[:64]), self.assertRaises(ValueError):
                self.path.write_bytes(invalid)
                routes.read(self.path)
        self.assertEqual(list(routes.library()), [])

    def test_empty_selection_skips_the_route_library(self):
        with patch.object(routes, 'library') as scan:
            for keys in (None, [], [None, 42]):
                self.assertEqual(routes.chosen('材料甲', keys), [])
            scan.assert_not_called()

    def test_catalog_start_and_icon_must_match_before_save(self):
        for data in [shared(material='未知'), shared(destination='未知'), shared(destination='其他入口'),
                     shared(start_world_xy=[10601, 20000])]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                routes.save_shared(data)
        self.template.return_value = False
        with self.assertRaisesRegex(ValueError, '图标'):
            routes.save_shared(shared())
        self.assertFalse(gather_route.ROOT.exists())

    def test_selections_are_per_material_and_corruption_does_not_overwrite(self):
        a, b = shared(), shared(material='材料乙')
        ka, kb = map(routes.identity, (a, b))
        for item in (a, b, a):
            routes.save_shared(item)
        self.assertEqual(len(list(routes.library())), 2)
        self.assertEqual(routes.choices(), {})
        routes.select('材料甲', ka)
        self.assertEqual(routes.selected('材料甲'), a)
        self.assertIsNone(routes.selected('材料乙'))
        self.assertEqual(routes.chosen('材料乙', [ka, kb, kb]), [b])
        self.assertEqual(routes.replace_selection('材料乙', [], [ka, kb]), [ka])
        raw = routes.share_package(a)
        file = gather_route.ROOT/'工坊'/(sha256(raw).hexdigest()+'.json')
        corrupt = raw[:-1]+b'?'
        file.write_bytes(corrupt)
        with self.assertRaises(ValueError):
            routes.save_shared(a)
        self.assertEqual(file.read_bytes(), corrupt)
        with self.assertRaises(ValueError):
            routes.selected('材料甲')
        self.assertEqual(routes.chosen('材料乙', [kb]), [b])
        self.assertEqual(routes.choices(), {'材料甲': ka})

    def test_two_mib_only_for_schema_two_routes(self):
        for kind, version, limit in [('gather_route', 2, 2*1024*1024),
                                     ('gather_route', 1, 256*1024), ('axis', 2, 256*1024)]:
            with self.subTest(kind=kind, version=version):
                self.client.previews[(kind, version)] = routes.preview
                blob = package(shared(), kind=kind, schema=version).ljust(limit)
                item = cloud.parse(metadata(blob, kind=kind, schema=version))
                oversized = cloud.parse(metadata(blob+b' ', kind=kind, schema=version))
                self.reply(response(blob))
                self.assertEqual(self.client.data(item), shared())
                with self.assertRaises(ValueError):
                    self.client.data(oversized)
                self.assertEqual(self.http.call_count, 1)
                if (kind, version) == ('gather_route', 2):
                    self.path.write_bytes(blob)
                    self.assertEqual(routes.read(self.path), shared())
                    self.path.write_bytes(blob+b' ')
                    with self.assertRaises(ValueError):
                        routes.read(self.path)
                    self.client.token = 'offline-test'
                    with self.assertRaises(ValueError):
                        self.client.request('publish', {}, route_file=blob+b' ')
                    self.assertEqual(self.http.call_count, 1)

    def test_listing_code_preview_and_download_share_the_same_payload(self):
        blob = package(shared()).ljust(300000)
        row = metadata(blob)
        skipped = [dict(row, bytes=2*1024*1024+1), dict(row, status='pending'),
                   dict(row, minimum='999.0.0'), dict(row, kind='axis')]
        self.reply(response({'items': [row, *skipped]}), response({'versions': [row]}),
                   response(blob), response({'versions': [dict(row, likes=3)]}), response(blob))
        self.client.token = 'offline-test'
        item, = routes.online(self.client)
        self.assertEqual(routes.online(self.client, '18'), [item])
        self.assertEqual(self.client.preview(item), routes.preview_shared(shared()))
        self.assertEqual(routes.download(self.client, item), shared())
        self.assertFalse(gather_route.ROOT.exists())
        for call in self.http.call_args_list:
            self.assertEqual(call.kwargs['headers']['X-Workshop-Types'], '1')
            if '/download/' in call.args[1]:
                self.assertNotIn('Authorization', call.kwargs['headers'])

    def test_changed_revision_digest_or_share_code_rejected_before_downloading(self):
        blob = package(shared())
        row = metadata(blob)
        item = cloud.parse(row)
        for change in [dict(id=19), dict(revision=23), dict(version='2.0.0'),
                       dict(hash='0'*64), dict(schema=1), dict(status='withdrawn')]:
            with self.subTest(change=change):
                self.reply(response(blob), response({'versions': [dict(row, **change)]}))
                self.client.preview(item)
                with self.assertRaises(ValueError):
                    routes.download(self.client, item)
                self.assertEqual(self.http.call_count, 2)
                self.assertTrue(self.http.call_args.args[1].endswith('/works/18'))

    def test_preview_and_save_reject_corrupt_legacy_or_extra_fields(self):
        original = package(shared())
        wrong_payload = package(shared(line_number=8))
        self.assertEqual(len(wrong_payload), len(original))
        for raw in [wrong_payload, original[:-1]+b'!', package(shared(), schema=1),
                    package(shared(origin={'data': 'private'})), package(self.recording())]:
            row = metadata(original if raw == wrong_payload else raw)
            item = cloud.parse(row)
            self.reply(response(raw), response({'versions': [row]}), response(raw))
            with self.assertRaises(ValueError):
                self.client.preview(item)
            with self.assertRaises(ValueError):
                routes.download(self.client, item)
        self.assertFalse(gather_route.ROOT.exists())

    def test_login_description_and_quota_required_before_post(self):
        with self.assertRaises(ValueError):
            routes.publish(self.client, shared(), '测试路线')
        blob = package(shared())
        with self.assertRaises(ValueError):
            self.client.request('publish', {}, route_file=blob)
        self.client.token = 'offline-test'
        for endpoint, public in [('publish', True), ('publish/quota', False)]:
            with self.assertRaises(ValueError):
                self.client.request(endpoint, {}, route_file=blob, public=public)
        for text in ('  ', '长'*1601):
            with self.assertRaises(ValueError):
                routes.publish(self.client, shared(), text)
        self.http.assert_not_called()
        for quota in [[], {}, dict(routeLimit=1, remaining=1), dict(routeLimit=cloud.ROUTE_LIMIT),
                      *(dict(routeLimit=cloud.ROUTE_LIMIT, remaining=n) for n in (0, -1, True, '1'))]:
            with self.subTest(quota=quota):
                self.reply(response(quota))
                with self.assertRaises(ValueError):
                    routes.publish(self.client, shared(), '测试路线')
                self.assertEqual(self.http.call_count, 1)
                self.assertEqual(self.http.call_args.args[0], 'GET')

    def test_submit_once_with_only_shared_json(self):
        self.client.token = 'offline-test'
        self.reply(response(dict(routeLimit=cloud.ROUTE_LIMIT, remaining=1)), response({'code': 'SP-18'}, 201))
        self.assertEqual(routes.publish(self.client, self.recording(), '  合成测试  '), 'SP-18')
        quota, post = self.http.call_args_list
        self.assertTrue(quota.args[1].endswith('/publish/quota'))
        self.assertEqual(post.args, ('POST', 'https://workshop.invalid/api/v1/publish'))
        self.assertFalse(post.kwargs['allow_redirects'])
        self.assertEqual(post.kwargs['headers']['Authorization'], 'Bearer offline-test')
        self.assertEqual(post.kwargs['data']['description'], '合成测试')
        self.assertNotIn('private-', str(post.kwargs['data']))
        self.assertEqual(post.kwargs['files'], {'file': ('route.json', routes.share_package(shared()),
                                                         'application/json')})
        self.assertEqual(routes.choices(), {})

    def test_failed_or_uncertain_submission_must_not_retry(self):
        self.client.token = 'offline-test'
        replies = [(status, {'code': 'SP-18'}) for status in (200, 400, 401, 403, 409, 413, 429, 500)]
        replies += [(201, value) for value in [[], {}, {'code': 'SP-0'}, {'code': '18'}, {'code': 'SP-18\n'},
                                              b'{"code":"SP-18","code":"SP-19"}']]
        for status, body in replies:
            with self.subTest(status=status, body=body):
                self.reply(response(dict(routeLimit=cloud.ROUTE_LIMIT, remaining=1)), response(body, status))
                with self.assertRaises(ValueError):
                    routes.publish(self.client, shared(), '合成测试')
                self.assertEqual([call.args[0] for call in self.http.call_args_list], ['GET', 'POST'])
