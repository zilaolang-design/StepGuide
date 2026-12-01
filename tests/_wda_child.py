# 子进程：显示一个带 WDA 排除的窗口，然后睡 6 秒
import ctypes, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")
from PySide6.QtWidgets import QApplication, QLabel
from PySide6.QtCore import Qt
app = QApplication([])
lab = QLabel("OTHER PROC WDA")
lab.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
lab.setStyleSheet("background:#e0522a; color:#fff; font-size:18px;")
lab.resize(400, 80)
lab.move(300, 500)
lab.show()
app.processEvents()
ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(lab.winId())), 0x11)
print("ready", flush=True)
time.sleep(6)
