# -*- coding: utf-8 -*-
"""v2.13 系统声音（回环采集）回归。

最重要的不是「一定能录到系统声音」（取决于声卡/驱动/是否装了 soundcard），
而是：**采不到的时候必须优雅降级，原有麦克风录音、点击音效、视频编码
一个都不能受影响**。另外把多音轨混合、启动偏移对齐、软限幅钉住。
"""
import inspect
import os
import sys
import tempfile
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="stepguide_loopback_")
os.environ["USERPROFILE"] = TMP
os.environ["HOME"] = TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import clicksfx, loopback, recorder  # noqa: E402

FAILS = []


def check(label, ok, extra=""):
    print("  %-54s %s %s" % (label, "OK" if ok else "FAIL", extra))
    if not ok:
        FAILS.append(label)


def tone_wav(path, seconds=1.0, freq=1000.0, amp=8000, rate=16000):
    n = int(seconds * rate)
    i = np.arange(n)
    a = (amp * np.sin(2 * np.pi * freq * i / rate)).astype("<i2")
    clicksfx.write_wav(path, a, rate)
    return path


def test_probe():
    print("[1] 后端探测：格式 / 假阳性防护 / 提示")
    ok, msg = loopback.available_info()
    check("返回 (bool, str)", isinstance(ok, bool) and isinstance(msg, str),
          "%s · %s" % (ok, msg[:56]))
    check("探测不抛异常、说明非空", bool(msg.strip()))
    dev = loopback._sd_loopback_device()
    if dev:
        p = loopback._probe_sd(dev[0])
        check("试开流返回 bool 且不抛异常", isinstance(p, bool),
              "%s / probe=%s" % (dev[1][:28], p))
        if not p:
            check("打不开的设备不会被当成唯一可用后端",
                  not ok or "sounddevice" not in msg, msg[:44])
    else:
        check("没有立体声混音设备时也能优雅返回", True)
    check("降级提示里给出可操作建议",
          "soundcard" in loopback.HINT_INSTALL or "立体声混音"
          in loopback.HINT_INSTALL)
    backend, _detail = loopback._pick_backend()
    check("后端名合法（空=不可用）",
          backend in ("", "soundcard", "pyaudiowpatch", "sounddevice"),
          backend or "(none)")


def test_write():
    print("[2] float32 采集缓冲 → int16 单声道 wav")
    p = os.path.join(TMP, "raw.wav")
    t = loopback.LoopbackTap()
    t._wf = wave.open(p, "wb")
    t._wf.setnchannels(1)
    t._wf.setsampwidth(2)
    t._wf.setframerate(loopback.RATE)
    t._write(np.array([[0.5, 0.5], [-0.25, -0.25]], dtype=np.float32))
    check("双声道自动取均值", t._frames == 2, str(t._frames))
    check("峰值统计正确", 16000 < t.peak < 17000, str(t.peak))
    t._close()
    a = clicksfx.read_wav(p)
    check("写盘数值正确", a is not None and len(a) == 2
          and abs(int(a[0]) - 16383) < 5 and abs(int(a[1]) + 8191) < 5,
          str(a))
    t2 = loopback.LoopbackTap()
    t2._write(np.zeros((3, 2), dtype=np.float32))
    check("没打开 wav 时不崩", t2._frames == 0)


