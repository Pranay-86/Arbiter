"""
LEGACY — this PyQt6 desktop GUI has been replaced by the web interface
(`interface/web_server.py` + `interface/web/index.html`), launched via
`python main_gui.py`. This file is no longer on the live execution path
and is kept only for reference (file deletion is unreliable on this
workspace's mounted filesystem). It still works if you install PyQt6 and
call `interface.gui_interface.launch_gui(agent)` manually, but it will
not receive further fixes.

Arbiter GUI — second-generation rebuild.

Scope of this pass, on top of the previous rewrite (which fixed layout,
the composer, and the conversation model — see ROBUSTNESS_PLAN.md):

  - Conversations now persist to disk (`gui_data/`) via interface/gui_store.py.
    Previously the entire sidebar history lived only in memory — closing
    the window discarded it. Not acceptable for something meant to be
    used day to day.
  - The "Debug mode" checkbox used to do nothing at all. It now toggles a
    real, expandable per-message trace (tool calls + task graph status),
    fed by a new `AgentLoop.last_trace` attribute — closing a gap flagged
    directly in ROBUSTNESS_PLAN.md's backlog ("nothing surfaces the task
    graph to the user yet").
  - Messages get a small hover toolbar: copy (both roles), edit-and-resend
    (user messages), regenerate (bot messages).
  - Code blocks get a working copy button; links (markdown or bare URLs)
    are now actually clickable and open in the system browser — the
    previous version rendered them but never wired anchorClicked, so
    every link was inert.
  - Auto-scroll is now "smart": if you've scrolled up to read history, a
    new response won't yank you back down — a small "New messages" pill
    appears instead.
  - A real Stop button replaces the send button while a response is
    generating (Escape still works too).
  - Sidebar: search/filter, date grouping (Today / Yesterday / Previous 7
    Days / Older), inline rename (double-click), delete (hover to reveal,
    confirms first).

pip install PyQt6
"""

import sys
import re
import time
import html as html_lib
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTextBrowser, QTextEdit, QPushButton, QLabel, QScrollArea,
    QFrame, QSizePolicy, QListWidget, QListWidgetItem, QCheckBox,
    QLineEdit, QMessageBox,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QSize, QUrl
from PyQt6.QtGui import QFont, QColor, QPalette, QDesktopServices, QTextCursor

from config.config_loader import cfg
from core.logger import get_logger
from interface import gui_store

logger = get_logger("gui_interface")

# ── Design tokens ────────────────────────────────────────────────────────
C_BG           = "#0f0f10"
C_BG_SIDEBAR   = "#0a0a0b"
C_BG_SURFACE   = "#161618"
C_BG_INPUT     = "#1c1c1f"
C_BG_USER_MSG  = "#1e1e24"
C_BORDER       = "#242428"
C_BORDER_FOCUS = "#5b5bd6"

C_ACCENT       = "#6366f1"
C_ACCENT_GLOW  = "#818cf8"
C_ACCENT_DIM   = "#3730a3"

C_TEXT_PRI     = "#e8e8ed"
C_TEXT_SEC     = "#8b8b99"
C_TEXT_DIM     = "#4b4b56"

C_CODE_BG      = "#0d0d10"
C_CODE_BORDER  = "#2a2a30"
C_CODE_TEXT    = "#a5b4fc"

C_SUCCESS      = "#34d399"
C_ERROR        = "#f87171"
C_THINKING     = "#818cf8"

SIDEBAR_W      = 292
CONTENT_MAX_W  = 920
CONTENT_MARGIN = 96
FONT           = "DM Sans"
FONT_FALLBACK  = "Segoe UI"
MONO           = "JetBrains Mono"

IDENTITY = cfg.get("models.identity_name", "Arbiter")
MODEL_ID = cfg.get("models.default_model", "")


# ── Conversation model ────────────────────────────────────────────────────
@dataclass
class Message:
    role: str          # "user" | "bot"
    text: str
    ts: str
    trace: Optional[dict] = None


@dataclass
class Conversation:
    id: int
    title: str = "New conversation"
    messages: List[Message] = field(default_factory=list)
    started: bool = False       # flips true (and gets a sidebar row) on first message
    created_ts: float = field(default_factory=time.time)
    updated_ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title, "started": self.started,
            "created_ts": self.created_ts, "updated_ts": self.updated_ts,
            "messages": [
                {"role": m.role, "text": m.text, "ts": m.ts, "trace": m.trace}
                for m in self.messages
            ],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Conversation":
        conv = cls(
            id=d["id"], title=d.get("title", "New conversation"),
            started=d.get("started", True),
            created_ts=d.get("created_ts", time.time()),
            updated_ts=d.get("updated_ts", time.time()),
        )
        conv.messages = [
            Message(role=m.get("role", "bot"), text=m.get("text", ""),
                    ts=m.get("ts", ""), trace=m.get("trace"))
            for m in d.get("messages", [])
        ]
        return conv


# ── Worker ─────────────────────────────────────────────────────────────────
class AgentWorker(QThread):
    done  = pyqtSignal(str, dict)
    error = pyqtSignal(str)

    def __init__(self, agent, text):
        super().__init__()
        self.agent = agent
        self.text  = text

    def run(self):
        try:
            result = str(self.agent.run(self.text))
            trace  = getattr(self.agent, "last_trace", None) or {}
            self.done.emit(result, trace)
        except Exception as e:
            logger.error("AgentWorker: agent.run() raised: %s", e, exc_info=True)
            self.error.emit(str(e))


# ── Markdown → HTML ────────────────────────────────────────────────────────
def _esc(t):
    return html_lib.escape(t)


def _inline(text):
    """
    Renders bold/italic/code plus links. Links are extracted to
    placeholders *before* bold/italic/code substitution runs (and restored
    after), so a URL containing underscores or asterisks can't accidentally
    get mangled by the italic/bold regexes.
    """
    text = _esc(text)
    links: List[str] = []

    def _stash(html_snippet: str) -> str:
        idx = len(links)
        links.append(html_snippet)
        return f"\x00L{idx}\x00"

    def _md_link(m):
        label, url = m.group(1), m.group(2)
        return _stash(
            f'<a href="{url}" style="color:{C_ACCENT_GLOW};text-decoration:none;'
            f'border-bottom:1px solid {C_ACCENT_DIM};">{label}</a>'
        )

    def _bare_url(m):
        url = m.group(0)
        return _stash(
            f'<a href="{url}" style="color:{C_ACCENT_GLOW};text-decoration:none;'
            f'border-bottom:1px solid {C_ACCENT_DIM};">{url}</a>'
        )

    text = re.sub(r"\[([^\]\[]+)\]\((https?://[^\s)]+)\)", _md_link, text)
    text = re.sub(r"https?://[^\s<>\x00]+", _bare_url, text)

    text = re.sub(r"\*\*(.+?)\*\*",
        rf'<strong style="color:{C_TEXT_PRI};font-weight:650;">\1</strong>', text)
    text = re.sub(r"\*(.+?)\*",
        rf'<em style="color:{C_TEXT_SEC};">\1</em>', text)
    text = re.sub(r"`(.+?)`",
        rf'<code style="background:{C_CODE_BG};color:{C_CODE_TEXT};'
        rf'font-family:{MONO},Consolas,monospace;font-size:8.5pt;'
        rf'padding:1px 6px;border-radius:4px;'
        rf'border:1px solid {C_CODE_BORDER};">\1</code>', text)

    for i, snippet in enumerate(links):
        text = text.replace(f"\x00L{i}\x00", snippet)
    return text


