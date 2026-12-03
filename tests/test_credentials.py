"""CredentialsPage: the keyring field never echoes the secret; worker checks fill the pills."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import support

from PySide6.QtWidgets import QLabel, QLineEdit, QPlainTextEdit, QTextEdit

from llmstarter import creds

SECRET = "rpa_TESTSECRET_value-123-not-real"
EXISTING = {"command": ["/opt/cred"], "error": None,
            "entries": {"runpod": {"entry": "runpod_rest", "stored": True},
                        "tailscale": {"entry": "tailscale", "stored": True},
                        "docker": {"entry": None, "stored": False}}}


class CredentialsPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def make_page(self, installed: bool = False, state: dict | None = None):
        from llmstarter.ui.credentials import CredentialsPage
        empty = {"command": ["/opt/cred"] if installed else None, "error": None,
                 "entries": {n: {"entry": None, "stored": False} for n in creds.CREDENTIALS}}
        patches = [mock.patch.object(creds, "broker_installed", return_value=installed),
                   mock.patch.object(creds, "broker_state", return_value=state or empty)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        ctx = support.make_context()
        page = CredentialsPage(ctx)
        page.resize(1200, 1000)
        page.show()
        self.addCleanup(page.close)
        return ctx, page

    def all_text(self, page) -> str:
        parts = [w.text() for w in page.findChildren(QLabel)] + [w.text() for w in page.findChildren(QLineEdit)]
        parts += [w.toPlainText() for w in page.findChildren(QPlainTextEdit) + page.findChildren(QTextEdit)]
        return "\n".join(parts)

    def test_broker_not_installed_shows_install_commands(self) -> None:
        _ctx, page = self.make_page(installed=False)
        page.backend_buttons["cred-broker"].setChecked(True)
        self.assertFalse(page.install_button.isHidden())
        self.assertTrue(page.forget_broker_button.isHidden())
        text = self.all_text(page)
        for command in creds.install_commands():
            self.assertIn(command[0], text)
        self.assertIn("git clone", text)

    def test_keyring_save_clears_field_and_never_echoes(self) -> None:
        ctx, page = self.make_page()
        page.backend_buttons["keyring"].setChecked(True)
        field = page.key_fields["runpod"]
        self.assertEqual(field.echoMode(), QLineEdit.EchoMode.Password)
        with mock.patch.object(creds, "keyring_set") as keyring_set:
            field.setText(SECRET)
            page.save_buttons["runpod"].click()
            self.assertEqual(field.text(), "")
            self.assertTrue(support.wait_until(lambda: keyring_set.called))
            support.wait_until(lambda: page.keyring_pills["runpod"].text() == "Stored")
        keyring_set.assert_called_once_with("runpod", SECRET)
        self.assertNotIn(SECRET, self.all_text(page))
        self.assertNotIn(SECRET, repr([ctx.settings.value(k) for k in ctx.settings.allKeys()]))

    def test_keyring_error_is_scrubbed(self) -> None:
        _ctx, page = self.make_page()
        page.backend_buttons["keyring"].setChecked(True)
        with mock.patch.object(creds, "keyring_set", side_effect=RuntimeError(f"backend rejected {SECRET}")):
            page.key_fields["runpod"].setText(SECRET)
            page.save_buttons["runpod"].click()
            self.assertTrue(support.wait_until(lambda: "Couldn't save" in page._keyring_status.text()))
        self.assertNotIn(SECRET, self.all_text(page))

    def test_hello_and_check_credentials(self) -> None:
        ctx, page = self.make_page()

        def fake_call(method, params=None, *, on_ok=None, on_error=None, on_event=None):
            self.assertEqual(method, "check_credentials")
            on_ok({"runpod": {"ok": True, "detail": "RunPod API key works"},
                   "tailscale": {"ok": False, "detail": "HTTP 401"}})
            return 1
        ctx.call = fake_call
        ctx.hello.emit({"version": "x", "image": "y", "runpod": True, "tailscale": False})
        self.assertFalse(page._missing_notice.isHidden())
        self.assertIn("Tailscale", page._missing_notice.title_label.text())
        self.assertEqual(page.service_pills["runpod"].text(), "Working")
        self.assertEqual(page.service_pills["tailscale"].text(), "Failed")
        self.assertFalse(page._ts_tip.isHidden())

    def test_manifest_button_uses_creds_helper(self) -> None:
        _ctx, page = self.make_page(installed=True)
        page.backend_buttons["cred-broker"].setChecked(True)
        self.assertTrue(support.wait_until(lambda: not page.manifest_button.isHidden()))
        with mock.patch.object(creds, "add_manifest_entries", return_value=["runpod", "tailscale"]) as add, \
                mock.patch.object(page, "_manifest_elsewhere") as elsewhere:
            page.manifest_button.click()
            # The patched broker still lists nothing, so the page says to edit the broker's own manifest.
            self.assertTrue(support.wait_until(lambda: elsewhere.called))
        add.assert_called_once_with(names=["runpod", "tailscale", "docker"])
        self.assertIn("runpod, tailscale", page._manifest_status.text())
        elsewhere.assert_called_once_with(["runpod", "tailscale", "docker"])

    def test_existing_broker_entries_are_used_as_they_are(self) -> None:
        _ctx, page = self.make_page(installed=True, state=EXISTING)
        page.backend_buttons["cred-broker"].setChecked(True)
        self.assertTrue(support.wait_until(lambda: page.broker_pills["runpod"].text() == "Stored"))
        self.assertEqual(page.broker_pills["tailscale"].text(), "Stored")
        self.assertEqual(page.broker_pills["docker"].text(), "Not set")
        self.assertEqual(page.entry_labels["runpod"].text(), "from runpod_rest")
        self.assertEqual(page.entry_labels["tailscale"].text(), "")       # same name: nothing to explain
        self.assertTrue(page.install_button.isHidden() or not page._broker_missing.isVisible())
        self.assertIn("/opt/cred", page._broker_using.text())
        with mock.patch.object(creds, "set_command_line", return_value="true") as line, \
                mock.patch.object(creds, "terminal_command", return_value=None), \
                mock.patch("llmstarter.ui.credentials.QMessageBox") as box:
            box.StandardButton = mock.Mock(Ok=1, Cancel=2)
            box.return_value.exec.return_value = 1
            page.set_buttons["runpod"].click()
        line.assert_called_once_with("runpod", "runpod_rest", ["/opt/cred"])

    def test_optional_credential_without_entry_gets_its_own_add_button(self) -> None:
        _ctx, page = self.make_page(installed=True, state=EXISTING)
        page.backend_buttons["cred-broker"].setChecked(True)
        self.assertTrue(support.wait_until(lambda: page.set_buttons["docker"].text() == "Add entry…"))
        self.assertTrue(page.manifest_button.isHidden())          # RunPod and Tailscale are covered
        self.assertEqual(page.set_buttons["runpod"].text(), "Set…")
        with mock.patch.object(creds, "add_manifest_entries", return_value=["docker"]) as add, \
                mock.patch.object(page, "_manifest_elsewhere") as elsewhere:
            page.set_buttons["docker"].click()
            # The patched broker still lists no docker entry: wait for that check inside the patch, or the
            # real (modal) dialog opens after it ends.
            self.assertTrue(support.wait_until(lambda: elsewhere.called))
        add.assert_called_once_with(names=["docker"])
        elsewhere.assert_called_once_with(["docker"])
        self.assertIn("Added: docker", page._manifest_status.text())

    def test_choose_existing_broker_saves_it(self) -> None:
        from test_backend import fake_broker
        from llmstarter.ui.credentials import CredentialsPage
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        broker = fake_broker(directory)
        with mock.patch.dict("os.environ", {"PATH": directory, "CRED_CMD": "",
                                            "CRED_BROKER_DIR": directory + "/none"}):
            ctx = support.make_context()
            ctx.set_backend("cred-broker")
            page = CredentialsPage(ctx)
            page.show()
            self.addCleanup(page.close)
            self.assertFalse(page._broker_missing.isHidden())
            bad = fake_broker(directory, "not-cred", f"echo '{SECRET}'; echo '{SECRET}' >&2")
            with mock.patch("llmstarter.ui.credentials.QFileDialog.getOpenFileName", return_value=(bad, "")):
                page.existing_button.click()
                self.assertTrue(support.wait_until(lambda: "didn't answer" in page._existing_status.text()))
            self.assertIsNone(ctx.broker_path)
            self.assertNotIn(SECRET, self.all_text(page))
            with mock.patch("llmstarter.ui.credentials.QFileDialog.getOpenFileName", return_value=(broker, "")):
                page.existing_button.click()
                self.assertTrue(support.wait_until(lambda: ctx.broker_path == broker))
            self.assertTrue(support.wait_until(lambda: page.broker_pills["runpod"].text() == "Stored"))
            self.assertTrue(page._broker_missing.isHidden())
            self.assertEqual(page.entry_labels["runpod"].text(), "from runpod_rest")
            self.assertEqual(page.broker_pills["tailscale"].text(), "Not set")
            self.assertEqual(ctx._worker_command("cred-broker")[:5],
                             [sys.executable, "-m", "llmstarter.broker_exec", "--broker", broker])

    def test_stale_chooser_results_and_errors_are_ignored(self) -> None:
        from test_backend import fake_broker
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        first = fake_broker(directory, "first")
        second = fake_broker(directory, "second")
        for fails in (False, True):
            with self.subTest(fails=fails):
                ctx, page = self.make_page(installed=True)
                self.assertTrue(support.wait_until(lambda: not page.manifest_button.isHidden()))
                started = threading.Event()

                def state(path: str) -> dict:
                    if path == first:
                        started.set()
                        time.sleep(0.4)
                        if fails:
                            raise RuntimeError(SECRET)
                    return {**EXISTING, "command": [path]}

                with mock.patch.object(creds, "broker_state", side_effect=state), \
                        mock.patch("llmstarter.ui.credentials.QFileDialog.getOpenFileName",
                                   side_effect=[(first, ""), (second, "")]):
                    page._choose_broker()
                    self.assertTrue(support.wait_until(started.is_set))
                    page._choose_broker()
                    self.assertTrue(support.wait_until(lambda: ctx.broker_path == second))
                    support.pump(1000)
                self.assertEqual(ctx.broker_path, second)
                self.assertEqual(page._existing_status.text(), "")
                self.assertNotIn(SECRET, self.all_text(page))

    def test_unrunnable_new_choice_invalidates_pending_choice(self) -> None:
        from test_backend import fake_broker
        ctx, page = self.make_page()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        broker = fake_broker(directory)
        bad = Path(directory) / "plain-file"
        bad.write_text("not executable", encoding="utf-8")
        with mock.patch("llmstarter.ui.credentials.QFileDialog.getOpenFileName",
                        side_effect=[(broker, ""), (str(bad), "")]), \
                mock.patch("llmstarter.ui.credentials.tasks.run_in_thread") as run:
            page._choose_broker()
            done, error = run.call_args.args[1:3]
            page._choose_broker()
            done(EXISTING)
            error(SECRET)
        self.assertIsNone(ctx.broker_path)
        self.assertIn("can't be run", page._existing_status.text())
        self.assertNotIn(SECRET, self.all_text(page))

    def test_unrunnable_choice_is_rejected_without_a_thread(self) -> None:
        ctx, page = self.make_page()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        path = Path(directory) / "plain-file"
        path.write_text("not executable", encoding="utf-8")
        with mock.patch("llmstarter.ui.credentials.QFileDialog.getOpenFileName", return_value=(str(path), "")), \
                mock.patch.object(creds, "broker_state") as state, \
                mock.patch("llmstarter.ui.credentials.tasks.run_in_thread") as run:
            page._choose_broker()
            self.assertIn("can't be run", page._existing_status.text())
            state.assert_not_called()
            run.assert_not_called()
        self.assertIsNone(ctx.broker_path)

    def test_choice_rejects_errors_and_absent_commands(self) -> None:
        from test_backend import fake_broker
        ctx, page = self.make_page()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        broker = fake_broker(directory)
        for state in ({**EXISTING, "error": "Couldn't run cred-broker: OSError"},
                      {**EXISTING, "command": None}):
            with self.subTest(state=state), \
                    mock.patch("llmstarter.ui.credentials.QFileDialog.getOpenFileName", return_value=(broker, "")), \
                    mock.patch("llmstarter.ui.credentials.tasks.run_in_thread") as run:
                page._choose_broker()
                run.call_args.args[1](state)
                self.assertIsNone(ctx.broker_path)
                self.assertNotEqual(page._existing_status.text(), "Checking…")
        with mock.patch("llmstarter.ui.credentials.QFileDialog.getOpenFileName", return_value=(broker, "")), \
                mock.patch("llmstarter.ui.credentials.tasks.run_in_thread") as run:
            page._choose_broker()
            run.call_args.args[2](SECRET)
        self.assertEqual(page._broker_hint.text(), "Couldn't check cred-broker.")
        self.assertNotIn(SECRET, self.all_text(page))

    def test_refresh_invalidates_pending_results_when_not_checking(self) -> None:
        for installed, backend in ((False, "cred-broker"), (True, "env")):
            with self.subTest(installed=installed, backend=backend):
                ctx, page = self.make_page()
                with mock.patch("llmstarter.ui.credentials.tasks.run_in_thread") as run:
                    page._refresh_broker()
                    done, error = run.call_args.args[1:3]
                    generation = page._broker_generation
                    ctx.set_backend(backend)
                    page._manifest_check = ["docker"]
                    with mock.patch.object(creds, "broker_installed", return_value=installed):
                        page.refresh()
                self.assertGreater(page._broker_generation, generation)
                with mock.patch.object(page, "_manifest_elsewhere") as elsewhere:
                    done(EXISTING)
                    error(SECRET)
                self.assertEqual(page._broker_entries, {})
                self.assertIsNone(page._broker_command)
                elsewhere.assert_not_called()
                self.assertNotIn(SECRET, self.all_text(page))

    def test_newer_refresh_ignores_older_done_and_error_callbacks(self) -> None:
        _ctx, page = self.make_page()
        with mock.patch("llmstarter.ui.credentials.tasks.run_in_thread") as run:
            page._refresh_broker()
            old_done, old_error = run.call_args.args[1:3]
            page._refresh_broker()
            done, error = run.call_args.args[1:3]
        done(EXISTING)
        old_done({"command": None, "entries": {}, "error": "Couldn't check cred-broker."})
        old_error(SECRET)
        self.assertEqual(page._broker_command, ["/opt/cred"])
        self.assertEqual(page.broker_pills["runpod"].text(), "Stored")
        error(SECRET)
        self.assertEqual(page._broker_hint.text(), "Couldn't check cred-broker.")
        self.assertNotIn(SECRET, self.all_text(page))

    def test_error_hint_clears_but_terminal_hint_survives(self) -> None:
        _ctx, page = self.make_page(installed=True)
        self.assertTrue(support.wait_until(lambda: not page.manifest_button.isHidden()))
        generation = page._broker_generation
        error = "Couldn't run cred-broker: OSError"
        page._on_broker_state(generation, {**EXISTING, "error": error})
        self.assertEqual(page._broker_hint.text(), error)
        self.assertIsNone(page._broker_command)
        page._on_broker_state(generation, EXISTING)
        self.assertEqual(page._broker_hint.text(), "")
        page._on_broker_state(generation, {**EXISTING, "error": error})
        with mock.patch.object(creds, "set_command_line", return_value="true"), \
                mock.patch.object(creds, "broker_command", return_value=["/opt/cred"]), \
                mock.patch.object(creds, "terminal_command", return_value=["terminal", "true"]), \
                mock.patch("llmstarter.ui.credentials.QProcess.startDetached", return_value=True), \
                mock.patch("llmstarter.ui.credentials.QMessageBox") as box:
            box.StandardButton = mock.Mock(Ok=1, Cancel=2)
            box.return_value.exec.return_value = 1
            page._set_with_broker("runpod")
        hint = page._broker_hint.text()
        self.assertIn("When you're done in the terminal", hint)
        page._on_broker_state(generation, EXISTING)
        self.assertEqual(page._broker_hint.text(), hint)

    def test_missing_chosen_broker_can_be_forgotten(self) -> None:
        from llmstarter.ui.credentials import _EXISTING_CAPTION
        ctx, page = self.make_page()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        ctx.set_backend("cred-broker")
        page.backend_buttons["cred-broker"].setChecked(True)
        ctx.set_broker_path(str(Path(directory) / "gone.ts"))
        with mock.patch("os.path.expanduser", return_value=directory):
            page.refresh()
        self.assertTrue(page._broker_missing.isVisible())
        self.assertEqual(page._existing_status.text(), "The cred-broker you chose can't be run: ~/gone.ts. "
                         "Choose it again, or forget it to search for one.")
        self.assertTrue(page.forget_broker_button.isVisible())
        page.forget_broker_button.click()
        self.assertIsNone(ctx.broker_path)
        self.assertTrue(page.forget_broker_button.isHidden())
        self.assertEqual(page._existing_status.text(), _EXISTING_CAPTION)

    def test_available_broker_restores_only_the_missing_caption(self) -> None:
        from llmstarter.ui.credentials import _EXISTING_CAPTION
        ctx, page = self.make_page()
        for custom in (False, True):
            with self.subTest(custom=custom):
                ctx.set_broker_path(str(Path(support.tmp_dir()) / "gone.ts"))
                page.refresh()
                if custom:
                    page._existing_status.setText("Checking…")
                with mock.patch.object(creds, "broker_installed", return_value=True):
                    page.refresh()
                self.assertTrue(page.forget_broker_button.isHidden())
                self.assertEqual(page._existing_status.text(), "Checking…" if custom else _EXISTING_CAPTION)

    def test_install_success_clears_choice_before_refresh(self) -> None:
        ctx, page = self.make_page()
        ctx.set_broker_path(str(Path(support.tmp_dir()) / "gone.ts"))
        generation = page._choice_generation
        page._install_queue = []
        with mock.patch.object(page, "refresh", side_effect=lambda: self.assertIsNone(ctx.broker_path)) as refresh:
            page._run_next_install()
        refresh.assert_called_once_with()
        self.assertIsNone(ctx.broker_path)
        self.assertGreater(page._choice_generation, generation)
        self.assertTrue(page.install_button.isEnabled())
        self.assertEqual(page._install_status.text(), "cred-broker installed.")

    def test_forgetting_broker_invalidates_pending_choice(self) -> None:
        from test_backend import fake_broker
        ctx, page = self.make_page()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        broker = fake_broker(directory)
        ctx.set_broker_path(str(Path(directory) / "gone.ts"))
        page.refresh()
        with mock.patch("llmstarter.ui.credentials.QFileDialog.getOpenFileName", return_value=(broker, "")), \
                mock.patch("llmstarter.ui.credentials.tasks.run_in_thread") as run:
            page._choose_broker()
            done, error = run.call_args.args[1:3]
            page.forget_broker_button.click()
            done(EXISTING)
            error(SECRET)
        self.assertIsNone(ctx.broker_path)
        self.assertTrue(page.forget_broker_button.isHidden())
        self.assertNotIn(SECRET, self.all_text(page))

    def test_set_uses_fallback_command_after_error(self) -> None:
        ctx, page = self.make_page()
        ctx.set_broker_path(str(Path(support.tmp_dir()) / "chosen"))
        with mock.patch.object(creds, "broker_command", return_value=["/opt/fallback"]) as command, \
                mock.patch.object(creds, "set_command_line", return_value="true") as line, \
                mock.patch.object(creds, "terminal_command", return_value=None), \
                mock.patch("llmstarter.ui.credentials.QMessageBox") as box:
            box.StandardButton = mock.Mock(Ok=1, Cancel=2)
            box.return_value.exec.return_value = 1
            page._set_with_broker("runpod")
        command.assert_called_once_with(ctx.broker_path)
        line.assert_called_once_with("runpod", None, ["/opt/fallback"])

    def test_manifest_skips_taken_names_and_checks_only_remaining_names(self) -> None:
        state = {"command": ["/opt/cred"], "error": None,
                 "listed": {"runpod": {"env": "RUNPOD_TOKEN", "stored": True}}, "entries": {}}
        _ctx, page = self.make_page(installed=True, state=state)
        self.assertTrue(support.wait_until(lambda: not page.manifest_button.isHidden()))
        with mock.patch.object(creds, "add_manifest_entries", return_value=["tailscale", "docker"]) as add, \
                mock.patch.object(page, "_manifest_elsewhere") as elsewhere:
            page.manifest_button.click()
            self.assertTrue(support.wait_until(lambda: elsewhere.called))
        add.assert_called_once_with(names=["tailscale", "docker"])
        elsewhere.assert_called_once_with(["tailscale", "docker"])
        self.assertIn("Added: tailscale, docker", page._manifest_status.text())
        self.assertIn("runpod in your manifest sets $RUNPOD_TOKEN, not $RUNPOD_API_KEY", page._manifest_status.text())
        self.assertIn("wasn't added. Rename or fix that entry.", page._manifest_status.text())

    def test_manifest_all_names_taken_does_not_write_or_check(self) -> None:
        state = {"command": ["/opt/cred"], "error": None,
                 "listed": {n: {"env": "OTHER_TOKEN", "stored": True} for n in creds.CREDENTIALS}, "entries": {}}
        _ctx, page = self.make_page(installed=True, state=state)
        self.assertTrue(support.wait_until(lambda: not page.manifest_button.isHidden()))
        with mock.patch.object(creds, "add_manifest_entries") as add, mock.patch.object(page, "refresh") as refresh:
            page.manifest_button.click()
        add.assert_not_called()
        refresh.assert_not_called()
        self.assertEqual(page._manifest_check, [])
        for name in creds.CREDENTIALS:
            self.assertIn(f"{name} in your manifest sets $OTHER_TOKEN", page._manifest_status.text())

    def test_manifest_already_present_status_and_elsewhere_wording(self) -> None:
        _ctx, page = self.make_page(installed=True)
        self.assertTrue(support.wait_until(lambda: not page.manifest_button.isHidden()))
        names = list(creds.CREDENTIALS)
        with mock.patch.object(creds, "add_manifest_entries", return_value=[]) as add, \
                mock.patch.object(page, "_manifest_elsewhere") as elsewhere:
            page.manifest_button.click()
            self.assertTrue(support.wait_until(lambda: elsewhere.called))
        add.assert_called_once_with(names=names)
        self.assertEqual(page._manifest_status.text(), f"Already in {creds.manifest_path()}: {', '.join(names)}")
        with mock.patch("llmstarter.ui.credentials.QMessageBox") as box:
            page._manifest_elsewhere(names)
        box.return_value.setText.assert_called_once_with(
            f"{creds.manifest_path()} has entries for runpod, tailscale, docker, but your cred-broker doesn't list "
            "them, so it reads its manifest from somewhere else. Add the entries under Details to that "
            "manifest, then click Refresh.")
        self.assertIn("Already in", page._manifest_status.text())

    def test_tilde_only_replaces_the_home_directory(self) -> None:
        from llmstarter.ui.credentials import _tilde
        home = os.sep + os.path.join("home", "user")
        with mock.patch("os.path.expanduser", return_value=home):
            for path, expected in ((home, "~"), (home + "/x", "~/x"), (home + "2/x", home + "2/x"),
                                   ("/opt/cred", "/opt/cred")):
                with self.subTest(path=path):
                    self.assertEqual(_tilde(path), expected)
        for home in ("", os.sep):
            with self.subTest(home=home), mock.patch("os.path.expanduser", return_value=home):
                self.assertEqual(_tilde("/opt/cred"), "/opt/cred")

    def test_broker_caption_uses_tilde(self) -> None:
        _ctx, page = self.make_page()
        home = str(Path(support.tmp_dir()) / "home")
        with mock.patch("os.path.expanduser", return_value=home):
            page._on_broker_state(page._broker_generation, {**EXISTING, "command": [home + "/cred"]})
        self.assertEqual(page._broker_using.text(), "Using cred-broker at ~/cred")


if __name__ == "__main__":
    unittest.main()
