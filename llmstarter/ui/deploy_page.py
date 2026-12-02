"""Deploy wizard: Model → GPU → Network → Review, then live progress."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QRadioButton,
    QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import DEFAULT_TAG, catalog
from . import format as fmt
from . import icons, theme, widgets
from .progress import DeployProgressView
from .widgets import Card, Notice, Page, Pill, Spinner

STEP_NAMES = ("Model", "GPU", "Network", "Review")
MAX_GPUS = 4
POLICY_SNIPPET = ("tagOwners tag:llm-starter → autogroup:admin\n"
                  "grants: src autogroup:member → dst tag:llm-starter ip tcp:11434")
_GPU_COLS = ("Use", "GPU", "VRAM", "$/hr", "Stock")
_STOCK_COLORS = {"High": "success", "Medium": "warning", "Low": "danger"}


def _valid_gpu(gpu: object) -> bool:
    return (isinstance(gpu, dict) and isinstance(gpu.get("id"), str) and gpu["id"]
            and isinstance(gpu.get("memoryInGb"), (int, float)) and isinstance(gpu.get("price"), (int, float)))


def _in_stock(gpu: dict) -> bool:
    return gpu.get("stockStatus") not in (None, "None", "")


class _StepStack(QWidget):
    """Shows one step at a time and is sized to that step only. (QStackedWidget sizes itself to its
    tallest page via QStackedLayout.heightForWidth, which pushed the wizard footer off-screen.)"""

    currentChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("transparent", "true")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._pages: list[QWidget] = []
        self._index = -1

    def addWidget(self, page: QWidget) -> int:  # noqa: N802 - mirrors QStackedWidget
        """Append a page (hidden unless it becomes current)."""
        self._pages.append(page)
        self._layout.addWidget(page)
        if self._index < 0:
            self._index = 0
        page.setVisible(len(self._pages) - 1 == self._index)
        return len(self._pages) - 1

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802 - mirrors QStackedWidget
        """Show page `index` and hide the others."""
        if not 0 <= index < len(self._pages):
            raise IndexError(index)
        for position, page in enumerate(self._pages):
            page.setVisible(position == index)
        changed = index != self._index
        self._index = index
        if changed:
            self.currentChanged.emit(index)

    def currentIndex(self) -> int:  # noqa: N802 - mirrors QStackedWidget
        """Index of the visible page."""
        return self._index

    def currentWidget(self) -> QWidget | None:  # noqa: N802 - mirrors QStackedWidget
        """The visible page."""
        return self._pages[self._index] if 0 <= self._index < len(self._pages) else None

    def widget(self, index: int) -> QWidget:
        """Page at `index`."""
        return self._pages[index]

    def count(self) -> int:
        """Number of pages."""
        return len(self._pages)


class _Stepper(QWidget):
    """Numbered step header: done steps show a check, the current one is highlighted."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("transparent", "true")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 4)
        row.setSpacing(10)
        self._dots: list[QLabel] = []
        self._names: list[QLabel] = []
        for index, name in enumerate(STEP_NAMES):
            dot = QLabel(str(index + 1))
            dot.setFixedSize(28, 28)
            dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
            text = widgets.label(name, wrap=False)
            row.addWidget(dot)
            row.addWidget(text)
            if index < len(STEP_NAMES) - 1:
                line = widgets.hline()
                line.setMinimumWidth(24)
                row.addWidget(line, 1)
            self._dots.append(dot)
            self._names.append(text)
        self._current = 0
        self.set_current(0)

    def set_current(self, index: int) -> None:
        self._current = index
        for i, (dot, name) in enumerate(zip(self._dots, self._names)):
            if i < index:
                dot.setText("")
                dot.setPixmap(icons.pixmap("check", 16, theme.color("bg0"), self.devicePixelRatioF()))
                style = f"background:{theme.color('success')}; border-radius:14px;"
                name_style = f"color:{theme.color('text')};"
            elif i == index:
                dot.setPixmap(icons.pixmap("circle", 1, "#00000000"))
                dot.setText(str(i + 1))
                style = ("background:qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #7c3aed, stop:1 #0891b2);"
                         "color:#ffffff; border-radius:14px; font-weight:700;")
                name_style = f"color:{theme.color('text')}; font-weight:700;"
            else:
                dot.setPixmap(icons.pixmap("circle", 1, "#00000000"))
                dot.setText(str(i + 1))
                style = (f"background:transparent; color:{theme.color('faint')}; "
                         f"border:2px solid {theme.color('border')}; border-radius:14px;")
                name_style = f"color:{theme.color('faint')};"
            dot.setStyleSheet(style)
            name.setStyleSheet(name_style)


