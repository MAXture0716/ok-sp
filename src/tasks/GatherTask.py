"""自动采集的前台入口。"""
from collections import Counter
from pathlib import Path

from src import task_settings
from src.daily_flow import minimap_lock, stop_outcome
from src.daily_flow.modules import combat, gather, gather_routes, street_hunt
from src.daily_flow.player_input import PlayerInput
from src.tasks import route_actions as page
from src.tasks.CombatTask import TIMEOUT, CombatTask

from contextlib import ExitStack, contextmanager
from math import dist
from time import monotonic, sleep

from ok.ui.qt.kit import icon

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.modules import gather_route as routes
from src.daily_flow.player_input import f10_down, stopped_by_f10


MODE, MATERIAL = '操作方式', '采集材料'
AUTO, GUIDE = '按材料自动采集', '录制社区路线'
MAP_VIEW, MAP_SETUP = '采集地图', '地图资料'
RECORD_TIP = '默认录制通用路线，无需选材料。点运行后手动传送，落地站定，等提示录制中再走。走完站定，按住 F7 约半秒保存 JSON，F10 停止。'
JSON_MODE = '用JSON采集'
LIMIT, RADIUS = '最多访问点数', '靠近半径（米）'
REACH, AVOID = '距传送点上限（米）', '已录区域避让（米）'
PATROL = '巡逻点路线'
PRESET, LINES, LINE_DIGEST = '地图规划路线', '勾选地图路线', '本机地图路线摘要'
OPTIONS = [AUTO, JSON_MODE, GUIDE, PATROL, PRESET]
MANUAL = '我来传送'
RECORD_CATEGORY = '录制分类'
SHORT = '短程试录'
LIBRARY = '材料路线'
PATROL_FILES = '巡逻点文件'
JSON_ROUTES = 'JSON路线'
JSON_PICK = '选择JSON路线'
FIELDS = {AUTO:[MAP_SETUP,MATERIAL,MAP_VIEW,LIBRARY,minimap_lock.ALLOW],
          JSON_MODE:[MAP_SETUP,MATERIAL,MAP_VIEW,JSON_PICK,LIBRARY,minimap_lock.ALLOW],
          GUIDE:[MAP_SETUP,RECORD_CATEGORY,SHORT,MAP_VIEW,LIBRARY,minimap_lock.ALLOW],
          PRESET:[MAP_SETUP,LINES,minimap_lock.ALLOW],
          PATROL:[gather.START,gather.RECORD,gather.ROADS,gather.ROUNDS,PATROL_FILES,minimap_lock.ALLOW]}


def open_routes(action, task=None):
    from PySide6.QtWidgets import QApplication
    from src.workshop_route_dialog import route_dialog
    dialog = route_dialog(QApplication.activeWindow(), action, task=task)
    dialog.exec()
    dialog.deleteLater()


def f7():
    import win32api
    return bool(win32api.GetAsyncKeyState(0x76) & 0x8000)


HELP = ('先在战斗设置里开启简化模式，从大世界或主菜单开始。'
        '选起点，打开「录一条新路线」，等小窗提示再自己走，翻越时按空格，走完按 F10 保存。'
        '旧路线仍能用。要记住空格位置和录制用时，请重新录制。'
        '关掉录制，勾选路线后再运行。走过材料就会捡起，不按 F、不开箱，不主动找怪。遇袭会自动应战。'
        '自动走路时按 F10 或持续操作键鼠会停下。只能在前台运行。')


@contextmanager
def route_input(task, *, patrol=False):
    """在采集和跑图期间暂停地图辅助，所有前台路径共用租约和退出清理。"""
    from src.tasks.AssistTask import TravelAssist
    with ExitStack() as pauses:
        for assist in getattr(task.executor, 'trigger_tasks', ()) or ():
            if isinstance(assist, TravelAssist):
                pauses.enter_context(assist.suspend_for_gather())
        if patrol:
            yield None, None  # 巡逻仍由原 CombatTask 管理租约。
            return
        lease = pauses.enter_context(acquire_window_lease())
        native = task.executor.interaction.foreground_input()
        try:
            if getattr(native, 'is_child_session', False) or getattr(native, 'is_background', False):
                raise RuntimeError('自动采集只支持前台游戏')
            yield native, lease
        except (RuntimeError, ValueError, OSError) as exc:
            task.note(str(exc))
            raise
        finally:
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)


