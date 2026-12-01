# -*- coding: utf-8 -*-
"""单实例端到端：真的起两个进程，验证第二个自己退出并唤出第一个。

运行：python tests/single_instance_e2e.py
"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = "e2e-%d-%d" % (os.getpid(), int(time.time()))

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [ok]   " if cond else "  [FAIL] ") + name + ((" " + extra) if extra else ""))


CHILD = r'''
# 子进程：--hold 当第一个实例（监听并等待唤出）；--poke 当第二个实例
import os, sys, time
sys.path.insert(0, __ROOT__)
TAG = __TAG__
from PySide6.QtWidgets import QApplication
from app.core.single import SingleInstance

app = QApplication([])
g = SingleInstance(TAG)
first = g.try_acquire()
if "--poke" in sys.argv:
    print("POKE:" + ("FIRST" if first else "BLOCKED"), flush=True)
    sys.exit(0)

print("HOLD:" + ("FIRST" if first else "BLOCKED"), flush=True)
if not first:
    sys.exit(0)


def on_activated():
    print("ACTIVATED", flush=True)
    app.quit()


g.activated.connect(on_activated)
t0 = time.time()
# 最多守 25 秒（父进程接手后自己会杀）
while time.time() - t0 < 25:
    app.processEvents()
    time.sleep(0.02)
print("TIMEOUT", flush=True)
'''


def main():
    env = dict(os.environ)
    env["STEPGUIDE_ALLOW_MULTI"] = ""
    env.pop("STEPGUIDE_ALLOW_MULTI", None)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    tmp = tempfile.mkdtemp(prefix="stepguide_e2e_single_")
    env["USERPROFILE"] = tmp
    env["HOME"] = tmp

    script = os.path.join(tmp, "_child.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(CHILD.replace("__ROOT__", repr(ROOT)).replace("__TAG__", repr(TAG)))

    py = sys.executable
    print("[1] 启动第一个实例并等它就位")
    a = subprocess.Popen([py, "-u", script], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, env=env, text=True,
                         encoding="utf-8", errors="replace")
    line = ""
    t0 = time.time()
    while time.time() - t0 < 20:
        line = (a.stdout.readline() or "").strip()
        if line:
            break
    ok("第一个实例拿到锁", line == "HOLD:FIRST", line)

    print("[2] 起第二个实例：应被挡下并立刻退出")
    t1 = time.time()
    b = subprocess.run([py, "-u", script, "--poke"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace",
                       env=env, timeout=40)
    dt = time.time() - t1
    out = (b.stdout or "").strip()
    ok("第二个实例输出 BLOCKED", "POKE:BLOCKED" in out, out.replace("\n", " | "))
    ok("第二个实例退出码 0", b.returncode == 0, "rc=%s" % b.returncode)
    ok("第二个实例退出很快（没白建界面）", dt < 15.0, "%.1fs" % dt)

    print("[3] 第一个实例应收到唤出信号")
    hit, t2 = False, time.time()
    while time.time() - t2 < 12:
        ln = a.stdout.readline()
        if not ln:
            break
        if ln.strip() == "ACTIVATED":
            hit = True
            break
    ok("首个实例收到 ACTIVATED", hit)

    print("[4] 收尾：第一个实例被挡下时也能正常退出")
    try:
        a.terminate()
        a.wait(timeout=8)
    except Exception:
        try:
            a.kill()
        except Exception:
            pass
    ok("首个实例已回收", a.poll() is not None)

    print("\n结果：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  失败：" + f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
