# 性能诊断报告（2026-12-05）

> 针对用户反馈的"性能/卡顿"，用合成素材实测四个场景，定位真正瓶颈。
> 结论：**编码与渲染都不是瓶颈，瓶颈在抓屏链路；且 Rust 重写解决不了它。**

## 一、实测数据（1920×1080，10 秒素材）

| 场景 | 耗时 | 实时倍率 | 判断 |
|---|---|---|---|
| 录制编码 · balanced 默认（1600/CRF28/12fps） | 0.50s / 10s | 20× | 编码只占 ~5% CPU |
| 录制编码 · native（源/CRF20/30fps） | 0.72s / 10s | 13.8× | 也很轻松 |
| 成片渲染 · 无剪辑（拷流） | 0.15s / 10s | 67× | — |
| 成片渲染 · 剪两刀 | 1.04s / 10s | 9.6× | 60s 片约 6s |
| 成片渲染 · 加镜头 zoompan | 1.63s / 10s | 6.1× | 60s 片约 16s |
| 冷启动 `import main_window` | 1.34s | — | 启动慢的主因 |

**编码和渲染都比实时快 6~67 倍。Python 解释器不是瓶颈。**

## 二、真正瓶颈：抓屏 + 逐帧特效（不是编码）

实测录制循环每帧的开销（`recorder.py:990` 附近，1920×1080）：

| 环节 | 耗时/帧 | 说明 |
|---|---|---|
| 纯 `sctx.grab(mon)`（mss / GDI） | **33.3 ms** | 抓屏本身，理论上限 30fps |
| `Image.frombytes("RGB", ..., shot.rgb)` | **+8.0 ms** | 全帧拷贝 6MB |
| 合计（max 档不缩放） | **50.2 ms** | 上限 **20 fps** |
| **+ 细节保持 UnsharpMask** | **124.2 ms** | 上限暴跌到 **8 fps** ⚠️ |
| balanced 档（LANCZOS 缩到 1600） | **89.8 ms** | 上限 **11 fps** ⚠️ |

**两个反直觉的发现**：
1. **"细节保持"是性能炸弹**：UnsharpMask 一帧 74ms，开了就只有 8fps；
2. **缩放档比不缩放还慢**：balanced 缩 1600 要 90ms，"省空间"的代价是每帧
   多 40ms 的 LANCZOS 计算。

本机实际配置：`clip_quality=max` + `clip_fps=15` + 源尺寸，抓屏能力 20fps
**高于目标 15fps，理论上够用**。细节保持（UnsharpMask）当前未开（且它只在
缩放帧上触发，max 档不缩放本来就不触发）。所以：

- **录屏掉帧**：当前配置下不该发生；若发生，嫌疑转向遮罩 `_seam_ok`
  （每帧 4 次 ImageChops.difference + ImageStat，未单独实测）或偶发系统负载。
- **启动慢 1.34s**：这是实测确认的、唯一明确可优化的点。
- **导出慢**：6× 实时，可接受。

## 三、为什么 Rust 重写不值得（针对这个痛点）

- mss 的 33ms 来自 Windows GDI 抓屏，**不是 Python 的锅**；
- Rust 的 `xcap`（Graphics Capture API）确实能更快，但要重写整条录制链
  （全局钩子、遮罩标定、音频混轨、分段、侧车），是几个月的工作量；
- 而编码/渲染换成 Rust 省不下可感知时间（本来就 6~67× 实时）。

**结论：为"卡顿"做全量 Rust 重写，投入产出比很差。**

## 四、建议的优化顺序（按 ROI 排序）

1. **细节保持的 UnsharpMask 换成快速路径**（收益最大）
   实测一帧 74ms。改用 PIL 的 `ImageFilter` 低代价实现，或预计算查找表，
   或在高 dpi 档才启用。目标：从 124ms/帧压回 55ms/帧。

2. **缩放用 OpenCV/ffmpeg 的硬件加速替代 PIL LANCZOS**（收益大）
   balanced 档缩放 90ms/帧。用 `cv2.resize(INTER_AREA)` 通常快 3~5 倍
   （需加 opencv 依赖），或把缩放交给编码器的 `-vf scale`（ffmpeg 侧多线程）。
   注意：`-vf scale` 会让"录屏时预览"与"成片"分辨率不一致，需权衡。

3. **抓屏零拷贝——经实测无效，放弃**
   原以为 `Image.frombytes` 慢，实测 PIL C 层转换仅 3.36ms 已是三方案最快
   （numpy BGRA→RGB 花式索引反而 18ms）。mss `shot.rgb` 是最优路径，不改。

4. **启动慢**：`import main_window` 1.34s
   主要是 QtMultimedia + 各页面模块。延迟导入（按需加载剪辑页/AI 面板），
   首屏可压到 0.5s 内。

5. **导出慢**：加镜头 6× 实时，可接受。长片可分段并行渲染。

## 五、决策建议

- **不重写**。先把 1+2 做了，实测录屏能否稳定 30fps；
- 如果做了 1+2 仍达不到，再评估把**抓屏层单独**换成 Graphics Capture
  （只换 `sctx.grab` 一环，保留其余 Python 链路），这是 Rust 介入的最小切口；
- 全量重写留到有独立产品目标时再议。

## 六、本轮已实施的优化（2026-12-05）

**启动导入延迟化**：`app/core/loopback.py` 把 soundcard / pyaudiowpatch /
sounddevice 三个可选后端从模块顶层 import 改为 `_lazy()` 按需加载（缓存结果）。

- 效果：`import app.ui.main_window` **1.34s → ~0.93s（省 30%）**
- 实测依据：`-X importtime` 显示 `app.core.capture→recorder→loopback→soundcard`
  累计 452ms，其中 soundcard.mediafoundation 单独 85ms
- 兼容性：`available_info()` 仍能识别本机的 Realtek 回环设备；
  `loopback_test` / `clips_record_e2e` / `click_fx_test` 全过
- 注意：`_sc`/`_sd`/`_pawp` 现在是**函数**，调用点必须写 `_sc()`，
  `if _sc is None` 这类判断要改成 `if _sc() is None`（函数对象永不 None）

**未实施（经实测否决）**：零拷贝喂帧——PIL C 层 `frombytes` 3.36ms/帧，
比 numpy 花式索引 18ms 快 5 倍，已是三方案最优，不改。

## 复跑方法

```bash
./.venv/Scripts/python.exe tools/perf_bench.py
```
