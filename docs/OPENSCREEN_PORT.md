# OpenScreen 深度拆解与移植方案

> 对象：本机安装的 OpenScreen **2.2.2**（Microsoft Store 版 `EtienneLescot.OpenScreen_2.2.2.0_x64`，
> 上游仓库 `getopenscreen/openscreen`，MIT）。
> 方法：解包 `resources/app.asar`（42 个文件），读 Electron 主进程 bundle、
> 渲染层 chunk、AI 编辑代理的系统提示词与工具注册表；不靠官网宣传稿猜。
> 取证产物在 `H:\AI\workbuddy\2026-10-22-10-55-35\_research\`（不随项目发行）。

---

## 一、它是什么架构（决定了「能移植什么」）

| 层 | 技术 | 我们能不能搬 |
|---|---|---|
| 壳 | Electron + React + Zustand + Radix | ✗（我们是 PySide6） |
| 采集 | macOS ScreenCaptureKit / Windows **WGC** / Linux PipeWire | 部分（WGC 可用 ctypes 调，但现有 mss 已够） |
| 指针 | 录成**数据**（轨迹 + 点击事件），录完再合成 | ✓ **已经这么做**（`cursor.py`） |
| 合成 | **Rust 原生合成器**，Metal / D3D11 / Vulkan，GPU 常驻 | ✗（我们用 PIL + QPainter，CPU） |
| 编码 | WebCodecs / 平台硬编（VideoToolbox、Media Foundation） | 部分（我们有 libx264） |
| 语音 | whisper.cpp 内置，264MB 模型本地跑 | ~ 我们已有 vosk（`asr.py`） |
| AI 编辑 | LangChain 工具调用循环，用户自带 Key | ✓ **可完整搬**（协议而非实现） |
| 自动化 | CLI 三命令 + MCP server | ~ 可以做 CLI，MCP 可选 |

**结论**：GPU 合成管线搬不动也不该搬（我们是 Python/PIL，硬搬会变成一堆
ctypes 调 D3D11 的烂摊子）。**真正值得搬的是三样东西**：

1. **文档模型**（`AxcutDocument`）——它把"剪辑"抽象成一份可被程序读写的 JSON，
   这是 AI 能编辑视频的前提；
2. **AI 编辑代理**（系统提示词 + 工具语义 + 时间基约定）——这是最有价值的
   智力资产，445 行提示词把"怎么改视频"讲得比多数文档清楚；
3. **清晰度的工程结论**（见第四节）——不需要 GPU，只需要不犯四个错。

---

## 二、文档模型：AxcutDocument

这是整个编辑器的单一真相来源。从 bundle 里的 Zod schema 与提示词还原：

```
project   { id, title, primaryAssetId, appearance }
assets[]  { id, kind: video|audio|image, label, durationSec,
            video{codec,width,height,fps}, cameraTrack, hasCursorTelemetry,
            transcriptionFailure }
timeline  {
  clips[]      { id, assetId, sourceInSec, sourceOutSec,
                 timelineStartSec, cropRegion, index, reason, origin }
  trimRanges[] { id, clipId|assetId, startSec, endSec, origin, reason }
}
zoomRanges[]        { id, startSec, endSec, zoomInFromSec, zoomOutUntilSec,
                      depth(1-6 序数，不是倍数), customScale, focus{x,y},
                      focusMode: auto|manual, hideCursor, panToZoomId }
legacyEditor.speedRegions[]         { id, startSec, endSec, speed }
legacyEditor.cameraFullscreenRegions[]
layoutRegions[]     { id, preset: picture-in-picture|vertical-stack|dual-frame|no-webcam }
annotations[]       { id, box: frame|footage, x,y,width,height,
                      type: text|arrow|blur, 样式/动画 }
shaderEffectRanges[] { id, startSec, endSec, code(WGSL) }
audioTracks[]       { id, assetId, startSec, endSec }
transcripts[]       { assetId, language, segments[{kind: speech|silence, text, wordIds}] }
settings            { background, padding, radius, shadow, deviceFrame,
                      motionBlur, depthOfField, aspectRatio, cursor, masterVolume }
