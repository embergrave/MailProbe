"""MailProbe's single-window Tk desktop interface."""

import re
import tkinter as tk
from tkinter import ttk

from mailprobe_message import PINNED, STANDARD, attachment_defaults, headers_for, part_preview


BLUE = "#1d4ed8"
SURFACE = "#f0f0f0"
LINE = "#c4cbd5"
INK = "#172338"
MUTED = "#4b5870"
WARN = "#8a4712"
HEADING = ("Segoe UI", 10, "bold")
SOURCE_COLOR = {"Imported": "#eaf1ff", "Default": "#eceff3", "Edited": "#ffffff", "Suppressed": "#eceff3"}


class Hint:
    """Expose compact control labels and field states on hover and keyboard focus."""
    def __init__(self, widget, text):
        self.widget, self.text = widget, text
        self.timer = self.tip = None
        for event in ("<Enter>", "<FocusIn>"):
            widget.bind(event, self.schedule, add="+")
        for event in ("<Leave>", "<FocusOut>", "<KeyPress>", "<Destroy>"):
            widget.bind(event, self.hide, add="+")

    def schedule(self, _event=None):
        self.hide()
        self.timer = self.widget.after(650, self.show)

    def show(self):
        self.timer = None
        if not self.widget.winfo_viewable():
            return
        message = self.text() if callable(self.text) else self.text
        if not message:
            return
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        ttk.Label(self.tip, text=message, padding=(7, 4), relief="solid", wraplength=295).pack()
        self.tip.update_idletasks()
        x = min(self.widget.winfo_rootx(), self.widget.winfo_screenwidth() - self.tip.winfo_reqwidth() - 5)
        y_below = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        y = y_below if y_below + self.tip.winfo_reqheight() < self.widget.winfo_screenheight() else self.widget.winfo_rooty() - self.tip.winfo_reqheight() - 3
        self.tip.geometry(f"+{max(0, x)}+{max(0, y)}")

    def hide(self, _event=None):
        if self.timer is not None:
            self.widget.after_cancel(self.timer)
            self.timer = None
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


