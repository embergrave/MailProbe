"""Desktop controller, Options form and setup dialogs."""
from copy import deepcopy
import configparser
from datetime import datetime
import math
from pathlib import Path
import queue
import re
import threading
import tkinter as tk
from tkinter import filedialog, ttk

import mailprobe as core
import mailprobe_message as message
from mailprobe_run import AttachmentRow, FormError, TemplateRow, Stopping, build_plan, execute, positive
from mailprobe_state import (AttachmentState, FileChanged, Preferences, Setup, StateError,
                             Storage, TemplateState, catalog, resolve_setup, safe_filename)
from mailprobe_transport import CancelToken, Transport

APP_ROOT = Path(__file__).resolve().parent
DEFAULTS = Preferences(str(APP_ROOT / "templates"), str(APP_ROOT / "attachments"))
FIELDS = ("host", "port", "username", "password")
LABELS = ("Endpoint", "Port", "Username", "Password")
SES = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+")


def _config():
    config = configparser.ConfigParser(interpolation=None)
    try:
        with Path("config.ini").open(encoding="utf-8-sig") as stream:
            config.read_file(stream)
        return tuple(config.get("smtp", k, fallback=("587" if k == "port" else "")) for k in FIELDS), (
            config.get("message", "default_file", fallback="")), ""
    except (OSError, ValueError, UnicodeError, configparser.Error):
        return ("", "587", "", ""), "", "Config not available. Set session overrides in Options."


def folder_label(path, kind):
    return f"/{kind}" if path == getattr(DEFAULTS, kind) else path