def md_to_html(text, code_sink: Optional[list] = None):
    """
    code_sink, if given, is filled with the raw text of each fenced code
    block in order — Bubble uses this so the "Copy" link embedded in each
    block's header (href="copycode:N") knows what to put on the clipboard.
    """
    if code_sink is None:
        code_sink = []
    lines, out = text.split("\n"), []
    in_code = in_list = in_ol = in_quote = False
    code_idx = -1

    def _close_blocks():
        nonlocal in_list, in_ol, in_quote
        if in_list:  out.append("</ul>"); in_list = False
        if in_ol:    out.append("</ol>"); in_ol = False
        if in_quote: out.append("</blockquote>"); in_quote = False

    for raw in lines:
        m_fence = re.match(r"^```(\w*)", raw.strip())
        if m_fence or raw.strip() == "```":
            _close_blocks()
            if in_code:
                out.append("</code></pre>")
                in_code = False
            else:
                lang = m_fence.group(1) if m_fence else ""
                code_idx = len(code_sink)
                code_sink.append("")   # reserved slot, filled when the block closes
                badge = '<span style="float:right;">'
                if lang:
                    badge += (
                        f'<span style="color:{C_TEXT_DIM};font-size:7.5pt;'
                        f'font-family:{MONO},monospace;margin-right:10px;">'
                        f'{lang.upper()}</span>'
                    )
                badge += (
                    f'<a href="copycode:{code_idx}" style="color:{C_TEXT_DIM};'
                    f'font-size:7.5pt;text-decoration:none;font-family:{MONO},monospace;">'
                    f'⧉ Copy</a></span>'
                )
                out.append(
                    f'<pre style="background:{C_CODE_BG};border:1px solid {C_CODE_BORDER};'
                    f'border-radius:10px;padding:14px 16px;margin:12px 0;overflow-x:auto;'
                    f'line-height:1.6;">{badge}'
                    f'<code style="color:{C_CODE_TEXT};font-family:{MONO},Consolas,monospace;'
                    f'font-size:8.5pt;">'
                )
                in_code = True
            continue

        if in_code:
            code_sink[code_idx] = (code_sink[code_idx] + "\n" + raw) if code_sink[code_idx] else raw
            out.append(_esc(raw) + "\n")
            continue

        line = raw

        if line.strip().startswith("> "):
            if in_list: out.append("</ul>"); in_list = False
            if in_ol:   out.append("</ol>");  in_ol = False
            if not in_quote:
                out.append(
                    f'<blockquote style="border-left:3px solid {C_BORDER};margin:8px 0;'
                    f'padding:2px 0 2px 14px;color:{C_TEXT_SEC};">'
                )
                in_quote = True
            out.append(f'<p style="margin:2px 0;line-height:1.7;">{_inline(line.strip()[2:])}</p>')
            continue
        elif in_quote:
            out.append("</blockquote>"); in_quote = False

        m_ol = re.match(r"^(\d+)\.\s+(.+)", line.strip())
        if m_ol:
            if in_list: out.append("</ul>"); in_list = False
            if not in_ol:
                out.append(f'<ol style="margin:6px 0;padding-left:24px;color:{C_TEXT_PRI};">')
                in_ol = True
            out.append(f'<li style="margin:4px 0;line-height:1.7;">{_inline(m_ol.group(2))}</li>')
            continue
        else:
            if in_ol: out.append("</ol>"); in_ol = False

        if re.match(r"^[-•*]\s+", line.strip()):
            if not in_list:
                out.append('<ul style="margin:6px 0;padding-left:22px;">')
                in_list = True
            content = re.sub(r"^[-•*]\s+", "", line.strip())
            out.append(f'<li style="margin:4px 0;color:{C_TEXT_PRI};line-height:1.7;">{_inline(content)}</li>')
            continue
        else:
            if in_list: out.append("</ul>"); in_list = False

        if line.startswith("### "):
            out.append(f'<h3 style="color:{C_TEXT_PRI};font-size:12pt;font-weight:650;margin:16px 0 5px;">{_inline(line[4:])}</h3>'); continue
        if line.startswith("## "):
            out.append(f'<h2 style="color:{C_TEXT_PRI};font-size:14pt;font-weight:700;margin:18px 0 6px;">{_inline(line[3:])}</h2>'); continue
        if line.startswith("# "):
            out.append(f'<h1 style="color:{C_TEXT_PRI};font-size:16pt;font-weight:750;margin:20px 0 8px;">{_inline(line[2:])}</h1>'); continue

        if re.match(r"^[-_*]{3,}$", line.strip()):
            out.append(f'<hr style="border:none;border-top:1px solid {C_BORDER};margin:16px 0;">'); continue

        if line.strip().startswith("✓"):
            out.append(f'<p style="color:{C_SUCCESS};margin:3px 0;line-height:1.7;">{_inline(line)}</p>'); continue
        if line.strip().startswith(("✗", "⚠")):
            out.append(f'<p style="color:{C_ERROR};margin:3px 0;line-height:1.7;">{_inline(line)}</p>'); continue

        if not line.strip():
            out.append("<br>"); continue

        out.append(f'<p style="color:{C_TEXT_PRI};margin:2px 0;line-height:1.8;letter-spacing:0.1px;">{_inline(line)}</p>')

    if in_list:  out.append("</ul>")
    if in_ol:    out.append("</ol>")
    if in_quote: out.append("</blockquote>")
    if in_code:  out.append("</code></pre>")
    return "\n".join(out)


# ── Small reusable icon button ──────────────────────────────────────────────
def _icon_button(glyph: str, tooltip: str, size: int = 22) -> QPushButton:
    btn = QPushButton(glyph)
    btn.setToolTip(tooltip)
    btn.setFixedSize(size, size)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setStyleSheet(f"""
        QPushButton {{ background:transparent; color:{C_TEXT_DIM}; border:none;
            border-radius:5px; font-size:10.5px; }}
        QPushButton:hover {{ background:{C_BG_SURFACE}; color:{C_TEXT_PRI}; }}
    """)
    return btn


# ── Text bubble ────────────────────────────────────────────────────────────
class Bubble(QTextBrowser):
    """
    Shared text-rendering widget for both roles. Links (real anchorClicked
    handling — the previous version rendered <a> tags but never wired the
    click signal, so they were inert) open externally; the "⧉ Copy" links
    embedded in code blocks copy that block's raw text to the clipboard.
    """
    tick   = pyqtSignal()
    copied = pyqtSignal()

    def __init__(self, role: str, parent=None):
        super().__init__(parent)
        self.role = role
        self._full = ""
        self._idx  = 0
        self._code_blocks: List[str] = []
        self._tmr  = QTimer(self)
        self._tmr.timeout.connect(self._step)

        self.setReadOnly(True)
        self.setOpenExternalLinks(False)
        self.setOpenLinks(False)   # we handle every click ourselves (see below)
        self.anchorClicked.connect(self._on_anchor_clicked)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFont(QFont(FONT, 10))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.document().setDocumentMargin(0 if role == "bot" else 14)
        self.document().contentsChanged.connect(self._relayout)

        if role == "bot":
            self.setStyleSheet(f"QTextBrowser {{ background:transparent; color:{C_TEXT_PRI}; border:none; }}")
        else:
            self.setStyleSheet(f"""
                QTextBrowser {{
                    background:{C_BG_USER_MSG}; color:{C_TEXT_PRI};
                    border:1px solid {C_BORDER}; border-radius:16px;
                    border-bottom-right-radius:4px;
                }}
            """)

    def _on_anchor_clicked(self, url: QUrl):
        s = url.toString()
        if s.startswith("copycode:"):
            try:
                idx = int(s.split(":", 1)[1])
            except ValueError:
                return
            if 0 <= idx < len(self._code_blocks):
                QApplication.clipboard().setText(self._code_blocks[idx])
                self.copied.emit()
        elif s.startswith("http://") or s.startswith("https://"):
            QDesktopServices.openUrl(url)

    def set_width(self, width: int):
        width = max(120, width)
        self._width = width
        self.setFixedWidth(width)
        self.document().setTextWidth(width)
        self._sync_height()

    def stream(self, text, instant=False):
        self._full = text; self._idx = 0; self.clear()
        if instant or len(text) < 60: self._finish()
        else: self._tmr.start(8)

    def _step(self):
        step = min(6, len(self._full) - self._idx)
        if step <= 0: self._tmr.stop(); self._finish(); return
        self._idx += step
        self.setPlainText(self._full[:self._idx])
        self._relayout(); self.tick.emit()

    def _finish(self):
        self._tmr.stop()
        if self.role == "bot":
            self._code_blocks = []
            self.setHtml(md_to_html(self._full, code_sink=self._code_blocks))
        else:
            self.setHtml(f'<span style="color:{C_TEXT_PRI};line-height:1.7;">{_inline(self._full)}</span>')
        self._relayout(); self.tick.emit()

    def _relayout(self):
        width = getattr(self, "_width", None) or self.width()
        self.document().setTextWidth(width)
        self._sync_height()

    def _sync_height(self):
        h = int(self.document().size().height()) + 8
        self.setFixedHeight(max(h, 24))


