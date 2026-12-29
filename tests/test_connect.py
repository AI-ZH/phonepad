"""手机发起连接 + 电脑键盘确认 / 信任设备 / 自启动管理 测试。"""

import asyncio
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import autostart  # noqa: E402
import pairing  # noqa: E402
import phonepad  # noqa: E402
from backends import DryRunBackend  # noqa: E402
from gestures import GestureConfig  # noqa: E402
from pairing import KeyboardApprover, PendingRequest, TrustedStore  # noqa: E402
from phonepad import AppState, create_app  # noqa: E402

TOKEN = "t0k1"


async def recv_json(ws, timeout=1.5):
    msg = await ws.receive(timeout=timeout)
    assert msg.type.name == "TEXT", msg
    return json.loads(msg.data)


class FakeApprover:
    def __init__(self, result="allow", wait_forever=False):
        self.result = result
        self.wait_forever = wait_forever
        self.calls: list[PendingRequest] = []
        self.cancelled = False
        self.gate: asyncio.Event | None = None
        self.entered: asyncio.Event | None = None
        if wait_forever:
            self.gate = asyncio.Event()
            self.entered = asyncio.Event()

    async def __call__(self, pending: PendingRequest) -> str:
        self.calls.append(pending)
        if self.gate is not None:
            self.entered.set()
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            return self.result
        return self.result


class ConnectFlowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.trusted_path = Path(self.tmp.name) / "trusted.json"

    async def start(self, approver=None, token=TOKEN, pair_timeout=3.0, trusted_path=None):
        self.backend = DryRunBackend(screen=(1920, 1080))
        self.approver = approver if approver is not None else FakeApprover("allow")
        self.trusted = TrustedStore(trusted_path or self.trusted_path)
        self.state = AppState(
            self.backend, GestureConfig(), token, name="测试电脑",
            approver=self.approver, pair_timeout=pair_timeout,
            trusted=self.trusted, listen_mode=True,
        )
        self.server = TestServer(create_app(self.state))
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        if getattr(self, "client", None) is not None:
            await self.client.close()

    async def test_info_endpoint(self):
        await self.start()
        res = await self.client.get("/api/info")
        self.assertEqual(res.status, 200)
        data = await res.json()
        self.assertEqual(data["app"], "phonepad")
        self.assertEqual(data["name"], "测试电脑")
        self.assertEqual(data["version"], phonepad.__version__)
        self.assertTrue(data["token_required"])
        self.assertTrue(data["approval"])

    async def test_direct_token_ws_still_works(self):
        await self.start()
        ws = await self.client.ws_connect(f"/ws?k={TOKEN}")
        welcome = await recv_json(ws)
        self.assertEqual(welcome["type"], "welcome")
        self.assertNotIn("device_token", welcome)
        self.assertEqual(self.approver.calls, [])
        await ws.send_json({"type": "ping", "t": 9})
        self.assertEqual((await recv_json(ws))["type"], "pong")
        await ws.close()

    async def test_no_token_mode_direct_connect(self):
        await self.start(token="")
        ws = await self.client.ws_connect("/ws?k=")
        welcome = await recv_json(ws)
        self.assertEqual(welcome["type"], "welcome")
        await ws.close()

    async def test_request_allow_flow(self):
        await self.start()
        ws = await self.client.ws_connect("/ws?request=1&device_id=dev-12345678&name=%E5%B0%8F%E6%98%8E%E7%9A%84%E6%89%8B%E6%9C%BA")
        pending = await recv_json(ws)
        self.assertEqual(pending["type"], "pending")
        self.assertTrue(pending["code"].isdigit() and len(pending["code"]) == 2)
        self.assertEqual(pending["device"], "测试电脑")
        welcome = await recv_json(ws)
        self.assertEqual(welcome["type"], "welcome")
        self.assertEqual(welcome["version"], phonepad.__version__)
        self.assertEqual(welcome["device"], "测试电脑")
        self.assertNotIn("device_token", welcome)
        self.assertEqual(len(self.approver.calls), 1)
        call = self.approver.calls[0]
        self.assertEqual(call.name, "小明的手机")
        self.assertEqual(call.code, pending["code"])
        self.assertIsNone(self.state.pending)
        # 允许后可以正常控制
        self.backend.events.clear()
        await ws.send_json({"type": "click", "button": "left"})
        await asyncio.sleep(0.05)
        self.assertIn(("click", "left"), self.backend.events)
        await ws.close()

    async def test_request_wait_for_keyboard_then_allow(self):
        approver = FakeApprover("allow", wait_forever=True)
        await self.start(approver=approver)
        ws = await self.client.ws_connect("/ws?request=1&device_id=dev-12345678&name=Phone")
        pending = await recv_json(ws)
        self.assertEqual(pending["type"], "pending")
        await asyncio.wait_for(approver.entered.wait(), 1.0)
        self.assertIsNotNone(self.state.pending)
        # 等待确认期间，第二台手机来请求会被拒（busy）
        ws2 = await self.client.ws_connect("/ws?request=1&device_id=dev-87654321&name=Other")
        rej = await recv_json(ws2)
        self.assertEqual(rej, {"type": "rejected", "reason": "busy"})
        await ws2.close()
        # 电脑端按 Enter → 第一台手机连上
        approver.gate.set()
        welcome = await recv_json(ws)
        self.assertEqual(welcome["type"], "welcome")
        self.assertIsNone(self.state.pending)
        await ws.close()

    async def test_request_rejected(self):
        await self.start(approver=FakeApprover("reject"))
        ws = await self.client.ws_connect("/ws?request=1&device_id=dev-12345678&name=Phone")
        self.assertEqual((await recv_json(ws))["type"], "pending")
        rej = await recv_json(ws)
        self.assertEqual(rej["type"], "rejected")
        self.assertEqual(rej["reason"], "rejected")
        await asyncio.sleep(0.05)
        self.assertIsNone(self.state.pending)
        msg = await ws.receive(timeout=1.5)
        self.assertIn(msg.type.name, ("CLOSE", "CLOSING", "CLOSED"))
        await ws.close()

    async def test_request_timeout(self):
        await self.start(approver=FakeApprover("allow", wait_forever=True), pair_timeout=0.25)
        ws = await self.client.ws_connect("/ws?request=1&device_id=dev-12345678&name=Phone")
        self.assertEqual((await recv_json(ws))["type"], "pending")
        rej = await recv_json(ws, timeout=2.0)
        self.assertEqual(rej["type"], "rejected")
        self.assertEqual(rej["reason"], "timeout")
        await asyncio.sleep(0.05)
        self.assertIsNone(self.state.pending)
        self.assertTrue(self.approver.cancelled)
        await ws.close()

    async def test_phone_cancel_cancels_approver(self):
        approver = FakeApprover("allow", wait_forever=True)
        await self.start(approver=approver, pair_timeout=5.0)
        ws = await self.client.ws_connect("/ws?request=1&device_id=dev-12345678&name=Phone")
        self.assertEqual((await recv_json(ws))["type"], "pending")
        await asyncio.wait_for(approver.entered.wait(), 1.0)
        await ws.close()
        for _ in range(40):
            if approver.cancelled and self.state.pending is None:
                break
            await asyncio.sleep(0.05)
        self.assertTrue(approver.cancelled)
        self.assertIsNone(self.state.pending)

    async def test_trust_and_auto_connect(self):
        await self.start(approver=FakeApprover("trust"))
        ws = await self.client.ws_connect("/ws?request=1&device_id=dev-12345678&name=TrustedPhone")
        self.assertEqual((await recv_json(ws))["type"], "pending")
        welcome = await recv_json(ws)
        self.assertEqual(welcome["type"], "welcome")
        self.assertTrue(welcome["trusted"])
        self.assertEqual(welcome["device_id"], "dev-12345678")
        token = welcome["device_token"]
        self.assertTrue(token and len(token) >= 20)
        self.assertEqual(self.trusted.count(), 1)
        await ws.close()

        # 同一设备带 token 自动直连，不再弹确认
        ws2 = await self.client.ws_connect(f"/ws?device_id=dev-12345678&device_token={token}")
        w2 = await recv_json(ws2)
        self.assertEqual(w2["type"], "welcome")
        self.assertTrue(w2["trusted"])
        self.assertNotIn("device_token", w2)
        self.assertEqual(len(self.approver.calls), 1)
        await ws2.close()

        # 信任文件持久化：新 store 重新读取仍可验证
        store2 = TrustedStore(self.trusted_path)
        self.assertIsNotNone(store2.verify("dev-12345678", token))
        raw = self.trusted_path.read_text(encoding="utf-8")
        self.assertNotIn(token, raw)  # 只存哈希，不存明文 token

    async def test_bad_device_token_auth_failed(self):
        await self.start()
        ws = await self.client.ws_connect("/ws?device_id=dev-12345678&device_token=wrong")
        msg = await recv_json(ws)
        self.assertEqual(msg["type"], "auth_failed")
        msg2 = await ws.receive(timeout=1.5)
        self.assertTrue(ws.closed or msg2.type.name in ("CLOSE", "CLOSING", "CLOSED"))

    async def test_invalid_device_id_gets_server_generated_one(self):
        await self.start(approver=FakeApprover("trust"))
        ws = await self.client.ws_connect("/ws?request=1&device_id=!bad&name=Phone")
        self.assertEqual((await recv_json(ws))["type"], "pending")
        welcome = await recv_json(ws)
        self.assertEqual(welcome["type"], "welcome")
        self.assertRegex(welcome["device_id"], r"^[0-9a-f]{16}$")
        self.assertTrue(welcome["device_token"])
        await ws.close()

    async def test_autostart_toggle_over_ws(self):
        await self.start()
        ws = await self.client.ws_connect(f"/ws?k={TOKEN}")
        await recv_json(ws)  # welcome
        with mock.patch("autostart.status", return_value={
            "supported": True, "enabled": False, "path": "/tmp/x", "detail": "未开启",
        }), mock.patch("autostart.apply", return_value=(True, "已开启电脑开机自动待命\n  自启文件：/tmp/x")) as apply_mock:
            await ws.send_json({"type": "autostart_get"})
            resp = await recv_json(ws)
            self.assertEqual(resp["type"], "autostart")
            self.assertTrue(resp["supported"])
            self.assertFalse(resp["enabled"])
            await ws.send_json({"type": "autostart_set", "enabled": True})
            resp = await recv_json(ws)
            self.assertEqual(resp["type"], "autostart")
            self.assertIn("已开启", resp["message"])
        apply_mock.assert_called_once_with(True)
        await ws.close()


class AutostartAndConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "PHONEPAD_CONFIG_DIR": str(self.root / "config"),
            "XDG_CONFIG_HOME": str(self.root / "xdg"),
            "HOME": str(self.root / "home"),
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_parser_flags(self):
        args = phonepad.build_parser().parse_args(["--listen", "--autostart", "status", "--pair-timeout", "12"])
        self.assertTrue(args.listen)
        self.assertEqual(args.autostart, "status")
        self.assertAlmostEqual(args.pair_timeout, 12.0)
        args2 = phonepad.build_parser().parse_args([])
        self.assertFalse(args2.listen)
        self.assertIsNone(args2.autostart)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux XDG autostart 专用测试")
    def test_linux_autostart_enable_disable(self):
        info = autostart.status()
        self.assertTrue(info["supported"])
        self.assertFalse(info["enabled"])

        ok, msg = autostart.apply(True)
        self.assertTrue(ok, msg)
        desktop = autostart.linux_desktop_path()
        wrapper = autostart.linux_wrapper_path()
        self.assertTrue(desktop.exists())
        self.assertTrue(wrapper.exists())
        self.assertTrue(os.access(wrapper, os.X_OK))
        entry = desktop.read_text(encoding="utf-8")
        self.assertIn("[Desktop Entry]", entry)
        self.assertIn("Terminal=false", entry)
        self.assertIn(str(wrapper), entry)
        script = wrapper.read_text(encoding="utf-8")
        self.assertIn("--listen", script)
        self.assertIn("--no-qr", script)
        self.assertIn("phonepad.py", script)
        self.assertTrue(autostart.status()["enabled"])

        # 重复开启不报错
        ok2, _ = autostart.apply(True)
        self.assertTrue(ok2)

        text = autostart.describe()
        self.assertIn("已开启", text)
        self.assertIn("--autostart off", text)

        ok3, msg3 = autostart.apply(False)
        self.assertTrue(ok3, msg3)
        self.assertFalse(desktop.exists())
        self.assertFalse(wrapper.exists())
        self.assertFalse(autostart.status()["enabled"])

        ok4, msg4 = autostart.apply(False)
        self.assertTrue(ok4)
        self.assertIn("本来就是关闭", msg4)

    def test_pairing_token_persists(self):
        tok1 = pairing.load_or_create_token()
        self.assertRegex(tok1, r"^[0-9a-f]{4}$")
        tok2 = pairing.load_or_create_token()
        self.assertEqual(tok1, tok2)
        path = Path(os.environ["PHONEPAD_CONFIG_DIR"]) / "token"
        self.assertTrue(path.exists())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_runtime_roundtrip_and_stale_cleanup(self):
        pairing.remove_runtime()
        pairing.write_runtime({"pid": os.getpid(), "port": 9, "host": "127.0.0.1", "token": "abcd", "name": "x"})
        rt = pairing.read_runtime()
        self.assertEqual(rt["token"], "abcd")
        # 端口 9 上没有 PhonePad → 不认为是运行中的监听
        self.assertIsNone(pairing.find_running_listener())
        pairing.remove_runtime(os.getpid())
        self.assertIsNone(pairing.read_runtime())

        pairing.write_runtime({"pid": 99999999, "port": 8765, "host": "0.0.0.0", "token": "abcd"})
        self.assertIsNone(pairing.find_running_listener())
        self.assertIsNone(pairing.read_runtime())  # 死进程的过期文件会被清掉