def route_guard(task, native, lease):
    lease.assert_valid()
    check_key_runtime(task)
    if f10_down() or stopped_by_f10(task):
        raise RuntimeError('F10 已停止自动采集')
    native.check()


def replay_routes(task, native, lease, session, selected_routes, wait_for_start):
    """仅回放已选路线。每条都重新传送并核对起点、朝向与社区路线终点。"""
    from src import harvest_overlay, workshop_routes
    from src.daily_flow.modules import gather_track, material_walk as gather_walk, fight_icon, atlas_points

    gate = FrameGate()

    def guard():
        route_guard(task, native, lease)

    total = len(selected_routes)
    for number, route in enumerate(selected_routes, 1):
        name = workshop_routes.title(route)
        task.info_set('采集路线', name)
        if total > 1:
            task.info_set('采集进度', f'JSON 路线 {number}/{total}')
        destination = route['destination']
        entry = atlas_points.selectable().get(destination)
        if not entry:
            raise RuntimeError('路线起点不可用，未传送')
        community = 'map_version' in route
        if community:
            from src.daily_flow.modules.gather_community_replay import CommunityReplay
            tracker = CommunityReplay(session, route, entry)
            route = tracker.route
        else:
            tracker = gather_track.Tracker(route['origin'])
        actions = None
        if community or route['version'] == 2:
            from src.daily_flow.modules.gather_motion import Actions
            actions = Actions(route)
        task.info_set('目标传送点', destination)
        session.check()
        session.open_map()
        session.atlas.travel(entry)
        if community:
            tracker.start()
        note = f'正在核对起点地形和朝向，请保持站立'
        if total > 1:
            note += f'（{number}/{total}）'
        task.note(note)

        def sample(tracker=tracker, community=community, *, landing=False):
            guard()
            if community:
                return tracker.read(landing=landing)
            frame = task.executor.next_frame(time_out=.22)
            guard()
            if frame is None:
                return None
            frame = gate.accept(frame, task.executor, client_size=native.size)
            if not task.in_world(frame, 'detective') or fight_icon.visible(frame):
                return None
            return tracker.sample(frame)

        wait_for_start(lambda sample=sample: sample(landing=True))
        follow = routes.Follow(tracker, route)
        if actions is not None:
            source = '社区路线' if community else 'V2'
            task.note(f'{source} 回放 · {len(actions.queue)} 个空格或 Shift 触发点')
        overlay = None
        show_map = (actions is not None and route.get('start_world_xyz')
                    and type(route.get('atlas_heading')) in (float, int))

        try:
            if show_map:
                from src.daily_flow.modules.gather_motion import ReplayMap
                display = harvest_overlay.show(native.target, session.ground)
                overlay = ReplayMap(session, route, route['line_number'], display)

            def read_route(follow=follow, sample=sample, overlay=overlay, actions=actions):
                pose = follow.update(sample())
                if overlay:
                    overlay.update(pose, follow.index, actions)
                return pose

            gather_walk.walk(task, route['points'], read_route, task.note, native, lease, actions)
            if community:
                tracker.confirm_end(sleep, guard)
        finally:
            if show_map:
                harvest_overlay.hide()
        task.note(f'{name} 已走完，共 {len(route["points"])} 点。未核验拾取数量')


