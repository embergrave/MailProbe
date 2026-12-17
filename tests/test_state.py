"""Filesystem/persistence tests with no Tk, SMTP, or user paths."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mailprobe.state import (AttachmentState, FileChanged, FileStamp, Preferences, Setup,
                             StateError, Storage, TemplateState, _probe, catalog, resolve_setup)


class StateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.templates = self.root / "templates"
        self.attachments = self.root / "attachments"
        self.templates.mkdir()
        self.attachments.mkdir()
        self.data = self.root / "MailProbe"
        self.storage = Storage(self.data)
        self.defaults = Preferences(str(self.templates), str(self.attachments))
        self.first = self.templates / "Example.EML"
        self.first.write_bytes(b"From: source@example.invalid\r\nTo: imported@example.invalid\r\n"
                               b"Subject: Fixture\r\n\r\nBODY-SENTINEL")
        self.extra = self.attachments / "inline.png"
        self.extra.write_bytes(b"FIXTURE-BYTES")

    def setup(self):
        t, = catalog(self.templates, templates=True)
        a, = catalog(self.attachments, templates=False)
        return Setup("Regression", "", 2,
                     (TemplateState(t, True, 3, {"subject:0": ["Subject", "My test"],
                                                 "bcc:0": ["Bcc", "edited@example.invalid"]},
                                    to="explicit@example.invalid"),),
                     (AttachmentState(a, True, t.key, {"encoding": "base64", "group": "related"}),))

    def test_catalog_filters_and_sorts_direct_regular_files(self):
        (self.templates / "AA.Html").write_bytes(b"<p>template</p>")
        (self.templates / "zzz.MIME").write_bytes(b"not parsed by catalog")
        (self.templates / "zz-not-a-template.txt").touch()
        (self.templates / "directory.eml").mkdir()
        (self.templates / "directory.eml" / "nested.eml").touch()
        (self.attachments / ".gitkeep").touch()
        self.assertEqual([x.name for x in catalog(self.templates, True)],
                         ["AA.Html", "Example.EML", "zzz.MIME"])
        self.assertEqual([x.name for x in catalog(self.attachments, False)], ["inline.png"])
        self.assertEqual(catalog(self.templates / "directory.eml", False)[0].name, "nested.eml")
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(catalog(empty, False), ())
        with self.assertRaisesRegex(StateError, "Folders in Options"):
            catalog(self.root / "missing", False)
        with self.assertRaises(StateError):
            catalog("", False)

    def test_symlinks_are_not_indexed_and_replacement_is_rejected(self):
        ref, = catalog(self.templates, True)
        link = self.templates / "link.eml"
        try:
            link.symlink_to(self.first)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        self.assertEqual(catalog(self.templates, True), (ref,))
        move = self.templates / "moved.eml"
        self.first.rename(move)
        self.first.symlink_to(move)
        with self.assertRaises(FileChanged):
            ref.read()

    def test_catalog_stamp_matches_path_and_open_handle(self):
        ref, = catalog(self.templates, True)
        self.assertEqual(ref.stamp, FileStamp.of(self.first.lstat()))
        with self.first.open("rb") as source:
            self.assertTrue(ref.stamp.matches_handle(FileStamp.of(os.fstat(source.fileno()))))
        self.assertIn(b"BODY-SENTINEL", ref.read())

    def test_setup_probe_uses_the_same_windows_handle_comparison_as_read(self):
        ref, = catalog(self.templates, True)

        class WindowsHandles:
            name = "nt"
            changed_mtime = False

            def __getattr__(self, key):
                return getattr(os, key)

            def fstat(self, fd):
                observed = os.fstat(fd)
                return SimpleNamespace(
                    st_mode=observed.st_mode, st_dev=observed.st_dev, st_ino=observed.st_ino,
                    st_size=observed.st_size,
                    st_mtime_ns=observed.st_mtime_ns + int(self.changed_mtime),
                    st_ctime_ns=ref.stamp.ctime_ns + 1,
                    st_file_attributes=getattr(observed, "st_file_attributes", 0),
                )

        handles = WindowsHandles()
        with patch("mailprobe.state.os", handles):
            _probe(ref)
            self.assertIn(b"BODY-SENTINEL", ref.read())
            handles.changed_mtime = True
            with self.assertRaises(FileChanged):
                _probe(ref)
            with self.assertRaises(FileChanged):
                ref.read()

    def test_read_rejects_unreadable_or_changed_file_and_accepts_current_bytes(self):
        ref, = catalog(self.templates, True)
        self.assertIn(b"BODY-SENTINEL", ref.read())
        with patch("mailprobe.state.os.open", side_effect=PermissionError):
            with self.assertRaisesRegex(FileChanged, "Example.EML"):
                ref.read()
        self.first.write_bytes(b"changed")
        with self.assertRaisesRegex(FileChanged, "changed"):
            ref.read()
        new_ref, = catalog(self.templates, True)
        self.assertEqual(new_ref.read(), b"changed")
        self.assertEqual(new_ref.key, ref.key)
        self.assertNotEqual(new_ref.stamp, ref.stamp)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO unavailable")
    def test_non_regular_replacement_is_not_followed_or_opened(self):
        ref, = catalog(self.templates, True)
        self.first.unlink()
        os.mkfifo(self.first)
        self.assertEqual(catalog(self.templates, True), ())
        with patch("mailprobe.state.os.open", side_effect=AssertionError("nonregular file opened")):
            with self.assertRaises(FileChanged):
                ref.read()

    def test_read_detects_mutation_during_the_single_payload_read(self):
        ref, = catalog(self.templates, True)
        fdopen = os.fdopen
        calls = []

        class MutatingReader:
            def __init__(inner, fd, mode):
                inner.file = fdopen(fd, mode)
            def __enter__(inner):
                return inner
            def __exit__(inner, *args):
                inner.file.close()
            def read(inner, *args):
                calls.append("read")
                data = inner.file.read(*args)
                self.first.write_bytes(data + b"!")
                return data
            def fileno(inner):
                return inner.file.fileno()

        with patch("mailprobe.state.os.fdopen", MutatingReader):
            with self.assertRaisesRegex(FileChanged, "changed"):
                ref.read()
        self.assertEqual(calls, ["read"])

    def test_setup_round_trip_explicit_destination_only_and_read_only_resolution(self):
        original = self.setup()
        self.storage.save_setup(original)
        payload = (self.data / "setups.json").read_text()
        self.assertIn("explicit@example.invalid", payload)
        self.assertIn("edited@example.invalid", payload)
        for secret in ("imported@example.invalid", "source@example.invalid", "BODY-SENTINEL",
                       "FIXTURE-BYTES", '"password"'):
            self.assertNotIn(secret, payload)
        reopened = Storage(self.data)
        self.assertEqual(reopened.load_preferences(self.defaults), self.defaults)
        self.assertEqual(reopened.load_history(), ())
        loaded, = reopened.load_setups()
        self.assertEqual(loaded, original)
        plan = resolve_setup(loaded, catalog(self.templates, True), catalog(self.attachments, False))
        self.assertTrue(plan.complete)
        self.assertEqual(plan.setup, original)
        self.assertEqual((self.data / "setups.json").read_text(), payload)

    def test_legacy_shared_to_only_restores_on_included_templates(self):
        other = self.templates / "Second.eml"
        other.write_bytes(self.first.read_bytes())
        refs = catalog(self.templates, templates=True)
        self.storage.save_setup(Setup("Legacy", "", 1,
                                      tuple(TemplateState(ref, i == 0) for i, ref in enumerate(refs)), ()))
        file = self.data / "setups.json"
        legacy = json.loads(file.read_text())
        row = legacy["data"][0]
        row["advanced_to"] = "legacy@example.invalid"
        for template in row["templates"]:
            del template["to"]
        file.write_text(json.dumps(legacy))
        loaded, = self.storage.load_setups()
        self.assertEqual([item.to for item in loaded.templates], ["legacy@example.invalid", ""])
        self.assertEqual(json.loads(file.read_text()), legacy)

    def test_partial_never_uses_same_basename_in_wrong_folder(self):
        saved = self.setup()
        self.storage.save_setup(saved)
        other = self.root / "different"
        other.mkdir()
        (other / self.first.name).write_bytes(self.first.read_bytes())
        expected = (self.data / "setups.json").read_bytes()
        plan = resolve_setup(saved, catalog(other, True), catalog(self.attachments, False))
        self.assertFalse(plan.complete)
        self.assertIn("not in the configured folder", plan.issues[0])
        self.assertIn("target is unavailable", plan.issues[1])
        self.assertFalse(plan.setup.templates[0].included)
        self.assertEqual(plan.setup.templates[0].edits, {})
        self.assertFalse(plan.setup.attachments[0].enabled)
        self.assertEqual(plan.setup.advanced_to, saved.advanced_to)
        self.assertEqual((self.data / "setups.json").read_bytes(), expected)

    def test_partial_reports_changed_and_unreadable_files_without_discarding_safe_rows(self):
        saved = self.setup()
        self.extra.write_bytes(b"CHANGED")
        plan = resolve_setup(saved, catalog(self.templates, True), catalog(self.attachments, False))
        self.assertTrue(plan.setup.templates[0].included)
        self.assertFalse(plan.setup.attachments[0].enabled)
        self.assertIn("changed since", plan.issues[0])
        with patch("mailprobe.state.os.open", side_effect=PermissionError):
            plan = resolve_setup(saved, catalog(self.templates, True), catalog(self.attachments, False))
        self.assertIn("unreadable or changed", plan.issues[0])
        self.assertFalse(plan.setup.templates[0].included)

    def test_casefolded_name_collision_requires_active_setup(self):
        saved = self.setup()
        self.storage.save_setup(saved)
        other = Setup("REGRESSION", "", 1, (), ())
        with self.assertRaisesRegex(StateError, "name is in use"):
            self.storage.save_setup(other, active_name="Other")
        self.assertEqual(self.storage.load_setups(), (saved,))
        self.storage.save_setup(other, active_name="Regression")
        self.assertEqual(self.storage.load_setups(), (other,))

    def test_preferences_validation_atomic_write_and_independent_corruption(self):
        self.storage.save_preferences(self.defaults)
        self.storage.save_setup(self.setup())
        original = (self.data / "preferences.json").read_bytes()
        changed = Preferences(str(self.templates), str(self.attachments), 12.5, True)
        with patch("mailprobe.state.os.replace", side_effect=PermissionError):
            with self.assertRaisesRegex(StateError, "previous file"):
                self.storage.save_preferences(changed)
        self.assertEqual((self.data / "preferences.json").read_bytes(), original)
        self.assertEqual(list(self.data.glob("*.tmp")), [])
        self.storage.save_preferences(changed)
        self.assertEqual(self.storage.load_preferences(self.defaults), changed)
        with self.assertRaises(StateError):
            self.storage.save_preferences(Preferences(str(self.templates), str(self.attachments), float("nan")))
        corrupted = self.data / "setups.json"
        invalid = '{"version":1,"version":1,"data":[]}'
        corrupted.write_text(invalid)
        with self.assertRaisesRegex(StateError, "existing file unchanged"):
            self.storage.load_setups()
        with self.assertRaises(StateError):
            self.storage.save_setup(self.setup())
        self.assertEqual(corrupted.read_text(), invalid)
        self.assertEqual(self.storage.load_preferences(self.defaults), changed)
        self.assertEqual(self.storage.load_history(), ())

    def test_setup_reference_schema_fails_before_loading_and_stays_intact(self):
        saved = self.setup()
        self.storage.save_setup(saved)
        file = self.data / "setups.json"
        corrupt = json.loads(file.read_text())
        corrupt["data"][0]["attachments"][0]["route"] = str(self.root / "not-registered.eml")
        text = json.dumps(corrupt)
        file.write_text(text)
        with self.assertRaises(StateError):
            self.storage.load_setups()
        self.assertEqual(file.read_text(), text)

    def test_history_is_bounded_separate_and_rejects_secret_fields(self):
        # Use repeat insertions, not a forged JSON fixture, to exercise the cap.
        row = {"time": "2026-12-15 13:00", "mode": "Quick Send", "detail": "case.eml",
               "status": "Accepted by SMTP", "total": 1, "processed": 1, "accepted": 1,
               "partial": 0, "refused": 0, "unknown": 0}
        for i in range(52):
            self.storage.append_history(row | {"detail": f"case-{i}.eml"})
        self.storage.append_history(row | {"detail": "label@example.invalid"})
        history = Storage(self.data).load_history()
        self.assertEqual(len(history), 50)
        self.assertEqual(history[0]["detail"], "file")
        self.assertEqual(history[1]["detail"], "case-51.eml")
        self.assertEqual(history[-1]["detail"], "case-3.eml")
        with self.assertRaises(StateError):
            self.storage.append_history(row | {"password": "SECRET"})
        raw = (self.data / "history.json").read_text()
        self.assertNotIn("label@example.invalid", raw)
        self.assertNotIn("SECRET", raw)


if __name__ == "__main__":
    unittest.main()
