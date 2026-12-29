"""配对与安全相关：本地配置、配对码、信任设备、常驻运行信息、键盘确认。

常驻监听版本（v1.4.0 起，v1.4.1 增强旧配对码失效自动回退），手机可以不扫码、直接打开 http://<电脑IP>:<端口>/ 点
「发起连接」；电脑端用键盘确认（Enter 允许 / A 始终信任 / Esc 拒绝）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("phonepad")

GUI_ALLOW = 0
GUI_REJECT = 1
GUI_TRUST = 10
GUI_FALLBACK = 3


# --------------------------------------------------------------------- 路径与文件
def config_dir() -> Path:
    env = os.environ.get("PHONEPAD_CONFIG_DIR")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "PhonePad"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PhonePad"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "phonepad"


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _read_json(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _write_json(path: Path, data: dict) -> None:
    _ensure_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    text = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(str(tmp), str(path))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _write_secret(path: Path, text: str) -> None:
    _ensure_dir(path.parent)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


# --------------------------------------------------------------------- 配对码
def load_or_create_token() -> str:
    """默认配对码在首次启动时随机生成并保存在配置目录，重启后保持不变，
    这样手机主屏幕上保存的扫码链接 / 旧二维码在重启常驻监听后仍然有效。"""
    path = config_dir() / "token"
    try:
        tok = path.read_text(encoding="utf-8").strip()
        if 4 <= len(tok) <= 32 and all(ch.isalnum() or ch in "-_" for ch in tok):
            return tok
    except OSError:
        pass
    tok = secrets.token_hex(2)
    try:
        _write_secret(path, tok + "\n")
    except OSError as exc:
        log.warning("无法保存配对码到 %s：%s", path, exc)
    return tok


# --------------------------------------------------------------------- 常驻运行信息
def runtime_path() -> Path:
    return config_dir() / "runtime.json"


def write_runtime(info: dict) -> None:
    _write_json(runtime_path(), info)


def read_runtime() -> dict | None:
    data = _read_json(runtime_path())
    if not data:
        return None
    pid, port = data.get("pid"), data.get("port")
    if not isinstance(pid, int) or not isinstance(port, int):
        return None
    return data


def remove_runtime(pid: int | None = None) -> None:
    path = runtime_path()
    cur = read_runtime()
    if cur is None:
        return
    if pid is not None and cur.get("pid") != pid:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            SYNCHRONIZE = 0x00100000
            handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _probe_listener(host: str, port: int, timeout: float = 0.6) -> bool:
    """本机探测该端口上是否确实是 PhonePad（避免 PID 复用造成误判）。"""
    if host in ("0.0.0.0", "", "::"):
        target = "127.0.0.1"
    elif ":" in host and not host.startswith("["):
        target = f"[{host}]"
    else:
        target = host
    url = f"http://{target}:{port}/api/info"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read(4096).decode("utf-8", "replace"))
            return isinstance(data, dict) and data.get("app") == "phonepad"
    except Exception:
        return False


def find_running_listener() -> dict | None:
    """如果有常驻监听实例在运行，返回它的运行信息；否则清理过期文件并返回 None。"""
    rt = read_runtime()
    if not rt:
        return None
    if not _pid_alive(rt["pid"]):
        remove_runtime(rt["pid"])
        return None
    if not _probe_listener(str(rt.get("host", "0.0.0.0")), rt["port"]):
        # 进程还在但端口还没起来（刚启动的瞬间）或不是 PhonePad，不贸然删文件
        return None
    return rt


# --------------------------------------------------------------------- 信任设备
class TrustedStore:
    """「始终信任」的手机设备：只保存 token 的 SHA-256，不落明文。"""

    def __init__(self, path: Path | None = None):
        self._path = Path(path) if path is not None else None
        self._data: dict | None = None

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else (config_dir() / "trusted.json")

    def _load(self) -> dict:
        if self._data is None:
            data = _read_json(self.path) or {}
            devices = data.get("devices")
            self._data = {"devices": devices if isinstance(devices, dict) else {}}
        return self._data

    def _save(self) -> None:
        if self._data is not None:
            _write_json(self.path, self._data)

    def verify(self, device_id: str, token: str) -> dict | None:
        if not device_id or not token:
            return None
        rec = self._load()["devices"].get(device_id)
        if not isinstance(rec, dict):
            return None
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        if secrets.compare_digest(digest, str(rec.get("token_hash", ""))):
            return rec
        return None

    def add(self, device_id: str, name: str, ip: str = "") -> str:
        token = secrets.token_urlsafe(24)
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        data = self._load()
        devices = data["devices"]
        devices[device_id] = {
            "name": name[:40],
            "token_hash": digest,
            "created": int(time.time()),
            "last_ip": ip,
        }
        # 最多保留 32 台，超出移除最早的
        if len(devices) > 32:
            oldest = sorted(devices.items(), key=lambda kv: kv[1].get("created", 0))[: len(devices) - 32]
            for dev_id, _ in oldest:
                devices.pop(dev_id, None)
        self._save()
        return token

    def count(self) -> int:
        return len(self._load()["devices"])

    def forget(self, device_id: str) -> bool:
        data = self._load()
        if device_id in data["devices"]:
            data["devices"].pop(device_id, None)
            self._save()
            return True
        return False


# --------------------------------------------------------------------- 待确认请求
@dataclass
class PendingRequest:
    rid: str
    device_id: str
    name: str
    code: str
    ip: str
    timeout: float = 30.0
    created: float = field(default_factory=time.monotonic)


# --------------------------------------------------------------------- 图形键盘确认窗口（子进程）
def gui_confirm_main(args: list[str]) -> int:
    """独立子进程运行的小窗口：始终置顶并抢焦点，只认 Enter / A / Esc。

    由 KeyboardApprover 以子进程方式拉起，避免 Tk 主循环阻塞 aiohttp 的事件循环。
    返回 GUI_ALLOW / GUI_REJECT / GUI_TRUST / GUI_FALLBACK（无图形界面或没有 tkinter）。
    """
    name = (args[0] if args else "手机")[:40]
    code = args[1] if len(args) > 1 else ""
    try:
        total = max(1, int(args[2])) if len(args) > 2 else 30
    except ValueError:
        total = 30
    try:
        import tkinter as tk
        import tkinter.font as tkfont
    except Exception:
        return GUI_FALLBACK
    try:
        root = tk.Tk()
    except Exception:
        return GUI_FALLBACK

    bg = "#0b111b"
    card = "#141b29"
    fg = "#e8edf5"
    muted = "#8b96aa"
    accent = "#4d9fff"
    good = "#37d39a"
    bad = "#ff5d6c"

    result = [GUI_REJECT]
    remaining = [total]
    root.title("PhonePad 连接确认")
    root.configure(bg=bg)
    root.resizable(False, False)
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    w, h = 480, 300
    try:
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 3)
        root.geometry(f"{w}x{h}+{x}+{y}")
    except Exception:
        root.geometry(f"{w}x{h}")

    f_small = tkfont.Font(root=root, size=11)
    f_mid = tkfont.Font(root=root, size=14, weight="bold")
    f_big = tkfont.Font(root=root, size=20, weight="bold")
    f_code = tkfont.Font(root=root, size=22, weight="bold")

    outer = tk.Frame(root, bg=bg, padx=22, pady=18)
    outer.pack(fill="both", expand=True)
    tk.Label(outer, text="PhonePad · 手机请求连接", font=f_small, fg=accent, bg=bg).pack(anchor="w")
    tk.Label(outer, text=name, font=f_big, fg=fg, bg=bg).pack(anchor="w", pady=(10, 2))
    info = tk.Frame(outer, bg=card, padx=14, pady=10)
    info.pack(fill="x", pady=(8, 10))
    tk.Label(info, text="核对码", font=f_small, fg=muted, bg=card).pack(side="left")
    tk.Label(info, text=code, font=f_code, fg=fg, bg=card).pack(side="left", padx=(10, 12))
    count_lbl = tk.Label(info, text="", font=f_small, fg=muted, bg=card)
    count_lbl.pack(side="right")

    keys = tk.Frame(outer, bg=bg)
    keys.pack(fill="x", pady=(2, 6))

    def key_box(col, main, sub, color):
        f = tk.Frame(keys, bg=card, highlightbackground=color, highlightthickness=1, padx=10, pady=8)
        f.pack(side="left", fill="x", expand=True, padx=(0 if col == 0 else 8, 0))
        tk.Label(f, text=main, font=f_mid, fg=color, bg=card).pack()
        tk.Label(f, text=sub, font=f_small, fg=muted, bg=card).pack(pady=(2, 0))

    key_box(0, "Enter", "允许本次", good)
    key_box(1, "A", "始终信任", accent)
    key_box(2, "Esc", "拒绝", bad)
    tk.Label(outer, text=f"核对手机屏幕上的数字 {code}，确认是本人操作后再按 Enter", font=f_small,
             fg=muted, bg=bg).pack(anchor="w", pady=(8, 0))

    def finish(code_value: int) -> None:
        result[0] = code_value
        try:
            root.destroy()
        except Exception:
            pass

    def on_allow(_evt=None):
        finish(GUI_ALLOW)

    def on_trust(_evt=None):
        finish(GUI_TRUST)

    def on_reject(_evt=None):
        finish(GUI_REJECT)

    root.protocol("WM_DELETE_WINDOW", on_reject)
    root.bind("<Return>", on_allow)
    root.bind("<KP_Enter>", on_allow)
    root.bind("<Escape>", on_reject)
    root.bind_all("<KeyPress-a>", on_trust)
    root.bind_all("<KeyPress-A>", on_trust)

    def tick() -> None:
        remaining[0] -= 1
        if remaining[0] <= 0:
            count_lbl.configure(text="已超时")
            finish(GUI_REJECT)
            return
        count_lbl.configure(text=f"{remaining[0]} 秒后自动拒绝")
        root.after(1000, tick)

    count_lbl.configure(text=f"{remaining[0]} 秒后自动拒绝")
    root.after(1000, tick)

    def focus() -> None:
        try:
            root.deiconify()
            root.lift()
            root.attributes("-topmost", True)
            root.focus_force()
            root.bell()
            root.after(180, root.bell)
        except Exception:
            pass

    root.after(60, focus)
    try:
        root.mainloop()
        return result[0]
    except KeyboardInterrupt:
        return GUI_REJECT
    except Exception:
        return GUI_FALLBACK


# --------------------------------------------------------------------- 键盘确认器
def _gui_maybe_available() -> bool:
    if sys.platform == "win32" or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


class KeyboardApprover:
    """收到手机连接请求时，弹出置顶窗口（或终端）等待键盘按键。

    返回值："allow" / "trust" / "reject"（超时由服务端 wait_for 负责）。
    """

    def __init__(self, use_gui: bool | None = None):
        self.use_gui = use_gui

    async def __call__(self, pending: PendingRequest) -> str:
        if self.use_gui is not False and (self.use_gui or _gui_maybe_available()):
            res = await self._ask_gui(pending)
            if res is not None:
                return res
            log.warning("图形确认窗口不可用，退回终端键盘确认（需要在运行 phonepad 的终端里按键）")
        return await self._ask_terminal(pending)

    # ---- 图形窗口（独立子进程） ----
    async def _ask_gui(self, pending: PendingRequest) -> str | None:
        if getattr(sys, "frozen", False):
            argv = [sys.executable, "--gui-confirm", pending.name, pending.code, str(self._remaining(pending))]
        else:
            script = Path(__file__).with_name("phonepad.py")
            argv = [sys.executable, str(script), "--gui-confirm", pending.name, pending.code,
                    str(self._remaining(pending))]
        try:
            kwargs = {}
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0)
            proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        except Exception as exc:
            log.debug("无法启动图形确认窗口: %s", exc)
            return None
        try:
            rc = await proc.wait()
        except asyncio.CancelledError:
            await self._kill_proc(proc)
            raise
        if rc == GUI_ALLOW:
            return "allow"
        if rc == GUI_TRUST:
            return "trust"
        if rc == GUI_REJECT:
            return "reject"
        return None

    @staticmethod
    async def _kill_proc(proc) -> None:
        try:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
        except Exception:
            pass

    @staticmethod
    def _remaining(pending: PendingRequest) -> int:
        # 子进程自己会倒计时；给一点余量避免它先于服务端超时自己关掉
        return max(1, int(pending.timeout - (time.monotonic() - pending.created)))

    # ---- 终端键盘 ----
    async def _ask_terminal(self, pending: PendingRequest) -> str:
        timeout_s = self._remaining(pending)
        try:
            print()
            print("=" * 56)
            print(f"  手机「{pending.name}」请求连接（来自 {pending.ip}）")
            print(f"  核对码：{pending.code}")
            print("  按 Enter 允许本次 ｜ 按 A 始终信任 ｜ 按 Esc 拒绝")
            print(f"  {timeout_s} 秒后自动拒绝")
            print("=" * 56, flush=True)
        except Exception:
            pass

        stdin = sys.stdin
        is_tty = bool(stdin and getattr(stdin, "isatty", lambda: False)())
        if not is_tty:
            log.warning("当前没有可用的终端/图形界面来确认手机连接，%d 秒后将自动拒绝", timeout_s)
            await asyncio.Event().wait()  # 交给外层 wait_for 超时或取消
            return "reject"  # pragma: no cover

        if sys.platform == "win32":
            try:
                import msvcrt
            except Exception:
                await asyncio.Event().wait()
                return "reject"
            while True:
                try:
                    if msvcrt.kbhit():
                        ch = msvcrt.getwch()
                        if ch in ("\r", "\n"):
                            return "allow"
                        if ch in ("a", "A"):
                            return "trust"
                        if ch in ("\x1b", "q", "Q"):
                            return "reject"
                except Exception:
                    pass
                await asyncio.sleep(0.05)

        try:
            import termios
            import tty
        except Exception:
            await asyncio.Event().wait()
            return "reject"
        fd = stdin.fileno()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str] = loop.create_future()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)  # 保留 Ctrl+C 信号，只关闭回显和行缓冲

            def on_read() -> None:
                if fut.done():
                    return
                try:
                    data = os.read(fd, 1)
                except OSError:
                    return
                if not data:
                    return
                if data in (b"\r", b"\n"):
                    fut.set_result("allow")
                elif data in (b"a", b"A"):
                    fut.set_result("trust")
                elif data in (b"\x1b", b"q", b"Q"):
                    fut.set_result("reject")

            loop.add_reader(fd, on_read)
            try:
                return await fut
            finally:
                loop.remove_reader(fd)
        finally:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
            except Exception:
                pass