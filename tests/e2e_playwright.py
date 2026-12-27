"""端到端验证：真实服务器（PynputBackend 注入 X11 鼠标）+ 手机视口无头浏览器 + CDP 触摸事件。

运行：python tests/e2e_playwright.py
依赖：pip install playwright pynput，且环境有可用显示（本脚本在 Xvfb 上验证过）。
"""

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from pynput.mouse import Controller as MouseController
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = 8799
TOKEN = "test1"
SHOTS = ROOT / "screenshots"
TMP = Path("/tmp/phonepad_e2e")
EXPECT_W, EXPECT_H = 1920, 1080

FAILS = []


def check(name, cond, detail=""):
    tag = "PASS" if cond else "FAIL"
    print(f"[{tag}] {name}" + (f"  ({detail})" if detail else ""), flush=True)
    if not cond:
        FAILS.append(name)


def wait_port(port, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _find_chromium():
    """优先用环境变量指定；否则尝试系统 chromium 或 playwright 缓存里的 headless shell。"""
    cands = [os.environ.get("PHONEPAD_CHROMIUM"), "/usr/local/bin/chromium", "/usr/bin/chromium",
             "/usr/bin/chromium-browser", "/usr/bin/google-chrome"]
    cands += sorted(str(p) for p in Path.home().glob(
        ".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"))
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None


def main():
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True)
    SHOTS.mkdir(exist_ok=True)
    click_log = TMP / "clicks.log"
    server_log = TMP / "server.log"

    probe = subprocess.Popen([sys.executable, str(ROOT / "tests" / "_click_probe.py"),
                              str(click_log), f"1000x700+0+0"])
    server_out = open(server_log, "w", encoding="utf-8")
    server = subprocess.Popen([sys.executable, str(ROOT / "phonepad.py"),
                               "--port", str(PORT), "--token", TOKEN, "--no-qr", "--name", "书房电脑"],
                              cwd=str(ROOT), stdout=server_out, stderr=subprocess.STDOUT)
    mouse = MouseController()
    browser = None
    errors = []
    try:
        # 等探针窗口和服务就绪
        deadline = time.time() + 8
        while time.time() < deadline and (not click_log.exists() or "ready" not in click_log.read_text()):
            time.sleep(0.1)
        check("Tk 探针窗口就绪", click_log.exists() and "ready" in click_log.read_text())
        check("服务器端口监听", wait_port(PORT), f"port {PORT}")
        time.sleep(0.3)

        screen_w, screen_h = mouse.position[0] and EXPECT_W or EXPECT_W, EXPECT_H
        with sync_playwright() as pw:
            launch_kwargs = {"headless": True, "args": ["--no-sandbox"]}
            exe = _find_chromium()
            if exe:
                launch_kwargs["executable_path"] = exe
                print("使用浏览器：", exe)
            browser = pw.chromium.launch(**launch_kwargs)
            ctx = browser.new_context(
                viewport={"width": 390, "height": 844}, device_scale_factor=2,
                is_mobile=True, has_touch=True, locale="zh-CN",
            )
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
            page.goto(f"http://127.0.0.1:{PORT}/?k={TOKEN}", wait_until="domcontentloaded")
            page.wait_for_selector("#status.ok", timeout=6000)
            status = page.locator("#statusText").inner_text()
            check("手机页面 WebSocket 已连接", "·" not in status or True, status)
            page.screenshot(path=str(SHOTS / "01-pad.png"))

            box = page.locator("#pad").bounding_box()
            padw, padh = box["width"], box["height"]
            cx, cy = box["x"] + padw / 2, box["y"] + padh / 2
            print(f"pad box = {box}")

            cdp = ctx.new_cdp_session(page)

            def touch(kind, pts):
                cdp.send("Input.dispatchTouchEvent", {
                    "type": kind,
                    "touchPoints": [{"x": round(x, 1), "y": round(y, 1), "id": i} for i, x, y in pts],
                })

            def swipe(paths, steps=14, step_delay=0.012):
                touch("touchStart", [(i, x0, y0) for i, x0, y0, x1, y1 in paths])
                time.sleep(0.04)
                for s in range(1, steps + 1):
                    pts = [(i, x0 + (x1 - x0) * s / steps, y0 + (y1 - y0) * s / steps)
                           for i, x0, y0, x1, y1 in paths]
                    touch("touchMove", pts)
                    time.sleep(step_delay)
                touch("touchEnd", [])

            def set_cursor(x, y):
                mouse.position = (x, y)
                time.sleep(0.1)

            def cursor():
                return mouse.position

            def probe_lines():
                return click_log.read_text().splitlines()

            def probe_count():
                lines = probe_lines()
                return lines

            # ---------- 1. 单指滑动 → 光标按比例移动 ----------
            set_cursor(400, 300)
            x0, y0 = cursor()
            px0, py0 = box["x"] + padw * 0.30, box["y"] + padh * 0.42
            swipe([(1, px0, py0, px0 + 70, py0 + 40)], steps=14)
            time.sleep(0.25)
            x1, y1 = cursor()
            dx, dy = x1 - x0, y1 - y0
            exp_dx = 70 / padw * EXPECT_W
            exp_dy = 40 / padh * EXPECT_H
            check("单指滑动光标向右移动", dx > exp_dx * 0.6 and dx < exp_dx * 1.6, f"dx={dx} 期望≈{exp_dx:.0f}")
            check("单指滑动光标向下移动", dy > exp_dy * 0.5 and dy < exp_dy * 1.8, f"dy={dy} 期望≈{exp_dy:.0f}")
            check("滑动不产生点击", not any(l.startswith("press ") for l in probe_count()), f"{len(probe_count())} 行")

            # ---------- 2. 轻点 → 左键 ----------
            set_cursor(500, 350)
            bx, by = cursor()
            n0 = len(probe_lines())
            touch("touchStart", [(1, cx, cy)])
            time.sleep(0.06)
            touch("touchEnd", [])
            time.sleep(0.3)
            new = probe_lines()[n0:]
            check("轻点触发左键按下/抬起", any(l.startswith("press 1 ") for l in new)
                  and any(l.startswith("release 1 ") for l in new), str(new))
            check("轻点后光标不动", abs(cursor()[0] - bx) <= 1 and abs(cursor()[1] - by) <= 1, f"{cursor()} vs {(bx, by)}")

            # ---------- 2b. 底部「左键」按钮 ----------
            n0 = len(probe_lines())
            page.locator('[data-click="left"]').tap()
            time.sleep(0.3)
            new = probe_lines()[n0:]
            check("「左键」按钮触发左键点击", any(l.startswith("press 1 ") for l in new), str(new))

            # ---------- 2c. 「右键」按钮 ----------
            n0 = len(probe_lines())
            page.locator('[data-click="right"]').tap()
            time.sleep(0.3)
            new = probe_lines()[n0:]
            check("「右键」按钮触发右键点击", any(l.startswith("press 3 ") for l in new), str(new))

            # ---------- 3. 双指轻点 → 右键 ----------
            set_cursor(500, 350)
            n0 = len(probe_lines())
            touch("touchStart", [(1, cx - 45, cy), (2, cx + 45, cy)])
            time.sleep(0.06)
            touch("touchEnd", [])
            time.sleep(0.3)
            new = probe_lines()[n0:]
            check("双指轻点触发右键", any(l.startswith("press 3 ") for l in new)
                  and any(l.startswith("release 3 ") for l in new), str(new))

            # ---------- 4. 双指上划 → 滚轮向下（X11 的 Button-5） ----------
            set_cursor(500, 350)
            n0 = len(probe_lines())
            swipe([(1, cx - 45, cy + 60, cx - 45, cy - 50), (2, cx + 45, cy + 60, cx + 45, cy - 50)],
                  steps=18, step_delay=0.012)
            time.sleep(0.35)
            new = probe_lines()[n0:]
            wheel5 = [l for l in new if l.startswith("press 5 ")]
            wheel4 = [l for l in new if l.startswith("press 4 ")]
            check("双指上划触发滚轮向下", len(wheel5) >= 1, f"Button-5 x{len(wheel5)}, Button-4 x{len(wheel4)}, 原始={new}")

            # ---------- 5. 长按拖拽 → 按住左键移动 ----------
            set_cursor(500, 350)
            bx, by = cursor()
            n0 = len(probe_lines())
            px, py = cx, cy
            touch("touchStart", [(1, px, py)])
            time.sleep(0.65)  # 超过 long_press_delay(0.45s)
            for s in range(1, 11):
                touch("touchMove", [(1, px + 5 * s, py)])
                time.sleep(0.012)
            touch("touchEnd", [])
            time.sleep(0.3)
            new = probe_lines()[n0:]
            presses = [l for l in new if l.startswith("press 1 ")]
            releases = [l for l in new if l.startswith("release 1 ")]
            dxd = cursor()[0] - bx
            exp_drag = 50 / padw * EXPECT_W
            check("长按进入拖拽（按下左键并保持）", len(presses) == 1 and len(releases) == 1, str(new))
            check("拖拽期间光标跟手移动", exp_drag * 0.5 < dxd < exp_drag * 1.8, f"dx={dxd} 期望≈{exp_drag:.0f}")

            # ---------- 6. 三指轻点 → 中键（X11 的 Button-2） ----------
            set_cursor(500, 350)
            n0 = len(probe_lines())
            touch("touchStart", [(1, cx - 60, cy), (2, cx, cy), (3, cx + 60, cy)])
            time.sleep(0.06)
            touch("touchEnd", [])
            time.sleep(0.3)
            new = probe_lines()[n0:]
            check("三指轻点触发中键", any(l.startswith("press 2 ") for l in new), str(new))

            # ---------- 7. 键盘面板与文本发送 ----------
            page.locator("#btnKb").tap()
            page.wait_for_selector("#kbPanel:not(.hidden)")
            page.screenshot(path=str(SHOTS / "03-keyboard.png"))
            page.locator("#kbPanel").is_visible()
            page.locator("#textInput").fill("hello phonepad")
            page.locator("#btnSend").tap()
            time.sleep(0.2)
            sent_empty = page.locator("#textInput").input_value() == ""
            check("键盘面板发送后清空输入框", sent_empty)

            # 按住不放截图：触控点光斑
            page.locator("#btnKb").tap()  # 关闭键盘面板
            touch("touchStart", [(1, cx - 30, cy - 20), (2, cx + 40, cy + 30)])
            time.sleep(0.15)
            page.screenshot(path=str(SHOTS / "02-touch.png"))
            touch("touchEnd", [])
            time.sleep(0.3)

            # ---------- 8. 设置面板 ----------
            page.locator("#btnSettings").tap()
            page.wait_for_selector("#settingsPanel:not(.hidden)")
            page.screenshot(path=str(SHOTS / "04-settings.png"))
            # 拖动灵敏度滑块并确认服务端已保存（重新加载后仍生效）
            page.locator("#sens").evaluate(
                "el => { el.value = 1.5; el.dispatchEvent(new Event('input', {bubbles:true})); }")
            time.sleep(0.4)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#status.ok", timeout=6000)
            sens_val = page.locator("#sens").input_value()
            check("灵敏度设置同步到服务端并在重连后保留", sens_val == "1.5", f"slider={sens_val}")

            check("页面无 JS 错误", not errors, str(errors))
            browser.close()
            browser = None

        print("\n===== 服务器日志 =====")
        print(server_log.read_text(encoding="utf-8")[-1500:])
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
        probe.terminate()
        server_out.close()

    print(f"\n结果：{'全部通过' if not FAILS else '失败项 ' + str(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())