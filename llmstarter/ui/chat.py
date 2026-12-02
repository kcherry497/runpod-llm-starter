"""Chat: stream replies from a pod's Ollama /api/chat over the tailnet (no credentials, no worker)."""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from PySide6.QtCore import QEvent, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import __version__, catalog
from . import format as fmt
from . import icons, tasks, theme, widgets
from .widgets import Card, Page

CHAT_TIMEOUT = 300
USER_AGENT = f"llmstarter/{__version__}"


def _endpoint(url: str, path: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Enter an http:// or https:// endpoint, e.g. http://[fd7a:115c:…]:11434")
    return url.strip().rstrip("/") + path


def build_request(url: str, model: str, messages: list[dict]) -> urllib.request.Request:
    """POST <url>/api/chat with streaming on; think:false for qwen3 models."""
    body: dict = {"model": model, "messages": messages, "stream": True}
    if fmt.is_qwen3(model):
        body["think"] = False
    return urllib.request.Request(_endpoint(url, "/api/chat"), data=json.dumps(body).encode("utf-8"), method="POST",
                                  headers={"Content-Type": "application/json", "Accept": "application/x-ndjson",
                                           "User-Agent": USER_AGENT})


def tokens_per_second(stats: dict) -> float | None:
    """eval_count / eval_duration (ns), or None."""
    if not isinstance(stats, dict):
        return None
    count, duration = stats.get("eval_count"), stats.get("eval_duration")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 for v in (count, duration)):
        return None
    return count / (duration / 1e9)


def _friendly(error: BaseException, url: str) -> str:
    host = urllib.parse.urlparse(url).hostname or url
    if isinstance(error, urllib.error.HTTPError):
        try:
            detail = json.loads(error.read().decode("utf-8", "replace") or "{}").get("error", "")
        except (ValueError, AttributeError, OSError):
            detail = ""
        text = f"HTTP {error.code}: {detail or error.reason}"
        if error.code == 404 and "not found" in str(detail):
            text += " — is the model pulled on the pod?"
        return text
    if isinstance(error, (urllib.error.URLError, ConnectionError, TimeoutError, socket.timeout)):
        reason = getattr(error, "reason", error)
        return f"Can't reach {host}: {reason}. Is the pod running and is this computer on your tailnet?"
    return "Unexpected reply from the server."


class ChatStream(QThread):
    """Streams one /api/chat reply; emits tokens, then finished_ok(stats) or failed(text)."""

    token = Signal(str)
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, request: urllib.request.Request, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.request = request
        self._stop = False
        self._response = None

    def stop(self) -> None:
        """Stop after the current line; closing the response also unblocks a pending read (best effort)."""
        self._stop = True
        response = self._response
        if response is not None:
            try:
                response.close()
            except OSError:
                pass   # already closed by the reader thread; the stop flag still ends the loop

    def run(self) -> None:
        url = self.request.full_url
        try:
            # CHAT_TIMEOUT bounds each socket operation (connect and every read), not the whole reply.
            with urllib.request.urlopen(self.request, timeout=CHAT_TIMEOUT) as response:
                self._response = response
                for raw in response:
                    if self._stop:
                        self.finished_ok.emit({"stopped": True})
                        return
                    if not raw.strip():
                        continue
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        self.failed.emit("Unexpected reply from the server.")
                        return
                    if data.get("error"):
                        self.failed.emit(fmt.scrub(str(data["error"])))
                        return
                    message = data.get("message")
                    if isinstance(message, dict) and isinstance(message.get("content"), str) and message["content"]:
                        self.token.emit(message["content"])
                    if data.get("done") is True:
                        self.finished_ok.emit({k: data.get(k) for k in ("eval_count", "eval_duration", "model",
                                                                        "total_duration")})
                        return
            if self._stop:
                self.finished_ok.emit({"stopped": True})
            else:
                self.failed.emit("The stream ended before the reply finished.")
        except (urllib.error.URLError, ConnectionError, TimeoutError, socket.timeout, OSError, ValueError) as error:
            if self._stop:
                self.finished_ok.emit({"stopped": True})
            else:
                self.failed.emit(_friendly(error, url))
        finally:
            self._response = None


