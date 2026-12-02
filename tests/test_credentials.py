"""CredentialsPage: the keyring field never echoes the secret; worker checks fill the pills."""
from __future__ import annotations

import unittest
from unittest import mock

import support

from PySide6.QtWidgets import QLabel, QLineEdit, QPlainTextEdit, QTextEdit

from llmstarter import creds

SECRET = "rpa_TESTSECRET_value-123-not-real"


class CredentialsPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def make_page(self, installed: bool = False):
        from llmstarter.ui.credentials import CredentialsPage
        patches = [mock.patch.object(creds, "broker_installed", return_value=installed),
                   mock.patch.object(creds, "broker_status", return_value={n: False for n in creds.CREDENTIALS})]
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
        with mock.patch.object(creds, "add_manifest_entries", return_value=["runpod", "tailscale"]) as add:
            page.manifest_button.click()
        add.assert_called_once_with()
        self.assertIn("runpod, tailscale", page._manifest_status.text())


if __name__ == "__main__":
    unittest.main()
