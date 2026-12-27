#!/usr/bin/env python3
"""PhonePad —— 把触屏手机变成电脑的触控板 / 鼠标。

用法：
    python phonepad.py                    # 默认端口 8765，启动后终端显示二维码
    python phonepad.py --port 9000
    python phonepad.py --sensitivity 1.4  # 调高光标灵敏度
    python phonepad.py --dry-run          # 不真正控制鼠标，只在终端打印动作（调试用）

手机和电脑连同一个 Wi-Fi，用手机相机扫码即可在浏览器里打开触控板页面。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import secrets
import shutil
import socket
import sys
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from backends import BaseBackend, DryRunBackend, PynputBackend
from gestures import GestureConfig, GestureEngine, apply_actions

log = logging.getLogger("phonepad")
HERE = Path(__file__).resolve().parent
INDEX_FILE = HERE / "static" / "index.html"
MAX_MSG = 64 * 1024
VALID_BUTTONS = ("left", "right", "middle")


# --------------------------------------------------------------------- 状态
class AppState:
    def __init__(self, backend: BaseBackend, config: GestureConfig, token: str, name: str | None = None):
        self.backend = backend
        self.config = config          # 服务器级默认配置（新连接继承，手机端改设置也会更新它）
        self.token = token
        self.name = name or socket.gethostname()
        self.screen = backend.screen_size()
        self.conns: set["Connection"] = set()


STATE_KEY = web.AppKey("state", AppState)


class Connection:
    def __init__(self, ws: web.WebSocketResponse, state: AppState):
        self.ws = ws
        self.state = state
        self.engine = GestureEngine(
            state.backend,
            state.screen[0],
            state.screen[1],
            dataclasses.replace(state.config),
        )
        self.timer: asyncio.TimerHandle | None = None
        self.closed = False


# --------------------------------------------------------------------- 工具
async def _send(conn: Connection, obj: dict) -> None:
    if conn.closed:
        return
    try:
        await conn.ws.send_str(json.dumps(obj, separators=(",", ":")))
    except Exception:
        conn.closed = True


async def _apply(conn: Connection, actions) -> None:
    """执行引擎产出的动作；fx 动作转发给手机做震动反馈。"""
    backend = conn.state.backend

    async def _on_fx(name):
        await _send(conn, {"type": "gesture", "name": name})

    for act in actions:
        kind = act[0]
        try:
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
            elif kind == "fx":
                await _on_fx(act[1])
        except Exception:
            log.exception("执行鼠标动作失败: %r", act)


def _reschedule(conn: Connection) -> None:
    """按引擎给出的下一个 deadline 安排长按检查定时器。"""
    if conn.timer is not None:
        conn.timer.cancel()
        conn.timer = None
    dl = conn.engine.next_deadline
    if dl is None or conn.closed:
        return
    loop = asyncio.get_running_loop()
    delay = max(0.0, dl - time.monotonic())
    conn.timer = loop.call_later(delay, lambda: asyncio.ensure_future(_on_tick(conn)))


async def _on_tick(conn: Connection) -> None:
    conn.timer = None
    if conn.closed:
        return
    actions = conn.engine.tick(time.monotonic())
    if actions:
        await _apply(conn, actions)
    _reschedule(conn)


def _apply_config(conn: Connection, msg: dict) -> None:
    state = conn.state
    for key, lo, hi in (("sensitivity", 0.2, 4.0), ("scroll_sensitivity", 0.2, 4.0)):
        if key in msg:
            try:
                val = min(max(float(msg[key]), lo), hi)
            except (TypeError, ValueError):
                continue
            setattr(state.config, key, val)
            setattr(conn.engine.cfg, key, val)
    if "invert_scroll" in msg:
        val = bool(msg["invert_scroll"])
        state.config.invert_scroll = val
        conn.engine.cfg.invert_scroll = val


async def _handle_message(conn: Connection, msg: dict) -> None:
    state = conn.state
    backend = state.backend
    mtype = msg.get("type")
    now = time.monotonic()
    eng = conn.engine

    if mtype == "pointer":
        action = msg.get("action")
        try:
            pid = int(msg.get("id", 0))
        except (TypeError, ValueError):
            return
        actions = []
        if action == "down":
            try:
                actions = eng.down(pid, float(msg["x"]), float(msg["y"]), now)
            except (KeyError, TypeError, ValueError):
                actions = eng.cancel(pid)
        elif action == "move":
            try:
                actions = eng.move(pid, float(msg["x"]), float(msg["y"]), now)
            except (KeyError, TypeError, ValueError):
                return
        elif action == "up":
            actions = eng.up(pid, now)
        elif action == "cancel":
            actions = eng.cancel(pid)
        else:
            return
        if actions:
            await _apply(conn, actions)
        _reschedule(conn)

    elif mtype == "click":
        button = msg.get("button", "left")
        if button not in VALID_BUTTONS:
            button = "left"
        await _apply(conn, [("click", button)])

    elif mtype == "key":
        keys = msg.get("keys") or []
        if isinstance(keys, str):
            keys = [keys]
        if isinstance(keys, list) and keys:
            backend.key([str(k)[:16] for k in keys[:4]])

    elif mtype == "text":
        text = msg.get("text")
        if isinstance(text, str) and text:
            backend.type_text(text[:2000])

    elif mtype == "config":
        _apply_config(conn, msg)

    elif mtype == "ping":
        await _send(conn, {"type": "pong", "t": msg.get("t")})


# --------------------------------------------------------------------- 路由
async def handle_index(request: web.Request) -> web.Response:
    try:
        html = INDEX_FILE.read_text(encoding="utf-8")
    except OSError:
        return web.Response(status=500, text="static/index.html 缺失，请确认文件完整")
    return web.Response(text=html, content_type="text/html", charset="utf-8",
                        headers={"Cache-Control": "no-store"})


async def handle_ws(request: web.Request) -> web.StreamResponse:
    state: AppState = request.app[STATE_KEY]
    token = request.query.get("k", "")
    if state.token and not secrets.compare_digest(token, state.token):
        return web.Response(status=401, text="配对码不正确，请重新扫描电脑上的二维码")

    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=MAX_MSG)
    await ws.prepare(request)

    conn = Connection(ws, state)
    state.conns.add(conn)
    log.info("手机已连接：%s", request.remote)
    await _send(conn, {
        "type": "welcome",
        "device": state.name,
        "platform": sys.platform,
        "config": {
            "sensitivity": state.config.sensitivity,
            "scroll_sensitivity": state.config.scroll_sensitivity,
            "invert_scroll": state.config.invert_scroll,
        },
    })

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except (ValueError, TypeError):
                    continue
                if isinstance(data, dict):
                    try:
                        await _handle_message(conn, data)
                    except Exception:
                        log.exception("处理消息出错: %.200r", data)
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        conn.closed = True
        if conn.timer is not None:
            conn.timer.cancel()
            conn.timer = None
        state.conns.discard(conn)
        # 连接断开时释放可能按住的鼠标键，避免"粘键"
        await _apply(conn, conn.engine.cancel())
        log.info("手机已断开：%s", request.remote)
    return ws


async def handle_check(request: web.Request) -> web.Response:
    """手机端连接前的配对码预检，用来区分“配对码错误”和“网络不通”。"""
    state: AppState = request.app[STATE_KEY]
    token = request.query.get("k", "")
    if state.token and not secrets.compare_digest(token, state.token):
        return web.json_response({"ok": False, "error": "bad_token"}, status=401)
    return web.json_response({"ok": True}, headers={"Cache-Control": "no-store"})


async def handle_favicon(request: web.Request) -> web.Response:
    return web.Response(status=204)


def create_app(state: AppState) -> web.Application:
    app = web.Application()
    app[STATE_KEY] = state
    app.router.add_get("/", handle_index)
    app.router.add_get("/ws", handle_ws)
    app.router.add_get("/api/check", handle_check)
    app.router.add_get("/favicon.ico", handle_favicon)
    return app


# --------------------------------------------------------------------- CLI
def lan_ips():
    """列出本机局域网 IP（默认出口网卡排最前）。"""
    found = []

    def add(ip):
        if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in found:
            found.append(ip)

    for target in ("10.255.255.255", "8.8.8.8"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 1))  # UDP connect 不会真的发包，只用来查路由出口
            add(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass
    return found


def find_free_port(host, port, tries=10):
    for p in range(port, port + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host or "0.0.0.0", p))
            except OSError:
                continue
            return p
    raise SystemExit(f"端口 {port}~{port + tries - 1} 都被占用，请用 --port 指定其他端口")


def _ansi_colors_supported() -> bool:
    """终端是否支持 ANSI 颜色（用来画白底黑块的标准极性二维码，扫码最稳）。"""
    if not sys.stdout.isatty():
        return False
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)) == 0:
            return False
        if mode.value & 0x0004:  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def print_qr(text: str) -> None:
    """在终端打印二维码。

    优先用 ANSI 颜色画「白底黑块」的标准二维码（带 4 模块静区，和印刷二维码一样，
    任何手机相机 / 微信扫一扫都能识别）；终端放不下或没有颜色能力时，退化为
    半块字符的 ASCII 二维码（反色）。
    """
    try:
        import qrcode

        if _ansi_colors_supported():
            qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
            qr.add_data(text)
            qr.make(fit=True)
            matrix = qr.get_matrix()  # 已包含边框静区
            cols = shutil.get_terminal_size((80, 24)).columns
            if len(matrix[0]) * 2 <= cols:
                light = "\x1b[47m  "
                dark = "\x1b[40m  "
                print("\n".join(
                    "".join(dark if cell else light for cell in row) + "\x1b[0m"
                    for row in matrix
                ))
                return

        qr = qrcode.QRCode(border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(text)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception as exc:  # 终端不支持或没装 qrcode 时，不影响使用
        log.debug("无法打印二维码: %s", exc)


def print_banner(urls, token, backend: BaseBackend, dry_run: bool, show_qr: bool) -> None:
    print()
    print("=" * 52)
    print("  PhonePad · 手机触控板已启动")
    print("-" * 52)
    print("  1) 手机和电脑连同一个 Wi-Fi")
    print("  2) 用手机相机 / 浏览器扫一扫下面的二维码")
    if urls and urls[0].startswith("http://127."):
        print("  ⚠ 没有检测到局域网 IP（电脑未联网？），下面的地址只能本机调试")
    for i, url in enumerate(urls):
        print(("  地址：" if i == 0 else "        ") + url)
    print()
    if show_qr and urls:
        print_qr(urls[0])
        print()
    if dry_run:
        mode = "dry-run（只打印动作，不控制鼠标）"
    else:
        label = getattr(backend, "label", "") or backend.name
        mode = f"{label}（真正控制鼠标）· 屏幕 {backend.screen_size()[0]}×{backend.screen_size()[1]}"
    print(f"  控制模式：{mode}")
    print(f"  配对码：{token if token else '已关闭（--no-token）'}")
    print("  按 Ctrl+C 退出")
    print("=" * 52)
    print(flush=True)


def build_parser():
    parser = argparse.ArgumentParser(
        description="PhonePad：把触屏手机变成电脑的触控板 / 鼠标")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765，被占用会自动顺延）")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0，局域网可访问）")
    parser.add_argument("--sensitivity", type=float, default=1.0,
                        help="光标灵敏度（默认 1.0，滑满触控板约移动一个屏幕）")
    parser.add_argument("--scroll-sensitivity", type=float, default=1.0, help="滚动速度（默认 1.0）")
    parser.add_argument("--invert-scroll", action="store_true", help="反转滚动方向（传统鼠标滚轮方向）")
    parser.add_argument("--name", default=None, help="手机上显示的电脑名称（默认用系统主机名）")
    parser.add_argument("--token", default=None, help="固定配对码（默认随机生成 4 位）")
    parser.add_argument("--no-token", action="store_true", help="关闭配对码校验（同一局域网内任何人都能控制，不推荐）")
    parser.add_argument("--dry-run", action="store_true", help="不真正控制鼠标，只在终端打印动作（调试用）")
    parser.add_argument("--backend", choices=("auto", "pynput", "uinput"), default="auto",
                        help="鼠标后端：auto 自动选择（Linux Wayland 用 uinput，其余用 pynput）；"
                             "uinput 为 Linux 内核虚拟输入（Wayland/X11 通用）；pynput 为传统 X11 后端")
    parser.add_argument("--no-qr", action="store_true", help="不在终端打印二维码")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    return parser


def _ensure_utf8_stdio() -> None:
    """终端编码不是 UTF-8 时（英文版 Windows 的 cp1252、重定向到管道等）也能打印中文。

    交互式 Windows 控制台走 WriteConsoleW 不受影响；管道 / 非 UTF-8 终端下把输出改成
    UTF-8 + errors="replace"，避免打印帮助或横幅时 UnicodeEncodeError 崩溃。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            enc = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
            if enc != "utf8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            try:
                stream.reconfigure(errors="replace")
            except Exception:
                pass