```

### 两个必须照抄的设计

**1）双时间基（双层时间轴）——最容易做错、也最值得照抄的一点**

> 提示词原文：
> *"clips and trims are in SOURCE-time seconds of an asset; zooms, speed regions,
> annotations ... are in VIRTUAL (edited-timeline) seconds ... A trim leaves a hole
> in that ruler rather than shortening it, and a speed region does not stretch it,
> so the exported video's own clock differs from it as soon as there is a trim or a
> speed region."*

也就是说：

- **裁剪（trim）不是删除，是"打个洞"**。时间轴长度不变，洞里的内容不播。
  好处：所有特效的时间坐标永远不会因为剪一刀而全体位移（否则剪一次，
  后面每条字幕/镜头全要重算，必然出错）。
- **变速不拉伸标尺**。1.5 倍速的 10 秒段落仍占 10 秒标尺，只是内容变短。
- 导出时的真实时钟 = 标尺时间**跳过洞**、并按速度压缩。

这条设计让"剪辑"变成**纯增量的数组操作**，也是 AI 能安全编辑的关键。

**我们的偏离（有意为之）**：OpenScreen 说镜头/标注在 VIRTUAL 秒、变速区里
标尺与源秒不再一一对应。那套双坐标在 Electron 里靠一整套 `virtualToSource`
换算撑着，我们只有一层 `edits.py`，双坐标会让"AI 给的时间"和"用户看到的时间"
随时可能差一截。所以我们**统一成一根时钟：全部用源秒**。

- 剪刀/变速/镜头全部是"录像第几秒"；洞保留位置（坐标不位移），变速段里的
  镜头按倍率折算成段内秒（`render_spans()` 里做的唯一一处换算）。
- 好处：用户说"第 8 秒推近"永远指那个画面；AI 的快照、时间线刻度、滤镜
  参数三处口径一致，错也只错在一个地方。
- 代价：支持不了"把某段变速后，字幕按新长度重新排布"这种需求 —— 我们暂时
  没有字幕轨，等有了再引入第二坐标。

我们的 `edits.py` 其余语义直接照这个来，不自己发明。

**2）删除是一等公民**

> *"Deleting is a first-class action, not a workaround: removeTrim, removeModifier,
> removeClip. Never fake a deletion by re-adding an element or zeroing it out
> (span 0, speed 1×) — that leaves it in the document and misreports what you did."*

即：**不要用"加一个 0 长度对象"来表示删除**。这条直接决定了 AI 编辑能不能
被撤销、能不能被审计。

---

## 三、剪辑编辑功能全清单

从工具注册表（`z1e` 集合，写入类工具）逐个还原，共 **33 个写操作**：

| 分类 | 工具 | 语义 |
|---|---|---|
| 时间线 | `setClipRange` | 改片段在源里的 in/out（顺带 crop） |
| | `insertClip` / `duplicateClip` / `moveClip` | 插入 / 复制 / 重排 |
| | `replaceTimeline` | 用"保留区间"重建时间线（会自动排序，故不能重排） |
| | `removeClip` | 删片段 |
| 裁剪 | `addTrim` / `addTrims` / `setTrim` / `removeTrim` | 单刀 / 批量 / 改 / 撤 |
| 变速 | `addSpeed` / `setSpeed` | 区间变速（0.25×~4×） |
| 镜头 | `addAutoZooms` | **按真实点击事件规划镜头** |
| | `addZoom` / `addZooms` / `setZoom` | 手动镜头：depth 是 1~6 序数，不是倍数 |
| 版式 | `addLayoutChange` / `setLayoutPreset` / `moveLayoutBoundary` | 画中画/上下叠/双框/无摄像头 |
| 摄像头 | `addCameraFullscreen` / `setCameraFullscreen` | 摄像头全屏区间 |
| 标注 | `addAnnotation` / `setAnnotation` | 文字 / 箭头 / **隐私模糊** |
| 特效 | `addEffect` / `setEffect` / `setEffectDefinition` | 自定义 WGSL 着色器 |
| 音频 | `addAudio` / `setAudio` | 叠加配音/音乐（引用已有 asset） |
| 全局 | `setAspectRatio` / `setEditorSettings` | 背景、留白、圆角、阴影、设备框、运动模糊、景深、光标、主音量 |
| 转写 | `transcribe` / `setWordText` / `removeWords` | 按词删（口头禅、重复、口误） |
| 字幕 | `setCaptionSettings` / `getCaptionTranslationUnits` / `putCaptionTranslation` | 转写即字幕；翻译不改写原文 |

**它没有的功能**（别以为漏了）：没有转场、没有调色、没有多机位切换、
没有贴图表情包。产品定位很克制——"把录屏变成能发出去的演示视频"。

---

## 四、清晰度：OpenScreen 到底赢在哪（本节是重点）

先摆结论：**它不是靠某个神秘滤镜，而是不犯四个错。**

### 4.1 它做了什么

1. **采集端**：WGC/ScreenCaptureKit 拿**原生分辨率**原始帧，不缩放；
2. **合成端**：全部合成与缩放都在 GPU 上，按输出分辨率一次性采样
   （双线性/三次），**从不先缩小存盘、再放大回来**；
3. **指针/文字**：光标是**数据**，按输出分辨率重新光栅化；文字标注是矢量绘制。
   所以放大 2 倍后光标和字仍然是"原生清晰"，不是位图被拉大；
4. **编码端**：平台硬编 H.264，720p ~ 源分辨率，24/30/60fps，码率给足；
   **一次合成一次编码，中间不落盘、不复编码**；
5. 预览和导出**走同一条渲染路径**，所见即所得，不是"预览糊、导出清"。

### 4.2 StepGuide 现状对照（实测参数，不是猜）

`app/core/media.py` 的默认档 `balanced`：

```python
QUALITY_PRESETS = {
    "small":    ("体积优先", 1280, 30, 10),
    "balanced": ("均衡",     1600, 28, 12),   # ← 默认
    "sharp":    ("清晰",     1920, 24, 15),
    "max":      ("原画",        0, 20,  0),
}
```

即**默认把 1920 宽的桌面缩到 1600 存，CRF 28、12fps**。播放器再把它拉回
1920 全屏 —— 这就是用户"看着不如 OpenScreen 清楚"的**根因**，而且不是算法
问题，是默认参数问题：

- 1920→1600 是 **1.2 倍非整数缩放**，界面小字正好落在最容易糊的区间；
- CRF 28 + 12fps 对静态界面够用，但一动起来（滚动、拖拽）就露馅；
- 缩放方向是"缩小存" → 播放时"放大显示"，等于**两次重采样**。

### 4.3 我们要做的四件事（可落地、不依赖 GPU）

| # | 措施 | 预期 |
|---|---|---|
| 1 | 新增 `OpenScreen` 级预设：**不缩分辨率**（width=0）、CRF 20、30fps，作为"清晰优先"档 | 与 OpenScreen 观感对齐 |
| 2 | 缩放补齐为**整数倍或 1:1** 优先；非整数缩放一律 LANCZOS 一次 | 消除 1.2× 的糊边 |
| 3 | 保留 v2.12/v2.13 已有成果：标注层 BOX 降采样、逐条 ROI 烘焙、`detail` 编码参数 | 不回退 |
| 4 | 确认**全链路只有一次 H.264 编码**（PPT 用 `add_movie` 原样嵌入，不转码；GIF/HTML 同理） | 无二次损失 |

> 关于 4：`exporters.py:436` 用的是 `s.shapes.add_movie(mime_type="video/mp4")`，
> **原字节嵌入、不转码**，这点是对的。要守住，别以后为了"统一格式"加转码。

**不能抄的**：GPU 常驻合成（要 Rust/D3D11）、WGSL 着色器特效、设备框/3D 景深。
这些在 Python/PIL 里做等于自残，产品价值也远低于"剪得干净 + 一次编码"。

---

## 五、AI 编辑代理：可移植的核心

### 5.1 它的系统提示词骨架（原文要点）

```
You are an AI video editor working inside OpenScreen. The user is editing a recording.
Help them cut silences, tighten pacing, add captions, and rewrite titles.
...
The AxcutDocument is the single source of truth. ...
Your edits operate on the live document, so preserve the user's placed clips.

