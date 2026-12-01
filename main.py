# -*- coding: utf-8 -*-
"""StepGuide 步骤宝 — 程序入口。

运行：python main.py（或双击 run.bat）

单实例：程序关窗只是"缩到托盘"常驻，所以再次双击快捷方式时不能真的再起一个
进程（否则两个托盘图标、两份键盘钩子、内存翻倍）。这里用命名管道判断：
已有实例在跑 → 发一条"show"把它唤到前台，本进程直接退出。
"""
import ctypes
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _enable_dpi_awareness():
    """让 Qt 与 pynput 使用同一套物理像素坐标（多屏/缩放必需）。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main():
    _enable_dpi_awareness()
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QFont

    from app.core.single import SingleInstance
    from app.ui.theme import QSS

    app = QApplication(sys.argv)

    # ---- 单实例检查：必须在建窗口之前，第二个实例不该付出建界面的代价 ----
    guard = SingleInstance()
    if not guard.try_acquire():
        # 已经在跑（且已通知它唤出窗口）—— 静默退出，不留第二个托盘图标
        sys.exit(0)

    app.setApplicationName("StepGuide 步骤宝")
    app.setOrganizationName("StepGuide")
    app.setStyleSheet(QSS)
    try:
        app.setFont(QFont("Microsoft YaHei UI", 9))
    except Exception:
        pass

    from app.ui.main_window import MainWindow

    win = MainWindow()
    win.show()
    # 第二个实例点了快捷方式 → 把已有窗口拉到前台
    guard.activated.connect(win.show_from_second_instance)
    app.aboutToQuit.connect(guard.close)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