def test_mix_tracks():
    print("[3] 多音轨混合：偏移对齐 / 叠加 / 软限幅")
    a = tone_wav(os.path.join(TMP, "a.wav"), 1.0)
    b = tone_wav(os.path.join(TMP, "b.wav"), 0.5, freq=500.0)
    out = os.path.join(TMP, "mix.wav")
    sec = loopback.mix_tracks([a, b], out, offsets=[0.2, 0.0])
    m = clicksfx.read_wav(out)
    check("返回秒数且覆盖最晚结束的轨", sec >= 1.19, str(sec))
    check("输出长度足够", len(m) >= int(1.19 * 16000), str(len(m)))
    check("偏移生效：0.10s 处只有 B",
          int(np.abs(m[int(0.10 * 16000):int(0.15 * 16000)]
                     .astype(np.int32)).max()) > 3000)
    check("0.30s 处 A+B 叠加",
          int(np.abs(m[int(0.30 * 16000):int(0.35 * 16000)]
                     .astype(np.int32)).max()) > 8000)
    check("0.90s 处仍有 A",
          int(np.abs(m[int(0.90 * 16000):int(0.95 * 16000)]
                     .astype(np.int32)).max()) > 3000)
    check("不削波", int(np.abs(m.astype(np.int32)).max()) <= 32767)
    check("原始轨未被改写",
          int(np.abs(clicksfx.read_wav(a).astype(np.int32)).max()) == 8000)
    check("缺文件的轨按静音处理",
          loopback.mix_tracks([os.path.join(TMP, "none.wav"), b],
                              os.path.join(TMP, "mix2.wav")) > 0)
    check("空列表返回 0",
          loopback.mix_tracks([], os.path.join(TMP, "mix3.wav")) == 0.0)
    # 软限幅：两条满幅轨叠加也不能溢出
    c_path = os.path.join(TMP, "c.wav")
    clicksfx.write_wav(c_path, np.full(1600, 32000, dtype="<i2"))
    loopback.mix_tracks([c_path, c_path], os.path.join(TMP, "loud.wav"))
    loud = clicksfx.read_wav(os.path.join(TMP, "loud.wav"))
    check("两条轨叠加被限幅（峰值顶到 32767 而不溢出）",
          32000 <= int(np.abs(loud.astype(np.int32)).max()) <= 32767,
          str(int(np.abs(loud.astype(np.int32)).max())))


def test_degrade():
    print("[4] 无后端时优雅降级，不动任何原有链路")
    old = loopback._pick_backend
    loopback._pick_backend = lambda: ("", loopback.HINT_INSTALL)
    try:
        t = loopback.LoopbackTap()
        got = t.start(os.path.join(TMP, "should_not_exist.wav"))
        check("start 返回 False", got is False)
        check("error 有明确说明", bool(t.error.strip()), t.error[:60])
        check("没有留下 wav 文件",
              not os.path.isfile(os.path.join(TMP, "should_not_exist.wav")))
        check("stop() 安全且返回 0", t.stop() == 0.0)
        ok, msg = loopback.available_info()
        check("available_info 报不可用", ok is False and bool(msg))
    finally:
        loopback._pick_backend = old
    src = inspect.getsource(recorder)
    check("recorder 顶层导入 loopback", "from . import loopback" in src)
    check("系统声音默认关闭",
          'cfg.get("clip_system_audio", False)' in src)
    check("启动失败只写提示、不中断录制",
          "系统声音不可用（%s），本次仅录麦克风" in src)
    check("麦克风链路仍然是独立分支",
          "if want_mp4 and want_audio and media.ffmpeg_exe():" in src
          and "tap = _AudioTap(device)" in src)
    check("收尾按启动偏移混轨",
          "loopback.mix_tracks([sys_wav, mux_audio_src]" in src
          and "offsets=[off, 0.0]" in src)
    check("混合后才改 mux 音源",
          "mux_audio_src = mix_path" in src)
    check("异常分支也会停掉采集线程",
          "if sys_tap is not None:\n                sys_tap.stop()" in src)
    check("收尾清理所有临时音轨",
          "for p in (mux_path, sfx_path, mix_path, sys_wav):" in src)
    check("静音判定把系统声音算进去",
          "sys_peak < _SILENCE_PEAK" in src)
    check("没有后端也不影响 mux 主流程",
          "if tap is not None or has_sfx or sys_tap is not None:" in src)
    with open(os.path.join(ROOT, "app", "ui", "main_window.py"),
              encoding="utf-8") as _f:
        s = _f.read()
    check("设置页开关接了可用性探测",
          "loopback.available_info()" in s and "_on_clip_system_audio_cfg" in s)


def main():
    for fn in (test_probe, test_write, test_mix_tracks, test_degrade):
        fn()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("SYSTEM AUDIO / LOOPBACK TEST OK")


if __name__ == "__main__":
    main()