@unittest.skipUnless(hasattr(os, "openpty"), "需要 POSIX 伪终端")
class TerminalKeyboardTest(unittest.IsolatedAsyncioTestCase):
    async def _press(self, key_bytes: bytes) -> str:
        import pty

        master, slave = pty.openpty()
        stdin = os.fdopen(slave, "r", buffering=1, encoding="utf-8", errors="replace")
        pending = PendingRequest(rid="r1", device_id="dev-12345678", name="Test", code="42", ip="127.0.0.1", timeout=5)
        try:
            with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", io.StringIO()):
                approver = KeyboardApprover(use_gui=False)
                task = asyncio.create_task(approver(pending))
                await asyncio.sleep(0.15)
                self.assertFalse(task.done())
                os.write(master, key_bytes)
                return await asyncio.wait_for(task, 2.0)
        finally:
            try:
                stdin.close()
            except Exception:
                pass
            for fd in (master,):
                try:
                    os.close(fd)
                except OSError:
                    pass

    async def test_enter_allows(self):
        self.assertEqual(await self._press(b"\r"), "allow")

    async def test_a_trusts(self):
        self.assertEqual(await self._press(b"A"), "trust")

    async def test_esc_rejects(self):
        self.assertEqual(await self._press(b"\x1b"), "reject")

    async def test_other_keys_ignored(self):
        import pty

        master, slave = pty.openpty()
        stdin = os.fdopen(slave, "r", buffering=1, encoding="utf-8", errors="replace")
        pending = PendingRequest(rid="r1", device_id="dev-12345678", name="Test", code="42", ip="127.0.0.1", timeout=5)
        try:
            with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", io.StringIO()):
                task = asyncio.create_task(KeyboardApprover(use_gui=False)(pending))
                await asyncio.sleep(0.1)
                os.write(master, b"xyz")
                await asyncio.sleep(0.1)
                self.assertFalse(task.done())
                os.write(master, b"\n")
                self.assertEqual(await asyncio.wait_for(task, 2.0), "allow")
        finally:
            try:
                stdin.close()
            except Exception:
                pass
            try:
                os.close(master)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()