class GatherTask(page.RouteActions, CombatTask):
    def record_starts(self):
        counts, starts = Counter(), {}
        for key, spot in gather_routes.SPOT.items():
            counts[spot.area] += 1
            starts[page.identity(key)] = f'{spot.area} {counts[spot.area]}'
        return starts

    def record_one(self, start, parent=None):
        spot = next((k for k in gather_routes.SPOT if page.identity(k) == start), None)
        if not spot:
            raise ValueError('请先选择采集起点')
        self._launch(page.Request(record=True, start=spot), parent)

    def _selection(self, workshop):
        patrol = list(self.config.get(gather.ROADS) or ())
        order = workshop.selected_route_keys() if workshop else []
        return patrol, list(dict.fromkeys([*order, *self.config.get(JSON_ROUTES, [])]))

    def route_rows(self, workshop=None):
        files = gather_routes.Routes(self.route_file)
        rows = []
        for name, data in files.all.items():
            area = gather_routes.SPOT[data['巡逻点']].area
            source = page.OWN if name in files.saved else page.BUILTIN
            rows.append(page.Row(page.identity([name, data]), '', area, source, data, patrol=name))
        rows.extend(page.json_rows())
        counts = Counter()
        chosen, order = self._selection(workshop)
        ranks = {}
        for row in rows:
            counts[row.area] += 1
            row.name = f'{row.area} {counts[row.area]}'
            if row.patrol in chosen:
                ranks[row.key] = chosen.index(row.patrol)
            elif not row.patrol:
                positions = [order.index(k) for k in row.aliases if k in order]
                if positions:
                    ranks[row.key] = len(chosen)+min(positions)
            row.checked = row.key in ranks
        rows.sort(key=lambda r: ranks.get(r.key, len(chosen)+len(order)))
        return self._labels(rows)

    def run_checked(self, workshop=None, parent=None, *, order=None):
        rows = self.route_rows(workshop)
        patrol, json_keys = self._selection(workshop)
        if (set(patrol) - {r.patrol for r in rows if r.patrol}
                or set(json_keys) - {k for r in rows for k in r.aliases}):
            raise ValueError('勾选的路线已变化或不可用，请刷新后重新选择')
        keys = tuple(r.key for r in rows if r.checked)
        if order is not None:
            order = tuple(order)
            if len(order) != len(keys) or set(order) != set(keys):
                raise ValueError('顺序必须包含全部勾选的路线，且每条只出现一次')
            keys = order
        if not keys:
            raise ValueError('请先勾选采集路线')
        rounds = self.config.get(gather.ROUNDS, 1)
        if type(rounds) is not int or rounds < 1:
            raise ValueError('采集轮数要填正整数')
        self._launch(page.Request(keys, rounds), parent)

    def _remove(self, row):
        if row.patrol:
            files = gather_routes.Routes(self.route_file)
            if files.saved.get(row.patrol) != row.data:
                raise ValueError('路线已变化，请刷新')
            del files.saved[row.patrol]
            files.last.pop(row.patrol, None)
            files.save()
            self.config[gather.ROADS] = [k for k in self.config[gather.ROADS] if k != row.patrol]
            self.show_routes()
        else:
            gone = page.remove_local_json(row.aliases[0], row.aliases)
            self.config[JSON_ROUTES] = [k for k in self.config[JSON_ROUTES] if k not in gone]
            for task in getattr(self.executor, 'onetime_tasks', None) or ():
                if type(task).__name__ == 'WorkshopRouteTask':
                    task.forget(gone)

    def _batch(self, native, lease, journal, files):
        from src.daily_flow.modules import harvest_run, harvest_materials
        rows = page.resolve(self.route_rows(), self._request.keys)
        session = None
        if any(not row.patrol for row in rows):
            harvest_materials.require_catalog(map_only=True)
            session = harvest_run.Run(self, native, lease)
        count = 0
        for _ in range(self._request.rounds):
            for row in rows:
                self.note(row.name)
                if row.patrol:
                    result = self._patrol(native, lease, journal, files, row)
                    if result.startswith('采集有路段未走完'):
                        return result
                else:
                    route_guard(self, native, lease)
                    session.prepare_minimap()
                    replay_routes(self, native, lease, session, [row.data], self._start)
                count += 1
        return f'走完 {count} 条路线，未核验全部拾取数量'


    evidence = ((gather.PROGRESS, '最后进度'), *CombatTask.evidence)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.default_config.pop(combat.SINGLE)
        fighting = list(self.default_config)
        self.name = '自动采集（实验）'
        self.icon = icon('scan')
        self.description = '社区路线按住 F7 保存，巡逻点录制按 F10 保存'
        self.instructions = ('保持游戏前台。运行期间自动暂停「地图快速传送」，结束后恢复。\n'
                             '先在「地图资料」导入本机资料，重启助手。录制或下载的社区路线可在「跑图」中选择并手动运行。\n'
                             '「按材料自动采集」优先走已启用的材料路线。\n'
                             '「用JSON采集」按所选材料勾选本地/社区路线，逐条回放，未勾选不会自动找近点。\n'
                             '「地图规划路线」读取有权使用的本机规划线；须导入地图资料及路线文件后重启，未随包附路线。\n'
                             '录制社区路线 · '+RECORD_TIP+
                             '\n短程试录 · 在录制分类里选择材料。先传送到室外图钉并站定，再开启试录并运行。助手走向附近一个材料点，确认抵达后保存。')
        self.local_help = (self.instructions+'\n用 JSON 采集在任务设置里点「选择JSON路线」勾选对应材料。'
                           '\n巡逻点路线使用独立路线库，录制按 F10 保存。'
                           '\n录完后从「路线库与分享」选择路线，预览并提交审核。本机地图和小地图画面不上传。')
        self.instructions = self.local_help
        from src.daily_flow.modules import harvest_materials
        try:
            names = list(harvest_materials.require_catalog())
        except ValueError as exc:
            names = []
            try:
                harvest_materials.require_catalog(map_only=True)
            except ValueError:
                warning = str(exc)
            else:
                warning = '本机材料目录不可用，仍可录制通用路线和使用巡逻点路线。'
            self.local_help += '\n' + warning
            self.instructions = self.local_help
            self.log_warning(warning)
        from src.daily_flow.modules import harvest_lines
        self._line_digest = None
        lines = []
        try:
            data = harvest_lines.catalog()
            self._line_digest = data.digest
            lines = data.options()
        except ValueError:
            pass  # 未配置本机规划线时，不影响社区、巡逻及按材料入口。
        self.default_config.update({LINES:[], LINE_DIGEST:self._line_digest or ''})
        self.config_type[LINE_DIGEST] = {'hidden':True}
        self.config_type[LINES] = {'type':'multi_selection','options':lines}
        self.default_config.update({MODE:AUTO, MATERIAL:'请选择材料', RECORD_CATEGORY:routes.GENERIC,
                                    MANUAL:True, SHORT:False})
        self.config_type.update({
            MANUAL: {'hidden': True},
            MAP_SETUP: {'type':'button','buttons':[
                {'text':'检查与导入','callback':lambda *_:self.setup_map()}]},
            MAP_VIEW: {'type':'button','buttons':[
                {'text':'打开独立地图','callback':lambda *_:self.material_map()}]},
            JSON_PICK: {'type':'button','buttons':[
                {'text':'勾选路线','callback':lambda *_:self.choose_json_routes()}]},
            JSON_ROUTES: {'hidden': True},
            PATROL_FILES: {'type':'button','buttons':[
                {'text':'导入 JSON','callback':lambda *_:self.patrol_file(False)},
                {'text':'导出勾选','callback':lambda *_:self.patrol_file(True)}]},
            LIBRARY: {'type':'button','buttons':[
                {'text':'工坊下载','callback':lambda *_:open_routes('cloud', self)},
                {'text':'导入 JSON','callback':lambda *_:open_routes('import', self)},
                {'text':'路线库与分享','callback':lambda *_:open_routes('local', self)}]},
            MODE: {'type':'drop_down', 'options':OPTIONS, 'sub_configs':FIELDS},
            MATERIAL: {'type':'drop_down', 'options':['请选择材料', *names]},
            RECORD_CATEGORY: {'type':'drop_down', 'options':[routes.GENERIC, *names]},
        })
        # 兼容已有的地图寻路参数，不再要求玩家逐项配置。
        for key,value in ((LIMIT,3),(RADIUS,2),(REACH,50),(AVOID,12)):
            self.default_config[key] = value
            self.config_type[key] = {'hidden':True}
        self.config_type[AVOID] = {'min':0,'max':30,'hidden':True}
        self.config_description.update({MODE:self.description, MAP_VIEW:'地图可以独立置顶，录制时可切换小窗并跟随人物。'+RECORD_TIP})

        common = {gather.START: next(iter(gather_routes.SPOT)), gather.RECORD: False, gather.ROADS: [],
                  gather.ROUNDS: 1, minimap_lock.ALLOW: False, JSON_ROUTES: []}
        self.default_config.update(common)
        self.config_type.update({gather.START: {'options': sorted(gather_routes.SPOT)},
                                 gather.ROADS: {'type': 'multi_selection', 'options': []},
                                 gather.ROUNDS: {'min': 1}})
        task_settings.arrange(self, [MODE], fighting, descriptions={
            LINES: '组合和单线可混选，重复只跑一次。地图推算，未实跑；靠近不代表拾取。',
            RECORD_CATEGORY: '通用路线由你手动走。选材料可在地图上标出对应点位，不影响原采集设置。',
            SHORT: '仅选具体材料时可开启。助手从当前室外图钉试走一段，可能自动拾取。',
            **combat.DESCRIPTIONS, TIMEOUT: '遇袭时一场战斗最多打多久。',
            JSON_PICK: '为当前所选材料勾选本地/社区 JSON 路线（可多选），按勾选顺序逐条传送回放。',
            AVOID: '已录路线目标周围跳过的半径（米）；想重采已录区域设为 0。',
            gather.START: '录制时从这里出发。回走时按各自的起点传送。',
            gather.RECORD: '打开后只录一条。等小窗提示再走，按 F10 保存。',
            gather.ROADS: '可多选。在任务说明里看每条路线的上次走完时间。',
            gather.ROUNDS: '每轮按顺序走完勾选的路线。',
            minimap_lock.ALLOW: minimap_lock.DESCRIPTION},
            tips={**combat.TIPS, minimap_lock.ALLOW: minimap_lock.TIP})

    def migrate_config(self, raw, config):
        notes = super().migrate_config(raw, config)
        if raw and MODE not in raw:
            # #602 只支持巡逻；缺少方式是旧配置，不是用户选择了新版 AUTO。
            config[MODE] = PATROL
            notes.append('保留原有巡逻点路线模式和轮次')
        # 名字相同的路线也可能改了入口或途经点。摘要不一致时不能复用旧勾选。
        digest = self._line_digest or ''
        if raw.get(LINE_DIGEST, '') != digest or (not digest and raw.get(LINES)):
            config[LINES] = []
            config[LINE_DIGEST] = digest
            notes.append('本机地图路线已变更，请重新勾选')
        return notes

    def load_config(self):
        super().load_config()
        if self.config.get(MODE) == '逐点传送并录制':
            self.config[MODE] = GUIDE
        self.config[MANUAL] = True
        if self.config.get(MODE) not in OPTIONS:
            self.config[MODE] = AUTO
        if not isinstance(self.config.get(JSON_ROUTES), list) or not all(
                isinstance(key, str) for key in self.config.get(JSON_ROUTES)):
            self.config[JSON_ROUTES] = []
        if not isinstance(self.config.get(LINES),list) or not all(
                isinstance(key,str) for key in self.config.get(LINES)):
            self.config[LINES] = []
        self.route_file = Path(self.config.config_file).with_name(gather_routes.FILE)
        self.show_routes()

    def show_routes(self):
        try:
            routes = gather_routes.Routes(self.route_file)
        except RuntimeError as error:
            self.instructions = f'{self.local_help}\n巡逻点路线 · {HELP}\n{error}'
            names = []
        else:
            names = list(routes.all)
            self.instructions = '\n'.join([self.local_help,'巡逻点路线 · '+HELP, *map(routes.description, names)])
        if self.config_type[gather.ROADS]['options'] != names:
            self.config_type = {**self.config_type, gather.ROADS: {'type': 'multi_selection', 'options': names}}
        from src import workshop_routes
        picked = len(workshop_routes.chosen(self.config.get(MATERIAL), self.config.get(JSON_ROUTES)))
        self.config_description[JSON_PICK] = (
            f'为当前材料勾选本地/社区 JSON 路线（可多选）；当前材料已勾选 {picked} 条。')

    def setup_map(self):
        from PySide6.QtWidgets import QApplication
        from src.gather_map_setup import open_setup
        open_setup(QApplication.activeWindow(), self)

    def choose_community_route(self, material, key):
        """只在用户点选后配置该条路线，不启动任务，不改变其他材料的勾选。"""
        from src.workshop_route_dialog import activate_route
        activate_route(self, material, key, material_field=MATERIAL, mode_field=MODE, auto_mode=AUTO)

    def prepare_community_recording(self):
        """从工坊进入手动录制设置，不启动任务，也不替换已选路线。"""
        from ok.core.events import communicate
        from src.workshop_route_dialog import ensure_idle
        ensure_idle(self)
        self.config[SHORT] = False
        self.config[RECORD_CATEGORY] = routes.GENERIC
        self.config[MODE] = GUIDE
        communicate.task.emit(self)

    def material_map(self):
        from src.daily_flow.modules import harvest_materials
        recording = self.config[MODE] == GUIDE
        material = self.config[RECORD_CATEGORY if recording else MATERIAL]
        try:
            harvest_materials.require_catalog(map_only=recording and material == routes.GENERIC)
        except ValueError as exc:
            from PySide6.QtWidgets import QApplication, QMessageBox
            QMessageBox.warning(QApplication.activeWindow(), '地图资料不可用', str(exc))
            return
        from src.harvest_map_view import open_map
        open_map(self, material, self.config[REACH])

    def choose_json_routes(self):
        from PySide6.QtWidgets import QApplication, QMessageBox
        from ok.core.events import communicate
        material = self.config.get(MATERIAL)
        if material == '请选择材料':
            QMessageBox.information(QApplication.activeWindow(), JSON_MODE, '请先选择采集材料。')
            return
        from src.workshop_route_dialog import json_route_dialog
        keys = json_route_dialog(QApplication.activeWindow(), material, self.config.get(JSON_ROUTES) or [])
        if keys is None:
            return
        from src import workshop_routes
        self.config[JSON_ROUTES] = workshop_routes.replace_selection(
            material, keys, self.config.get(JSON_ROUTES))
        self.show_routes()
        communicate.task.emit(self)
        self.note(f'已勾选 {len(keys)} 条「{material}」JSON 路线')

    def patrol_file(self, export):
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
        from ok.core.events import communicate
        parent = QApplication.activeWindow()
        if self.running:
            QMessageBox.information(parent,PATROL,'请在任务结束后操作路线文件。')
            return
        try:
            if export:
                path,_ = QFileDialog.getSaveFileName(parent,'导出巡逻点路线','巡逻点路线.json','JSON (*.json)')
                if not path:
                    return
                gather_routes.export_patrol(self.route_file,self.config[gather.ROADS],Path(path))
                text = '已导出勾选路线，不含上次运行时间。'
            else:
                path,_ = QFileDialog.getOpenFileName(parent,'导入巡逻点路线','','JSON (*.json)')
                if not path:
                    return
                added = gather_routes.import_patrol(Path(path),self.route_file)
                self.show_routes()
                communicate.task.emit(self)
                text = f'新增 {len(added)} 条巡逻点路线，原选择未改变。' if added else '没有新增路线。'
        except (OSError,ValueError,RuntimeError,TypeError,AttributeError) as error:
            text = f'未完成操作。请确认文件是巡逻点路线格式。{error}'
        QMessageBox.information(parent,PATROL,text)

    def describe(self, outcome, info, run):
        return stop_outcome.progress_result(self.name, outcome, info, run, gather.PROGRESS)

    def run_flow(self, native, lease, journal):
        if getattr(native, 'is_child_session', False):
            raise RuntimeError('自动采集只能在前台运行，不支持子会话')
        routes = gather_routes.Routes(self.route_file)
        if self._request and not self._request.record:
            return self._batch(native, lease, journal, routes)
        return self._patrol(native, lease, journal, routes)

    def _patrol(self, native, lease, journal, routes, row=None):
        with PlayerInput() as person:
            run = gather.GatherRun(self, native, lease, journal, street_hunt.settings({}), person=person)
            if row:
                run.record_start, run.rounds = None, 1
                run.chosen, run.route_label = [(row.patrol, row.data)], row.name
            elif self._request:
                run.record_start = gather_routes.SPOT[self._request.start]
            else:
                run.check_settings(routes)
            minimap_lock.prepare(run, change_mode=False)
            from src import harvest_overlay
            target = getattr(native, 'target', None)
            if target:
                run.hide_display = harvest_overlay.hide
                run.patrol_display = lambda ground, route, spot: harvest_overlay.PatrolMap(
                    target, ground, route, row.name if row else spot.area)
            try:
                return run.run(routes)
            finally:
                harvest_overlay.hide()
                if name := getattr(run, 'saved_name', None):
                    self._saved = True
                    self.config[gather.ROADS] = [*self.config.get(gather.ROADS, []), name]
                if not row:
                    self.show_routes()

    def note(self, text):
        self.info_set('采集进度', text)
        self.log_info(text)

    def run(self):
        mode = PATROL if self._request else self.config[MODE]
        if mode not in OPTIONS:
            raise ValueError('采集操作方式无效')
        playback = {}
        if mode == PRESET:
            from src.daily_flow.modules import harvest_lines
            data = harvest_lines.catalog()
            if data.digest != self._line_digest or data.digest != self.config.get(LINE_DIGEST):
                raise ValueError('本机地图路线已更新，请重启并重新勾选')
            playback = {'line_data': data, 'line_names': harvest_lines.selection(data,self.config.get(LINES))}
        if mode != PATROL:
            from src.daily_flow.modules import harvest_materials
            material = self.config[RECORD_CATEGORY if mode == GUIDE else MATERIAL]
            generic = mode == GUIDE and material == routes.GENERIC
            if mode == GUIDE:
                short = self.config.get(SHORT) is True
                if generic and short:
                    raise ValueError('请先选择采集材料\n短程试录需要在「录制分类」里选择具体材料。手动录制请关闭短程试录。')
                playback['recording'] = (material, short)
            try:
                names = harvest_materials.require_catalog(map_only=generic)
            except ValueError as exc:
                self.note(str(exc))
                raise
            if mode != PRESET and not generic and material not in names:
                raise ValueError('请先选择采集材料')
        if mode == PATROL:
            return self._run_request(self._run_patrol, gather.RECORD, gather.PROGRESS)
        with route_input(self) as (native, lease):
            self._run(mode, native, lease, **playback)

    def _run_patrol(self):
        with route_input(self, patrol=True):
            return super().run()

    def _run(self, mode, native, lease, *, line_data=None, line_names=(), recording=None):
        from src import harvest_overlay, workshop_routes
        from src.daily_flow.modules import atlas_points
        from src.daily_flow.modules.harvest_run import Run
        session = Run(self, native, lease)
        if mode == PRESET:
            plans = session.line_plans(line_data,line_names)
            session.prepare_minimap()
            return session.collect_lines(plans, display_factory=harvest_overlay.displaying)
        selected_routes = []
        if mode == AUTO:
            material = self.config[MATERIAL]
            route = workshop_routes.selected(material)
            if route is None and not session.navigation_available(material, self.config[RADIUS], self.config[REACH]):
                raise ValueError('缺少可用 V3/V4/V5 导航地图，自动规划未启动；可使用已录路线')
            session.prepare_minimap()
            if route is None:
                self.note('按材料自动采集：自动规划传送点附近的采集簇')
                session.collect_cluster(material, self.config[LIMIT], self.config[RADIUS],
                                        self.config[REACH], avoid=0, display_factory=harvest_overlay.displaying)
                return
            selected_routes = [route]
        elif mode == JSON_MODE:
            material = self.config[MATERIAL]
            selected_routes = workshop_routes.chosen(material, self.config.get(JSON_ROUTES))
            if not selected_routes:
                raise ValueError(
                    f'请先点「{JSON_PICK}」为「{material}」勾选本地或社区 JSON 路线，再运行')
            session.prepare_minimap()
            self.note(f'用 JSON 路线：共勾选 {len(selected_routes)} 条')

        def guard():
            route_guard(self, native, lease)

        if mode == GUIDE:
            material, short = recording
            session.prepare_minimap()
            if short:
                from src.daily_flow.modules.gather_short_route import record_nearby
                guard()
                slot = record_nearby(session, material, workshop_routes.next_number(material))
                self.info_set('已保存 JSON', str(routes.folder(slot) / '轨迹.json'))
                return
            harvest_overlay.recording_session = session
            harvest_overlay.recording_material = material
            harvest_overlay.map_request = (self,material,self.config[REACH])
            try:
                return self._continuous(session,native,guard,1,atlas_points.NO_TARGET,material)
            finally:
                harvest_overlay.map_request = None
                harvest_overlay.recording_material = None
                harvest_overlay.recording_session = None

        replay_routes(self, native, lease, session, selected_routes, self._start)

    def _continuous(self,session,native,guard,first,destination,material):
        from src import harvest_overlay
        from src.daily_flow.modules import gather_track, harvest_run

        from src import workshop_routes
        reach,avoid = self.config[REACH],self.config[AVOID]
        manual = material == routes.GENERIC or self.config[MANUAL]
        markers = () if material == routes.GENERIC else None
        count = 0
        while True:
            guard()
            try:
                if manual:
                    slot = session.free_slot(first)
                    if markers is None:
                        pool = harvest_run.harvest_materials.breakthrough_materials().get(material, ())
                        markers = tuple(map(harvest_run.uv, harvest_run.visible_materials(material,pool)))
                    self.info_set('录制状态','等待手动传送 · 尚未录制')
                    via = session.wait_for_landing(guard)
                    target = dict(name=material,manual=True,u=session.pose[0],v=session.pose[1],
                                  markers=markers,reach=reach)
                    path = ()
                else:
                    slot,via,target,path = session.recording_start(material,reach,first,destination,avoid)
            except harvest_run.RecordingDone as exc:
                if not count:
                    raise
                self.note(f'连续录制结束，已保存 {count} 条。{exc}')
                return
            number = workshop_routes.next_number(material)
            target = dict(target,line_number=number)
            name = f'{material} · 第{number}号线'
            self.info_set('采集路线',name)
            self.info_set('目标传送点',via)
            self.note('请在落点站定，地图出现后再走')
            tracker = gather_track.GuidedTracker()

            def guided_sample():
                guard()
                return tracker.read(session)
            self._start(guided_sample)
            if manual and (tracker.atlas is None or
                           dist(tracker.atlas[:2], (target['u'],target['v']))*session.unit > 1.5):
                self.note('已离开传送落点，请重新手动传送，等录制开始后再走')
                continue
            try:
                session.display = harvest_overlay.show(native.target,session.ground)
                session.goal = (dict(target, recording=number, departure=via),1,1,session.unit)
                session.plan = () if manual else (path, (target['u'],target['v']), False)
                session.display(session.pose,session.goal,session.plan)
                self._record(native,tracker,guided_sample,slot,guard,via,target,session)
            finally:
                harvest_overlay.hide()
                session.goal = None
                session.display = lambda *args: None
            count += 1
            self.info_set('本轮已保存',f'{count} 条')
            self.note(f'{name} 已保存，松开 F7 后自行传送下一点，F10 停止' if manual else
                      f'{name} 已保存，松开 F7 后自动传送下一点，F10 停止')
            # 等完整松键并留出停止窗口，防止一次长按结束下一段。
            until = monotonic()+1.2
            while True:
                guard()
                if f7():
                    until = monotonic()+1.2
                elif monotonic() >= until:
                    break
                sleep(.04)
            first = slot+1

    @staticmethod
    def _start(sample):
        end = monotonic()+9
        last = None
        while monotonic() < end:
            pose = sample()
            if pose is not None and last is not None and dist(pose[:2], last[:2]) < .45:
                return
            last = pose
            sleep(.05)
        raise RuntimeError('无法确认起点，请回到相同传送落点，保持小地图清晰并站定')

    def _record(self, native, tracker, sample, slot, guard, destination=None, target=None, session=None):
        from src.daily_flow.modules.gather_motion import Capture
        with Capture(native,slot,destination,target) as motion:
            self._trace(tracker,sample,slot,guard,destination,target,motion,session)

    def _trace(self, tracker, sample, slot, guard, destination, target, motion, session):
        record = routes.Recorder(tracker)
        start = last = monotonic()
        report = 0.
        self.info_set('录制状态', '录制中 · F7 保存 JSON')
        self.note('录制中，可以出发。走到终点后站定，按住 F7 半秒保存')
        while monotonic()-start < 3600:
            finish = f7()
            pose = sample()
            now = monotonic()
            # Recorder 自带原点哨兵；世界锚点必须取自一张局部和全局定位均成功的帧。
            if session and motion and not motion.world and tracker.atlas is None:
                pose = None
            if now-last > (4. if session else 1.5):
                reason = f'（{tracker.reason or "采样超时"}）' if session else ''
                raise RuntimeError(f'小地图定位中断{reason}，未覆盖原路线')
            if session and pose is None and now-last > .6 and now-report > .5:
                self.info_set('录制距离', f'请站定，等待重新定位 · {tracker.reason}')
                report = now
            if motion and pose is None:
                motion.feed(None,len(record.points)-1)
            if pose is not None:
                last = now
                record.add(pose, final=finish)
                if motion:
                    if session:
                        motion.feed_guided(session, tracker, pose, len(record.points)-1)
                    else:
                        motion.feed(pose, len(record.points)-1)
                    if session:
                        item, *rest = session.goal
                        held = '+'.join(motion.rec.profile.physical_key_for(k) for k in motion.buttons)
                        session.goal = (dict(item,keys=held.upper() or 'V2'),*rest)
                if finish:
                    guard()
                    data = record.finish()
                    if destination:
                        data['destination'] = destination
                    if target:
                        data.update(material=target['name'],line_number=target['line_number'])
                        if not target.get('manual'):
                            data.update(target_id=target['id'],target_xyz=[target[k] for k in 'xyz'])
                        if (routes.folder(slot)/'轨迹.json').exists():
                            raise RuntimeError('路线编号已被占用，未覆盖')
                    if motion:
                        data = motion.finish(data)
                        routes.validate(data)
                        self.info_set('V2 移动事件', len(data['events']))
                    guard()
                    routes.store(slot, '轨迹', data)
                    self.info_set('已保存 JSON', str(routes.folder(slot) / '轨迹.json'))
                    self.note(f"{target['name']} · 第{target['line_number']}号线 已保存，{record.metres:.1f} 米，{len(record.points)} 点")
                    return
                if now-report > .5:
                    if motion:
                        self.info_set('V2 移动事件', len(motion.data['events']))
                    self.info_set('录制距离', f'{record.metres:.1f} 米 · {len(record.points)} 点 · F7 保存')
                    report = now
            sleep(.035)
        raise RuntimeError('录制已满一小时，未覆盖原路线')
