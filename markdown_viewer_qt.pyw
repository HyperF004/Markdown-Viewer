import argparse
import base64
import concurrent.futures
import ctypes
import ctypes.wintypes
import hashlib
import html as html_module
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import markdown
from markdown.extensions.toc import TocExtension, slugify_unicode
from pygments import highlight as pygments_highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name
from pygments.util import ClassNotFound

import llm_providers as llm
from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QRect,
    QSize,
    QThread,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QAbstractButton,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QSizePolicy,
    QStyle,
    QStyleFactory,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)


APP_NAME = "Markdown Viewer"
APP_DIR = Path(__file__).resolve().parent


def asset_path(name):
    """Resolve bundled assets both from source and from a frozen build."""
    for base in (APP_DIR, Path(getattr(sys, "_MEIPASS", APP_DIR))):
        candidate = base / "assets" / name
        if candidate.exists():
            return candidate
    return APP_DIR / "assets" / name


ICON_PATH = asset_path("markdown-viewer.ico")
CONFIG_DIR = Path(os.environ.get("APPDATA", str(APP_DIR))) / "MarkdownViewer"
CONFIG_PATH = CONFIG_DIR / "settings.json"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
LEGACY_MODELS = {
    "deepseek-v4-flash": "deepseek-chat",
    "deepseek-v4-pro": "deepseek-reasoner",
}
LANGUAGES = ("中文（简体）", "英语", "日语", "韩语", "法语", "德语", "西班牙语", "俄语")

COLORS = {
    "app": "#F6F8FA",
    "sidebar": "#F0F2F5",
    "panel": "#FFFFFF",
    "border": "#E2E8F0",
    "brand": "#2563EB",
    "hover": "#0EA5E9",
    "text": "#111827",
    "muted": "#64748B",
    "success": "#16A34A",
}


PYGMENTS_STYLE = {"light": "friendly", "dark": "monokai"}
CODE_BG = {"light": "#F4F4F6", "dark": "#232325"}

FENCE_RE = re.compile(r"<pre><code(?: class=\"language-([^\"]+)\")?>(.*?)</code></pre>", re.S)


def _escape_spaces(line):
    """HTML collapses runs of spaces; code blocks must keep them."""
    out, in_tag = [], False
    for char in line:
        if char == "<":
            in_tag = True
        elif char == ">":
            in_tag = False
        if char == " " and not in_tag:
            out.append("&nbsp;")
        else:
            out.append(char)
    return "".join(out)


def _code_block(match, dark):
    """Render a fenced block as a table: Qt paints block backgrounds per line,
    so only a table cell gives one continuous background."""
    language = (match.group(1) or "").lower()
    source = html_module.unescape(match.group(2))
    style = PYGMENTS_STYLE["dark" if dark else "light"]
    try:
        lexer = get_lexer_by_name(language, stripall=False) if language else TextLexer()
    except ClassNotFound:
        lexer = TextLexer()
    try:
        marked = pygments_highlight(
            source, lexer, HtmlFormatter(nowrap=True, noclasses=True, style=style)
        )
    except Exception:  # noqa: BLE001 - never break rendering over a lexer hiccup
        marked = html_module.escape(source)
    lines = [_escape_spaces(line) for line in marked.rstrip("\n").split("\n")]
    body = "<br>".join(lines)
    return (
        f'<table width="100%" cellspacing="0" cellpadding="10" bgcolor="{CODE_BG["dark" if dark else "light"]}">'
        f'<tr><td><span style="font-family: Consolas, \'Cascadia Mono\', monospace; '
        f'font-size: 9pt;">{body}</span></td></tr></table>'
    )


def render_markdown(value, dark=False):
    """Convert Markdown to HTML with TOC ids and highlighted code blocks."""
    converter = markdown.Markdown(
        extensions=[
            "fenced_code",
            "tables",
            "sane_lists",
            TocExtension(slugify=slugify_unicode, toc_depth="1-4", anchorlink=False),
        ]
    )
    html = converter.convert(value)
    html = FENCE_RE.sub(lambda match: _code_block(match, dark), html)
    return html, list(getattr(converter, "toc_tokens", []))


def markdown_html(value, dark=False):
    return render_markdown(value, dark)[0]


class DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def protect_secret(value):
    if not value:
        return ""
    raw = value.encode("utf-8")
    if sys.platform != "win32":
        return base64.b64encode(raw).decode("ascii")
    input_buffer = ctypes.create_string_buffer(raw)
    input_blob = DataBlob(len(raw), ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output_blob = DataBlob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(input_blob), None, None, None, None, 0, ctypes.byref(output_blob)):
        return ""
    try:
        return base64.b64encode(ctypes.string_at(output_blob.pbData, output_blob.cbData)).decode("ascii")
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.pbData)


def unprotect_secret(value):
    if not value:
        return ""
    try:
        raw = base64.b64decode(value)
    except Exception:
        text = value.strip()
        return text if text.isprintable() else ""
    if sys.platform != "win32":
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    input_buffer = ctypes.create_string_buffer(raw)
    input_blob = DataBlob(len(raw), ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output_blob = DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(input_blob), None, None, None, None, 0, ctypes.byref(output_blob)):
        # Hand-edited or legacy plain-text keys still work.
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return ""
        return text if text.isprintable() else ""
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData).decode("utf-8")
    except UnicodeDecodeError:
        return ""
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.pbData)


def text_chunks(value, limit=3600):
    parts = [part.strip() for part in value.split("\n\n") if part.strip()]
    chunks, current = [], ""
    for part in parts or [value]:
        candidate = f"{current}\n\n{part}".strip()
        if current and len(candidate) > limit:
            chunks.append(current)
            current = part
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


class LineNumberArea(QWidget):
    """Thin gutter painted by the editor it belongs to."""

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def sizeHint(self):
        return QSize(self.editor.gutter_width(), 0)

    def paintEvent(self, event):
        self.editor.paint_gutter(event)


