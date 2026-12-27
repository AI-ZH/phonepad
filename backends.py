"""鼠标 / 键盘后端。

* ``PynputBackend``：真正向操作系统注入鼠标和键盘事件（Windows / macOS / Linux X11）。
* ``DryRunBackend``：不碰系统，只记录动作（``--dry-run`` 调试与单元测试用）。
"""

from __future__ import annotations

import logging
import sys
import threading

log = logging.getLogger("phonepad.backend")

try:  # 可选依赖：有它就用系统剪贴板直接粘贴中文，最干净
    import pyperclip as _pyperclip
except Exception:  # pragma: no cover - 环境缺依赖时走 tkinter 兜底
    _pyperclip = None

# 手机端发来的按键名 -> pynput.keyboard.Key 的属性名
KEY_ATTRS = {
    "ctrl": "ctrl", "ctrl_l": "ctrl_l", "ctrl_r": "ctrl_r",
    "alt": "alt", "alt_l": "alt_l", "alt_r": "alt_r", "altgr": "alt_gr",
    "shift": "shift", "shift_l": "shift_l", "shift_r": "shift_r",
    "cmd": "cmd", "cmd_l": "cmd_l", "cmd_r": "cmd_r", "win": "cmd", "super": "cmd",
    "enter": "enter", "return": "enter", "esc": "esc", "escape": "esc",
    "tab": "tab", "backspace": "backspace", "delete": "delete", "del": "delete",
    "space": "space", "up": "up", "down": "down", "left": "left", "right": "right",
    "home": "home", "end": "end", "pageup": "page_up", "pagedown": "page_down",
    "insert": "insert", "printscreen": "print_screen", "prtsc": "print_screen",
    "capslock": "caps_lock",
    "media_play_pause": "media_play_pause", "media_next": "media_next",
    "media_previous": "media_previous", "media_volume_up": "media_volume_up",
    "media_volume_down": "media_volume_down", "media_volume_mute": "media_volume_mute",
}
for _i in range(1, 13):
    KEY_ATTRS[f"f{_i}"] = f"f{_i}"


class BaseBackend:
    name = "base"

    def screen_size(self):
        return (1920, 1080)

    def move(self, dx, dy):
        raise NotImplementedError

    def press(self, button):
        raise NotImplementedError

    def release(self, button):
        raise NotImplementedError

    def click(self, button):
        self.press(button)
        self.release(button)

    def scroll(self, dx, dy):
        raise NotImplementedError

    def key(self, keys):
        raise NotImplementedError

    def type_text(self, text):
        raise NotImplementedError


class DryRunBackend(BaseBackend):
    """只记录、不真正操作系统的后端；维护一个虚拟光标位置方便测试断言。"""

    name = "dry-run"

    def __init__(self, screen=(1920, 1080), verbose=False):
        self._screen = (int(screen[0]), int(screen[1]))
        self.verbose = verbose
        self.x = float(self._screen[0]) / 2.0
        self.y = float(self._screen[1]) / 2.0
        self.events = []
        self.pressed = set()
        self._acc_x = 0.0
        self._acc_y = 0.0

    def _rec(self, *ev):
        self.events.append(ev)
        if self.verbose:
            print("[dry-run]", *ev, flush=True)

    def screen_size(self):
        return self._screen

    def move(self, dx, dy):
        self._acc_x += dx
        self._acc_y += dy
        ix = int(self._acc_x)
        iy = int(self._acc_y)
        if ix or iy:
            self._acc_x -= ix
            self._acc_y -= iy
            w, h = self._screen
            self.x = min(max(self.x + ix, 0.0), w - 1.0)
            self.y = min(max(self.y + iy, 0.0), h - 1.0)
            self._rec("move", ix, iy)

    def press(self, button):
        self.pressed.add(button)
        self._rec("press", button)

    def release(self, button):
        self.pressed.discard(button)
        self._rec("release", button)

    def click(self, button):
        self._rec("click", button)

    def scroll(self, dx, dy):
        self._rec("scroll", dx, dy)

    def key(self, keys):
        self._rec("key", tuple(keys))

    def type_text(self, text):
        self._rec("text", text)


