"""Credentials: account notices, where keys live (cred-broker / OS keyring / env) and the worker."""
from __future__ import annotations

import html
import os
import shlex
import shutil

from PySide6.QtCore import QProcess, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QRadioButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import creds
from . import format as fmt
from . import icons, tasks, theme, widgets
from .widgets import Card, Notice, Page, Pill, Spinner

NAMES = {"runpod": "RunPod", "tailscale": "Tailscale", "docker": "Docker Hub"}
_ICONS = {"runpod": "server", "tailscale": "network", "docker": "chip"}
BACKEND_LABELS = {"cred-broker": "cred-broker (recommended)", "keyring": "OS keyring",
                  "env": "Environment variables (advanced)"}
_EXISTING_CAPTION = "Already installed somewhere else? Choose its src/cred.ts (or a script that runs it)."


def _tilde(path: str) -> str:
    home = os.path.expanduser("~")
    if home and home != os.sep and (path == home or path.startswith(home + os.sep)):
        return "~" + path[len(home):]
    return path


def _keyring_usable() -> bool:
    """creds.keyring_available() checks only the class name, which is "Keyring" for the fail backend
    too, so the backend's module is checked as well (runs in a thread: keyring talks to the OS over IPC)."""
    if not creds.keyring_available():
        return False
    import keyring
    return "fail" not in type(keyring.get_keyring()).__module__.lower()


