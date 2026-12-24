import os
import sys
from pathlib import Path

from src.config import config_from_env


def create_app(config):
    from pyappify import is_package_install
    if (not is_package_install() and not Path('.git').exists()
            and not os.getenv('PYAPPIFY_VERSION') and not os.getenv('PYAPPIFY_APP_VERSION')):
        os.environ.setdefault('OK_DISABLE_PYAPPIFY', '1')
    from src.windows import configure
    from ok import OK, ConfigOption
    from ok.util.GlobalConfig import basic_options, CREATE_DESKTOP_SHORTCUT, CREATE_START_MENU_SHORTCUT
    from ok.ui.qt.common.config import cfg, Language

    configure(config)
    from src.task_settings import install as install_task_settings
    install_task_settings()
    from src.template_scale import install as install_template_scale
    install_template_scale()
    config['global_configs'] = [ConfigOption(
        '高级', default={'红藤重新识别次数': 3, '红藤重试次数': 3, '红藤重试间隔（秒）': 2, '日志小窗': False},
        description='日志小窗：任务进度实时显示在游戏左侧，鼠标可穿透，也可按 F8 开关；开着时长按 F10 开启或结束任务。重新识别只读取新画面。补点限于红藤挑战入口和选牌。出牌、弃牌和领奖不重复提交。',
        config_type={'红藤重试次数': {'min': 1, 'max': 5},
                     '红藤重新识别次数': {'min': 1, 'max': 5},
                     '红藤重试间隔（秒）': {'min': 1, 'max': 5}},
    )]
    if not Path(cfg.path).exists():
        cfg.set_language(Language.CHINESE_SIMPLIFIED)
    first = not Path(config['config_folder'], basic_options.name + '.json').exists()
    app = OK(config)
    if first:
        options = app.global_config.get_config(basic_options)
        options['Start/Stop'] = 'None'
        options['Auto Resize Game Window'] = False
        options[CREATE_DESKTOP_SHORTCUT] = False
        options[CREATE_START_MENU_SHORTCUT] = False
    if config.get('child_session') and app.task_executor is not None:  # 安装路径不支持时 OK 不建执行器
        from src.child_session_runtime import activate_initial_capture, prepare_child_app, prepare_device_manager
        prepare_child_app(app)
        prepare_device_manager(app.device_manager)
        activate_initial_capture(app.device_manager)
    return app


def register_tasks(config, *, combat=False, activities=False):
    """普通入口的任务由 build_config 按首屏顺序给出；这里只为 --combat、--activities 收窄。诊断入口不改。"""
    tasks = config['onetime_tasks']
    if not any(item[1] == 'DailyUnifiedTask' for item in tasks):
        return
    if combat:
        config['onetime_tasks'] = [['src.tasks.CombatTask', 'CombatTask']]
    elif activities:
        config['onetime_tasks'] = [['src.tasks.ActivityTask', name] for name in ('CoffeeTask', 'VineTask')]
    if combat or activities:  # 只做单项任务，不带实时辅助
        from src.config import ASSIST_TASKS
        config['trigger_tasks'] = [item for item in config.get('trigger_tasks', []) if tuple(item) not in ASSIST_TASKS]


# v0.0.33 的外部编号。默认列表顺序已按首屏重排，旧编号一律换成类名，不按新位置解释。
LEGACY_NUMBERS = {1: 'DailyUnifiedTask', 3: 'CoffeeTask', 4: 'VineTask',
                  6: 'CombatTask', 7: 'TrainingTask', 8: 'HotelTask'}
LEGACY_NAMES = {'自动战斗（单场测试）': 'CombatTask', '自动历练（最高已解锁）': 'TrainingTask'}
RIDING = ('RidingTask', '皇家骑术竞技赛', '皇家骑术竞技赛（测试）')
ESTATE = ('GameEstateTask', 'AutoEstateTask', '自动地产收益领取', '自动地产收益领取（独立窗口）')