# ── Trace / debug expander ───────────────────────────────────────────────
class TraceExpander(QWidget):
    """
    Expandable "N steps · tool → tool → tool" strip under a bot message,
    only shown when debug mode is on. Backed by AgentLoop.last_trace,
    which previously existed nowhere a user could see it.
    """

    def __init__(self, trace: dict):
        super().__init__()
        self._trace = trace
        self._expanded = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(4)

        calls = trace.get("tool_calls") or []
        summary = f"▸ {len(calls)} step{'s' if len(calls) != 1 else ''}"
        names = [c.get("tool", "") for c in calls if c.get("tool")]
        if names:
            summary += "  ·  " + " → ".join(names)

        self._toggle = QPushButton(summary)
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.setFont(QFont(FONT, 7.5))
        self._toggle.setStyleSheet(f"""
            QPushButton {{ background:transparent; color:{C_TEXT_DIM}; border:none;
                text-align:left; padding:2px 0; }}
            QPushButton:hover {{ color:{C_TEXT_SEC}; }}
        """)
        self._toggle.clicked.connect(self._toggle_body)
        lay.addWidget(self._toggle)

        self._body = QLabel(self._format_body())
        self._body.setFont(QFont(MONO, 8))
        self._body.setStyleSheet(
            f"color:{C_TEXT_SEC};background:{C_CODE_BG};border:1px solid {C_CODE_BORDER};"
            f"border-radius:8px;padding:8px 10px;"
        )
        self._body.setWordWrap(True)
        self._body.hide()
        lay.addWidget(self._body)

    def _format_body(self) -> str:
        calls = self._trace.get("tool_calls") or []
        if not calls:
            return "(answered directly — no tools used)"
        lines = []
        for c in calls:
            mark = "✓" if c.get("status") == "success" else "✗"
            lines.append(f"{mark}  {c.get('tool', '')}")
        graph = self._trace.get("task_graph")
        if graph:
            lines.append("")
            lines.append("plan:")
            for t in graph:
                lines.append(f"  [{t.get('status', '?'):>8}]  {t.get('description', '')}")
        return "\n".join(lines)

    def _toggle_body(self):
        self._expanded = not self._expanded
        self._body.setVisible(self._expanded)
        text = self._toggle.text()
        arrow = "▾" if self._expanded else "▸"
        self._toggle.setText(arrow + text[1:])