Time-bases (do not mix them up): ...
How the tools map to intent — pick the most specific one,
and prefer the smallest edit that satisfies the request:
- Silences ... are removed as trims INSIDE the placed clip. Send them together
  with addTrims once you know the ranges ...
- Cutting specific spoken words (fillers, a repeated or flubbed phrase, a false
  start, a duplicate take) is removeWords: read getTranscriptWords, choose the
  occurrences from their surrounding speech, then pass that assetId and ONLY
  those word IDs ...
- A zoom animates in just before its span and out just after it ... Leave those
  windows untrimmed, or the export jumps at the cut.
- Never fake a deletion by re-adding an element or zeroing it out (span 0, speed 1×)
```

还有一条工程上很聪明的注释（`// ponytail:` 那段）：

> *"these describe what each tool is FOR, deliberately without quoting user
> phrasings. A phrase→tool table reads as helpful and is not: it swaps the
> model's language understanding for a lookup, so it covers the wordings we
> happened to list and silently misses every paraphrase — and every language
> other than English."*

**这条对我们的中文场景尤其重要**：不要写"用户说'去掉废话'→调 removeWords"
这种映射表，中文说法千变万化，映射表必漏。要写"这个工具是干什么的"。

### 5.2 抓手：`addAutoZooms` 用的是**真实点击事件**

