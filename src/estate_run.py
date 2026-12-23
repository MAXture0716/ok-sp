"""单轮地产任务。每次动作前切换等待状态，后续只能用新画面确认。"""
from src.estate import CITY, ESTATE, HOME, MENU, UNKNOWN, EstateSession, View, clock, delta, pair

ESC = 'Esc'
BONUS = '可获得奖励'
INCOME = '当前可领取'
# 识别拒绝分类（#79）。estate_reader.inspect 在日志里写 REJECT + 分类，只记分类，不记原文或画面。
REJECT = '未确认 · '
# #90 把原「标题/冲突」拆为标题证据缺失、仍在城中动向但入口缺失、其他页面标志冲突。
TITLE_MISSING, ENTRY_MISSING, MARKER = '标题证据缺失', '仍在城中动向但入口缺失', '其他页面标志冲突'
DIM, INCOME_STATE, CONFLICT, MILESTONE, PLAN, RATE, FRAME = (
    '暗场或收益动画', '可领取/冷却', '可领取/冷却冲突', '里程碑', '计划阶段', '速率证据不足', '画面比例')
REASONS = (TITLE_MISSING, ENTRY_MISSING, MARKER, DIM, INCOME_STATE, CONFLICT, MILESTONE, PLAN, RATE, FRAME)
# 标题已确认、未变暗且无收益动画，只是局部读数不全：确认在地产页，但不得领取。
# 可领取与冷却同时出现属于冲突，不在其中：只读等待，到时限停止输入。
PAGE_CONFIRMED = frozenset({INCOME_STATE, MILESTONE, PLAN, RATE})
# 已确认地产页、读数不全时的占位。inspect 的地产读数总带可领取或冷却，不会等于它。
PARTIAL = View(ESTATE)
PARTIAL_FRAMES, PARTIAL_SECONDS = 6, 4.0  # 已到地产但读数不全时的只读复核上限
# 入页计时从地产点击成功派发起算（#90）：10 秒后最多追加 3 轮、每轮 5 秒只读复核，合计 25 秒。
# 时长为任务卡建议值，尚无实机结论；另受一键日常总时限约束。
ENTRY_SECONDS, EXTRA_ROUNDS, ROUND_SECONDS = 10, 3, 5.0
ENTRY_TOTAL = ENTRY_SECONDS + EXTRA_ROUNDS * ROUND_SECONDS
# 互斥标志连续两帧以上（稳定冲突）时不追加复核：到 10 秒即停止输入。单帧过渡不算。
STOP_REASONS = frozenset({MARKER, CONFLICT})
NEXT_PAGE = {ESTATE: CITY, CITY: MENU, MENU: HOME}
TAKEOVER = '接手提示：请手动关闭弹窗或等待加载结束，返回主界面后再运行。'

# 只接受指定区域内唯一的 OCR 按钮。坐标来自归一化的客户区。
TARGETS = {CITY: (318, 552, 507, 623), '地产': (414, 556, 631, 619),
           BONUS: (82, 351, 163, 459), INCOME: (317, 96, 428, 129)}


def button(action, boxes):
    x, y, r, b = TARGETS[action]
    points = [(round(a.x+a.width/2), round(a.y+a.height/2)) for a in boxes if a.name == action]
    found = [(i, j) for i, j in points if x < i < r and y < j < b]
    return found[0] if len(found) == 1 else None


def rejection(logs):
    """取 inspect 日志里本帧的拒绝分类；已识别或无分类时返回 None。"""
    found = [t[len(REJECT):] for t in logs or () if isinstance(t, str) and t.startswith(REJECT)]
    return found[-1] if found and found[-1] in REASONS else None


