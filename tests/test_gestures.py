"""手势状态机单元测试：python -m unittest discover -s tests -v"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backends import DryRunBackend  # noqa: E402
from gestures import GestureConfig, GestureEngine, apply_actions  # noqa: E402

W, H = 1920, 1080


def make_engine(**cfg):
    backend = DryRunBackend(screen=(W, H))
    eng = GestureEngine(backend, W, H, GestureConfig(**cfg) if cfg else GestureConfig())
    return eng, backend


def run(engine, backend, events):
    """按顺序执行事件并返回全部动作（含 fx）。"""
    out = []
    for ev in events:
        kind = ev[0]
        if kind == "down":
            acts = engine.down(ev[1], ev[2], ev[3], ev[4])
        elif kind == "move":
            acts = engine.move(ev[1], ev[2], ev[3], ev[4])
        elif kind == "up":
            acts = engine.up(ev[1], ev[4])
        elif kind == "tick":
            acts = engine.tick(ev[1])
        elif kind == "cancel":
            acts = engine.cancel(ev[1])
        else:
            raise ValueError(kind)
        out.extend(acts)
        apply_actions(backend, acts)
    return out


def kinds(actions):
    return [a[0] for a in actions]


class TapTest(unittest.TestCase):
    def test_tap_is_left_click_without_cursor_jitter(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.50, 0.50, 0.000),
            ("move", 1, 0.502, 0.501, 0.040),   # 轻点时的轻微抖动
            ("up", 1, 0.502, 0.501, 0.090),
        ])
        self.assertEqual(kinds(acts), ["click", "fx"])
        self.assertEqual(acts[0], ("click", "left"))
        # 抖动被容差吃掉，光标不应移动
        self.assertEqual(backend.events, [("click", "left")])

    def test_long_hold_without_drag_still_clicks(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.5, 0.5, 0.0),
            ("up", 1, 0.5, 0.5, 0.25),
        ])
        self.assertEqual(kinds(acts), ["click", "fx"])

    def test_slow_hold_past_tap_limit_without_tick_does_not_click(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.5, 0.5, 0.0),
            ("up", 1, 0.5, 0.5, 0.42),   # 介于 tap_max_duration(.40) 和 long_press_delay(.45) 之间
        ])
        self.assertEqual(acts, [])


class MoveTest(unittest.TestCase):
    def test_swipe_moves_cursor_proportionally(self):
        eng, backend = make_engine()
        # 在 pad 上向右滑 0.1、向下滑 0.05（归一化），灵敏度 1.0
        acts = run(eng, backend, [
            ("down", 1, 0.20, 0.20, 0.000),
            ("move", 1, 0.23, 0.21, 0.020),
            ("move", 1, 0.26, 0.22, 0.040),
            ("move", 1, 0.30, 0.25, 0.080),
            ("up", 1, 0.30, 0.25, 0.120),
        ])
        moves = [a for a in acts if a[0] == "move"]
        self.assertTrue(moves)
        dx = sum(m[1] for m in moves)
        dy = sum(m[2] for m in moves)
        self.assertAlmostEqual(dx, 0.10 * W, delta=0.01)
        self.assertAlmostEqual(dy, 0.05 * H, delta=0.01)
        self.assertNotIn("click", kinds(acts))
        # 滑动的总像素位移与后端记录一致
        self.assertAlmostEqual(sum(e[1] for e in backend.events if e[0] == "move"), round(dx), delta=1)

    def test_sensitivity_scales_movement(self):
        eng1, b1 = make_engine(sensitivity=1.0)
        eng2, b2 = make_engine(sensitivity=2.0)
        for eng, b in ((eng1, b1), (eng2, b2)):
            run(eng, b, [
                ("down", 1, 0.2, 0.2, 0.0),
                ("move", 1, 0.3, 0.2, 0.05),
                ("up", 1, 0.3, 0.2, 0.1),
            ])
        dx1 = sum(e[1] for e in b1.events if e[0] == "move")
        dx2 = sum(e[1] for e in b2.events if e[0] == "move")
        self.assertAlmostEqual(dx2, dx1 * 2, delta=2)

    def test_small_slop_move_is_ignored(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.5, 0.5, 0.0),
            ("move", 1, 0.505, 0.5, 0.02),   # 0.005 < move_slop(0.012)
            ("up", 1, 0.505, 0.5, 0.05),
        ])
        self.assertNotIn("move", kinds(acts))
        self.assertIn("click", kinds(acts))


class DragTest(unittest.TestCase):
    def test_long_press_then_move_is_drag(self):
        eng, backend = make_engine()
        run(eng, backend, [("down", 1, 0.5, 0.5, 0.0)])
        self.assertAlmostEqual(eng.next_deadline, 0.45, places=6)
        acts = run(eng, backend, [
            ("tick", 0.30),                  # 还没到，不触发
            ("tick", 0.46),                  # 到点 → 按下左键进入拖拽
            ("move", 1, 0.55, 0.5, 0.60),    # 拖拽中向右移动 0.05
            ("up", 1, 0.55, 0.5, 0.70),      # 松手 → 释放左键，不产生 click
        ])
        self.assertEqual(
            kinds(acts),
            ["press", "fx", "move", "release", "fx"],
        )
        self.assertEqual(acts[0], ("press", "left"))
        self.assertAlmostEqual(acts[2][1], 0.05 * W, delta=0.01)
        self.assertEqual(backend.pressed, set())

    def test_tick_after_move_does_not_start_drag(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.5, 0.5, 0.0),
            ("move", 1, 0.56, 0.5, 0.10),    # 移动超过 tap_max_move，取消长按
            ("tick", 0.60),
            ("move", 1, 0.60, 0.5, 0.70),
            ("up", 1, 0.60, 0.5, 0.80),
        ])
        self.assertNotIn("press", kinds(acts))
        self.assertNotIn("click", kinds(acts))
        self.assertIsNone(eng.next_deadline)

    def test_extra_finger_during_drag_is_ignored(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.5, 0.5, 0.0),
            ("tick", 0.5),
            ("down", 2, 0.3, 0.3, 0.55),     # 拖拽中第二根手指
            ("move", 2, 0.1, 0.6, 0.60),     # 忽略
            ("move", 1, 0.52, 0.5, 0.62),    # 主触点继续拖
            ("up", 2, 0.1, 0.6, 0.63),       # 忽略
            ("up", 1, 0.52, 0.5, 0.65),
        ])
        self.assertEqual(kinds(acts), ["press", "fx", "move", "release", "fx"])
        self.assertAlmostEqual(acts[2][1], 0.02 * W, delta=0.01)

    def test_disconnect_while_dragging_releases_button(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.5, 0.5, 0.0),
            ("tick", 0.5),
        ])
        rel = eng.cancel()
        self.assertEqual(rel, [("release", "left")])
        self.assertEqual(eng.mode, "idle")
        self.assertEqual(eng.ptrs, {})


class ScrollTest(unittest.TestCase):
    def _two_finger_moves(self, eng, backend, dy, steps=10, t0=0.0):
        events = [("down", 1, 0.4, 0.6, t0), ("down", 2, 0.6, 0.6, t0 + 0.01)]
        for i in range(1, steps + 1):
            y = 0.6 + dy * i / steps
            events.append(("move", 1, 0.4, y, t0 + 0.02 + i * 0.01))
            events.append(("move", 2, 0.6, y, t0 + 0.025 + i * 0.01))
        events.append(("up", 1, 0.4, 0.6 + dy, t0 + 0.20))
        events.append(("up", 2, 0.6, 0.6 + dy, t0 + 0.21))
        return run(eng, backend, events)

    def test_two_finger_swipe_up_scrolls_down(self):
        eng, backend = make_engine()
        acts = self._two_finger_moves(eng, backend, dy=-0.25)
        scrolls = [a for a in acts if a[0] == "scroll"]
        self.assertTrue(scrolls)
        total = sum(a[2] for a in scrolls)
        # 自然滚动：双指上划 → 滚轮向下（负）
        self.assertAlmostEqual(total, -0.25 * 12.0, delta=1)
        self.assertNotIn("click", kinds(acts))
        self.assertNotIn("move", kinds(acts))

    def test_two_finger_swipe_down_scrolls_up(self):
        eng, backend = make_engine()
        acts = self._two_finger_moves(eng, backend, dy=0.25)
        total = sum(a[2] for a in acts if a[0] == "scroll")
        self.assertAlmostEqual(total, 0.25 * 12.0, delta=1)

    def test_invert_scroll_flips_direction(self):
        eng, backend = make_engine(invert_scroll=True)
        acts = self._two_finger_moves(eng, backend, dy=-0.25)
        total = sum(a[2] for a in acts if a[0] == "scroll")
        self.assertAlmostEqual(total, 0.25 * 12.0, delta=1)

    def test_two_finger_tap_is_right_click(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.40, 0.50, 0.00),
            ("down", 2, 0.60, 0.50, 0.02),
            ("up", 1, 0.40, 0.50, 0.10),
            ("up", 2, 0.60, 0.50, 0.12),
        ])
        self.assertEqual(acts[0], ("click", "right"))
        self.assertEqual(kinds(acts), ["click", "fx"])

    def test_lifting_one_finger_mid_scroll_does_not_click(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.4, 0.5, 0.0),
            ("down", 2, 0.6, 0.5, 0.01),
            ("move", 1, 0.4, 0.6, 0.05),
            ("move", 2, 0.6, 0.6, 0.05),
            ("up", 1, 0.4, 0.6, 0.10),       # 抬起一根
            ("move", 2, 0.6, 0.9, 0.12),     # 剩余手指乱动应被忽略
            ("up", 2, 0.6, 0.9, 0.15),
        ])
        self.assertNotIn("click", kinds(acts))
        self.assertEqual(eng.mode, "idle")

    def test_three_finger_tap_is_middle_click(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.30, 0.50, 0.00),
            ("down", 2, 0.50, 0.50, 0.01),
            ("down", 3, 0.70, 0.50, 0.02),
            ("up", 1, 0.30, 0.50, 0.10),
            ("up", 2, 0.50, 0.50, 0.11),
            ("up", 3, 0.70, 0.50, 0.12),
        ])
        self.assertEqual(acts[0], ("click", "middle"))
        self.assertEqual(kinds(acts), ["click", "fx"])

    def test_three_finger_tap_after_third_finger_lands_late_is_ignored(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.3, 0.5, 0.0),
            ("up", 1, 0.3, 0.5, 0.05),       # 已经完成一次左键轻点
            ("down", 2, 0.5, 0.5, 0.10),
            ("down", 3, 0.7, 0.5, 0.11),
            ("up", 2, 0.5, 0.5, 0.20),
            ("up", 3, 0.7, 0.5, 0.21),
        ])
        self.assertEqual([a for a in acts if a[0] == "click"], [("click", "left"), ("click", "right")])


class CancelTest(unittest.TestCase):
    def test_pointer_cancel_does_not_click(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.5, 0.5, 0.0),
            ("cancel", 1),
        ])
        self.assertEqual(acts, [])
        self.assertEqual(eng.mode, "idle")

    def test_pointer_cancel_during_drag_releases(self):
        eng, backend = make_engine()
        acts = run(eng, backend, [
            ("down", 1, 0.5, 0.5, 0.0),
            ("tick", 0.5),
            ("cancel", 1),
        ])
        self.assertEqual(kinds(acts), ["press", "fx", "release"])
        self.assertEqual(eng.mode, "idle")

    def test_unknown_pointer_events_are_ignored(self):
        eng, backend = make_engine()
        self.assertEqual(eng.move(99, 0.1, 0.1), [])
        self.assertEqual(eng.up(99), [])
        self.assertEqual(eng.cancel(99), [])


if __name__ == "__main__":
    unittest.main()