# ── Message row ────────────────────────────────────────────────────────────
class MsgRow(QWidget):
    tick         = pyqtSignal()
    sig_copied   = pyqtSignal()
    sig_edit     = pyqtSignal(int)
    sig_regen    = pyqtSignal(int)

    def __init__(self, text, role, ts, msg_index, animate=False, trace=None, show_trace=False):
        super().__init__()
        self.role = role
        self.msg_index = msg_index
        self._raw_text = text
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setStyleSheet(f"background:{C_BG};")

        self._vbox = QVBoxLayout(self)
        self._vbox.setContentsMargins(0, 20, 0, 8)
        self._vbox.setSpacing(0)

        self.bubble: Optional[Bubble] = None
        self._toolbar: Optional[QWidget] = None
        can_regen = role == "bot" and msg_index >= 1

        if role == "bot":
            self._build_bot(text, ts, animate, trace, show_trace, can_regen)
        else:
            self._build_user(text, ts, animate)

    # -- hover reveal ---------------------------------------------------

    def enterEvent(self, event):
        if self._toolbar is not None:
            self._toolbar.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._toolbar is not None:
            self._toolbar.setVisible(False)
        super().leaveEvent(event)

    # -- building ---------------------------------------------------------

    def _avatar(self, letter, bg, fg, size=34):
        av = QLabel(letter); av.setFixedSize(size, size)
        av.setAlignment(Qt.AlignmentFlag.AlignCenter)
        av.setFont(QFont(FONT, 11, QFont.Weight.Bold))
        av.setStyleSheet(f"background:{bg};color:{fg};border-radius:{size//2}px;")
        return av

    def _build_toolbar(self, role: str, can_regen: bool) -> QWidget:
        bar = QWidget()
        lay = QHBoxLayout(bar); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(2)

        self._btn_copy = _icon_button("⧉", "Copy")
        self._btn_copy.clicked.connect(self._do_copy)
        lay.addWidget(self._btn_copy)

        if role == "user":
            btn_edit = _icon_button("✎", "Edit & resend")
            btn_edit.clicked.connect(lambda: self.sig_edit.emit(self.msg_index))
            lay.addWidget(btn_edit)

        if role == "bot" and can_regen:
            btn_regen = _icon_button("⟳", "Regenerate")
            btn_regen.clicked.connect(lambda: self.sig_regen.emit(self.msg_index))
            lay.addWidget(btn_regen)

        bar.setVisible(False)
        return bar

    def _do_copy(self):
        QApplication.clipboard().setText(self._raw_text)
        self.sig_copied.emit()
        self._btn_copy.setText("✓")
        QTimer.singleShot(1200, lambda: self._btn_copy.setText("⧉"))

    def _build_bot(self, text, ts, animate, trace, show_trace, can_regen):
        hdr = QHBoxLayout(); hdr.setSpacing(10); hdr.setContentsMargins(0, 0, 0, 8)
        hdr.addWidget(self._avatar(IDENTITY[0].upper(), C_ACCENT_DIM, C_ACCENT_GLOW),
                      alignment=Qt.AlignmentFlag.AlignVCenter)
        nm = QLabel(IDENTITY); nm.setFont(QFont(FONT, 9, QFont.Weight.Bold))
        nm.setStyleSheet(f"color:{C_TEXT_PRI};letter-spacing:0.3px;")
        hdr.addWidget(nm, alignment=Qt.AlignmentFlag.AlignVCenter)
        hdr.addStretch()
        self._toolbar = self._build_toolbar("bot", can_regen)
        hdr.addWidget(self._toolbar, alignment=Qt.AlignmentFlag.AlignVCenter)
        tsl = QLabel(ts); tsl.setFont(QFont(FONT, 8))
        tsl.setStyleSheet(f"color:{C_TEXT_DIM};")
        hdr.addWidget(tsl, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._vbox.addLayout(hdr)

        show_trace_now = bool(trace and show_trace and trace.get("mode") == "task")
        wrap = QHBoxLayout(); wrap.setContentsMargins(46, 0, 0, 4 if show_trace_now else 16)
        self.bubble = Bubble("bot")
        self.bubble.tick.connect(self.tick)
        self.bubble.copied.connect(self.sig_copied)
        wrap.addWidget(self.bubble)
        self._vbox.addLayout(wrap)
        self.bubble.stream(text, instant=not animate)

        if show_trace_now:
            trace_wrap = QHBoxLayout(); trace_wrap.setContentsMargins(46, 0, 0, 16)
            trace_wrap.addWidget(TraceExpander(trace))
            self._vbox.addLayout(trace_wrap)

    def _build_user(self, text, ts, animate):
        hdr = QHBoxLayout(); hdr.setSpacing(10); hdr.setContentsMargins(0, 0, 0, 8)
        tsl = QLabel(ts); tsl.setFont(QFont(FONT, 8))
        tsl.setStyleSheet(f"color:{C_TEXT_DIM};")
        hdr.addWidget(tsl, alignment=Qt.AlignmentFlag.AlignVCenter)
        hdr.addStretch()
        self._toolbar = self._build_toolbar("user", False)
        hdr.addWidget(self._toolbar, alignment=Qt.AlignmentFlag.AlignVCenter)
        nm = QLabel("You"); nm.setFont(QFont(FONT, 9, QFont.Weight.Bold))
        nm.setStyleSheet(f"color:{C_TEXT_PRI};letter-spacing:0.3px;")
        hdr.addWidget(nm, alignment=Qt.AlignmentFlag.AlignVCenter)
        hdr.addWidget(self._avatar("Y", "#2a2a35", C_TEXT_SEC),
                      alignment=Qt.AlignmentFlag.AlignVCenter)
        self._vbox.addLayout(hdr)

        row = QHBoxLayout(); row.setContentsMargins(46, 0, 0, 16); row.addStretch()
        self.bubble = Bubble("user")
        self.bubble.tick.connect(self.tick)
        row.addWidget(self.bubble)
        self._vbox.addLayout(row)
        self.bubble.stream(text, instant=not animate)

    def set_content_width(self, width: int):
        if not self.bubble:
            return
        if self.role == "bot":
            self.bubble.set_width(width)
        else:
            self.bubble.set_width(min(int(width * 0.72), 640))


# ── Thinking indicator ─────────────────────────────────────────────────────
class ThinkingRow(QWidget):
    def __init__(self):
        super().__init__()
        self._phase = 0
        self._tmr = QTimer(self); self._tmr.timeout.connect(self._tick)
        self._build()

    def _build(self):
        lay = QHBoxLayout(self); lay.setContentsMargins(0, 8, 0, 8)
        col = QWidget()
        col.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        inn = QHBoxLayout(col); inn.setContentsMargins(0, 0, 0, 0); inn.setSpacing(12)

        av = QLabel(IDENTITY[0].upper()); av.setFixedSize(34, 34)
        av.setAlignment(Qt.AlignmentFlag.AlignCenter)
        av.setFont(QFont(FONT, 11, QFont.Weight.Bold))
        av.setStyleSheet(f"background:{C_ACCENT_DIM};color:{C_ACCENT_GLOW};border-radius:17px;")
        inn.addWidget(av, alignment=Qt.AlignmentFlag.AlignTop)

        vcol = QVBoxLayout(); vcol.setSpacing(2)
        nm = QLabel(IDENTITY); nm.setFont(QFont(FONT, 9, QFont.Weight.Bold))
        nm.setStyleSheet(f"color:{C_TEXT_PRI};"); vcol.addWidget(nm)
        self._lbl = QLabel(); self._lbl.setFont(QFont(FONT, 9))
        self._lbl.setStyleSheet(f"color:{C_THINKING};"); vcol.addWidget(self._lbl)
        inn.addLayout(vcol); inn.addStretch()

        lay.addWidget(col)
        self._tick()

    def start(self): self._phase = 0; self._tmr.start(450); self.show()
    def stop(self):  self._tmr.stop(); self.hide()

    def _tick(self):
        f = ["Thinking ·", "Thinking · ·", "Thinking · · ·", "Thinking · ·"]
        self._lbl.setText(f[self._phase % len(f)]); self._phase += 1


# ── Sidebar conversation row ─────────────────────────────────────────────
class ConversationItem(QWidget):
    sig_select = pyqtSignal(int)
    sig_rename = pyqtSignal(int, str)
    sig_delete = pyqtSignal(int)

    def __init__(self, conv_id: int, title: str):
        super().__init__()
        self.conv_id = conv_id
        self._selected = False
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 6, 7)
        lay.setSpacing(4)

        self._label = QLabel(self._truncate(title))
        self._label.setFont(QFont(FONT, 9))
        self._label.setStyleSheet(f"color:{C_TEXT_SEC}; background:transparent;")
        lay.addWidget(self._label, stretch=1)

        self._edit = QLineEdit(title)
        self._edit.setFont(QFont(FONT, 9))
        self._edit.setStyleSheet(
            f"QLineEdit{{color:{C_TEXT_PRI};background:{C_BG_INPUT};"
            f"border:1px solid {C_BORDER_FOCUS};border-radius:5px;padding:2px 4px;}}"
        )
        self._edit.hide()
        self._edit.editingFinished.connect(self._commit_rename)
        lay.addWidget(self._edit, stretch=1)

        self._btn_del = QPushButton("×")
        self._btn_del.setFixedSize(18, 18)
        self._btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_del.setStyleSheet(f"""
            QPushButton {{ background:transparent; color:{C_TEXT_DIM}; border:none;
                border-radius:4px; font-size:13px; }}
            QPushButton:hover {{ background:{C_ERROR}; color:white; }}
        """)
        self._btn_del.hide()
        self._btn_del.clicked.connect(self._confirm_delete)
        lay.addWidget(self._btn_del)

        self._apply_style()

    def _truncate(self, title: str) -> str:
        title = (title or "").replace("\n", " ").strip() or "New conversation"
        return title[:34] + ("…" if len(title) > 34 else "")

    def set_title(self, title: str):
        self._label.setText(self._truncate(title))
        self._edit.setText(title)

    def set_selected(self, selected: bool):
        self._selected = selected
        self._apply_style()

    def _apply_style(self):
        if self._selected:
            self.setStyleSheet(f"QWidget{{background:{C_BG_SURFACE};border:1px solid {C_BORDER};border-radius:8px;}}")
        else:
            self.setStyleSheet("QWidget{background:transparent;border:1px solid transparent;border-radius:8px;}")

    def enterEvent(self, event):
        self._btn_del.show()
        if not self._selected:
            self.setStyleSheet(f"QWidget{{background:{C_BG_SURFACE};border:1px solid transparent;border-radius:8px;}}")
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._btn_del.hide()
        self._apply_style()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.sig_select.emit(self.conv_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self._label.hide()
        self._edit.show()
        self._edit.setFocus()
        self._edit.selectAll()
        super().mouseDoubleClickEvent(event)

    def _commit_rename(self):
        if self._edit.isHidden():
            return
        new_title = self._edit.text().strip() or self._label.text()
        self._edit.hide()
        self._label.show()
        self.set_title(new_title)
        self.sig_rename.emit(self.conv_id, new_title)

    def _confirm_delete(self):
        box = QMessageBox(self)
        box.setWindowTitle("Delete conversation")
        box.setText("Delete this conversation? This can't be undone.")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.sig_delete.emit(self.conv_id)


# ── Sidebar ────────────────────────────────────────────────────────────────
class Sidebar(QFrame):
    sig_new    = pyqtSignal()
    sig_dbg    = pyqtSignal(bool)
    sig_select = pyqtSignal(int)
    sig_rename = pyqtSignal(int, str)
    sig_delete = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.setFixedWidth(SIDEBAR_W)
        self.setStyleSheet(f"QFrame{{background:{C_BG_SIDEBAR};border-right:1px solid {C_BORDER};}}")
        self._entries: List[dict] = []
        self._rows: dict = {}
        self._active_id: Optional[int] = None
        self._build()

    def _build(self):
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)

        logo = QWidget(); logo.setFixedHeight(56)
        logo.setStyleSheet(f"background:{C_BG_SIDEBAR};")
        lr = QHBoxLayout(logo); lr.setContentsMargins(16, 0, 16, 0); lr.setSpacing(10)
        mark = QLabel("◈"); mark.setFont(QFont(FONT, 18))
        mark.setStyleSheet(f"color:{C_ACCENT};"); lr.addWidget(mark)
        name = QLabel(IDENTITY); name.setFont(QFont(FONT, 13, QFont.Weight.Bold))
        name.setStyleSheet(f"color:{C_TEXT_PRI};letter-spacing:-0.3px;"); lr.addWidget(name)
        lr.addStretch()
        badge = QLabel("AI"); badge.setFont(QFont(FONT, 7, QFont.Weight.Bold))
        badge.setStyleSheet(f"background:{C_ACCENT_DIM};color:{C_ACCENT_GLOW};"
                           f"border-radius:4px;padding:2px 5px;letter-spacing:0.5px;")
        lr.addWidget(badge); lay.addWidget(logo)
        lay.addWidget(self._div())

        nb = QPushButton("＋  New conversation"); nb.setFixedHeight(38)
        nb.setFont(QFont(FONT, 9)); nb.setCursor(Qt.CursorShape.PointingHandCursor)
        nb.setStyleSheet(f"""
            QPushButton{{background:transparent;color:{C_TEXT_SEC};border:1px solid {C_BORDER};
            border-radius:9px;margin:10px 12px 6px 12px;text-align:left;padding:0 12px;}}
            QPushButton:hover{{background:{C_BG_SURFACE};color:{C_TEXT_PRI};border-color:{C_BORDER_FOCUS};}}
        """)
        nb.clicked.connect(self.sig_new); lay.addWidget(nb)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Search conversations…")
        self._search.setToolTip("Search conversations (Ctrl+F)")
        self._search.setFont(QFont(FONT, 9))
        self._search.setStyleSheet(f"""
            QLineEdit {{ background:{C_BG_INPUT}; color:{C_TEXT_PRI}; border:1px solid {C_BORDER};
                border-radius:8px; padding:6px 10px; margin:2px 12px 8px 12px; }}
            QLineEdit:focus {{ border-color:{C_BORDER_FOCUS}; }}
        """)
        self._search.textChanged.connect(lambda t: self._rebuild(t))
        lay.addWidget(self._search)

        self._hist = QListWidget()
        self._hist.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self._hist.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._hist.setStyleSheet(f"""
            QListWidget{{background:transparent;border:none;outline:none;padding:2px 8px;}}
            QListWidget::item{{border:none;padding:0;margin:1px 0;}}
            QScrollBar:vertical{{background:transparent;width:3px;}}
            QScrollBar::handle:vertical{{background:{C_BORDER};border-radius:1px;min-height:20px;}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;}}
        """)
        lay.addWidget(self._hist, stretch=1)
        lay.addWidget(self._div())

        bot = QWidget(); bot.setStyleSheet(f"background:{C_BG_SIDEBAR};")
        bl = QVBoxLayout(bot); bl.setContentsMargins(12, 8, 12, 12); bl.setSpacing(6)
        dr = QHBoxLayout()
        dl = QLabel("Debug mode"); dl.setFont(QFont(FONT, 8))
        dl.setStyleSheet(f"color:{C_TEXT_SEC};"); dr.addWidget(dl); dr.addStretch()
        self._dbg = QCheckBox()
        self._dbg.setStyleSheet(f"""
            QCheckBox::indicator{{width:15px;height:15px;border-radius:4px;
                border:1px solid {C_BORDER};background:transparent;}}
            QCheckBox::indicator:checked{{background:{C_ACCENT};border-color:{C_ACCENT};}}
            QCheckBox::indicator:hover{{border-color:{C_ACCENT_GLOW};}}
        """)
        self._dbg.toggled.connect(self.sig_dbg); dr.addWidget(self._dbg)
        bl.addLayout(dr)
        if MODEL_ID:
            ml = QLabel(f"⬡  {MODEL_ID}"); ml.setFont(QFont(FONT, 7))
            ml.setStyleSheet(f"color:{C_TEXT_DIM};letter-spacing:0.3px;")
            ml.setWordWrap(True); bl.addWidget(ml)
        lay.addWidget(bot)

    def _div(self):
        d = QFrame(); d.setFrameShape(QFrame.Shape.HLine)
        d.setFixedHeight(1); d.setStyleSheet(f"background:{C_BORDER};border:none;")
        return d

    # -- public API ---------------------------------------------------------

    def set_entries(self, entries: List[dict]):
        self._entries = list(entries)
        self._rebuild(self._search.text())

    def update_conversation(self, conv_id: int, title: str, updated_ts: float):
        for e in self._entries:
            if e["id"] == conv_id:
                e["title"] = title
                e["updated_ts"] = updated_ts
                break
        else:
            self._entries.append({"id": conv_id, "title": title, "updated_ts": updated_ts})
        self._entries.sort(key=lambda e: e.get("updated_ts", 0), reverse=True)
        self._rebuild(self._search.text())
        self.select_conversation(conv_id)

    def remove_conversation(self, conv_id: int):
        self._entries = [e for e in self._entries if e["id"] != conv_id]
        if self._active_id == conv_id:
            self._active_id = None
        self._rebuild(self._search.text())

    def select_conversation(self, conv_id: int):
        self._active_id = conv_id
        for cid, row in self._rows.items():
            row.set_selected(cid == conv_id)

    def set_debug_checked(self, checked: bool):
        self._dbg.blockSignals(True)
        self._dbg.setChecked(checked)
        self._dbg.blockSignals(False)

    def focus_search(self):
        self._search.setFocus()
        self._search.selectAll()

    # -- internal -------------------------------------------------------------

    def _rebuild(self, filter_text: str = ""):
        self._hist.clear()
        self._rows.clear()
        filter_text = (filter_text or "").strip().lower()

        for label, items in self._group_by_date(self._entries):
            visible = [e for e in items if not filter_text or filter_text in e.get("title", "").lower()]
            if not visible:
                continue
            self._add_header(label)
            for e in visible:
                self._add_row(e["id"], e.get("title", ""))

        if self._active_id is not None:
            self.select_conversation(self._active_id)

    def _add_header(self, label: str):
        item = QListWidgetItem()
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setSizeHint(QSize(0, 26))
        self._hist.addItem(item)
        lbl = QLabel(label)
        lbl.setFont(QFont(FONT, 7, QFont.Weight.Bold))
        lbl.setStyleSheet(f"color:{C_TEXT_DIM};padding:8px 6px 2px;letter-spacing:1.2px;")
        self._hist.setItemWidget(item, lbl)

    def _add_row(self, conv_id: int, title: str):
        item = QListWidgetItem()
        item.setSizeHint(QSize(0, 36))
        self._hist.addItem(item)
        row = ConversationItem(conv_id, title)
        row.sig_select.connect(self.sig_select)
        row.sig_rename.connect(self.sig_rename)
        row.sig_delete.connect(self.sig_delete)
        self._hist.setItemWidget(item, row)
        self._rows[conv_id] = row

    @staticmethod
    def _group_by_date(entries: List[dict]):
        now = time.time()
        groups = {"Today": [], "Yesterday": [], "Previous 7 Days": [], "Older": []}
        for e in entries:
            age_days = (now - e.get("updated_ts", now)) / 86400
            if age_days < 1:
                groups["Today"].append(e)
            elif age_days < 2:
                groups["Yesterday"].append(e)
            elif age_days < 7:
                groups["Previous 7 Days"].append(e)
            else:
                groups["Older"].append(e)
        return [(k, v) for k, v in groups.items() if v]


