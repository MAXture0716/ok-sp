"""普通桌面启动控制器连接成功后，由 OK 在所选任务之前执行登录。"""
from src.tasks.BaseSPTask import BaseSPTask
from ok.task.exceptions import TaskDisabledException

from src.launcher import enter_game
from src.windows import _start_game_device


class LauncherTask(BaseSPTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '启动白银之城'
        self.visible = False
        self.enable_after_start = True

    def run(self):
        try:
            if not _start_game_device(self._app.start_controller, task=self):
                raise TaskDisabledException('游戏启动已取消或超时')
            # 冷启动时，框架首次调用 on_run 后才会绑定游戏的交互对象。
            interaction = self.executor.interaction
            interaction.on_run()
            # OK 先执行登录任务。跟随后面首个启用任务的输入方式，不能提前抢焦点。
            following = None
            queue = getattr(self.executor, 'onetime_task_queue', None)
            if isinstance(queue, list):
                with self.executor.lock:
                    following = next((item for item in queue if item is not self and item.enabled), None)
            wants_background = getattr(following, 'wants_background', None)
            global_post = getattr(interaction, 'post_enabled', lambda: False)() is True
            if (global_post or (callable(wants_background) and wants_background() is True)) and hasattr(interaction, 'background_input'):
                self.info_set('登录检查', '后台 PostMessage')
                enter_game(interaction, self, already_running=self.already_running, background=True)
                return
            window = interaction.capture.hwnd_window
            if not window.is_foreground():
                window.bring_to_front()
            enter_game(interaction, self, already_running=self.already_running)
        except Exception:
            # OK 默认在单项失败后继续取队列，登录失败时不能继续运行日常。
            self.executor.pause()
            for task in self.executor.onetime_tasks:
                if task is not self and task.enabled:
                    task.disable()
            raise
