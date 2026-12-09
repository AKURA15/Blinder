# -*- coding: utf-8 -*-
"""统一全局键盘中枢（第四阶段第 3 步 3b 新增剪贴板导入，第 4 步 4a 升级为中枢）。

3b（剪贴板导入）：在任何软件里复制文字后【3 秒内按空格】→ 导入桌宠+阅读器自动朗读。
4a（统一中枢）：升级为按优先级分流的全局键盘总管，只用一个 pynput 钩子处理所有快捷键。

【优先级分流】（按下键的那一刻，从上往下判断）：
  1. 空格 + 剪贴板刚变过的 3 秒窗口？→ 走导入（3b 逻辑，最高优先级，吞键）
  2. 悬停桌宠 或 阅读器在前台？
       ├─ 空格 → 单按/双击/长按（定时器区分，吞键）
       ├─ ↑   → prev_bubble（切上一句，吞键）
       └─ ↓   → next_bubble（切下一句，吞键）
  3. 都不满足 → 完全放行（你在别的软件正常打字、正常用方向键）

【空格三义】：
  - 短按暂停或从原位继续，双击取消队列。
  - 阅读器前台按住满两秒时切换电子书模式。

【线程模型】：
  - Qt 主线程：QTimer 轮询剪贴板（3秒窗口）+ 定时器算好"是否悬停/阅读器前台"
    缓存成两个开关，供后台读（后台不能碰 Qt 界面）。
  - pynput 后台线程：全局键盘监听，读主线程缓存的开关，按优先级分流，
    命中就吞键+发 Qt 信号排队回主线程执行。

【依赖】：pynput（全局键盘 hook）。装不上自动降级为不启用，不崩。
"""

import time

from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication

# ── 剪贴板导入（3b） ──
IMPORT_WINDOW_SEC = 3.0    # 剪贴板变动后，允许按空格导入的窗口时长（秒）
POLL_MS = 500              # 轮询剪贴板的间隔（毫秒）

# ── 空格三义定时器（4a） ──
SPACE_DOUBLE_CLICK_MS = 400   # 双击窗口：第一下后 400ms 内再按 = 双击取消队列
SPACE_LONG_PRESS_MS = 2000    # 长按两秒切换电子书模式

# ── 悬停/焦点判定刷新间隔（4a） ──
HOVER_CHECK_MS = 100          # 主线程每 100ms 算一次"是否悬停桌宠/阅读器前台"并缓存


