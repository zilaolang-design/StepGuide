# -*- coding: utf-8 -*-
"""把「自动分章」「培训考题」渲染成 HTML 片段。

对话框预览和 HTML 导出共用这一份渲染，避免两处写法不一致
（曾经吃过"预览好看、导出错位"的亏）。

约定：返回的是**片段**，外层样式（颜色、字体、间距）由调用方的 CSS 决定；
类名固定为 chap-list / quiz / quiz-q 等，导出模板里已写好对应样式。
"""
from html import escape


def chapters_html(chapters) -> str:
    """章节表 → <ol class="chap-list">。"""
    if not chapters:
        return ""
    rows = []
    for ch in chapters:
        span = "%s–%s 步" % (ch.get("from"), ch.get("to"))
        summary = escape(str(ch.get("summary") or ""))
        rows.append(
            '<li><b>%s</b> <span class="chap-span">%s</span>%s</li>'
            % (escape(str(ch.get("title") or "")), escape(span),
               ('<div class="chap-sum">%s</div>' % summary) if summary else ""))
    return '<ol class="chap-list">%s</ol>' % "".join(rows)


def quiz_html(questions) -> str:
    """考题 → <div class="quiz">；答案放在 <details> 里，默认收起（培训用）。"""
    if not questions:
        return ""
    out = []
    for i, q in enumerate(questions, 1):
        opts = []
        for j, o in enumerate(q.get("options") or []):
            mark = " ✔" if j == int(q.get("answer") or 0) else ""
            opts.append('<li class="%s">%s%s</li>'
                        % ("ok" if mark else "", escape(str(o)), mark))
        exp = escape(str(q.get("explain") or ""))
        step = str(q.get("step") or "").strip()
        head = '%s%s' % (escape(str(q.get("q") or "")),
                         (' <span class="quiz-step">（第 %s 步）</span>'
                          % escape(step)) if step else "")
        out.append(
            '<div class="quiz-q"><div class="quiz-title">%d. %s</div>'
            '<ol class="quiz-opts" type="A">%s</ol>'
            '<details><summary>看答案</summary><div class="quiz-ans">'
            '正确答案：%s%s</div></details></div>'
            % (i, head, "".join(opts),
               escape(_letter(int(q.get("answer") or 0))),
               ("<br>解释：" + exp) if exp else ""))
    return '<div class="quiz">%s</div>' % "".join(out)


def _letter(i: int) -> str:
    return "ABCDEFGH"[i] if 0 <= i < 8 else "?"


def quiz_plain_text(questions) -> str:
    """考题的纯文本版（贴到别处、发给同事用）。"""
    lines = []
    for i, q in enumerate(questions, 1):
        lines.append("%d. %s" % (i, q.get("q") or ""))
        for j, o in enumerate(q.get("options") or []):
            lines.append("   %s. %s" % (_letter(j), o))
        lines.append("   答案：%s" % _letter(int(q.get("answer") or 0)))
        if q.get("explain"):
            lines.append("   解释：%s" % q["explain"])
        lines.append("")
    return "\n".join(lines).strip()
