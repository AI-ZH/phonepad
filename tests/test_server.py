"""WebSocket 协议与服务器集成测试（用 DryRunBackend，不碰真实鼠标）。"""

import asyncio
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import WSServerHandshakeError  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from backends import DryRunBackend  # noqa: E402
from gestures import GestureConfig  # noqa: E402
from phonepad import AppState, create_app  # noqa: E402

TOKEN = "t0k1"


async def recv_json(ws, timeout=1.0):
    msg = await ws.receive(timeout=timeout)
    assert msg.type.name == "TEXT", msg
    return json.loads(msg.data)


async def recv_until(ws, mtype, timeout=1.0):
    while True:
        m = await recv_json(ws, timeout=timeout)
        if m.get("type") == mtype:
            return m


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend = DryRunBackend(screen=(1920, 1080))
        self.state = AppState(self.backend, GestureConfig(), TOKEN)
        self.app = create_app(self.state)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def ws(self, token=TOKEN):
        ws = await self.client.ws_connect(f"/ws?k={token}")
        welcome = await recv_json(ws)
        self.assertEqual(welcome["type"], "welcome")
        return ws, welcome

    async def test_index_and_check(self):
        res = await self.client.get("/")
        self.assertEqual(res.status, 200)
        body = await res.text()
        self.assertIn("PhonePad", body)
        self.assertIn("touch-action:none", body)
        res = await self.client.get("/api/check?k=bad")
        self.assertEqual(res.status, 401)
        res = await self.client.get(f"/api/check?k={TOKEN}")
        self.assertEqual(res.status, 200)

    async def test_ws_rejects_bad_token(self):
        with self.assertRaises(WSServerHandshakeError) as ctx:
            await self.client.ws_connect("/ws?k=nope")
        self.assertEqual(ctx.exception.status, 401)

    async def test_welcome_contains_device_and_config(self):
        ws, welcome = await self.ws()
        self.assertTrue(welcome["device"])
        self.assertEqual(welcome["config"]["sensitivity"], 1.0)
        await ws.close()

    async def test_tap_and_swipe(self):
        ws, _ = await self.ws()
        # 轻点 → 左键
        for m in (
            {"type": "pointer", "action": "down", "id": 1, "x": 0.5, "y": 0.5},
            {"type": "pointer", "action": "up", "id": 1, "x": 0.5, "y": 0.5},
        ):
            await ws.send_json(m)
        fx = await recv_until(ws, "gesture")
        self.assertEqual(fx["name"], "left")

        # 单指滑动 → 光标移动
        self.backend.events.clear()
        for i in range(6):
            await ws.send_json({"type": "pointer", "action": "down" if i == 0 else "move",
                                "id": 2, "x": 0.2 + i * 0.02, "y": 0.5})
        await ws.send_json({"type": "pointer", "action": "up", "id": 2, "x": 0.3, "y": 0.5})
        await asyncio.sleep(0.05)
        moves = [e for e in self.backend.events if e[0] == "move"]
        self.assertTrue(moves)
        self.assertAlmostEqual(sum(e[1] for e in moves), 0.1 * 1920, delta=2)
        self.assertNotIn(("click", "left"), self.backend.events)
        await ws.close()

    async def test_long_press_drag_uses_real_timer(self):
        ws, _ = await self.ws()
        await ws.send_json({"type": "pointer", "action": "down", "id": 1, "x": 0.5, "y": 0.5})
        await asyncio.sleep(0.25)
        self.assertNotIn(("press", "left"), self.backend.events)  # 还没到长按时间
        fx = await recv_until(ws, "gesture", timeout=1.0)
        self.assertEqual(fx["name"], "drag")
        self.assertIn(("press", "left"), self.backend.events)
        await ws.send_json({"type": "pointer", "action": "move", "id": 1, "x": 0.6, "y": 0.5})
        await ws.send_json({"type": "pointer", "action": "up", "id": 1, "x": 0.6, "y": 0.5})
        fx = await recv_until(ws, "gesture")
        self.assertEqual(fx["name"], "drop")
        self.assertIn(("release", "left"), self.backend.events)
        self.assertNotIn(("click", "left"), self.backend.events)
        await ws.close()

    async def test_disconnect_releases_held_drag(self):
        ws, _ = await self.ws()
        await ws.send_json({"type": "pointer", "action": "down", "id": 1, "x": 0.5, "y": 0.5})
        await recv_until(ws, "gesture", timeout=1.0)  # drag 开始
        await ws.close()
        await asyncio.sleep(0.15)
        self.assertIn(("release", "left"), self.backend.events)
        self.assertEqual(self.backend.pressed, set())
        self.assertEqual(len(self.state.conns), 0)

    async def test_two_finger_scroll_and_right_click(self):
        ws, _ = await self.ws()
        t = [
            {"type": "pointer", "action": "down", "id": 1, "x": 0.4, "y": 0.6},
            {"type": "pointer", "action": "down", "id": 2, "x": 0.6, "y": 0.6},
        ]
        for m in t:
            await ws.send_json(m)
        for i in range(1, 9):
            y = 0.6 - i * 0.03
            await ws.send_json({"type": "pointer", "action": "move", "id": 1, "x": 0.4, "y": y})
            await ws.send_json({"type": "pointer", "action": "move", "id": 2, "x": 0.6, "y": y})
        await asyncio.sleep(0.05)
        scrolls = [e for e in self.backend.events if e[0] == "scroll"]
        self.assertTrue(scrolls)
        self.assertLess(sum(e[2] for e in scrolls), 0)  # 自然滚动：上划 → 向下滚
        await ws.send_json({"type": "pointer", "action": "up", "id": 1, "x": 0.4, "y": 0.36})
        await ws.send_json({"type": "pointer", "action": "up", "id": 2, "x": 0.6, "y": 0.36})
        await asyncio.sleep(0.05)
        self.assertNotIn(("click", "right"), self.backend.events)

        # 双指轻点 → 右键
        for m in (
            {"type": "pointer", "action": "down", "id": 3, "x": 0.4, "y": 0.5},
            {"type": "pointer", "action": "down", "id": 4, "x": 0.6, "y": 0.5},
            {"type": "pointer", "action": "up", "id": 3, "x": 0.4, "y": 0.5},
            {"type": "pointer", "action": "up", "id": 4, "x": 0.6, "y": 0.5},
        ):
            await ws.send_json(m)
        fx = await recv_until(ws, "gesture")
        self.assertEqual(fx["name"], "right")
        await ws.close()

    async def test_click_key_text_config(self):
        ws, _ = await self.ws()
        await ws.send_json({"type": "click", "button": "right"})
        await ws.send_json({"type": "click", "button": "evil"})  # 非法按钮按左键处理
        await ws.send_json({"type": "key", "keys": ["ctrl", "c"]})
        await ws.send_json({"type": "text", "text": "你好 PhonePad"})
        await ws.send_json({"type": "config", "sensitivity": 2.5, "invert_scroll": True})
        await ws.send_json({"type": "ping", "t": 123})
        pong = await recv_until(ws, "pong")
        self.assertEqual(pong["t"], 123)
        self.assertEqual(self.backend.events, [
            ("click", "right"),
            ("click", "left"),
            ("key", ("ctrl", "c")),
            ("text", "你好 PhonePad"),
        ])
        self.assertEqual(self.state.config.sensitivity, 2.5)
        self.assertTrue(self.state.config.invert_scroll)
        # 新连接继承最新配置
        ws2, welcome = await self.ws()
        self.assertEqual(welcome["config"]["sensitivity"], 2.5)
        self.assertTrue(welcome["config"]["invert_scroll"])
        await ws2.close()
        await ws.close()

    async def test_malformed_messages_do_not_kill_connection(self):
        ws, _ = await self.ws()
        await ws.send_str("not json")
        await ws.send_json({"type": "pointer", "action": "down", "id": "x", "x": "a", "y": None})
        await ws.send_json({"type": "pointer", "action": "move", "id": 1, "x": 0.5})
        await ws.send_json({"type": "unknown"})
        await ws.send_json({"type": "ping", "t": 7})
        pong = await recv_until(ws, "pong")
        self.assertEqual(pong["t"], 7)
        self.assertFalse(ws.closed)
        self.backend.events.clear()
        for m in (
            {"type": "pointer", "action": "down", "id": 1, "x": 0.5, "y": 0.5},
            {"type": "pointer", "action": "up", "id": 1, "x": 0.5, "y": 0.5},
        ):
            await ws.send_json(m)
        fx = await recv_until(ws, "gesture")
        self.assertEqual(fx["name"], "left")
        await ws.close()


if __name__ == "__main__":
    unittest.main()