class EstateRun:
    def __init__(self, now, stop_uncertain=False, allow_single_column_extra=None, *,
                 income_status_only=False, keep_menu=False):
        self.session = EstateSession()
        self.stop_uncertain = stop_uncertain
        self.allow_single_column_extra = allow_single_column_extra
        self.income_status_only = income_status_only
        # 下一模块可以接主菜单时，返回阶段确认到主菜单即可收口，不再多按一次 Esc。
        self.keep_menu = keep_menu
        self.kept_menu = False
        self.skipped_cooldown = False
        self.incomplete_evidence = False
        self.expected = HOME
        self.deadline = now + 30  # 首轮含 OCR 初始化
        self.returning = self.finished = self.home = False
        self.pending = None
        self.before = None
        self.notes = []
        self.reason = None  # 读取方写入的本帧拒绝分类
        self.rejected = 0  # 当前阶段连续未确认帧
        self.same = 0  # 当前阶段连续同类未确认帧
        self.last_reject = None  # (阶段, 分类, 连续未确认帧, 连续同类帧, 本阶段累计秒数)
        self.stage_start = now
        self.entry_end = None
        self.rounds = 0
        self.partial_since = None
        self.partial_count = 0

    def observe(self, view, logs):
        """读取方在每帧调用：记下拒绝分类；标题已确认但读数不全时换成 PARTIAL。"""
        self.reason = rejection(logs) if view.page == UNKNOWN else None
        return PARTIAL if self.reason in PAGE_CONFIRMED else view

    def _stage(self):
        if self.returning:
            return '返回'
        if self.pending:
            return '领取核验'
        return '入页确认' if self.expected == ESTATE else '导航'

    def _entry(self):
        return self.expected == ESTATE and not self.returning and not self.pending

    def _count(self, view, now, stage):
        if view.page == UNKNOWN or view == PARTIAL:
            reason = self.reason or '未分类'
            last = self.last_reject[1] if self.last_reject and self.rejected else None
            self.same = self.same + 1 if reason == last else 1
            self.rejected += 1
            self.last_reject = (stage, reason, self.rejected, self.same, now - self.stage_start)
        else:
            self.rejected = self.same = 0

    def checked(self, view, now):
        """执行循环在发送前复读后调用：复读帧被拒时 tick 不会再运行，这里记下诊断（Codex #84）。"""
        self._count(view, now, '发送前复核')

    def resume_return(self, page, now):
        """窗口恢复后只继续上一次已开始的返回（#104）：从已确认的 page 逐级 Esc，不再进入地产。
        首步与 _send 一样只给 10 秒，不沿用首轮含 OCR 初始化的 30 秒。"""
        self.returning = True
        self.expected = page
        self.deadline = now + 10

    def dispatched(self, action, now):
        """执行循环在驱动成功发送后调用。地产入页计时从实际点击起算，其他动作不变（#90）。"""
        if action == '地产' and self._entry():
            self.deadline = now + ENTRY_SECONDS
            self.entry_end = now + ENTRY_TOTAL
            self.stage_start = now
            self.rounds = 0

    def diagnosis(self):
        """脱敏诊断：只含阶段、拒绝分类、帧数和耗时。"""
        if self.last_reject is None:
            return ''
        stage, reason, count, same, elapsed = self.last_reject
        rounds = f'，追加复核 {self.rounds} 轮' if self.rounds and stage == '入页确认' else ''
        return (f'{stage}最后拒绝：{reason}，同类连续 {same} 帧，未确认连续 {count} 帧，'
                f'累计 {elapsed:.1f} 秒{rounds}')

    def _entry_stop(self, stable, now, what=''):
        """入页确认失败：未领取。只有已确认的页面才按 Esc 逐级返回，未知画面不输入。"""
        diag = self.diagnosis() or '未取得拒绝分类'
        self.incomplete_evidence = True
        if stable in NEXT_PAGE:
            what = what or {ESTATE: '已到城市地产，入页时限已到', CITY: '页面未切换，仍在城中动向',
                            MENU: '页面已退回主菜单'}[stable]
            self.notes.append(f'{what}（{diag}），未领取，返回主界面。')
            self.returning = True
            return self._send(ESC, NEXT_PAGE[stable], now)
        self.finished = True
        if stable == HOME:
            self.home = True
            self.notes.append(f'页面已回到主界面（{diag}），未领取。')
            return
        self.notes.append(f'未确认城市地产（{diag}），未领取，已停止输入。{TAKEOVER}')

    def _send(self, action, expected, now):
        self.expected = expected
        self.deadline = now + 10
        self.session.last = None
        self.rejected = self.same = self.partial_count = 0
        self.partial_since = None
        self.stage_start = now
        self.entry_end = now + ENTRY_TOTAL
        self.rounds = 0
        return action

    def _leave(self, now):
        self.returning = True
        return self._send(ESC, CITY, now)

    def tick(self, view, now):
        if self.finished:
            return
        previous = self.session.last
        previous_time = self.session.last_time
        stable = self.session.feed(view, now).page
        self._count(view, now, self._stage())
        while (now >= self.deadline and self._entry() and self.rounds < EXTRA_ROUNDS
                and now < self.entry_end and stable not in (HOME, MENU)
                and not (view.page == UNKNOWN and self.reason in STOP_REASONS and self.same >= 2)):
            # 只读追加复核：不重置总期限，不再点地产；本帧若已稳定则照常处理。帧间隔超过一轮时连续顺延。
            self.rounds += 1
            self.deadline = min(self.deadline + ROUND_SECONDS, self.entry_end)
        if now >= self.deadline:
            if self._entry():
                # 时限那一帧才稳定的完整地产页同样不领取：按已确认页面返回，说明如实区分。
                return self._entry_stop(stable, now, '已到城市地产但读数不全' if view == PARTIAL else '')
            if self.pending:
                self.notes.append(self.pending + '结果不明，停止领取，不再提交。')
                if self.stop_uncertain:
                    self.finished = True
                    return
                if stable == ESTATE and not self.returning:
                    return self._leave(now)
            self.finished = True
            if self.pending:
                self.notes.append('未确认' + self.expected + '，已停止。')
            else:
                # 只引用本阶段的拒绝记录，不把入页阶段的诊断写进返回阶段的说明。
                current = self.last_reject is not None and self.last_reject[0] == self._stage()
                diag = self.diagnosis() if current else ''
                self.notes.append(f'未确认{self.expected}' + (f'（{diag}）' if diag else '')
                                  + f'，已停止输入。{TAKEOVER}')
            return
        if self._entry() and self.rounds and stable in (HOME, MENU):
            # 追加复核中已稳定回到主界面或主菜单：立即处理，不等本轮结束。
            return self._entry_stop(stable, now)
        if self.expected == HOME and not self.returning and stable == MENU:
            self.expected = MENU
        if self.income_status_only and self.pending == INCOME:
            old = self.before
            # 一键日常的只核状态口径：领取动画后实机先出现「左栏归零、右栏未变、冷却 300」，
            # 两次读数都严格为 (0, 0) 的旧条件在真实帧序列里抓不到（2026-12-21 两轮实机均复现）。
            # 这里以「同一地产页、同阶段、不再可领、进入冷却、两栏读数均未增加且至少一栏下降」
            # 作为已领取的证据；不要求余额逐笔相等，也不把结果报告成精确到账。
            if (old is not None and old.ready and old.stage is not None
                    and self.expected == ESTATE and view.page == ESTATE
                    and view.stage == old.stage and not view.available
                    and view.cooldown is not None and view.cooldown > 0
                    and None not in view.amount
                    and all(now_value <= before_value
                            for now_value, before_value in zip(view.amount, old.amount))
                    and any(now_value < before_value
                            for now_value, before_value in zip(view.amount, old.amount))):
                self.notes.append('普通收益 ' + pair(old.amount) + ' → ' + pair(view.amount)
                                  + '，已进入冷却 ' + clock(view.cooldown) + '；未逐笔核对金额。')
                self.pending = None
                return self._leave(now)
            return
        if stable == UNKNOWN or stable != self.expected:
            return
        if self.returning:
            if stable == HOME or (self.keep_menu and stable == MENU):
                self.home = stable == HOME
                self.kept_menu = stable == MENU
                self.finished = True
                return
            return self._send(ESC, NEXT_PAGE.get(stable, HOME), now)
        if stable == HOME:
            return self._send(ESC, MENU, now)
        if stable == MENU:
            return self._send(CITY, CITY, now)
        if stable == CITY:
            return self._send('地产', ESTATE, now)

        if view == PARTIAL and not self.pending:
            # 已确认地产页但读数不全：只读复核有限新帧，不领取、不重复点入口。
            if self.partial_since is None:
                self.partial_since = now
            self.partial_count += 1
            if self.partial_count < PARTIAL_FRAMES and now - self.partial_since < PARTIAL_SECONDS:
                return
            return self._entry_stop(ESTATE, now, f'已到城市地产但读数不全，只读复核 {self.partial_count} 次未补全')
        if self.pending == BONUS:
            old = self.before
            if (view.milestone_ready is not False or view.milestone == old.milestone or
                    view.amount != old.amount or view.rate != old.rate or view.stage != old.stage or
                    delta(old, view) != old.milestone):
                return
            self.notes.append('里程碑已核验，余额增加 ' + pair(old.milestone))
            self.pending = None
        elif self.pending == INCOME:
            old = self.before
            change = delta(old, view)
            if self.session.verified and change == old.amount:
                self.notes.append(self.session.receipt.rstrip('。') + ' ' + clock(view.cooldown))
            elif (self.stop_uncertain and self.allow_single_column_extra is not False
                    and self.session.before == old and all(old.amount)
                    and None not in change and view.amount == (0, 0) and not view.available
                    and old.rate == view.rate and old.stage == view.stage
                    and old.milestone == view.milestone and old.milestone_ready == view.milestone_ready
                    and view.cooldown is not None and 0 < view.cooldown < previous.cooldown
                    and sum(change) == sum(old.amount) + 1
                    and all(d == a or (d == a + 1 and rate > 0)
                            for d, a, rate in zip(change, old.amount, old.rate))):
                # 用户实机确认过单栏多 1。保留实际差额，不把它报告为精确相等。
                self.notes.append(f'普通收益已清零，预览 {pair(old.amount)}，余额增量 {pair(change)}，'
                                  f'一栏多 1，冷却递减至 {clock(view.cooldown)}。')
            else:
                return
            self.pending = None
            return self._leave(now)
        elif view.milestone_ready is False:
            self.notes.append('里程碑未亮，跳过。')
        elif view.milestone_ready is None:
            self.incomplete_evidence = True
            self.notes.append('里程碑证据不足，跳过。')

        # 冷却只属于普通收益。已确认可领的里程碑单独核账。
        if view.cooldown is not None and not view.milestone_ready:
            self.skipped_cooldown = True
            self.notes.append('普通收益冷却 ' + clock(view.cooldown) + '，直接跳过。')
            return self._leave(now)
        if ((view.cooldown is None and not view.ready) or None in view.balance + view.amount + view.rate
                or view.stage is None):
            self.incomplete_evidence = True
            self.notes.append('收益或基线不完整，未提交。')
            return self._leave(now)
        self.before = view
        self.pending = BONUS if view.milestone_ready else INCOME
        return self._send(self.pending, ESTATE, now)

    def report(self, scope='独立窗口'):
        title = '已返回主界面' if self.home else '未确认返回主界面'
        return '\n'.join(['城市地产 · ' + scope, *self.notes, title])
