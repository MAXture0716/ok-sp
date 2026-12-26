"""工坊里的战斗轴（#378）：纯数据，只校验、预览和另存，不执行投稿内容，也不开始战斗。

作品格式（kind=axis，schema=1）：

    {"kind": "axis", "schema": 1, "data": {"text": "<打轴页「导出」得到的文字>"}}

data 只有 text 一项，文字格式同 src/daily_flow/axis.py，必须是完整、能开打的轴。
另存时按预览里的内容重新写一份，原文里的注释等预览看不到的内容不会存下来。
"""
from dataclasses import replace
import json

from src.daily_flow import axis as data

KIND, SCHEMA = 'axis', 1
MAX_TEXT = 8000    # 字符数。一条轴通常几百字
MAX_LINES = 120
MAX_STEPS = 200
MAX_NAME = data.Store.LONGEST  # 打轴页存文件时也只取前这么多字；重名加序号时会先截短
MAX_MEMBER = 16


def read(payload):
    """校验 data，返回能开打的轴。有任何不对就抛 ValueError，不猜测、不补全。"""
    if not isinstance(payload, dict) or set(payload) != {'text'}:
        raise ValueError('战斗轴只能有 text 一项')
    text = payload['text']
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError('战斗轴文字为空或太长')
    lines = text.split('\n')
    # 回车、制表符、零宽字符等控制字符一律拒绝，避免预览看不出来的内容。
    if len(lines) > MAX_LINES or not all(line.isprintable() for line in lines):
        raise ValueError('战斗轴行数太多或含有控制字符')
    try:
        axis = data.parse(text)
    except data.AxisError as error:
        raise ValueError('这条轴不能用：' + '；'.join(error.problems[:3])) from None
    name = ' '.join(axis.name.split())
    # 只有空格和点的名字存成文件时会变成空名字。
    if (not name.strip(' .') or len(name) > MAX_NAME or len(axis.steps) > MAX_STEPS
            or any(len(member) > MAX_MEMBER for member in axis.team)):
        raise ValueError('战斗轴的名称、队伍或步骤数超出限制')
    return replace(axis, name=name)


def _line(step, team):
    marks = '（没亮就跳过）' * step.optional + '（紧跟上一步）' * step.joined
    return data.how(step, team) + marks


def preview(payload):
    """预览用的纯文本：名称、队伍和每一步照着做的说明。"""
    axis = read(payload)
    team = '  '.join(f'{i}号 {name}' for i, name in enumerate(axis.team, 1))
    lines = [f'战斗轴「{axis.name}」', f'队伍：{team}']
    for title, steps in (('启动（只打一遍）', axis.opening), ('循环', axis.loop)):
        if steps:
            lines += ['', f'{title} · {len(steps)} 步']
            lines += [f'{i}. {_line(step, axis.team)}' for i, step in enumerate(steps, 1)]
    lines += ['', '另存后到「打轴」里查看和选用。另存不会改动正在使用的轴，也不会开始战斗。']
    return '\n'.join(lines)


def save(payload, store=None):
    """另存为一条新的轴，返回存下的名字。重名时自动加序号，不覆盖已有的轴，也不切换正在使用的轴。

    哪一步失败都不留下改动（#431）：
    - 没有「正在使用」记录时，打轴页按名字排序取第一条，新轴可能排到前面。所以先把原来那条记下来，记不下就不存新轴。
    - 新轴写到一半失败时，删掉这次新建的文件。"""
    axis = read(payload)
    store = store or data.Store()
    before = store.using()
    name = store.free(axis.name)
    if before:
        store.use(before)
    try:
        return store.save(replace(axis, name=name))
    except BaseException:
        try:
            store.delete(name)  # free 保证这个文件原来不存在，删掉的只会是这次写的
        except OSError:
            pass  # 删不掉也照常报原来的错
        raise


def export(axis):
    """打包成工坊作品内容（UTF-8 JSON）。导出前同样校验，坏轴不导出。只含轴本身，不带账号、路径或设置。"""
    payload = {'text': data.dump(axis)}
    read(payload)
    doc = {'kind': KIND, 'schema': SCHEMA, 'data': payload}
    return json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf8')