class CredentialsPage(Page):
    """Onboarding for RunPod/Tailscale keys; starts and checks the worker."""

    key = "credentials"
    title = "Credentials"
    open_requested = Signal(str)

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self._install_process: QProcess | None = None
        self._install_queue: list[list[str]] = []
        self._checking = False
        self._broker_entries: dict = {}
        self._broker_command: list[str] | None = None
        self._broker_listed: dict = {}
        self._broker_error: str | None = None
        self._broker_generation = 0
        self._choice_generation = 0
        self._missing_broker_text = ""
        self._manifest_check: list[str] = []
        self.body.addWidget(widgets.label("Connect your accounts", "h1"))
        self.body.addWidget(widgets.label("You need an account and an API key at RunPod and Tailscale. Docker Hub is "
                                          "optional — only for your own private images.", "muted"))
        self.body.addWidget(self._build_services())
        self.body.addWidget(self._build_backend())
        self.body.addWidget(self._build_worker())
        ctx.hello.connect(self._on_hello)
        ctx.worker_state_changed.connect(self._on_worker_state)
        ctx.notify.connect(self._on_notify)
        QGuiApplication.instance().applicationStateChanged.connect(self._on_app_state)
        self._last_danger = ""
        self._on_worker_state(ctx.worker_state)
        self.refresh()

    # ----- services card ---------------------------------------------------------------

    def _build_services(self) -> Card:
        card = Card()
        card.body.addWidget(widgets.label("Accounts you need", "h3"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self._service_icons: list[tuple[QLabel, str]] = []
        self._signup_links: list[tuple[QLabel, str]] = []
        for row, (name, info) in enumerate(creds.CREDENTIALS.items()):
            icon = QLabel()
            icon.setFixedSize(22, 22)
            self._service_icons.append((icon, name))
            grid.addWidget(icon, row, 0)
            grid.addWidget(widgets.label(NAMES[name], "h3", wrap=False), row, 1)
            grid.addWidget(widgets.label(info[3], "muted"), row, 2)
            grid.addWidget(Pill("Required" if info[4] else "Optional", "accent" if info[4] else "neutral"), row, 3)
            link = widgets.label("", rich=True, wrap=False)
            self._signup_links.append((link, info[5]))
            grid.addWidget(link, row, 4)
        grid.setColumnStretch(2, 1)
        card.body.addLayout(grid)
        card.body.addWidget(Notice("success", "Stored on this computer only",
                                   "Keys are kept encrypted by cred-broker or in your OS keyring and are sent only to "
                                   "the service they belong to. A separate worker process uses them; the console "
                                   "never stores, shows or logs a key (with the OS keyring it hands what you paste "
                                   "straight to the keyring)."))
        return card

    # ----- backend card ----------------------------------------------------------------

    def _build_backend(self) -> Card:
        card = Card()
        card.body.addWidget(widgets.label("Where to keep your keys", "h3"))
        row = QHBoxLayout()
        row.setSpacing(24)
        group = QButtonGroup(self)
        self.backend_buttons: dict[str, QRadioButton] = {}
        for name, text in BACKEND_LABELS.items():
            radio = QRadioButton(text)
            group.addButton(radio)
            row.addWidget(radio)
            self.backend_buttons[name] = radio
        row.addStretch(1)
        refresh = widgets.button("Refresh", "ghost", "refresh")
        refresh.clicked.connect(self.refresh)
        row.addWidget(refresh)
        card.body.addLayout(row)
        self._panels = QStackedWidget()
        self._panels.addWidget(self._build_broker_panel())
        self._panels.addWidget(self._build_keyring_panel())
        self._panels.addWidget(self._build_env_panel())
        card.body.addWidget(self._panels)
        self.backend_buttons[self.ctx.backend].setChecked(True)
        self._panels.setCurrentIndex(list(BACKEND_LABELS).index(self.ctx.backend))
        for name, radio in self.backend_buttons.items():
            radio.toggled.connect(lambda on, n=name: on and self._select_backend(n))
        return card

    def _select_backend(self, name: str) -> None:
        self.ctx.set_backend(name)
        self._panels.setCurrentIndex(list(BACKEND_LABELS).index(name))
        self.refresh()

    def _build_broker_panel(self) -> QWidget:
        panel = QWidget()
        panel.setProperty("transparent", "true")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(10)
        # Not installed
        self._broker_missing = QWidget()
        self._broker_missing.setProperty("transparent", "true")
        missing = QVBoxLayout(self._broker_missing)
        missing.setContentsMargins(0, 0, 0, 0)
        missing.setSpacing(8)
        missing.addWidget(widgets.label("cred-broker wasn't found. Install runs:", "muted"))
        for command in creds.install_commands():
            missing.addWidget(widgets.label(shlex.join(command), "mono", selectable=True))
        install_row = QHBoxLayout()
        self.install_button = widgets.button("Install cred-broker", "primary", "download")
        self.install_button.clicked.connect(self._install)
        install_row.addWidget(self.install_button)
        self._install_status = widgets.label("", "caption")
        install_row.addWidget(self._install_status, 1)
        missing.addLayout(install_row)
        self.install_log = QPlainTextEdit()
        self.install_log.setReadOnly(True)
        self.install_log.setMaximumHeight(180)
        self.install_log.hide()
        missing.addWidget(self.install_log)
        existing_row = QHBoxLayout()
        self.existing_button = widgets.button("Use my existing cred-broker…", None, "link")
        self.existing_button.clicked.connect(self._choose_broker)
        existing_row.addWidget(self.existing_button)
        self._existing_status = widgets.label(_EXISTING_CAPTION, "caption")
        existing_row.addWidget(self._existing_status, 1)
        self.forget_broker_button = widgets.button("Forget it", "ghost")
        self.forget_broker_button.clicked.connect(self._forget_broker)
        self.forget_broker_button.hide()
        existing_row.addWidget(self.forget_broker_button)
        missing.addLayout(existing_row)
        layout.addWidget(self._broker_missing)
        # Installed
        self._broker_ready = QWidget()
        self._broker_ready.setProperty("transparent", "true")
        ready = QVBoxLayout(self._broker_ready)
        ready.setContentsMargins(0, 0, 0, 0)
        ready.setSpacing(10)
        using_row = QHBoxLayout()
        self._broker_using = widgets.label("", "caption", selectable=True)
        using_row.addWidget(self._broker_using, 1)
        self.change_broker_button = widgets.button("Change…", "ghost")
        self.change_broker_button.clicked.connect(self._choose_broker)
        using_row.addWidget(self.change_broker_button)
        ready.addLayout(using_row)
        manifest_row = QHBoxLayout()
        self.manifest_button = widgets.button("Add missing entries to the manifest")
        self.manifest_button.clicked.connect(lambda: self._add_manifest())
        self.manifest_button.hide()             # shown once `cred list` shows an entry is missing
        manifest_row.addWidget(self.manifest_button)
        self._manifest_status = widgets.label("", "caption")
        manifest_row.addWidget(self._manifest_status, 1)
        ready.addLayout(manifest_row)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        self.broker_pills: dict[str, Pill] = {}
        self.set_buttons: dict[str, QPushButton] = {}
        self.entry_labels: dict[str, QLabel] = {}
        for row, name in enumerate(creds.CREDENTIALS):
            grid.addWidget(widgets.label(NAMES[name], wrap=False), row, 0)
            pill = Pill("Checking…", "neutral")
            self.broker_pills[name] = pill
            grid.addWidget(pill, row, 1)
            entry = widgets.label("", "caption", wrap=False)
            self.entry_labels[name] = entry
            grid.addWidget(entry, row, 2)
            button = widgets.button("Set…")
            button.clicked.connect(lambda _c=False, n=name: self._set_with_broker(n))
            self.set_buttons[name] = button
            grid.addWidget(button, row, 3)
        grid.setColumnStretch(4, 1)
        ready.addLayout(grid)
        self._broker_hint = widgets.label("", "caption")
        ready.addWidget(self._broker_hint)
        layout.addWidget(self._broker_ready)
        return panel

    def _build_keyring_panel(self) -> QWidget:
        panel = QWidget()
        panel.setProperty("transparent", "true")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(10)
        self._keyring_notice = Notice("warning", "No OS keyring is available on this system",
                                      "Use cred-broker, or set environment variables.")
        self._keyring_notice.hide()
        layout.addWidget(self._keyring_notice)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self.key_fields: dict[str, QLineEdit] = {}
        self.save_buttons: dict[str, QPushButton] = {}
        self.keyring_pills: dict[str, Pill] = {}
        for row, name in enumerate(creds.CREDENTIALS):
            grid.addWidget(widgets.label(NAMES[name], wrap=False), row, 0)
            pill = Pill("Checking…", "neutral")
            self.keyring_pills[name] = pill
            grid.addWidget(pill, row, 1)
            field = QLineEdit()
            field.setEchoMode(QLineEdit.EchoMode.Password)
            field.setPlaceholderText(f"Paste your {NAMES[name]} API key")
            field.setClearButtonEnabled(True)
            field.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            field.returnPressed.connect(lambda n=name: self._save_keyring(n))
            self.key_fields[name] = field
            grid.addWidget(field, row, 2)
            save = widgets.button("Save")
            save.clicked.connect(lambda _c=False, n=name: self._save_keyring(n))
            self.save_buttons[name] = save
            grid.addWidget(save, row, 3)
        grid.setColumnStretch(2, 1)
        layout.addLayout(grid)
        self._keyring_status = widgets.label("", "caption")
        layout.addWidget(self._keyring_status)
        return panel

    def _build_env_panel(self) -> QWidget:
        panel = QWidget()
        panel.setProperty("transparent", "true")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(widgets.label("The worker inherits RUNPOD_API_KEY and TS_API_KEY (or TS_OAUTH_CLIENT_ID + "
                                       "TS_OAUTH_CLIENT_SECRET) from the environment this console was started in.",
                                       "muted"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        self._env_pills: dict[str, Pill] = {}
        for row, var in enumerate(("RUNPOD_API_KEY", "TS_API_KEY", "TS_OAUTH_CLIENT_ID", "TS_OAUTH_CLIENT_SECRET",
                                   "DOCKER_TOKEN")):
            grid.addWidget(widgets.label(var, wrap=False), row, 0)
            pill = Pill("Missing", "neutral")
            self._env_pills[var] = pill
            grid.addWidget(pill, row, 1)
        grid.setColumnStretch(2, 1)
        layout.addLayout(grid)
        return panel

    # ----- worker card -----------------------------------------------------------------

    def _build_worker(self) -> Card:
        card = Card()
        head = QHBoxLayout()
        text = QVBoxLayout()
        text.addWidget(widgets.label("Worker", "h3"))
        text.addWidget(widgets.label("The worker is a separate process that holds your keys for API calls. It starts "
                                     "with the storage chosen above.", "muted"))
        head.addLayout(text, 1)
        self._worker_spinner = Spinner(20)
        head.addWidget(self._worker_spinner)
        self.start_button = widgets.button("Start worker", "primary", "play")
        self.start_button.clicked.connect(self._start_worker)
        head.addWidget(self.start_button, 0, Qt.AlignmentFlag.AlignTop)
        card.body.addLayout(head)
        self._missing_notice = Notice("warning", "")
        self._missing_notice.hide()
        card.body.addWidget(self._missing_notice)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self.service_pills: dict[str, Pill] = {}
        self.service_details: dict[str, QLabel] = {}
        for row, name in enumerate(("runpod", "tailscale")):
            grid.addWidget(widgets.label(NAMES[name], "h3", wrap=False), row, 0)
            pill = Pill("Not checked", "neutral")
            self.service_pills[name] = pill
            grid.addWidget(pill, row, 1)
            detail = widgets.label("", "muted", selectable=True)
            self.service_details[name] = detail
            grid.addWidget(detail, row, 2)
        grid.setColumnStretch(2, 1)
        card.body.addLayout(grid)
        self._ts_tip = widgets.label("Tip: an OAuth client scoped to auth_keys + devices:core is safer than an API key.",
                                     "caption")
        self._ts_tip.hide()
        card.body.addWidget(self._ts_tip)
        return card

    def _start_worker(self) -> None:
        force = False
        if self.ctx.active_deploys:
            if not widgets.confirm(self, "Restart the worker?", "Restarting the worker cancels the running deploy (it "
                                   "will be cleaned up). Restart anyway?", ok_text="Restart worker", danger=True):
                return
            force = True
        for name in self.service_pills:
            self.service_pills[name].set_state("Not checked", "neutral")
            self.service_details[name].clear()
        self._missing_notice.hide()
        self.ctx.start_worker(force=force)

    def _on_worker_state(self, state: str) -> None:
        self.start_button.setText("Restart worker" if state in ("running", "starting") else "Start worker")
        if state == "starting":
            self._worker_spinner.start()
        elif not self._checking:
            self._worker_spinner.stop()
        if state == "failed":
            detail = self._last_danger or self.ctx.stderr_tail() or "The worker could not start."
            for name in self.service_pills:
                self.service_pills[name].set_state("Worker failed", "bad")
                self.service_details[name].setText(fmt.scrub(detail)[:300])

    def _on_notify(self, kind: str, text: str) -> None:
        if kind == "danger":
            self._last_danger = text

    def _on_hello(self, data: dict) -> None:
        missing = [NAMES[k] for k in ("runpod", "tailscale") if not data.get(k)]
        if missing:
            joined = " and ".join(missing)
            self._missing_notice.set_text(f"The worker started without a {joined} key",
                                          "Store it above, then restart the worker.")
            self._missing_notice.show()
        else:
            self._missing_notice.hide()
        self._checking = True
        self._worker_spinner.start()
        self.ctx.call("check_credentials", on_ok=self._on_check, on_error=self._on_check_error)

    def _on_check(self, result: object) -> None:
        self._checking = False
        self._worker_spinner.stop()
        if not isinstance(result, dict):
            self._on_check_error({"message": "The worker returned an unexpected credential check."})
            return
        for name in ("runpod", "tailscale"):
            entry = result.get(name)
            if not isinstance(entry, dict) or not isinstance(entry.get("ok"), bool):
                self.service_pills[name].set_state("Unknown", "warn")
                self.service_details[name].setText("No result from the worker.")
                continue
            self.service_pills[name].set_state("Working" if entry["ok"] else "Failed", "ok" if entry["ok"] else "bad")
            self.service_details[name].setText(fmt.scrub(str(entry.get("detail") or "")))
        tailscale = result.get("tailscale")
        self._ts_tip.setVisible(isinstance(tailscale, dict) and tailscale.get("ok") is False)

    def _on_check_error(self, error: object) -> None:
        self._checking = False
        self._worker_spinner.stop()
        message = error.get("message") if isinstance(error, dict) else str(error)
        for name in ("runpod", "tailscale"):
            self.service_pills[name].set_state("Failed", "bad")
            self.service_details[name].setText(fmt.scrub(str(message)))

    # ----- refresh ---------------------------------------------------------------------

    def refresh(self) -> None:
        """Re-check the broker (found locally; its entries via `cred list` in a thread), keyring status
        (thread) and env presence."""
        installed = creds.broker_installed(self.ctx.broker_path)
        self._broker_missing.setVisible(not installed)
        self._broker_ready.setVisible(installed)
        missing_choice = bool(self.ctx.broker_path and not installed)
        self.forget_broker_button.setVisible(missing_choice)
        if missing_choice:
            self._missing_broker_text = (f"The cred-broker you chose can't be run: {_tilde(self.ctx.broker_path)}. "
                                         "Choose it again, or forget it to search for one.")
            self._existing_status.setText(self._missing_broker_text)
        elif self._missing_broker_text:
            if self._existing_status.text() == self._missing_broker_text:
                self._existing_status.setText(_EXISTING_CAPTION)
            self._missing_broker_text = ""
        if installed and self.ctx.backend == "cred-broker":
            self._refresh_broker()
        else:
            self._broker_generation += 1
            self._broker_command = None
            self._broker_listed = {}
            self._broker_entries = {}
            self._manifest_check = []
        for var, pill in self._env_pills.items():
            present = bool(os.environ.get(var))
            pill.set_state("Present" if present else "Missing", "ok" if present else "neutral")
        if self.ctx.backend == "keyring":
            self._refresh_keyring()

    def _refresh_broker(self) -> None:
        self._broker_generation += 1
        generation, path = self._broker_generation, self.ctx.broker_path
        tasks.run_in_thread(lambda: creds.broker_state(path),
                            lambda state: self._on_broker_state(generation, state),
                            lambda _message: self._on_broker_state(generation, {"command": None,
                                                                               "error": "Couldn't check cred-broker.",
                                                                               "entries": {}}),
                            parent=self)

    def _on_broker_state(self, generation: int, state: dict) -> None:
        if generation != self._broker_generation:
            return          # a newer check is running
        command = state.get("command")
        if command:
            script = _tilde(command[-1])
            self._broker_using.setText(f"Using cred-broker at {script}")
        entries = state.get("entries") or {}
        self._broker_entries = entries
        error = state.get("error")
        self._broker_command = command if not error else None
        self._broker_listed = state.get("listed") or {}
        for name, pill in self.broker_pills.items():
            info = entries.get(name) or {}
            stored, entry = bool(info.get("stored")), info.get("entry")
            required = creds.CREDENTIALS[name][4]
            if error:
                pill.set_state("Unknown", "neutral")
            else:
                pill.set_state("Stored" if stored else "Not set", "ok" if stored else ("bad" if required else "neutral"))
            self.entry_labels[name].setText(f"from {entry}" if entry and entry != name else "")
        unmatched = [name for name in creds.CREDENTIALS if not (entries.get(name) or {}).get("entry")]
        # The big button is for what a deploy needs; an optional credential gets "Add entry…" on its row.
        self.manifest_button.setVisible(not error and any(creds.CREDENTIALS[n][4] for n in unmatched))
        for name, button in self.set_buttons.items():
            button.setText("Add entry…" if not error and name in unmatched else "Set…")
        if error:
            self._broker_hint.setText(error)
        elif self._broker_error and self._broker_hint.text() == self._broker_error:
            self._broker_hint.setText("")
        self._broker_error = error
        if self._manifest_check:
            still = [name for name in self._manifest_check if name in unmatched]
            self._manifest_check = []
            if still and not error:
                self._manifest_elsewhere(still)

    def _refresh_keyring(self) -> None:
        def probe() -> tuple[bool, dict]:
            usable = _keyring_usable()
            return usable, (creds.keyring_status() if usable else {})
        tasks.run_in_thread(probe, self._on_keyring_status, self._on_keyring_error, parent=self)

    def _on_keyring_status(self, value: tuple[bool, dict]) -> None:
        usable, status = value
        self._keyring_notice.setVisible(not usable)
        for name, pill in self.keyring_pills.items():
            stored = bool(status.get(name))
            pill.set_state("Stored" if stored else "Not set", "ok" if stored else "neutral")
            self.key_fields[name].setEnabled(usable)
            self.save_buttons[name].setEnabled(usable)

    def _on_keyring_error(self, message: str) -> None:
        self._keyring_notice.set_text("The OS keyring couldn't be read", message)
        self._keyring_notice.show()

    def on_show(self) -> None:
        """Re-check status whenever the page is shown."""
        self.refresh()

    def _on_app_state(self, state: Qt.ApplicationState) -> None:
        if state == Qt.ApplicationState.ApplicationActive and self.isVisible():
            self.refresh()

    # ----- actions ---------------------------------------------------------------------

    def _install(self) -> None:
        missing = [tool for tool in ("git", "bun") if shutil.which(tool) is None]
        if missing:
            where = {"git": "git-scm.com", "bun": "bun.sh"}
            self._install_status.setText("Missing: " + ", ".join(f"{t} (get it from {where[t]})" for t in missing))
            return
        self._install_queue = [list(c) for c in creds.install_commands()]
        self.install_button.setEnabled(False)
        self.install_log.clear()
        self.install_log.show()
        self._run_next_install()

    def _run_next_install(self) -> None:
        if not self._install_queue:
            self._install_status.setText("cred-broker installed.")
            self.install_button.setEnabled(True)
            self._choice_generation += 1
            self.ctx.set_broker_path(None)
            self.refresh()
            return
        command = self._install_queue.pop(0)
        self.install_log.appendPlainText(f"$ {shlex.join(command)}")
        process = QProcess(self)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(
            lambda: self.install_log.appendPlainText(fmt.scrub(bytes(process.readAllStandardOutput()).decode(
                "utf-8", "replace").rstrip())))
        process.finished.connect(lambda code, status, c=command: self._install_step_done(process, c, code, status))
        process.errorOccurred.connect(lambda err, c=command: self._install_failed(process, c, err.name))
        self._install_process = process
        process.start(command[0], command[1:])

    def _install_step_done(self, process: QProcess, command: list[str], code: int, status: QProcess.ExitStatus) -> None:
        process.deleteLater()
        if code != 0 or status != QProcess.ExitStatus.NormalExit:
            self._install_failed(process, command, f"exit code {code}")
            return
        self._run_next_install()

    def _install_failed(self, process: QProcess, command: list[str], reason: str) -> None:
        if not self.install_button.isEnabled() or self._install_queue:
            self._install_queue = []
            self._install_status.setText(f"Failed: {shlex.join(command)} ({reason})")
            self.install_button.setEnabled(True)

    def _add_manifest(self, only: list[str] | None = None) -> None:
        missing = [name for name in creds.CREDENTIALS if not (self._broker_entries.get(name) or {}).get("entry")
                   and (only is None or name in only)]
        taken = [name for name in missing if name in self._broker_listed]
        names = [name for name in missing if name not in taken]
        conflicts = [f"{name} in your manifest sets ${self._broker_listed[name]['env']}, "
                     f"not ${creds.CREDENTIALS[name][0]}, so it wasn't added. Rename or fix that entry."
                     for name in taken]
        self._manifest_check = []
        if not names:
            self._manifest_status.setText(" ".join(conflicts))
            return
        try:
            added = creds.add_manifest_entries(names=names)
        except OSError as error:
            widgets.show_error(self, "Couldn't update the manifest", f"{type(error).__name__}: {error}")
            return
        status = "Added: " + ", ".join(added) if added else f"Already in {creds.manifest_path()}: {', '.join(names)}"
        self._manifest_status.setText(" ".join([status, *conflicts]))
        # Confirm the broker now lists them; a broker with its own manifest location won't.
        self._manifest_check = names
        self.refresh()

    def _manifest_elsewhere(self, names: list[str]) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Your cred-broker uses another manifest")
        box.setIcon(QMessageBox.Icon.Information)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"{creds.manifest_path()} has entries for {', '.join(names)}, but your cred-broker doesn't list "
                    "them, so it reads its manifest from somewhere else. Add the entries under Details to that "
                    "manifest, then click Refresh.")
        box.setDetailedText("".join("\n" + creds.manifest_entry(name) for name in names).lstrip("\n"))
        box.exec()
        self._manifest_status.setText(self._manifest_status.text() +
                                      " Add the entries to your cred-broker's own manifest.")

    def _forget_broker(self) -> None:
        self._choice_generation += 1
        self.ctx.set_broker_path(None)
        self.refresh()

    def _choose_broker(self) -> None:
        start = os.path.dirname(self.ctx.broker_path or "") or os.path.expanduser("~")
        path, _filter = QFileDialog.getOpenFileName(self, "Choose your cred-broker", start,
                                                    "cred-broker (*.ts *.js);;All files (*)")
        if not path:
            return
        self._choice_generation += 1
        generation = self._choice_generation
        if creds.command_for_path(path) is None:
            self._broker_rejected(generation, "That file can't be run: choose cred-broker's src/cred.ts (bun runs it) "
                                              "or an executable script.")
            return
        self._existing_status.setText("Checking…")
        self._broker_hint.setText("")
        tasks.run_in_thread(lambda: creds.broker_state(path),
                            lambda state: self._broker_chosen(generation, path, state),
                            lambda _message: self._broker_rejected(generation, "Couldn't check cred-broker."), parent=self)

    def _broker_chosen(self, generation: int, path: str, state: dict) -> None:
        if generation != self._choice_generation:
            return
        if state.get("error") or state.get("command") is None:
            self._broker_rejected(generation, state.get("error") or "That isn't a cred-broker.")
            return
        self.ctx.set_broker_path(path)
        self._existing_status.setText("")
        self.refresh()

    def _broker_rejected(self, generation: int, message: str) -> None:
        if generation != self._choice_generation:
            return
        self._existing_status.setText(message)
        self._broker_hint.setText(message)

    def _set_with_broker(self, name: str) -> None:
        if self._broker_entries and not (self._broker_entries.get(name) or {}).get("entry"):
            self._add_manifest([name])          # no entry yet: `cred set` would refuse the name
            return
        url = creds.CREDENTIALS[name][5]
        box = QMessageBox(self)
        box.setWindowTitle(f"Set your {NAMES[name]} key")
        box.setIcon(QMessageBox.Icon.Information)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"A terminal window will open and ask for your {NAMES[name]} key. Paste it there — it is encrypted "
                    f"with your GPG key by cred-broker and never passes through this app.\n\nCreate the key at {url} "
                    "first if you haven't.")
        box.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Ok:
            return
        entry = (self._broker_entries.get(name) or {}).get("entry")
        line = creds.set_command_line(name, entry, self._broker_command or creds.broker_command(self.ctx.broker_path))
        argv = creds.terminal_command(line)
        if argv is None:
            manual = QMessageBox(self)
            manual.setWindowTitle("Run this in a terminal")
            manual.setTextFormat(Qt.TextFormat.PlainText)
            manual.setText("No terminal emulator was found. Run this command in a terminal, then come back:")
            manual.setDetailedText(line)
            manual.exec()
            return
        if not QProcess.startDetached(argv[0], argv[1:]):
            widgets.show_error(self, "Couldn't open a terminal", f"Failed to start {argv[0]}.")
            return
        self._broker_hint.setText("When you're done in the terminal, come back here — the status refreshes "
                                  "automatically.")

    def _save_keyring(self, name: str) -> None:
        field = self.key_fields[name]
        value = field.text()
        field.clear()
        if not value.strip():
            self._keyring_status.setText("Paste a key first.")
            return
        self.save_buttons[name].setEnabled(False)
        self._keyring_status.setText(f"Saving the {NAMES[name]} key…")

        def store(secret: str = value) -> None:
            creds.keyring_set(name, secret)

        def failed(message: str, secret: str = value) -> None:
            self.save_buttons[name].setEnabled(True)
            self._keyring_status.setText("Couldn't save: " + fmt.scrub(message.replace(secret, "•••")) if secret
                                         else "Couldn't save.")

        del value
        tasks.run_in_thread(store, lambda _r: self._keyring_saved(name), failed, parent=self)

    def _keyring_saved(self, name: str) -> None:
        self.save_buttons[name].setEnabled(True)
        self.keyring_pills[name].set_state("Stored", "ok")
        self._keyring_status.setText(f"Saved the {NAMES[name]} key to your OS keyring. Restart the worker to use it.")

    def refresh_theme(self) -> None:
        """Re-render icons and link colors."""
        super().refresh_theme()
        dpr = self.devicePixelRatioF()
        for icon, name in self._service_icons:
            icon.setPixmap(icons.pixmap(_ICONS[name], 22, theme.color("accent"), dpr))
        for link, url in self._signup_links:
            link.setText(f'<a href="{html.escape(url)}" style="color:{theme.color("accent2")}; '
                         f'text-decoration:none;">Create an API key ↗</a>')

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        """Make sure icons render at the real device pixel ratio."""
        super().showEvent(event)
        self.refresh_theme()