# ── Welcome widget ─────────────────────────────────────────────────────────
class Welcome(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self); lay.setAlignment(Qt.AlignmentFlag.AlignCenter); lay.setSpacing(12)
        mark = QLabel("◈"); mark.setFont(QFont(FONT, 52))
        mark.setStyleSheet(f"color:{C_ACCENT};"); mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(mark)
        title = QLabel(IDENTITY); title.setFont(QFont(FONT, 24, QFont.Weight.Bold))
        title.setStyleSheet(f"color:{C_TEXT_PRI};letter-spacing:-0.8px;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter); lay.addWidget(title)
        sub = QLabel("Your autonomous AI agent — ready to act.")
        sub.setFont(QFont(FONT, 11)); sub.setStyleSheet(f"color:{C_TEXT_SEC};")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter); lay.addWidget(sub)
        lay.addSpacing(28)
        caps = [("⟡", "Research"), ("⟐", "Run Code"), ("⊙", "Files"), ("⬡", "Browse"), ("◎", "Control")]
        row = QHBoxLayout(); row.setAlignment(Qt.AlignmentFlag.AlignCenter); row.setSpacing(8)
        for icon, lbl in caps:
            chip = QLabel(f"{icon}  {lbl}"); chip.setFont(QFont(FONT, 8))
            chip.setStyleSheet(f"background:{C_BG_SURFACE};color:{C_TEXT_SEC};"
                             f"border:1px solid {C_BORDER};border-radius:20px;padding:6px 14px;")
            row.addWidget(chip)
        lay.addLayout(row)


