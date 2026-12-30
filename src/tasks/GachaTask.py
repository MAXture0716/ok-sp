"""「抽卡总结」页的「一键导入」。不在任务列表里，只由那一页启动。"""
from src.tasks.BaseSPTask import BaseSPTask

from src.daily_flow import stop_outcome
from src.daily_flow.actions import acquire_window_lease, task_input
from src.daily_flow.failure import redact
from src.daily_flow.journal import ActionJournal
from src.gacha import PROBLEMS, importer
from src.gacha.records import Store


class GachaTask(stop_outcome.StopReport, BaseSPTask):
    order = None  # 页面交来的一次导入

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '导入抽卡记录'
        self.description = '打开游戏里的「破幕记录」逐页读取，存在本机。不破幕，不花任何东西。'
        self.visible = False

    def describe(self, outcome, info, run):
        return stop_outcome.gacha_result(self.name, outcome, info, run)

    def show_outcome(self, outcome, text=None):
        """停下的原因和建议写在「抽卡总结」页上，不另开结果窗口。原因里冒号后面的是细节，和建议放在一起。"""
        found = self.conclusion(outcome, self.info)
        if type(outcome).__name__ != 'TaskDisabledException':
            what, _, why = redact(found.reason).partition('：')
            self.order.result.problem = () if found.quiet else (what, (why and why+'。')+found.suggestion().rstrip('。')+'。')
        self.info_set('结果', found.headline())
        self.log_info(found.headline())

    def show_refused(self, failure):
        """子会话里没能进入游戏，还没开始读：原因同样写到页面上。"""
        if self.order:
            todo = failure.suggestion().replace('启动任务', '点「一键导入」').rstrip('。')
            self.order.result.problem = redact(failure.reason), todo+'。'

    def entered_page(self, frame):
        """除了大世界和主菜单，已经打开的破幕页和记录页也能直接开始。"""
        return (importer.BOX if importer.ui.opened(frame, self) else
                importer.STAGE if importer.ui.stage(frame, self) else None)

    def run(self):
        order = self.order = self.order or importer.Order(Store())
        order.result.problem = PROBLEMS['stopped']  # 读完才清掉；中途停下的换成停下的原因
        order.begun.set()
        try:
            self.read()
        finally:
            self.order = None
            order.over.set()

    @stop_outcome.reported
    def read(self):
        with acquire_window_lease() as lease:
            self.note_start(ActionJournal())
            with task_input(self) as native:
                self.show_outcome(importer.GachaRun(self, native, lease, self.order).run())
