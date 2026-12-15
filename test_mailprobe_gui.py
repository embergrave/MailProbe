"""Offline integration tests for the desktop controller and native Tk view."""

from pathlib import Path
import socket
import smtplib
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

from mailprobe_gui import MailProbeApp
from mailprobe_state import Preferences, Storage
from mailprobe_transport import Outcome
from mailprobe_ui_settings import Controller

RAW = (b"From: sender@example.invalid\r\n"
       b"To: ignored@example.invalid\r\n"
       b"Bcc: hidden@example.invalid\r\n"
       b"Subject: unchanged\r\n\r\n"
       b"Test body.\r\n")


class ViewStub:
    """Exercise the real controller and Tcl event queue without requiring a window."""
    def __init__(self):
        self.root = tk.Tcl()
        self.log = []
        self.history = []
        self.running = (None, 1, False)
        self.status = ""
        self.refreshes = 0

    def append_log(self, text):
        self.log.append(text)

    def set_history(self, rows):
        self.history = list(rows)

    def set_running(self, mode=None, total=1, stopping=False):
        self.running = (mode, total, stopping)

    def set_status(self, text, *counts):
        self.status = text

    def refresh_catalog(self):
        self.refreshes += 1


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        base = Path(temp)
        templates, attachments = base / "templates", base / "attachments"
        templates.mkdir()
        attachments.mkdir()
        self.source = templates / "test.eml"
        self.source.write_bytes(RAW)
        (attachments / "test.txt").write_bytes(b"example content\r\n")
        self.storage = Storage(base / "state")
        self.storage.save_preferences(Preferences(str(templates), str(attachments)))
        self.server = Mock(spec=["send", "check"])
        self.server.send.return_value = Outcome("accepted", accepted=1, detail="Accepted by SMTP.")
        self.enterContext(patch("mailprobe_ui_settings._config", return_value=(
            ("smtp.example.invalid", "587", "FAKE_USERNAME", "FAKE_PASSWORD"), "", "")))
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")))
        self.enterContext(patch.object(smtplib, "SMTP", side_effect=AssertionError("SMTP networking forbidden")))

    def controller(self, app):
        return Controller(app, storage=self.storage, transport=self.server)

    def wait_until(self, root, predicate, seconds=3):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            root.update()
            if predicate():
                return
            time.sleep(.008)
        self.fail("Offline operation did not terminate")

    def add_controller_cleanup(self, model):
        def cleanup():
            if model.busy:
                model.stop()
                self.wait_until(model.root, lambda: not model.busy)
            model.root.after_cancel(model._poll_id)
        self.addCleanup(cleanup)


class ControllerTests(Fixture):
    def setUp(self):
        super().setUp()
        self.view = ViewStub()
        self.model = self.controller(self.view)
        self.add_controller_cleanup(self.model)
        self.model.present_initial()

    def finished(self):
        self.wait_until(self.view.root, lambda: not self.model.busy)

    def test_startup_and_blocked_send_never_route_to_template_address(self):
        self.assertEqual(self.model.quick_to, "")
        self.assertEqual(self.model.advanced_to, "")
        self.assertEqual(self.view.history, [])
        self.model.send("quick")
        self.finished()
        self.server.send.assert_not_called()
        self.assertIn("recipient", self.view.status.lower())
        self.assertEqual(len(self.storage.load_history()), 1)
        self.assertEqual(self.storage.load_history()[0]["status"], "Blocked")

    def test_quick_uses_actual_source_and_explicit_envelope(self):
        self.model.use_template = False
        self.model.quick_from = "override@example.invalid"
        self.model.quick_to = "one@example.invalid, two@example.invalid"
        self.model.send("quick")
        self.finished()
        self.server.send.assert_called_once()
        args = self.server.send.call_args.args
        self.assertEqual(args[1], "override@example.invalid")
        self.assertEqual(tuple(args[2]), ("one@example.invalid", "two@example.invalid"))
        self.assertNotIn(b"Bcc:", args[3])
        self.assertIn(b"Subject: unchanged\r\n\r\nTest body.\r\n", args[3])
        self.assertEqual(self.source.read_bytes(), RAW)
        self.assertIn("unconfirmed", self.view.status)
        self.assertEqual(self.model.quick_to, "one@example.invalid, two@example.invalid")
        persisted = (self.storage.directory / "history.json").read_text()
        self.assertNotIn("@example.invalid", persisted)
        self.assertNotIn("FAKE_PASSWORD", persisted)
        self.assertNotIn("@example.invalid", "\n".join(self.view.log))

    def test_restart_resets_session_addresses_but_loads_history(self):
        self.model.use_template = False
        self.model.quick_from = "override@example.invalid"
        self.model.quick_to = "test@example.invalid"
        self.model.send("quick")
        self.finished()
        new_view = ViewStub()
        restarted = self.controller(new_view)
        self.add_controller_cleanup(restarted)
        restarted.present_initial()
        self.assertTrue(restarted.use_template)
        self.assertEqual((restarted.quick_from, restarted.quick_to, restarted.advanced_to), ("", "", ""))
        self.assertEqual(len(new_view.history), 1)
        self.assertIn("Accepted", new_view.history[0][2])

    def test_file_change_blocks_then_refreshes_for_explicit_retry(self):
        self.model.quick_to = "test@example.invalid"
        self.source.write_bytes(RAW.replace(b"sender@", b"changed-sender@"))
        self.model.send("quick")
        self.finished()
        self.server.send.assert_not_called()
        self.assertEqual(self.view.refreshes, 1)
        self.assertEqual(self.storage.load_history()[0]["status"], "Blocked")
        self.model.send("quick")
        self.finished()
        self.assertEqual(self.server.send.call_args.args[1], "changed-sender@example.invalid")

    def test_partial_outcome_is_not_full_success(self):
        self.model.quick_to = "one@example.invalid, two@example.invalid"
        self.server.send.return_value = Outcome("partial", accepted=1, refused=1, detail="One accepted; one refused.")
        self.model.send("quick")
        self.finished()
        self.assertIn("Partial refusal", self.view.status)
        self.assertEqual(self.storage.load_history()[0]["partial"], 1)
        self.assertEqual(self.model.quick_to, "one@example.invalid, two@example.invalid")

    def test_exception_does_not_leak_server_reply_or_config(self):
        self.model.quick_to = "test@example.invalid"
        self.server.send.side_effect = OSError("PRIVATE_REPLY FAKE_PASSWORD test@example.invalid")
        self.model.send("quick")
        self.finished()
        combined = "\n".join([self.view.status, *self.view.log])
        self.assertIn("OSError", combined)
        for secret in ("PRIVATE_REPLY", "FAKE_PASSWORD", "test@example.invalid"):
            self.assertNotIn(secret, combined)

    def test_stop_is_single_flight_until_worker_exits(self):
        entered, release = threading.Event(), threading.Event()

        def slow(_settings, _sender, _rcpt, _raw, _mime, token, _emit):
            entered.set()
            release.wait(2)
            self.assertTrue(token.event.is_set())
            return Outcome("stopped", detail="Stopped.")

        self.addCleanup(release.set)
        self.server.send.side_effect = slow
        self.model.quick_to = "test@example.invalid"
        self.model.send("quick")
        self.wait_until(self.view.root, entered.is_set)
        self.model.stop()
        self.assertEqual(self.view.running, ("quick", 1, True))
        for _ in range(20):
            self.model.send("quick")
            self.model.send("advanced")
        self.assertTrue(self.model.busy)
        release.set()
        self.finished()
        self.server.send.assert_called_once()
        self.assertEqual(self.storage.load_history()[0]["status"], "Stopped")
        self.assertEqual(len(self.storage.load_history()), 1)


