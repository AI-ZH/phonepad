"""UinputBackend（Linux uinput 虚拟鼠标键盘，Wayland 兼容）纯逻辑测试。

不依赖 /dev/uinput：用 FakeUI 记录底层写入的 (type, code, value) 事件。
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backends  # noqa: E402
import phonepad  # noqa: E402
from backends import (  # noqa: E402
    BTN_LEFT, BTN_MIDDLE, BTN_RIGHT, EV_KEY, EV_REL, EV_SYN, KEY_LEFTSHIFT,
    REL_HWHEEL, REL_WHEEL, REL_X, REL_Y, SYN_REPORT, UinputBackend,
    linux_session_type,
)


class FakeUI:
    def __init__(self):
        self.events = []
        self.closed = False

    def write(self, etype, code, value):
        self.events.append((etype, code, value))

    def close(self):
        self.closed = True

    def keys(self):
        return [(c, v) for t, c, v in self.events if t == EV_KEY]

    def syns(self):
        return [e for e in self.events if e == (EV_SYN, SYN_REPORT, 0)]


def make_backend():
    ui = FakeUI()
    be = UinputBackend(screen=(1920, 1080), ui_factory=lambda: ui)
    return be, ui


class UinputMouseTest(unittest.TestCase):
    def test_move_accumulates_floats(self):
        be, ui = make_backend()
        be.move(3.5, 2.2)
        self.assertEqual(ui.events, [(EV_REL, REL_X, 3), (EV_REL, REL_Y, 2), (EV_SYN, SYN_REPORT, 0)])
        ui.events.clear()
        be.move(3.5, 2.2)  # 累计 4.0 / 2.4
        self.assertEqual(ui.events, [(EV_REL, REL_X, 4), (EV_REL, REL_Y, 2), (EV_SYN, SYN_REPORT, 0)])
        ui.events.clear()
        be.move(0.1, 0.1)  # 不足 1 像素时不发事件
        self.assertEqual(ui.events, [])

    def test_move_only_one_axis(self):
        be, ui = make_backend()
        be.move(-5, 0)
        self.assertEqual(ui.events, [(EV_REL, REL_X, -5), (EV_SYN, SYN_REPORT, 0)])

    def test_buttons(self):
        be, ui = make_backend()
        be.click("left")
        self.assertEqual(ui.keys(), [(BTN_LEFT, 1), (BTN_LEFT, 0)])
        ui.events.clear()
        be.press("right")
        be.release("right")
        be.click("middle")
        self.assertEqual(
            ui.keys(),
            [(BTN_RIGHT, 1), (BTN_RIGHT, 0), (BTN_MIDDLE, 1), (BTN_MIDDLE, 0)],
        )

    def test_scroll(self):
        be, ui = make_backend()
        be.scroll(0, 2)
        self.assertEqual(ui.events, [(EV_REL, REL_WHEEL, 2), (EV_SYN, SYN_REPORT, 0)])
        ui.events.clear()
        be.scroll(-1, 0)
        self.assertEqual(ui.events, [(EV_REL, REL_HWHEEL, -1), (EV_SYN, SYN_REPORT, 0)])
        ui.events.clear()
        be.scroll(0, 0)
        self.assertEqual(ui.events, [])

    def test_close(self):
        be, ui = make_backend()
        be.close()
        self.assertTrue(ui.closed)


class UinputKeyboardTest(unittest.TestCase):
    def test_combo_ctrl_c(self):
        be, ui = make_backend()
        be.key(["ctrl", "c"])
        self.assertEqual(
            ui.events,
            [
                (EV_KEY, 29, 1), (EV_KEY, 46, 1), (EV_SYN, SYN_REPORT, 0),
                (EV_KEY, 46, 0), (EV_KEY, 29, 0), (EV_SYN, SYN_REPORT, 0),
            ],
        )

    def test_uppercase_adds_shift(self):
        be, ui = make_backend()
        be.key(["A"])
        self.assertEqual(ui.keys(), [(KEY_LEFTSHIFT, 1), (30, 1), (30, 0), (KEY_LEFTSHIFT, 0)])

    def test_shifted_symbol(self):
        be, ui = make_backend()
        be.key(["?"])
        self.assertEqual(ui.keys(), [(KEY_LEFTSHIFT, 1), (53, 1), (53, 0), (KEY_LEFTSHIFT, 0)])

    def test_explicit_shift_not_duplicated(self):
        be, ui = make_backend()
        be.key(["shift", "tab"])
        self.assertEqual(ui.keys(), [(KEY_LEFTSHIFT, 1), (15, 1), (15, 0), (KEY_LEFTSHIFT, 0)])

    def test_special_keys(self):
        for name, code in (("enter", 28), ("esc", 1), ("up", 103), ("f5", 63),
                           ("media_play_pause", 164), ("win", 125), ("cmd", 125)):
            be, ui = make_backend()
            be.key([name])
            self.assertEqual(ui.keys(), [(code, 1), (code, 0)], name)

    def test_unknown_key_ignored(self):
        be, ui = make_backend()
        be.key(["不存在的键", ""])
        self.assertEqual(ui.events, [])

    def test_type_text_ascii(self):
        be, ui = make_backend()
        be.type_text("Hi!\n")
        # H(shift+35) i(23) !(shift+2) enter(28)
        press_release = []
        down = {}
        for etype, code, val in ui.events:
            if etype != EV_KEY:
                continue
            if val == 1:
                down[code] = True
                press_release.append(("down", code))
            else:
                press_release.append(("up", code))
        self.assertIn(("down", KEY_LEFTSHIFT), press_release)
        self.assertIn(("down", 35), press_release)   # h
        self.assertIn(("down", 23), press_release)   # i
        self.assertIn(("down", 2), press_release)    # 1 -> '!'
        self.assertIn(("down", 28), press_release)   # enter
        self.assertTrue(all(k in down for k in (KEY_LEFTSHIFT, 35, 23, 2, 28)))
        self.assertEqual(len(ui.syns()), 8)  # 每个字符 2 次 SYN（H、i、!、换行共 4 个按键组）

    def test_non_ascii_without_clipboard_does_not_crash(self):
        be, ui = make_backend()
        with mock.patch.object(backends.shutil, "which", return_value=None), \
                mock.patch.object(backends, "_pyperclip", None), \
                mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": ""}, clear=False):
            be.type_text("你好")
        self.assertEqual(ui.events, [])

    def test_non_ascii_pastes_via_wl_copy(self):
        be, ui = make_backend()
        with mock.patch.object(backends.shutil, "which", return_value="/usr/bin/wl-copy"), \
                mock.patch.object(backends, "_wl_paste", return_value=None), \
                mock.patch.object(backends, "_wl_copy", return_value=True) as copy, \
                mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=False):
            be.type_text("你好")
        copy.assert_called_once_with("你好")
        self.assertEqual(ui.keys(), [(29, 1), (47, 1), (47, 0), (29, 0)])  # ctrl + v


class SessionAndBackendSelectTest(unittest.TestCase):
    def test_session_type(self):
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0", "XDG_SESSION_TYPE": ""}, clear=True):
            self.assertEqual(linux_session_type(), "wayland")
        with mock.patch.dict(os.environ, {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}, clear=True):
            self.assertEqual(linux_session_type(), "x11")
        with mock.patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland"}, clear=True):
            self.assertEqual(linux_session_type(), "wayland")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(linux_session_type(), "unknown")

    def test_screen_size_env(self):
        with mock.patch.dict(os.environ, {"PHONEPAD_SCREEN": "1280x720"}, clear=False):
            self.assertEqual(backends._query_screen_size(), (1280, 720))

    def _args(self, *extra):
        return phonepad.build_parser().parse_args(["--no-qr", *extra])

    def test_auto_wayland_picks_uinput(self):
        fake = object()
        with mock.patch.object(backends, "linux_session_type", return_value="wayland"), \
                mock.patch.object(backends, "UinputBackend", return_value=fake) as ub:
            backend, err = phonepad._make_backend(self._args())
        self.assertIs(backend, fake)
        self.assertIsNone(err)
        ub.assert_called_once()

    def test_auto_wayland_uinput_failure_gives_hint(self):
        with mock.patch.object(backends, "linux_session_type", return_value="wayland"), \
                mock.patch.object(backends, "UinputBackend", side_effect=RuntimeError("/dev/uinput 没有写权限")):
            backend, err = phonepad._make_backend(self._args())
        self.assertIsNone(backend)
        self.assertIn("uinput", err)
        self.assertIn("/dev/uinput", err)

    def test_auto_x11_prefers_pynput(self):
        fake = object()
        with mock.patch.object(backends, "linux_session_type", return_value="x11"), \
                mock.patch.object(phonepad, "PynputBackend", return_value=fake) as pb:
            backend, err = phonepad._make_backend(self._args())
        self.assertIs(backend, fake)
        self.assertIsNone(err)
        pb.assert_called_once()

    def test_force_uinput(self):
        fake = object()
        with mock.patch.object(backends, "linux_session_type", return_value="x11"), \
                mock.patch.object(backends, "UinputBackend", return_value=fake):
            backend, err = phonepad._make_backend(self._args("--backend", "uinput"))
        self.assertIs(backend, fake)
        self.assertIsNone(err)

    def test_dry_run(self):
        with mock.patch.object(backends, "UinputBackend", side_effect=AssertionError("不应调用")):
            backend, err = phonepad._make_backend(phonepad.build_parser().parse_args(["--dry-run"]))
        self.assertEqual(backend.name, "dry-run")
        self.assertIsNone(err)


if __name__ == "__main__":
    unittest.main()