class ClipboardWatcher(QObject):
    """统一全局键盘中枢（3b 剪贴板导入 + 4a 快捷键全集）。

    对外暴露 start()/stop()；命中时发对应信号（排队到主线程执行）：
      - import_text / import_image（3b 剪贴板导入）
      - single_click / double_click / long_press（4a 空格三义）
      - prev_bubble / next_bubble（4a ↑↓ 切歌）
    """

    # ── 3b 剪贴板导入信号 ──
    import_text = pyqtSignal(str, str)    # 剪贴板纯文本及 HTML
    import_image = pyqtSignal()      # 剪贴板图片/文件 → OCR 占位
    capture_ocr = pyqtSignal()

    # ── 4a 快捷键信号 ──
    single_click = pyqtSignal()      # 空格单按：暂停/继续
    double_click = pyqtSignal()      # 空格双击：取消队列
    long_press = pyqtSignal()        # 空格长按：切换电子书模式
    prev_bubble = pyqtSignal()       # ↑：切上一句
    next_bubble = pyqtSignal()       # ↓：切下一句

    # ── 4b 快捷键信号 ──
    prev_page = pyqtSignal()             # ←：上一页（仅阅读器前台）
    next_page = pyqtSignal()             # →：下一页（仅阅读器前台）
    switch_record_prev = pyqtSignal()    # Ctrl+↑：上一条记录
    switch_record_next = pyqtSignal()    # Ctrl+↓：下一条记录

    # ── 4a 内部信号：后台线程把原始空格按下/抬起转发给主线程 ──
    # ★ 三义判定（单按/双击/长按）需要定时器"延迟确认"，而 QTimer 只能在主线程用。
    #   故后台 pynput 线程只负责"转发原始事件 + 吞键"，判定与定时器全在主线程做，
    #   状态机在单线程内、无跨线程竞态。参数：(is_down 按下True/抬起False, 时刻秒)。
    _raw_space = pyqtSignal(bool, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._clip = QApplication.clipboard()
        self._last_sig = self._clip_signature()   # 上次看到的剪贴板指纹
        self._changed_at = 0.0                     # 剪贴板最近一次变动的时刻
        self._consumed = False                     # 本次变动是否已被空格导入过
        self._suppress_up = False                  # 刚吞过空格按下→配对的抬起也要吞
        self._f3_is_down = False

        # ── 4a 新增：悬停/焦点判定（主线程算好、后台读） ──
        self._pet_hover = False         # 鼠标是否悬在桌宠上（主线程定时更新）
        self._reader_active = False     # 阅读器是否是当前活动窗口（主线程定时更新）
        self._pet_hover_check = None    # 外部注入的回调：lambda: pet._hover_union_contains(QCursor.pos())
        self._reader_active_check = None  # 外部注入的回调：lambda: reader.isActiveWindow()
        self._reader_text_input = False
        self._reader_text_input_check = None

        # ── 4a 新增：空格三义状态 ──
        # 后台线程只用 _space_is_down 过滤 Windows 长按自动重复；判定全在主线程。
        self._space_is_down = False      # 空格物理按下状态（后台线程用，过滤自动重复）
        self._press_ts = 0.0             # 主线程：本次按下时刻，判长按时长 + 标记"有待定按下"

        # 剪贴板轮询（主线程）
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll_clipboard)

        # ── 4a 新增：悬停/焦点判定定时器（主线程） ──
        self._hover_timer = QTimer(self)
        self._hover_timer.timeout.connect(self._update_hover_active)

        # ── 4a 新增：单击确认定时器（主线程，延迟确认长按/双击方案）──
        # 短按抬起后启动它等 400ms：期间没有新按下 → 确认单按（暂停/续播）；
        # 期间又来一次按下 → 停掉它 → 判定双击（取消队列）。
        self._single_timer = QTimer(self)
        self._single_timer.setSingleShot(True)
        self._single_timer.timeout.connect(self._confirm_single_click)

        self._long_press_timer = QTimer(self)
        self._long_press_timer.setSingleShot(True)
        self._long_press_timer.setTimerType(Qt.PreciseTimer)
        self._long_press_timer.timeout.connect(self._confirm_long_press)

        # 后台转发的原始空格事件 → 主线程三义判定（QueuedConnection，跨线程安全）
        self._raw_space.connect(self._on_raw_space)

        # pynput 全局监听器（后台线程），start() 时才建
        self._kbd_listener = None

    # ═══════════════════════════════════════════════════
    #  生命周期
    # ═══════════════════════════════════════════════════

    def start(self):
        """启动剪贴板轮询 + 悬停判定 + 全局键盘监听。pynput 不可用时降级为只轮询、不导入。"""
        self._timer.start(POLL_MS)
        self._hover_timer.start(HOVER_CHECK_MS)
        try:
            from pynput import keyboard
        except Exception as e:
            print(f'[CLIP] pynput 不可用，剪贴板导入与全局快捷键未启用: {e}')
            return
        # win32_event_filter：在事件送达前判断是否要吞掉这个键（仅 Windows 有效，
        # 正是本项目目标平台）。命中窗口的空格 → suppress_event() 吃掉、触发导入。
        self._kbd_listener = keyboard.Listener(
            on_press=None,
            win32_event_filter=self._win32_filter,
        )
        # suppress=False：默认放行所有键，只在 filter 里对命中的空格显式 suppress。
        self._kbd_listener.start()
        print('[KB] 统一键盘中枢已启用（剪贴板导入 + 空格三义 + ↑↓切歌）')

    def stop(self):
        self._timer.stop()
        self._hover_timer.stop()
        self._single_timer.stop()
        self._long_press_timer.stop()
        if self._kbd_listener is not None:
            try:
                self._kbd_listener.stop()
            except Exception:
                pass
            self._kbd_listener = None

    # ═══════════════════════════════════════════════════
    #  4a 新增：外部注入判定回调（main.py 接线）
    # ═══════════════════════════════════════════════════

    def set_pet_hover_check(self, callback):
        """注入"鼠标是否悬在桌宠上"的判定回调（主线程调）。
        callback: () -> bool，由主线程定时调用、把结果缓存到 _pet_hover 供后台读。"""
        self._pet_hover_check = callback

    def set_reader_active_check(self, callback):
        """注入"阅读器是否是当前活动窗口"的判定回调（主线程调）。"""
        self._reader_active_check = callback

    def set_reader_text_input_check(self, callback):
        self._reader_text_input_check = callback

    def _update_hover_active(self):
        """主线程定时器：算好"是否悬停/阅读器前台"并缓存，供后台线程读。"""
        if self._pet_hover_check:
            try:
                self._pet_hover = self._pet_hover_check()
            except Exception:
                self._pet_hover = False
        if self._reader_text_input_check:
            self._reader_text_input = self._reader_text_input_check()
        if self._reader_active_check:
            try:
                self._reader_active = self._reader_active_check()
            except Exception:
                self._reader_active = False

    # ═══════════════════════════════════════════════════
    #  剪贴板轮询（主线程，3b 不变）
    # ═══════════════════════════════════════════════════

    def _clip_signature(self):
        """给当前剪贴板内容算个轻量指纹，用于检测『变没变』。
        文本同时比较纯文本和 HTML；非文本用 MIME 类型列表兜底。"""
        try:
            md = self._clip.mimeData()
            if md.hasText():
                return ('text', md.text(), md.html() if md.hasHtml() else '')
            if md.hasImage():
                return ('image', id(md))   # 图片不取像素，仅标记『有图片』
            return ('other', tuple(md.formats()))
        except Exception:
            return ('none', None)

    def _poll_clipboard(self):
        """每 0.5s 检查剪贴板是否变化；变了就开 3 秒导入窗口。
        同时把内容缓存下来(主线程读 QClipboard)，供后台线程命中时直接取。"""
        sig = self._clip_signature()
        if sig != self._last_sig:
            self._last_sig = sig
            self._changed_at = time.time()
            self._consumed = False
            # print('[CLIP] 剪贴板变动，3 秒内按空格可导入')

    # ═══════════════════════════════════════════════════
    #  全局键盘过滤（pynput 后台线程，4a 升级为统一分流）
    # ═══════════════════════════════════════════════════

    def _in_import_window(self):
        """当前是否处于『剪贴板刚变过且未导入过』的 3 秒窗口内（3b 原逻辑）。
        只读几个基本类型字段，后台线程读安全（GIL 保证单个读取原子）。"""
        if self._consumed:
            return False
        if self._changed_at <= 0:
            return False
        return (time.time() - self._changed_at) <= IMPORT_WINDOW_SEC

    def _should_intercept(self):
        """当前是否应该拦截快捷键（优先级2：悬停桌宠或阅读器在前台，4a 新增）。
        只读主线程定时器缓存好的两个开关，后台线程安全。"""
        return self._pet_hover or self._reader_active

    def _ctrl_held(self):
        """当前 Ctrl 键是否按着（4b：Ctrl+↑/↓ 切记录、Ctrl+点击跳句用）。

        用 Win32 GetAsyncKeyState(VK_CONTROL) 实时查物理键态——比自己在钩子里
        跟踪 Ctrl 按下/抬起更省事、且不受焦点切换丢事件影响，后台线程调用安全。
        高位(0x8000)置 1 = 正按着。装不上/非 Windows → 返回 False（降级：Ctrl
        组合键当普通键处理，不至于崩）。"""
        try:
            import ctypes
            VK_CONTROL = 0x11
            return bool(ctypes.windll.user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
        except Exception:
            return False

    def _win32_filter(self, msg, data):
        """pynput 的 Windows 事件过滤器。★ 吞键靠 filter 里调 `suppress_event()`：

        读 pynput 源码(_win32.py / _base.py)确认真正的吞键机制——底层 Windows
        低级钩子 `SystemHook._handler` 里，只有回调【抛出 SuppressException】才
        `return 1` 阻止事件传给当前软件；否则一律 `CallNextHookEx` 放行。
        `suppress_event()` 正是抛这个异常。故命中窗口的空格必须调 suppress_event()，
        单纯 `return False` 【不吞键】（那只让 pynput 不 emit 给 on_press，底层照样放行）。

        4a 升级为按优先级分流（三层判定）：
          1. 空格 + 剪贴板 3 秒窗口？→ 走剪贴板导入（3b 原逻辑，最高优先级）
          2. (空格/↑/↓) + 悬停桌宠/阅读器前台？→ 走快捷键（4a 新增）
          3. 都不满足 → 放行（你在别的软件正常打字）

        msg: Windows 键盘消息类型（WM_KEYDOWN=256 / WM_SYSKEYDOWN=260 为按下）。
        data.vkCode: 虚拟键码，空格=32(VK_SPACE)、↑=38、↓=40。
        ★ 命中时【按下和抬起都要吞】：只吞按下、放行抬起的话，记事本/浏览器仍会收到
          一个「孤儿」空格抬起事件而误动作，故按下抬起两类消息一起吞。
        ★ suppress_event() 放在下面 try/except 【之外】调——SuppressException 是
          Exception 子类，若在 except Exception 里就被自己吞了，传不到底层钩子。"""
        WM_KEYDOWN = 0x0100
        WM_SYSKEYDOWN = 0x0104
        WM_KEYUP = 0x0101
        WM_SYSKEYUP = 0x0105
        VK_SPACE = 0x20
        VK_LEFT = 0x25
        VK_UP = 0x26
        VK_RIGHT = 0x27
        VK_DOWN = 0x28
        VK_F3 = 0x72
        DOWN_MSGS = (WM_KEYDOWN, WM_SYSKEYDOWN)
        UP_MSGS = (WM_KEYUP, WM_SYSKEYUP)
        hit = False
        try:
            vk = data.vkCode
            if vk == VK_F3 and msg in UP_MSGS and self._f3_is_down:
                self._f3_is_down = False
                hit = True
            elif vk == VK_F3 and msg == WM_KEYDOWN:
                hit = self._f3_is_down or not self._ocr_modifier_held()
                if hit and not self._f3_is_down:
                    self._f3_is_down = True
                    self.capture_ocr.emit()
            # ── 优先级1：剪贴板导入（3b 原逻辑，最高优先级）──
            # ⚠️ 进入条件必须【连】上 _in_import_window()/_suppress_up：否则空格按下
            #    只要匹配 vk==VK_SPACE 就吃掉这条 if 分支（哪怕不在导入窗口、里面啥也不做），
            #    后面优先级2 的 elif 永远轮不到 → 空格快捷键全失灵（↑↓ 不受影响因它不匹配空格）。
            elif vk == VK_SPACE and msg in DOWN_MSGS and (self._suppress_up or self._space_is_down):
                hit = True
            elif vk == VK_SPACE and msg in DOWN_MSGS and (
                not self._reader_text_input and self._in_import_window()
            ):
                self._consumed = True      # 本次变动只导入一次
                self._suppress_up = True    # 标记：配对的抬起也要吞
                self._fire_import()
                hit = True
            elif vk == VK_SPACE and msg in (WM_KEYUP, WM_SYSKEYUP) and self._suppress_up:
                # 抬起：刚吞过配对的导入按下，这次抬起也吞（防孤儿抬起误动作）
                self._suppress_up = False
                hit = True
            elif vk == VK_SPACE and msg in UP_MSGS and self._space_is_down:
                self._space_is_down = False
                self._raw_space.emit(False, time.monotonic())
                hit = True
            # ── 优先级2：快捷键（4a 新增：悬停桌宠或阅读器在前台）──
            elif self._should_intercept() and not self._reader_text_input:
                if vk == VK_SPACE and msg in (WM_KEYDOWN, WM_SYSKEYDOWN):
                    self._space_is_down = True
                    self._raw_space.emit(True, time.monotonic())
                    hit = True
                elif vk == VK_UP and msg in DOWN_MSGS:
                    # Ctrl+↑ → 切上一条记录；单 ↑ → 切上一句（4b/4a）
                    if self._ctrl_held():
                        self.switch_record_prev.emit()
                    else:
                        self.prev_bubble.emit()
                    hit = True
                elif vk == VK_UP and msg in UP_MSGS:
                    hit = True   # 抬起也吞，防孤儿
                elif vk == VK_DOWN and msg in DOWN_MSGS:
                    # Ctrl+↓ → 切下一条记录；单 ↓ → 切下一句
                    if self._ctrl_held():
                        self.switch_record_next.emit()
                    else:
                        self.next_bubble.emit()
                    hit = True
                elif vk == VK_DOWN and msg in UP_MSGS:
                    hit = True   # 抬起也吞，防孤儿
                # ── 4b：←/→ 翻页（仅阅读器前台、且没按 Ctrl）──
                # 只在阅读器前台拦（桌宠没有「页」的概念）；按住 Ctrl 时放行
                # （留给正文里 Ctrl+←/→ 之类，不与翻页抢键）。
                elif vk in (VK_LEFT, VK_RIGHT) and self._reader_active and not self._ctrl_held():
                    if msg in DOWN_MSGS:
                        if vk == VK_LEFT:
                            self.prev_page.emit()
                        else:
                            self.next_page.emit()
                    hit = True   # 按下发信号、抬起也吞（防孤儿），Ctrl 组合已在上行排除
        except Exception as e:
            print(f'[KB] 键盘过滤异常: {e}')
        # ★ 真正吞键：命中时调 suppress_event()，它抛 pynput 的 SuppressException，
        #   该异常一路传回底层 Windows 钩子(SystemHook._handler)被捕获后 return 1，
        #   系统才不把这个键传给当前软件。
        #   ⚠️ 三个坑（读 pynput 源码确认）：
        #   ① 单靠 filter 返回 False 【不吞键】——那只是不 emit 给 on_press，
        #      底层钩子仍 CallNextHookEx 放行给当前软件（记事本删字/浏览器翻页）。
        #   ② suppress_event() 必须放在 try/except 【之外】：SuppressException 是
        #      Exception 子类，若在上面的 except Exception 里就被吞了 → 传不到钩子。
        #   ③ 它在 keyboard.Listener 的 _HANDLED_EXCEPTIONS 里，故会被正常传播、
        #      不会误停监听器。
        if hit and self._kbd_listener is not None:
            self._kbd_listener.suppress_event()
        return True   # 未命中：放行（正常打字不受影响）

    def _ocr_modifier_held(self):
        import ctypes
        state = ctypes.windll.user32.GetAsyncKeyState
        return any(state(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C))

    def _fire_import(self):
        """命中导入窗口时读取主线程缓存的剪贴板快照。"""
        snapshot = self._last_sig
        if snapshot[0] == 'text':
            _, text, rich_html = snapshot
            if text and text.strip():
                self.import_text.emit(text, rich_html)
                return
        # 图片/文件/未知：走 OCR 占位提示（本阶段仅提示）
        self.import_image.emit()

    # ═══════════════════════════════════════════════════
    #  4a 空格三义判定（主线程，延迟确认长按方案）
    # ═══════════════════════════════════════════════════

    def _on_raw_space(self, is_down, ts):
        """主线程：收到后台转发的原始空格按下/抬起，做单按/双击/长按三义判定。

        延迟确认方案（用户选定）——按下先不动作，等确认才动，避免"跟手"方案里
        空闲时长按先从第一句重播的固有问题：
          - 按下：若单击确认定时器在跑（说明这是双击第二下）→ 停它 → double_click（取消）。
                  否则记下时刻，启动长按定时器。
          - 按住满两秒：发出 long_press，本次按键已处理。
          - 提前抬起：取消长按定时器，启动 400ms 单击确认定时器等双击。
          - 定时器到点没有第二下 → single_click（暂停/续播）。
        全在主线程、单线程状态机，无跨线程竞态。"""
        if is_down:
            # 双击第二下：单击确认定时器还在跑 → 取消它、判定双击
            if self._single_timer.isActive():
                self._single_timer.stop()
                self._press_ts = 0.0
                self.double_click.emit()
                return
            self._press_ts = ts
            self._long_press_timer.start(SPACE_LONG_PRESS_MS)
            return

        if self._press_ts <= 0:
            return
        self._long_press_timer.stop()
        hold_ms = (ts - self._press_ts) * 1000.0
        self._press_ts = 0.0
        if not self._should_intercept():
            return
        if hold_ms >= SPACE_LONG_PRESS_MS:
            self.long_press.emit()
        else:
            self._single_timer.start(SPACE_DOUBLE_CLICK_MS)

    def _confirm_long_press(self):
        if self._space_is_down and self._press_ts > 0:
            self._press_ts = 0.0
            self.long_press.emit()

    def _confirm_single_click(self):
        """单击确认定时器到点：400ms 内没有第二下按下 → 确认单按（暂停/续播）。"""
        self._press_ts = 0.0
        self.single_click.emit()
