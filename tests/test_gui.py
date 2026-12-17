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

from mailprobe.gui import MailProbeApp
from mailprobe.state import Preferences, Storage
from mailprobe.transport import Outcome
from mailprobe.ui_settings import Controller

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
        self.enterContext(patch("mailprobe.ui_settings._config", return_value=(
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
        self.assertTrue(all(not row.to for row in self.model.templates.values()))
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
        self.assertEqual((restarted.quick_from, restarted.quick_to), ("", ""))
        self.assertTrue(all(not row.to for row in restarted.templates.values()))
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
        self.assertTrue(self.app.quantity_entry.instate(("readonly",)))
        launch_size = self.root.geometry()
        self.app.show_view("advanced")
        self.app.count.set("19")
        self.app.show_view("log")
        self.assertEqual(self.app.send_button.cget("text"), "Send")
        self.assertEqual(self.app.send_context(), "Send using Advanced")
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
        field = next(c for parent in (body, *body.winfo_children())
                     for c in parent.winfo_children() if isinstance(c, ttk.Entry))
        field.insert(0, "references")
        button_frame = body.winfo_children()[-1]
        apply = next(c for c in button_frame.winfo_children() if c.cget("text") == "Add")
        apply.invoke()
        self.root.update()
        edits = self.app.model.templates[self.app.model.selected].edits
        self.assertEqual(edits["references:0"], ["References", ""])
        self.assertFalse(dialog.winfo_exists())
        self.assertEqual(self.root.focus_get(), self.app._header_entries["references:0"][0])

    def test_custom_header_inline_typing_focus_rename_and_delete(self):
        from email import policy
        from email.parser import BytesParser
        from mailprobe.run import build_plan

        other = self.source.with_name("other.eml")
        other.write_bytes(RAW)
        self.app.model._read_catalog()
        self.app.refresh_catalog()
        app = self.app
        app.show_view("advanced")
        app._select(next(k for k, r in app.model.templates.items() if r.ref.path == self.source))
        self.root.update()
        original = app.model.selected
        row = app.model.templates[original]
        row.included = True
        row.to = "recipient@example.invalid"
        def submit_bytes():
            jobs, _ = build_plan("advanced", {"templates": app.model.templates, "attachments": {},
                                             "quantity": "1"})
            return BytesParser(policy=policy.default).parsebytes(jobs[0].prepare().raw)

        app.header_query.set("Subject")
        app.add_custom.invoke()
        self.root.update()
        self.assertEqual(app.header_query.get(), "")
        name, value, _ = app._custom_entries[0]
        self.assertIs(self.root.focus_lastfor(), name)
        self.assertGreater(name.winfo_rooty() + name.winfo_height(),
                           app.headers_scroll.canvas.winfo_rooty())
        self.assertLessEqual(name.winfo_rooty() + name.winfo_height(),
                             app.headers_scroll.canvas.winfo_rooty() + app.headers_scroll.canvas.winfo_height())
        self.assertIsNone(submit_bytes()["Header name"])
        name.insert(0, "X-First")
        value.insert(0, "Typed value")
        self.assertEqual(row.custom_headers, [("X-First", "Typed value")])
        self.assertEqual(submit_bytes()["X-First"], "Typed value")

        app.header_query.set("Subject")
        self.assertEqual(app._custom_entries, {})
        app.show_view("log")
        app.show_view("advanced")
        app._select(next(k for k in app.model.templates if k != original))
        self.assertEqual(app._custom_entries, {})
        app._select(original)
        name, value, _ = app._custom_entries[0]
        self.assertEqual((name.get(), value.get()), ("X-First", "Typed value"))
        name.delete(0, "end")
        name.insert(0, "X-Renamed")
        outgoing = submit_bytes()
        self.assertIsNone(outgoing["X-First"])
        self.assertEqual(outgoing["X-Renamed"], "Typed value")
        self.assertEqual(outgoing["Subject"], "unchanged")

        remove = next(widget for widget in app.headers_scroll.body.grid_slaves(
            row=int(name.master.grid_info()["row"]), column=2) if isinstance(widget, ttk.Button))
        remove.invoke()
        self.assertEqual(row.custom_headers, [])
        self.assertIsNone(submit_bytes()["X-Renamed"])
        self.assertEqual(self.source.read_bytes(), RAW)
        self.server.send.assert_not_called()

    def test_advanced_to_drafts_stay_with_each_template(self):
        app = self.app
        other = self.source.with_name("second.eml")
        other.write_bytes(RAW)
        app.model._read_catalog()
        app.refresh_catalog()
        app.show_view("advanced")
        keys = tuple(app.model.templates)
        self.assertEqual(len(keys), 2)
        for index, key in enumerate(keys):
            app._select(key)
            entry = app._header_entries["to:0"][0]
            self.assertEqual(entry.get(), "")
            entry.insert(0, f"person-{index}@example.invalid")
        app.focus_problem("advanced_to", key=keys[0])
        self.root.update_idletasks()
        self.assertEqual(app.model.selected, keys[0])
        self.assertEqual(app._header_entries["to:0"][0].get(), "person-0@example.invalid")
        app._reset_header("to:0")
        app._select(keys[1])
        self.assertEqual(app._header_entries["to:0"][0].get(), "person-1@example.invalid")
        record = app.model._save_record("Separate destinations")
        self.storage.save_setup(record)
        self.assertEqual([r.to for r in self.storage.load_setups()[0].templates],
                         ["", "person-1@example.invalid"])
        self.server.send.assert_not_called()

    def test_duplicate_inline_row_is_visible_and_blocks_advanced_send_and_save(self):
        from mailprobe.core import MailProbeError
        app = self.app
        app.show_view("advanced")
        row = app.model.templates[app.model.selected]
        row.included = True
        row.to = "recipient@example.invalid"
        app.add_custom.invoke()
        name, value, warning = app._custom_entries[0]
        name.insert(0, "sUbJeCt")
        self.assertIn("already used", warning.cget("text"))
        value.insert(0, "Do not overwrite")
        self.root.update()
        self.assertTrue(warning.winfo_ismapped())
        with self.assertRaisesRegex(MailProbeError, "already used"):
            app.model._save_record("Blocked")
        self.root.focus_force()
        app.model.send("advanced")
        self.wait_until(self.root, lambda: not app.model.busy)
        self.assertIn("already used", app.status.get())
        self.assertIs(self.root.focus_get(), app._custom_entries[0][0])
        self.server.send.assert_not_called()
        self.assertEqual(self.storage.load_setups(), ())

    def test_named_setup_restores_custom_name_editability_and_ignores_blank_row(self):
        app = self.app
        app.show_view("advanced")
        app.add_custom.invoke()
        name, value, _ = app._custom_entries[0]
        name.insert(0, "X-Saved")
        value.insert(0, "Saved custom value")
        app.add_custom.invoke()  # A second untouched row is only a UI affordance.
        record = app.model._save_record("Inline")
        self.storage.save_setup(record)
        self.assertEqual(self.storage.load_setups()[0].templates[0].custom_headers,
                         (("X-Saved", "Saved custom value"),))

        app._delete_custom(0)
        app.load_setup.invoke()
        dialog = next(w for w in self.root.winfo_children()
                      if isinstance(w, tk.Toplevel) and w.title() == "Load setup")
        pending = list(dialog.winfo_children())
        while pending:
            widget = pending.pop()
            if isinstance(widget, ttk.Button) and widget.cget("text") == "Load":
                widget.invoke()
                break
            pending.extend(widget.winfo_children())
        else:
            self.fail("Load action was not available")
        self.root.update()
        self.assertEqual(len(app._custom_entries), 1)
        name, value, _ = app._custom_entries[0]
        self.assertEqual((name.get(), value.get()), ("X-Saved", "Saved custom value"))
        name.delete(0, "end")
        name.insert(0, "X-Editable")
        self.assertEqual(app.model.templates[app.model.selected].custom_headers,
                         [("X-Editable", "Saved custom value")])
        self.assertFalse(dialog.winfo_exists())
        self.server.send.assert_not_called()

    def test_file_scroll_window_keeps_native_rows_and_edits(self):
        folder = Path(self.app.model.prefs.templates)
        for index in range(24):
            (folder / f"template-{index:02}.eml").write_bytes(RAW)
        self.app.model._read_catalog()
        target = next(reversed(self.app.model.templates))
        self.app.model.templates[target].included = True
        self.app.refresh_catalog()
        self.app.show_view("advanced")
        self.root.update()
        area = self.app.templates_scroll
        self.assertLess(len(area._mapped_rows), 12)
        entry = self.app._template_entries[target][2]
        area.show_control(entry)
        self.root.update()
        self.assertTrue(entry.winfo_ismapped())
        entry.delete(0, "end")
        entry.insert(0, "7")
        area.canvas.yview_moveto(0)
        self.root.update()
        self.assertEqual(self.app.model.templates[target].weight, "7")
        self.assertLess(len(area._mapped_rows), 12)

    def test_footer_and_content_anchors_are_identical_across_modes(self):
        geometry = []
        for mode in ("quick", "advanced", "options", "log"):
            self.app.show_view(mode)
            self.root.update()
            geometry.append((self.app.view_host.winfo_y(), self.app.view_host.winfo_height(),
                             self.app.footer.winfo_y(), self.app.footer.winfo_height()))
        self.assertEqual(len(set(geometry)), 1)

    def test_scaled_minimum_keeps_two_header_rows_after_reflow(self):
        root = tk.Tk()
        app = None
        try:
            root.tk.call("tk", "scaling", float(root.tk.call("tk", "scaling")) * 1.5)
            app = MailProbeApp(root, self.controller)
            app.show_view("advanced")
            for geometry in ("850x730", "685x610", "640x560", "485x515"):
                root.geometry(geometry)
                root.update()
            entry = next(iter(app._header_entries.values()))[0]
            expected_minimum = 515 + max(0, app._label_font.metrics("linespace") - 15) * 9
            if root.winfo_screenheight() - 100 < expected_minimum:
                self.skipTest("Display does not have enough height for this scaled fixture")
            self.assertGreaterEqual(app.headers_scroll.canvas.winfo_height(), 2 * (entry.winfo_height() + 3))
            self.assertFalse(app._wide)
        finally:
            if app is None:
                root.destroy()
            else:
                app.model.close()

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