class DeployPage(Page):
    """The four-step wizard plus the progress view (index 4 of `steps`)."""

    key = "deploy"
    title = "Deploy LLM on RunPod"
    open_requested = Signal(str)
    chat_requested = Signal(dict)

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.plan: dict | None = None
        self.deploy_id: int | None = None
        self._model_tag: str | None = None
        self._plan_token = 0
        self._policy_checked = False
        self._deploying = False
        self.stepper = _Stepper()
        self.body.addWidget(self.stepper)
        self.steps = _StepStack()
        self.body.addWidget(self.steps)
        self.steps.addWidget(self._build_model_step())
        self.steps.addWidget(self._build_gpu_step())
        self.steps.addWidget(self._build_network_step())
        self.steps.addWidget(self._build_review_step())
        self.progress = DeployProgressView()
        self.steps.addWidget(self.progress)
        self.body.addLayout(self._build_footer())
        self._wire_progress()
        ctx.worker_state_changed.connect(self._on_worker_state)
        self.go_to(0)

    # ----- step 0: model ---------------------------------------------------------------

    def _build_model_step(self) -> QWidget:
        page = QWidget()
        page.setProperty("transparent", "true")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(widgets.label("Choose a model", "h2"))
        layout.addWidget(widgets.label("Models download on the pod straight from the Ollama library. Bigger models "
                                       "need a bigger (pricier) GPU.", "muted"))
        grid = QGridLayout()
        grid.setSpacing(12)
        self.model_cards: dict[str, Card] = {}
        for index, entry in enumerate(catalog.MODELS):
            card = Card(padding=16, spacing=6, clickable=True)
            head = QHBoxLayout()
            head.addWidget(widgets.label(entry["name"], "h3", wrap=False))
            head.addStretch(1)
            head.addWidget(widgets.label(entry["tag"], "caption", wrap=False))
            card.body.addLayout(head)
            pills = QHBoxLayout()
            pills.setSpacing(6)
            pills.addWidget(Pill(f"≈{entry['size_gb']:g} GB download", "neutral"))
            pills.addWidget(Pill(f"≥{entry['min_vram_gb']} GB VRAM", "accent"))
            pills.addStretch(1)
            card.body.addLayout(pills)
            card.body.addWidget(widgets.label(entry["note"], "muted"))
            for child in card.findChildren(QLabel):
                child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            card.clicked.connect(lambda tag=entry["tag"]: self.select_model(tag))
            grid.addWidget(card, index // 2, index % 2)
            self.model_cards[entry["tag"]] = card
        layout.addLayout(grid)
        custom = Card(padding=16, spacing=8)
        custom.body.addWidget(widgets.label("Or any Ollama tag", "h3"))
        self.custom_tag = QLineEdit()
        self.custom_tag.setPlaceholderText("e.g. phi4:14b")
        self.custom_tag.textChanged.connect(self._on_custom_tag)
        custom.body.addWidget(self.custom_tag)
        self._custom_hint = widgets.label("", "caption")
        custom.body.addWidget(self._custom_hint)
        layout.addWidget(custom)
        layout.addStretch(1)
        return page

    def select_model(self, tag: str) -> None:
        """Select a catalog model card (clears the custom field)."""
        self._model_tag = tag
        for card_tag, card in self.model_cards.items():
            card.set_selected(card_tag == tag)
        if self.custom_tag.text() and self.custom_tag.text() != tag:
            self.custom_tag.blockSignals(True)
            self.custom_tag.clear()
            self.custom_tag.blockSignals(False)
            self._custom_hint.clear()
            widgets.set_prop(self.custom_tag, "invalid", "false")
        self._invalidate_plan()
        self._update_nav()

    def _on_custom_tag(self, text: str) -> None:
        tag = text.strip()
        if not tag:
            widgets.set_prop(self.custom_tag, "invalid", "false")
            self._custom_hint.clear()
            if self._model_tag and self._model_tag not in self.model_cards:
                self._model_tag = None
        elif not catalog.valid_tag(tag):
            widgets.set_prop(self.custom_tag, "invalid", "true")
            self._custom_hint.setText("Not a valid Ollama tag (lowercase name, optional :tag)")
            self._model_tag = None
        else:
            widgets.set_prop(self.custom_tag, "invalid", "false")
            entry = catalog.estimate(tag)
            size = f"≈{entry['size_gb']:g} GB" if entry.get("size_gb") else "unknown size"
            self._custom_hint.setText(f"Custom tag — estimated {size} download, needs ≥{entry['min_vram_gb']} GB VRAM")
            self._model_tag = tag
        if tag:
            for card in self.model_cards.values():
                card.set_selected(False)
        self._invalidate_plan()
        self._update_nav()

    def selected_model(self) -> dict | None:
        """catalog.estimate() of the selection, or None."""
        return catalog.estimate(self._model_tag) if self._model_tag else None

    # ----- step 1: GPU -----------------------------------------------------------------

    def _build_gpu_step(self) -> QWidget:
        page = QWidget()
        page.setProperty("transparent", "true")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(widgets.label("Pick a GPU", "h2"))
        layout.addWidget(widgets.label("Only GPUs with enough VRAM that are in stock right now. Check more than one "
                                       "as fallbacks — they're tried in order, top first.", "muted"))
        loading = QHBoxLayout()
        self._gpu_spinner = Spinner(20)
        self._gpu_loading = widgets.label("Checking prices and stock…", "muted", wrap=False)
        loading.addWidget(self._gpu_spinner)
        loading.addWidget(self._gpu_loading)
        loading.addStretch(1)
        layout.addLayout(loading)
        self._gpu_error = Notice("danger", "Couldn't get GPU prices")
        retry = widgets.button("Try again", None, "refresh")
        retry.clicked.connect(self._request_plan)
        self._gpu_creds_button = widgets.button("Open Credentials", "primary", "key")
        self._gpu_creds_button.clicked.connect(lambda: self.open_requested.emit("credentials"))
        row = QHBoxLayout()
        row.addWidget(retry)
        row.addWidget(self._gpu_creds_button)
        row.addStretch(1)
        self._gpu_error.extra.addLayout(row)
        layout.addWidget(self._gpu_error)
        self._gpu_empty = Notice("warning", "No GPU fits right now")
        layout.addWidget(self._gpu_empty)

        self.gpu_table = QTableWidget(0, len(_GPU_COLS))
        self.gpu_table.setHorizontalHeaderLabels(_GPU_COLS)
        self.gpu_table.verticalHeader().hide()
        self.gpu_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.gpu_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.gpu_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.gpu_table.setShowGrid(False)
        self.gpu_table.verticalHeader().setDefaultSectionSize(40)
        header = self.gpu_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.gpu_table.setMinimumHeight(210)
        self.gpu_table.itemChanged.connect(self._on_gpu_item_changed)
        layout.addWidget(self.gpu_table)
        tools = QHBoxLayout()
        up = widgets.button("Move up")
        down = widgets.button("Move down")
        up.clicked.connect(lambda: self._move_selected(-1))
        down.clicked.connect(lambda: self._move_selected(1))
        self._more_button = widgets.button("Show all GPUs that fit", "ghost", "chip")
        self._more_button.clicked.connect(self._request_all_gpus)
        tools.addWidget(up)
        tools.addWidget(down)
        tools.addStretch(1)
        self._gpu_hint = widgets.label("", "caption", wrap=False)
        tools.addWidget(self._gpu_hint)
        tools.addWidget(self._more_button)
        layout.addLayout(tools)

        disk = Card(padding=16, spacing=8)
        disk.body.addWidget(widgets.label("Storage", "h3"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        self.volume_spin = QSpinBox()
        self.volume_spin.setRange(10, 2000)
        self.volume_spin.setSuffix(" GB")
        self.disk_spin = QSpinBox()
        self.disk_spin.setRange(10, 500)
        self.disk_spin.setSuffix(" GB")
        grid.addWidget(widgets.label("Volume (models, at /workspace)", wrap=False), 0, 0)
        grid.addWidget(self.volume_spin, 0, 1)
        grid.addWidget(widgets.label("Container disk", wrap=False), 1, 0)
        grid.addWidget(self.disk_spin, 1, 1)
        grid.setColumnStretch(2, 1)
        disk.body.addLayout(grid)
        disk.body.addWidget(widgets.label("The volume keeps downloaded models across stop/start. Stopped pods still "
                                          "bill for it.", "caption"))
        layout.addWidget(disk)
        layout.addStretch(1)
        self._set_gpu_state("idle")
        return page

    def _set_gpu_state(self, state: str, message: str = "", kind: str = "") -> None:
        loading = state == "loading"
        if loading:
            self._gpu_spinner.start()
        else:
            self._gpu_spinner.stop()
        self._gpu_loading.setVisible(loading)
        self._gpu_error.setVisible(state == "error")
        if state == "error":
            self._gpu_error.set_text("Couldn't get GPU prices", message)
            self._gpu_creds_button.setVisible(kind in ("worker", "auth"))
        self.gpu_table.setVisible(state == "ready")
        self._more_button.setEnabled(state == "ready")

    def _invalidate_plan(self) -> None:
        self.plan = None
        self._plan_token += 1

    def _request_plan(self) -> None:
        if not self._model_tag:
            return
        self._plan_token += 1
        token, tag = self._plan_token, self._model_tag
        self._gpu_empty.hide()
        self._set_gpu_state("loading")
        self.ctx.call("plan", {"model": tag},
                      on_ok=lambda result: self._on_plan(token, result),
                      on_error=lambda error: self._on_plan_error(token, error))

    def _on_plan(self, token: int, result: object) -> None:
        if token == self._plan_token:
            self.apply_plan(result)

    def _on_plan_error(self, token: int, error: object) -> None:
        if token != self._plan_token:
            return
        error = error if isinstance(error, dict) else {"message": str(error), "kind": "error"}
        self._set_gpu_state("error", fmt.scrub(str(error.get("message"))), str(error.get("kind")))

    def apply_plan(self, plan: object) -> None:
        """Fill the GPU step from a `plan` result (cheapest GPU checked)."""
        if (not isinstance(plan, dict) or not isinstance(plan.get("gpus"), list)
                or not isinstance(plan.get("model"), dict)
                or not all(isinstance(plan.get(k), int) for k in ("volume_gb", "container_disk_gb"))):
            self._set_gpu_state("error", "The worker returned an unexpected plan.", "error")
            return
        gpus = [g for g in plan["gpus"] if _valid_gpu(g)]
        self.plan = dict(plan, gpus=gpus)
        if plan["model"].get("tag") and plan["model"]["tag"] != self._model_tag:
            self._model_tag = str(plan["model"]["tag"])
            for card_tag, card in self.model_cards.items():
                card.set_selected(card_tag == self._model_tag)
        self.gpu_table.blockSignals(True)
        self.gpu_table.setRowCount(0)
        for index, gpu in enumerate(gpus):
            self._append_gpu_row(gpu, checked=index == 0)
        self.gpu_table.blockSignals(False)
        self.volume_spin.setValue(plan["volume_gb"])
        self.disk_spin.setValue(plan["container_disk_gb"])
        self._set_gpu_state("ready")
        vram = plan["model"].get("min_vram_gb", "?")
        self._gpu_empty.set_text("No GPU fits right now",
                                 f"No GPU with ≥{vram} GB VRAM is in stock right now. Try \"Show all GPUs that fit\", "
                                 "a smaller model, or again in a few minutes.")
        self._gpu_empty.setVisible(not gpus)
        self._gpu_hint.clear()
        self._update_nav()

    def _append_gpu_row(self, gpu: dict, *, checked: bool) -> None:
        row = self.gpu_table.rowCount()
        self.gpu_table.insertRow(row)
        stock = gpu.get("stockStatus")
        available = _in_stock(gpu)
        use = QTableWidgetItem()
        use.setData(Qt.ItemDataRole.UserRole, dict(gpu))
        flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
        if available:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        use.setFlags(flags)
        use.setCheckState(Qt.CheckState.Checked if checked and available else Qt.CheckState.Unchecked)
        cells = [use, QTableWidgetItem(str(gpu.get("displayName") or gpu["id"])),
                 QTableWidgetItem(f"{gpu['memoryInGb']:g} GB"), QTableWidgetItem(fmt.money(gpu["price"])),
                 QTableWidgetItem(str(stock) if available else "Out")]
        for col, item in enumerate(cells):
            if col:
                item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            if not available:
                item.setForeground(QBrush(QColor(theme.color("faint"))))
            self.gpu_table.setItem(row, col, item)
        cells[3].setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if available and stock in _STOCK_COLORS:
            cells[4].setForeground(QBrush(QColor(theme.color(_STOCK_COLORS[stock]))))

    def _row_gpu(self, row: int) -> dict:
        return self.gpu_table.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}

    def _checked_rows(self) -> list[int]:
        return [r for r in range(self.gpu_table.rowCount())
                if self.gpu_table.item(r, 0).checkState() == Qt.CheckState.Checked]

    def _on_gpu_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        if item.checkState() == Qt.CheckState.Checked and len(self._checked_rows()) > MAX_GPUS:
            self.gpu_table.blockSignals(True)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.gpu_table.blockSignals(False)
            self._gpu_hint.setText(f"Up to {MAX_GPUS} GPU types — the first one in stock is used.")
        self._update_nav()

    def _move_selected(self, delta: int) -> None:
        row = self.gpu_table.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.gpu_table.rowCount():
            return
        self.gpu_table.blockSignals(True)
        states = [(self._row_gpu(r), self.gpu_table.item(r, 0).checkState()) for r in range(self.gpu_table.rowCount())]
        states[row], states[target] = states[target], states[row]
        self.gpu_table.setRowCount(0)
        for gpu, state in states:
            self._append_gpu_row(gpu, checked=state == Qt.CheckState.Checked)
        self.gpu_table.blockSignals(False)
        self.gpu_table.selectRow(target)
        self._update_nav()

    def _request_all_gpus(self) -> None:
        if not self.plan:
            return
        vram = self.plan["model"].get("min_vram_gb", 0)
        self._more_button.setEnabled(False)
        token = self._plan_token
        self.ctx.call("gpu_types", {"secure_cloud": True, "min_vram": vram},
                      on_ok=lambda result: self._merge_gpus(token, result),
                      on_error=lambda error: self._gpu_more_failed(token, error))

    def _merge_gpus(self, token: int, result: object) -> None:
        if token != self._plan_token:
            return
        self._more_button.setEnabled(True)
        if not isinstance(result, list):
            self._gpu_hint.setText("The worker returned an unexpected GPU list.")
            return
        present = {self._row_gpu(r).get("id") for r in range(self.gpu_table.rowCount())}
        added = 0
        self.gpu_table.blockSignals(True)
        for gpu in result:
            if _valid_gpu(gpu) and gpu["id"] not in present:
                self._append_gpu_row(gpu, checked=False)
                present.add(gpu["id"])
                added += 1
        self.gpu_table.blockSignals(False)
        self.gpu_table.show()
        self._gpu_hint.setText(f"Added {added} more GPU type{'s' if added != 1 else ''}." if added
                               else "No other GPU types fit.")

    def _gpu_more_failed(self, token: int, error: object) -> None:
        if token == self._plan_token:
            self._more_button.setEnabled(True)
            message = error.get("message") if isinstance(error, dict) else str(error)
            self._gpu_hint.setText(fmt.scrub(str(message))[:120])

    def selected_gpu_ids(self) -> list[str]:
        """Checked GPU ids in table (fallback) order."""
        return [self._row_gpu(r)["id"] for r in self._checked_rows()]

    def _selected_gpus(self) -> list[dict]:
        return [self._row_gpu(r) for r in self._checked_rows()]

    # ----- step 2: network -------------------------------------------------------------

    def _build_network_step(self) -> QWidget:
        page = QWidget()
        page.setProperty("transparent", "true")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(widgets.label("How will you reach it?", "h2"))
        group = QButtonGroup(self)
        ts_card = Card(padding=18, spacing=8)
        self.ts_radio = QRadioButton("Tailscale (recommended)")
        self.ts_radio.setChecked(True)
        ts_card.body.addWidget(self.ts_radio)
        ts_card.body.addWidget(widgets.label("Private: only devices on your tailnet can reach the model. Nothing is "
                                             "exposed publicly.", "muted"))
        tag_row = QHBoxLayout()
        tag_row.addWidget(widgets.label("Device tag", wrap=False))
        self.tag_edit = QLineEdit(DEFAULT_TAG)
        self.tag_edit.setMaximumWidth(320)
        self.tag_edit.textChanged.connect(self._on_tag_changed)
        tag_row.addWidget(self.tag_edit)
        tag_row.addStretch(1)
        ts_card.body.addLayout(tag_row)
        ts_card.body.addWidget(widgets.label("Devices with this tag can be locked down in your tailnet policy.",
                                             "caption"))
        layout.addWidget(ts_card)
        self.policy_notice = Notice("info", "Checking your tailnet policy…")
        self._policy_snippet = widgets.label(POLICY_SNIPPET, "mono", selectable=True)
        self._policy_link = widgets.label("", rich=True)
        self.policy_notice.extra.addWidget(self._policy_snippet)
        self.policy_notice.extra.addWidget(self._policy_link)
        self._policy_snippet.hide()
        self._policy_link.hide()
        layout.addWidget(self.policy_notice)

        proxy_card = Card(padding=18, spacing=8)
        self.proxy_radio = QRadioButton("RunPod public proxy (no authentication — testing only)")
        proxy_card.body.addWidget(self.proxy_radio)
        self._proxy_warning = Notice("danger", "No authentication",
                                     "Anyone who learns the URL can use your model and run up your bill. Use only "
                                     "for a quick test, then terminate the pod.")
        proxy_card.body.addWidget(self._proxy_warning)
        layout.addWidget(proxy_card)
        layout.addStretch(1)
        group.addButton(self.ts_radio)
        group.addButton(self.proxy_radio)
        self.ts_radio.toggled.connect(self._on_network_changed)
        self._proxy_warning.hide()          # Tailscale is the default; go_to() syncs the rest
        self.policy_notice.hide()
        return page

    def _on_tag_changed(self, text: str) -> None:
        widgets.set_prop(self.tag_edit, "invalid", "false" if fmt.valid_ts_tag(text.strip()) else "true")
        self._update_nav()

    def _on_network_changed(self, *_args: object) -> None:
        tailscale = self.ts_radio.isChecked()
        self.tag_edit.setEnabled(tailscale)
        self._proxy_warning.setVisible(not tailscale)
        self.policy_notice.setVisible(tailscale and self._policy_checked_or_pending())
        if tailscale and self.steps.currentIndex() == 2:
            self._check_policy()
        self._update_nav()

    def _policy_checked_or_pending(self) -> bool:
        return self._policy_checked or self.ctx.is_running()

    def _check_policy(self) -> None:
        if self._policy_checked or not self.ts_radio.isChecked():
            return
        if not self.ctx.is_running():
            self.policy_notice.hide()
            return
        self._policy_checked = True
        self.policy_notice.set_kind("info")
        self.policy_notice.set_text("Checking your tailnet policy…")
        self.policy_notice.show()
        self.ctx.call("policy_check", on_ok=self.apply_policy, on_error=self._policy_failed)

    def apply_policy(self, result: object) -> None:
        """Show the policy warning/snippet from a `policy_check` result."""
        self._policy_checked = True
        if not isinstance(result, dict) or not isinstance(result.get("default_allow"), bool):
            self._policy_failed({"message": "unexpected reply"})
            return
        if result["default_allow"]:
            self.policy_notice.set_kind("warning")
            self.policy_notice.set_text("Your tailnet policy allows every device to reach every other device",
                                        "Anything on your tailnet could reach the model, and the pod could reach "
                                        "your devices. Add this to your tailnet policy:")
            self._policy_link.setText(f'<a href="https://login.tailscale.com/admin/acls/file" '
                                      f'style="color:{theme.color("accent2")}">Edit your policy ↗</a>')
            self._policy_snippet.show()
            self._policy_link.show()
        else:
            self.policy_notice.set_kind("success")
            self.policy_notice.set_text("Your tailnet policy restricts access",
                                        "Make sure it lets your devices reach tag:llm-starter on port 11434.")
            self._policy_snippet.hide()
            self._policy_link.hide()
        self.policy_notice.setVisible(self.ts_radio.isChecked())

    def _policy_failed(self, error: object) -> None:
        message = error.get("message") if isinstance(error, dict) else str(error)
        self.policy_notice.set_kind("info")
        self.policy_notice.set_text("Couldn't read your tailnet policy",
                                    f"({fmt.scrub(str(message))}). Make sure only your devices can reach "
                                    "tag:llm-starter.")
        self._policy_snippet.show()
        self._policy_link.hide()
        self.policy_notice.setVisible(self.ts_radio.isChecked())

    # ----- step 3: review --------------------------------------------------------------

    def _build_review_step(self) -> QWidget:
        page = QWidget()
        page.setProperty("transparent", "true")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(widgets.label("Review and deploy", "h2"))
        card = Card(padding=24, spacing=14)
        self._review_grid = QGridLayout()
        self._review_grid.setHorizontalSpacing(28)
        self._review_grid.setVerticalSpacing(14)
        self._review_values: dict[str, QLabel] = {}
        for row, name in enumerate(("Model", "GPUs", "Price", "Storage", "Network")):
            self._review_grid.addWidget(widgets.label(name, "muted", wrap=False), row, 0, Qt.AlignmentFlag.AlignTop)
            value = widgets.label("", "body", selectable=True)
            self._review_grid.addWidget(value, row, 1)
            self._review_values[name] = value
        self._review_grid.setColumnStretch(1, 1)
        card.body.addLayout(self._review_grid)
        layout.addWidget(card)
        layout.addWidget(Notice("info", "Billing starts when the pod is created",
                                "It continues until you stop or terminate it in My Pods. Auto-stop (Settings) can "
                                "stop starter pods that run too long while this console is open."))
        layout.addStretch(1)
        return page

    def _price_text(self) -> tuple[str, str]:
        gpus = self._selected_gpus()
        if not gpus:
            return "—", ""
        first = fmt.money(gpus[0]["price"])
        top = max(g["price"] for g in gpus)
        note = f" (up to {fmt.money(top)} if a fallback GPU is used)" if top > gpus[0]["price"] else ""
        return first, note

    def _fill_review(self) -> None:
        model = self.selected_model() or {}
        self._review_values["Model"].setText(f"{model.get('name', '—')}  ·  {model.get('tag', '')}")
        lines = [f"{i}. {g.get('displayName') or g['id']} — {fmt.money(g['price'])}"
                 for i, g in enumerate(self._selected_gpus(), start=1)]
        self._review_values["GPUs"].setText("\n".join(lines) or "—")
        first, note = self._price_text()
        self._review_values["Price"].setText(first + note)
        self._review_values["Storage"].setText(f"{self.volume_spin.value()} GB volume + {self.disk_spin.value()} GB "
                                               "container disk")
        network = self._review_values["Network"]
        if self.ts_radio.isChecked():
            network.setText(f"Tailscale · {self.tag_edit.text().strip()}")
            network.setStyleSheet("")
        else:
            network.setText("RunPod public proxy — no authentication")
            network.setStyleSheet(f"color: {theme.color('danger')}; font-weight: 600;")
        self.deploy_button.setText(f"Deploy · {first}")

    def deploy_params(self) -> dict:
        """The `deploy` request params for the current wizard state."""
        tailscale = self.ts_radio.isChecked()
        return {"model": self._model_tag, "gpu_ids": self.selected_gpu_ids(), "volume_gb": int(self.volume_spin.value()),
                "container_disk_gb": int(self.disk_spin.value()), "tailscale": tailscale,
                "tag": self.tag_edit.text().strip() if tailscale else None}

    # ----- footer + navigation ---------------------------------------------------------

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        self.prev_button = widgets.button("Back", None, "back")
        self.prev_button.clicked.connect(lambda: self.go_to(self.steps.currentIndex() - 1))
        self._price_caption = widgets.label("", "muted", wrap=False)
        self.next_button = widgets.button("Next", "primary", "arrow-right")
        self.next_button.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.next_button.clicked.connect(lambda: self.go_to(self.steps.currentIndex() + 1))
        self.deploy_button = widgets.button("Deploy", "hero", "rocket")
        self.deploy_button.clicked.connect(self.start_deploy)
        row.addWidget(self.prev_button)
        row.addStretch(1)
        row.addWidget(self._price_caption)
        row.addWidget(self.next_button)
        row.addWidget(self.deploy_button)
        return row

    def go_to(self, step: int) -> None:
        """Show wizard step 0–3 or the progress view (4)."""
        step = max(0, min(4, step))
        self.steps.setCurrentIndex(step)
        self.stepper.setVisible(step < 4)
        self.stepper.set_current(min(step, 3))
        if step == 1 and self.plan is None:
            self._request_plan()
        if step == 2:
            self._on_network_changed()
            self._check_policy()
        if step == 3:
            self._fill_review()
        self._update_nav()

    def _step_valid(self, step: int) -> bool:
        if step == 0:
            return bool(self._model_tag)
        if step == 1:
            return bool(self.plan) and bool(self._checked_rows())
        if step == 2:
            return self.proxy_radio.isChecked() or fmt.valid_ts_tag(self.tag_edit.text().strip())
        return True

    def _update_nav(self) -> None:
        step = self.steps.currentIndex()
        wizard = step < 4
        self.prev_button.setVisible(wizard and step > 0)
        self.next_button.setVisible(wizard and step < 3)
        self.deploy_button.setVisible(step == 3)
        self.next_button.setEnabled(self._step_valid(step))
        self.deploy_button.setEnabled(not self._deploying and all(self._step_valid(i) for i in range(3)))
        first, _note = self._price_text() if self.plan else ("", "")
        self._price_caption.setText(f"{first} for the first choice" if wizard and step in (1, 2) and first != "—"
                                    and first else "")

    # ----- deploy ----------------------------------------------------------------------

    def start_deploy(self) -> None:
        """Confirm the spend, then send `deploy` and switch to the progress view."""
        if self._deploying or not all(self._step_valid(i) for i in range(3)):
            return
        model = self.selected_model() or {}
        gpus = self._selected_gpus()
        first, note = self._price_text()
        text = (f"Deploy {model.get('name', self._model_tag)} on {gpus[0].get('displayName') or gpus[0]['id']}? "
                f"The pod bills about {first} until you stop or terminate it{note}. Its {self.volume_spin.value()} GB "
                "volume also bills while the pod exists.")
        if not widgets.confirm(self, "Start billing?", text, ok_text="Deploy"):
            return
        params = self.deploy_params()
        self._deploying = True
        self.go_to(4)
        self.progress.start(model=params["model"], tailscale=params["tailscale"], gpu_ids=params["gpu_ids"])
        self.deploy_id = self.ctx.deploy(params, on_ok=self._deploy_ok, on_error=self._deploy_error,
                                         on_event=self.progress.handle_event)
        if self.deploy_id != -1:
            self.progress.set_deploy_id(self.deploy_id)

    def _deploy_ok(self, result: dict) -> None:
        self._deploying = False
        self.progress.handle_result(result)

    def _deploy_error(self, error: dict) -> None:
        self._deploying = False
        self.progress.handle_error(error)

    def _wire_progress(self) -> None:
        self.progress.cancel_requested.connect(self._cancel)
        self.progress.chat_requested.connect(self.chat_requested.emit)
        self.progress.open_pods_requested.connect(lambda: self.open_requested.emit("pods"))
        self.progress.open_credentials_requested.connect(lambda: self.open_requested.emit("credentials"))
        self.progress.choose_gpus_requested.connect(self._choose_other_gpus)
        self.progress.retry_requested.connect(lambda: self.go_to(3))
        self.progress.restart_requested.connect(lambda: self.go_to(0))

    def _cancel(self) -> None:
        if self.deploy_id is None or self.deploy_id < 0:
            return
        if widgets.confirm(self, "Cancel the deploy?", "The worker stops the deploy and cleans up: it terminates "
                           "the pod (if one was created) and removes its tailnet device.",
                           ok_text="Cancel deploy", danger=True):
            self.ctx.cancel_deploy(self.deploy_id, on_error=lambda error: widgets.show_error(self, "Cancel failed",
                                                                                              error))
            self.progress.set_cancelling()

    def _choose_other_gpus(self) -> None:
        self._invalidate_plan()
        self.go_to(1)

    def _on_worker_state(self, state: str) -> None:
        if state == "running":
            self._policy_checked = False
            if self.steps.currentIndex() == 1 and self.plan is None:
                self._request_plan()
        self._update_nav()

    def refresh_theme(self) -> None:
        """Re-render custom colors."""
        super().refresh_theme()
        self.stepper.set_current(min(self.steps.currentIndex(), 3))
        self.progress.refresh_theme()
        if self.steps.currentIndex() == 3:
            self._fill_review()