class SourceEditor(QPlainTextEdit):
    """Read-only Markdown source view with a line-number gutter."""

    PADDING = 14

    def __init__(self, parent=None):
        super().__init__(parent)
        self.gutter_color = QColor("#6E6E73")
        self.gutter = LineNumberArea(self)
        self.setViewportMargins(self.gutter_width(), self.PADDING, self.PADDING, self.PADDING)
        self.blockCountChanged.connect(self.refresh_gutter)
        self.updateRequest.connect(self.sync_gutter)
        self.refresh_gutter()

    def gutter_width(self):
        digits = max(2, len(str(max(1, self.blockCount()))))
        return self.PADDING + self.fontMetrics().horizontalAdvance("9") * digits + 16

    def set_gutter_color(self, color):
        self.gutter_color = QColor(color)
        self.gutter.update()

    def refresh_gutter(self, *_args):
        self.setViewportMargins(self.gutter_width(), self.PADDING, self.PADDING, self.PADDING)
        self.sync_gutter()

    def sync_gutter(self, rect=None, dy=0):
        if rect is not None and dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update()
        if rect is not None and rect.contains(self.viewport().rect()):
            self.refresh_gutter()

    def set_gutter_geometry(self):
        viewport = self.viewport().geometry()
        self.gutter.setGeometry(QRect(self.contentsRect().left(), viewport.top(), self.gutter_width(), viewport.height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.set_gutter_geometry()

    def paint_gutter(self, event):
        painter = QPainter(self.gutter)
        painter.setPen(self.gutter_color)
        painter.setFont(self.font())
        block = self.firstVisibleBlock()
        number = block.blockNumber()
        offset = self.contentOffset()
        top = self.blockBoundingGeometry(block).translated(offset).top()
        bottom = top + self.blockBoundingRect(block).height()
        width = self.gutter.width() - 16
        height = self.fontMetrics().height()
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.drawText(0, int(top), width, height, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(number + 1))
            block = block.next()
            top = bottom
            bottom = top + self.blockBoundingRect(block).height()
            number += 1


class MacSwitch(QAbstractButton):
    """A compact macOS-style switch with a green/grey animated track."""

    def __init__(self, checked=True, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(44, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("跟随滚动")
        self._offset = 1.0 if checked else 0.0
        self._dark_mode = False
        self._animation = QPropertyAnimation(self, b"offset", self)
        self._animation.setDuration(180)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self.animate)

    def get_offset(self):
        return self._offset

    def set_offset(self, value):
        self._offset = float(value)
        self.update()

    offset = Property(float, get_offset, set_offset)

    def animate(self, checked):
        self._animation.stop()
        self._animation.setStartValue(self._offset)
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    def set_dark_mode(self, enabled):
        self._dark_mode = enabled
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = self.rect().adjusted(1, 2, -1, -2)
        off = QColor("#3A3A3C" if self._dark_mode else "#D1D1D6")
        on = QColor("#34C759")
        color = QColor(
            round(off.red() + (on.red() - off.red()) * self._offset),
            round(off.green() + (on.green() - off.green()) * self._offset),
            round(off.blue() + (on.blue() - off.blue()) * self._offset),
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        knob_size = track.height() - 4
        left = track.left() + 2
        right = track.right() - knob_size - 1
        knob_x = left + (right - left) * self._offset
        # A restrained shadow separates the white thumb from the off-state track.
        painter.setBrush(QColor(0, 0, 0, 22))
        painter.drawEllipse(int(knob_x), track.top() + 3, knob_size, knob_size)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(int(knob_x), track.top() + 2, knob_size, knob_size)
        painter.end()


class TranslationCache:
    """Small on-disk cache so re-translating the same text costs nothing."""

    LIMIT = 2000

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.data = {}
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.data, dict):
                self.data = {}
        except (OSError, ValueError):
            self.data = {}

    @staticmethod
    def key(language, model, quality, text):
        raw = "\x00".join((language, model, quality, text)).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def get(self, key):
        with self.lock:
            return self.data.get(key)

    def put(self, key, value):
        with self.lock:
            self.data[key] = value
            if len(self.data) > self.LIMIT:
                for stale in list(self.data)[: len(self.data) - self.LIMIT]:
                    self.data.pop(stale, None)

    def save(self):
        with self.lock:
            snapshot = dict(self.data)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
            os.replace(temp, self.path)
        except OSError:
            pass


class TranslationWorker(QThread):
    progress = Signal(int, int)
    completed = Signal(str)
    failed = Signal(str)
    cancelled = Signal()

    MAX_WORKERS = 3
    RETRIES = 3

    def __init__(self, chunks, language, config, quality, cache=None):
        super().__init__()
        self.chunks = chunks
        self.language = language
        self.config = dict(config)
        self.quality = quality
        self.cache = cache
        self.stop_requested = False

    def cancel(self):
        self.stop_requested = True

    def run(self):
        results = [""] * len(self.chunks)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=self.MAX_WORKERS) as pool:
                futures = {
                    pool.submit(self.translate_chunk, chunk): index
                    for index, chunk in enumerate(self.chunks)
                }
                done = 0
                for future in concurrent.futures.as_completed(futures):
                    if self.stop_requested:
                        for pending in futures:
                            pending.cancel()
                        self.cancelled.emit()
                        return
                    results[futures[future]] = future.result()
                    done += 1
                    self.progress.emit(done, len(self.chunks))
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            if self.stop_requested:
                self.cancelled.emit()
            else:
                self.failed.emit(str(exc))
            return
        if self.stop_requested:
            self.cancelled.emit()
            return
        if self.cache is not None:
            self.cache.save()
        self.completed.emit("\n\n".join(part for part in results if part))

    def translate_chunk(self, value):
        key = None
        if self.cache is not None:
            key = TranslationCache.key(
                self.language, self.config.get("model", ""), self.quality, value
            )
            cached = self.cache.get(key)
            if cached:
                return cached
        result = self.request_with_retry(value)
        if self.cache is not None and key:
            self.cache.put(key, result)
        return result

    def request_with_retry(self, value):
        delay = 1.0
        last_error = None
        for attempt in range(self.RETRIES):
            if self.stop_requested:
                raise RuntimeError("已取消")
            try:
                return self.request(value)
            except llm.ApiError as exc:
                if exc.status not in (0, 429, 500, 502, 503, 504):
                    raise RuntimeError(str(exc)) from exc
                last_error = str(exc)
            if attempt < self.RETRIES - 1:
                time.sleep(delay)
                delay *= 2
        raise RuntimeError(f"翻译请求失败：{last_error}")

    def request(self, value):
        fast = self.quality == "快速翻译"
        system = (
            "You are a fast translation engine. Translate directly and accurately. "
            "Preserve Markdown structure. Return only the translation."
            if fast
            else "You are a professional translator. Preserve Markdown structure, terminology, tone, and formatting. Return only the translation."
        )
        return llm.chat(
            self.config.get("provider", llm.DEFAULT_PROVIDER),
            self.config.get("api_key", ""),
            self.config.get("model", ""),
            [
                {"role": "system", "content": system},
                {"role": "user", "content": f"Translate the following Markdown into {self.language}:\n\n{value}"},
            ],
            temperature=0.1 if fast else 0.3,
            thinking=not fast,
            base_url=self.config.get("base_url", ""),
            proxy_mode=self.config.get("proxy_mode", "system"),
            proxy_url=self.config.get("proxy_url", ""),
            timeout=50,
        )


class PingWorker(QThread):
    done = Signal(bool, str)

    def __init__(self, config):
        super().__init__()
        self.config = config

    def run(self):
        try:
            text = llm.ping(
                self.config["provider"],
                self.config.get("api_key", ""),
                self.config.get("model", ""),
                base_url=self.config.get("base_url", ""),
                proxy_mode=self.config.get("proxy_mode", "system"),
                proxy_url=self.config.get("proxy_url", ""),
            )
            self.done.emit(True, text.strip()[:40] or "连接正常")
        except Exception as exc:  # noqa: BLE001 - shown verbatim to the user
            self.done.emit(False, str(exc)[:160])


class SettingsDialog(QDialog):
    def __init__(self, parent, values):
        super().__init__(parent)
        self.setWindowTitle("模型与 API 配置")
        self.setModal(True)
        self.setMinimumWidth(560)
        self.saved = {key: dict(entry) for key, entry in (values.get("providers") or {}).items()}
        self.provider_key = values.get("provider", llm.DEFAULT_PROVIDER)
        self.proxy = dict(values.get("proxy") or {})
        self.ping_worker = None
        self.loading = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(9)
        title = QLabel("模型与 API 配置")
        title.setObjectName("dialogTitle")
        layout.addWidget(title)
        subtitle = QLabel("每个服务商各自保存 Key / Base URL / 模型，切换后互不影响。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        layout.addWidget(QLabel("服务商"))
        self.provider_box = QComboBox()
        for provider in llm.PROVIDERS:
            self.provider_box.addItem(provider.label, provider.key)
        self.provider_box.setCurrentIndex(max(0, self.provider_box.findData(self.provider_key)))
        layout.addWidget(self.provider_box)

        layout.addWidget(QLabel("Base URL"))
        self.base = QLineEdit()
        layout.addWidget(self.base)

        self.key_label = QLabel("API Key")
        layout.addWidget(self.key_label)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(self.key)

        layout.addWidget(QLabel("模型（可直接输入）"))
        self.model = QComboBox()
        self.model.setEditable(True)
        layout.addWidget(self.model)

        self.note = QLabel("")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

        test_row = QHBoxLayout()
        self.test_button = QPushButton("测试连接")
        self.test_button.clicked.connect(self.run_ping)
        test_row.addWidget(self.test_button)
        self.test_status = QLabel("")
        self.test_status.setObjectName("muted")
        self.test_status.setWordWrap(True)
        test_row.addWidget(self.test_status, 1)
        layout.addLayout(test_row)

        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(divider)

        layout.addWidget(QLabel("网络代理"))
        self.proxy_box = QComboBox()
        self.proxy_box.addItem("跟随系统代理", "system")
        self.proxy_box.addItem("直连（不使用代理）", "direct")
        self.proxy_box.addItem("自定义代理", "custom")
        self.proxy_box.setCurrentIndex(max(0, self.proxy_box.findData(self.proxy.get("mode", "system"))))
        layout.addWidget(self.proxy_box)
        self.proxy_url = QLineEdit(self.proxy.get("url") or "http://127.0.0.1:7890")
        layout.addWidget(self.proxy_url)
        self.proxy_box.currentIndexChanged.connect(self.sync_proxy_state)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("关闭")
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存")
        save.setObjectName("primary")
        save.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

        self.provider_box.currentIndexChanged.connect(self.switch_provider)
        self.load_provider(self.provider_key)
        self.sync_proxy_state()

    def load_provider(self, key):
        self.loading = True
        provider = llm.provider_of(key)
        entry = self.saved.setdefault(key, {})
        self.base.setText(entry.get("base_url") or provider.default_base)
        self.key.setText(entry.get("api_key", ""))
        self.key.setEnabled(provider.needs_key)
        self.key.setPlaceholderText("粘贴 API Key" if provider.needs_key else "该服务商无需 Key")
        self.model.clear()
        self.model.addItems([name for name in provider.models if name])
        self.model.setCurrentText(entry.get("model") or (provider.models[0] if provider.models else ""))
        note = provider.note
        if provider.supports_thinking:
            note = f"{note} · 精翻档会开启 thinking" if note else "精翻档会开启 thinking"
        self.note.setText(note)
        self.test_status.setText("")
        self.loading = False

    def store_provider(self, key):
        self.saved.setdefault(key, {}).update(
            {
                "base_url": self.base.text().strip(),
                "api_key": self.key.text().strip(),
                "model": self.model.currentText().strip(),
            }
        )

    def switch_provider(self, _index):
        if self.loading:
            return
        self.store_provider(self.provider_key)
        self.provider_key = self.provider_box.currentData()
        self.load_provider(self.provider_key)

    def sync_proxy_state(self, _index=0):
        self.proxy_url.setEnabled(self.proxy_box.currentData() == "custom")

    def run_ping(self):
        self.store_provider(self.provider_key)
        entry = self.saved[self.provider_key]
        provider = llm.provider_of(self.provider_key)
        if provider.needs_key and not entry.get("api_key"):
            self.test_status.setText("请先填写 API Key")
            return
        if self.ping_worker and self.ping_worker.isRunning():
            return
        self.test_button.setEnabled(False)
        self.test_status.setText("测试中…")
        self.ping_worker = PingWorker(
            {
                "provider": self.provider_key,
                "api_key": entry.get("api_key", ""),
                "model": entry.get("model", ""),
                "base_url": entry.get("base_url", ""),
                "proxy_mode": self.proxy_box.currentData(),
                "proxy_url": self.proxy_url.text().strip(),
            }
        )
        self.ping_worker.done.connect(self.on_ping_done)
        self.ping_worker.start()

    def on_ping_done(self, ok, message):
        self.test_button.setEnabled(True)
        self.test_status.setText(f"连接正常：{message}" if ok else f"失败：{message}")

    def values(self):
        self.store_provider(self.provider_key)
        return {
            "provider": self.provider_key,
            "providers": self.saved,
            "proxy": {
                "mode": self.proxy_box.currentData(),
                "url": self.proxy_url.text().strip(),
            },
        }


class MarkdownViewerQt(QMainWindow):
    def __init__(self, initial_path=None):
        super().__init__()
        self.current_path = None
        self.current_markdown = None
        self.translation_html = ""
        self.translate_language = LANGUAGES[0]
        self.translation_worker = None
        self.syncing = False
        self.settings = self.load_settings()
        self.source_width = int(self.settings.get("source_width") or 0)
        self.sidebar_width = int(self.settings.get("sidebar_width") or 0) or 380
        self.toc_width = 200
        self.source_visible = bool(self.settings.get("source_visible", False))
        self.sidebar_visible = bool(self.settings.get("sidebar_visible", False))
        self.toc_visible = bool(self.settings.get("toc_visible", False))
        self.panes_applied = False
        self.dark_mode = self.settings.get("theme", "light") == "dark"
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1040, 660)
        self.resize(1320, 820)
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.build_ui()
        self.build_menu()
        self.apply_styles()
        self.set_markdown("")
        self.apply_pane_visibility()
        self.refresh_model_hint()
        if initial_path:
            self.open_path(initial_path)

    def build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(20, 20, 20, 18)
        outer.setSpacing(0)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(5)
        outer.addWidget(self.splitter, 1)

        self.content_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.content_splitter.setChildrenCollapsible(False)
        self.content_splitter.setHandleWidth(4)
        content = QWidget()
        content.setMinimumWidth(320)
        content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(14, 14, 14, 0)
        content_layout.addWidget(self.build_search_bar())
        content_layout.addWidget(self.content_splitter, 1)
        self.status = QLabel("就绪")
        self.status.setObjectName("status")
        content_layout.addWidget(self.status)

        self.toc = QTreeWidget()
        self.toc.setObjectName("tocPane")
        self.toc.setHeaderHidden(True)
        self.toc.setMinimumWidth(180)
        self.toc.setUniformRowHeights(True)
        self.toc.itemClicked.connect(self.jump_to_heading)
        self.source = SourceEditor()
        self.source.setObjectName("sourceEditor")
        self.source.setMinimumWidth(0)
        self.source.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.source.setReadOnly(True)
        self.source.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.source.setFont(QFont("Cascadia Mono", 10))
        self.preview = QTextBrowser()
        self.preview.setObjectName("previewPane")
        self.preview.setMinimumWidth(0)
        self.preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.preview.setOpenExternalLinks(False)
        self.preview.anchorClicked.connect(self.handle_link)
        self.preview.setFont(QFont("Microsoft YaHei UI", 10))
        self.content_splitter.addWidget(self.toc)
        self.content_splitter.addWidget(self.source)
        self.content_splitter.addWidget(self.preview)
        self.content_splitter.setStretchFactor(0, 0)
        self.content_splitter.setStretchFactor(1, 1)
        self.content_splitter.setStretchFactor(2, 2)
        self.content_splitter.setSizes([0, 0, 900])

        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setMinimumWidth(240)
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(14, 12, 14, 12)
        side.setSpacing(8)
        header = QHBoxLayout()
        side_title = QLabel("译文")
        side_title.setObjectName("sidebarTitle")
        header.addWidget(side_title)
        self.translation_state = QLabel("未翻译")
        self.translation_state.setObjectName("muted")
        header.addWidget(self.translation_state)
        header.addStretch()
        follow_label = QLabel("跟随")
        follow_label.setObjectName("followLabel")
        header.addWidget(follow_label)
        self.follow = MacSwitch(True)
        header.addWidget(self.follow)
        side.addLayout(header)

        self.scope_group = QButtonGroup(self)
        scope = QHBoxLayout()
        self.selection_button = self.mode_button("选中", True)
        self.document_button = self.mode_button("全文")
        self.scope_group.addButton(self.selection_button)
        self.scope_group.addButton(self.document_button)
        scope.addWidget(self.selection_button)
        scope.addWidget(self.document_button)
        scope.addStretch()
        side.addLayout(scope)

        self.quality_group = QButtonGroup(self)
        quality = QHBoxLayout()
        self.fast_button = self.mode_button("快速", True)
        self.pro_button = self.mode_button("精翻")
        self.quality_group.addButton(self.fast_button)
        self.quality_group.addButton(self.pro_button)
        quality.addWidget(self.fast_button)
        quality.addWidget(self.pro_button)
        quality.addStretch()
        side.addLayout(quality)

        language_row = QHBoxLayout()
        language_label = QLabel("译为")
        language_label.setObjectName("muted")
        language_row.addWidget(language_label)
        self.language_box = QComboBox()
        self.language_box.addItems(LANGUAGES)
        self.language_box.setCurrentText(self.settings.get("target_language", LANGUAGES[0]))
        self.language_box.currentTextChanged.connect(self.remember_language)
        language_row.addWidget(self.language_box, 1)
        side.addLayout(language_row)

        self.model_hint = QPushButton("")
        self.model_hint.setObjectName("modelHint")
        self.model_hint.setCursor(Qt.CursorShape.PointingHandCursor)
        self.model_hint.setToolTip("点击修改模型与 API 配置")
        self.model_hint.clicked.connect(self.open_settings)
        side.addWidget(self.model_hint)

        self.translate_button = QPushButton("翻译")
        self.translate_button.setObjectName("translate")
        self.translate_button.clicked.connect(self.translate_current)
        side.addWidget(self.translate_button)
        line = QFrame()
        line.setObjectName("divider")
        line.setFrameShape(QFrame.Shape.HLine)
        side.addWidget(line)
        self.progress_label = QLabel("")
        self.progress_label.setObjectName("muted")
        self.progress_label.hide()
        self.progress = QProgressBar()
        self.progress.hide()
        side.addWidget(self.progress_label)
        side.addWidget(self.progress)
        self.translation = QTextBrowser()
        self.translation.setObjectName("translationPane")
        self.translation.setFont(QFont("Microsoft YaHei UI", 10))
        side.addWidget(self.translation, 1)
        self.splitter.addWidget(content)
        self.splitter.addWidget(self.sidebar)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([900, 380])

        self.source.verticalScrollBar().valueChanged.connect(lambda value: self.sync_scroll(self.source, self.translation, value))
        self.preview.verticalScrollBar().valueChanged.connect(lambda value: self.sync_scroll(self.preview, self.translation, value))
        self.translation.verticalScrollBar().valueChanged.connect(lambda value: self.sync_scroll(self.translation, self.active_content(), value))

    def build_search_bar(self):
        self.search_bar = QFrame()
        self.search_bar.setObjectName("searchBar")
        row = QHBoxLayout(self.search_bar)
        row.setContentsMargins(10, 5, 8, 5)
        row.setSpacing(6)
        self.search_input = QLineEdit()
        self.search_input.setObjectName("searchInput")
        self.search_input.setPlaceholderText("搜索文档内容")
        self.search_input.returnPressed.connect(self.find_next)
        self.search_input.installEventFilter(self)
        row.addWidget(self.search_input, 1)
        self.search_count = QLabel("")
        self.search_count.setObjectName("muted")
        row.addWidget(self.search_count)
        for text, slot in (("上一个", self.find_previous), ("下一个", self.find_next), ("关闭", self.close_search)):
            button = QToolButton()
            button.setText(text)
            button.setObjectName("searchButton")
            button.clicked.connect(slot)
            row.addWidget(button)
        self.search_bar.hide()
        return self.search_bar

    def eventFilter(self, obj, event):
        if obj is getattr(self, "search_input", None) and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.close_search()
                return True
        return super().eventFilter(obj, event)

    def open_search(self):
        self.search_bar.show()
        self.search_input.setFocus()
        self.search_input.selectAll()
        if self.search_input.text():
            self.run_search()

    def close_search(self):
        self.search_bar.hide()
        self.preview.setExtraSelections([])
        self.preview.setFocus()

    def find_next(self):
        self.run_search(backwards=False)

    def find_previous(self):
        self.run_search(backwards=True)

    def run_search(self, backwards=False):
        needle = self.search_input.text()
        if not needle:
            self.preview.setExtraSelections([])
            self.search_count.setText("")
            return
        flags = QTextDocument.FindFlag.FindBackward if backwards else QTextDocument.FindFlag(0)
        if not self.preview.find(needle, flags):
            cursor = self.preview.textCursor()
            cursor.movePosition(
                QTextCursor.MoveOperation.End if backwards else QTextCursor.MoveOperation.Start
            )
            self.preview.setTextCursor(cursor)
            if not self.preview.find(needle, flags):
                self.search_count.setText("无匹配")
                return
        total = self.highlight_matches(needle)
        self.search_count.setText(f"共 {total} 处" if total else "无匹配")

    def highlight_matches(self, needle):
        selections = []
        cursor = QTextCursor(self.preview.document())
        background = QColor("#7A5C00" if self.dark_mode else "#FFE08A")
        foreground = QColor("#FFF3C4" if self.dark_mode else "#1D1D1F")
        while True:
            cursor = self.preview.document().find(needle, cursor)
            if cursor.isNull():
                break
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            fmt = QTextCharFormat()
            fmt.setBackground(background)
            fmt.setForeground(foreground)
            selection.format = fmt
            selections.append(selection)
            if len(selections) >= 2000:
                break
        self.preview.setExtraSelections(selections)
        return len(selections)

    def mode_button(self, text, checked=False):
        button = QPushButton(text)
        button.setCheckable(True)
        button.setChecked(checked)
        button.setObjectName("mode")
        button.setMinimumHeight(28)
        button.setMinimumWidth(64)
        return button

    def build_menu(self):
        file_menu = self.menuBar().addMenu("文件")
        open_action = QAction("打开文件...", self, shortcut="Ctrl+O", triggered=self.choose_file)
        reload_action = QAction("重新载入", self, shortcut="Ctrl+R", triggered=self.reload_file)
        file_menu.addActions([open_action, reload_action])
        file_menu.addSeparator()
        file_menu.addAction(QAction("退出", self, shortcut="Alt+F4", triggered=self.close))
        edit_menu = self.menuBar().addMenu("编辑")
        edit_menu.addAction(QAction("查找", self, shortcut="Ctrl+F", triggered=self.open_search))
        view_menu = self.menuBar().addMenu("视图")
        self.toc_action = QAction("显示目录", self, triggered=self.toggle_toc)
        self.source_action = QAction("隐藏源码栏", self, triggered=self.toggle_source)
        self.sidebar_action = QAction("隐藏翻译栏", self, triggered=self.toggle_sidebar)
        view_menu.addActions([self.toc_action, self.source_action, self.sidebar_action])
        view_menu.addSeparator()
        self.theme_action = QAction("深色模式", self, checkable=True)
        self.theme_action.setChecked(self.dark_mode)
        self.theme_action.toggled.connect(self.set_dark_mode)
        view_menu.addAction(self.theme_action)
        settings_menu = self.menuBar().addMenu("设置")
        settings_menu.addAction(QAction("模型与 API 配置...", self, triggered=self.open_settings))
        tools = self.menuBar().addMenu("工具")
        tools.addAction(QAction("开始翻译", self, shortcut="Ctrl+T", triggered=self.translate_current))
        tools.addAction(QAction("复制译文", self, triggered=lambda: QApplication.clipboard().setText(self.translation.toPlainText())))

    def apply_styles(self):
        if self.dark_mode:
            colors = {
                "app": "#1C1C1E", "menu": "#2C2C2E", "panel": "#2C2C2E", "sidebar": "#242426",
                "border": "#3A3A3C", "text": "#F5F5F7", "muted": "#AEAEB2", "menu_hover": "#3A3A3C",
                "field_hover": "#3A3A3C", "mode": "#3A3A3C", "mode_hover": "#48484A", "mode_checked": "#344B67",
                "brand": "#0A84FF", "brand_hover": "#409CFF", "brand_pressed": "#006EDB", "progress": "#1D3D62",
                "success": "#30D158", "scroll": "rgba(235,235,245,0.30)", "scroll_hover": "rgba(235,235,245,0.52)",
                "code_bg": "#232325",
            }
        else:
            colors = {
                "app": "#F5F5F7", "menu": "rgba(255,255,255,0.82)", "panel": "#FFFFFF", "sidebar": "#ECECF1",
                "border": "#D2D2D7", "text": "#1D1D1F", "muted": "#6E6E73", "menu_hover": "#E8E8ED",
                "field_hover": "#FFFFFF", "mode": "#E2E2E7", "mode_hover": "#D7D7DD", "mode_checked": "#FFFFFF",
                "brand": "#007AFF", "brand_hover": "#0A84FF", "brand_pressed": "#006EDB", "progress": "#DDEBFF",
                "success": "#34C759", "scroll": "rgba(60,60,67,0.28)", "scroll_hover": "rgba(60,60,67,0.46)",
                "code_bg": "#F4F4F6",
            }
        self.follow.set_dark_mode(self.dark_mode)
        markdown_style = f"""
            body {{ color: {colors['text']}; background: transparent; font-family: 'Microsoft YaHei UI', 'Segoe UI'; line-height: 1.65; }}
            a {{ color: {colors['brand']}; }}
            p, li, td, th {{ color: {colors['text']}; }}
            code {{ color: {colors['text']}; background: {colors['mode']}; border-radius: 4px; padding: 2px 4px; font-family: 'Cascadia Mono', Consolas, monospace; }}
            pre {{ color: {colors['text']}; background: {colors['code_bg']}; border: 1px solid {colors['border']}; border-radius: 8px; padding: 10px; margin-top: 8px; margin-bottom: 8px; line-height: 1.0; }}
            pre code {{ color: {colors['text']}; background: transparent; padding: 0; }}
            blockquote {{ color: {colors['muted']}; border-left: 3px solid {colors['brand']}; margin-left: 0; padding-left: 10px; }}
            table {{ border-collapse: collapse; }}
            th, td {{ border: 1px solid {colors['border']}; padding: 6px; }}
            th {{ background: {colors['mode']}; }}
            h1, h2, h3, h4, h5, h6 {{ color: {colors['text']}; }}
            hr {{ border: 1px solid {colors['border']}; }}
        """
        for browser in (self.preview, self.translation):
            browser.document().setDefaultStyleSheet(markdown_style)
        self.setStyleSheet(f"""
            QMainWindow, #root {{ background: {colors['app']}; color: {colors['text']}; font-family: 'Segoe UI Variable', 'Microsoft YaHei UI', 'Segoe UI'; font-size: 10pt; }}
            QMenuBar {{ background: {colors['menu']}; color: {colors['text']}; border: none; border-bottom: 1px solid {colors['border']}; padding: 3px 8px; }}
            QMenuBar::item {{ color: {colors['text']}; padding: 6px 10px; border-radius: 5px; }}
            QMenuBar::item:selected {{ background: {colors['menu_hover']}; }}
            QMenu {{ background: {colors['menu']}; color: {colors['text']}; border: 1px solid {colors['border']}; padding: 5px; }}
            QMenu::item {{ color: {colors['text']}; padding: 7px 26px 7px 12px; border-radius: 5px; }}
            QMenu::item:selected {{ background: {colors['mode_checked']}; color: {colors['brand_hover']}; }}
            #previewPane, #translationPane {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; border-radius: 22px; padding: 14px; selection-background-color: #275D9B; }}
            #sourceEditor {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; border-radius: 22px; selection-background-color: #275D9B; }}
            #sidebar {{ background: {colors['sidebar']}; border: 1px solid {colors['border']}; border-radius: 28px; }}
            QSplitter::handle {{ background: transparent; width: 5px; }}
            QSplitter::handle:hover {{ background: {colors['brand_hover']}; }}
            QSplitter::handle:pressed {{ background: {colors['brand']}; }}
            QPushButton {{ border: 1px solid {colors['border']}; background: {colors['panel']}; color: {colors['text']}; padding: 5px 11px; border-radius: 9px; }}
            QPushButton:hover {{ background: {colors['field_hover']}; border-color: {colors['muted']}; }}
            QPushButton:pressed {{ background: {colors['mode']}; }}
            QPushButton#mode {{ background: {colors['mode']}; border: none; border-radius: 9px; color: {colors['text']}; font-weight: 600; }}
            QPushButton#mode:hover {{ background: {colors['mode_hover']}; }}
            QPushButton#mode:checked {{ background: {colors['mode_checked']}; color: {colors['brand_hover']}; border: 1px solid {colors['border']}; }}
            QPushButton#translate {{ min-height: 42px; background: {colors['brand']}; color: white; border: none; border-radius: 12px; font-weight: 700; }}
            QPushButton#translate:hover {{ background: {colors['brand_hover']}; }}
            QPushButton#translate:pressed {{ background: {colors['brand_pressed']}; }}
            #sidebarTitle {{ font-size: 12pt; font-weight: 700; color: {colors['text']}; }}
            #followLabel, #muted, #status {{ color: {colors['muted']}; }}
            #status {{ padding: 8px 3px 1px; font-size: 9pt; }}
            QProgressBar {{ border: none; background: {colors['progress']}; border-radius: 3px; height: 6px; }}
            QProgressBar::chunk {{ background: {colors['success']}; border-radius: 3px; }}
            #divider {{ border: none; background: {colors['border']}; min-height: 1px; max-height: 1px; }}
            QScrollBar:vertical {{ background: transparent; width: 10px; margin: 6px 2px; }}
            QScrollBar::handle:vertical {{ background: {colors['scroll']}; min-height: 36px; border-radius: 4px; }}
            QScrollBar::handle:vertical:hover {{ background: {colors['scroll_hover']}; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
            QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px 6px; }}
            QScrollBar::handle:horizontal {{ background: {colors['scroll']}; min-width: 36px; border-radius: 4px; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; }}
            #dialogTitle {{ font-size: 16pt; font-weight: 700; color: {colors['text']}; }}
            QLabel {{ color: {colors['text']}; }}
            QCheckBox, QRadioButton, QGroupBox {{ color: {colors['text']}; }}
            QComboBox QAbstractItemView {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; selection-background-color: {colors['brand']}; selection-color: #FFFFFF; }}
            QDialog {{ background: {colors['app']}; color: {colors['text']}; }}
            QLineEdit, QComboBox {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; padding: 8px; border-radius: 7px; }}
            QLineEdit:focus, QComboBox:focus {{ border: 2px solid {colors['brand']}; }}
            QPushButton#primary {{ background: {colors['brand']}; color: white; border: none; border-radius: 7px; padding: 8px 17px; }}
            QToolTip {{ background: {colors['menu']}; color: {colors['text']}; border: 1px solid {colors['border']}; padding: 4px; }}
            #tocPane {{ background: transparent; border: none; color: {colors['text']}; outline: none; padding: 2px; }}
            #tocPane::item {{ color: {colors['text']}; padding: 3px 2px; border-radius: 6px; }}
            #tocPane::item:hover {{ background: {colors['mode']}; }}
            #tocPane::item:selected {{ background: {colors['brand']}; color: white; }}
            #searchBar {{ background: transparent; }}
            #searchInput {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; border-radius: 9px; padding: 5px 9px; }}
            #searchInput:focus {{ border: 1px solid {colors['brand']}; }}
            #searchButton {{ border: 1px solid {colors['border']}; background: {colors['panel']}; color: {colors['text']}; border-radius: 8px; padding: 4px 9px; }}
            #searchButton:hover {{ background: {colors['field_hover']}; }}
            #modelHint {{ border: none; background: transparent; color: {colors['muted']}; text-align: left; padding: 2px 1px; font-size: 9pt; }}
            #modelHint:hover {{ color: {colors['brand_hover']}; }}
        """)
        self.source.set_gutter_color(colors["muted"])
        self.apply_window_chrome()
        # Re-render so already-loaded content picks up the new palette.
        if getattr(self, "current_markdown", None) is not None:
            self.render_preview()
        if getattr(self, "translation_html", ""):
            self.translation.setHtml(self.translation_html)

    def apply_window_chrome(self):
        """Keep the native Windows title bar aligned with the selected theme."""
        if sys.platform != "win32":
            return
        value = ctypes.c_int(1 if self.dark_mode else 0)
        hwnd = int(self.winId())
        for attribute in (20, 19):  # 20 is Windows 11; 19 supports early Windows 10 builds.
            try:
                result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
                )
                if result == 0:
                    break
            except (AttributeError, OSError):
                break

    def showEvent(self, event):
        super().showEvent(event)
        self.apply_window_chrome()
        if not self.panes_applied:
            self.panes_applied = True
            self.apply_pane_visibility()

    def set_dark_mode(self, enabled):
        self.dark_mode = enabled
        self.settings["theme"] = "dark" if enabled else "light"
        self.save_settings()
        self.apply_styles()

    def active_content(self):
        return self.source if self.source.isVisible() else self.preview

    def sync_scroll(self, source, target, value):
        if self.syncing or not self.follow.isChecked() or not target:
            return
        source_bar = source.verticalScrollBar()
        target_bar = target.verticalScrollBar()
        if source_bar.maximum() <= 0 or target_bar.maximum() <= 0:
            return
        self.syncing = True
        target_bar.setValue(round(value / source_bar.maximum() * target_bar.maximum()))
        self.syncing = False

    def choose_file(self):
        filename, _ = QFileDialog.getOpenFileName(self, "打开 Markdown 文件", "", "Markdown (*.md *.markdown *.mdown *.mkd);;Text (*.txt);;All files (*.*)")
        if filename:
            self.open_path(filename)

    def open_path(self, filename):
        try:
            path = Path(filename)
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            QMessageBox.critical(self, APP_NAME, f"无法打开文件：\n{exc}")
            return
        self.current_path = path
        self.set_markdown(text)
        self.status.setText(f"已打开：{path.name}")

    def reload_file(self):
        if self.current_path:
            self.open_path(self.current_path)

    def set_markdown(self, value):
        self.current_markdown = value
        self.source.setPlainText(value)
        self.render_preview()

    def render_preview(self):
        html, tokens = render_markdown(self.current_markdown or "", self.dark_mode)
        base = QUrl()
        if self.current_path:
            base = QUrl.fromLocalFile(str(self.current_path.parent) + os.sep)
        self.preview.document().setBaseUrl(base)
        self.preview.setHtml(html)
        self.preview.document().setBaseUrl(base)
        self.build_toc(tokens)
        if self.search_bar.isVisible() and self.search_input.text():
            self.highlight_matches(self.search_input.text())

    def build_toc(self, tokens):
        self.toc.clear()
        self.toc_width = self.toc_width or 200

        def add(parent, items, depth=0):
            for token in items:
                item = QTreeWidgetItem([token.get("name", "")])
                item.setData(0, Qt.ItemDataRole.UserRole, token.get("id", ""))
                item.setToolTip(0, token.get("name", ""))
                if parent is None:
                    self.toc.addTopLevelItem(item)
                else:
                    parent.addChild(item)
                if depth < 3:
                    add(item, token.get("children") or [], depth + 1)

        add(None, tokens or [])
        self.toc.expandAll()

    def jump_to_heading(self, item, _column=0):
        anchor = item.data(0, Qt.ItemDataRole.UserRole)
        if anchor:
            self.preview.scrollToAnchor(anchor)

    def handle_link(self, url):
        if url.scheme() in ("http", "https", "mailto"):
            QDesktopServices.openUrl(url)
            return
        fragment = url.fragment()
        if fragment and not url.path() and not url.scheme():
            self.preview.scrollToAnchor(fragment)
            return
        if url.isLocalFile() or url.scheme() == "":
            target = Path(url.toLocalFile() if url.isLocalFile() else url.toString())
            if not target.is_absolute() and self.current_path:
                target = self.current_path.parent / target
            if not target.exists():
                self.status.setText(f"链接目标不存在：{target}")
                return
            if target.suffix.lower() in (".md", ".markdown", ".mdown", ".mkd"):
                self.open_path(target)
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
            return
        QDesktopServices.openUrl(url)

    def load_settings(self):
        try:
            settings = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            settings = {}

        providers = settings.get("providers")
        if not isinstance(providers, dict):
            providers = {}

        # Migrate the 0.1–0.3 single-provider layout into the provider map.
        legacy_key = settings.pop("api_key", "")
        legacy_model = settings.pop("model", "")
        if legacy_key or legacy_model:
            entry = providers.setdefault(llm.DEFAULT_PROVIDER, {})
            if legacy_key:
                entry.setdefault("api_key", legacy_key)
            if legacy_model:
                entry.setdefault("model", LEGACY_MODELS.get(legacy_model, legacy_model))

        for entry in providers.values():
            if isinstance(entry, dict):
                entry["api_key"] = unprotect_secret(entry.get("api_key", ""))

        settings["providers"] = providers
        settings.setdefault("provider", llm.DEFAULT_PROVIDER)
        settings.setdefault("proxy", {"mode": "system", "url": ""})
        settings.setdefault("theme", "light")
        settings.setdefault("source_visible", False)
        settings.setdefault("sidebar_visible", False)
        settings.setdefault("toc_visible", False)
        settings.setdefault("target_language", LANGUAGES[0])
        return settings

    def save_settings(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        stored = dict(self.settings)
        stored["providers"] = {
            key: {**entry, "api_key": protect_secret(entry.get("api_key", ""))}
            for key, entry in (self.settings.get("providers") or {}).items()
            if isinstance(entry, dict)
        }
        temp = CONFIG_PATH.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, CONFIG_PATH)
        except OSError:
            pass

    def active_model(self):
        """Provider config currently selected in settings."""
        key = self.settings.get("provider", llm.DEFAULT_PROVIDER)
        provider = llm.provider_of(key)
        entry = (self.settings.get("providers") or {}).get(key) or {}
        proxy = self.settings.get("proxy") or {}
        return {
            "provider": key,
            "label": provider.label,
            "api_key": entry.get("api_key", ""),
            "model": entry.get("model") or (provider.models[0] if provider.models else ""),
            "base_url": entry.get("base_url") or provider.default_base,
            "proxy_mode": proxy.get("mode", "system"),
            "proxy_url": proxy.get("url", ""),
            "needs_key": provider.needs_key,
        }

    def remember_language(self, value):
        self.settings["target_language"] = value
        self.save_settings()

    def open_settings(self):
        dialog = SettingsDialog(self, self.settings)
        if dialog.exec():
            self.settings.update(dialog.values())
            self.save_settings()
            self.refresh_model_hint()
            self.status.setText("模型与 API 配置已保存")

    def refresh_model_hint(self):
        config = self.active_model()
        hint = f"{config['label']} · {config['model'] or '未指定模型'}"
        if config["needs_key"] and not config["api_key"]:
            hint += " · 未填 Key"
        self.model_hint.setText(hint)

    def translate_current(self):
        worker = self.translation_worker
        if worker and worker.isRunning():
            worker.cancel()
            self.translate_button.setEnabled(False)
            self.translation_state.setText("取消中")
            self.status.setText("正在取消翻译…")
            return
        config = self.active_model()
        if config["needs_key"] and not config["api_key"]:
            self.open_settings()
            config = self.active_model()
            if config["needs_key"] and not config["api_key"]:
                return
        selected = self.source.textCursor().selectedText().replace("\u2029", "\n").strip()
        full = self.source.toPlainText().strip()
        value = full if self.document_button.isChecked() else selected
        if not value:
            QMessageBox.information(self, APP_NAME, "请先在原文中选中要翻译的文字，或切换到“全文”。")
            return
        self.translate_language = self.language_box.currentText()
        chunks = text_chunks(value)
        self.translation_state.setText("翻译中")
        self.progress_label.setText("翻译中...")
        self.progress_label.show()
        self.progress.setRange(0, max(1, len(chunks)))
        self.progress.setValue(0)
        self.progress.show()
        self.translate_button.setText("取消翻译")
        self.translate_button.setEnabled(True)
        quality = "快速翻译" if self.fast_button.isChecked() else "精翻"
        cache = TranslationCache(CONFIG_DIR / "translation-cache.json")
        self.translation_worker = TranslationWorker(
            chunks,
            self.translate_language,
            config,
            quality,
            cache,
        )
        self.translation_worker.progress.connect(self.update_progress)
        self.translation_worker.completed.connect(self.translation_done)
        self.translation_worker.failed.connect(self.translation_failed)
        self.translation_worker.cancelled.connect(self.translation_cancelled)
        self.translation_worker.start()

    def update_progress(self, done, total):
        self.progress.setRange(0, total)
        self.progress.setValue(done)
        self.progress_label.setText("翻译中..." if total == 1 else f"正在翻译 {done}/{total} 段")

    def translation_done(self, value):
        html = markdown_html(value, self.dark_mode)
        self.translation_html = html
        self.translation.setHtml(html)
        self.translation_state.setText(f"已翻译为{self.translate_language}")
        self.status.setText("翻译完成")
        self.progress.setValue(self.progress.maximum())
        self.progress_label.setText("翻译完成")
        self.translate_button.setText("翻译")
        self.translate_button.setEnabled(True)

    def translation_cancelled(self):
        self.translation_state.setText("已取消")
        self.status.setText("翻译已取消")
        self.progress.hide()
        self.progress_label.hide()
        self.translate_button.setText("翻译")
        self.translate_button.setEnabled(True)

    def translation_failed(self, message):
        self.translation_state.setText("翻译失败")
        self.translation.setPlainText(f"翻译失败：\n{message}")
        self.status.setText("翻译失败")
        self.progress.hide()
        self.progress_label.hide()
        self.translate_button.setText("翻译")
        self.translate_button.setEnabled(True)

    def closeEvent(self, event):
        worker = self.translation_worker
        if worker and worker.isRunning():
            worker.cancel()
            if not worker.wait(2500):
                worker.terminate()
                worker.wait(1000)
        super().closeEvent(event)

    def apply_pane_visibility(self, persist=False):
        self.set_toc_visible(self.toc_visible, persist=persist)
        self.set_source_visible(self.source_visible, persist=persist)
        self.set_sidebar_visible(self.sidebar_visible, persist=persist)

    def resize_content_pane(self, widget, width):
        sizes = self.content_splitter.sizes()
        index = self.content_splitter.indexOf(widget)
        preview_index = self.content_splitter.indexOf(self.preview)
        if index < 0 or preview_index < 0:
            return
        total = sum(sizes) or self.content_splitter.width() or 1000
        sizes[index] = width
        overflow = total - sum(sizes)
        sizes[preview_index] = max(1, sizes[preview_index] + overflow)
        self.content_splitter.setSizes(sizes)

    def set_toc_visible(self, visible, persist=False):
        index = self.content_splitter.indexOf(self.toc)
        if visible:
            self.toc.show()
            self.resize_content_pane(self.toc, self.toc_width or 200)
        else:
            sizes = self.content_splitter.sizes()
            if index >= 0 and sizes[index] > 0:
                self.toc_width = sizes[index]
            self.toc.hide()
        self.toc_visible = visible
        self.toc_action.setText("隐藏目录" if visible else "显示目录")
        if persist:
            self.settings["toc_visible"] = visible
            self.save_settings()

    def set_source_visible(self, visible, persist=False):
        index = self.content_splitter.indexOf(self.source)
        if visible:
            self.source.show()
            self.resize_content_pane(self.source, int(self.source_width or 0) or 340)
        else:
            sizes = self.content_splitter.sizes()
            if index >= 0 and sizes[index] > 0:
                self.source_width = sizes[index]
            self.source.hide()
        self.source_visible = visible
        self.source_action.setText("隐藏源码栏" if visible else "显示源码栏")
        if persist:
            self.settings["source_visible"] = visible
            if self.source_width:
                self.settings["source_width"] = int(self.source_width)
            self.save_settings()

    def set_sidebar_visible(self, visible, persist=False):
        if visible:
            self.sidebar.show()
            total = self.splitter.width() or sum(self.splitter.sizes()) or 1300
            width = self.sidebar_width or 380
            self.splitter.setSizes([max(1, total - width), width])
        else:
            sizes = self.splitter.sizes()
            if sizes and sizes[1] > 0:
                self.sidebar_width = sizes[1]
            self.sidebar.hide()
        self.sidebar_visible = visible
        self.sidebar_action.setText("隐藏翻译栏" if visible else "显示翻译栏")
        if persist:
            self.settings["sidebar_visible"] = visible
            if self.sidebar_width:
                self.settings["sidebar_width"] = int(self.sidebar_width)
            self.save_settings()

    def toggle_sidebar(self):
        self.set_sidebar_visible(not self.sidebar_visible, persist=True)

    def toggle_source(self):
        self.set_source_visible(not self.source_visible, persist=True)

    def toggle_toc(self):
        self.set_toc_visible(not self.toc_visible, persist=True)


def main():
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("file", nargs="?", help="Markdown 文件")
    args = parser.parse_args()
    app = QApplication(sys.argv)
    app.setStyle(QStyleFactory.create("Fusion"))
    window = MarkdownViewerQt(args.file)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