class NativeViewTests(Fixture):
    def setUp(self):
        super().setUp()
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Native Tk display unavailable: {error}")
        self.addCleanup(self._close)
        self.app = MailProbeApp(self.root, self.controller)
        self.root.update()

    def _close(self):
        if hasattr(self, "app"):
            self.app.model.close()
        else:
            self.root.destroy()

    def test_navigation_pins_run_mode_and_quantity(self):
        self.assertEqual(self.app.quick_to.get(), "")
        self.assertEqual(self.app.count.get(), "1")
        self.assertEqual(self.app.quantity_entry.cget("state"), "readonly")
        launch_size = self.root.geometry()
        self.app.show_view("advanced")
        self.app.count.set("19")
        self.app.show_view("log")
        self.assertEqual(self.app.send_button.cget("text"), "Send Advanced")
        self.app.set_running("advanced", total=19)
        self.app.show_view("quick")
        self.assertEqual(self.app.count.get(), "19")
        self.assertEqual(self.app.send_button.cget("text"), "Stop")
        self.app.set_running("advanced", total=19, stopping=True)
        self.assertTrue(self.app.send_button.instate(("disabled",)))
        self.app.set_running()
        self.assertEqual(self.app.count.get(), "1")
        self.assertEqual(self.app.model.quantity, "19")
        self.root.update_idletasks()
        self.assertEqual(self.root.geometry(), launch_size)
        self.server.send.assert_not_called()

    def test_options_hides_idle_send_and_preserves_draft(self):
        self.app.show_view("options")
        self.root.update()
        self.assertTrue(self.app.save_options_button.winfo_ismapped())
        self.assertFalse(self.app.send_button.winfo_ismapped())
        self.app.model._debug.set(True)
        self.app.show_view("log")
        self.app.show_view("options")
        self.assertTrue(self.app.model._debug.get())
        self.assertFalse(self.app.model.prefs.debug)
        self.app.discard_options_button.invoke()
        self.assertFalse(self.app.model._debug.get())
        self.app.model._debug.set(True)
        self.app.save_options_button.invoke()
        self.assertTrue(self.app.model.prefs.debug)

    def test_native_picker_filters_and_focuses_new_value(self):
        self.app.show_view("advanced")
        self.app._standard_dialog()
        self.root.update()
        dialog = next(c for c in self.root.winfo_children() if isinstance(c, tk.Toplevel)
                      and c.title() == "Add standard header")
        body = dialog.winfo_children()[0]
        field = next(c for c in body.winfo_children() if isinstance(c, ttk.Entry))
        field.insert(0, "references")
        button_frame = body.winfo_children()[-1]
        apply = next(c for c in button_frame.winfo_children() if c.cget("text") == "Add")
        apply.invoke()
        self.root.update()
        edits = self.app.model.templates[self.app.model.selected].edits
        self.assertEqual(edits["references:0"], ["References", ""])
        self.assertFalse(dialog.winfo_exists())
        self.assertEqual(self.root.focus_get(), self.app._header_entries["references:0"][0])

    def test_options_and_editor_stay_reachable_at_minimum_size(self):
        self.root.geometry("490x520")
        self.app.show_view("advanced")
        self.root.update()
        self.assertGreater(self.app.headers_scroll.canvas.winfo_height(), 60)
        self.assertTrue(self.app.quantity_entry.winfo_ismapped())
        self.app.show_view("options")
        self.root.update()
        self.assertTrue(self.app.options_scroll.canvas.winfo_ismapped())
        self.assertTrue(self.app.save_options_button.winfo_ismapped())


if __name__ == "__main__":
    unittest.main()
