"""文本输入一致性测试：Windows 中文输入法干扰 / Linux 输入法组词规避。"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backends  # noqa: E402
from backends import (  # noqa: E402
    EV_KEY, UinputBackend, WIN_KEYEVENTF_KEYUP, WIN_KEYEVENTF_UNICODE,
    WIN_VK_RETURN, WIN_VK_TAB, _linux_ime_active, _win_send_unicode,
    _win_unicode_events,
)


class WinUnicodeEventsTest(unittest.TestCase):
    def test_ascii_text_uses_unicode_packets_in_exact_order(self):
        events = _win_unicode_events("hhhhh123")
        self.assertEqual(len(events), 16)
        chars = [events[i][1] for i in range(0, len(events), 2)]
        self.assertEqual(chars, [ord(c) for c in "hhhhh123"])
        for i in range(0, len(events), 2):
            down, up = events[i], events[i + 1]
            self.assertEqual(down, (0, ord("hhhhh123"[i // 2]), WIN_KEYEVENTF_UNICODE))
            self.assertEqual(up, (0, ord("hhhhh123"[i // 2]), WIN_KEYEVENTF_UNICODE | WIN_KEYEVENTF_KEYUP))

    def test_chinese_and_punctuation(self):
        events = _win_unicode_events("你好a1!")
        chars = [events[i][1] for i in range(0, len(events), 2)]
        self.assertEqual(chars, [ord(c) for c in "你好a1!"])

    def test_newline_tab_and_crlf(self):
        events = _win_unicode_events("a\r\n\tb")
        kinds = []
        for vk, scan, flags in events:
            if vk == WIN_VK_RETURN:
                kinds.append("enter" if flags == 0 else "enter-up")
            elif vk == WIN_VK_TAB:
                kinds.append("tab" if flags == 0 else "tab-up")
            elif flags == WIN_KEYEVENTF_UNICODE:
                kinds.append(chr(scan))
        self.assertEqual(kinds, ["a", "enter", "enter-up", "tab", "tab-up", "b"])

    def test_non_bmp_returns_none(self):
        self.assertIsNone(_win_unicode_events("hi 😀"))

    def test_empty(self):
        self.assertEqual(_win_unicode_events(""), [])

    def test_send_unicode_noop_on_non_windows(self):
        if sys.platform != "win32":
            self.assertIsNone(_win_send_unicode("abc"))


class PynputTypeTextTest(unittest.TestCase):
    def _backend(self, paste_ok=True):
        be = object.__new__(backends.PynputBackend)
        be._paste = mock.Mock(return_value=paste_ok)
        be._type_ascii = mock.Mock()
        return be

    def test_windows_string_goes_through_clipboard_paste(self):
        be = self._backend(paste_ok=True)
        with mock.patch.object(sys, "platform", "win32"):
            be.type_text("hhhhh123")
        be._paste.assert_called_once_with("hhhhh123")
        be._type_ascii.assert_not_called()

    def test_windows_chinese_also_pastes(self):
        be = self._backend(paste_ok=True)
        with mock.patch.object(sys, "platform", "win32"):
            be.type_text("你好 PhonePad 123")
        be._paste.assert_called_once_with("你好 PhonePad 123")
        be._type_ascii.assert_not_called()

    def test_windows_falls_back_to_unicode_sendinput(self):
        be = self._backend(paste_ok=False)
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(backends, "_win_send_unicode", return_value=12) as send:
            be.type_text("hhhhh123")
        send.assert_called_once_with("hhhhh123")
        be._type_ascii.assert_not_called()

    def test_windows_last_resort_type_ascii(self):
        be = self._backend(paste_ok=False)
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(backends, "_win_send_unicode", return_value=None):
            be.type_text("abc")
        be._type_ascii.assert_called_once_with("abc")

    def test_windows_empty_noop(self):
        be = self._backend()
        with mock.patch.object(sys, "platform", "win32"):
            be.type_text("")
        be._paste.assert_not_called()

    def test_linux_ime_active_uses_paste_for_ascii(self):
        be = self._backend(paste_ok=True)
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(backends, "_linux_ime_active", return_value=True):
            be.type_text("hhhhh123")
        be._paste.assert_called_once_with("hhhhh123")
        be._type_ascii.assert_not_called()

    def test_linux_ime_inactive_types_ascii_directly(self):
        be = self._backend(paste_ok=True)
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(backends, "_linux_ime_active", return_value=False):
            be.type_text("hh123")
        be._type_ascii.assert_called_once_with("hh123")
        be._paste.assert_not_called()

    def test_linux_x11_non_ascii_still_pastes(self):
        be = self._backend(paste_ok=True)
        with mock.patch.object(sys, "platform", "linux"):
            be.type_text("你好")
        be._paste.assert_called_once_with("你好")
        be._type_ascii.assert_not_called()


class UinputImeSafetyTest(unittest.TestCase):
    def _backend(self):
        class FakeUI:
            def __init__(self):
                self.events = []

            def write(self, etype, code, value):
                self.events.append((etype, code, value))

            def close(self):
                pass

        ui = FakeUI()
        be = UinputBackend(screen=(1920, 1080), ui_factory=lambda: ui)
        be._paste = mock.Mock(return_value=True)
        return be, ui

    def test_ime_active_ascii_uses_paste_not_keycodes(self):
        be, ui = self._backend()
        with mock.patch.object(backends, "_linux_ime_active", return_value=True):
            be.type_text("hhhhh123")
        be._paste.assert_called_once_with("hhhhh123")
        self.assertEqual(ui.events, [])

    def test_ime_inactive_ascii_still_uses_keycodes(self):
        be, ui = self._backend()
        with mock.patch.object(backends, "_linux_ime_active", return_value=False):
            be.type_text("ab")
        be._paste.assert_not_called()
        keys = [(c, v) for t, c, v in ui.events if t == EV_KEY]
        # a=30 b=48
        self.assertEqual(keys, [(30, 1), (30, 0), (48, 1), (48, 0)])


class LinuxImeDetectTest(unittest.TestCase):
    def test_fcitx5_active_state(self):
        with mock.patch.object(backends.shutil, "which", side_effect=lambda n: "/usr/bin/fcitx5-remote" if n == "fcitx5-remote" else None), \
                mock.patch.object(backends.subprocess, "run") as run:
            run.return_value = mock.Mock(stdout="2\n")
            self.assertTrue(_linux_ime_active())
            run.return_value = mock.Mock(stdout="1\n")
            self.assertFalse(_linux_ime_active())

    def test_ibus_engine(self):
        with mock.patch.object(backends.shutil, "which", side_effect=lambda n: "/usr/bin/ibus" if n == "ibus" else None), \
                mock.patch.object(backends.subprocess, "run") as run:
            run.return_value = mock.Mock(stdout="libpinyin\n")
            self.assertTrue(_linux_ime_active())
            run.return_value = mock.Mock(stdout="xkb:us::eng\n")
            self.assertFalse(_linux_ime_active())

    def test_no_ime_tools_returns_false(self):
        with mock.patch.object(backends.shutil, "which", return_value=None):
            self.assertFalse(_linux_ime_active())


class InstallDefaultsTest(unittest.TestCase):
    def test_installer_does_not_enable_autostart_by_default(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "scripts", "install.sh"), encoding="utf-8") as fh:
            script = fh.read()
        self.assertNotIn('phonepad.py" --autostart on', script)
        self.assertNotIn("--autostart on\n", script)
        self.assertIn("默认关闭", script)
        self.assertIn("--autostart on|off|status", script)


if __name__ == "__main__":
    unittest.main()