# -*- coding: utf-8 -*-
"""单实例守卫测试：第二次启动不新起进程，而是唤出已有窗口。

运行：python tests/single_instance_test.py
"""
import os
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_single_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.pop("STEPGUIDE_ALLOW_MULTI", None)

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core.single import SingleInstance, _server_name, multi_allowed  # noqa: E402

PASS, FAIL = [], []
TAG = "unittest-%d" % os.getpid()


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [ok]   " if cond else "  [FAIL] ") + name + ((" " + extra) if extra else ""))


def pump(app, ms=500):
    """QTest.qWait 会饿死别的线程，这里用 processEvents + sleep 空转。"""
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def main():
    app = QApplication.instance() or QApplication([])
    main_src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    mw_src = open(os.path.join(ROOT, "app", "ui", "main_window.py"), encoding="utf-8").read()

    print("[1] 管道名 / 调试开关")
    n1, n2 = _server_name(), _server_name()
    ok("名字稳定（同参数同结果）", n1 == n2, n1)
    ok("名字带用户名哈希前缀", n1.startswith("StepGuide_Single_"), n1)
    ok("名字纯 ASCII（管道名限制）", all(ord(c) < 128 for c in n1))
    ok("不同 tag 得到不同名字", _server_name("a") != _server_name("b"))
    os.environ["STEPGUIDE_ALLOW_MULTI"] = "1"
    ok("STEPGUIDE_ALLOW_MULTI=1 时放行多开", multi_allowed() is True)
    os.environ.pop("STEPGUIDE_ALLOW_MULTI", None)
    ok("默认不允许多开", multi_allowed() is False)

    print("[2] 首个实例拿锁 / 第二个被挡下")
    g1 = SingleInstance(TAG)
    ok("首实例 try_acquire() 为真", g1.try_acquire() is True)

    got = []
    g1.activated.connect(lambda: got.append(1))

    g2 = SingleInstance(TAG)
    ok("第二实例 try_acquire() 为假", g2.try_acquire() is False)
    pump(app, 600)
    ok("首实例收到唤出信号", len(got) == 1, "次数=%d" % len(got))

    # 再来一个也不该重复接管
    g3 = SingleInstance(TAG)
    ok("第三实例同样被挡下", g3.try_acquire() is False)
    pump(app, 400)
    ok("首实例信号累计 2 次", len(got) == 2, "次数=%d" % len(got))

    print("[3] 释放后可以重新拿锁")
    g1.close()
    pump(app, 300)
    g4 = SingleInstance(TAG)
    ok("旧实例 close() 后新实例可拿锁", g4.try_acquire() is True)
    g4.close()
    pump(app, 200)

    print("[4] 没人监听时不该误判")
    lone = SingleInstance(TAG + "-nobody")
    ok("无其它实例 → _notify_running() 为假", lone._notify_running() is False)

    print("[5] 入口接线（源码断言）")
    ok("main.py 用单实例守卫", "SingleInstance()" in main_src and "try_acquire()" in main_src)
    ok("main.py 被挡下时 sys.exit(0)",
       re.search(r"if not guard\.try_acquire\(\):[\s\S]{0,160}?sys\.exit\(0\)", main_src) is not None)
    ok("检查在建窗口之前（不白建界面）",
       main_src.index("try_acquire()") < main_src.index("MainWindow()"))
    ok("信号接到 show_from_second_instance",
       "guard.activated.connect(win.show_from_second_instance)" in main_src)
    ok("退出时释放管道", "aboutToQuit.connect(guard.close)" in main_src)
    ok("第二个实例不建托盘（MainWindow 在检查之后才 import）",
       main_src.index("from app.ui.main_window import MainWindow")
       > main_src.index("try_acquire()"))

    print("[6] 主窗口唤出 / 内存回收")
    ok("MainWindow.show_from_second_instance 存在",
       "def show_from_second_instance(self)" in mw_src)
    ok("录制中不弹窗（只给托盘提示）",
       re.search(r"def show_from_second_instance[\s\S]{0,900}?_tray_tip\(", mw_src) is not None)
    ok("托盘提示走 showMessage", "def _tray_tip(self, msg)" in mw_src and "showMessage" in mw_src)
    ok("缩到托盘后回收内存",
       "def _trim_memory(self)" in mw_src and "self._trim_memory" in mw_src)
    ok("回收前确认还在托盘里（关掉又立刻打开不折腾）",
       "def _trim_if_hidden(self)" in mw_src and "QTimer.singleShot(10000, self._trim_if_hidden)" in mw_src)

    from app.ui.main_window import MainWindow
    dummy = object()

    class _Stub(object):
        def __init__(self, vis):
            self._vis = vis
            self.trimmed = 0

        def isVisible(self):
            return self._vis

        def _trim_memory(self):
            self.trimmed += 1

    shown, hidden = _Stub(True), _Stub(False)
    MainWindow._trim_if_hidden(shown)
    MainWindow._trim_if_hidden(hidden)
    ok("窗口还开着时不回收（省得重开变慢）", shown.trimmed == 0)
    ok("真在托盘里才回收", hidden.trimmed == 1)

    before = None
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        h = k32.GetCurrentProcess()

        def wset():
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            ctypes.WinDLL("psapi").GetProcessMemoryInfo(
                ctypes.c_void_p(h), ctypes.byref(pmc), pmc.cb)
            return int(pmc.WorkingSetSize)

        before = wset()
        MainWindow._trim_memory(dummy)          # 不建窗口，直接跑回收逻辑
        after = wset()
        ok("_trim_memory 可执行且工作集不增大",
           after <= before, "%d → %d KB" % (before // 1024, after // 1024))
    except Exception as exc:
        print("  [skip] 工作集测量不可用：%s" % exc)

    print("[7] 垃圾消息不误触发")
    from PySide6.QtNetwork import QLocalSocket
    g5 = SingleInstance(TAG + "-noise")
    hit = []
    g5.activated.connect(lambda: hit.append(1))
    if g5.try_acquire():
        s = QLocalSocket()
        s.connectToServer(g5.name)
        if s.waitForConnected(400):
            s.write(b"ping-not-a-command")
            s.flush()
            s.waitForBytesWritten(400)
        s.disconnectFromServer()
        pump(app, 400)
        ok("非 show 消息不触发唤出", hit == [], "次数=%d" % len(hit))
        g5.close()
        pump(app, 200)
    else:
        ok("噪声测试实例拿锁", False)

    print("\n结果：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  失败：" + f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