class Controller:
    def __init__(self, app, *, storage=None, transport=None):
        self.app, self.root = app, app.root
        self.storage = storage if storage is not None else Storage()
        self.transport = transport if transport is not None else Transport()
        self.templates, self.attachments = {}, {}
        self.quick_template, self.selected = None, None
        self.quick_from = self.quick_to = self.advanced_to = ""
        self.use_template = True
        self.quantity = "1"
        self.catalog_warning = ""
        self.visible, self.composer = "quick", "quick"
        self.active_setup = None
        self._clean = None
        self._last_end = None
        self._worker = self._token = None
        self._kind = None
        self._closing = self._stopping = False
        self._events = queue.Queue()
        self._initial = []
        self.config, self.config_file, config_issue = _config()
        if config_issue:
            self._initial.append(config_issue)
        try:
            self.prefs = self.storage.load_preferences(DEFAULTS)
        except StateError as error:
            self.prefs = DEFAULTS
            self._initial.append(str(error))
        try:
            self.history = list(self.storage.load_history())
        except StateError as error:
            self.history = []
            self._initial.append(str(error))
        self.smtp_committed = tuple((True, "") for _ in FIELDS)
        self._options = None
        self._read_catalog(initial=True)
        self._clean = self._stamp()
        self._poll_id = self.root.after(50, self._poll)

    @property
    def busy(self):
        return self._worker is not None

    def _read_catalog(self, initial=False, refresh_changed=True):
        warnings = []
        indexes = {}
        for kind in ("templates", "attachments"):
            path = getattr(self.prefs, kind)
            try:
                if kind == "attachments" and path == DEFAULTS.attachments:
                    try:
                        Path(path).mkdir(exist_ok=True)
                    except OSError:
                        pass
                indexes[kind] = catalog(path, kind == "templates")
            except StateError:
                warnings.append(f"{kind.title()} folder unavailable. Check Options.")
                indexes[kind] = ()
        self.bad_templates = any(w.startswith("Templates") for w in warnings)
        self.bad_attachments = any(w.startswith("Attachments") for w in warnings)
        old_templates, old_attachments = self.templates, self.attachments
        self.templates = {ref.key: (old_templates[ref.key] if ref.key in old_templates and
                                   old_templates[ref.key].ref == ref else TemplateRow(ref))
                          for ref in indexes["templates"]}
        self.attachments = {ref.key: (old_attachments[ref.key] if ref.key in old_attachments and
                                     old_attachments[ref.key].ref == ref else AttachmentRow(ref))
                            for ref in indexes["attachments"]}
        if refresh_changed and not initial:
            for key, row in old_templates.items():
                if key in self.templates and row.ref != self.templates[key].ref:
                    warnings.append(f"{safe_filename(row.ref.name)} changed; review its template settings.")
            for key, row in old_attachments.items():
                if key in self.attachments and row.ref != self.attachments[key].ref:
                    warnings.append(f"{safe_filename(row.ref.name)} changed; review its attachment settings.")
            for row in self.attachments.values():
                if row.route not in ("all", "random") and row.route not in self.templates:
                    row.enabled = False
                    row.route = "all"
                    warnings.append(f"{safe_filename(row.ref.name)} was turned off; its template is unavailable.")
        if self.quick_template not in self.templates:
            self.quick_template = next(iter(self.templates), None)
            if initial and self.config_file:
                try:
                    configured = Path(self.config_file).expanduser().resolve()
                    self.quick_template = next((key for key, row in self.templates.items()
                                                if row.ref.path == configured), self.quick_template)
                except (OSError, ValueError):
                    pass
        if self.selected not in self.templates:
            self.selected = next(iter(self.templates), None)
        self.catalog_warning = " ".join(warnings)

    def _stamp(self):
        return (self.advanced_to, self.quantity, tuple((k, row.included, row.weight,
                                                       deepcopy(row.edits)) for k, row in self.templates.items()),
                tuple((k, row.enabled, row.route, deepcopy(row.options))
                      for k, row in self.attachments.items()))

    def setup_dirty(self):
        return self._stamp() != self._clean

    def _safe_log(self, text):
        # User-authored addresses can appear in filenames and setup labels.
        safe = re.sub(r"[^ <>\t,;:]+@[^ <>\t,;:]+", "[address hidden]", str(text))
        self.app.append_log(safe)

    def _history_view(self):
        def label(row):
            mode = "Quick Send" if row["mode"] == "quick" else "Advanced"
            return f'{mode} · {row["detail"]}' if row["detail"] else mode
        return [(r["time"], label(r), self._outcome(r)) for r in self.history]

    @staticmethod
    def _outcome(r):
        counts = [f'{r[k]} {k}' for k in ("accepted", "partial", "refused", "unknown") if r.get(k)]
        not_attempted = r["total"] - r["processed"]
        if not_attempted:
            counts.append(f"{not_attempted} not attempted")
        return f'{r["status"]} · {", ".join(counts)}' if counts else r["status"]

    def present_initial(self):
        for issue in self._initial:
            self._safe_log(issue)
        self.app.set_history(self._history_view())
        if self.catalog_warning:
            self.app.set_status(self.catalog_warning)

    @staticmethod
    def _validate_settings(*values):
        host, port, username, password = core.validate_smtp(*values)
        if (len(host) > 253 or not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                                      for label in host.rstrip(".").split("."))):
            raise core.MailProbeError("Endpoint must be a hostname or IPv4 address, without a scheme or port.")
        return host, port, username, password

    def _effective(self, pairs):
        values = [configured if use else value for (use, value), configured in zip(pairs, self.config)]
        values[0] = values[0].strip()
        return self._validate_settings(*values)

    def send(self, mode):
        if self.busy or mode not in ("quick", "advanced"):
            return
        total = 1 if mode == "quick" else _nominal_count(self.quantity)
        template = self.templates.get(self.quick_template)
        if mode == "quick":
            draft = dict(template=template.ref if template else None, to=self.quick_to,
                         use_template=self.use_template, **{"from": self.quick_from})
            names = [template.ref.name] if template else []
        else:
            draft = dict(templates=deepcopy(self.templates), attachments=deepcopy(self.attachments),
                         quantity=self.quantity, to=self.advanced_to)
            names = [row.ref.name for row in self.templates.values() if row.included]
        detail = safe_filename(names[0]) if len(names) == 1 else (f"{len(names)} templates" if names else "")
        settings, gap, debug = self.smtp_committed, self.prefs.gap, self.prefs.debug
        unavailable = self.bad_templates or (mode == "advanced" and self.bad_attachments)
        prior, token = self._last_end, CancelToken()

        def work():
            summary = {"total": total, "processed": 0, "accepted": 0, "partial": 0,
                       "refused": 0, "unknown": 0, "status": "Blocked"}
            detail_used = detail
            last_end, refresh, focus = prior, False, None

            def check_stop():
                if token.event.is_set():
                    raise Stopping

            try:
                check_stop()
                if unavailable:
                    raise core.MailProbeError("A required folder is unavailable. Check Options.")
                try:
                    effective = self._effective(settings)
                except core.MailProbeError:
                    raise core.MailProbeError("Check SMTP Endpoint, Port, Username and Password in Options.") from None
                jobs, notes = build_plan(mode, draft, check_stop=check_stop)
                check_stop()
                distinct = tuple(dict.fromkeys(job.name for job in jobs))
                detail_used = (safe_filename(distinct[0]) if len(distinct) == 1
                               else f"{len(distinct)} templates")
                for note in notes:
                    self._events.put(("log", note))
                self._events.put(("log", "SMTP acceptance is not inbox delivery. SES can replace Date and Message-ID."))
                def emit(kind, value):
                    if kind != "debug" or debug:
                        self._events.put(("log" if kind == "debug" else kind, value))
                summary, last_end = execute(jobs, effective, gap, prior, token, self.transport, emit)
            except Stopping:
                summary["status"] = "Stopped"
            except FileChanged as error:
                refresh = True
                self._events.put(("status", str(error)))
                self._events.put(("log", str(error)))
            except (core.MailProbeError, StateError) as error:
                if isinstance(error, FormError):
                    focus = (error.field, error.key)
                self._events.put(("status", str(error)))
                self._events.put(("log", str(error)))
            except Exception as error:
                self._events.put(("log", f"Operation failed ({type(error).__name__}). Check the settings and Log."))
                summary["status"] = "Failed"
            self._events.put(("terminal", (mode, detail_used, summary, last_end, refresh, focus)))

        self._kind, self._token, self._run_mode, self._run_total = "send", token, mode, total
        self._validation_message = ""
        self.app.set_running(mode, total=total)
        self.app.set_status("Validating settings and files…", 0, total)
        self._worker = threading.Thread(target=work, name="MailProbe send")
        self._worker.start()

    def _record(self, mode, detail, summary, last_end, refresh, focus):
        self._last_end = last_end
        record = {key: summary[key] for key in ("status", "total", "processed", "accepted",
                                                "partial", "refused", "unknown")}
        record |= dict(time=datetime.now().astimezone().strftime("%m/%d %H:%M:%S"),
                       mode=mode, detail="[file]" if "@" in detail else detail)
        self.history = [record, *self.history[:49]]
        if refresh:
            self._read_catalog()
            self.app.refresh_catalog()
        self.app.set_history(self._history_view())
        try:
            self.storage.append_history(record)
            note = ""
        except (OSError, StateError) as error:
            note = " History couldn't be saved."
            self._safe_log(str(error) if isinstance(error, StateError) else note.strip())
        result = self._outcome(record)
        if record["status"] == "Accepted":
            result += " · inbox delivery unconfirmed"
        self._safe_log(result)
        if record["status"] == "Blocked" and self._validation_message:
            result = self._validation_message
        self.app.set_status(result + note, record["processed"], record["total"])
        if focus and hasattr(self.app, "focus_problem"):
            self.app.focus_problem(focus[0], key=focus[1])

    def _poll(self):
        if getattr(self, "_pending_terminal", None) is not None:
            self._finish_pending()
        try:
            while True:
                kind, data = self._events.get_nowait()
                if kind == "log":
                    self._safe_log(data)
                elif kind == "status" and not self._stopping:
                    self._validation_message = data
                    self.app.set_status(data)
                elif kind == "progress" and not self._stopping:
                    self.app.set_status(f"Processed {data[0]}/{data[1]}", *data)
                elif kind in ("terminal", "test_done"):
                    self._pending_terminal = (kind, data)
                    self._finish_pending()
        except queue.Empty:
            pass
        if self._closing and not self.busy:
            self.root.destroy()
        else:
            self._poll_id = self.root.after(50, self._poll)

    def _finish_pending(self):
        if self._worker and self._worker.is_alive():
            return
        kind, data = self._pending_terminal
        self._pending_terminal = None
        self._worker = self._token = self._kind = None
        self._stopping = False
        if kind == "terminal":
            self.app.set_running()
            self._record(*data)
        else:
            self._test_status.set(data)
            self._test_button.state(("!disabled",))

    def stop(self):
        if not self.busy or self._stopping:
            return
        self._stopping = True
        self._token.stop()
        if self._kind == "send":
            self.app.set_running(self._run_mode, total=self._run_total, stopping=True)
            self.app.set_status("Stopping… waiting for the current attempt to finish.")
        else:
            self._test_status.set("Stopping connection check…")

    def close(self):
        if self.busy:
            self._closing = True
            self.stop()
        else:
            self.root.after_cancel(self._poll_id)
            self.root.destroy()

    def build_options(self, parent, status_callback):
        self._option_status_callback = status_callback
        self._options = parent
        self._form = {}
        self._use = {}
        self._entries = {}
        self._draft_paths = {}
        self._test_status = tk.StringVar()
        self._gap = tk.StringVar()
        self._debug = tk.BooleanVar()
        self._region = tk.StringVar()
        self._option_ui = {}
        parent.columnconfigure(0, weight=1, uniform="mpoptions")
        parent.columnconfigure(1, weight=1, uniform="mpoptions")
        def card(title, box=parent):
            group = ttk.LabelFrame(box, text=title, padding=12)
            group.columnconfigure(1, weight=1)
            return group
        smtp = self._option_ui["smtp"] = card("SMTP connection")
        right = self._option_ui["right"] = ttk.Frame(parent)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        sending = card("Sending", right)
        sending.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        diagnostic = card("Diagnostics", right)
        diagnostic.grid(row=1, column=0, sticky="nsew")
        files = self._option_ui["files"] = card("File folders")
        for i, (key, label) in enumerate(zip(FIELDS, LABELS)):
            var, use = tk.StringVar(), tk.BooleanVar()
            ttk.Label(smtp, text=label).grid(row=i, column=0, padx=(0, 6), pady=4, sticky="w")
            entry = ttk.Entry(smtp, textvariable=var, show="•" if key == "password" else "", width=18)
            entry.grid(row=i, column=1, sticky="ew", pady=4)
            ttk.Checkbutton(smtp, text="Use config", variable=use,
                            command=lambda key=key: self._use_config(key)).grid(row=i, column=2, padx=(5, 0), sticky="w")
            self._form[key], self._use[key], self._entries[key] = var, use, entry
        ses = ttk.Frame(smtp)
        ttk.Label(ses, text="Region").pack(side="left")
        ttk.Entry(ses, textvariable=self._region, width=13).pack(side="left", fill="x", expand=True, padx=5)
        ttk.Button(ses, text="Use endpoint", command=self._use_region).pack(side="left")
        def toggle_ses():
            if ses.winfo_manager():
                ses.grid_remove()
                helper.configure(text="▸ Amazon SES endpoint helper")
            else:
                ses.grid(row=5, column=0, columnspan=3, sticky="ew", pady=4)
                helper.configure(text="▾ Amazon SES endpoint helper")
        helper = ttk.Button(smtp, text="▸ Amazon SES endpoint helper", command=toggle_ses)
        helper.grid(row=4, column=0, columnspan=3, pady=(8, 2), sticky="w")
        self._test_button = ttk.Button(smtp, text="Test connection", command=self._test_connection)
        self._test_button.grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 2))
        ttk.Label(smtp, textvariable=self._test_status, wraplength=290).grid(row=7, column=0, columnspan=3, sticky="w")
        ttk.Label(sending, text="Time between sends").grid(row=0, column=0, sticky="w")
        ttk.Entry(sending, textvariable=self._gap, width=8).grid(row=0, column=1, padx=8, sticky="w")
        ttk.Label(sending, text="seconds").grid(row=0, column=2, sticky="w")
        ttk.Checkbutton(diagnostic, text="Show debug details in Log", variable=self._debug).grid(row=0, column=0, sticky="w")
        for i, kind in enumerate(("templates", "attachments")):
            ttk.Label(files, text=kind.title()).grid(row=i, column=0, sticky="w", padx=(0, 10), pady=4)
            var = self._draft_paths[kind] = tk.StringVar()
            ttk.Entry(files, textvariable=var, state="readonly", width=12).grid(row=i, column=1, sticky="ew")
            ttk.Button(files, text="Choose folder…", command=lambda kind=kind: self._choose_folder(kind)).grid(row=i, column=2, padx=5)
            ttk.Button(files, text="Default", command=lambda kind=kind: self._set_path(kind, getattr(DEFAULTS, kind))).grid(row=i, column=3)
        self._paths = {}
        for var in (*self._form.values(), *self._use.values(), self._gap, self._debug):
            var.trace_add("write", lambda *_: self._option_changed())
        self.discard_options(announce=False)
        self._arrange_options(900)
        parent.bind("<Configure>", lambda event: self._arrange_options(event.width), add="+")

    def _arrange_options(self, width):
        narrow = width < 665
        if narrow == getattr(self, "_options_narrow", None):
            return
        self._options_narrow = narrow
        boxes = self._option_ui
        boxes["smtp"].grid(row=0, column=0, columnspan=2 if narrow else 1, sticky="nsew",
                           padx=(0, 0 if narrow else 5))
        boxes["right"].grid(row=1 if narrow else 0, column=0 if narrow else 1,
                            columnspan=2 if narrow else 1, sticky="nsew",
                            padx=(0 if narrow else 5, 0), pady=(8 if narrow else 0, 0))
        boxes["files"].grid(row=2 if narrow else 1, column=0, columnspan=2,
                            sticky="ew", pady=(10, 0))

    def _use_config(self, key):
        i = FIELDS.index(key)
        if self._use[key].get():
            self._form[key].set(self.config[i])
            self._entries[key].state(("disabled",))
        else:
            self._entries[key].state(("!disabled",))
        self._option_changed()

    def _use_region(self):
        region = self._region.get().strip()
        if not SES.fullmatch(region):
            self._option_status_callback("Enter an SES region code, such as us-east-1.")
            return
        self._use["host"].set(False)
        self._use_config("host")
        suffix = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
        self._form["host"].set(f"email-smtp.{region}.{suffix}")
        self._entries["host"].focus_set()

    def _set_path(self, kind, path):
        self._paths[kind] = path
        self._draft_paths[kind].set(folder_label(path, kind))
        self._option_changed()

    def _choose_folder(self, kind):
        current = self._paths.get(kind) or str(APP_ROOT)
        choice = filedialog.askdirectory(parent=self.root, initialdir=current, title=f"Choose {kind} folder")
        if choice:
            self._set_path(kind, str(Path(choice).resolve()))

    def _draft_smtp(self):
        return tuple((self._use[key].get(), "" if self._use[key].get() else self._form[key].get())
                     for key in FIELDS)

    def _option_changed(self):
        if getattr(self, "_sync_options", False) or not self._options:
            return
        changed = (self._draft_smtp() != self.smtp_committed or self._debug.get() != self.prefs.debug
                   or self._gap.get() != f"{self.prefs.gap:g}"
                   or any(value != getattr(self.prefs, kind) for kind, value in self._paths.items()))
        self._option_status_callback("Unsaved changes" if changed else "")

    def discard_options(self, announce=True):
        if not self._options:
            return
        self._sync_options = True
        for i, (use, value) in enumerate(self.smtp_committed):
            key = FIELDS[i]
            self._use[key].set(use)
            self._form[key].set(self.config[i] if use else value)
            self._use_config(key)
        self._gap.set(f"{self.prefs.gap:g}")
        self._debug.set(self.prefs.debug)
        for kind in ("templates", "attachments"):
            self._set_path(kind, getattr(self.prefs, kind))
        self._sync_options = False
        self._option_status_callback("Changes discarded." if announce else "")

    def _test_connection(self):
        if self.busy:
            self._test_status.set("Wait for the current operation first.")
            return
        try:
            settings = self._effective(self._draft_smtp())
        except core.MailProbeError as error:
            self._test_status.set(str(error))
            return
        token = CancelToken()
        def work():
            try:
                value = self.transport.check(settings, token, lambda _: None).detail
            except Exception as error:
                value = f"Connection check failed ({type(error).__name__}). No email sent."
            self._events.put(("test_done", value))
        self._kind, self._token = "test", token
        self._test_button.state(("disabled",))
        self._test_status.set("Checking TLS and authentication…")
        self._worker = threading.Thread(target=work, name="MailProbe connection check")
        self._worker.start()

    def save_options(self):
        if not self._options:
            return
        try:
            entered = self._gap.get().strip()
            if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", entered):
                raise ValueError
            gap = float(entered)
            if not math.isfinite(gap) or not 1 <= gap <= 600:
                raise ValueError
        except ValueError:
            self._option_status_callback("Time between sends must be 1–600 seconds.")
            return
        new = Preferences(self._paths["templates"], self._paths["attachments"], gap, self._debug.get())
        pairs = self._draft_smtp()
        try:
            actual = tuple(configured if use else value
                           for (use, value), configured in zip(pairs, self.config))
            # Missing INI values aren't drafts; only reject invalid explicitly entered fields.
            sample = tuple((actual[i] if not use else fallback) for i, ((use, _), fallback)
                           in enumerate(zip(pairs, ("example.invalid", "587", "placeholder", "placeholder"))))
            self._validate_settings(*sample)
            if new != self.prefs:
                self.storage.save_preferences(new)
        except (core.MailProbeError, StateError) as error:
            self._option_status_callback(str(error))
            return
        folders_changed = (new.templates, new.attachments) != (self.prefs.templates, self.prefs.attachments)
        self.prefs, self.smtp_committed = new, pairs
        self._read_catalog()
        self.app.refresh_catalog()
        if self.catalog_warning:
            self._safe_log(self.catalog_warning)
        if folders_changed:
            self.active_setup = None
        self._gap.set(f"{gap:g}")
        self._option_status_callback(self.catalog_warning or "Options saved.")

    def _save_record(self, name):
        value = self.advanced_to
        message.value_line(value)
        quantity = positive(self.quantity, "Quantity", 99)
        return Setup(name, value, quantity,
                     tuple(TemplateState(r.ref, r.included, positive(r.weight, f"{r.ref.name} weight"),
                                         deepcopy(r.edits)) for r in self.templates.values()),
                     tuple(AttachmentState(r.ref, r.enabled, r.route, deepcopy(r.options))
                           for r in self.attachments.values()))

    def open_setup(self, save):
        dialog = tk.Toplevel(self.root)
        dialog.title("Save setup" if save else "Load setup")
        dialog.transient(self.root)
        dialog.resizable(True, False)
        dialog.columnconfigure(0, weight=1)
        pane = ttk.Frame(dialog, padding=14)
        pane.grid(sticky="nsew")
        pane.columnconfigure(0, weight=1)
        status = tk.StringVar()
        field = None
        if save:
            name = tk.StringVar(value=self.active_setup or "")
            ttk.Label(pane, text="Setup name").grid(row=0, column=0, sticky="w")
            field = ttk.Entry(pane, textvariable=name, width=41)
            field.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        else:
            items = ()
            content = ttk.Frame(pane)
            content.grid(row=0, column=0, sticky="ew")
            content.columnconfigure(0, weight=1)
            field = tk.Listbox(content, height=7, width=44, exportselection=False)
            scroll = ttk.Scrollbar(content, orient="vertical", command=field.yview)
            field.configure(yscrollcommand=scroll.set)
            try:
                items = self.storage.load_setups()
            except StateError as error:
                status.set(str(error))
            if items:
                field.grid(row=0, column=0, sticky="ew")
                scroll.grid(row=0, column=1, sticky="ns")
                for item in items:
                    field.insert("end", item.name)
                field.selection_set(0)
            elif not status.get():
                status.set("No saved setups yet.")
        notes = tk.Text(pane, width=40, height=4, wrap="word", bd=0,
                        relief="flat", background="#f0f0f0")
        notes.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        def set_note(*_):
            notes.configure(state="normal")
            notes.delete("1.0", "end")
            notes.insert("1.0", status.get())
            notes.configure(state="disabled")
        status.trace_add("write", set_note)
        set_note()
        footer = ttk.Frame(pane)
        footer.grid(row=3, column=0, sticky="e", pady=(8, 0))
        invoker = self.root.focus_get()
        def close():
            dialog.destroy()
            if invoker and invoker.winfo_exists():
                invoker.focus_set()
        ttk.Button(footer, text="Cancel", command=close).pack(side="left", padx=(0, 6))
        resolution = None
        def selection(*_):
            nonlocal resolution
            if save or not field.curselection():
                return
            try:
                row = items[field.curselection()[0]]
                resolution = resolve_setup(row, tuple(r.ref for r in self.templates.values()),
                                           tuple(r.ref for r in self.attachments.values()))
                confirm.configure(text="Load" if resolution.complete else "Load available files")
                changes = ("Loading replaces unsaved Advanced changes.",) if self.setup_dirty() else ()
                status.set("\n".join((*changes, *resolution.issues)))
            except StateError as error:
                resolution = None
                status.set(str(error))
        def apply():
            if save:
                try:
                    record = self._save_record(name.get().strip())
                    self.storage.save_setup(record, self.active_setup)
                except (StateError, core.MailProbeError) as error:
                    status.set(str(error))
                    field.focus_set()
                    return
                self.active_setup, self._clean = record.name, self._stamp()
                self.app.set_status("Setup saved.")
            elif resolution:
                was_complete = resolution.complete
                selection()
                if not resolution or (was_complete and not resolution.complete):
                    return
                row = resolution.setup
                self.templates = {r.ref.key: TemplateRow(r.ref, r.included, str(r.weight), deepcopy(r.edits))
                                  for r in row.templates}
                self.attachments = {r.ref.key: AttachmentRow(r.ref, r.enabled, r.route, deepcopy(r.options))
                                    for r in row.attachments}
                self.advanced_to, self.quantity = row.advanced_to, str(row.quantity)
                self.selected = next((k for k, r in self.templates.items() if r.included),
                                     next(iter(self.templates), None))
                self.active_setup = row.name if resolution.complete else None
                self._clean = self._stamp() if resolution.complete else None
                summary = "Setup loaded." if resolution.complete else "Loaded available files only. See Log."
                self.app.set_status(summary)
                for issue in resolution.issues:
                    self._safe_log(issue)
            else:
                return
            self.app.refresh_catalog()
            close()
        confirm = ttk.Button(footer, text="Save" if save else "Load", command=apply,
                             style="MP.Primary.TButton")
        confirm.pack(side="left")
        if not save:
            if not items:
                confirm.state(("disabled",))
            else:
                field.bind("<<ListboxSelect>>", selection)
                selection()
        dialog.bind("<Return>", lambda _: apply())
        dialog.bind("<Escape>", lambda _: close())
        dialog.protocol("WM_DELETE_WINDOW", close)
        dialog.grab_set()
        if field.winfo_manager():
            field.focus_set()


def _nominal_count(value):
    try:
        return positive(value, "Quantity", 99)
    except core.MailProbeError:
        return 0
