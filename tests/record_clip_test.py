# -*- coding: utf-8 -*-
"""新建教程「同时录屏」回归（v2.14 追加）。

用户原话："在新建教程时，增加可以同时录屏的选项！这样可以做到新教程可能
同时截取步骤与对应录屏！"

钉住的行为：
  1. 旧数据模型仍兼容：Step.clip_at / Guide.session_rec 能存盘读回；旧全程录像
     教程仍可在编辑器里回放对应时刻。
  2. 旧引擎 API 保留：start_session_clip / F8 片段录屏行为不变，避免老教程/老调用坏。
  3. 新建教程首页勾选「同时录屏」：不再启动 CaptureEngine + 全程录像，而是打开
     编辑器并调用详细功能的「本步录屏」流程（单个 ClipRecorder、track_pages=True）。
  4. 首页默认关、写回配置；勾选后 _start_recording / _really_start 正确接线。
  5. 本步录屏默认选项：MP4、不限时长、跟随全局录屏设置、倒计时后开始。
  6. 编辑器「播放」：本页没自己的片段时仍回退旧全程录像，从 clip_at 对应秒起播。
"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_recclip_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import capture as cap  # noqa: E402
from app.core import cliplib, media, storage  # noqa: E402

app = QApplication.instance() or QApplication([])

FAILS = []


def check(label, ok, extra=""):
    print("  %-56s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def make_mp4(dst, secs=2):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                    "-y", "-f", "lavfi", "-i",
                    "color=c=gray:s=160x90:d=%d:r=10" % secs,
                    "-pix_fmt", "yuv420p", dst], capture_output=True)
    return dst


def make_poster(dst):
    Image.new("RGB", (640, 360), (20, 30, 40)).save(dst, "PNG")
    return dst


def clip_info(guide, name, poster_name, dur=2.0):
    return {"video": name, "gif": "", "poster": poster_name,
            "duration": dur, "segments": [name], "seg_durs": [dur],
            "has_audio": False, "audio_sec": 0.0, "voice": "",
            "dir": guide.clips_dir}


# ======================================================================
def test_model():
    print("== 1. 数据模型：Step.clip_at / Guide.session_rec ==")
    s = storage.Step(idx=1, image="", title="步骤 1")
    check("Step.clip_at 默认 -1（未关联）", s.clip_at == -1.0, str(s.clip_at))
    old = storage.Step.from_dict({"idx": 1, "image": "", "title": "老数据"})
    check("老教程缺 clip_at 字段读成 -1", old.clip_at == -1.0)
    s2 = storage.Step(idx=2, image="", title="步骤 2", clip_at=12.5)
    check("clip_at 进 to_dict", s2.to_dict().get("clip_at") == 12.5)
    check("clip_at 读回来不变",
          storage.Step.from_dict(s2.to_dict()).clip_at == 12.5)

    g = storage.Guide(name="模型测试", category="默认分类")
    g.save()
    check("新教程 session_rec 默认空", g.session_rec == {})
    check("没全程录屏时 session_video_path 为空",
          g.session_video_path() == "")
    g.steps.append(storage.Step(idx=1, image="", title="步骤 1", clip_at=3.0))
    g.session_rec = {"clip_id": "abc", "file": "clip_abc.mp4",
                     "seconds": 9.0, "created": g.created}
    g.save()
    g2 = storage.Guide.load(g.guid)
    check("session_rec 存盘读回一致",
          (g2.session_rec or {}).get("clip_id") == "abc"
          and float(g2.session_rec.get("seconds", 0)) == 9.0,
          str(g2.session_rec))
    check("步骤的 clip_at 跟着存盘读回", g2.steps[0].clip_at == 3.0)


def test_engine_session():
    print("== 2. 引擎：start_session_clip / 偏移 / 失败复位 ==")
    eng = cap.CaptureEngine()
    calls = {}

    def fake_start(guide, max_seconds=None, fps=12, fmt="mp4", **kw):
        calls.update(guide=guide, max_seconds=max_seconds, fps=fps,
                     fmt=fmt, kw=kw)
        eng.clip.running = True
        eng.clip.started_at = time.time() - 3.0

    eng.clip.start = fake_start
    g = storage.Guide(name="引擎测试")

    check("没在录制时拒绝启动", eng.start_session_clip() is False)
    check("没在录制时也不会启动录屏器", not calls)

    eng.running = True
    eng._guide = g
    check("录制中能启动同时录屏", eng.start_session_clip() is True)
    check("录到底（不限时长）", calls.get("max_seconds") is None)
    check("帧率来自配置且合法", 1 <= int(calls.get("fps") or 0) <= 60,
          str(calls.get("fps")))
    check("不按体积分段（整段一个文件）", calls["kw"].get("seg_mb") == 0)
    check("默认不抢麦克风（讲解由同时录音负责）",
          calls["kw"].get("audio") is False)
    check("带上遮罩 / 光标跟随配置",
          calls["kw"].get("mask") is eng.mask
          and calls["kw"].get("cursor") is True)
    check("标记为全程录屏并记住所属教程",
          eng._session_clip is True and eng._clip_guide is g)
    off = eng._clip_offset()
    check("偏移对齐到录像时间轴（约 3 秒）", 2.8 <= off <= 3.8, str(off))
    check("重复调用不会重复开录", eng.start_session_clip() is False)

    eng._on_clip_failed("boom")
    check("启动失败后状态复位、不卡死",
          eng._session_clip is False and eng._clip_guide is None)

    eng._session_clip = False
    eng.running = False
    eng.clip.running = False
    check("没在录时偏移为 -1", eng._clip_offset() == -1.0)


def test_session_done():
    print("== 3. 收尾：全程录像入库 + 成页 + 每页对应 ==")
    g = storage.Guide(name="同时录屏教程", category="默认分类")
    g.steps = [
        storage.Step(idx=1, image="", title="步骤 1", clip_at=0.5),
        storage.Step(idx=2, image="", title="步骤 2", clip_at=4.25),
        storage.Step(idx=3, image="", title="步骤 3", clip_at=9.0),
    ]
    g.save()
    make_mp4(os.path.join(g.clips_dir, "session.mp4"), secs=2)
    make_poster(os.path.join(g.clips_dir, "session_poster.png"))

    eng = cap.CaptureEngine()
    saved = []
    eng.clip_saved.connect(lambda d: saved.append(d))
    eng._session_clip = True
    eng._clip_guide = g
    eng._last_row = 2
    eng._on_clip_done(clip_info(g, "session.mp4", "session_poster.png"))

    rec = g.session_rec or {}
    check("教程记下全程录像引用", bool(rec.get("file")) and bool(rec.get("clip_id")),
          str(rec)[:90])
    check("录像收编进素材库（跨教程可复用）",
          cliplib.find_by_file(rec.get("file")) is not None)
    lib = cliplib.find_by_file(rec.get("file")) or {}
    check("素材库标题带教程名 · 全程录屏",
          lib.get("title") == "同时录屏教程 · 全程录屏", lib.get("title", ""))
    check("session_video_path 能定位到录像文件",
          bool(g.session_video_path()) and os.path.isfile(g.session_video_path()))
    check("步骤数 3 → 4（追加一页录屏）", len(g.steps) == 4, str(len(g.steps)))
    last = g.steps[-1]
    check("新增页是录屏页（kind=clip，视频铺满画布）",
          last.kind == "clip" and last.video == rec.get("file")
          and last.clip_box[0] == 0 and last.clip_box[1] == 0,
          "%s %s %s" % (last.kind, last.video, last.clip_box))
    check("录屏页标题写明「全程录屏」", last.title.startswith("全程录屏"),
          last.title)
    check("原步骤的对应时刻原样保留",
          [s.clip_at for s in g.steps[:3]] == [0.5, 4.25, 9.0],
          str([s.clip_at for s in g.steps[:3]]))
    check("步骤号重排为 1..4", [s.idx for s in g.steps] == [1, 2, 3, 4])
    check("clip_saved 通知带 guid / session / 新页号",
          len(saved) == 1 and saved[0].get("guid") == g.guid
          and saved[0].get("session") is True and saved[0].get("new_page") is True
          and saved[0].get("idx") == 4, str(saved))
    check("状态位复位", eng._session_clip is False and eng._clip_guide is None)
    g2 = storage.Guide.load(g.guid)
    check("落盘后再读：session_rec / clip_at 都在",
          bool((g2.session_rec or {}).get("file"))
          and [s.clip_at for s in g2.steps[:3]] == [0.5, 4.25, 9.0]
          and g2.steps[-1].kind == "clip")

    print("  -- 一页都没截到也不丢录像 --")
    g0 = storage.Guide(name="只录了屏")
    g0.save()
    make_mp4(os.path.join(g0.clips_dir, "only.mp4"), secs=1)
    make_poster(os.path.join(g0.clips_dir, "only_poster.png"))
    eng._session_clip = True
    eng._clip_guide = g0
    eng._last_row = None
    eng._on_clip_done(clip_info(g0, "only.mp4", "only_poster.png", 1.0))
    check("空教程也能留下「全程录屏」第 1 页",
          len(g0.steps) == 1 and g0.steps[0].kind == "clip"
          and g0.steps[0].idx == 1 and g0.steps[0].title.startswith("全程录屏"),
          str([(s.idx, s.kind, s.title) for s in g0.steps]))
    check("空教程也记下了 session_rec", bool((g0.session_rec or {}).get("file")))


def test_legacy_f8():
    print("== 4. 兼容：F8 片段录屏照旧 ==")
    g = storage.Guide(name="F8 老流程")
    g.steps = [storage.Step(idx=1, image="", title="步骤 1", clip_at=2.0)]
    g.save()
    make_mp4(os.path.join(g.clips_dir, "f8.mp4"), secs=1)
    make_poster(os.path.join(g.clips_dir, "f8_poster.png"))
    eng = cap.CaptureEngine()
    saved = []
    eng.clip_saved.connect(lambda d: saved.append(d))
    eng._session_clip = False
    eng._clip_guide = g
    eng._last_row = 0
    eng._on_clip_done(clip_info(g, "f8.mp4", "f8_poster.png", 1.0))
    check("F8：有步骤 → 照旧单独成一页",
          len(g.steps) == 2 and g.steps[1].kind == "clip"
          and g.steps[1].title.startswith("录屏 "), str([s.title for s in g.steps]))
    check("F8：不写 session_rec（那是全程录屏专用）", g.session_rec == {})
    check("F8：原步骤 clip_at 不被改动", g.steps[0].clip_at == 2.0)
    check("F8 通知 session=False",
          saved and saved[-1].get("session") is False)

    g2 = storage.Guide(name="F8 没步骤")
    g2.save()
    make_mp4(os.path.join(g2.clips_dir, "n.mp4"), secs=1)
    eng._session_clip = False
    eng._clip_guide = g2
    eng._last_row = None
    eng._on_clip_done(clip_info(g2, "n.mp4", "", 1.0))
    check("F8：一页都没截到就丢弃（老行为）", len(g2.steps) == 0)
    check("F8：不会误写 session_rec", g2.session_rec == {})


def test_main_window():
    print("== 5. 主窗口：首页勾选项 / 持久化 / 接线 / 编辑器刷新 ==")
    from app.ui import main_window as mw
    win = mw.MainWindow()
    app.processEvents()
    try:
        check("首页有「同时录屏」勾选项", hasattr(win, "chk_clip_home"))
        txt = win.chk_clip_home.text() if hasattr(win, "chk_clip_home") else ""
        check("文案说明走详细功能的「本步录屏」稳定流程",
              "同时录屏" in txt and "本步录屏" in txt and "稳定流程" in txt, txt)
        check("默认不勾（不改变默认行为）", win.chk_clip_home.isChecked() is False)
        check("和「同时录音」并排放在新建教程表单里",
              win.chk_clip_home.parent() is win.chk_voice_home.parent())

        win.chk_clip_home.setChecked(True)
        app.processEvents()
        check("勾选写回配置并落盘",
              win.cfg.get("record_clip") is True
              and storage.load_config().get("record_clip") is True)
        win.chk_clip_home.setChecked(False)
        app.processEvents()
        check("取消勾选写回 False",
              win.cfg.get("record_clip") is False
              and storage.load_config().get("record_clip") is False)

        # ---- _really_start 接线：勾选后只进编辑器本步录屏，不启动截图引擎 ----
        calls = []
        win.engine.start = lambda g, m=None, *a, **k: calls.append(("start", g.guid, m))
        win.engine.start_session_clip = lambda: calls.append(("clip",)) or True
        win._start_editor_recording = lambda g: calls.append(("editor", g.guid)) or True
        win._mask_refresh_later = lambda *a, **k: None
        for m in ("show", "raise_", "place_bottom_right", "set_count",
                  "set_manual_paused"):
            setattr(win.overlay, m, lambda *a, **k: None)

        g = storage.Guide(name="接线测试")
        g.save()
        win._really_start(g, mw.AUTO, True)
        check("勾了：只进入编辑器「本步录屏」",
              calls == [("editor", g.guid)], str(calls))
        calls.clear()
        win._really_start(g, mw.AUTO)
        check("没勾：仍只启动原截图引擎",
              [c[0] for c in calls] == ["start"], str(calls))

        # ---- _start_editor_recording：实际给编辑器设置本步录屏默认选项 ----
        class FakeRecEd(object):
            def __init__(self):
                self.flow = None
            def _do_start_record(self):
                pass
            def _begin_flow(self, label, action):
                self.flow = (label, action)
            def close(self):
                pass

        fake = FakeRecEd()
        win.editors[g.guid] = fake
        win._open_editor = lambda guid: None
        # 恢复真实 helper（上面为接线测试打过桩）
        from app.ui.main_window import MainWindow as _MW
        ok = _MW._start_editor_recording(win, g)
        check("本步录屏启动成功", ok is True)
        check("默认 MP4 / 不限时长 / 跟随全局录屏设置",
              fake._clip_fmt == "mp4" and fake._clip_seconds is None
              and fake._clip_monitor == int(win.cfg.get("clip_monitor", 0) or 0)
              and fake._clip_audio == bool(win.cfg.get("clip_audio", False)))
        check("新教程按独立录屏页收尾", fake._clip_new_step is True)
        check("复用编辑器倒计时流程", fake.flow is not None
              and fake.flow[0] == "准备本步录屏"
              and fake.flow[1] == fake._do_start_record, str(fake.flow))
        win.editors.pop(g.guid, None)

        # ---- 首页「开始录制」把勾选状态带下去 ----
        calls.clear()
        win._start_editor_recording = lambda guide: calls.append(("editor", guide.guid)) or True
        win.chk_clip_home.setChecked(True)
        app.processEvents()
        win.ed_name.setText("同时录屏接线")
        win._start_recording()
        t0 = time.time()
        while time.time() - t0 < 1.6 and not calls:
            app.processEvents()
            time.sleep(0.02)
        check("点开始录制 → 900ms 后进入本步录屏",
              calls and calls[0][0] == "editor", str(calls))
        check("新教程已按名称落盘",
              any(x.name == "同时录屏接线" for x in storage.Guide.list_all()))
        win.chk_clip_home.setChecked(False)
        app.processEvents()

        # ---- 录屏收尾：刷出已开着的编辑器并选中新页 ----
        class FakeEd(object):
            def __init__(self):
                self.guide = type("G", (), {"steps": [1, 2, 3, 4]})()
                self.rows = []

            def reload(self, row=None):
                self.rows.append(row)

        ed = FakeEd()
        win.editors["guid-x"] = ed
        win._on_clip_saved({"idx": 4, "duration": 12.5, "video": "clip_x.mp4",
                            "new_page": True, "guid": "guid-x",
                            "session": True})
        check("已开着的编辑器刷新并选中新增录屏页", ed.rows == [3], str(ed.rows))
        check("状态栏提示全程录屏已对应到每一步",
              "全程录屏" in win.statusBar().currentMessage(),
              win.statusBar().currentMessage())
        win.editors.pop("guid-x", None)

        # ---- 同时录屏激活原录屏工具条：暂停/继续/抓拍/新开项目 ----
        test_clip_bar_controls(win)
    finally:
        win.close()
        # 主窗口常驻的全局截图监听是 pynput 线程：进程退出前先停掉，
        # 否则 os._exit 时 hook 线程还在遍历消息队列，偶发访问冲突（rc=139）
        try:
            ln = getattr(win, "_snap_listener", None)
            if ln is not None:
                ln.stop()
        except Exception:
            pass


def test_editor_play_fallback():
    print("== 6. 编辑器「播放」回退到全程录屏并从对应秒起播 ==")
    from app.ui import editor as edmod
    from app.ui.editor import StepEditor

    src = make_mp4(os.path.join(TMP, "lib_src.mp4"), secs=1)
    rec = cliplib.add_file(src, title="全程录像", move=False)
    g = storage.Guide(name="播放测试")
    g.steps = [
        storage.Step(idx=1, image="", title="步骤 1", clip_at=12.5),
        storage.Step(idx=2, image="", title="步骤 2"),        # 没对应
    ]
    g.session_rec = {"clip_id": rec["id"], "file": rec["file"], "seconds": 12.0}

    played, infos = [], []
    old_play = edmod.video_player.play_file
    old_info = edmod.QMessageBox.information

    def fake_play(parent, path, title="", **kw):
        played.append((path, title, kw))
        return "player"

    edmod.video_player.play_file = fake_play
    edmod.QMessageBox.information = staticmethod(
        lambda *a, **k: infos.append(a))

    class Fake(object):
        pass

    try:
        f = Fake()
        f.guide = g
        f.current = 0
        StepEditor._play_clip(f)
        check("没自己的片段时播全程录像", len(played) == 1
              and played[0][0] == g.session_video_path(),
              played[0][0] if played else "没播")
        check("从 clip_at 对应的 12.5 秒起播", played
              and played[0][2].get("start_ms") == 12500, str(played[0][2]) if played else "")
        check("标题写明「对应录屏」和第几步、起播时间",
              played and "对应录屏" in played[0][1] and "0:12.5" in played[0][1],
              played[0][1] if played else "")
        check("能播时不再弹「还没有录屏」", not infos)

        f.current = 1
        StepEditor._play_clip(f)
        check("没对应时刻的页照旧提示没有录屏",
              len(played) == 1 and len(infos) == 1)
    finally:
        edmod.video_player.play_file = old_play
        edmod.QMessageBox.information = old_info


def test_clip_bar_controls(win):
    print("  -- 同时录屏激活原录屏工具条：暂停/继续/抓拍/新开项目 --")
    win._mask_refresh_later = lambda *a, **k: None
    win.engine.running = True
    win.engine._guide = storage.Guide(name="工具条测试")
    win.engine._session_clip = True
    win.engine.clip.running = True     # 桩：不真开录，只让暂停/抓拍找到录像器
    win._on_clip_state(True)
    app.processEvents()
    try:
        check("计时条出现「暂停/继续」按钮", win.clip_bar.btn_pause.isVisible())
        check("计时条出现「抓拍」按钮", win.clip_bar.btn_snap.isVisible())
        check("计时条出现「新开项目」按钮", win.clip_bar.btn_new.isVisible())
        check("提示写明暂停冻结计时", "暂停" in win.clip_bar._tip_text,
              win.clip_bar._tip_text)

        def click_pause():
            win.clip_bar._last_toggle = 0.0   # 绕开连续点击防抖，测试不必 sleep
            win.clip_bar.btn_pause.click()
            app.processEvents()

        click_pause()
        check("点「暂停」→ 录像器画面与计时冻结", win.engine.clip.is_paused)
        check("点「暂停」→ 截步骤也一起暂停", win.engine._manual_pause is True)
        check("按钮变「继续」且提示同步",
              win.clip_bar.btn_pause.text() == "继续"
              and "已暂停" in win.clip_bar.tip.text())
        check("统一暂停状态位为 True", win._session_paused is True)

        click_pause()
        check("点「继续」→ 录像器恢复", not win.engine.clip.is_paused)
        check("点「继续」→ 截图引擎恢复", win.engine._manual_pause is False)
        check("按钮变回「暂停」", win.clip_bar.btn_pause.text() == "暂停")

        win._toggle_capture_pause()       # 教程悬浮条的暂停键
        app.processEvents()
        check("悬浮条暂停同步冻结录像并改计时条按钮",
              win.engine.clip.is_paused
              and win.clip_bar.btn_pause.text() == "继续")
        win._toggle_capture_pause()
        app.processEvents()
        check("悬浮条继续同步恢复录像", not win.engine.clip.is_paused
              and win.clip_bar.btn_pause.text() == "暂停")

        shots, news = [], []
        win._manual_shot = lambda: shots.append(1)
        win._capture_new_project = lambda: news.append(1)
        win.clip_bar.btn_snap.click()
        app.processEvents()
        check("「抓拍」按钮抓一步进当前教程", shots == [1])
        win.clip_bar.btn_new.click()
        app.processEvents()
        check("「新开项目」复用教程流程", news == [1])
        win.engine.clip.snap_ui_requested.emit()
        check("clip_snap 快捷键也抓一步进教程", shots == [1, 1])

        click_pause()                     # 暂停中点「结束」提前停录像
        win._on_clip_state(False)
        app.processEvents()
        check("收尾复位：按钮隐藏 / 暂停态清空 / 截步骤恢复",
              not win.clip_bar.btn_pause.isVisible()
              and not win.clip_bar.btn_new.isVisible()
              and not win.clip_bar.btn_snap.isVisible()
              and win._session_paused is False
              and win.engine._manual_pause is False)
    finally:
        win.engine.clip.running = False
        win.engine._session_clip = False
        win.engine.running = False


def main():
    test_model()
    test_engine_session()
    test_session_done()
    test_legacy_f8()
    test_main_window()
    test_editor_play_fallback()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        return 1
    print("RECORD CLIP TEST OK")
    return 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    sys.exit(rc)
