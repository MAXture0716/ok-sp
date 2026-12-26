"""Shared launcher metadata and read-only control data. No session or input driver."""

LAUNCHER_TITLE = "白银之城"
LAUNCHER_EXES = {"silverpalacelaunchercn.exe", "launcher.exe"}


def launcher_button_status(button, uia, api):
    """Qt GameStatusButton 的文字在直接子控件上，矩形为屏幕坐标。"""
    children = button.FindAll(api.TreeScope_Children, uia.CreateTrueCondition())
    labels = []
    for index in range(children.Length):
        try:
            name = (children.GetElement(index).CurrentName or "").strip()
            if name:
                labels.append(name)
        except Exception:
            pass
    rect = button.CurrentBoundingRectangle
    return " ".join(labels), rect


def launcher_button_center(rect):
    return ((int(rect.left) + int(rect.right)) // 2,
            (int(rect.top) + int(rect.bottom)) // 2)