class ScrollArea(ttk.Frame):
    """Standard widgets inside an independently scrolling region."""
    def __init__(self, parent):
        super().__init__(parent, style="MP.TFrame")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, borderwidth=0, highlightthickness=0, background=SURFACE, height=1, width=1, takefocus=False)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.canvas.configure(yscrollcommand=self._scroll)
        self.body = ttk.Frame(self.canvas, style="MP.TFrame")
        self.body.columnconfigure(0, weight=1)
        self.body_window = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.canvas.bind("<Configure>", self._resize)
        self.body.bind("<Configure>", self._region)
        top = self.winfo_toplevel()
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            top.bind(seq, self._wheel, add="+")
        top.bind("<FocusIn>", self._focus, add="+")

    def _scroll(self, first, last):
        self.scrollbar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            self.scrollbar.grid_remove()
        elif not self.scrollbar.winfo_manager():
            self.scrollbar.grid(row=0, column=1, sticky="ns")

    def _resize(self, event):
        self.canvas.itemconfigure(self.body_window, width=event.width)
        self._region()

    def _region(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _inside(self, widget):
        while widget is not None:
            if widget is self.body or widget is self.canvas:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _wheel(self, event):
        if (self.winfo_ismapped() and self._inside(event.widget) and
                self.scrollbar.winfo_manager() and not isinstance(event.widget, (tk.Text, tk.Listbox, ttk.Combobox, ttk.Spinbox))):
            delta = 1 if getattr(event, "num", 0) == 4 or event.delta > 0 else -1
            steps = max(1, abs(int(event.delta / 120))) if event.delta else 1
            self.canvas.yview_scroll(-delta * steps, "units")
            return "break"

    def _focus(self, event):
        target = event.widget
        if target is self.canvas or not self.winfo_ismapped() or not self._inside(target):
            return
        region = self.canvas.bbox("all")
        if not region or region[3] <= 0:
            return
        top = target.winfo_rooty() - self.canvas.winfo_rooty()
        bottom = top + target.winfo_height()
        viewport = self.canvas.winfo_height()
        if top < 0:
            self.canvas.yview_moveto(max(0, self.canvas.canvasy(top - 4)) / region[3])
        elif bottom > viewport:
            self.canvas.yview_moveto(max(0, self.canvas.canvasy(bottom - viewport + 4)) / region[3])


class MailProbeApp:
    def __init__(self, root, controller_factory=None):
        if controller_factory is None:
            from mailprobe_ui_settings import Controller
            controller_factory = Controller
        self.root = root
        self.view = "quick"
        self.composer = "quick"
        self.active_mode = None
        self.active_total = 1
        self.stopping = False
        self._syncing = False
        self._reflow_id = None
        self._wide = None
        self._header_cache = {}
        self._header_entries = {}
        self._attachment_entries = {}
        self._template_entries = {}
        self._locked_widgets = []
        self._run_locked = {}
        self.status = tk.StringVar(root, "Ready. Enter To, then Send.")
        self.options_status = tk.StringVar(root, "")
        self.progress_text = tk.StringVar(root, "")
        self.count = tk.StringVar(root, "1")
        self.root.title("MailProbe")
        width = min(850, max(480, root.winfo_screenwidth() - 48))
        height = min(730, max(525, root.winfo_screenheight() - 100))
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(min(485, width), min(515, height))
        root.option_add("*Font", "{Segoe UI} 10")
        self._styles()
        self._chrome()
        self._build_quick()
        self._build_advanced()
        self._build_log()
        self.model = controller_factory(self)
        self.model.build_options(self.options_scroll.body, self.set_options_status)
        self.root.protocol("WM_DELETE_WINDOW", self.model.close)
        self.root.bind("<Configure>", self._schedule_reflow, add="+")
        self.refresh_catalog()
        self.show_view("quick")
        self.model.present_initial()

    def _styles(self):
        style = ttk.Style(self.root)
        style.configure("MP.TFrame", background=SURFACE)
        style.configure("MP.TLabel", background=SURFACE, foreground=INK)
        style.configure("MP.Muted.TLabel", background=SURFACE, foreground=MUTED)
        style.configure("MP.Warn.TLabel", background=SURFACE, foreground=WARN)
        style.configure("MP.TCheckbutton", background=SURFACE)
        for name, bg, active, down, focus in (
            ("Primary", BLUE, "#245ee4", "#163aa8", "#ffffff"),
            ("Stop", "#a11f2d", "#b62a38", "#851622", "#ffffff"),
            ("Selected", "#dce7ff", "#d0dfff", "#c6d6ff", BLUE),
        ):
            prefix = f"MP.{name}"
            element = f"{prefix}.border"
            if element not in style.element_names():
                style.element_create(element, "from", "clam", "Button.border")
            style.layout(f"{prefix}.TButton", [(element, {"sticky": "nswe", "children": [
                ("Button.focus", {"sticky": "nswe", "children": [
                    ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})
                ]})
            ]})])
            style.configure(f"{prefix}.TButton", background=bg, foreground=INK if name == "Selected" else "white",
                            bordercolor=bg, lightcolor=bg, darkcolor=bg, borderwidth=1, padding=(8, 4),
                            focusthickness=2, focuscolor=focus)
            style.map(f"{prefix}.TButton", background=[("disabled", "#dbe0e8"), ("pressed", down), ("active", active)],
                      foreground=[("disabled", "#505b6d")])

    def _chrome(self):
        self.shell = ttk.Frame(self.root, style="MP.TFrame", padding=(12, 10, 12, 10))
        self.shell.pack(fill="both", expand=True)
        self.shell.columnconfigure(0, weight=1)
        self.shell.rowconfigure(2, weight=1)
        bar = ttk.Frame(self.shell, style="MP.TFrame")
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        bar.columnconfigure(3, weight=1)
        self.mode_buttons = {}
        for col, (mode, label, help_text) in enumerate((
            ("quick", "Quick Send", "Quick Send"), ("advanced", "Advanced", "Advanced"), ("options", "⚙", "Options"),
        )):
            button = ttk.Button(bar, text=label, width=3 if mode == "options" else 11,
                                command=lambda m=mode: self.show_view(m))
            button.grid(row=0, column=col, sticky="w", padx=(0, 3))
            self.mode_buttons[mode] = button
            if mode == "options":
                Hint(button, help_text)
        self.setup_bar = ttk.Frame(bar, style="MP.TFrame")
        self.setup_bar.grid(row=0, column=4, sticky="e")
        self.save_setup = ttk.Button(self.setup_bar, text="▣ Save", width=7, command=lambda: self.model.open_setup(True))
        self.load_setup = ttk.Button(self.setup_bar, text="▱ Load", width=7, command=lambda: self.model.open_setup(False))
        self.save_setup.pack(side="left", padx=(0, 4))
        self.load_setup.pack(side="left")
        Hint(self.save_setup, lambda: "Save setup (unsaved changes)" if self.model.setup_dirty() else "Save setup")
        Hint(self.load_setup, "Load setup")
        ttk.Separator(self.shell).grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self.view_host = ttk.Frame(self.shell, style="MP.TFrame")
        self.view_host.grid(row=2, column=0, sticky="nsew")
        self.view_host.columnconfigure(0, weight=1)
        self.view_host.rowconfigure(0, weight=1)
        self.views = {}
        for mode in ("quick", "advanced", "options", "log"):
            pane = ttk.Frame(self.view_host, style="MP.TFrame")
            pane.columnconfigure(0, weight=1)
            pane.rowconfigure(0, weight=1)
            self.views[mode] = pane
        self.options_scroll = ScrollArea(self.views["options"])
        self.options_scroll.grid(row=0, column=0, sticky="nsew")
        self.footer = ttk.Frame(self.shell, style="MP.TFrame")
        self.footer.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        self.footer.columnconfigure(0, weight=1)
        self.status_area = ttk.Frame(self.footer, style="MP.TFrame")
        self.status_area.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.status_area.columnconfigure(0, weight=1)
        self.status_label = ttk.Label(self.status_area, textvariable=self.status, style="MP.TLabel", wraplength=480)
        self.status_label.grid(row=0, column=0, sticky="w")
        self.progress_count = ttk.Label(self.status_area, textvariable=self.progress_text, style="MP.Muted.TLabel", padding=(5, 0, 0, 0))
        self.progress_count.grid(row=0, column=1, sticky="e")
        self.progress = ttk.Progressbar(self.status_area, mode="determinate", maximum=1, value=0)
        self.progress.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        self.option_feedback = ttk.Label(self.footer, textvariable=self.options_status, style="MP.TLabel", wraplength=410)
        self.option_feedback.grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.log_button = ttk.Button(self.footer, text="Log", width=5, command=self._toggle_log)
        self.log_button.grid(row=0, column=1, sticky="ns", padx=(0, 5))
        self.send_control = ttk.Frame(self.footer, style="MP.TFrame")
        self.send_control.grid(row=0, column=2, sticky="ns")
        self.send_button = ttk.Button(self.send_control, command=self._send_or_stop)
        self.send_button.pack(side="left", fill="y")
        self.quantity_entry = ttk.Entry(self.send_control, width=4, justify="center", textvariable=self.count)
        self.quantity_entry.pack(side="left", fill="y")
        self.count.trace_add("write", self._count_changed)
        Hint(self.quantity_entry, lambda: "Quick Send quantity: always 1" if self._send_mode() == "quick" else "Advanced send quantity: 1–99")
        self.option_actions = ttk.Frame(self.footer, style="MP.TFrame")
        self.option_actions.grid(row=0, column=2, sticky="nsew")
        self.discard_options_button = ttk.Button(self.option_actions, text="Discard", command=lambda: self.model.discard_options())
        self.save_options_button = ttk.Button(self.option_actions, text="Save options", style="MP.Primary.TButton", command=lambda: self.model.save_options())
        self.discard_options_button.pack(side="left", fill="y", padx=(0, 4))
        self.save_options_button.pack(side="left", fill="y")

    def _build_quick(self):
        parent = self.views["quick"]
        parent.rowconfigure(0, weight=0)
        parent.rowconfigure(1, weight=1)
        fields = ttk.Frame(parent, style="MP.TFrame", padding=(2, 0, 2, 8))
        fields.grid(row=0, column=0, sticky="ew")
        fields.columnconfigure(1, weight=1)
        self.quick_template = tk.StringVar(self.root)
        self.quick_from = tk.StringVar(self.root)
        self.use_template = tk.BooleanVar(self.root, True)
        self.quick_to = tk.StringVar(self.root)
        for index, title in enumerate(("Template", "From", "To")):
            ttk.Label(fields, text=title, style="MP.TLabel", width=10).grid(row=index, column=0, sticky="w", pady=3)
        self.template_combo = ttk.Combobox(fields, state="readonly", textvariable=self.quick_template)
        self.template_combo.grid(row=0, column=1, columnspan=2, sticky="ew", pady=3)
        self.template_combo.bind("<<ComboboxSelected>>", self._quick_selection)
        self.quick_from_entry = ttk.Entry(fields, textvariable=self.quick_from)
        self.quick_from_entry.grid(row=1, column=1, sticky="ew", pady=3)
        self.use_template_button = ttk.Checkbutton(fields, text="Use template", variable=self.use_template,
                                                   style="MP.TCheckbutton", command=self._quick_source_changed)
        self.use_template_button.grid(row=1, column=2, sticky="w", padx=(7, 0))
        self.quick_to_entry = ttk.Entry(fields, textvariable=self.quick_to)
        self.quick_to_entry.grid(row=2, column=1, columnspan=2, sticky="ew", pady=3)
        self.quick_to_entry.bind("<Return>", self._enter_send)
        self.quick_from.trace_add("write", lambda *_: self._quick_value("quick_from", self.quick_from) if not self.use_template.get() else None)
        self.quick_to.trace_add("write", lambda *_: self._quick_value("quick_to", self.quick_to))
        self.quick_note = tk.StringVar(self.root)
        self.quick_feedback = ttk.Frame(fields, style="MP.TFrame")
        self.quick_feedback.grid(row=3, column=1, columnspan=2, sticky="ew")
        self.quick_feedback.columnconfigure(0, weight=1)
        ttk.Label(self.quick_feedback, textvariable=self.quick_note, style="MP.Warn.TLabel", wraplength=480).grid(row=0, column=0, sticky="w")
        self.quick_options = ttk.Button(self.quick_feedback, text="Options", command=lambda: self.show_view("options"))
        self.quick_options.grid(row=0, column=1, sticky="e")
        history = ttk.LabelFrame(parent, text="Send history", padding=6)
        history.grid(row=1, column=0, sticky="nsew")
        history.columnconfigure(0, weight=1)
        history.rowconfigure(0, weight=1)
        self.history = ttk.Treeview(history, columns=("time", "send", "result"), show="headings", selectmode="browse", height=6)
        for col, label, width in (("time", "Time", 126), ("send", "Send", 245), ("result", "Result", 260)):
            self.history.heading(col, text=label)
            self.history.column(col, width=width, minwidth=82, anchor="w")
        self.history_scroll = ttk.Scrollbar(history, orient="vertical", command=self.history.yview)
        self.history.configure(yscrollcommand=lambda first, last: self._history_scroll(first, last))
        self.history.grid(row=0, column=0, sticky="nsew")
        self.history_scroll.grid(row=0, column=1, sticky="ns")
        self.history_empty = ttk.Label(history, text="No sends yet.", padding=(8, 8), foreground=MUTED)
        self.history_empty.grid(row=0, column=0, sticky="nw", pady=(23, 0))
        Hint(self.template_combo, "Choose a template from the configured Templates folder.")
        Hint(self.quick_to_entry, "Required. Enter comma-separated email addresses.")
        self._locked_widgets.extend((self.template_combo, self.quick_from_entry, self.use_template_button, self.quick_to_entry))

    def _build_advanced(self):
        parent = self.views["advanced"]
        self.advanced = ttk.Frame(parent, style="MP.TFrame")
        self.advanced.grid(row=0, column=0, sticky="nsew")
        self.advanced.columnconfigure(0, weight=1)
        self.templates_panel = ttk.LabelFrame(self.advanced, text="Templates", padding=(6, 4))
        self.attachments_panel = ttk.LabelFrame(self.advanced, text="Attachments", padding=(6, 4))
        for panel in (self.templates_panel, self.attachments_panel):
            panel.columnconfigure(0, weight=1)
            panel.rowconfigure(1, weight=1)
        labels = ttk.Frame(self.templates_panel)
        labels.grid(row=0, column=0, sticky="ew", padx=(21, 2))
        labels.columnconfigure(0, weight=1)
        ttk.Label(labels, text="Template", foreground=MUTED).grid(row=0, column=0, sticky="w")
        ttk.Label(labels, text="Weight", foreground=MUTED).grid(row=0, column=1, sticky="e")
        self.templates_scroll = ScrollArea(self.templates_panel)
        self.templates_scroll.grid(row=1, column=0, sticky="nsew")
        self.attachments_scroll = ScrollArea(self.attachments_panel)
        self.attachments_scroll.grid(row=1, column=0, sticky="nsew")
        self.header_panel = ttk.Frame(self.advanced, style="MP.TFrame")
        self.header_panel.columnconfigure(0, weight=1)
        self.header_panel.rowconfigure(3, weight=1)
        title = ttk.Frame(self.header_panel, style="MP.TFrame")
        title.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        title.columnconfigure(0, weight=1)
        self.header_title = ttk.Label(title, style="MP.TLabel", font=HEADING, anchor="w")
        self.header_title.grid(row=0, column=0, sticky="ew")
        self.edited_label = ttk.Label(title, text="Edited in memory", style="MP.Warn.TLabel")
        self.edited_label.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self.header_tools = ttk.Frame(self.header_panel, style="MP.TFrame")
        self.header_tools.grid(row=1, column=0, sticky="ew", pady=(0, 5))
        self.header_tools.columnconfigure(1, weight=1)
        self.header_query = tk.StringVar(self.root)
        ttk.Label(self.header_tools, text="Search headers", style="MP.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 5))
        self.header_search = ttk.Entry(self.header_tools, textvariable=self.header_query)
        self.header_search.grid(row=0, column=1, sticky="ew", padx=(0, 5))
        self.header_query.trace_add("write", lambda *_: self._search_changed())
        self.add_standard = ttk.Button(self.header_tools, text="Add standard", command=self._standard_dialog)
        self.add_custom = ttk.Button(self.header_tools, text="Add custom", command=self._toggle_custom)
        self.add_standard.grid(row=0, column=2, padx=(0, 4))
        self.add_custom.grid(row=0, column=3)
        self.header_middle = ttk.Frame(self.header_panel, style="MP.TFrame")
        self.header_middle.grid(row=2, column=0, sticky="ew")
        self.header_middle.columnconfigure(0, weight=1)
        self.custom = ttk.Frame(self.header_middle, style="MP.TFrame")
        self.custom.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        self.custom.columnconfigure(3, weight=1)
        self.custom_name = tk.StringVar(self.root)
        self.custom_value = tk.StringVar(self.root)
        ttk.Label(self.custom, text="Header name", style="MP.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 4))
        ttk.Label(self.custom, text="Header value", style="MP.TLabel").grid(row=0, column=2, sticky="w", padx=(7, 4))
        self.custom_name_entry = ttk.Entry(self.custom, textvariable=self.custom_name, width=13)
        self.custom_value_entry = ttk.Entry(self.custom, textvariable=self.custom_value, width=14)
        self.custom_name_entry.grid(row=0, column=1, sticky="ew")
        self.custom_value_entry.grid(row=0, column=3, sticky="ew")
        self.finish_custom = ttk.Button(self.custom, text="Add header", command=self._save_custom)
        self.finish_custom.grid(row=0, column=4, padx=(5, 0))
        self.custom_value_entry.bind("<Return>", lambda _: self._save_custom() or "break")
        self.custom.grid_remove()
        ttk.Separator(self.header_middle).grid(row=1, column=0, sticky="ew")
        self.headers_scroll = ScrollArea(self.header_panel)
        self.headers_scroll.grid(row=3, column=0, sticky="nsew")
        self.advanced_note = tk.StringVar(self.root)
        self.advanced_feedback = ttk.Frame(self.advanced, style="MP.TFrame")
        self.advanced_feedback.columnconfigure(0, weight=1)
        ttk.Label(self.advanced_feedback, textvariable=self.advanced_note, style="MP.Warn.TLabel",
                  wraplength=480).grid(row=0, column=0, sticky="w")
        self.advanced_options = ttk.Button(self.advanced_feedback, text="Options", command=lambda: self.show_view("options"))
        self.advanced_options.grid(row=0, column=1, sticky="e")
        self._locked_widgets.extend((self.header_search, self.add_standard, self.add_custom, self.custom_name_entry,
                                     self.custom_value_entry, self.finish_custom, self.save_setup, self.load_setup))

    def _build_log(self):
        parent = self.views["log"]
        self.log = tk.Text(parent, wrap="word", font=("Consolas", 10), state="disabled",
                           borderwidth=1, relief="solid", background="white", foreground=INK,
                           padx=8, pady=8, undo=False, takefocus=True)
        sb = ttk.Scrollbar(parent, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        Hint(self.log, "Read-only status log. Select text to copy.")

    def _schedule_reflow(self, event):
        if event.widget is self.root and self._reflow_id is None:
            self._reflow_id = self.root.after_idle(self._reflow)

    def _reflow(self):
        self._reflow_id = None
        width = self.root.winfo_width()
        if width <= 1:
            width = self.root.winfo_reqwidth()
        height = self.root.winfo_height()
        # Measure the native text, so larger system fonts activate the narrow form sooner.
        wide = width >= max(660, 2 * (self.add_standard.winfo_reqwidth() + self.add_custom.winfo_reqwidth()) + 248)
        rows = 2 if wide else 3
        if wide != self._wide:
            self._wide = wide
            if wide:
                self.templates_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 3))
                self.attachments_panel.grid(row=0, column=1, sticky="nsew", padx=(3, 0))
                self.header_panel.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(7, 0))
                self.advanced.columnconfigure(1, weight=1, uniform="file-panels")
                self.advanced.columnconfigure(0, uniform="file-panels")
            else:
                self.templates_panel.grid(row=0, column=0, sticky="nsew", padx=0)
                self.attachments_panel.grid(row=1, column=0, sticky="nsew", padx=0, pady=(4, 0))
                self.header_panel.grid(row=2, column=0, columnspan=1, sticky="nsew", pady=(6, 0))
                self.advanced.columnconfigure(1, weight=0, uniform="")
                self.advanced.columnconfigure(0, uniform="")
            self.advanced_feedback.grid(row=rows, column=0, columnspan=2 if wide else 1, sticky="ew", pady=(3, 0))
        pane_height = max(115, min(215, round(height * 0.28))) if wide else max(78, min(133, round(height * 0.17)))
        for index in range(4):
            self.advanced.rowconfigure(index, weight=1 if index == rows - 1 else 0,
                                       minsize=pane_height if index < rows - 1 else 0)
        self.status_label.configure(wraplength=max(130, width - 300))
        self.option_feedback.configure(wraplength=max(110, width - 325))
        self._sync_adv_feedback()

    def _sync_adv_feedback(self):
        if self.advanced_note.get():
            self.advanced_feedback.grid()
        else:
            self.advanced_feedback.grid_remove()

    def _history_scroll(self, first, last):
        self.history_scroll.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            self.history_scroll.grid_remove()
        elif not self.history_scroll.winfo_manager():
            self.history_scroll.grid()

    def set_history(self, rows):
        self.history.delete(*self.history.get_children())
        for i, row in enumerate(rows):
            if i == 50:
                break
            self.history.insert("", "end", values=tuple(row))
        if self.history.get_children():
            self.history_empty.grid_remove()
        else:
            self.history_empty.grid()

    def append_log(self, text):
        at_end = self.log.yview()[1] >= 0.99
        self.log.configure(state="normal")
        self.log.insert("end", str(text).rstrip("\n") + "\n")
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 2001:
            self.log.delete("1.0", f"{lines - 2000}.0")
        self.log.configure(state="disabled")
        if at_end:
            self.log.see("end")

    def set_status(self, text, processed=None, total=None):
        label = {"quick": "Quick Send", "advanced": "Advanced"}.get(self.active_mode)
        self.status.set(f"{label} · {text}" if label else text)
        if processed is not None and total is not None:
            self.progress.configure(maximum=max(1, total), value=processed)
            self.progress_text.set(f"{processed} / {total}" if total else "")

    def set_options_status(self, text):
        self.options_status.set(text)

    def set_running(self, mode=None, total=1, stopping=False):
        was_running = self.active_mode is not None
        self.active_mode, self.active_total, self.stopping = mode, total, stopping
        if mode is not None and not was_running:
            self._lock_for_run()
            self.progress.configure(maximum=max(1, total), value=0)
            self.progress_text.set(f"0 / {total}" if total else "")
        elif mode is None and was_running:
            self._unlock_after_run()
        self._update_footer()

    def _lock_for_run(self):
        targets = list(self._locked_widgets)
        for panel in (self.templates_scroll.body, self.attachments_scroll.body, self.headers_scroll.body):
            stack = list(panel.winfo_children())
            while stack:
                widget = stack.pop()
                if isinstance(widget, (ttk.Entry, ttk.Checkbutton, ttk.Button, ttk.Combobox, tk.Entry)):
                    targets.append(widget)
                stack.extend(widget.winfo_children())
        for widget in targets:
            if widget not in self._run_locked and widget.winfo_exists():
                state = "disabled" if isinstance(widget, ttk.Widget) and widget.instate(("disabled",)) else str(widget.cget("state"))
                self._run_locked[widget] = state
                widget.configure(state="disabled")

    def _unlock_after_run(self):
        for widget, state in self._run_locked.items():
            if widget.winfo_exists():
                widget.configure(state=state)
        self._run_locked.clear()
        self._sync_quick()

    def _send_mode(self):
        return self.active_mode or self.composer

    def _count_changed(self, *_):
        if hasattr(self, "model") and not self._syncing and self.active_mode is None and self.composer == "advanced":
            self.model.quantity = self.count.get()
            self.update_setup_dirty()

    def _update_footer(self):
        idle_options = self.view == "options" and self.active_mode is None
        for widget, shown in ((self.option_feedback, idle_options), (self.option_actions, idle_options),
                              (self.status_area, not idle_options), (self.send_control, not idle_options)):
            widget.grid() if shown else widget.grid_remove()
        self.log_button.configure(style="MP.Selected.TButton" if self.view == "log" else "TButton")
        if self.active_mode:
            self.send_button.configure(text="Stopping…" if self.stopping else "Stop",
                                       style="MP.Stop.TButton", state="disabled" if self.stopping else "normal")
            display_count = str(self.active_total)
            quantity_state = "disabled"
        else:
            text = "Send"
            if self.view == "log":
                text = "Send Quick" if self.composer == "quick" else "Send Advanced"
            self.send_button.configure(text=text, style="MP.Primary.TButton", state="normal")
            display_count = "1" if self.composer == "quick" else self.model.quantity
            quantity_state = "readonly" if self.composer == "quick" else "normal"
        self._syncing = True
        try:
            self.count.set(display_count)
            self.quantity_entry.configure(state=quantity_state)
        finally:
            self._syncing = False

    def _send_or_stop(self):
        if self.active_mode:
            if not self.stopping:
                self.model.stop()
        elif self.view != "options":
            self.model.send(self.composer)

    def _enter_send(self, _event):
        if self.view == "quick" and self.active_mode is None:
            self.model.send("quick")
        return "break"

    def _toggle_log(self):
        self.show_view(self.composer if self.view == "log" else "log")

    def show_view(self, mode):
        if mode not in self.views:
            raise ValueError("Unknown MailProbe view")
        self.view = mode
        self.model.visible = mode
        if mode in ("quick", "advanced"):
            self.composer = mode
            self.model.composer = mode
        for key, pane in self.views.items():
            if key == mode:
                pane.grid(row=0, column=0, sticky="nsew")
            else:
                pane.grid_remove()
        for key, button in self.mode_buttons.items():
            button.configure(style="MP.Selected.TButton" if key == mode else "TButton")
        if mode == "advanced":
            self.setup_bar.grid()
            self.update_setup_dirty()
        else:
            self.setup_bar.grid_remove()
        self._update_footer()
        self._reflow()

    def update_setup_dirty(self):
        self.save_setup.configure(style="MP.Primary.TButton" if self.model.setup_dirty() else "TButton")

    def refresh_catalog(self):
        if not hasattr(self, "model"):
            return
        self._header_cache.clear()
        self._sync_quick()
        self._render_templates()
        self._render_attachments()
        self._render_headers()
        warning = getattr(self.model, "catalog_warning", "")
        if not warning and not self.model.templates:
            warning = "No templates available. Check the Templates folder in Options."
        self.advanced_note.set(warning)
        self._sync_adv_feedback()
        self.update_setup_dirty()
        self._update_footer()
        if self.active_mode:
            self._lock_for_run()

    def _headers_for(self, key):
        if key not in self._header_cache:
            row = self.model.templates.get(key)
            if row is None:
                return ()
            try:
                self._header_cache[key] = (headers_for(row.ref.name, row.ref.read()), False)
            except Exception:
                # File/domain errors can contain source addresses or local paths; display neither.
                self._header_cache[key] = ((), True)
        return self._header_cache[key][0]

    def _quick_value(self, key, variable):
        if not self._syncing and hasattr(self, "model"):
            setattr(self.model, key, variable.get())

    def _quick_selection(self, _event):
        index = self.template_combo.current()
        if index >= 0:
            self.model.quick_template = list(self.model.templates)[index]
            self._sync_quick()

    def _quick_source_changed(self):
        self.model.use_template = self.use_template.get()
        self._sync_quick()
        if not self.use_template.get():
            self.quick_from_entry.focus_set()

    def _sync_quick(self):
        self._syncing = True
        try:
            keys = list(self.model.templates)
            self.template_combo.configure(values=[row.ref.name for row in self.model.templates.values()])
            if self.model.quick_template in keys:
                self.template_combo.current(keys.index(self.model.quick_template))
            else:
                self.quick_template.set("")
            self.use_template.set(self.model.use_template)
            self.quick_to.set(self.model.quick_to)
            sender = self.model.quick_from
            if self.model.use_template:
                sender = next((h.value for h in self._headers_for(self.model.quick_template) if h.name.lower() == "from"), "")
            self.quick_from.set(sender)
            self.quick_from_entry.configure(state="disabled" if self.model.use_template or self.active_mode else "normal")
            failed = self._header_cache.get(self.model.quick_template, ((), False))[1]
            note = ("No templates available. Check the Templates folder." if not keys else
                    "This template could not be read. Check the source file." if failed else
                    "This template has no From address. Uncheck Use template to enter one."
                    if self.model.quick_template and self.model.use_template and not sender else "")
            self.quick_note.set(note)
            if note:
                self.quick_feedback.grid()
                if not keys:
                    self.quick_options.grid()
                else:
                    self.quick_options.grid_remove()
            else:
                self.quick_feedback.grid_remove()
        finally:
            self._syncing = False

    @staticmethod
    def _clear(body):
        for child in body.winfo_children():
            child.destroy()

    def _render_templates(self):
        area = self.templates_scroll
        offset = area.canvas.yview()[0]
        self._clear(area.body)
        self._template_entries = {}
        if not self.model.templates:
            ttk.Label(area.body, text="No templates found.", style="MP.Muted.TLabel").grid(row=0, column=0, sticky="w")
        for index, (key, row) in enumerate(self.model.templates.items()):
            line = ttk.Frame(area.body, style="MP.TFrame")
            line.grid(row=index, column=0, sticky="ew", pady=(0, 2))
            line.columnconfigure(1, weight=1)
            included = tk.BooleanVar(line, row.included)
            check = ttk.Checkbutton(line, variable=included, style="MP.TCheckbutton",
                                    command=lambda k=key, v=included: self._include(k, v))
            check.grid(row=0, column=0, padx=(1, 4))
            select = ttk.Button(line, text=row.ref.name,
                                style="MP.Selected.TButton" if key == self.model.selected else "TButton",
                                command=lambda k=key: self._select(k))
            select.grid(row=0, column=1, sticky="ew", padx=(0, 4))
            weight = tk.StringVar(line, str(row.weight))
            entry = ttk.Entry(line, textvariable=weight, width=6, justify="right",
                              state="normal" if row.included else "disabled")
            entry.grid(row=0, column=2, sticky="e", padx=(0, 3))
            weight.trace_add("write", lambda *_, k=key, v=weight: self._weight(k, v))
            self._template_entries[key] = (check, select, entry)
            Hint(check, f"Include {row.ref.name} in Advanced sends")
            Hint(select, f"Edit headers for {row.ref.name}")
            Hint(entry, f"Positive whole-number weight for {row.ref.name}")
        area.canvas.yview_moveto(offset)

    def _include(self, key, variable):
        row = self.model.templates[key]
        row.included = variable.get()
        self._template_entries[key][2].configure(state="normal" if row.included else "disabled")
        self._render_attachments()
        self.update_setup_dirty()

    def _weight(self, key, variable):
        self.model.templates[key].weight = variable.get()
        self.update_setup_dirty()

    def _select(self, key):
        previous = self.model.selected
        self.model.selected = key
        if previous in self._template_entries:
            self._template_entries[previous][1].configure(style="TButton")
        self._template_entries[key][1].configure(style="MP.Selected.TButton")
        self._syncing = True
        try:
            self.header_query.set("")
        finally:
            self._syncing = False
        self.custom.grid_remove()
        self._render_headers(reset_scroll=True)

    def _render_attachments(self):
        area = self.attachments_scroll
        offset = area.canvas.yview()[0]
        self._clear(area.body)
        self._attachment_entries = {}
        keys = ["all", "random", *(k for k, row in self.model.templates.items() if row.included)]
        labels = ["All", "Random", *(self.model.templates[k].ref.name for k in keys[2:])]
        if not self.model.attachments:
            ttk.Label(area.body, text="No attachments found.", style="MP.Muted.TLabel").grid(row=0, column=0, sticky="w")
        for index, (key, row) in enumerate(self.model.attachments.items()):
            line = ttk.Frame(area.body, style="MP.TFrame")
            line.grid(row=index, column=0, sticky="ew", pady=(0, 2))
            line.columnconfigure(1, weight=1)
            enabled = tk.BooleanVar(line, row.enabled)
            check = ttk.Checkbutton(line, variable=enabled, style="MP.TCheckbutton",
                                    command=lambda k=key, v=enabled: self._attachment_enabled(k, v))
            check.grid(row=0, column=0, padx=(1, 4))
            name = ttk.Label(line, text=row.ref.name, style="MP.TLabel", width=1, anchor="w")
            name.grid(row=0, column=1, sticky="ew", padx=(0, 4))
            combo = ttk.Combobox(line, values=labels, width=15, state="readonly" if row.enabled else "disabled")
            combo.grid(row=0, column=2, sticky="ew", padx=(0, 4))
            if row.route in keys:
                combo.current(keys.index(row.route))
            else:
                combo.set("Choose placement")
            combo.bind("<<ComboboxSelected>>", lambda _, k=key, cb=combo, routes=keys: self._attachment_route(k, cb, routes))
            gear = ttk.Button(line, text="⚙", width=3, command=lambda k=key: self._mime_dialog(k))
            gear.grid(row=0, column=3, sticky="e", padx=(0, 3))
            self._attachment_entries[key] = (check, combo, gear)
            Hint(name, row.ref.name)
            Hint(check, f"Enable {row.ref.name}")
            Hint(combo, f"Placement for {row.ref.name}")
            Hint(gear, f"Attachment options for {row.ref.name}")
        area.canvas.yview_moveto(offset)

    def _attachment_enabled(self, key, variable):
        enabled = variable.get()
        self.model.attachments[key].enabled = enabled
        self._attachment_entries[key][1].configure(state="readonly" if enabled else "disabled")
        self.update_setup_dirty()

    def _attachment_route(self, key, combo, choices):
        index = combo.current()
        if index >= 0:
            self.model.attachments[key].route = choices[index]
            self.update_setup_dirty()

    def _selected(self):
        return self.model.templates.get(self.model.selected)

    def _header_rows(self, row):
        base = []
        seen = set()
        for h in self._headers_for(self.model.selected):
            if h.name.casefold() == "to":
                continue
            seen.add(h.key)
            edited = row.edits.get(h.key)
            base.append((h.key, h.name, h.value if edited is None else edited[1],
                         h.origin if edited is None else ("Suppressed" if edited[1] is None else "Edited")))
        for key, (name, value) in row.edits.items():
            if key not in seen and not key.startswith("to:"):
                base.append((key, name, value, "Edited" if value is not None else "Suppressed"))
        base.insert(0, ("to:0", "To", self.model.advanced_to, "Edited" if self.model.advanced_to else "Default"))
        order = {name.casefold(): index for index, name in enumerate(PINNED)}
        return sorted(base, key=lambda row: order.get(row[1].casefold(), len(order)))

    def _search_changed(self):
        if not self._syncing and hasattr(self, "model") and not self.active_mode:
            self._render_headers(reset_scroll=True)

    def _update_edited(self):
        row = self._selected()
        if row and (row.edits or self.model.advanced_to):
            self.edited_label.grid()
        else:
            self.edited_label.grid_remove()
        self.update_setup_dirty()

    def _render_headers(self, reset_scroll=False):
        area = self.headers_scroll
        offset = 0 if reset_scroll else area.canvas.yview()[0]
        self._clear(area.body)
        self._header_entries = {}
        row = self._selected()
        self.header_title.configure(text=f"{row.ref.name} | Header Editor" if row else "Header Editor")
        if not row or self._header_cache.get(self.model.selected, ((), False))[1]:
            self.add_standard.configure(state="disabled")
            self.add_custom.configure(state="disabled")
        else:
            self.add_standard.configure(state="normal")
            self.add_custom.configure(state="normal")
        self._update_edited()
        if not row:
            ttk.Label(area.body, text="Select a template to edit its headers.", style="MP.Muted.TLabel").grid(row=0, column=0, sticky="w")
            return
        values = self._header_rows(row)
        if self._header_cache.get(self.model.selected, ((), False))[1]:
            self.add_standard.configure(state="disabled")
            self.add_custom.configure(state="disabled")
            ttk.Label(area.body, text="This template could not be read. Check the source file.",
                      style="MP.Warn.TLabel").grid(row=0, column=0, sticky="w")
            return
        query = self.header_query.get().strip().casefold()
        values = [r for r in values if query in r[1].casefold()]
        if not values:
            ttk.Label(area.body, text="No matching headers.", style="MP.Muted.TLabel").grid(row=0, column=0, sticky="w")
        pinned = {name.casefold() for name in PINNED}
        for index, (key, name, value, source) in enumerate(values):
            line = ttk.Frame(area.body, style="MP.TFrame")
            line.grid(row=index, column=0, sticky="ew", pady=(1, 2))
            line.columnconfigure(1, weight=1)
            line.columnconfigure(0, minsize=135)
            shown = "To (all emails)" if key == "to:0" else name
            label = ttk.Label(line, text=shown, style="MP.TLabel", wraplength=131)
            label.grid(row=0, column=0, sticky="w", padx=(3, 4))
            field = tk.StringVar(line, value if value is not None else "")
            color = SOURCE_COLOR.get(source, SURFACE)
            entry = tk.Entry(line, textvariable=field, background=color, disabledbackground=color,
                             disabledforeground=MUTED, foreground=INK, insertbackground=INK, relief="flat",
                             borderwidth=3, highlightthickness=1, highlightbackground=LINE,
                             highlightcolor=BLUE, state="disabled" if value is None else "normal")
            entry.grid(row=0, column=1, sticky="ew", ipady=3, padx=(0, 4))
            state = {"source": source}
            field.trace_add("write", lambda *_, k=key, n=name, v=field, w=entry, s=state: self._edit_header(k, n, v, w, s))
            suffix = {"to": "Applies to all Advanced emails.", "cc": "Display header only; does not route email.",
                      "bcc": "Stripped from outgoing email; does not route email."}.get(name.casefold(), "")
            phrase = {"Default": "Default value", "Imported": "From template", "Edited": "Edited in memory", "Suppressed": "Suppressed"}
            Hint(entry, lambda s=state, n=shown, a=suffix: f"{n}: {phrase.get(s['source'], s['source'])}. {a}".strip())
            if suffix:
                Hint(label, suffix)
            if name.casefold() in pinned:
                lock = ttk.Label(line, text="🔒", width=4, anchor="center", style="MP.Muted.TLabel")
                lock.grid(row=0, column=2, padx=(0, 3))
                Hint(lock, f"{shown} is required; its value can be edited.")
            else:
                remove = ttk.Button(line, text="×", width=3, state="normal" if value is not None else "disabled",
                                    command=lambda k=key, n=name: self._remove_header(k, n))
                remove.grid(row=0, column=2, padx=(0, 3))
                Hint(remove, f"Suppress {name}")
            reset = ttk.Button(line, text="↺", width=3, command=lambda k=key: self._reset_header(k))
            reset.grid(row=0, column=3, padx=(0, 3))
            Hint(reset, f"Reset {shown}")
            self._header_entries[key] = (entry, reset)
        area.canvas.yview_moveto(offset)

    def _edit_header(self, key, name, variable, widget, state):
        value = variable.get()
        if key == "to:0":
            self.model.advanced_to = value
        else:
            self._selected().edits[key] = [name, value]
        state["source"] = "Edited"
        widget.configure(background=SOURCE_COLOR["Edited"])
        self._update_edited()

    def _remove_header(self, key, name):
        self._selected().edits[key] = [name, None]
        self._render_headers()
        if key in self._header_entries:
            self._header_entries[key][1].focus_set()

    def _reset_header(self, key):
        if key == "to:0":
            self.model.advanced_to = ""
        else:
            self._selected().edits.pop(key, None)
        self._render_headers()
        target = self._header_entries[key][1] if key in self._header_entries else self.header_search
        target.focus_set()

    def _toggle_custom(self):
        if self.custom.winfo_manager():
            self.custom.grid_remove()
            self.add_custom.focus_set()
        else:
            self.custom_name.set("")
            self.custom_value.set("")
            self.custom.grid()
            self.custom_name_entry.focus_set()

    def _save_custom(self):
        row = self._selected()
        if not row or self.active_mode:
            return
        name = self.custom_name.get().strip()
        value = self.custom_value.get()
        existing = {name.casefold() for _, name, _, _ in self._header_rows(row)}
        if not re.fullmatch(r"[!-9;-~]+", name):
            self.set_status("Enter a valid header name, such as Thread-ID.")
            self.custom_name_entry.focus_set()
            return
        if name.casefold() in existing:
            self.set_status("That header already exists. Edit or reset its row.")
            self.custom_name_entry.focus_set()
            return
        if not value.strip() or any((ord(char) < 32 and char != "\t") or ord(char) == 127 for char in value):
            self.set_status("Enter a nonempty, single-line header value.")
            self.custom_value_entry.focus_set()
            return
        key = name.casefold() + ":0"
        row.edits[key] = [name, value]
        self.custom.grid_remove()
        self._focus_header(key)
        self.set_status("Header added in memory.")

    def _focus_header(self, key):
        self._syncing = True
        try:
            self.header_query.set("")
        finally:
            self._syncing = False
        self._render_headers()
        if key in self._header_entries:
            self._header_entries[key][0].focus_set()

    def focus_problem(self, field, *, key=None):
        """Let a blocked run reveal the affected field without dropping its other edits."""
        if field in ("quick_template", "quick_to", "quick_from"):
            self.show_view("quick")
            getattr(self, {"quick_template": "template_combo", "quick_to": "quick_to_entry",
                           "quick_from": "quick_from_entry"}[field]).focus_set()
        elif field == "quantity":
            self.show_view("advanced")
            self.quantity_entry.focus_set()
        elif field in ("placement", "weight", "header"):
            self.show_view("advanced")
            if field == "placement" and key in self._attachment_entries:
                self._attachment_entries[key][1].focus_set()
            elif field == "weight" and key in self._template_entries:
                self._template_entries[key][2].focus_set()
            elif field == "header":
                self._focus_header(key or "to:0")

    def _modal(self, title, invoker):
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title(title)
        dialog.transient(self.root)
        dialog.resizable(True, True)
        dialog.configure(background=SURFACE)
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(0, weight=1)
        body = ttk.Frame(dialog, padding=12, style="MP.TFrame")
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)

        def close(focus=None):
            if dialog.winfo_exists():
                dialog.grab_release()
                dialog.destroy()
            target = focus or invoker
            if target is not None and target.winfo_exists():
                target.focus_set()

        dialog.protocol("WM_DELETE_WINDOW", close)
        dialog.bind("<Escape>", lambda _: close() or "break")
        return dialog, body, close

    def _open_modal(self, dialog, focus, min_width):
        dialog.update_idletasks()
        width = min(self.root.winfo_screenwidth() - 24, max(min_width, dialog.winfo_reqwidth()))
        height = min(self.root.winfo_screenheight() - 66, dialog.winfo_reqheight())
        x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2
        dialog.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        dialog.deiconify()
        dialog.wait_visibility()
        dialog.grab_set()
        focus.focus_set()

    def _standard_dialog(self):
        row = self._selected()
        if not row or self.active_mode:
            return
        dialog, body, close = self._modal("Add standard header", self.add_standard)
        ttk.Label(body, text="Search standard headers", style="MP.TLabel").grid(row=0, column=0, sticky="w")
        query = tk.StringVar(dialog)
        entry = ttk.Entry(body, textvariable=query)
        entry.grid(row=1, column=0, sticky="ew", pady=(3, 6))
        listing = ttk.Frame(body, style="MP.TFrame")
        listing.grid(row=2, column=0, sticky="nsew")
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        results = tk.Listbox(listing, height=8, exportselection=False, activestyle="dotbox",
                             background="white", foreground=INK, selectbackground=BLUE, selectforeground="white")
        sb = ttk.Scrollbar(listing, orient="vertical", command=results.yview)
        results.configure(yscrollcommand=sb.set)
        results.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        no_match = ttk.Label(body, style="MP.Muted.TLabel")
        no_match.grid(row=3, column=0, sticky="w", pady=(3, 0))
        actions = ttk.Frame(body, style="MP.TFrame")
        actions.grid(row=4, column=0, sticky="e", pady=(8, 0))
        available = {}
        pinned = {name.casefold() for name in PINNED}
        all_rows = self._header_rows(row)
        for name in STANDARD:
            lower = name.casefold()
            candidates = [r for r in all_rows if r[1].casefold() == lower]
            if lower not in pinned and not any(r[2] is not None for r in candidates):
                available[name] = candidates[0][0] if candidates else None

        def add(_event=None):
            if not results.curselection():
                return "break"
            name = results.get(results.curselection()[0])
            lower = name.casefold()
            key = available[name] or lower + ":0"
            source = next((h for h in self._headers_for(self.model.selected) if h.key == key), None)
            if source and available[name] is not None:
                row.edits.pop(key, None)
            else:
                content_type = next((h.value for h in self._headers_for(self.model.selected)
                                     if h.name.casefold() == "content-type"), "")
                values = {"message-id": "Auto", "mime-version": "1.0",
                          "content-type": content_type or "text/plain", "content-transfer-encoding": ""}
                row.edits[key] = [name, values.get(lower, "")]
            close()
            self._focus_header(key)
            return "break"

        ttk.Button(actions, text="Cancel", command=close, width=8).pack(side="left", padx=(0, 5))
        add_button = ttk.Button(actions, text="Add", command=add, width=8, style="MP.Primary.TButton")
        add_button.pack(side="left")

        def fill(*_):
            former = results.get(results.curselection()[0]) if results.curselection() else None
            q = query.get().strip().casefold()
            hits = sorted((name for name in available if q in name.casefold()), key=str.casefold)
            results.delete(0, "end")
            if hits:
                results.insert("end", *hits)
                index = hits.index(former) if former in hits else 0
                results.selection_set(index)
                results.activate(index)
                results.see(index)
                no_match.configure(text="")
                add_button.configure(state="normal")
            else:
                add_button.configure(state="disabled")
                no_match.configure(text="No matching headers." if available else "All standard headers are already present.")

        def move_down(_event):
            if results.size():
                results.focus_set()
            return "break"

        query.trace_add("write", fill)
        results.bind("<Return>", add)
        results.bind("<Double-Button-1>", add)
        entry.bind("<Return>", add)
        entry.bind("<Down>", move_down)
        fill()
        self._open_modal(dialog, entry, 365)

    def _mime_dialog(self, key):
        row = self.model.attachments.get(key)
        if not row or self.active_mode:
            return
        dialog, body, close = self._modal("Attachment options", self._attachment_entries[key][2])
        title = ttk.Label(body, text=row.ref.name, style="MP.TLabel", font=HEADING, wraplength=420)
        title.grid(row=0, column=0, sticky="w", pady=(0, 8))
        fields = ttk.Frame(body, style="MP.TFrame")
        fields.grid(row=1, column=0, sticky="ew")
        for col in (0, 1):
            fields.columnconfigure(col, weight=1, uniform="mime-fields")
        defaults = attachment_defaults(row.ref.name)
        initial = {**defaults, **(row.options or {})}
        variables, widgets = {}, {}
        spec = (
            ("disposition", "Disposition", {"attachment": "Attachment", "inline": "Inline", "": "Omit header"}),
            ("group", "MIME group", {"mixed": "Mixed", "related": "Related to message body"}),
            ("type", "Content-Type", None),
            ("encoding", "Transfer encoding", {"base64": "Base64", "quoted-printable": "Quoted-printable",
                                                "7bit": "7bit", "8bit": "8bit", "": "Omit header"}),
            ("filename", "Filename in email", None), ("cid", "Content-ID", None),
        )
        mapping = {}
        for index, (name, label, choices) in enumerate(spec):
            field = ttk.Frame(fields, style="MP.TFrame")
            field.columnconfigure(0, weight=1)
            field.grid(row=index // 2, column=index % 2, sticky="ew", padx=(0, 5) if index % 2 == 0 else (5, 0), pady=(0, 5))
            ttk.Label(field, text=label, style="MP.TLabel").grid(row=0, column=0, sticky="w")
            variables[name] = tk.StringVar(dialog, choices.get(initial[name], "") if choices else initial[name])
            if choices:
                mapping[name] = choices
                widget = ttk.Combobox(field, values=list(choices.values()), textvariable=variables[name], state="readonly", width=17)
            else:
                widget = ttk.Entry(field, textvariable=variables[name], width=17)
            widget.grid(row=1, column=0, sticky="ew")
            widgets[name] = widget
        ttk.Label(body, text="Header preview", style="MP.TLabel", font=HEADING).grid(row=2, column=0, sticky="w", pady=(4, 3))
        preview = tk.Text(body, background="white", height=5, width=44, state="disabled", wrap="word",
                          font=("Consolas", 9), padx=5, pady=4, takefocus=True)
        preview.grid(row=3, column=0, sticky="nsew")
        body.rowconfigure(3, weight=1)
        feedback = ttk.Label(body, style="MP.Warn.TLabel", wraplength=415)
        feedback.grid(row=4, column=0, sticky="w", pady=(4, 0))
        actions = ttk.Frame(body, style="MP.TFrame")
        actions.grid(row=5, column=0, sticky="e", pady=(8, 0))

        def read():
            result = {k: v.get() for k, v in variables.items()}
            for name, values in mapping.items():
                result[name] = next(k for k, v in values.items() if result[name] == v)
            return result

        def update(*_):
            try:
                current = read()
                value = part_preview(row.ref.name, current)
            except Exception as exc:
                # Composer validators return controlled descriptions, never payloads.
                detail = str(exc)
                value = ""
                current = None
                feedback.configure(text=detail if detail and "\n" not in detail else "Enter valid single-line MIME values.")
            else:
                feedback.configure(text="")
            preview.configure(state="normal")
            preview.delete("1.0", "end")
            preview.insert("1.0", value or ("(No part headers)" if current is not None else ""))
            preview.configure(state="disabled")
            apply.configure(state="disabled" if current is None else "normal")
            return current

        def reset():
            for name, default in defaults.items():
                variables[name].set(mapping[name][default] if name in mapping else default)

        def commit():
            result = update()
            if result is not None:
                row.options = {} if result == defaults else result
                self.update_setup_dirty()
                close()

        ttk.Button(actions, text="Reset", width=8, command=reset).pack(side="left", padx=(0, 5))
        ttk.Button(actions, text="Cancel", width=8, command=close).pack(side="left", padx=(0, 5))
        apply = ttk.Button(actions, text="Apply", width=8, style="MP.Primary.TButton", command=commit)
        apply.pack(side="left")
        for v in variables.values():
            v.trace_add("write", update)
        update()
        self._open_modal(dialog, widgets["disposition"], 445)


def main():
    root = tk.Tk()
    MailProbeApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
