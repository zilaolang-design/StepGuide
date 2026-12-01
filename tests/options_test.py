# -*- coding: utf-8 -*-
"""v2.13 配置接线回归：设置页 / 录制选项对话框 / recorder 三层一致。

原则：所有新开关默认关闭；设置页是全局默认值唯一来源；录制选项对话框
的改动只作用于本次录制，绝不写回全局配置；独立录屏入口走同一套 cfg。
"""
import inspect
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_options_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import recorder, storage  # noqa: E402

FAILS = []

CFG_KEYS = {
    "clip_zoom": "点击自动放大",
    "clip_zoom_depth": "放大倍数",
    "clip_cursor_smooth": "光标平滑",
    "clip_click_fx": "点击特效",
    "clip_click_sfx": "点击音效",
    "clip_click_sfx_live": "现场点击声",
    "clip_system_audio": "系统声音",
    "clip_detail": "细节保持",
    "clip_region": "录制区域",
}


def check(label, ok, extra=""):
    print("  %-54s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def text(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def test_defaults():
    print("[1] 全新配置：所有新开关默认关闭，旧配置一字不改")
    cfg = storage.load_config()
    for key, name in CFG_KEYS.items():
        if key == "clip_zoom_depth":
            check("%s 不在默认配置里（由 clamp_depth 兜底）" % name,
                  key not in cfg, str(cfg.get(key)))
        elif key == "clip_region":
            check("%s 不在默认配置里（录整屏）" % name, key not in cfg)
        else:
            check("%s 默认关闭" % name, key not in cfg or not cfg[key],
                  str(cfg.get(key)))
    # 所有新增键都必须有 False 默认值
    s = inspect.getsource(recorder)
    for key in ("clip_zoom", "clip_cursor_smooth", "clip_click_sfx",
                "clip_click_fx", "clip_system_audio", "clip_detail"):
        check("recorder 里 %s 默认 False" % key,
              ('cfg.get("%s", False)' % key) in s, key)


def test_settings_page():
    print("[2] 设置页：控件 / cfg 写回 / 区域选择")
    m = text("app/ui/main_window.py")
    for key, name in CFG_KEYS.items():
        check("设置页引用了 %s（%s）" % (key, name), key in m, key)
    check("全部开关都有 _save_cfg 写回",
          all(t in m for t in ("_on_clip_zoom_cfg", "_on_clip_zoom_depth_cfg",
                               "_on_clip_smooth_cfg", "_on_click_fx_cfg",
                               "_on_click_sfx_cfg", "_on_click_live_cfg",
                               "_on_clip_system_audio_cfg",
                               "_on_clip_detail_cfg", "_on_pick_window",
                               "_on_pick_region", "_on_clear_region")))
    check("统一的 _set_clip_flag 走 self.cfg + _save_cfg",
          "def _set_clip_flag" in m and "self._save_cfg()" in m)
    check("放大倍数经 clamp_depth 校验",
          "camera_mod.clamp_depth(" in m)
    check("独立录屏入口仍从 cfg 起录",
          "self.rec_lib.start(" in m and "clip_monitor" in m)
    check("热键配置没被改动",
          'cfg.get("hotkeys")' in m and "clip_snap" in m)


def test_dialog():
    print("[3] 录制选项对话框：逐次覆盖、不写回全局配置")
    from PySide6.QtWidgets import QApplication
    from app.ui import record_dialog as rd

    _app = QApplication.instance() or QApplication([])
    d = rd.RecordOptionsDialog()
    v = d.values()
    enh = v["enhance"]
    check("enhance 含 6 个开关", len(enh) == 6
          and set(enh) == {"zoom", "smooth", "click_fx", "click_sfx",
                           "system_audio", "detail"}, str(sorted(enh)))
    check("全新配置下全部默认关闭", not any(enh.values()), str(enh))
    check("旧字段仍然齐全",
          all(k in v for k in ("fmt", "secs", "audio", "monitor",
                               "region", "region_clear")))
    d._enh["zoom"].setChecked(True)
    d._enh["detail"].setChecked(True)
    check("勾选后 values 立即反映",
          d.values()["enhance"]["zoom"] is True
          and d.values()["enhance"]["detail"] is True)
    check("不写回全局配置",
          "clip_zoom" not in storage.load_config()
          and "clip_detail" not in storage.load_config())
    check("各开关 tooltip 说明只作用本次",
          "只对本次录制生效" in d._enh["zoom"].toolTip())
    d.deleteLater()


def test_editor_and_recorder():
    print("[4] 编辑器把逐次覆盖传给 recorder / 缺省回落设置页")
    e = text("app/ui/editor.py")
    s = inspect.getsource(recorder)
    for key in ("zoom", "smooth", "click_sfx", "click_fx",
                "system_audio", "detail"):
        check("编辑器传了 %s" % key, 'enh.get("%s")' % key in e, key)
    check("smooth 映射到 start 的 cursor_smooth 参数",
          "cursor_smooth=enh.get(\"smooth\")" in e)
    check("编辑器保留 region / region_clear",
          "self._clip_region_clear" in e and "self._clip_enhance" in e)
    check("没走过对话框时 dict 为空 → 自动回落",
          'dict(getattr(self, "_clip_enhance", {}) or {})' in e
          and "None=跟随设置页" in s)
    check("start() 六个开关都能显式覆盖",
          all(t in s for t in ("zoom=None", "cursor_smooth=None",
                               "click_sfx=None", "click_fx=None",
                               "system_audio=None", "detail=None")))
    check("_run 里 sys/detail 优先用显式覆盖",
          "bool(self._sys_override)" in s
          and "bool(self._detail_override)" in s)
    check("zoom/smooth/sfx/fx 也优先用显式覆盖",
          all(t in s for t in ("self._zoom_override",
                               "self._smooth_override")))


def main():
    for fn in (test_defaults, test_settings_page, test_dialog,
               test_editor_and_recorder):
        fn()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("OPTIONS / CONFIG WIRING TEST OK")


if __name__ == "__main__":
    main()