class _Bubble(QFrame):
    """One chat message (plain text only)."""

    def __init__(self, role: str, author: str, text: str = "") -> None:
        super().__init__()
        self.role = role
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 12)
        layout.setSpacing(4)
        self.author = widgets.label(author, "caption", wrap=False)
        self.text = widgets.label(text, "body", selectable=True)
        self.text.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        layout.addWidget(self.author)
        layout.addWidget(self.text)
        self.refresh_theme()

    def set_error(self, text: str) -> None:
        self.role = "error"
        self.author.setText("Error")
        self.text.setText(text)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        if self.role == "user":
            alpha = 0.18 if theme.current() == "dark" else 0.12
            style = f"background:{theme.rgba(theme.color('accent'), alpha)}; border:none;"
        elif self.role == "error":
            style = f"background:{theme.color('danger_bg')}; border:1px solid {theme.color('danger')};"
        else:
            style = f"background:{theme.color('surface')}; border:1px solid {theme.color('border')};"
        self.setStyleSheet(f"_Bubble {{ {style} border-radius:14px; }}")
        self.text.setStyleSheet(f"color:{theme.color('danger')};" if self.role == "error" else "")


class ChatPage(Page):
    """Endpoint bar, transcript of bubbles, and the input row."""

    key = "chat"
    title = "Chat"
    open_requested = Signal(str)

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent, scroll=False)
        self.messages: list[dict] = []
        self._stream: ChatStream | None = None
        self._bubble: _Bubble | None = None
        self._reply = ""
        self._buffer = ""
        self._flush = QTimer(self)
        self._flush.setInterval(50)
        self._flush.timeout.connect(self._flush_tokens)
        self.body.setSpacing(12)

        bar = Card(padding=16, spacing=8)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(widgets.label("Endpoint", wrap=False))
        self.url_combo = QComboBox()
        self.url_combo.setEditable(True)
        self.url_combo.setMinimumWidth(360)
        self.url_combo.lineEdit().setPlaceholderText("http://[fd7a:115c:…]:11434")
        row.addWidget(self.url_combo, 3)
        row.addWidget(widgets.label("Model", wrap=False))
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setMinimumWidth(200)
        self.model_combo.lineEdit().setPlaceholderText("qwen3:8b")
        row.addWidget(self.model_combo, 2)
        self._load_button = widgets.button("Load models", "ghost", "download")
        self._load_button.clicked.connect(self._load_models)
        row.addWidget(self._load_button)
        self.new_button = widgets.button("New chat", "ghost", "plus")
        self.new_button.clicked.connect(self.new_chat)
        row.addWidget(self.new_button)
        bar.body.addLayout(row)
        self._bar_hint = widgets.label("Messages go straight from this computer to your pod over your tailnet. "
                                       "No credentials involved.", "caption")
        bar.body.addWidget(self._bar_hint)
        self.body.addWidget(bar)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        holder.setProperty("transparent", "true")
        self._thread_layout = QVBoxLayout(holder)
        self._thread_layout.setContentsMargins(4, 4, 4, 4)
        self._thread_layout.setSpacing(12)
        self._thread_layout.addStretch(1)
        self._empty = self._build_empty()
        self._thread_layout.addWidget(self._empty)
        self._thread_layout.addStretch(1)
        self._scroll.setWidget(holder)
        self.body.addWidget(self._scroll, 1)

        inputs = Card(padding=12, spacing=6)
        input_row = QHBoxLayout()
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Message your model…  (Enter to send, Shift+Enter for a new line)")
        self.input.setMaximumHeight(110)
        self.input.setMinimumHeight(48)
        self.input.installEventFilter(self)
        input_row.addWidget(self.input, 1)
        self.send_button = widgets.button("Send", "primary", "send")
        self.send_button.clicked.connect(lambda: self.send())
        self.stop_button = widgets.button("Stop", "danger", "stop")
        self.stop_button.clicked.connect(self._stop)
        self.stop_button.hide()
        input_row.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)
        input_row.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignBottom)
        inputs.body.addLayout(input_row)
        self.stats_label = widgets.label("", "caption", wrap=False)
        inputs.body.addWidget(self.stats_label)
        self.body.addWidget(inputs)

        last = ctx.last_deploy()
        saved_url = ctx.settings.value("chat/url")
        for url in (last.get("url"), saved_url):
            if isinstance(url, str) and url and self.url_combo.findText(url) < 0:
                self.url_combo.addItem(url)
        if isinstance(saved_url, str) and saved_url:
            self.url_combo.setCurrentText(saved_url)
        saved_model = ctx.settings.value("chat/model")
        model = saved_model if isinstance(saved_model, str) and saved_model else last.get("model")
        if isinstance(model, str):
            self.model_combo.setCurrentText(model)
        ctx.deploy_finished.connect(self._on_deploy)
        self._update_empty()

    def _build_empty(self) -> QWidget:
        box = QWidget()
        box.setProperty("transparent", "true")
        layout = QVBoxLayout(box)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_icon = QLabel()
        self._empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty_icon)
        title = widgets.label("Chat with your model", "h2")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        text = widgets.label("Deploy a model, then talk to it here. Pick its endpoint above if it isn't filled in.",
                             "muted")
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(text)
        self._deploy_button = widgets.button("Deploy a model", "primary", "rocket")
        self._deploy_button.clicked.connect(lambda: self.open_requested.emit("deploy"))
        layout.addWidget(self._deploy_button, 0, Qt.AlignmentFlag.AlignCenter)
        self._refresh_empty_icon()
        return box

    def _refresh_empty_icon(self) -> None:
        self._empty_icon.setPixmap(icons.pixmap("chat", 48, theme.color("accent"), self.devicePixelRatioF()))

    def _update_empty(self) -> None:
        self._empty.setVisible(not self._bubbles())
        self._deploy_button.setVisible(not self.url_combo.currentText().strip())

    def _bubbles(self) -> list[_Bubble]:
        return [w for w in self.findChildren(_Bubble)]

    # ----- endpoint --------------------------------------------------------------------

    def set_endpoint(self, url: str, model: str) -> None:
        """Make `url`/`model` current (deduped, persisted)."""
        index = self.url_combo.findText(url)
        if index >= 0:
            self.url_combo.removeItem(index)
        self.url_combo.insertItem(0, url)
        self.url_combo.setCurrentIndex(0)
        if model:
            self.model_combo.setCurrentText(model)
        self.ctx.settings.setValue("chat/url", url)
        if model:
            self.ctx.settings.setValue("chat/model", model)
        self._update_empty()

    def _on_deploy(self, result: dict) -> None:
        if isinstance(result, dict) and isinstance(result.get("url"), str) and isinstance(result.get("model"), str):
            self.set_endpoint(result["url"], result["model"])

    def _load_models(self) -> None:
        url = self.url_combo.currentText().strip()
        try:
            target = _endpoint(url, "/api/tags")
        except ValueError as error:
            self._bar_hint.setText(str(error))
            return

        def fetch() -> list[str]:
            request = urllib.request.Request(target, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
            models = data.get("models") if isinstance(data, dict) else None
            if not isinstance(models, list):
                raise ValueError("unexpected /api/tags reply")
            return [m["name"] for m in models if isinstance(m, dict) and isinstance(m.get("name"), str)]

        self._load_button.setEnabled(False)
        tasks.run_in_thread(fetch, self._on_models, self._on_models_error, parent=self)

    def _on_models(self, names: list[str]) -> None:
        self._load_button.setEnabled(True)
        current = self.model_combo.currentText()
        self.model_combo.clear()
        self.model_combo.addItems(names)
        self.model_combo.setCurrentText(current if current in names or not names else names[0])
        self._bar_hint.setText(f"{len(names)} model{'s' if len(names) != 1 else ''} on this endpoint.")

    def _on_models_error(self, message: str) -> None:
        self._load_button.setEnabled(True)
        self._bar_hint.setText(f"Couldn't load models: {message}")

    # ----- conversation ----------------------------------------------------------------

    def is_streaming(self) -> bool:
        """True while a reply is streaming."""
        return self._stream is not None

    def new_chat(self) -> None:
        """Clear the conversation."""
        if self.is_streaming():
            return
        self.messages = []
        for bubble in self._bubbles():
            bubble.setParent(None)
            bubble.deleteLater()
        self.stats_label.clear()
        self._empty.show()

    def send(self, text: str | None = None) -> None:
        """Send `text` (or the input box) and stream the reply."""
        text = (text if text is not None else self.input.toPlainText()).strip()
        if not text or self.is_streaming():
            return
        url, model = self.url_combo.currentText().strip(), self.model_combo.currentText().strip()
        if not catalog.valid_tag(model):
            self.stats_label.setText("Enter a model tag, e.g. qwen3:8b")
            return
        self.messages.append({"role": "user", "content": text})
        try:
            request = build_request(url, model, list(self.messages))
        except ValueError as error:
            self.messages.pop()
            self.stats_label.setText(str(error))
            return
        self.ctx.settings.setValue("chat/url", url)
        self.ctx.settings.setValue("chat/model", model)
        if self.url_combo.findText(url) < 0:
            self.url_combo.insertItem(0, url)
        self.input.clear()
        self._add_bubble(_Bubble("user", "You", text))
        self._bubble = _Bubble("assistant", model)
        self._add_bubble(self._bubble)
        self._reply, self._buffer = "", ""
        self._model = model
        self.stats_label.setText("Thinking…")
        stream = ChatStream(request, self)
        stream.token.connect(self._on_token)
        stream.finished_ok.connect(self._on_done)
        stream.failed.connect(self._on_failed)
        stream.finished.connect(stream.deleteLater)
        self._stream = stream
        self.send_button.hide()
        self.stop_button.show()
        self._flush.start()
        stream.start()

    def _add_bubble(self, bubble: _Bubble) -> None:
        self._empty.hide()
        wrapper = QHBoxLayout()
        if bubble.role == "user":
            wrapper.addStretch(1)
        wrapper.addWidget(bubble, 6)
        if bubble.role != "user":
            wrapper.addStretch(1)
        self._thread_layout.insertLayout(self._thread_layout.count() - 1, wrapper)
        QTimer.singleShot(0, self._scroll_to_bottom)

    def _scroll_to_bottom(self) -> None:
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_token(self, token: str) -> None:
        self._buffer += token

    def _flush_tokens(self) -> None:
        if not self._buffer or self._bubble is None:
            return
        bar = self._scroll.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 24
        self._reply += self._buffer
        self._buffer = ""
        self._bubble.text.setText(self._reply)
        if at_bottom:
            QTimer.singleShot(0, self._scroll_to_bottom)

    def _on_done(self, stats: dict) -> None:
        self._flush_tokens()
        self._finish()
        if stats.get("stopped"):
            if self._reply:
                self.messages.append({"role": "assistant", "content": self._reply})
            else:
                self.messages.pop()
            self.stats_label.setText("Stopped.")
            return
        self.messages.append({"role": "assistant", "content": self._reply})
        tps = tokens_per_second(stats)
        count = stats.get("eval_count")
        parts = [str(stats.get("model") or self._model)]
        if isinstance(count, int):
            parts.append(f"{count} tokens")
        if tps is not None:
            parts.append(f"{tps:.1f} tok/s")
        self.stats_label.setText(" · ".join(parts))

    def _on_failed(self, text: str) -> None:
        self._flush_tokens()
        self._finish()
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages.pop()
        if self._bubble is not None:
            self._bubble.set_error(text)
        self.stats_label.setText("")

    def _finish(self) -> None:
        self._flush.stop()
        self._stream = None
        self.stop_button.hide()
        self.send_button.show()

    def _stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        """Enter sends; Shift+Enter inserts a newline."""
        if watched is self.input and event.type() == QEvent.Type.KeyPress \
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) \
                and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.send()
            return True
        return super().eventFilter(watched, event)

    def refresh_theme(self) -> None:
        """Recolor bubbles and the empty-state icon."""
        super().refresh_theme()
        for bubble in self._bubbles():
            bubble.refresh_theme()
        self._refresh_empty_icon()