这是我们和 OpenScreen 的**最大共同点**，也是最大优势：

- OpenScreen 从录屏里提取指针遥测（`getCursorTrack`），据此规划镜头；
- StepGuide **本来就有结构化的点击/按键/换页事件**（`Step.clicks`、`_marks`、
  `pages`），比它从像素里反推更准。

所以"自动去除无用点击、重复过程"这件事，我们能做得比 OpenScreen 更靠谱：
**不必猜，事件里就写着**。

### 5.3 移植方式（不抄 LangChain）

OpenScreen 用 LangChain 的 tool-calling。我们的 `ai.chat()` 是通用
OpenAI 兼容 POST（各厂商都能用），不该为一个功能硬拉 LangChain 依赖。

改用 **JSON 工具协议**（和它语义等价、实现更轻）：

```
system: 你是剪辑助手 …（工具语义 + 双时间基 + 只做最小改动）
user:   文档快照(JSON) + 用户诉求
model → {"tool": "addTrims", "args": {"clipId": "...", "ranges": [...]}}
runtime: 执行 → 把结果(ok/失败原因/新快照摘要) 追加成一条 user 消息 → 再问
```

最多 8 轮；每轮执行前**先做权限校验**（哪些工具允许、是否只读模式），
失败原因要**具体**（"trim 与 clip 没有交集"），不能只说 "failed"。

---

## 六、分阶段移植路线

| 阶段 | 内容 | 交付物 | 状态 |
|---|---|---|---|
| P0 | 新项目落地、研究归档 | `StepGuideStudio/` + 本文档 | ✅ |
| P1 | 文档模型 `edits.py`：Cut / Speed / Zoom（统一源秒）+ 源↔成片换算 | `app/core/edits.py` + `tests/edits_test.py` | ✅ |
| P2 | 自动剪辑 `autocut.py`：静音 / 无用点击 / 无变化点击 / 重复过程 | `app/core/autocut.py` + `tests/autocut_test.py` | ✅ |
| P2.5 | 事件轨迹侧车：录制收尾落盘点击/换页时刻 | `app/core/cliptrack.py` + `tests/cliptrack_test.py` | ✅ |
| P3 | 剪辑器 UI：时间线 + 提案表 + 边播边跳过 + 导出（含撤销/重做/手动变速/镜头/快捷键；素材库**自动关联** + 海报预览） | `app/ui/edit_page.py` + `tests/edit_page_test.py` / `tests/edit_link_test.py` | ✅ 无波形 |
| P4 | 渲染：EDL → 逐段 trim/atempo/zoompan + concat | `app/core/render_edit.py` + `tests/render_edit_test.py` | ✅ 含镜头 |
| P5 | AI 编辑：JSON 工具协议 + 快照 + 剪辑页接线（提案 → 采用/放弃） | `app/core/ai_edit.py` + `app/ui/edit_page.py` + `tests/ai_edit_test.py` / `tests/ai_edit_ui_test.py` | ✅ |
| P6 | OpenScreen 级清晰度预设 + 量化对比 | `media.py` `native` 档 + `tools/clarity_bench.py` + `docs/CLARITY.md` | ✅ |
| P7 | 一键成片：分析 → 采用提案 → 导出到原片旁（`EditPage.one_click`） | `app/ui/edit_page.py` + 素材库按钮 + `tests/oneclick_test.py` | ✅ |

