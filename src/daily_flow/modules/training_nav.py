"""只从已确认的大世界、主菜单或漫游页前往历练。"""
from time import monotonic

from src.daily_flow.modules.pc_ui import read_pc
from src.daily_flow.modules.reward_ui import HOME, MENU
from src.daily_flow.modules.training_run import Scene, TrainingSkip, authorized


def navigation_scene(frame, task, features, hit, bright_key=None):
    if hit('roam', 290, 191, 497, 281, .90):
        point = hit('training_nav_tab', 547, 200, 775, 276, .90)
        if (point and hit('foot', 215, 732, 352, 880, .90)
                and frame[225:255, 251:295, :3].mean() > 135
                and frame[225:255, 540:600, :3].mean() < 55):
            return Scene('roam', point)
        return Scene()
    if not (hit('menu_anchor',250,255,475,355,.84) or hit('hud_h',310,25,365,88,.84)
            or bright_key and bright_key()):
        return Scene()
    current = read_pc(frame, task, features, 'roam')
    if current.page == HOME:
        return Scene('world')
    if current.page == MENU and current.target('roam_entry'):
        return Scene('menu', current.target('roam_entry').point)
    return Scene()


def prepare(task, native, lease, journal, sample, guard):
    def check():
        guard()
        lease.assert_valid()
        journal.assert_clear()
        if not authorized(task):
            raise RuntimeError('从大世界或主菜单开始需先选择领取倍率并允许消耗精力领奖')

    def wait(allowed):
        deadline = monotonic()+8
        prior = None
        while monotonic() < deadline:
            guard()
            view = sample()
            if view == prior and view.page in allowed:
                return view
            prior = view
            task.sleep(.1)
        raise TrainingSkip('未确认历练入口或下一页')

    view = wait({'world','menu','roam','prep','scroll','list','travel','gate_walk','open_prompt','difficulty','enter','battle'})
    if view.page in ('open_prompt', 'gate_walk'):
        # 战后会站在最后一次打过的机关前或仍在自动寻路；机关的「F 开启历练」沿用上次副本，
        # 不保证还是本次清单的目标。不要图省一步从这里进详情，只退一次回主菜单走
        # 完整历练列表，由列表中的目标名和入口页共同核对真正要刷的副本。
        # 组间换副本也按这条已确认的安全路径回列表；它不重新检查操作模式设置。
        check()
        if sample() != view:
            raise RuntimeError('开启历练提示已变化，未离开旧机关')
        native.send_reward_esc(check)
        task.info_set('历练导航', '机关提示属于上次副本，回主菜单按清单重新选择'
                      if view.page == 'open_prompt' else '离开副本入口，回主菜单按清单重新选择')
        view = wait({'world','menu','roam','prep','scroll','list'})
    from src.daily_flow import battle_mode
    if (view.page in ('world', 'menu') and not getattr(task, '_daily_simple_confirmed', False)
            and battle_mode.available()):
        check()
        battle_mode.ensure_simple(task, native, lease, journal)
        view = wait({'world','menu'})
    for page, destinations in [('world',{'menu'}),('menu',{'roam','prep','scroll','list'}),('roam',{'prep','scroll','list'})]:
        if view.page != page:
            continue
        check()
        if sample() != view:
            raise RuntimeError('页面已切换，未发送历练操作')
        if page == 'world':
            native.send_reward_esc(check)
        else:
            action = 'roam_entry' if page == 'menu' else 'training_tab'
            native.send_reward_point(action, view.point, check)
        task.info_set('历练导航', {'world':'打开主菜单','menu':'进入待办事项','roam':'切到历练'}[page])
        view = wait(destinations)
