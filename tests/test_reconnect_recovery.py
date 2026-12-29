"""旧扫码链接失效 / 重连恢复与 Windows 自启 VBS 编码测试。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import autostart  # noqa: E402


class FrontendRecoveryTest(unittest.TestCase):
    def test_direct_mode_401_falls_back_to_request_instead_of_looping(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function fallbackToRequest", html)
        self.assertIn("if (res.status === 401) {", html)
        self.assertIn("fallbackToRequest(", html)
        self.assertIn("function fetchTimeout", html)
        # 旧版“401 只提示并定时重试”的写法不应再出现
        self.assertNotIn("配对码不正确 · 请重新扫码", html)
        self.assertIn("history.replaceState", html)
        self.assertIn("MODE = 'request'", html)

    def test_request_connection_marks_online_on_welcome(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        block = html.split("if (m.type === 'welcome') {", 1)[1].split("} else if (m.type === 'pending')", 1)[0]
        self.assertIn("online = true;", block)
        self.assertIn("updateOnlineStatus();", block)

    def test_login_page_network_failure_has_timeout_and_actionable_hint(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("fetchTimeout('api/info?_=' + Date.now(), 4000)", html)
        self.assertIn("重新扫描电脑上最新弹出的二维码", html)


class WindowsAutostartVbsTest(unittest.TestCase):
    def test_vbs_is_utf16_and_preserves_chinese_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = r"C:\Users\小明\Desktop\PhonePad.exe"
            with mock.patch.object(autostart.sys, "platform", "win32"), \
                    mock.patch.dict(os.environ, {"APPDATA": tmp}), \
                    mock.patch.object(autostart, "launch_argv", return_value=[exe, "--listen", "--no-qr"]), \
                    mock.patch.object(autostart.sys, "frozen", True, create=True):
                ok, msg = autostart.apply(True)
            self.assertTrue(ok, msg)
            self.assertIn("保持 PhonePad 运行或最小化", msg)
            path = Path(tmp) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "PhonePad.vbs"
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xff\xfe"))  # UTF-16 LE BOM
            text = raw.decode("utf-16")
            self.assertIn("小明", text)
            self.assertIn("--listen --no-qr", text)
            self.assertIn('sh.Run "', text)
            self.assertNotIn("?", text.split("sh.Run")[1].split("\n")[0])


if __name__ == "__main__":
    unittest.main()
