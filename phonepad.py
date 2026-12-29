#!/usr/bin/env python3
"""PhonePad —— 把触屏手机变成电脑的触控板 / 鼠标。

用法：
    python phonepad.py                    # 默认端口 8765，启动后终端显示二维码
    python phonepad.py --listen           # 常驻监听模式（开机自启使用）
    python phonepad.py --autostart on     # 开启 / 关闭 / 查看开机自启
    python phonepad.py --port 9000
    python phonepad.py --sensitivity 1.4  # 调高光标灵敏度
    python phonepad.py --dry-run          # 不真正控制鼠标，只在终端打印动作（调试用）

两种连接方式：
  1) 手机扫电脑上的二维码直接连接（免确认）；
  2) 手机打开 http://<电脑IP>:8765/ 点「发起连接」，电脑端按 Enter 允许
     （按 A 始终信任该手机，之后自动连接；按 Esc 拒绝）。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import os
import secrets
import shutil
import socket
import sys
import time
from pathlib import Path

from aiohttp import WSMsgType, web

import pairing
from backends import BaseBackend, DryRunBackend, PynputBackend
from gestures import GestureConfig, GestureEngine, apply_actions

__version__ = "1.4.0"

log = logging.getLogger("phonepad")
HERE = Path(__file__).resolve().parent
INDEX_FILE = HERE / "static" / "index.html"
MAX_MSG = 64 * 1024
VALID_BUTTONS = ("left", "right", "middle")


# --------------------------------------------------------------------- 状态
class AppState:
    def __init__(
        self,
        backend: BaseBackend,
        config: GestureConfig,
        token: str,
        name: str | None = None,
        *,
        approver=None,
        pair_timeout: float = 30.0,
        trusted: "pairing.TrustedStore | None" = None,
        listen_mode: bool = False,
    ):
        self.backend = backend
        self.config = config          # 服务器级默认配置（新连接继承，手机端改设置也会更新它）
        self.token = token
        self.name = name or socket.gethostname()
        self.screen = backend.screen_size()
        self.conns: set["Connection"] = set()
        self.approver = approver if approver is not None else pairing.KeyboardApprover()
        self.pair_timeout = float(pair_timeout)
        self.trusted = trusted if trusted is not None else pairing.TrustedStore()
        self.listen_mode = listen_mode
        self.version = __version__
        self.pending: "pairing.PendingRequest | None" = None
        self._last_request_at: dict[str, float] = {}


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

    elif mtype in ("autostart_get", "autostart_set"):
        await _handle_autostart(conn, msg)

    elif mtype == "ping":
        await _send(conn, {"type": "pong", "t": msg.get("t")})


async def _handle_autostart(conn: Connection, msg: dict) -> None:
    """手机设置面板里开关「电脑开机自动待命」（即登录自启动）。"""
    loop = asyncio.get_running_loop()
    message = ""
    if msg.get("type") == "autostart_set":
        try:
            import autostart

            ok, message = await loop.run_in_executor(None, autostart.apply, bool(msg.get("enabled")))
            log.info("自启动设置：%s（%s）", "开启" if msg.get("enabled") else "关闭", message)
        except Exception as exc:
            message = f"设置开机自启失败：{exc}"
    try:
        import autostart

        info = await loop.run_in_executor(None, autostart.status)
    except Exception as exc:
        info = {"supported": False, "enabled": False, "detail": str(exc)}
    await _send(conn, {
        "type": "autostart",
        "supported": bool(info.get("supported")),
        "enabled": bool(info.get("enabled")),
        "detail": str(info.get("detail", "")),
        "message": message,
        "reqId": msg.get("reqId"),
    })


# --------------------------------------------------------------------- 路由
async def handle_index(request: web.Request) -> web.Response:
    try:
        html = INDEX_FILE.read_text(encoding="utf-8")
    except OSError:
        return web.Response(status=500, text="static/index.html 缺失，请确认文件完整")
    return web.Response(text=html, content_type="text/html", charset="utf-8",
                        headers={"Cache-Control": "no-store"})


async def _ws_send(ws: web.WebSocketResponse, obj: dict) -> bool:
    try:
        await ws.send_str(json.dumps(obj, separators=(",", ":")))
        return True
    except Exception:
        return False


def _clean_device_id(value: str | None) -> str:
    raw = (value or "").strip()
    if 8 <= len(raw) <= 64 and all(ch.isalnum() or ch in "-_" for ch in raw):
        return raw
    return ""


def _clean_device_name(value: str | None) -> str:
    raw = (value or "").strip()
    name = "".join(ch for ch in raw if ch.isprintable()).strip()[:40]
    return name or "手机"


async def handle_ws(request: web.Request) -> web.StreamResponse:
    state: AppState = request.app[STATE_KEY]
    q = request.query
    token = q.get("k", "")
    device_id = _clean_device_id(q.get("device_id"))
    device_token = q.get("device_token") or ""
    want_request = q.get("request") == "1"

    # 1) 扫码/旧链接直接配对；--no-token 模式允许不带任何凭据直连
    if state.token and token and secrets.compare_digest(token, state.token):
        return await _serve_connection(ws=None, request=request, state=state)
    if not state.token and not device_id and not device_token:
        return await _serve_connection(ws=None, request=request, state=state)

    # 2) 已「始终信任」的手机用设备 token 免确认直连
    trusted_hit = False
    if device_id and device_token:
        rec = state.trusted.verify(device_id, device_token)
        if rec is not None:
            trusted_hit = True
            log.info("已信任设备自动连接：%s（%s）", rec.get("name", "手机"), request.remote)
            return await _serve_connection(ws=None, request=request, state=state, device_id=device_id, trusted=True)
        # 凭据失效：先握手再发 auth_failed，手机端据此清掉旧授权并改为发起请求
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=MAX_MSG)
        await ws.prepare(request)
        await _ws_send(ws, {"type": "auth_failed"})
        await ws.close(code=4003, message=b"auth_failed")
        return ws

    # 3) 手机发起连接请求 → 电脑键盘确认
    if want_request:
        return await _handle_approval_request(request, state)

    if state.token:
        return web.Response(status=401, text="配对码不正确，请重新扫描电脑上的二维码")
    return web.Response(status=401, text="需要连接授权")


async def _handle_approval_request(request: web.Request, state: AppState) -> web.StreamResponse:
    q = request.query
    ip = request.remote or "?"
    device_id = _clean_device_id(q.get("device_id"))
    if not device_id:
        device_id = secrets.token_hex(8)  # 手机没带合法 id 时由电脑生成，随 welcome 下发
    name = _clean_device_name(q.get("name"))

    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=MAX_MSG)
    await ws.prepare(request)

    now = time.monotonic()
    if state.pending is not None or now - state._last_request_at.get(ip, 0.0) < 0.5:
        await _ws_send(ws, {"type": "rejected", "reason": "busy"})
        await ws.close(code=4001, message=b"busy")
        return ws
    state._last_request_at[ip] = now

    pending = pairing.PendingRequest(
        rid=secrets.token_hex(6),
        device_id=device_id,
        name=name,
        code=f"{secrets.randbelow(90) + 10:02d}",
        ip=ip,
        timeout=state.pair_timeout,
    )
    state.pending = pending
    log.info("收到手机连接请求：%s（%s），等待电脑端键盘确认", name, ip)
    await _ws_send(ws, {
        "type": "pending",
        "code": pending.code,
        "timeout": state.pair_timeout,
        "device": state.name,
        "version": state.version,
    })

    approval_task = asyncio.create_task(state.approver(pending))
    recv_task = asyncio.create_task(ws.receive())
    result = "timeout"
    try:
        done, _ = await asyncio.wait(
            {approval_task, recv_task}, timeout=state.pair_timeout, return_when=asyncio.FIRST_COMPLETED
        )
        if approval_task in done:
            try:
                result = approval_task.result()
            except Exception as exc:
                log.warning("电脑端键盘确认出错：%s", exc)
                result = "reject"
            if recv_task.done():
                try:
                    msg = recv_task.result()
                    if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                        result = "cancelled"
                except Exception:
                    pass
        elif recv_task in done:
            result = "cancelled"
        else:
            result = "timeout"
    finally:
        for task in (approval_task, recv_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(approval_task, recv_task, return_exceptions=True)
        if state.pending is pending:
            state.pending = None

    if result not in ("allow", "trust"):
        if result == "cancelled":
            log.info("手机取消了连接请求：%s（%s）", name, ip)
            try:
                await ws.close()
            except Exception:
                pass
            return ws
        reason = "timeout" if result == "timeout" else "rejected"
        log.info("手机连接请求未通过：%s（%s）-> %s", name, ip, reason)
        await _ws_send(ws, {"type": "rejected", "reason": reason})
        await ws.close(code=4001, message=reason.encode())
        return ws

    new_device_token = None
    if result == "trust":
        try:
            new_device_token = state.trusted.add(device_id, name, ip)
            log.info("已始终信任手机：%s（%s）", name, device_id[:8])
        except Exception as exc:
            log.warning("保存信任设备失败：%s", exc)
    log.info("手机连接已确认：%s（%s）-> %s", name, ip, "allow" if result == "allow" else "trust")
    return await _serve_connection(
        ws=ws, request=request, state=state, device_id=device_id,
        trusted=(result == "trust"), device_token=new_device_token,
    )


async def _serve_connection(
    ws: web.WebSocketResponse | None,
    request: web.Request,
    state: AppState,
    *,
    device_id: str | None = None,
    trusted: bool = False,
    device_token: str | None = None,
) -> web.StreamResponse:
    if ws is None:
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=MAX_MSG)
        await ws.prepare(request)

    conn = Connection(ws, state)
    state.conns.add(conn)
    log.info("手机已连接：%s", request.remote)
    welcome = {
        "type": "welcome",
        "device": state.name,
        "platform": sys.platform,
        "version": state.version,
        "config": {
            "sensitivity": state.config.sensitivity,
            "scroll_sensitivity": state.config.scroll_sensitivity,
            "invert_scroll": state.config.invert_scroll,
        },
    }
    if device_id:
        welcome["device_id"] = device_id
    if trusted:
        welcome["trusted"] = True
    if device_token:
        welcome["device_token"] = device_token
    await _send(conn, welcome)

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


async def handle_info(request: web.Request) -> web.Response:
    """公开的电脑信息：手机端连接页用来显示电脑名称、判断是否需要发起请求。"""
    state: AppState = request.app[STATE_KEY]
    return web.json_response(
        {
            "app": "phonepad",
            "name": state.name,
            "version": state.version,
            "token_required": bool(state.token),
            "approval": True,
            "listen": state.listen_mode,
        },
        headers={"Cache-Control": "no-store"},
    )


async def handle_favicon(request: web.Request) -> web.Response:
    return web.Response(status=204)


def create_app(state: AppState) -> web.Application:
    app = web.Application()
    app[STATE_KEY] = state
    app.router.add_get("/", handle_index)
    app.router.add_get("/ws", handle_ws)
    app.router.add_get("/api/check", handle_check)
    app.router.add_get("/api/info", handle_info)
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


def print_banner(urls, token, backend: BaseBackend, dry_run: bool, show_qr: bool, listen_mode: bool = False) -> None:
    title = "PhonePad · 手机触控板已启动" + ("（常驻监听）" if listen_mode else "")
    print()
    print("=" * 56)
    print(f"  {title}")
    print("-" * 56)
    print("  手机和电脑连同一个 Wi-Fi，两种连接方式：")
    print("  ① 扫码直连：用手机相机 / 浏览器扫一扫下面的二维码（免确认）")
    if urls:
        base = urls[0].split("?", 1)[0]
        print(f"  ② 手机发起：手机打开 {base} 点「发起连接」")
        print("     电脑上按 Enter 允许 · 按 A 始终信任该手机 · 按 Esc 拒绝")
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
    print(f"  配对码：{token if token else '已关闭（--no-token）'}（已保存在本机，重启后不变）")
    print("  开机自启：phonepad --autostart on | off | status")
    print("  按 Ctrl+C 退出")
    print("=" * 56)
    print(flush=True)


def _make_urls(ips, port: int, token: str) -> list[str]:
    return [
        (f"http://{ip}:{port}/?k={token}" if token else f"http://{ip}:{port}/")
        for ip in ips
    ]


def print_existing_banner(rt: dict) -> None:
    """已有常驻监听在后台运行时，直接展示它的二维码和地址，不再启动第二个实例。"""
    port = int(rt["port"])
    token = str(rt.get("token") or "")
    host = str(rt.get("host") or "0.0.0.0")
    if host in ("0.0.0.0", "::", ""):
        ips = lan_ips() or ["127.0.0.1"]
    else:
        ips = [host]
    urls = _make_urls(ips, port, token)
    base = urls[0].split("?", 1)[0]
    print()
    print("=" * 56)
    print(f"  PhonePad 常驻监听已在后台运行（端口 {port}）")
    print("-" * 56)
    if token:
        print("  ① 手机扫码直连（免确认）：")
        print_qr(urls[0])
        print()
    print(f"  ② 日常连接：手机打开 {base} 点「发起连接」")
    print("     电脑上按 Enter 允许（按 A 始终信任该手机，之后自动连接）")
    print("  本窗口展示完可直接关闭，后台监听会继续运行。")
    print("  关闭开机自启：phonepad --autostart off")
    print("=" * 56)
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
    parser.add_argument("--token", default=None, help="固定配对码（默认使用保存在本机的配对码）")
    parser.add_argument("--no-token", action="store_true", help="关闭配对码校验（同一局域网内任何人都能控制，不推荐）")
    parser.add_argument("--dry-run", action="store_true", help="不真正控制鼠标，只在终端打印动作（调试用）")
    parser.add_argument("--backend", choices=("auto", "pynput", "uinput"), default="auto",
                        help="鼠标后端：auto 自动选择（Linux Wayland 用 uinput，其余用 pynput）；"
                             "uinput 为 Linux 内核虚拟输入（Wayland/X11 通用）；pynput 为传统 X11 后端")
    parser.add_argument("--listen", action="store_true",
                        help="常驻监听模式（开机自启使用）：手机发起连接时在电脑上按 Enter 确认")
    parser.add_argument("--autostart", choices=("on", "off", "status"), default=None,
                        help="开机自启（常驻监听）：on 开启，off 关闭，status 查看当前状态")
    parser.add_argument("--pair-timeout", type=float, default=30.0,
                        help="手机发起连接后等待电脑键盘确认的秒数（默认 30）")
    parser.add_argument("--no-qr", action="store_true", help="不在终端打印二维码")
    parser.add_argument("--version", action="version", version=f"PhonePad {__version__}")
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
    "  curl -fsSL https://cdn.jsdelivr.net/gh/AI-ZH/phonepad@v1.4.0/scripts/install.sh | bash\n"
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
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # 内部参数：图形键盘确认窗口以独立子进程运行，避免 Tk 主循环阻塞 asyncio
    if raw_argv and raw_argv[0] == "--gui-confirm":
        return pairing.gui_confirm_main(raw_argv[1:])

    args = build_parser().parse_args(raw_argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
    )

    if args.autostart:
        import autostart

        if args.autostart == "status":
            info = autostart.status()
            print(autostart.describe(info))
            return 0 if info.get("supported", False) else 1
        ok, message = autostart.apply(args.autostart == "on")
        print(message, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    # 已有常驻监听在运行（同一端口）：展示它的二维码/地址后退出，不再占第二个实例
    if not args.dry_run:
        existing = pairing.find_running_listener()
        if existing and int(existing.get("port", -1)) == args.port:
            print_existing_banner(existing)
            return 0

    backend, err = _make_backend(args)
    if backend is None:
        print(err, file=sys.stderr)
        return 2

    token = "" if args.no_token else (args.token if args.token is not None else pairing.load_or_create_token())
    config = GestureConfig(
        sensitivity=args.sensitivity,
        scroll_sensitivity=args.scroll_sensitivity,
        invert_scroll=args.invert_scroll,
    )
    port = find_free_port(args.host, args.port)
    state = AppState(backend, config, token, name=args.name, listen_mode=args.listen,
                     pair_timeout=args.pair_timeout)
    app = create_app(state)

    if args.host in ("0.0.0.0", "::", ""):
        ips = lan_ips()
    else:
        ips = [args.host]
    if not ips:
        ips = ["127.0.0.1"]  # 没有局域网 IP 时至少能本机打开调试
    urls = _make_urls(ips, port, token)
    print_banner(urls, token, backend, args.dry_run, not args.no_qr, listen_mode=args.listen)

    runtime = {
        "pid": os.getpid(),
        "port": port,
        "host": args.host,
        "token": token,
        "name": state.name,
        "version": __version__,
        "listen": bool(args.listen),
        "started": int(time.time()),
    }
    if not args.dry_run:
        try:
            pairing.write_runtime(runtime)
        except Exception as exc:
            log.warning("写入运行信息失败：%s", exc)

    try:
        web.run_app(app, host=args.host, port=port, print=None, access_log=None)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            backend.close()
        except Exception:
            pass
        if not args.dry_run:
            pairing.remove_runtime(os.getpid())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