# ── Composer (multi-line input) ─────────────────────────────────────────────
class Composer(QTextEdit):
    """
    Enter sends; Shift+Enter inserts a newline. Grows with content up to a
    cap, then scrolls.
    """
    sendRequested = pyqtSignal()

    _MIN_H = 44
    _MAX_H = 160

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setPlaceholderText(f"Message {IDENTITY}…  (Shift+Enter for a new line)")
        self.setAcceptRichText(False)
        self.setFont(QFont(FONT, 10))
        self.setFixedHeight(self._MIN_H)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet(f"""
            QTextEdit {{ background:transparent; color:{C_TEXT_PRI}; border:none; padding:10px 0; }}
            QScrollBar:vertical {{ background:transparent; width:4px; }}
            QScrollBar::handle:vertical {{ background:{C_BORDER}; border-radius:2px; }}
        """)
        self.textChanged.connect(self._auto_grow)

    def _auto_grow(self):
        doc_h = int(self.document().size().height()) + 20
        new_h = max(self._MIN_H, min(self._MAX_H, doc_h))
        if new_h != self.height():
            self.setFixedHeight(new_h)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)  # newline
            else:
                self.sendRequested.emit()
            return
        super().keyPressEvent(event)

    def value(self) -> str:
        return self.toPlainText().strip()

    def reset(self):
        self.clear()
        self.setFixedHeight(self._MIN_H)

    def load_for_edit(self, text: str):
        self.setPlainText(text)
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.setTextCursor(cursor)
        self.setFocus()


