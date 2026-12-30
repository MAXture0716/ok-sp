# 巡宝进度与中断续跑（#191）

`ChestProgress` 给持有任务租约的巡查协调器使用。目前可离线验证多站进度与 #189 回执。没有注册游戏任务，也不执行传送、定位、按键或自动核销。

## 创建和选择下一站

每次开跑从同一存档重新加载完整路线集。下例中的 `loaded` 是原生资源检查通过后取得的 `LoadedMapResource`，清单包含每块底图的摘要。变更资源时应停止本轮并重新加载。

```python
from hashlib import sha256
import json
from src.daily_flow.modules.exploration.chest_progress import ChestProgress, Status

manifest = json.dumps(loaded.manifest.to_dict(), sort_keys=True, allow_nan=False)
progress = ChestProgress(
    routes, profile=local_slot, map_digest=sha256(manifest.encode()).hexdigest(),
    ordinary=verified_ground_ids, journal=gateway.journal,
)
limits = progress.filters()
```

- `local_slot` 是由调用方管理的稳定本地代号，例如 `slot-A`。禁止使用 UID 或账号名。任务期间固定一个存档、一份资源、一组路线和一个网关。
- `verified_ground_ids` 是经核准的地面普通箱 `stop_id` 集合。候选点、未知解锁条件、特殊楼层、机关、节庆、战斗等均不得加入。仅统计路线中的 `chest_interact` 站。跨路线的宝箱编号必须唯一，交互编号须能写入 #189 账本。
- 单区或多区选择由协调器筛选路线，保持上面的构造参数不变。每站重取 `limits`。其中 `excluded` 是路线与站点编号对，`blocked` 是路线与受阻段编号对。另行合并当轮的阻塞记录。存在 `pending_review` 时整轮停止。
- 路线自身兼容性、各段已验证、定位新鲜且属于当前区域、从当前位置有路可走，均由协调器选站前核实。可以把上述三个字段传给 #190 的选站器。没有可达站、超时或接管时停止并展示进度。

## 一站的调用契约

```python
state = progress.visit(leg.route_id, leg.stop.stop_id, locate=locate_current,
                       walk=walk_to_stop, open_once=open_bound, check=check)
groups = progress.report(region_id)
newly_confirmed = progress.confirmed_this_run
```

- `check()` 在 F10、失焦、手动接管、租约失效、资源变更或超时时抛错。各回调内部须持续检查，并沿用原有松键保护。异常上抛时由协调器停止本轮。
- `locate_current()` 在走位前和到达后分别用新帧核对定位，成功时返回实测区域的 `route.MapResourceRef`。续跑不沿用上一次位置。
- `walk_to_stop(route, stop)` 只负责走位。核对到达后返回该 `RouteStop`，例如走位结果的 `.stop`。明确受阻返回 `Status.BLOCKED`，未达返回 `None`。每站走位含中断累计最多两次。耗尽后仍列为未达，停止自动尝试。
- `open_bound(*, target_id, done)` 用同一网关、租约及新画面绑定 #189 的 `open_once`。进度层先写待核验，再调用一次。仅当同一编号的回执确认已按键、已开、奖励到账、无待核验，且 #189 已写本次 `done`、探索账本放行时才记成功。已有箱子打开、跳过、未达、受阻、未尝试、待核验和未支持分开列出。
- `report()` 可省略区域查看全档。`groups[Status.CONFIRMED]` 含历史记录，`confirmed_this_run` 只含此实例中新确认的编号。

## 存档与接管

每个代号在原生待核验记录的同级目录保留一份 `chest-progress-<摘要>.json`，只含版本范围摘要、站点编号、状态、次数和校验摘要。校验摘要用于发现损坏。

本项目每次写该档都先取得同名的 `.lock` 文件锁，持锁复核旧文件并完成同目录原子替换。同档正被另一实例或进程写入时立即停止，其他存档独立。句柄关闭或进程退出后锁会释放。空锁文件保留在原位，请勿删除。此锁只协调遵循同一规则的写入，无法拦截忽略锁的外部工具。各任务仍须遵守原生输入互斥。

地图、路线、站点或普通箱范围变化，重复编号、文件损坏或检测到进度被修改时均停止并保留原档。走位未达也要在返回前复核进度。没有自动迁移。不得通过改代号、切目录或重置来绕过待核验。

若 #189 已确认但本地最终落盘中断，重启仍停在待核验。先由用户核实原账本和对应点位，再允许协调器调用 `skip_after_review(target, reviewed=True)` 跳过该站。进度层不清账、不补记成功、不改路线和用户手工标记。

离线复跑用 `python -S -m unittest tests.test_chest_progress -v`。测试覆盖合成两区站点、临时进度、同档并发写入、替换前进程退出、#189 真网关与假键盘。尚无录像回放、实机跨区操作或到账证据。
