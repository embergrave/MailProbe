"""Integration checks for MailProbe's offline composition and run planning."""

from copy import deepcopy
from email import policy
from email.parser import BytesParser
from pathlib import Path
import socket
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mailprobe import core
from mailprobe import message as mime
from mailprobe import run
from mailprobe.state import Storage, catalog
from mailprobe.ui_settings import Controller

RAW = (b'From: Sender <sender@example.com>\r\n'
       b'To: source@example.com\r\nCc: cc@example.com\r\nBcc: secret@example.com\r\n'
       b'Subject: Test\r\nX-Repeat: one\r\nX-Repeat: two\r\n'
       b'Content-Type: text/plain; charset=us-ascii\r\n\r\nHello\r\n')
TO = "explicit@example.com"


def parse(raw):
    return BytesParser(policy=policy.default).parsebytes(raw)


class MimeTests(unittest.TestCase):
    def test_quick_recipient_explicit_and_unrelated_bytes_unchanged(self):
        result = mime.quick("test.eml", RAW, TO)
        expected = RAW.replace(b"To: source@example.com", f"To: {TO}".encode()).replace(
            b"Bcc: secret@example.com\r\n", b"")
        self.assertEqual(result.raw, expected)
        self.assertEqual(result.recipients, (TO,))
        self.assertEqual(result.sender, "sender@example.com")
        self.assertIn("Bcc stripped", result.warnings[0])
        with self.assertRaises(core.MailProbeError):
            mime.quick("test.eml", RAW, "")
        for invalid in ("<a@b>", "a@@b", "x@example.com\t", "x@example.com\n"):
            with self.subTest(invalid=invalid), self.assertRaises(core.MailProbeError):
                mime.quick("test.eml", RAW, invalid)

    def test_advanced_repeated_custom_headers_and_deleted_occurrence(self):
        edited = {"x-repeat:1": ["X-Repeat", None], "thread-id:0": ["Thread-ID", "A literal value"],
                  "date:0": ["Date", "Auto"]}
        first = mime.advanced("test.eml", RAW, TO, edited, ())
        second = mime.advanced("test.eml", RAW, TO, edited, ())
        a, b = parse(first.raw), parse(second.raw)
        self.assertNotEqual(a["Message-ID"], b["Message-ID"])
        self.assertEqual(a["Thread-ID"], "A literal value")
        self.assertEqual(a.get_all("X-Repeat"), ["one"])
        self.assertEqual(a["Cc"], "cc@example.com")
        self.assertIsNone(a["Bcc"])
        self.assertEqual(first.recipients, (TO,))
        self.assertEqual(a.get_payload(decode=True), b"Hello\r\n")

    def test_explicit_compatible_type_and_conflict(self):
        ok = {"content-type:0": ["Content-Type", "text/plain"]}
        self.assertIn(b"Content-Type: text/plain\r\n", mime.advanced("a.eml", RAW, TO, ok, ()).raw)
        part = mime.build_part("a.bin", {}, b"hello")
        root = {"content-type:0": ["Content-Type", 'multipart/mixed; boundary="mine"']}
        outgoing = mime.advanced("a.eml", RAW, TO, root, (part,))
        self.assertEqual(parse(outgoing.raw).get_boundary(), "mine")
        for edits, parts in ((ok, (part,)), (root, ()), (
                {"content-transfer-encoding:0": ["Content-Transfer-Encoding", "base64"]}, ())):
            with self.assertRaisesRegex(core.MailProbeError, "Content-"):
                mime.advanced("a.eml", RAW, TO, edits, parts)
        duplicate = RAW.replace(b"Content-Type: ", b"Content-Type: text/html\r\nContent-Type: ")
        for parts in ((), (part,)):
            with self.assertRaisesRegex(core.MailProbeError, "(?i)duplicate"):
                mime.advanced("a.eml", duplicate, TO, {}, parts)

    def test_preview_and_round_trip_all_attachment_encodings(self):
        binary = bytes(range(256)) * 2 + b" \t\r\n.\x00"
        examples = (("base64", binary), ("quoted-printable", binary), ("7bit", b"abc\r\n "),
                    ("8bit", b"\xc3\xa9\r\n"), ("", b"ASCII\r\n"))
        for enc, data in examples:
            with self.subTest(enc=enc):
                opts = dict(encoding=enc, disposition="inline", cid="a@example.invalid",
                            filename="café.txt", group="related")
                part = mime.build_part("test.eml", opts, data)
                self.assertIn("application/octet-stream", mime.part_preview("test.eml", opts))
                packet = mime.advanced("test.eml", RAW, TO, {}, (part,))
                doc = parse(packet.raw)
                self.assertEqual(doc.get_content_type(), "multipart/related")
                child = list(doc.iter_parts())[1]
                self.assertEqual(child.get_payload(decode=True), data)
                self.assertEqual(child["Content-ID"], "<a@example.invalid>")
                self.assertEqual(child.get_filename(), "café.txt")
                self.assertEqual(packet.needs_8bit, enc == "8bit")
        for enc in ("", "7bit", "8bit", "binary"):
            with self.subTest(enc=enc), self.assertRaises(core.MailProbeError):
                mime.build_part("file.bin", {"encoding": enc}, binary)

    def test_wrapping_keeps_original_embedded_part_and_alternatives(self):
        template = (b"From: sender@example.com\r\nContent-Type: multipart/mixed; boundary=old\r\n\r\n"
                    b"--old\r\nContent-Type: multipart/alternative; boundary=alt\r\n\r\n"
                    b"--alt\r\nContent-Type: text/plain\r\n\r\nplain\r\n"
                    b"--alt\r\nContent-Type: text/html\r\n\r\n<b>html</b>\r\n--alt--\r\n"
                    b"--old\r\nContent-Type: application/octet-stream\r\n"
                    b"Content-Transfer-Encoding: base64\r\n\r\nAAE=\r\n--old--\r\n")
        related = mime.build_part("rel.png", {"group": "related"}, b"IMAGE")
        mixed = mime.build_part("new.csv", {}, b"A,B\r\n")
        root = parse(mime.advanced("test.eml", template, TO, {}, (related, mixed)).raw)
        self.assertEqual(root.get_content_type(), "multipart/mixed")
        body, old, new = root.iter_parts()
        alt, picture = body.iter_parts()
        self.assertEqual(body.get_content_type(), "multipart/related")
        self.assertEqual(alt.get_content_type(), "multipart/alternative")
        self.assertEqual([p.get_payload(decode=True).strip() for p in alt.iter_parts()],
                         [b"plain", b"<b>html</b>"])
        self.assertEqual(picture.get_payload(decode=True), b"IMAGE")
        self.assertEqual(old.get_payload(decode=True), b"\x00\x01")
        self.assertEqual(new.get_payload(decode=True), b"A,B\r\n")

    def test_html_requires_explicit_sender_and_is_not_edited(self):
        raw = b"<p>Hello!</p>"
        with self.assertRaises(core.MailProbeError):
            mime.quick("draft.html", raw, TO)
        packet = mime.quick("draft.html", raw, TO, "sender@example.com")
        doc = parse(packet.raw)
        self.assertEqual(doc.get_content_type(), "text/html")
        self.assertEqual(doc.get_payload(decode=True).strip(), raw)
        with self.assertRaisesRegex(core.MailProbeError, "UTF-8"):
            mime.quick("draft.html", b"\xff", TO, "sender@example.com")


class PlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        self.templates, self.attachments = directory / "sources", directory / "extras"
        self.templates.mkdir()
        self.attachments.mkdir()
        for index in range(3):
            (self.templates / f"{index}.eml").write_bytes(RAW)
            (self.attachments / f"{index}.dat").write_bytes(bytes([index]))
        self.tr = {r.key: run.TemplateRow(r, True, str(w), to=TO)
                   for r, w in zip(catalog(self.templates, True), (1, 2, 2))}
        self.ar = {r.key: run.AttachmentRow(r, True, route)
                   for r, route in zip(catalog(self.attachments, False), ("all", "random", "random"))}
        self.draft = {"quantity": "99", "templates": self.tr, "attachments": self.ar}

    def test_advanced_keeps_each_templates_to_and_cc_separate(self):
        rows = list(self.tr.values())
        for index, row in enumerate(rows):
            row.to = f"to-{index}@example.invalid"
            row.edits["cc:0"] = ["Cc", f"cc-{index}@example.invalid"]
            row.edits["bcc:0"] = ["Bcc", f"bcc-{index}@example.invalid"]
        self.draft["quantity"] = "3"
        jobs, _ = run.build_plan("advanced", self.draft)
        self.assertEqual(len(jobs), 3)
        for index, job in enumerate(jobs):
            message = job.prepare()
            wire = parse(message.raw)
            self.assertEqual(message.recipients, (f"to-{index}@example.invalid",))
            self.assertEqual(wire["To"], f"to-{index}@example.invalid")
            self.assertEqual(wire["Cc"], f"cc-{index}@example.invalid")
            self.assertIsNone(wire["Bcc"])

    def test_advanced_requires_explicit_to_for_the_affected_template(self):
        self.draft["quantity"] = "3"
        key, row = list(self.tr.items())[1]
        row.to = ""
        with self.assertRaises(run.FormError) as caught:
            run.build_plan("advanced", self.draft)
        self.assertEqual(caught.exception.key, key)
        self.assertIn(row.ref.name, str(caught.exception))

    def test_exact_weight_and_single_random_with_stable_snapshot(self):
        jobs, _ = run.build_plan("advanced", self.draft, choose=lambda pool: pool[1])
        self.assertEqual([sum(j.name == f"{i}.eml" for j in jobs) for i in range(3)], [20, 40, 39])
        (self.attachments / "2.dat").write_bytes(b"changed after preflight")
        doc = parse(jobs[-1].prepare().raw)
        self.assertEqual([c.get_payload(decode=True) for c in list(doc.iter_parts())[1:]], [b"\0", b"\2"])

    def test_zero_weight_allocation_distinct_from_invalid_route(self):
        self.draft["quantity"] = "1"
        row = next(iter(self.ar.values()))
        key, template = next(iter(self.tr.items()))
        row.route = key
        jobs, _ = run.build_plan("advanced", self.draft)
        self.assertEqual(jobs[0].name, "1.eml")
        template.included = False
        with self.assertRaisesRegex(core.MailProbeError, "choose an included"):
            run.build_plan("advanced", self.draft)

    def test_custom_headers_reject_duplicates_and_line_injection(self):
        row = next(iter(self.tr.values()))
        for pairs in ([("Subject", "replacement")], [("X-Group", "first"), ("x-group", "second")],
                      [("X-Test\r\nBcc", "value")], [("X-Test", "header\nBcc: injected@example.invalid")],
                      [("X-Test", "")], [("", "unexpected")]):
            with self.subTest(pairs=pairs), self.assertRaises(run.FormError):
                row.custom_headers = pairs
                run.build_plan("advanced", self.draft)
        row.custom_headers = [("", ""), ("X-Safe", "value")]
        jobs, _ = run.build_plan("advanced", self.draft)
        self.assertEqual(parse(jobs[0].prepare().raw)["X-Safe"], "value")

    def test_advanced_ignores_invalid_custom_draft_on_excluded_template(self):
        row = next(iter(self.tr.values()))
        row.custom_headers = [("Subject", "excluded draft")]
        row.included = False
        with patch.object(type(row.ref), "read", autospec=True, side_effect=type(row.ref).read) as read:
            jobs, _ = run.build_plan("advanced", self.draft)
        self.assertNotIn(row.ref, [call.args[0] for call in read.call_args_list])
        self.assertTrue(all(job.name != row.ref.name for job in jobs))

    def test_pinned_message_id_warning(self):
        first = next(iter(self.tr.values()))
        first.edits["message-id:0"] = ["Message-ID", "<pin@example.com>"]
        _, warnings = run.build_plan("advanced", self.draft)
        self.assertTrue(any("repeats" in note for note in warnings))

    def test_unknown_is_counted_and_no_future_transaction(self):
        jobs, _ = run.build_plan("advanced", self.draft)
        calls = []
        class Transport:
            def send(self, *_):
                calls.append(None)
                return SimpleNamespace(status="unknown", detail="Final reply lost", fatal=True)
        result, _ = run.execute(jobs[:3], (), 1, None, SimpleNamespace(event=threading.Event()),
                                Transport(), lambda *_: None)
        self.assertEqual((result["processed"], result["unknown"], len(calls)), (1, 1, 1))
        self.assertEqual(result["status"], "Unknown acceptance")


class ControllerTests(unittest.TestCase):
    def test_startup_loads_history_and_has_blank_destinations(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                socket, "create_connection", side_effect=AssertionError("Network forbidden")):
            store = Storage(tmp)
            store.append_history(dict(time="now", mode="quick", detail="basic.eml", status="Accepted",
                                      total=1, processed=1, accepted=1, partial=0, refused=0, unknown=0))
            history = []
            root = SimpleNamespace(after=lambda *_: "timer")
            app = SimpleNamespace(root=root, set_history=history.extend,
                                  append_log=lambda _: None, set_status=lambda *_: None)
            controller = Controller(app, storage=store)
            controller.present_initial()
            self.assertEqual(len(history), 1)
            self.assertIn("basic.eml", history[0][1])
            self.assertEqual(controller.quick_to, "")
            self.assertTrue(all(not row.to for row in controller.templates.values()))
