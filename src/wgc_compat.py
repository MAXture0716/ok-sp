"""兼容 OK 3.0.26 将 WGC 可用性误绑到无边框功能版本的判断。"""
import logging
import sys

MIN_BUILD = 19041
TOO_OLD_LABEL = '系统太旧，请更新'


def windows_build():
    """读取 OK 的 Windows 内部版本号；非 Windows 或未读取到时返回 None。"""
    try:
        from ok.util import win32_window
        build = getattr(win32_window, 'WINDOWS_BUILD_NUMBER', None)
    except Exception:
        return None
    if isinstance(build, int) and not isinstance(build, bool) and build > 0:
        return build
    return None


def too_old_reason(build=None):
    """系统低于 WGC 最低要求时返回提示语，否则返回空字符串。"""
    if build is None:
        build = windows_build()
    if isinstance(build, int) and not isinstance(build, bool) and 0 < build < MIN_BUILD:
        return f'需要 Windows 10 2004（{MIN_BUILD}）或更新的版本，现在是 {build}'
    return ''


def _probe():
    # 沿用 OK 的原生激活接口探测，按调用线程初始化 WinRT。
    from ok.rotypes.roapi import GetActivationFactory
    from ok.rotypes.Windows.Graphics.Capture import IGraphicsCaptureItemInterop
    GetActivationFactory('Windows.Graphics.Capture.GraphicsCaptureItem').astype(
        IGraphicsCaptureItemInterop)
    return True


def install():
    from ok.util import win32_window
    build = win32_window.WINDOWS_BUILD_NUMBER
    # 当前捕获实现使用的光标控制属性从 19041 起存在。
    # 20348 起的系统保留上游判断；更早的系统仍不启用此适配。
    if reason := too_old_reason(build):
        if getattr(win32_window, '_oksp_wgc_too_old_logged', None) != build:
            win32_window._oksp_wgc_too_old_logged = build
            logger = getattr(win32_window, 'logger', None) or logging.getLogger('ok')
            logger.warning(f'WGC 截图不可用（Windows build {build}）：{reason}')
        return
    if not MIN_BUILD <= build < 20348:
        return
    original = win32_window.windows_graphics_available
    if getattr(original, '_oksp_win10_wgc', False) is True:
        return

    def available():
        try:
            supported = _probe()
            win32_window.logger.info(
                f'WGC Win10 compatibility probe: build={build}, available={bool(supported)}')
            return bool(supported)
        except Exception as error:
            win32_window.logger.error('WGC Win10 compatibility probe failed', exception=error)
            return False

    available._oksp_win10_wgc = True
    # window 的懒加载以及已经导入的别名都须一致，否则初始化会再次移除 WGC。
    for name in ('ok', 'ok.util.window', 'ok.util.win32_window',
                 'ok.device.DeviceManager', 'ok.device.capture_methods.update',
                 'ok.device.capture_methods.browser'):
        module = sys.modules.get(name)
        if module is not None and vars(module).get('windows_graphics_available') is original:
            module.windows_graphics_available = available
    # 显式设置定义方，保留 window 的懒加载实现与所有系统版本/边框常量。
    win32_window.windows_graphics_available = available