# ── Main window ────────────────────────────────────────────────────────────
class ArbiterWindow(QMainWindow):
    def __init__(self, agent):
        super().__init__()
        self.agent = agent
        self.worker: Optional[AgentWorker] = None

        self._conversations: dict = {}      # id -> Conversation (lazily loaded cache)
        self._index_entries: dict = {}      # id -> {id, title, updated_ts} (full index, always in memory)
        self._next_id = 1
        self._active: Optional[Conversation] = None
        self._message_widgets: List[QWidget] = []
        self._debug_mode = gui_store.load_settings().get("debug_mode", False)

        self.setWindowTitle(IDENTITY)
        self.setMinimumSize(860, 580)
        self.resize(1240, 860)
        self._palette()
        self._build()
        self._sidebar.set_debug_checked(self._debug_mode)
        self._load_index()
        self._new_conversation()

    # -- window chrome -----------------------------------------------------

    def _palette(self):
        p = QPalette()
        for role, hex_ in [
            (QPalette.ColorRole.Window, C_BG), (QPalette.ColorRole.WindowText, C_TEXT_PRI),
            (QPalette.ColorRole.Base, C_BG_INPUT), (QPalette.ColorRole.Text, C_TEXT_PRI),
            (QPalette.ColorRole.Button, C_BG_SURFACE), (QPalette.ColorRole.ButtonText, C_TEXT_PRI),
            (QPalette.ColorRole.Highlight, C_ACCENT), (QPalette.ColorRole.HighlightedText, "#ffffff"),
        ]:
            p.setColor(role, QColor(hex_))
        QApplication.instance().setPalette(p); self.setStyleSheet(f"background:{C_BG};")

    def _build(self):
        root = QWidget(); self.setCentralWidget(root)
        h = QHBoxLayout(root); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(0)

        self._sidebar = Sidebar()
        self._sidebar.sig_new.connect(self._new_conversation)
        self._sidebar.sig_dbg.connect(self._on_debug_toggle)
        self._sidebar.sig_select.connect(self._switch_conversation)
        self._sidebar.sig_rename.connect(self._on_rename)
        self._sidebar.sig_delete.connect(self._on_delete)
        h.addWidget(self._sidebar)
        h.addWidget(self._chat_panel(), stretch=1)

    def _chat_panel(self):
        panel = QWidget(); panel.setStyleSheet(f"background:{C_BG};")
        col = QVBoxLayout(panel); col.setContentsMargins(0, 0, 0, 0); col.setSpacing(0)

        self._scroll = QScrollArea(); self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"""
            QScrollArea{{background:{C_BG};border:none;}}
            QScrollBar:vertical{{background:transparent;width:6px;border-radius:3px;}}
            QScrollBar::handle:vertical{{background:{C_BORDER};border-radius:3px;min-height:24px;}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;}}
        """)

        self._chat_w = QWidget(); self._chat_w.setStyleSheet(f"background:{C_BG};")
        self._chat_lay = QVBoxLayout(self._chat_w)
        self._chat_lay.setContentsMargins(CONTENT_MARGIN, 0, CONTENT_MARGIN, 60)
        self._chat_lay.setSpacing(0)

        self._welcome = Welcome()
        self._chat_lay.addWidget(self._welcome)
        self._chat_lay.addStretch(1)

        self._thinking = ThinkingRow()
        self._thinking.hide()

        self._scroll.setWidget(self._chat_w)
        col.addWidget(self._scroll, stretch=1)
        col.addWidget(self._input_bar())
        return panel

    def _input_bar(self):
        wrap = QWidget(); wrap.setStyleSheet(f"background:{C_BG};")
        outer = QVBoxLayout(wrap); outer.setContentsMargins(0, 12, 0, 20); outer.setSpacing(8)
        centre = QWidget()
        centre.setMaximumWidth(CONTENT_MAX_W)
        centre.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        inn = QVBoxLayout(centre); inn.setContentsMargins(0, 0, 0, 0); inn.setSpacing(8)

        jump_row = QHBoxLayout(); jump_row.addStretch()
        self._jump_btn = QPushButton("↓  New messages")
        self._jump_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._jump_btn.setFixedHeight(26)
        self._jump_btn.setFont(QFont(FONT, 8))
        self._jump_btn.setStyleSheet(f"""
            QPushButton {{ background:{C_BG_SURFACE}; color:{C_TEXT_SEC}; border:1px solid {C_BORDER};
                border-radius:13px; padding:0 14px; }}
            QPushButton:hover {{ background:{C_ACCENT_DIM}; color:{C_ACCENT_GLOW}; border-color:{C_ACCENT}; }}
        """)
        self._jump_btn.clicked.connect(self._scroll_to_bottom_now)
        self._jump_btn.hide()
        jump_row.addWidget(self._jump_btn)
        jump_row.addStretch()
        inn.addLayout(jump_row)

        box = QFrame(); box.setObjectName("ib")
        box.setStyleSheet(f"""
            QFrame#ib{{background:{C_BG_INPUT};border:1px solid {C_BORDER};border-radius:14px;}}
            QFrame#ib:focus-within{{border-color:{C_BORDER_FOCUS};}}
        """)
        br = QHBoxLayout(box); br.setContentsMargins(16, 6, 8, 6); br.setSpacing(8)
        self._inp = Composer()
        self._inp.sendRequested.connect(self._send)
        br.addWidget(self._inp)
        self._sbtn = QPushButton("↑"); self._sbtn.setFixedSize(36, 36)
        self._sbtn.setFont(QFont(FONT, 14, QFont.Weight.Bold))
        self._sbtn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sbtn.setToolTip("Send")
        self._sbtn.setStyleSheet(f"""
            QPushButton{{background:{C_ACCENT};color:white;border:none;border-radius:10px;}}
            QPushButton:hover{{background:{C_ACCENT_GLOW};}}
            QPushButton:pressed{{background:{C_ACCENT_DIM};}}
            QPushButton:disabled{{background:{C_BG_SURFACE};color:{C_TEXT_DIM};border:1px solid {C_BORDER};}}
        """)
        self._sbtn.clicked.connect(self._send)
        br.addWidget(self._sbtn, alignment=Qt.AlignmentFlag.AlignBottom)
        inn.addWidget(box)

        sr = QHBoxLayout(); sr.setSpacing(6)
        self._dot = QLabel("●"); self._dot.setFont(QFont(FONT, 7))
        self._dot.setStyleSheet(f"color:{C_SUCCESS};"); sr.addWidget(self._dot)
        self._stxt = QLabel("Ready"); self._stxt.setFont(QFont(FONT, 8))
        self._stxt.setStyleSheet(f"color:{C_TEXT_DIM};"); sr.addWidget(self._stxt)
        sr.addStretch()
        hint = QLabel("Enter to send  ·  Shift+Enter newline  ·  Esc cancel  ·  Ctrl+N new chat")
        hint.setFont(QFont(FONT, 8))
        hint.setStyleSheet(f"color:{C_TEXT_DIM};letter-spacing:0.2px;"); sr.addWidget(hint)
        inn.addLayout(sr)

        row = QHBoxLayout(); row.addStretch(); row.addWidget(centre); row.addStretch()
        outer.addLayout(row); return wrap

    # -- layout helpers ------------------------------------------------------

    def _content_width(self) -> int:
        avail = self._scroll.viewport().width() - (CONTENT_MARGIN * 2)
        return max(280, min(CONTENT_MAX_W, avail))

    def _insert_before_stretch(self, widget):
        idx = self._chat_lay.count() - 1
        self._chat_lay.insertWidget(idx, widget)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self._content_width()
        for w in self._message_widgets:
            w.set_content_width(width)

    # -- persistence ------------------------------------------------------

    def _load_index(self):
        entries = gui_store.load_index()
        for e in entries:
            self._index_entries[e["id"]] = e
        self._sidebar.set_entries(list(self._index_entries.values()))
        self._next_id = (max(self._index_entries.keys()) + 1) if self._index_entries else 1

    def _persist_conversation(self, conv: Conversation):
        if not conv.started:
            return
        gui_store.save_conversation(conv.id, conv.to_dict())
        self._index_entries[conv.id] = {
            "id": conv.id, "title": conv.title, "updated_ts": conv.updated_ts
        }
        gui_store.save_index(list(self._index_entries.values()))
        self._sidebar.update_conversation(conv.id, conv.title, conv.updated_ts)

    def _touch_conversation(self, conv: Conversation):
        conv.updated_ts = time.time()
        self._persist_conversation(conv)

    def _persist_active(self):
        if self._active:
            self._persist_conversation(self._active)

    # -- conversation management ----------------------------------------------

    def _clear_panel(self):
        for w in self._message_widgets:
            self._chat_lay.removeWidget(w)
            w.setParent(None)
            w.deleteLater()
        self._message_widgets = []
        if self._thinking.parent() is not None:
            self._chat_lay.removeWidget(self._thinking)
            self._thinking.setParent(None)
        self._welcome.show()
        self._jump_btn.hide()

    def _new_conversation(self):
        conv = Conversation(id=self._next_id)
        self._next_id += 1
        self._conversations[conv.id] = conv
        self._active = conv
        self._clear_panel()
        self._update_window_title()

    def _switch_conversation(self, conv_id: int):
        conv = self._conversations.get(conv_id)
        if conv is None:
            data = gui_store.load_conversation(conv_id)
            if data is None:
                return
            conv = Conversation.from_dict(data)
            self._conversations[conv_id] = conv
        if conv is self._active:
            return
        self._active = conv
        self._rerender_active()
        self._sidebar.select_conversation(conv_id)
        self._update_window_title()

    def _rerender_active(self):
        self._clear_panel()
        conv = self._active
        if not conv:
            return
        width = self._content_width()
        for i, msg in enumerate(conv.messages):
            self._append_widget(msg.role, msg.text, msg.ts, animate=False,
                                 width=width, msg_index=i, trace=msg.trace)

    def _update_window_title(self):
        if self._active and self._active.started and self._active.title:
            short = self._active.title.strip().replace("\n", " ")
            short = short[:50] + ("…" if len(short) > 50 else "")
            self.setWindowTitle(f"{IDENTITY} — {short}")
        else:
            self.setWindowTitle(IDENTITY)

    def _on_rename(self, conv_id: int, new_title: str):
        conv = self._conversations.get(conv_id)
        if conv is None:
            data = gui_store.load_conversation(conv_id)
            if data is None:
                return
            conv = Conversation.from_dict(data)
            self._conversations[conv_id] = conv
        conv.title = new_title
        self._persist_conversation(conv)
        if self._active and self._active.id == conv_id:
            self._update_window_title()

    def _on_delete(self, conv_id: int):
        gui_store.delete_conversation(conv_id)
        self._conversations.pop(conv_id, None)
        self._index_entries.pop(conv_id, None)
        gui_store.save_index(list(self._index_entries.values()))
        self._sidebar.remove_conversation(conv_id)
        if self._active and self._active.id == conv_id:
            self._new_conversation()

    # -- message rendering -----------------------------------------------------

    def _append_widget(self, role, text, ts, animate, width=None, msg_index=-1, trace=None):
        if self._welcome.isVisible():
            self._welcome.hide()
        row = MsgRow(text, role, ts, msg_index, animate=animate,
                     trace=trace, show_trace=self._debug_mode)
        row.sig_copied.connect(self._flash_copied_status)
        row.sig_edit.connect(self._on_edit)
        row.sig_regen.connect(self._on_regenerate)
        row.set_content_width(width if width is not None else self._content_width())
        self._insert_before_stretch(row)
        self._message_widgets.append(row)
        row.tick.connect(lambda: self._scroll_maybe())
        self._scroll_maybe()
        return row

    def _near_bottom(self) -> bool:
        bar = self._scroll.verticalScrollBar()
        return (bar.maximum() - bar.value()) < 80

    def _scroll_maybe(self):
        if self._near_bottom():
            QTimer.singleShot(50, self._scroll_to_bottom_now)
        else:
            self._jump_btn.show()

    def _scroll_to_bottom_now(self):
        self._scroll.verticalScrollBar().setValue(self._scroll.verticalScrollBar().maximum())
        self._jump_btn.hide()

    def _ts(self):
        return datetime.now().strftime("%H:%M")

    def _status(self, txt, col):
        self._dot.setStyleSheet(f"color:{col};")
        self._stxt.setText(txt)

    def _flash_copied_status(self):
        self._status("Copied to clipboard", C_SUCCESS)
        QTimer.singleShot(1500, lambda: self._status("Ready", C_SUCCESS))

    def _show_thinking(self):
        self._insert_before_stretch(self._thinking)
        self._thinking.show()
        self._thinking.start()
        self._scroll_maybe()

    def _hide_thinking(self):
        self._thinking.stop()
        self._thinking.hide()
        if self._thinking.parent() is not None:
            self._chat_lay.removeWidget(self._thinking)
            self._thinking.setParent(None)

    # -- generating state (stop button) --------------------------------------

    def _set_generating(self, active: bool):
        try:
            self._sbtn.clicked.disconnect()
        except TypeError:
            pass
        if active:
            self._sbtn.setText("■")
            self._sbtn.setToolTip("Stop")
            self._sbtn.clicked.connect(self._cancel)
            self._inp.setEnabled(False)
        else:
            self._sbtn.setText("↑")
            self._sbtn.setToolTip("Send")
            self._sbtn.clicked.connect(self._send)
            self._inp.setEnabled(True)

    # -- send / receive ------------------------------------------------------

    def _send(self):
        text = self._inp.value()
        if not text or self.worker:
            return
        self._inp.reset()

        conv = self._active
        conv.messages.append(Message(role="user", text=text, ts=self._ts()))
        if not conv.started:
            conv.started = True
            conv.title = text
        self._touch_conversation(conv)
        self._update_window_title()

        self._append_widget("user", text, self._ts(), animate=False, msg_index=len(conv.messages) - 1)

        self._dispatch_agent_call(conv, text)

    def _dispatch_agent_call(self, conv: Conversation, text: str):
        self._set_generating(True)
        self._status("Thinking…", C_THINKING)
        self._show_thinking()

        self.worker = AgentWorker(self.agent, text)
        self.worker.done.connect(lambda r, tr: self._on_result(conv, r, tr))
        self.worker.error.connect(lambda e: self._on_error(conv, e))
        self.worker.finished.connect(self._on_worker_done)
        self.worker.start()

    def _on_result(self, conv: Conversation, text: str, trace: dict):
        self._hide_thinking()
        conv.messages.append(Message(role="bot", text=text, ts=self._ts(), trace=trace))
        self._touch_conversation(conv)
        if conv is self._active:
            self._append_widget("bot", text, self._ts(), animate=True,
                                 msg_index=len(conv.messages) - 1, trace=trace)
        self._status("Ready", C_SUCCESS)

    def _on_error(self, conv: Conversation, err: str):
        self._hide_thinking()
        text = f"⚠ Error: {err}"
        conv.messages.append(Message(role="bot", text=text, ts=self._ts()))
        self._touch_conversation(conv)
        if conv is self._active:
            self._append_widget("bot", text, self._ts(), animate=False,
                                 msg_index=len(conv.messages) - 1)
        self._status("Error", C_ERROR)

    def _on_worker_done(self):
        self.worker = None
        self._set_generating(False)
        self._inp.setFocus()

    def _cancel(self):
        if self.worker:
            self.worker.terminate()
            self.worker.wait(300)
            self.worker = None
        self._hide_thinking()
        self._append_widget("bot", "Cancelled.", self._ts(), animate=False)
        self._status("Ready", C_SUCCESS)
        self._set_generating(False)

    # -- edit / regenerate ----------------------------------------------------

    def _on_edit(self, msg_index: int):
        conv = self._active
        if self.worker or not conv or not (0 <= msg_index < len(conv.messages)):
            return
        msg = conv.messages[msg_index]
        if msg.role != "user":
            return
        self._inp.load_for_edit(msg.text)
        conv.messages = conv.messages[:msg_index]
        self._touch_conversation(conv)
        self._rerender_active()

    def _on_regenerate(self, msg_index: int):
        conv = self._active
        if self.worker or not conv or msg_index <= 0 or msg_index >= len(conv.messages):
            return
        prior = conv.messages[msg_index - 1]
        if prior.role != "user":
            return
        conv.messages = conv.messages[:msg_index]
        self._touch_conversation(conv)
        self._rerender_active()
        self._dispatch_agent_call(conv, prior.text)

    # -- debug toggle -----------------------------------------------------

    def _on_debug_toggle(self, checked: bool):
        self._debug_mode = checked
        settings = gui_store.load_settings()
        settings["debug_mode"] = checked
        gui_store.save_settings(settings)
        if self._active:
            self._rerender_active()

    # -- keyboard shortcuts -----------------------------------------------

    def keyPressEvent(self, e):
        ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if e.key() == Qt.Key.Key_Escape and self.worker:
            self._cancel()
            return
        if ctrl and e.key() == Qt.Key.Key_N:
            self._new_conversation()
            return
        if ctrl and e.key() == Qt.Key.Key_F:
            self._sidebar.focus_search()
            return
        super().keyPressEvent(e)

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            self.worker.terminate()
            self.worker.wait(500)
        if self._active:
            self._persist_conversation(self._active)
        super().closeEvent(event)