**不做的**：GPU 合成、着色器特效、设备框、摄像头画中画（我们没有摄像头轨）、
MCP server（可后置）、多语言字幕翻译（有 `ai.chat` 随时能加）。

### 已完成部分的验收口径

- `edits_test.py`：洞语义（剪一刀标尺不变）、双向换算互逆（含洞+变速叠加）、
  重叠合并、越界夹紧、JSON 往返 id 稳定、撤销。
- `autocut_test.py`：合成已知静音位置的 wav 验边界（误差 ≤1 帧）、
  双击不剪/三连点才剪、真实图像指纹判无变化点击、重复序列只在第二遍提案、
  安全线（≤70% 且成片 ≥1s）。
- `ai_edit_test.py`：回复解析容错、工具真改文档、报错具体到能自我纠正、
  只读模式拦得住、`dry_run` 不动原文档、轮数上限不死循环、提示词不含
  "用户说 X 就调 Y" 的映射表。
- `cliptrack_test.py`：侧车往返、坏文件安全降级、按段起点换算时间、
  分段上界不重复、端到端（侧车事件 → 自动提案认出连点与空转）。
- `render_edit_test.py`：合成"红→绿→蓝"6 秒片，剪掉 1~2 秒后逐帧取色验证
  内容对位（1.5 秒处必须是绿）；2 倍速后 0.8 秒仍是红；无音轨源也能剪；
  不剪时**拷流**（文件字节相同）；剪光要报错；`atempo` 超范围串联。
- `edit_page_test.py`：时间↔像素可逆、拖选区/双击/右键信号、空文档绘制不崩、
  打开→分析→应用→撤销的整条接线、播放头进洞自动跳过、素材库入口。
  **退出码用 `os._exit(rc)` 钉死**——offscreen 下 Qt 页面 teardown 会段错误
  （rc=139/127，与 `seg_test` 同族），断言其实全过。
- `edit_link_test.py`（2026-11-15）：剪辑页与素材库自动关联——空页进页自动载
  最新一条、`cb_clip` 下拉框排序/占位行、海报层状态机（载入显海报 / 播放与
  seek 切真画面 / 停止盖回）、幂等（加了刀再 auto_associate 不丢）、文件被
  外部删掉自动补最新、空库不崩。
  注意：**测试不能删 QMediaPlayer 开过的文件**（Windows 句柄握到进程死），
  "文件丢失"场景直接摆 `clip_path` 状态、不让播放器真开文件。

### 测试环境坑（offscreen + 沙箱）

- 真实执行 `QMenu.exec`（右键菜单）会被沙箱**异步硬杀**（SIGTERM 连坐整条命令
  管道），连纯 QMenu 构建都在退出时炸；生产真桌面无碍。测试一律打桩
  （`QMenu.exec`→None，或 `_context_menu` 直发信号）。
- 进程硬崩时管道输出缓冲丢失（看起来"零输出"）——排查用 `python -u` 或落盘。

---

## 七、关键决策记录

1. **用"洞"模型而不是"拼接列表"**
   理由：剪一刀不位移后续特效坐标。代价：渲染时要按洞分段 seek（`render_edit.py`
   用 `select='between(t,..)'` + `setpts` 处理），比直接 concat 略复杂，但正确。

2. **删就是删，不加 0 长度对象**
   理由：可撤销、可审计、状态不撒谎。UI 上"删除建议"= 从数组里移除该项。

3. **自动剪辑只提案、不自动应用**
   理由：OpenScreen 的 cut 建议也是"approve 后才生效"。误剪一段回访成本极高，
   而人工点"应用"成本几乎为零。

4. **AI 提示词写"工具是干什么的"，不写"用户说什么就调什么"**
   理由：见 5.1 的 `// ponytail` 注释，中文尤其致命。

5. **清晰度不追 GPU，只保证"不犯四个错"**
   理由：换 GPU 合成等于重写整个渲染层，收益远小于"别降分辨率、别二次重采样"。