def resolve_task_args(argv, *, combat=False, activities=False):
    """保留 v0.0.33 的外部编号和旧任务名，防止旧计划任务因列表变化而启动另一项。"""
    import argparse
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('-t', '--task')
    args, rest = parser.parse_known_args(argv)
    if args.task is None:
        return False
    value = args.task.strip()
    number = int(value) if value.isdecimal() else None
    name = value.rsplit('.', 1)[-1] if value.startswith('src.tasks.') else value
    if name in RIDING or (not combat and number == (3 if activities else 5)):
        raise RuntimeError('骑术任务已移除，请删除或调整旧计划任务。未启动游戏。')
    if name in ESTATE or (not combat and not activities and number == 2):
        raise RuntimeError('独立地产入口已移除，地产收益请用一键日常领取。请删除或调整旧计划任务。未启动游戏。')
    target = LEGACY_NAMES.get(name)
    if not combat and not activities and number in LEGACY_NUMBERS and number != 1:
        target = LEGACY_NUMBERS[number]
    if target:
        argv[:] = [*rest, '--task', target]
    return True


def ensure_task_admin(task_args):
    """保留命令行任务的等待语义和退出码。"""
    import ctypes
    import subprocess

    if ctypes.windll.shell32.IsUserAnAdmin():
        return
    import win32event
    import win32process
    from win32com.shell import shell, shellcon

    script = Path(__file__).resolve()
    result = shell.ShellExecuteEx(
        fMask=shellcon.SEE_MASK_NOCLOSEPROCESS,
        lpVerb='runas',
        lpFile=sys.executable,
        lpParameters=subprocess.list2cmdline([str(script), *task_args]),
        lpDirectory=str(script.parent),
        nShow=1,
    )
    assert 'hProcess' in result
    process = result['hProcess']
    try:
        win32event.WaitForSingleObject(process, win32event.INFINITE)
        raise SystemExit(win32process.GetExitCodeProcess(process))
    finally:
        process.Close()


def _consume_flag(argv, flag):
    """移除本项目参数的全部出现，避免泄漏给 OK/Qt 运行时；返回是否出现。"""
    found = False
    while flag in argv:
        argv.remove(flag)
        found = True
    return found


def main():
    os.chdir(Path(__file__).resolve().parent)
    import pyappify
    if pyappify.is_package_install():
        pyappify.install_portable_launcher()
    from src.windows import choose, game_config
    argv = sys.argv
    task_args = argv[1:]  # 提权后的进程重新解析原始参数
    # 仅消费本项目的开关；-h/--headless 属于框架参数，保留给后续运行时。
    child_session = _consume_flag(argv, '--child-session')
    no_child_session = _consume_flag(argv, '--no-child-session')
    tools = _consume_flag(argv, '--tools')
    combat = _consume_flag(argv, '--combat')
    activities = _consume_flag(argv, '--activities')
    if child_session and no_child_session:
        raise RuntimeError('--child-session 与 --no-child-session 不能同时使用')
    if child_session:
        if tools or os.getenv('OK_SP_GAME_EXE', '').strip():
            raise RuntimeError('--child-session 不能与只读诊断入口同时使用')
        if '-h' in argv or '--headless' in argv:
            raise RuntimeError('--child-session 需要图形界面来显示 Child Session 页并启动子会话 agent')
    if tools:
        config = choose(tools=True)
    elif os.getenv('OK_SP_GAME_EXE', '').strip():
        config = config_from_env()
    else:
        task = resolve_task_args(argv, combat=combat, activities=activities)
        if task and not child_session and sys.platform == 'win32':
            ensure_task_admin(task_args)
        if child_session:
            from src.windows import connect_child_session
            config = connect_child_session()
        elif task:
            from src.launcher import connect_task
            config = connect_task()
        else:
            config = game_config()
        if config:
            register_tasks(config, combat=combat, activities=activities)
    if config:
        create_app(config).start()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        import ctypes
        import traceback
        Path('logs').mkdir(exist_ok=True)
        Path('logs/startup.log').write_text(traceback.format_exc(), encoding='utf-8')
        if '-h' not in sys.argv and '--headless' not in sys.argv:
            ctypes.windll.user32.MessageBoxW(0, f'{exc}\n详情见 logs/startup.log', 'ok-sp 启动失败', 16)
        raise