# ── Entry point ────────────────────────────────────────────────────────────
def launch_gui(agent):
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(IDENTITY); app.setStyle("Fusion")
    p = QPalette()
    for role, hex_ in [
        (QPalette.ColorRole.Window, C_BG), (QPalette.ColorRole.WindowText, C_TEXT_PRI),
        (QPalette.ColorRole.Base, C_BG_INPUT), (QPalette.ColorRole.AlternateBase, C_BG_SURFACE),
        (QPalette.ColorRole.PlaceholderText, C_TEXT_DIM),
        # NOTE: the original tail of this list was lost to a filesystem
        # truncation while the file was being marked LEGACY; reconstructed
        # minimally below. This module is off the live execution path.
        (QPalette.ColorRole.Text, C_TEXT_PRI),
        (QPalette.ColorRole.Button, C_BG_SURFACE),
        (QPalette.ColorRole.ButtonText, C_TEXT_PRI),
        (QPalette.ColorRole.Highlight, C_ACCENT),
        (QPalette.ColorRole.HighlightedText, "#ffffff"),
        (QPalette.ColorRole.ToolTipBase, C_BG_SURFACE),
        (QPalette.ColorRole.ToolTipText, C_TEXT_PRI),
    ]:
        p.setColor(role, QColor(hex_))
    app.setPalette(p)

    win = ArbiterWindow(agent)
    win.show()
    app.exec()