UINPUT_HINT = (
    "Wayland 桌面需要 /dev/uinput 写权限。运行一次安装脚本即可自动配置（会要求输入登录密码）：\n"
    "  curl -fsSL https://cdn.jsdelivr.net/gh/AI-ZH/phonepad@v1.3.0/scripts/install.sh | bash\n"
    "或手动执行下面几条命令后重新登录 / 重启：\n"
    "  sudo modprobe uinput\n"
    "  echo 'KERNEL==\"uinput\", SUBSYSTEM==\"misc\", GROUP=\"input\", MODE=\"0660\"' | sudo tee /etc/udev/rules.d/60-phonepad-uinput.rules\n"
    "  sudo udevadm control --reload-rules && sudo udevadm trigger /sys/class/misc/uinput\n"
    "  sudo usermod -aG input $USER\n"
    "  sudo setfacl -m u:$USER:rw /dev/uinput   # 立即生效，不必重启\n"
    "只想先验证手机页面可以加 --dry-run。"
)


def _make_backend(args):
    """按运行环境挑鼠标后端。返回 (backend, 错误提示)；失败时 backend 为 None。"""
    if args.dry_run:
        return DryRunBackend(verbose=True), None
    force = getattr(args, "backend", "auto")
    if sys.platform.startswith("linux"):
        from backends import UinputBackend, linux_session_type

        sess = linux_session_type()
        if force == "uinput" or (force == "auto" and sess == "wayland"):
            try:
                return UinputBackend(), None
            except Exception as exc:
                return None, f"无法启动 Wayland 虚拟鼠标（uinput）：{exc}\n{UINPUT_HINT}"
    try:
        return PynputBackend(), None
    except Exception as exc:
        if sys.platform.startswith("linux") and force == "auto":
            from backends import UinputBackend

            try:
                return UinputBackend(), None
            except Exception:
                pass
        return None, (
            f"无法初始化鼠标控制（pynput）：{exc}\n"
            "请先安装依赖（pip install -r requirements.txt），并确认是在有图形桌面的环境里运行；"
            "只想看协议效果可以加 --dry-run。"
        )


def main(argv=None) -> int:
    _ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
    )

    backend, err = _make_backend(args)
    if backend is None:
        print(err, file=sys.stderr)
        return 2

    token = "" if args.no_token else (args.token if args.token is not None else secrets.token_hex(2))
    config = GestureConfig(
        sensitivity=args.sensitivity,
        scroll_sensitivity=args.scroll_sensitivity,
        invert_scroll=args.invert_scroll,
    )
    port = find_free_port(args.host, args.port)
    state = AppState(backend, config, token, name=args.name)
    app = create_app(state)

    if args.host in ("0.0.0.0", "::", ""):
        ips = lan_ips()
    else:
        ips = [args.host]
    if not ips:
        ips = ["127.0.0.1"]  # 没有局域网 IP 时至少能本机打开调试
    urls = [
        (f"http://{ip}:{port}/?k={token}" if token else f"http://{ip}:{port}/")
        for ip in ips
    ]
    print_banner(urls, token, backend, args.dry_run, not args.no_qr)

    try:
        web.run_app(app, host=args.host, port=port, print=None, access_log=None)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            backend.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())