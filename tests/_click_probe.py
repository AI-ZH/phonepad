"""端到端测试辅助：一个置顶的 Tk 窗口，把收到的真实鼠标事件写入文件。

用法：python tests/_click_probe.py <日志文件> <几何，如 1000x700+0+0>
每行格式：press|release <按钮号> <屏幕x> <屏幕y> <delta>
"""

import sys
import tkinter as tk

out_path, geom = sys.argv[1], sys.argv[2]

root = tk.Tk()
root.geometry(geom)
root.title("phonepad-click-probe")
root.configure(bg="#202428")
try:
    root.attributes("-topmost", True)
except Exception:
    pass

log = open(out_path, "a", buffering=1)


def rec(kind):
    def handler(ev):
        log.write(f"{kind} {ev.num} {ev.x_root} {ev.y_root} {getattr(ev, 'delta', 0)}\n")
    return handler


for seq, kind in (("<Button-1>", "press"), ("<ButtonRelease-1>", "release"),
                  ("<Button-2>", "press"), ("<ButtonRelease-2>", "release"),
                  ("<Button-3>", "press"), ("<ButtonRelease-3>", "release"),
                  ("<Button-4>", "press"), ("<Button-5>", "press"),
                  ("<MouseWheel>", "press")):
    root.bind(seq, rec(kind))

root.update()
log.write("ready\n")
try:
    root.focus_force()
except Exception:
    pass
root.mainloop()