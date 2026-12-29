"""鼠标 / 键盘后端。

* ``PynputBackend``：真正向操作系统注入鼠标和键盘事件（Windows / macOS / Linux X11）。
* ``UinputBackend``：Linux 内核 uinput 虚拟鼠标键盘（Wayland / X11 通用，树莓派 Wayland 桌面用）。
* ``DryRunBackend``：不碰系统，只记录动作（``--dry-run`` 调试与单元测试用）。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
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
    label = ""

    def close(self):
        """释放系统资源（默认无操作）。"""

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
    label = "dry-run"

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
    if sys.platform.startswith("linux"):
        # 1) 环境变量覆盖：PHONEPAD_SCREEN=1920x1080
        m = re.match(r"^\s*(\d+)\s*[xX×]\s*(\d+)\s*$", os.environ.get("PHONEPAD_SCREEN", ""))
        if m:
            return int(m.group(1)), int(m.group(2))
        # 2) DRM sysfs：树莓派等单屏设备（Wayland 下 tkinter 不一定可用）
        try:
            import glob

            for path in sorted(glob.glob("/sys/class/drm/card*-*/modes")):
                try:
                    with open(path, "r", encoding="ascii", errors="ignore") as f:
                        first = f.readline().strip()
                except OSError:
                    continue
                m = re.match(r"^(\d+)x(\d+)$", first)
                if m:
                    w, h = int(m.group(1)), int(m.group(2))
                    if w >= 640 and h >= 480:
                        return w, h
        except Exception:
            pass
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


# ------------------------------------------------------------------ Windows Unicode 注入 / Linux 输入法状态
WIN_VK_RETURN = 0x0D
WIN_VK_TAB = 0x09
WIN_KEYEVENTF_KEYUP = 0x0002
WIN_KEYEVENTF_UNICODE = 0x0004
WIN_INPUT_KEYBOARD = 1


def _win_unicode_events(text):
    """把文本转换成 Windows SendInput 键盘事件 (wVk, wScan, dwFlags) 列表。

    普通字符使用 KEYEVENTF_UNICODE 直接提交最终 Unicode 字符，不交给中文输入法组词。
    包含 BMP 之外的字符（如多数 emoji）时返回 None，由剪贴板粘贴处理更稳妥。
    """
    if any(ord(ch) > 0xFFFF for ch in text):
        return None
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    events = []
    for ch in norm:
        if ch == "\n":
            events.append((WIN_VK_RETURN, 0x1C, 0))
            events.append((WIN_VK_RETURN, 0x1C, WIN_KEYEVENTF_KEYUP))
        elif ch == "\t":
            events.append((WIN_VK_TAB, 0x0F, 0))
            events.append((WIN_VK_TAB, 0x0F, WIN_KEYEVENTF_KEYUP))
        else:
            code = ord(ch)
            events.append((0, code, WIN_KEYEVENTF_UNICODE))
            events.append((0, code, WIN_KEYEVENTF_UNICODE | WIN_KEYEVENTF_KEYUP))
    return events


def _win_send_unicode(text):
    """Windows：用 SendInput(KEYEVENTF_UNICODE) 直接注入 Unicode 字符，返回实际注入的事件数。

    绕开中文输入法组词与键盘布局；非 Windows、含非 BMP 字符或 API 不可用时返回 None。
    """
    if sys.platform != "win32":
        return None
    events = _win_unicode_events(text)
    if events is None:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        ULONG_PTR = ctypes.c_size_t

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
            ]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUTUNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

        user32 = ctypes.windll.user32
        user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        user32.SendInput.restype = wintypes.UINT
        total = 0
        for start in range(0, len(events), 1000):  # Windows 单次 SendInput 有上限，分批提交
            batch = events[start:start + 1000]
            arr = (INPUT * len(batch))()
            for i, (vk, scan, flags) in enumerate(batch):
                arr[i].type = WIN_INPUT_KEYBOARD
                arr[i].u.ki.wVk = vk
                arr[i].u.ki.wScan = scan
                arr[i].u.ki.dwFlags = flags
                arr[i].u.ki.time = 0
                arr[i].u.ki.dwExtraInfo = 0
            sent = int(user32.SendInput(len(batch), arr, ctypes.sizeof(INPUT)))
            total += max(0, min(sent, len(batch)))
            if sent < len(batch):
                break
        return total
    except Exception as exc:
        log.debug("Windows Unicode 注入失败: %s", exc)
        return None


def _linux_ime_active():
    """Linux 桌面当前输入法是否处于组词状态（fcitx 状态 2 / ibus 非 xkb 引擎）。

    中文输入法激活时，注入的普通字母按键会被输入法截走拼成拼音/汉字，
    需要改用剪贴板粘贴才能保证和手机输入完全一致。
    """
    if not sys.platform.startswith("linux"):
        return False
    try:
        for cmd in ("fcitx5-remote", "fcitx-remote"):
            exe = shutil.which(cmd)
            if exe:
                res = subprocess.run([exe], capture_output=True, text=True, timeout=0.5)
                return (res.stdout or "").strip() == "2"
        exe = shutil.which("ibus")
        if exe:
            res = subprocess.run([exe, "engine"], capture_output=True, text=True, timeout=0.5)
            eng = (res.stdout or "").strip().lower()
            return bool(eng) and not eng.startswith("xkb")
    except Exception:
        return False
    return False


class PynputBackend(BaseBackend):
    """基于 pynput 的真实鼠标 / 键盘注入。"""

    name = "pynput"
    label = "pynput"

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
        if sys.platform == "win32":
            # Windows 中文输入法开启时，逐键输入会被输入法截走组词：
            # 手机发 hhhhh123 会变成“哈哈哈哈哈”。整段文本走剪贴板粘贴与输入法无关，最稳。
            if self._paste(text):
                return
            # 剪贴板不可用时退回到 Unicode 字符直发（也不经过键盘布局/输入法组词）
            if _win_send_unicode(text):
                return
            self._type_ascii(text)
            return
        if text.isascii():
            if sys.platform.startswith("linux") and _linux_ime_active():
                if self._paste(text):
                    return
                log.warning(
                    "当前中文输入法处于组词状态，直接打字会被输入法转成拼音/汉字。"
                    "请安装剪贴板工具（Wayland: sudo apt install wl-clipboard；X11: xclip），"
                    "或把电脑输入法切回英文"
                )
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


# ------------------------------------------------------------------ Linux uinput（Wayland 兼容）
# 事件常量与 <linux/input-event-codes.h> 一致；不依赖 evdev 就能做纯逻辑单元测试
EV_SYN, EV_KEY, EV_REL = 0x00, 0x01, 0x02
SYN_REPORT = 0
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL = 0, 1, 6, 8
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 272, 273, 274
KEY_LEFTSHIFT, KEY_RIGHTSHIFT = 42, 54

KEY_CODES = {
    "ctrl": 29, "ctrl_l": 29, "ctrl_r": 97,
    "alt": 56, "alt_l": 56, "alt_r": 100, "altgr": 100,
    "shift": KEY_LEFTSHIFT, "shift_l": KEY_LEFTSHIFT, "shift_r": KEY_RIGHTSHIFT,
    "cmd": 125, "cmd_l": 125, "cmd_r": 126, "win": 125, "super": 125,
    "enter": 28, "return": 28, "esc": 1, "escape": 1,
    "tab": 15, "backspace": 14, "delete": 111, "del": 111,
    "space": 57, "up": 103, "down": 108, "left": 105, "right": 106,
    "home": 102, "end": 107, "pageup": 104, "pagedown": 109,
    "insert": 110, "printscreen": 99, "prtsc": 99, "capslock": 58,
    "media_play_pause": 164, "media_next": 163, "media_previous": 165,
    "media_volume_up": 115, "media_volume_down": 114, "media_volume_mute": 113,
}
for _i in range(1, 11):
    KEY_CODES[f"f{_i}"] = 58 + _i  # f1=59 ... f10=68
KEY_CODES["f11"] = 87
KEY_CODES["f12"] = 88

LETTER_CODES = {
    "a": 30, "b": 48, "c": 46, "d": 32, "e": 18, "f": 33, "g": 34, "h": 35,
    "i": 23, "j": 36, "k": 37, "l": 38, "m": 50, "n": 49, "o": 24, "p": 25,
    "q": 16, "r": 19, "s": 31, "t": 20, "u": 22, "v": 47, "w": 17, "x": 45,
    "y": 21, "z": 44,
}

# ASCII 可见字符 -> (evdev 键码, 是否需要 Shift)，按美式键盘布局
CHAR_KEYS = {}
for _ch, _code in LETTER_CODES.items():
    CHAR_KEYS[_ch] = (_code, False)
    CHAR_KEYS[_ch.upper()] = (_code, True)
for _d, _sc in zip("1234567890", "!@#$%^&*()"):
    CHAR_KEYS[_d] = (2 + "1234567890".index(_d), False)
    CHAR_KEYS[_sc] = (2 + "1234567890".index(_d), True)
CHAR_KEYS.update({
    "-": (12, False), "_": (12, True),
    "=": (13, False), "+": (13, True),
    "[": (26, False), "{": (26, True),
    "]": (27, False), "}": (27, True),
    ";": (39, False), ":": (39, True),
    "'": (40, False), '"': (40, True),
    "`": (41, False), "~": (41, True),
    "\\": (43, False), "|": (43, True),
    ",": (51, False), "<": (51, True),
    ".": (52, False), ">": (52, True),
    "/": (53, False), "?": (53, True),
    " ": (57, False), "\t": (15, False),
})
ALL_KEY_CODES = sorted(
    set(KEY_CODES.values()) | {c for c, _ in CHAR_KEYS.values()}
    | {KEY_LEFTSHIFT, KEY_RIGHTSHIFT, BTN_LEFT, BTN_RIGHT, BTN_MIDDLE}
)


def linux_session_type():
    """当前 Linux 图形会话：'wayland' / 'x11' / 'unknown'。"""
    sess = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if os.environ.get("WAYLAND_DISPLAY") or sess == "wayland":
        return "wayland"
    if os.environ.get("DISPLAY") or sess == "x11":
        return "x11"
    return "unknown"


def _wl_copy(text):
    """Wayland 剪贴板写入（wl-clipboard 包的 wl-copy）；成功返回 True。"""
    if not shutil.which("wl-copy"):
        return False
    try:
        subprocess.run(
            ["wl-copy"], input=text.encode("utf-8"), timeout=3, check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def _wl_paste():
    if not shutil.which("wl-paste"):
        return None
    try:
        r = subprocess.run(["wl-paste", "-n"], capture_output=True, timeout=3)
        if r.returncode == 0:
            return r.stdout.decode("utf-8", "replace")
    except Exception:
        pass
    return None


class UinputBackend(BaseBackend):
    """Linux uinput 虚拟鼠标键盘：内核级注入，Wayland 和 X11 桌面都能用。

    原理：通过 /dev/uinput 注册一块虚拟的「鼠标 + 键盘」设备，Wayland 合成器
    （树莓派 OS 的 labwc、GNOME、KDE 等）和 X11 都会把它当成真实外设读取，
    所以不依赖 X11 的 XTest，也不需要额外的守护进程。
    需要：内核 uinput 模块 + 当前用户对 /dev/uinput 有写权限（安装脚本会自动配置）。
    """

    name = "uinput"
    label = "uinput 虚拟输入（Wayland 兼容）"

    def __init__(self, screen=None, ui_factory=None):
        self._buttons = {"left": BTN_LEFT, "right": BTN_RIGHT, "middle": BTN_MIDDLE}
        self._cmd_key = "ctrl"
        self._screen = screen or _query_screen_size()
        self._acc_x = 0.0
        self._acc_y = 0.0
        self._ui = ui_factory() if ui_factory is not None else self._create_ui()

    @staticmethod
    def _create_ui():
        try:
            from evdev import UInput, UInputError
        except Exception as exc:
            raise RuntimeError("缺少 evdev 依赖（pip install evdev 或 apt install python3-evdev）") from exc
        caps = {
            EV_KEY: ALL_KEY_CODES,
            EV_REL: [REL_X, REL_Y, REL_WHEEL, REL_HWHEEL],
        }
        try:
            return UInput(
                caps,
                name="PhonePad Virtual Input",
                vendor=0x1234,
                product=0x5678,
                version=1,
            )
        except PermissionError as exc:
            raise RuntimeError("/dev/uinput 没有写权限（需要 sudo 配置一次，详见下方提示）") from exc
        except UInputError as exc:
            msg = str(exc)
            low = msg.lower()
            if "does not exist" in low or "not a character device" in low:
                raise RuntimeError("系统里没有 /dev/uinput（内核未加载 uinput 模块，或运行在容器中）") from exc
            if "permission" in low or "denied" in low:
                raise RuntimeError("/dev/uinput 没有写权限（需要 sudo 配置一次，详见下方提示）") from exc
            raise RuntimeError(f"创建虚拟输入设备失败：{msg}") from exc
        except FileNotFoundError as exc:
            raise RuntimeError("系统里没有 /dev/uinput（内核未加载 uinput 模块，或运行在容器中）") from exc
        except OSError as exc:
            raise RuntimeError(f"创建虚拟输入设备失败：{exc}") from exc

    # ------------------------------------------------------------ 底层事件
    def _emit(self, etype, code, value):
        self._ui.write(etype, code, value)

    def _syn(self):
        self._ui.write(EV_SYN, SYN_REPORT, 0)

    def _key_event(self, code, down):
        self._emit(EV_KEY, code, 1 if down else 0)

    def close(self):
        try:
            self._ui.close()
        except Exception:
            pass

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
            if ix:
                self._emit(EV_REL, REL_X, ix)
            if iy:
                self._emit(EV_REL, REL_Y, iy)
            self._syn()

    def press(self, button):
        self._key_event(self._buttons[button], True)
        self._syn()

    def release(self, button):
        self._key_event(self._buttons[button], False)
        self._syn()

    def click(self, button):
        self.press(button)
        self.release(button)

    def scroll(self, dx, dy):
        dx, dy = int(dx), int(dy)
        if dx:
            self._emit(EV_REL, REL_HWHEEL, dx)
        if dy:
            self._emit(EV_REL, REL_WHEEL, dy)
        if dx or dy:
            self._syn()

    # ------------------------------------------------------------ 键盘
    def _resolve_key_tokens(self, keys):
        codes = []
        need_shift = False
        for raw in keys:
            n = str(raw).strip()
            if not n:
                continue
            low = n.lower()
            if low in KEY_CODES:
                codes.append(KEY_CODES[low])
            elif n in CHAR_KEYS:
                code, shift = CHAR_KEYS[n]
                codes.append(code)
                need_shift = need_shift or shift
            elif len(n) == 1 and low in CHAR_KEYS:
                code, shift = CHAR_KEYS[low]
                codes.append(code)
                need_shift = need_shift or shift
        return codes, need_shift

    def key(self, keys):
        codes, need_shift = self._resolve_key_tokens(keys)
        if not codes:
            return
        press = list(codes)
        if need_shift and KEY_LEFTSHIFT not in codes:
            press.insert(0, KEY_LEFTSHIFT)
        for c in press:
            self._key_event(c, True)
        self._syn()
        for c in reversed(press):
            self._key_event(c, False)
        self._syn()

    # ------------------------------------------------------------ 文本
    def type_text(self, text):
        if not text:
            return
        if text.isascii():
            if _linux_ime_active():
                if self._paste(text):
                    return
                log.warning(
                    "当前中文输入法处于组词状态，直接打字会被输入法转成拼音/汉字。"
                    "请安装剪贴板工具（Wayland: sudo apt install wl-clipboard；X11: xclip），"
                    "或把电脑输入法切回英文"
                )
            self._type_ascii(text)
        elif not self._paste(text):
            log.warning(
                "无法输入非 ASCII 文本：Wayland 请安装 wl-clipboard（sudo apt install wl-clipboard），"
                "X11 请安装 xclip"
            )

    def _type_ascii(self, text):
        for ch in text.replace("\r\n", "\n").replace("\r", "\n"):
            if ch == "\n":
                self.key(["enter"])
                continue
            ent = CHAR_KEYS.get(ch)
            if not ent:
                continue
            code, shift = ent
            if shift:
                self._key_event(KEY_LEFTSHIFT, True)
            self._key_event(code, True)
            self._syn()
            self._key_event(code, False)
            if shift:
                self._key_event(KEY_LEFTSHIFT, False)
            self._syn()

    def _paste(self, text):
        """非 ASCII 文本（中文等）：写入剪贴板再 Ctrl+V。"""
        wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or linux_session_type() == "wayland"
        if wayland and shutil.which("wl-copy"):
            old = _wl_paste()
            if _wl_copy(text):
                self.key(["ctrl", "v"])
                if old is not None:
                    threading.Timer(0.8, lambda: _wl_copy(old)).start()
                return True
        if _pyperclip is not None:
            try:
                try:
                    old = _pyperclip.paste()
                except Exception:
                    old = None
                _pyperclip.copy(text)
                self.key(["ctrl", "v"])
                threading.Timer(0.8, _restore_pyperclip, args=(text, old)).start()
                return True
            except Exception as exc:
                log.debug("pyperclip 粘贴失败: %s", exc)
        return False