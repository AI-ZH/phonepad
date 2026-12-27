"""触控手势识别：把手机端上报的原始触控点，翻译成鼠标动作。

设计要点
--------
* 识别逻辑全部放在电脑端：手机只负责上报 pointer 事件（down / move / up / cancel），
  这样手感参数只在一处维护，也方便写单元测试。
* 坐标是相对触控板区域的归一化值 0..1；时间一律用电脑端的 ``time.monotonic()``，
  不依赖手机时钟（手机和电脑的时钟不同步）。
* 动作以元组列表返回，由调用方交给后端执行：
    ("move", dx_px, dy_px)      相对移动光标（像素，浮点）
    ("click", button)           单击 left / right / middle
    ("press", button)           按下（拖拽开始）
    ("release", button)         松开（拖拽结束）
    ("scroll", dx, dy)          滚轮步数（整数，正数向上/向右）
    ("fx", name)                给手机端的震动反馈提示，不操作鼠标
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass


@dataclass
class GestureConfig:
    sensitivity: float = 1.0          # 光标增益：滑满整个触控板 ≈ 移动 sensitivity 个屏幕宽/高
    scroll_sensitivity: float = 1.0   # 滚动增益
    invert_scroll: bool = False       # 反转滚动方向（传统 Windows 滚轮方向）
    move_slop: float = 0.012          # 轻点时的抖动容差：位移超过它才真正开始移动光标
    tap_max_move: float = 0.03        # 超过这个位移就不再算轻点，也取消长按拖拽
    tap_max_duration: float = 0.40    # 单指轻点允许的最长按压时间（秒）
    long_press_delay: float = 0.45    # 长按多久进入拖拽（秒）
    multi_tap_max_move: float = 0.05  # 双指/三指轻点允许的最大质心位移
    multi_tap_max_duration: float = 0.45
    scroll_gain: float = 12.0         # 滑满整个触控板高度 ≈ 滚动 12 格滚轮


@dataclass
class _Pointer:
    pid: int
    x: float
    y: float
    start_x: float
    start_y: float
    start: float
    moved: float = 0.0


def apply_actions(backend, actions, on_fx=None) -> None:
    """把引擎产出的动作列表交给后端执行；fx 动作通过 on_fx 回调交给手机端。"""
    for act in actions:
        kind = act[0]
        if kind == "move":
            backend.move(act[1], act[2])
        elif kind == "click":
            backend.click(act[1])
        elif kind == "press":
            backend.press(act[1])
        elif kind == "release":
            backend.release(act[1])
        elif kind == "scroll":
            backend.scroll(act[1], act[2])
        elif kind == "fx" and on_fx is not None:
            on_fx(act[1])


class GestureEngine:
    """单连接一套的手势状态机。

    mode 取值：
      idle   没有触点
      single 一根手指（可能是轻点 / 移动 / 长按拖拽的候选）
      drag   长按后进入拖拽（左键按住，跟手移动）
      two    两根手指（滚动 / 双指轻点右键）；中途抬起一根后保持本模式、忽略剩余触点，
             等全部抬起再判定是否右键
      three  三根手指（轻点中键）；中途抬起同样等全部抬起再判定
    """

    def __init__(self, backend, screen_w, screen_h, config: GestureConfig | None = None):
        self.backend = backend
        self.w = float(screen_w)
        self.h = float(screen_h)
        self.cfg = config or GestureConfig()
        self.ptrs: dict[int, _Pointer] = {}
        self.mode = "idle"
        self._primary = None
        self._drag_button = None
        self._long_deadline = None
        self._emitting = False
        self._pend_x = 0.0
        self._pend_y = 0.0
        self._group_start = 0.0
        self._group_moved = 0.0
        self._cx = 0.0
        self._cy = 0.0
        self._sacc_x = 0.0
        self._sacc_y = 0.0

    # ------------------------------------------------------------------ 工具
    def _centroid(self):
        pts = list(self.ptrs.values())
        n = len(pts)
        return (sum(p.x for p in pts) / n, sum(p.y for p in pts) / n)

    def _reset(self):
        self.ptrs.clear()
        self.mode = "idle"
        self._primary = None
        self._drag_button = None
        self._long_deadline = None
        self._emitting = False
        self._pend_x = 0.0
        self._pend_y = 0.0
        self._sacc_x = 0.0
        self._sacc_y = 0.0

    def _begin_group(self, now):
        self._long_deadline = None
        self._group_start = now
        self._group_moved = 0.0
        self._cx, self._cy = self._centroid()
        self._sacc_x = 0.0
        self._sacc_y = 0.0

    @property
    def next_deadline(self):
        """下一次需要调用 tick() 的时间（monotonic 秒）；没有则返回 None。"""
        return self._long_deadline if self.mode == "single" else None

    # ------------------------------------------------------------------ 事件
    def down(self, pid, x, y, now=None):
        now = time.monotonic() if now is None else now
        self.ptrs[pid] = _Pointer(pid, x, y, x, y, now)
        n = len(self.ptrs)
        if self.mode == "drag":
            # 拖拽过程中多出来的手指一律忽略，拖拽始终由主触点控制
            return []
        if n == 1:
            self.mode = "single"
            self._primary = pid
            self._long_deadline = now + self.cfg.long_press_delay
            self._emitting = False
            self._pend_x = 0.0
            self._pend_y = 0.0
            return []
        if n == 2:
            self.mode = "two"
            self._begin_group(now)
            return []
        if n == 3:
            self.mode = "three"
            self._begin_group(now)
            return []
        return []

    def move(self, pid, x, y, now=None):
        p = self.ptrs.get(pid)
        if p is None:
            return []
        dx = x - p.x
        dy = y - p.y
        if dx == 0.0 and dy == 0.0:
            return []
        p.x = x
        p.y = y

        if self.mode == "drag":
            if pid != self._primary:
                return []
            return [("move", dx * self.w * self.cfg.sensitivity, dy * self.h * self.cfg.sensitivity)]
        if self.mode == "single":
            if pid != self._primary:
                return []
            return self._single_move(p, dx, dy)
        if self.mode == "two":
            if len(self.ptrs) != 2:
                return []
            cx, cy = self._centroid()
            ddx = cx - self._cx
            ddy = cy - self._cy
            self._cx, self._cy = cx, cy
            self._group_moved += abs(ddx) + abs(ddy)
            return self._scroll(ddx, ddy)
        if self.mode == "three":
            if len(self.ptrs) != 3:
                return []
            cx, cy = self._centroid()
            self._group_moved += abs(cx - self._cx) + abs(cy - self._cy)
            self._cx, self._cy = cx, cy
            return []
        return []

    def up(self, pid, now=None):
        now = time.monotonic() if now is None else now
        p = self.ptrs.pop(pid, None)
        if p is None:
            return []
        cfg = self.cfg

        if self.mode == "drag":
            if pid != self._primary:
                return []
            btn = self._drag_button
            self._reset()
            return [("release", btn), ("fx", "drop")]

        if self.mode == "single":
            if pid != self._primary:
                return []
            dur = now - p.start
            is_tap = p.moved <= cfg.tap_max_move and dur <= cfg.tap_max_duration
            self._reset()
            return [("click", "left"), ("fx", "left")] if is_tap else []

        if self.mode == "two":
            if self.ptrs:
                return []  # 还剩一根手指，等它抬起再判定是否右键
            dur = now - self._group_start
            is_tap = self._group_moved <= cfg.multi_tap_max_move and dur <= cfg.multi_tap_max_duration
            self._reset()
            return [("click", "right"), ("fx", "right")] if is_tap else []

        if self.mode == "three":
            if self.ptrs:
                return []
            dur = now - self._group_start
            is_tap = self._group_moved <= cfg.multi_tap_max_move and dur <= cfg.multi_tap_max_duration
            self._reset()
            return [("click", "middle"), ("fx", "middle")] if is_tap else []
        return []

    def tick(self, now=None):
        """定时检查长按：手指按住不动超过 long_press_delay 就进入拖拽（按下左键）。"""
        now = time.monotonic() if now is None else now
        dl = self._long_deadline
        if self.mode != "single" or dl is None or now < dl:
            return []
        self._long_deadline = None
        p = self.ptrs.get(self._primary)
        if p is None or p.moved > self.cfg.tap_max_move:
            return []
        self.mode = "drag"
        self._drag_button = "left"
        self._emitting = True
        self._pend_x = 0.0
        self._pend_y = 0.0
        return [("press", "left"), ("fx", "drag")]

    def cancel(self, pid=None, now=None):
        """取消触点。

        * ``pid`` 为 None：连接断开 / 页面切走时调用，释放按住的键并清空全部状态。
        * 指定 ``pid``：系统取消了这一根手指（pointercancel），不触发点击。
        """
        if pid is None:
            acts = []
            if self.mode == "drag" and self._drag_button:
                acts.append(("release", self._drag_button))
            self._reset()
            return acts
        p = self.ptrs.pop(pid, None)
        if p is None:
            return []
        if self.mode == "drag":
            if pid != self._primary:
                return []
            btn = self._drag_button
            self._reset()
            return [("release", btn)]
        if self.mode == "single":
            if pid == self._primary:
                self._reset()
            return []
        if self.mode in ("two", "three"):
            if not self.ptrs:
                self._reset()
            return []
        return []

    # ------------------------------------------------------------------ 内部
    def _single_move(self, p, dx, dy):
        cfg = self.cfg
        p.moved += math.hypot(dx, dy)
        px = dx * self.w * cfg.sensitivity
        py = dy * self.h * cfg.sensitivity
        if self._long_deadline is not None and p.moved > cfg.tap_max_move:
            # 手指动了，不再算长按
            self._long_deadline = None
        if self._emitting:
            return [("move", px, py)]
        # 还没超过抖动容差：先攒着，避免轻点时光标乱抖；超过后一次性补上
        self._pend_x += px
        self._pend_y += py
        if p.moved > cfg.move_slop:
            self._emitting = True
            out = [("move", self._pend_x, self._pend_y)]
            self._pend_x = 0.0
            self._pend_y = 0.0
            return out
        return []

    def _scroll(self, ddx, ddy):
        cfg = self.cfg
        k = cfg.scroll_gain * cfg.scroll_sensitivity
        sign = -1.0 if cfg.invert_scroll else 1.0
        # 自然滚动：两指往上划 → 内容往上走（看下面的内容）→ 滚轮向下（负值）
        self._sacc_y += ddy * k * sign
        # 自然滚动：两指往右划 → 内容往右走 → 滚轮向左（负值）
        self._sacc_x += -ddx * k * sign
        out = []
        ix = int(self._sacc_x)
        iy = int(self._sacc_y)
        if ix:
            self._sacc_x -= ix
            out.append(("scroll", ix, 0))
        if iy:
            self._sacc_y -= iy
            out.append(("scroll", 0, iy))
        return out