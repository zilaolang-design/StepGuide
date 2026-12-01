# -*- coding: utf-8 -*-
"""单实例守卫：第二次启动不再开新进程，而是把已经在跑的那个窗口唤到前台。

为什么需要：程序关窗是"缩到托盘"（常驻），用户从桌面快捷方式再点一次时，
如果没做检查就会起第二个进程 —— 任务管理器里两个 StepGuide、托盘里两个图标、
两份 pynput 键盘钩子，内存直接翻倍。

做法：命名管道（QLocalServer / QLocalSocket，Windows 下是 \\\\.\\pipe\\...）。
首个实例 listen()，第二个实例连上去发一个 "show" 就自杀。
"""
import getpass
import hashlib
import os

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

MSG_SHOW = b"show"
NAME_PREFIX = "StepGuide_Single_"


def _server_name(tag=""):
    """管道名。带用户名哈希，多用户同机互不干扰；tag 供测试/调试隔离用。

    管道名只能用 ASCII，所以中文应用名不进名字，只取哈希。
    """
    try:
        user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    except Exception:
        user = ""
    if not user:
        try:
            user = getpass.getuser()
        except Exception:
            user = "default"
    raw = "StepGuide|%s|%s" % (user, tag)
    digest = hashlib.md5(raw.encode("utf-8", "ignore")).hexdigest()[:12]
    return NAME_PREFIX + digest


def multi_allowed():
    """调试/开发时想同时开两个（比如比对界面）：设 STEPGUIDE_ALLOW_MULTI=1。"""
    return str(os.environ.get("STEPGUIDE_ALLOW_MULTI", "")).strip() not in ("", "0", "false", "False")


class SingleInstance(QObject):
    """首个实例持有一个 QLocalServer；收到第二个实例的消息就 emit activated。"""

    activated = Signal()

    def __init__(self, tag="", parent=None):
        super().__init__(parent)
        self.name = _server_name(tag)
        self._server = None
        self._conns = set()

    # ---------- 对外 ----------
    def try_acquire(self):
        """True = 我是第一个实例（继续启动）；False = 已有实例（已通知它唤出窗口）。"""
        if multi_allowed():
            return True
        if self._notify_running():
            return False
        # 没人在跑：清掉可能残留的管道名（上次崩溃退出留下的）再监听
        try:
            QLocalServer.removeServer(self.name)
        except Exception:
            pass
        srv = QLocalServer(self)
        try:
            srv.setSocketOptions(QLocalServer.UserAccessOption)
        except Exception:
            pass
        if not srv.listen(self.name):
            # 双击挨得太近：对方可能刚抢到管道名 → 再确认一次，别真起第二个
            if self._notify_running():
                srv.deleteLater()
                return False
            # 其它原因（权限/管道被占）也别让用户完全用不了：当首实例继续跑
            print("[single] 监听失败，跳过单实例检查：%s" % srv.errorString())
            srv.deleteLater()
            return True
        srv.newConnection.connect(self._on_new_connection)
        self._server = srv
        return True

    def close(self):
        for c in list(self._conns):
            try:
                c.close()
            except Exception:
                pass
        self._conns.clear()
        srv, self._server = self._server, None
        if srv is not None:
            try:
                srv.close()
                QLocalServer.removeServer(self.name)
            except Exception:
                pass

    # ---------- 内部 ----------
    def _notify_running(self):
        """能连上说明已有实例；发一条 show 让它把窗口弄出来。"""
        sock = QLocalSocket()
        try:
            sock.connectToServer(self.name)
            if not sock.waitForConnected(400):
                return False
            sock.write(MSG_SHOW)
            sock.flush()
            sock.waitForBytesWritten(400)
        except Exception:
            return False
        finally:
            try:
                sock.disconnectFromServer()
                if sock.state() != QLocalSocket.UnconnectedState:
                    sock.waitForDisconnected(200)
            except Exception:
                pass
            sock.deleteLater()
        return True

    def _on_new_connection(self):
        while self._server is not None and self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                break
            self._conns.add(conn)
            conn.readyRead.connect(lambda c=conn: self._read(c))
            conn.disconnected.connect(lambda c=conn: self._drop(c))
            # 对方可能写完就断，数据已经在缓冲区里，主动读一次
            self._read(conn)

    def _read(self, conn):
        try:
            data = bytes(conn.readAll())
        except Exception:
            data = b""
        if not data:
            return
        if MSG_SHOW in data and not getattr(conn, "_stepped", False):
            try:
                conn._stepped = True
            except Exception:
                pass
            self.activated.emit()

    def _drop(self, conn):
        self._conns.discard(conn)
        try:
            conn.deleteLater()
        except Exception:
            pass