def _enable_dpi_awareness():
    """Windows 高分屏：让进程按物理像素工作，屏幕尺寸和 pynput 坐标口径一致。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    except Exception:
        pass


def _query_screen_size():
    """尽量拿到真实屏幕像素尺寸（用于把触控板滑动距离换算成光标像素）。"""
    _enable_dpi_awareness()
    if sys.platform == "win32":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            w, h = int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
            if w > 0 and h > 0:
                return w, h
        except Exception:
            pass
    try:
        import tkinter

        root = tkinter.Tk()
        root.withdraw()
        w, h = root.winfo_screenwidth(), root.winfo_screenheight()
        root.destroy()
        if w > 0 and h > 0:
            return int(w), int(h)
    except Exception:
        pass
    return 1920, 1080


def _restore_pyperclip(pasted, old):
    try:
        if old is not None and _pyperclip is not None and _pyperclip.paste() == pasted:
            _pyperclip.copy(old)
    except Exception:
        pass


def _restore_tk_clipboard(root, pasted, old):
    try:
        if old is not None and root.clipboard_get() == pasted:
            root.clipboard_clear()
            root.clipboard_append(old)
            root.update_idletasks()
    except Exception:
        pass
    finally:
        try:
            root.destroy()
        except Exception:
            pass


class PynputBackend(BaseBackend):
    """基于 pynput 的真实鼠标 / 键盘注入。"""

    name = "pynput"

    def __init__(self):
        _enable_dpi_awareness()
        from pynput.keyboard import Controller as KeyboardController, Key
        from pynput.mouse import Button, Controller as MouseController

        self._Key = Key
        self._mouse = MouseController()
        self._kb = KeyboardController()
        self._buttons = {"left": Button.left, "right": Button.right, "middle": Button.middle}
        self._cmd_key = "cmd" if sys.platform == "darwin" else "ctrl"
        self._screen = _query_screen_size()
        self._acc_x = 0.0
        self._acc_y = 0.0

    def screen_size(self):
        return self._screen

    def move(self, dx, dy):
        # 把浮点增量攒成整数再移动，避免微小移动被 int() 截断而"走不动"
        self._acc_x += dx
        self._acc_y += dy
        ix = int(self._acc_x)
        iy = int(self._acc_y)
        if ix or iy:
            self._acc_x -= ix
            self._acc_y -= iy
            self._mouse.move(ix, iy)

    def press(self, button):
        self._mouse.press(self._buttons[button])

    def release(self, button):
        self._mouse.release(self._buttons[button])

    def click(self, button):
        self._mouse.click(self._buttons[button])

    def scroll(self, dx, dy):
        self._mouse.scroll(int(dx), int(dy))

    def _resolve_key(self, name):
        n = str(name).strip()
        if not n:
            return None
        low = n.lower()
        if low in KEY_ATTRS:
            return getattr(self._Key, KEY_ATTRS[low], None)
        if len(n) == 1:
            return n
        return None

    def key(self, keys):
        resolved = [k for k in (self._resolve_key(x) for x in keys) if k is not None]
        if not resolved:
            return
        for k in resolved:
            self._kb.press(k)
        for k in reversed(resolved):
            self._kb.release(k)

    # ------------------------------------------------------------------ 文本
    def type_text(self, text):
        if not text:
            return
        if text.isascii():
            self._type_ascii(text)
        elif not self._paste(text):
            # 没有剪贴板可用时退化为逐字符输入（非 ASCII 可能部分失效）
            self._type_ascii(text)

    def _type_ascii(self, text):
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for i, line in enumerate(lines):
            if i:
                self._kb.press(self._Key.enter)
                self._kb.release(self._Key.enter)
            if line:
                self._kb.type(line)

    def _paste(self, text):
        """非 ASCII 文本（中文等）：先放进系统剪贴板，再模拟 Ctrl+V / Cmd+V。"""
        if _pyperclip is not None:
            try:
                try:
                    old = _pyperclip.paste()
                except Exception:
                    old = None
                _pyperclip.copy(text)
                self.key([self._cmd_key, "v"])
                threading.Timer(0.8, _restore_pyperclip, args=(text, old)).start()
                return True
            except Exception as exc:
                log.debug("pyperclip 粘贴失败: %s", exc)
        try:
            import tkinter

            root = tkinter.Tk()
            root.withdraw()
            try:
                old = root.clipboard_get()
            except Exception:
                old = None
            root.clipboard_clear()
            root.clipboard_append(text)
            root.update_idletasks()
            self.key([self._cmd_key, "v"])
            # 留一段时间让目标程序读完剪贴板，再恢复并销毁 Tk
            threading.Timer(1.0, _restore_tk_clipboard, args=(root, text, old)).start()
            return True
        except Exception as exc:
            log.debug("tkinter 剪贴板粘贴失败: %s", exc)
            return False