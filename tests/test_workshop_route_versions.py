"""模拟工坊目录与本机临时路线，不访问真实服务、会话和游戏。"""
from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import os
import time

from src import workshop_cloud as cloud, workshop_routes as routes
from src import workshop_route_versions as versions
from src.daily_flow.modules import atlas_points, gather_route
from tests.test_workshop_community_routes import metadata, package, shared


@skipUnless(find_spec('cv2') and find_spec('numpy'), '需要本地视觉库')
class RouteVersions(TestCase):
    def setUp(self):
        from src.daily_flow.modules import atlas_icons
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(gather_route, 'ROOT', self.root))
        ports = {shared()['destination']: dict(x=10000, y=20000)}
        self.enterContext(patch.object(atlas_points, 'selectable', return_value=ports))
        self.enterContext(patch.object(atlas_icons, 'has_template', return_value=True))
        self.enterContext(patch.object(routes, 'catalog', return_value=({'材料甲'}, set(ports))))
        self.client = self.service('https://one.invalid')
        self.blobs, self.rows, self.posts, self.downloads = {}, [], [], []
        self.old = self.publish(1, '1.0.0', shared())
        self.new = self.publish(2, '1.0.1', shared(line_number=8))

    def service(self, origin):
        client = cloud.Client(origin, self.root / 'session', previews={cloud.ROUTE_TYPE: routes.preview_shared})
        client.request = self.request
        return client

    def publish(self, revision, version, data, number=18):
        raw = self.blobs[revision] = package(data) + b'  '
        row = metadata(raw, id=number, revision=revision, title='路线', slug=f'route-{number:016x}',
                       version=version, mine=1, description='原说明')
        self.rows.append(row)
        return cloud.parse(row)

    def request(self, endpoint, data=None, **kwargs):
        if endpoint.startswith('works/'):
            number = int(endpoint.split('/')[1])
            return dict(versions=[x for x in self.rows if x['id'] == number], user={'login': 'Helper'})
        if endpoint.startswith('download/'):
            self.assertTrue(kwargs['public'])
            revision = int(endpoint.split('/')[1])
            self.downloads.append(revision)
            return self.blobs[revision]
        if endpoint == 'publish/quota':
            return dict(remaining=2, routeLimit=cloud.ROUTE_LIMIT)
        if endpoint == 'publish':
            self.posts.append((data, kwargs['route_file']))
            return dict(code='SP-18')
        raise AssertionError(endpoint)

    def test_install_update_rollback_and_reuse_after_public_check(self):
        self.assertEqual(versions.public(self.client, 'sp-18'), (self.new, self.old))
        self.assertEqual(versions.install(self.client, self.old), shared())
        first, = versions.records(self.client)
        self.assertEqual(first.key, routes.identity(shared()))
        self.assertEqual(first.digest, self.old.sha256)
        self.assertNotEqual(first.digest, first.local_digest)
        routes.select('材料甲', first.key)
        self.assertEqual(versions.install(self.client, self.new), shared(line_number=8))
        self.assertEqual(routes.selected('材料甲'), shared())
        self.assertEqual(versions.install(self.client, self.old), shared())
        self.assertEqual(self.downloads, [1, 2])
        self.assertEqual(len(list(routes.library())), 2)
        self.rows[0]['status'] = 'withdrawn'
        with self.assertRaisesRegex(ValueError, '下架'):
            versions.install(self.client, self.old)
        self.assertEqual(versions.local(self.client, first), shared())
        self.assertEqual(self.downloads, [1, 2])

    def test_stale_revision_minimum_digest_and_unsupported_kind_do_not_download(self):
        for change in (dict(revision=20), dict(hash='a'*64), dict(minimum='999.0.0'),
                       dict(kind='axis'), dict(schema=1), dict(status='pending')):
            with self.subTest(change=change), patch.dict(self.rows[0], change), self.assertRaises(ValueError):
                versions.install(self.client, self.old)
        self.assertEqual(self.downloads, [])
        self.assertEqual(versions.records(self.client), ())
        self.blobs[1] = self.blobs[2]
        with self.assertRaises(ValueError):
            versions.install(self.client, self.old)
        self.assertFalse(list(routes.library()))

    def test_uninstall_checks_busy_selection_and_backs_up_only_own_copy(self):
        versions.install(self.client, self.old)
        row, = versions.records(self.client)
        with self.assertRaises(RuntimeError):
            versions.uninstall(self.client, row, guard=Mock(side_effect=RuntimeError('运行中')))
        with self.assertRaisesRegex(ValueError, '勾选'):
            versions.uninstall(self.client, row, guard=lambda: [row.key])
        routes.select('材料甲', row.key)
        with self.assertRaisesRegex(ValueError, '启用'):
            versions.uninstall(self.client, row, guard=set)
        routes.select('材料甲', None)
        backup = versions.uninstall(self.client, row, guard=set)
        self.assertEqual(backup.parent, self.root / '工坊备份')
        self.assertEqual(routes.read(backup), shared())
        self.assertFalse(list(routes.library()))
        self.assertEqual(versions.records(self.client), ())

    def test_same_content_across_works_and_services_and_manual_import(self):
        other = self.publish(3, '1.0.0', shared(), number=19)
        for work in (self.old, other):
            versions.install(self.client, work)
        second = self.service('https://two.invalid')
        versions.install(second, self.old)
        third, = versions.records(second)
        with self.assertRaises(ValueError):
            versions.uninstall(self.client, third, guard=set)
        for row in versions.records(self.client):
            self.assertIsNone(versions.uninstall(self.client, row, guard=set))
        self.assertEqual(versions.local(second, third), shared())
        self.assertIsNotNone(versions.uninstall(second, third, guard=set))
        routes.save_shared(shared())
        versions.install(self.client, self.old)
        existing, = versions.records(self.client)
        self.assertFalse(existing.owned)
        self.assertIsNone(versions.uninstall(self.client, existing, guard=set))
        self.assertEqual(len(list(routes.library())), 1)

    def test_modified_or_corrupt_files_never_overwritten_or_renamed(self):
        versions.install(self.client, self.old)
        row, = versions.records(self.client)
        path = self.root / '工坊' / (row.local_digest + '.json')
        path.write_bytes(b'edited')
        with self.assertRaises(ValueError):
            versions.install(self.client, self.old)
        with self.assertRaises(ValueError):
            versions.uninstall(self.client, row, guard=set)
        self.assertEqual(path.read_bytes(), b'edited')
        index = self.root / '工坊版本.json'
        index.write_bytes(b'bad')
        with self.assertRaises(ValueError):
            versions.install(self.client, self.new)
        self.assertEqual(index.read_bytes(), b'bad')
        self.assertEqual(self.downloads, [1])

    def test_inconsistent_work_id_refused_and_guarded_before_save(self):
        versions.install(self.client, self.old)
        changed = replace(self.new, id='other-route')
        with self.assertRaises(ValueError):
            versions.remember(self.client, changed, shared(line_number=8))
        with self.assertRaises(ValueError):
            versions.remember(self.client, self.old, shared(line_number=9))
        self.assertEqual(len(list(routes.library())), 1)

    def test_uninstall_after_map_removed_still_preserves_original_bytes(self):
        versions.install(self.client, self.old)
        row, = versions.records(self.client)
        with patch.object(routes, 'check_shared', side_effect=routes.RouteUnavailable('缺地图')):
            with self.assertRaises(routes.RouteUnavailable):
                versions.local(self.client, row)
            backup = versions.uninstall(self.client, row, guard=set)
        self.assertEqual(backup.read_bytes(), routes.share_package(shared()))

    def test_general_route_uses_a_title_and_never_needs_a_material_catalog(self):
        self.client.token = 'local-only'
        route = shared(material=routes.shared.GENERIC)
        with patch.object(routes, 'catalog', side_effect=AssertionError('通用路线无需采集点目录')):
            self.assertEqual(routes.publish(self.client, route, '从桥到公园', name='沿河散步'), 'SP-18')
            fields, raw = self.posts[0]
            self.assertEqual((fields['title'], fields['category']), ('沿河散步', '跑图路线'))
            self.assertEqual(raw, routes.share_package(route))
            with self.assertRaises(routes.RouteUnavailable):
                routes.check_shared(shared(material=routes.shared.GENERIC, destination='失效图钉'))
            with self.assertRaises(routes.RouteUnavailable):
                routes.publish(self.client, route, '标题无效', name='<b>路线</b>')
        self.assertEqual(len(self.posts), 1)

    def test_selected_versions_are_local_to_the_workshop(self):
        versions.install(self.client, self.old)
        key = routes.identity(shared())
        with patch.object(cloud, 'workshop_origin', return_value=self.client.origin):
            self.assertIn('SP-18', versions.titles()[key])
        with patch.object(cloud, 'workshop_origin', return_value='https://two.invalid'):
            self.assertEqual(versions.titles(), {})

    def test_submit_retains_code_and_bumps_past_rejected_version(self):
        self.client.token = 'local-only'
        self.rows[1]['status'] = 'rejected'
        self.assertEqual(routes.publish(self.client, shared(), '路线说明', code='SP-18', notes='修正起点'), 'SP-18')
        (fields, raw), = self.posts
        self.assertEqual(fields['slug'], self.old.id)
        self.assertEqual(fields['expected'], self.old.id)
        self.assertEqual(fields['version'], '1.0.2')
        self.assertEqual(fields['notes'], '修正起点')
        self.assertEqual(raw, routes.share_package(shared()))
        self.assertEqual(routes.next_version('1.0.999999'), '1.1.0')

    def test_no_post_for_pending_foreign_wrong_type_or_old_version(self):
        self.client.token = 'local-only'
        for change in (dict(status='pending'), dict(mine=0), dict(author='SomeoneElse'), dict(kind='axis')):
            with self.subTest(change=change), patch.dict(self.rows[0], change), self.assertRaises(ValueError):
                routes.publish(self.client, shared(), '说明', code='SP-18')
        for options in (dict(version='1.0.0'), dict(version='1.0.1'), dict(version='v1.1'),
                        dict(notes='a'*501)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                routes.publish(self.client, shared(), '说明', code='18', **options)
        self.assertFalse(self.posts)

    @skipUnless(find_spec('ok') and find_spec('PySide6'), '需要桌面框架')
    def test_uninstall_observes_route_task_and_gather_task(self):
        from ok import og
        from src.workshop_route_manage import selected_keys

        gather = NS(config={'JSON路线': ['a']}, enabled=False, running=False)
        run = NS(config={}, enabled=False, running=False, selected_route_keys=Mock(return_value=['b']))
        tasks = {'GatherTask': gather, 'WorkshopRouteTask': run}
        executor = NS(get_task_by_class_name=tasks.get, onetime_tasks=[gather, run])
        with patch.object(og, 'executor', executor, create=True), \
                patch('ok.ui.qt.tasks.tasks_page.start_pending', return_value=False):
            self.assertEqual(selected_keys(run), {'a', 'b'})
            run.selected_route_keys.assert_called_once_with()
            for active in (run, gather):
                with patch.object(active, 'running', True), self.assertRaises(ValueError):
                    selected_keys()
            with patch.object(run, 'enabled', True), self.assertRaises(ValueError):
                selected_keys()

    @skipUnless(find_spec('ok') and find_spec('PySide6'), '需要桌面框架')
    def test_offscreen_history_install_and_submit_update(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QPushButton
        from src.workshop_route_manage import manage_dialog
        from src.workshop_route_submit import submit_dialog
        app = QApplication.instance() or QApplication([])

        def wait(condition):
            end = time.monotonic() + 4
            while time.monotonic() < end:
                app.processEvents()
                if condition():
                    return
                time.sleep(.01)
            self.fail('等待工坊对话框超时')

        def click(page, label):
            def find():
                return next((b for b in page.findChildren(QPushButton)
                             if b.text() == label and b.isEnabled()), None)
            wait(find)
            find().click()

        def browse(page):
            page.show()
            page.findChild(QLineEdit).setText('SP-18')
            click(page, '检查版本')
            click(page, '预览版本')
            click(page, '另存此版本')
            wait(lambda: not page.isVisible())

        with patch.object(QDialog, 'exec', browse):
            self.assertEqual(manage_dialog(None, self.client), routes.identity(shared(line_number=8)))
        self.assertEqual(routes.choices(), {})
        row, = versions.records(self.client)
        self.assertEqual(row.version, '1.0.1')

        def submit(page):
            page.show()
            page.original.setText('SP-18')
            click(page, '查找原作')
            wait(lambda: page.version.text() == '1.0.2')
            self.assertEqual(page.notes.toPlainText(), '原说明')
            page.changes.setPlainText('更新说明测试')
            click(page, '提交审核')
            wait(lambda: not page.isVisible())

        self.client.token = 'mock'
        data = shared(line_number=9)
        with patch.object(QDialog, 'exec', submit):
            self.assertEqual(submit_dialog(None, self.client, data, len(routes.share_package(data))), 'SP-18')
        self.assertEqual(self.posts[0][0]['notes'], '更新说明测试')
