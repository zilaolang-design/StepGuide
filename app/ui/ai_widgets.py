# -*- coding: utf-8 -*-
"""AI 助手的后台任务与结果预览（编辑器用）。

为什么单独一个文件：编辑器 editor.py 已经两千多行，AI 这块有「后台线程 +
进度 + 停止 + 应用前预览」一套固定套路，收在一起以后加新 AI 功能只写"怎么算"，
"怎么跑、怎么确认"全部复用。

流程约定（所有 AI 批量操作都一样）：
    1. 先在后台线程算出「提案」列表（绝不直接改数据）；
    2. AiPreviewDialog 把提案摆出来，用户勾选哪些要；
    3. 点「应用」才真正改教程。
宁可多一次点击，也不让 AI 越过用户直接改教程。
"""
import os

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QTextBrowser,
                               QVBoxLayout, QProgressBar, QWidget)

from ..core import ai, asr, diffimg, speech


class AiWorker(QThread):
    """跑一个 AI 批量任务。job(gauge) 里用 gauge(done, total, text) 汇报进度，
    gauge 返回 True 表示用户点了停止，任务应尽快收尾并交回已完成的部分。"""

    progress = Signal(int, int, str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self.stop_flag = False

    def run(self):
        try:
            self.done.emit(self._fn(self))
        except ai.AIError as e:
            self.failed.emit(str(e))
        except Exception as e:
            self.failed.emit("AI 处理失败：%s" % e)

    def stop(self):
        self.stop_flag = True

    def gauge(self, done: int, total: int, text: str = "") -> bool:
        """汇报进度；返回 True = 用户要求中止。"""
        self.progress.emit(int(done), int(total), text)
        return self.stop_flag


# ==================================================================
# 提案收集（纯逻辑，方便测试）
# ==================================================================
def guide_ctx(guide, rows=None) -> dict:
    """教程 → 模型上下文（步骤清单，不含图片）。

    rows=None 给全部步骤；给行号列表就只带这几步（idx 仍用原步骤号，
    模型返回时才能对回正确的行）。
    """
    steps = []
    for i, st in enumerate(guide.steps):
        if rows is not None and i not in rows:
            continue
        steps.append({"idx": st.idx, "title": st.title, "caption": st.caption,
                      "keys": st.keys,
                      "has_voice": bool(getattr(st, "voice", ""))})
    return {"name": guide.name, "app_name": guide.app_name, "steps": steps}


def _row_of(guide, step_no):
    """步骤号（1 起）→ 列表行号；对不上返回 None。"""
    for i, st in enumerate(guide.steps):
        if int(getattr(st, "idx", -1) or -1) == int(step_no):
            return i
    try:
        n = int(step_no) - 1
    except Exception:
        return None
    return n if 0 <= n < len(guide.steps) else None


def step_ctx(guide, idx: int) -> dict:
    """一步教程 → 模型上下文。"""
    st = guide.steps[idx]
    neighbors = []
    if idx > 0:
        neighbors.append("上一步：" + (guide.steps[idx - 1].title or ""))
    if idx + 1 < len(guide.steps):
        neighbors.append("下一步：" + (guide.steps[idx + 1].title or ""))
    return {"idx": st.idx, "title": st.title, "caption": st.caption,
            "window": st.window, "keys": st.keys, "transcript": "",
            "neighbors": neighbors}


def job_polish(guide, indices, style: str = "standard", vision: bool = True):
    """逐页润色。返回提案列表 [{idx,title,caption,old_title,old_caption,changed}]。"""

    def run(w):
        items = []
        total = len(indices)
        for n, idx in enumerate(indices):
            if w.stop_flag:
                break
            if not (0 <= idx < len(guide.steps)):
                continue
            st = guide.steps[idx]
            img = guide.image_path(st)
            img = img if (vision and os.path.isfile(img)) else ""
            msgs = ai.polish_step_messages(step_ctx(guide, idx), style, img)
            data = ai.parse_json(ai.chat(msgs, json_mode=True, timeout=150))
            new_t = str(data.get("title") or "").strip()
            new_c = str(data.get("caption") or "").strip()
            items.append({
                "idx": idx, "title": new_t or st.title,
                "caption": new_c or st.caption,
                "old_title": st.title, "old_caption": st.caption,
                "changed": bool(new_t and new_t != st.title)
                or bool(new_c and new_c != st.caption),
            })
            if w.gauge(n + 1, total, "第 %d / %d 步" % (n + 1, total)):
                break
        return {"kind": "polish", "items": items, "stopped": w.stop_flag}

    return run


def job_titles(guide, rows=None):
    """提炼步骤名：一次请求（不看截图，便宜），返回只改标题的提案。

    rows=None 提全部；给行号列表就只提这几页（单页/多页），
    模型答到范围外的行一律丢弃。
    items: [{idx, step, title, old_title, caption(原样), changed, reason}]
    old_caption 故意不给值——AiPreviewDialog 只在 old_title != title 时
    显示「标题：旧 → 新」，说明原样带过去只为应用时不碰它。
    """
    row_set = set(int(r) for r in rows) if rows is not None else None

    def run(w):
        w.gauge(0, 1, "正在提炼步骤名…")
        data = ai.parse_json(ai.chat(
            ai.titles_messages(guide_ctx(guide, rows)), json_mode=True,
            timeout=180))
        items = []
        for it in (data.get("titles") or []):
            if not isinstance(it, dict):
                continue
            try:
                step_no = int(it.get("idx"))
            except Exception:
                continue
            row = _row_of(guide, step_no)
            if row is None:
                continue
            if row_set is not None and row not in row_set:
                continue                     # 只答范围外的行：丢弃
            new = str(it.get("title") or "").strip().strip("。.．!！？? ")
            if not new or len(new) > 30:
                continue
            st = guide.steps[row]
            if new == st.title:
                continue
            items.append({
                "idx": row, "step": step_no, "title": new,
                "old_title": st.title, "caption": st.caption,
                "reason": str(it.get("why") or "").strip(),
                "changed": True,
            })
        return {"kind": "titles", "items": items, "stopped": w.stop_flag}

    return run


def job_summary(guide):
    """整份教程摘要。"""

    def run(w):
        ctx = {"name": guide.name, "app_name": guide.app_name,
               "steps": [(s.title, s.caption) for s in guide.steps]}
        data = ai.parse_json(ai.chat(ai.summary_messages(ctx), json_mode=True,
                                     timeout=120))
        return {"kind": "summary",
                "summary": str(data.get("summary") or "").strip()}

    return run


def duplicate_candidates(guide, max_pairs: int = 12) -> list:
    """连续两页画面高度相同的疑似重复（本地指纹预筛，不花 token）。

    只比"成品图"（截图+标注烘焙后的样子），录屏页、键盘页跳过——
    它们的画面本来就容易像，交给 AI 看图确认反而更贵。
    """
    from PIL import Image
    out = []
    sigs = []
    for i, st in enumerate(guide.steps):
        try:
            p = guide.image_path(st)
            sigs.append(diffimg.signature(Image.open(p)) if os.path.isfile(p) else b"")
        except Exception:
            sigs.append(b"")
    for i in range(len(guide.steps) - 1):
        a, b = guide.steps[i], guide.steps[i + 1]
        if a.video or b.video or a.kind == "clip" or b.kind == "clip":
            continue
        if not sigs[i] or not sigs[i + 1]:
            continue
        # 比换页检测更严的阈值：几乎一模一样才算疑似重复
        if diffimg.same_page(sigs[i], sigs[i + 1], tol=0.002):
            out.append((i, i + 1))
            if len(out) >= max_pairs:
                break
    return out


def job_dedup(guide, pairs):
    """把疑似重复页交给 AI 确认（看图），返回可合并的提案。"""

    def run(w):
        pairs_ctx = []
        for (i, j) in pairs:
            sa, sb = guide.steps[i], guide.steps[j]
            pairs_ctx.append({
                "a": {"idx": sa.idx, "title": sa.title, "caption": sa.caption},
                "b": {"idx": sb.idx, "title": sb.title, "caption": sb.caption},
            })
        data = ai.parse_json(ai.chat(ai.dedup_messages(pairs_ctx),
                                     json_mode=True, timeout=180))
        groups = data.get("groups") or []
        items = []
        for n, (i, j) in enumerate(pairs):
            if n >= len(groups):
                break
            g = groups[n] or {}
            if not g.get("same"):
                continue
            sa = guide.steps[i]
            items.append({
                "idx": i, "dup_idx": j,
                "title": str(g.get("title") or sa.title).strip() or sa.title,
                "caption": str(g.get("caption") or "").strip(),
                "old_title": sa.title, "old_caption": sa.caption,
                "reason": str(g.get("reason") or "").strip(),
                "changed": True,
            })
        return {"kind": "dedup", "items": items, "stopped": w.stop_flag}

    return run


def job_review(guide):
    """教程质检：返回问题清单（只读，不改数据）。"""

    def run(w):
        w.gauge(0, 1, "正在通读教程…")
        data = ai.parse_json(ai.chat(ai.review_messages(guide_ctx(guide)),
                                     json_mode=True, timeout=240))
        items = []
        for it in (data.get("issues") or []):
            if not isinstance(it, dict):
                continue
            try:
                step_no = int(it.get("step"))
            except Exception:
                continue
            row = _row_of(guide, step_no)
            if row is None:
                continue
            items.append({
                "idx": row, "step": step_no,
                "level": str(it.get("level") or "mid").lower(),
                "kind": str(it.get("kind") or "问题"),
                "detail": str(it.get("detail") or "").strip(),
                "fix": str(it.get("fix") or "").strip(),
            })
        w.gauge(1, 1, "质检完成")
        return {"kind": "review", "items": items, "stopped": w.stop_flag}

    return run


def job_chapters(guide, max_chapters: int = 8):
    """自动分章：返回章节表（写进 guide.chapters，导出网页生成目录）。"""

    def run(w):
        w.gauge(0, 1, "正在按操作阶段分章…")
        data = ai.parse_json(ai.chat(
            ai.chapters_messages(guide_ctx(guide), max_chapters),
            json_mode=True, timeout=180))
        n = len(guide.steps)
        out = []
        for ch in (data.get("chapters") or []):
            try:
                a = int(ch.get("from"))
                b = int(ch.get("to"))
            except Exception:
                continue
            if not (1 <= a <= b <= n):
                continue
            title = str(ch.get("title") or "").strip()
            if not title:
                continue
            out.append({"title": title, "from": a, "to": b,
                        "summary": str(ch.get("summary") or "").strip()})
        out.sort(key=lambda c: c["from"])
        w.gauge(1, 1, "分章完成")
        return {"kind": "chapters", "chapters": out, "stopped": w.stop_flag}

    return run


def job_quiz(guide, count: int = 5):
    """培训考题：返回题目列表（写进 guide.quiz，导出网页附在末尾）。"""

    def run(w):
        w.gauge(0, 1, "正在出题…")
        data = ai.parse_json(ai.chat(ai.quiz_messages(guide_ctx(guide), count),
                                     json_mode=True, timeout=240))
        out = []
        for q in (data.get("questions") or []):
            opts = [str(x).strip() for x in (q.get("options") or [])]
            if len(opts) < 2 or not str(q.get("q") or "").strip():
                continue
            try:
                ans = int(q.get("answer"))
            except Exception:
                ans = 0
            ans = max(0, min(len(opts) - 1, ans))
            out.append({"q": str(q["q"]).strip(), "options": opts,
                        "answer": ans,
                        "explain": str(q.get("explain") or "").strip(),
                        "step": q.get("step") or ""})
        w.gauge(1, 1, "出题完成")
        return {"kind": "quiz", "questions": out, "stopped": w.stop_flag}

    return run


def job_clean(guide, indices):
    """把口语转写（存在 caption 里）整理成书面说明。"""

    def run(w):
        items = []
        total = len(indices)
        for n, idx in enumerate(indices):
            if w.stop_flag:
                break
            if not (0 <= idx < len(guide.steps)):
                continue
            st = guide.steps[idx]
            raw = (st.caption or "").strip()
            if not raw:
                continue
            ctx = "教程《%s》第 %d 步，标题「%s」" % (guide.name, st.idx, st.title)
            data = ai.parse_json(ai.chat(
                ai.transcript_clean_messages(raw, ctx), json_mode=True,
                timeout=150))
            new_c = str(data.get("text") or "").strip()
            items.append({"idx": idx, "title": st.title,
                          "caption": new_c or st.caption,
                          "old_title": st.title, "old_caption": st.caption,
                          "changed": bool(new_c and new_c != st.caption)})
            if w.gauge(n + 1, total, "第 %d / %d 步" % (n + 1, total)):
                break
        return {"kind": "clean", "items": items, "stopped": w.stop_flag}

    return run


def job_transcribe(guide, indices):
    """用外部大模型（或本机 vosk）批量转写讲解录音，返回每页文本。"""

    def run(w):
        use_api = asr.engine_name() == "api"
        items = []
        total = len(indices)
        for n, idx in enumerate(indices):
            if w.stop_flag:
                break
            if not (0 <= idx < len(guide.steps)):
                continue
            st = guide.steps[idx]
            path = guide.voice_path(getattr(st, "voice", "") or "")
            if not (path and os.path.isfile(path)):
                continue
            w.gauge(n, total, "识别第 %d / %d 步…" % (n + 1, total))
            try:
                if use_api:
                    txt = asr.transcribe(path)
                else:
                    # 模块在文件顶部就 import 好：后台线程里再 import 会触发
                    # shiboken 导入钩子互锁（老坑，见 recorder.py 的注释）
                    txt = speech.transcribe_file(path)
                items.append({"idx": idx, "text": (txt or "").strip(),
                              "error": ""})
            except Exception as e:
                items.append({"idx": idx, "text": "", "error": str(e)})
        w.gauge(total, total, "识别完成")
        return {"kind": "transcribe", "items": items, "stopped": w.stop_flag}

    return run


# ==================================================================
# 应用前预览对话框
# ==================================================================
class AiPreviewDialog(QDialog):
    """把 AI 提案摆出来让用户勾选。accepted 后用 self.selected() 取结果。"""

    def __init__(self, parent, title: str, items: list, note: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(860, 560)
        self.items = items
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        head = QLabel(note or "勾选要应用的条目，AI 不会在你确认前改动教程。")
        head.setObjectName("Hint")
        head.setWordWrap(True)
        lay.addWidget(head)

        area = QScrollArea()
        area.setWidgetResizable(True)
        body = QWidget()
        self._lay = QVBoxLayout(body)
        self._lay.setContentsMargins(4, 4, 4, 4)
        self._lay.setSpacing(6)
        self._boxes = []
        for it in items:
            row = QWidget()
            rl = QVBoxLayout(row)
            rl.setContentsMargins(6, 5, 6, 5)
            rl.setSpacing(3)
            cb = QCheckBox("第 %s 步  %s" % (it.get("idx", "?"),
                                            it.get("title") or it.get("reason") or ""))
            cb.setChecked(bool(it.get("changed", True)))
            cb.toggled.connect(lambda on, it=it: it.__setitem__("checked", on))
            it["checked"] = cb.isChecked()
            rl.addWidget(cb)
            if it.get("changed") is False:
                cb.setText(cb.text() + "（无改动）")
                cb.setEnabled(False)
            detail = ""
            if it.get("old_title") is not None and it.get("old_title") != it.get("title"):
                detail += "标题：%s  →  %s\n" % (it.get("old_title") or "（空）",
                                                it.get("title") or "（空）")
            if it.get("old_caption") is not None and it.get("old_caption") != it.get("caption"):
                oc = (it.get("old_caption") or "（空）").replace("\n", " ")
                nc = (it.get("caption") or "（空）").replace("\n", " ")
                detail += "说明：%s\n      →  %s" % (oc[:80], nc[:160])
            if it.get("reason"):
                detail += "原因：" + it["reason"]
            if detail:
                d = QLabel(detail)
                d.setObjectName("Hint")
                d.setWordWrap(True)
                d.setStyleSheet("padding-left:24px;")
                rl.addWidget(d)
            self._lay.addWidget(row)
            self._boxes.append(cb)
        self._lay.addStretch(1)
        area.setWidget(body)
        lay.addWidget(area, 1)

        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        self.bar.hide()
        lay.addWidget(self.bar)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)
        b_ok = QPushButton("应用勾选项")
        b_ok.setObjectName("Primary")
        b_ok.setDefault(True)
        b_ok.clicked.connect(self.accept)
        btns.addWidget(b_ok)
        lay.addLayout(btns)

    def checked_items(self) -> list:
        out = []
        for it, cb in zip(self.items, self._boxes):
            if cb.isEnabled() and cb.isChecked():
                out.append(it)
        return out


# ==================================================================
# 质检报告 / 文档类结果（章节、考题）的展示
# ==================================================================
LEVEL_TEXT = {"high": ("高", "#c0392b"), "mid": ("中", "#b7791f"),
              "low": ("低", "#5a6572")}


class AiReviewDialog(QDialog):
    """教程质检报告：逐条问题 + 「跳到该步」。

    质检是只读的——AI 只说问题，改不改、怎么改由用户决定；
    给一个跳转按钮，是为了「看到问题就能马上翻到那一页」，
    否则几十步的教程根本找不到第 27 步在哪。
    """

    def __init__(self, parent, items, on_jump=None, guide_name=""):
        super().__init__(parent)
        self.setWindowTitle("教程质检报告%s" % ((" · " + guide_name) if guide_name else ""))
        self.resize(880, 600)
        self.items = list(items or [])
        self._on_jump = on_jump
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        high = sum(1 for it in self.items if it.get("level") == "high")
        head = QLabel("共发现 %d 个问题（高 %d）· 双击某一页可直接跳过去改"
                      % (len(self.items), high) if self.items
                      else "没有发现会影响操作的问题，这份教程可以直接交付。")
        head.setObjectName("Hint")
        head.setWordWrap(True)
        lay.addWidget(head)

        area = QScrollArea()
        area.setWidgetResizable(True)
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(4, 4, 4, 4)
        bl.setSpacing(6)
        for it in self.items:
            lab, color = LEVEL_TEXT.get(it.get("level"), LEVEL_TEXT["mid"])
            box = QWidget()
            vl = QVBoxLayout(box)
            vl.setContentsMargins(8, 6, 8, 6)
            vl.setSpacing(2)
            top = QHBoxLayout()
            tag = QLabel("%s · %s · 第 %s 步" % (lab, it.get("kind"), it.get("step")))
            tag.setStyleSheet("color:%s; font-weight:700;" % color)
            top.addWidget(tag)
            top.addStretch(1)
            if self._on_jump is not None:
                b = QPushButton("跳到第 %s 步" % it.get("step"))
                b.clicked.connect(lambda _=False, r=it.get("idx"): self._jump(r))
                top.addWidget(b)
            vl.addLayout(top)
            d = QLabel(it.get("detail") or "")
            d.setWordWrap(True)
            vl.addWidget(d)
            if it.get("fix"):
                f = QLabel("建议：" + it["fix"])
                f.setObjectName("Hint")
                f.setWordWrap(True)
                vl.addWidget(f)
            bl.addWidget(box)
        bl.addStretch(1)
        area.setWidget(body)
        lay.addWidget(area, 1)

        btns = QHBoxLayout()
        b_copy = QPushButton("复制报告")
        b_copy.clicked.connect(self._copy)
        btns.addWidget(b_copy)
        btns.addStretch(1)
        b_ok = QPushButton("知道了")
        b_ok.setObjectName("Primary")
        b_ok.setDefault(True)
        b_ok.clicked.connect(self.accept)
        btns.addWidget(b_ok)
        lay.addLayout(btns)

    def _jump(self, row):
        if self._on_jump is not None and row is not None:
            self._on_jump(int(row))

    def _copy(self):
        from PySide6.QtWidgets import QApplication
        lines = []
        for it in self.items:
            lines.append("第 %s 步 [%s/%s] %s｜建议：%s"
                         % (it.get("step"), it.get("kind"),
                            LEVEL_TEXT.get(it.get("level"), ("中", ""))[0],
                            it.get("detail"), it.get("fix")))
        QApplication.clipboard().setText("\n".join(lines) or "（无问题）")


class AiDocDialog(QDialog):
    """文档型 AI 结果（章节表 / 考题）的预览：可改文本、确认后写进教程。"""

    def __init__(self, parent, title, html, note="", ok_text="保存到教程"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(860, 620)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        if note:
            lab = QLabel(note)
            lab.setObjectName("Hint")
            lab.setWordWrap(True)
            lay.addWidget(lab)
        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(False)
        self.browser.setHtml(html)
        lay.addWidget(self.browser, 1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)
        b_ok = QPushButton(ok_text)
        b_ok.setObjectName("Primary")
        b_ok.setDefault(True)
        b_ok.clicked.connect(self.accept)
        btns.addWidget(b_ok)
        lay.addLayout(btns)
