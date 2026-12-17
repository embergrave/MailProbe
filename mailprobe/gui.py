"""MailProbe's single-window Tk desktop interface."""

import re
import tkinter as tk
from tkinter import font, ttk

from mailprobe.message import PINNED, STANDARD, attachment_defaults, custom_header_errors, headers_for, part_preview


BLUE = "#1d4ed8"
SURFACE = "#f0f0f0"
SELECT_FILL = "#c8dcff"
SELECT_EDGE = "#94b7f5"
LINE = "#c4cbd5"
FIELD_EDGE = "#aeb7c1"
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
        tk.Label(self.tip, text=message, padx=7, pady=4, wraplength=295,
                 background=SURFACE, foreground=INK,
                 highlightthickness=1, highlightbackground=LINE, relief="flat").pack()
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
        self._gutter = ttk.Frame(self, width=14, style="MP.TFrame")
        self._gutter.grid(row=0, column=1, sticky="ns")
        self._width = None
        self._bounds = None
        self._thumb = None
        self._file_rows = ()
        self._file_items = []
        self._file_item_geometry = {}
        self._highlighted = set()
        self._mapped_rows = set()
        self._row_stride = 0
        self._list_kind = None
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
        thumb = (first, last)
        if thumb == self._thumb:
            return
        self._thumb = thumb
        self.scrollbar.set(first, last)
        self._sync_file_rows(float(first), float(last))
        if float(first) <= 0 and float(last) >= 1:
            self.scrollbar.place_forget()
        elif not self.scrollbar.winfo_manager():
            # Overlay a reserved gutter: displaying a scrollbar never resizes the canvas.
            self.scrollbar.place(in_=self._gutter, relwidth=1, relheight=1)
            self.scrollbar.lift()

    def _resize(self, event):
        if event.width == self._width:
            return
        self._width = event.width
        if self._file_rows:
            self._position_file_rows(self._mapped_rows)
            self._region()
        else:
            self.canvas.itemconfigure(self.body_window, width=event.width)

    def _region(self, _event=None):
        bounds = ((0, 0, self._width or 1, self._row_stride * len(self._file_rows))
                  if self._file_rows else self.canvas.bbox(self.body_window))
        if bounds and bounds != self._bounds:
            self._bounds = bounds
            self.canvas.configure(scrollregion=bounds)

    def set_file_rows(self, rows, stride=0, kind=None):
        """Keep native controls, with one canvas for file rows instead of native row frames."""
        for controls in self._file_rows:
            for widget in controls:
                widget.destroy()
        self.canvas.delete("file-row")
        self._file_rows = tuple(rows)
        self._file_items.clear()
        self._file_item_geometry.clear()
        self._highlighted.clear()
        self._mapped_rows.clear()
        self._row_stride = stride
        self._list_kind = kind
        if rows:
            self.canvas.itemconfigure(self.body_window, state="hidden")
        else:
            self.canvas.itemconfigure(self.body_window, state="normal", width=self._width or 1)
        self.canvas.configure(yscrollincrement=stride)
        for index, controls in enumerate(rows):
            # The canvas owns the static highlight and rail, not separate windows.
            background = self.canvas.create_rectangle(0, 0, 0, 0, fill=SELECT_FILL, outline="",
                                                      state="hidden", tags="file-row")
            rail = self.canvas.create_rectangle(0, 0, 0, 0, fill=BLUE, outline="",
                                                state="hidden", tags="file-row")
            windows = tuple(self.canvas.create_window(0, 0, window=widget, anchor="nw",
                                                       state="hidden", tags="file-row") for widget in controls)
            self._file_items.append((background, rail, windows))
            for widget in controls:
                if isinstance(widget, ttk.Label):
                    continue
                widget.bind("<Tab>", lambda event, i=index: self._next_file_row(event, i, 1))
                widget.bind("<Shift-Tab>", lambda event, i=index: self._next_file_row(event, i, -1))
        self._region()
        if rows:
            self._sync_file_rows(*self.canvas.yview())

    def highlight_file_row(self, index, selected):
        background, rail, _ = self._file_items[index]
        if selected:
            self._highlighted.add(index)
            self._position_file_rows((index,))
        else:
            self._highlighted.discard(index)
        for item in (background, rail):
            self.canvas.itemconfigure(item, state="normal" if selected else "hidden")

    def _position_file_rows(self, indices, *, show=False):
        width = self._width or self.canvas.winfo_width()
        if self._list_kind == "templates":
            weight_width = min(63, max(48, width // 5))
            positions = ((5, 23), (31, max(12, width - weight_width - 39)),
                         (max(44, width - weight_width - 4), weight_width))
        else:
            gear_width = 34
            placement_width = min(151, max(100, width // 3))
            placement_x = max(46, width - placement_width - gear_width - 8)
            positions = ((3, 23), (29, max(12, placement_x - 33)),
                         (placement_x, placement_width), (placement_x + placement_width + 4, gear_width))
        stride = self._row_stride
        for index in indices:
            background, rail, windows = self._file_items[index]
            y = index * stride
            if index in self._highlighted:
                self.canvas.coords(background, 0, y, width, y + stride - 3)
                self.canvas.coords(rail, 0, y, 3, y + stride - 3)
            for item, (x, size) in zip(windows, positions):
                target = (x, y + 2, size, stride - 7)
                actual = self._file_item_geometry.get(item)
                if actual is None or actual[:2] != target[:2]:
                    self.canvas.coords(item, *target[:2])
                options = {}
                if actual is None or actual[2:] != target[2:]:
                    options.update(width=target[2], height=target[3])
                if show:
                    options["state"] = "normal"
                if options:
                    self.canvas.itemconfigure(item, **options)
                self._file_item_geometry[item] = target

    def _sync_file_rows(self, first, last):
        if not self._file_rows:
            return
        size = len(self._file_rows)
        if self.canvas.winfo_height() <= 1:
            lo, hi = 0, min(2, size)
        else:
            lo = max(0, int(first * size))
            hi = min(size, max(lo + 1, int(last * size + .999)))
        wanted = set(range(lo, hi))
        if wanted == self._mapped_rows:
            return
        focused = self.focus_get()
        for index in self._mapped_rows - wanted:
            if focused in self._file_rows[index]:
                wanted.add(index)
            else:
                # Zero-cost static canvas items remain outside the visible area.
                for item in self._file_items[index][2]:
                    self.canvas.itemconfigure(item, state="hidden")
        self._position_file_rows(wanted - self._mapped_rows, show=True)
        self._mapped_rows = wanted

    @staticmethod
    def _row_controls(widgets):
        return [w for w in widgets
                if not isinstance(w, ttk.Label) and not (w.instate(("disabled",)) if isinstance(w, ttk.Widget)
                        else str(w.cget("state")) == "disabled")]

    def _next_file_row(self, event, index, delta):
        controls = self._row_controls(self._file_rows[index])
        if not controls or event.widget is not (controls[-1] if delta == 1 else controls[0]):
            return None
        next_index = index + delta
        if not 0 <= next_index < len(self._file_rows):
            return None
        next_controls = self._row_controls(self._file_rows[next_index])
        if not next_controls:
            return None
        self.show_control(next_controls[0] if delta == 1 else next_controls[-1])
        return "break"

    def show_control(self, widget):
        if self._file_rows:
            index = next((i for i, widgets in enumerate(self._file_rows) if widget in widgets), None)
            if index is not None:
                total = len(self._file_rows) * self._row_stride
                top = self._row_stride * index
                current = self.canvas.canvasy(0)
                viewport = self.canvas.winfo_height()
                if top < current or top + self._row_stride > current + viewport:
                    new_top = top if top < current else max(0, top + self._row_stride - viewport)
                    self.canvas.yview_moveto(new_top / total)
                    self._sync_file_rows(*self.canvas.yview())
        widget.focus_set()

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
            from mailprobe.ui_settings import Controller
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
        self._layout_size = None
        self._panel_height = None
        self._header_cache = {}
        self._header_entries = {}
        self._custom_entries = {}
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
        root.option_add("*Font", "{Segoe UI} 10")
        # Leave room for two header rows at the minimum, including Windows text scaling.
        # Never demand more height than the window can use on this display.
        line_px = font.nametofont("TkDefaultFont", root=root).metrics("linespace")
        scaled_minimum = 515 + max(0, line_px - 15) * 9
        self.root.minsize(min(485, width), min(height, scaled_minimum))
        self._styles()
        self._chrome()
        self._build_quick()
        self._build_advanced()
        self._wide_threshold = max(660, 2 * (self.add_standard.winfo_reqwidth() + self.add_custom.winfo_reqwidth()) + 248)
        self._build_log()
        self.model = controller_factory(self)
        self.model.build_options(self.options_scroll.body, self.set_options_status)
        self.root.protocol("WM_DELETE_WINDOW", self.model.close)
        # The unique shell tag sees only its own geometry, not every child window.
        self.shell.bind("<Configure>", self._schedule_reflow)
        self.refresh_catalog()
        self.show_view("quick")
        self.model.present_initial()

    def _styles(self):
        style = ttk.Style(self.root)
        self._icons = {}
        self._label_font = font.nametofont("TkDefaultFont", root=self.root)
        style.configure("MP.TFrame", background=SURFACE)
        style.configure("MP.TLabel", background=SURFACE, foreground=INK)
        style.configure("MP.Muted.TLabel", background=SURFACE, foreground=MUTED)
        style.configure("MP.Warn.TLabel", background=SURFACE, foreground=WARN)
        style.configure("MP.TCheckbutton", background=SURFACE)
        style.configure("MP.Selected.TCheckbutton", background=SELECT_FILL)
        if "MP.Field.border" not in style.element_names():
            style.element_create("MP.Field.border", "from", "clam", "Entry.field")
        if "MP.Combo.border" not in style.element_names():
            style.element_create("MP.Combo.border", "from", "clam", "Combobox.field")

        _BORDER_NORMAL   = FIELD_EDGE
        _BORDER_FOCUS    = BLUE
        _BORDER_INVALID  = "#b3261e"
        _BORDER_DISABLED = "#c8cdd3"
        _BG_NORMAL       = "white"
        _BG_DISABLED     = "#e8eaed"
        _BG_INVALID      = "#fff0ec"

        _entry_roles = [
            ("MP.Field.TEntry",    (8, 5),  _BG_NORMAL,   INK,       False),
            ("MP.Invalid.TEntry",  (8, 5),  _BG_INVALID,  "#7b2018", True),
            ("MP.Quantity.TEntry", (5, 2),  _BG_NORMAL,   INK,       False),
        ]
        for _name, _pad, _bg, _fg, _is_invalid in _entry_roles:
            style.layout(_name, [
                ("MP.Field.border", {"sticky": "nswe", "border": 1, "children": [
                    ("Entry.padding", {"sticky": "nswe", "children": [
                        ("Entry.textarea", {"sticky": "nswe"})
                    ]})
                ]})
            ])
            _bc = _BORDER_INVALID if _is_invalid else _BORDER_NORMAL
            style.configure(_name, padding=_pad,
                            fieldbackground=_bg, foreground=_fg,
                            bordercolor=_bc, lightcolor=_bg, darkcolor=_bg,
                            borderwidth=1, relief="flat")
            if _is_invalid:
                _fills_invalid = [("disabled", _BG_DISABLED), ("focus", _BG_INVALID)]
                style.map(_name,
                          fieldbackground=_fills_invalid,
                          bordercolor=[("focus", _BORDER_INVALID)],
                          lightcolor=_fills_invalid,
                          darkcolor=_fills_invalid)
            else:
                _fills_normal = [("disabled", _BG_DISABLED), ("invalid", _BG_INVALID), ("focus", _BG_NORMAL), ("readonly", _BG_NORMAL)]
                style.map(_name,
                          fieldbackground=_fills_normal,
                          bordercolor=[("focus", _BORDER_FOCUS), ("invalid", _BORDER_INVALID), ("disabled", _BORDER_DISABLED)],
                          lightcolor=_fills_normal,
                          darkcolor=_fills_normal,
                          foreground=[("disabled", MUTED)])

        style.layout("MP.Field.TCombobox", [
            ("MP.Combo.border", {"sticky": "nswe", "border": 1, "children": [
                ("Combobox.downarrow", {"side": "right", "sticky": "ns"}),
                ("Combobox.padding", {"sticky": "nswe", "children": [
                    ("Combobox.textarea", {"sticky": "nswe"})
                ]})
            ]})
        ])
        style.configure("MP.Field.TCombobox", padding=(7, 4),
                        fieldbackground=_BG_NORMAL, foreground=INK,
                        bordercolor=_BORDER_NORMAL, lightcolor=_BG_NORMAL, darkcolor=_BG_NORMAL,
                        borderwidth=1, relief="flat")
        _fills_combo = [("disabled", _BG_DISABLED), ("focus", _BG_NORMAL), ("readonly", _BG_NORMAL)]
        style.map("MP.Field.TCombobox",
                  fieldbackground=_fills_combo,
                  bordercolor=[("focus", _BORDER_FOCUS), ("disabled", _BORDER_DISABLED)],
                  lightcolor=_fills_combo,
                  darkcolor=_fills_combo,
                  foreground=[("disabled", MUTED)])

        style.configure("MP.History.Treeview", fieldbackground=SURFACE, background=SURFACE,
                        foreground=INK,
                        rowheight=self._label_font.metrics("linespace") + 12, borderwidth=0)
        style.map("MP.History.Treeview",
                  background=[("selected", SELECT_FILL)],
                  foreground=[("selected", INK)])
        style.configure("MP.History.Treeview.Heading", padding=(6, 4), relief="flat",
                        background=SURFACE, foreground=MUTED, font=HEADING)
        style.layout("MP.History.Treeview.Heading", [
            ("Treeheading.cell", {"sticky": "nswe"}),
            ("Treeheading.padding", {"sticky": "nswe", "children": [("Treeheading.text", {"sticky": "w"})]}),
        ])

        style.configure("TButton", padding=(10, 5), anchor="center")
        for name, fill, edge, hover, pressed, ink in (
            ("Primary", BLUE,        BLUE,        "#245ee4", "#163aa8", "#ffffff"),
            ("Stop",    "#a11f2d",   "#a11f2d",   "#b62a38", "#851622", "#ffffff"),
            ("Selected", SELECT_FILL, SELECT_EDGE, "#dfebff", "#cddfff", INK),
        ):
            element = f"MP.{name}.border"
            sty = f"MP.{name}.TButton"
            if element not in style.element_names():
                style.element_create(element, "from", "clam", "Button.border")
            style.layout(sty, [(element, {"sticky": "nswe", "border": 1, "children": [
                ("Button.focus", {"sticky": "nswe", "children": [
                    ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})
                ]})
            ]})])
            style.configure(sty, background=fill, foreground=ink, anchor="center", padding=(10, 5),
                            bordercolor=edge, lightcolor=fill, darkcolor=fill, borderwidth=1,
                            relief="raised",
                            focuscolor="#85adf6", focusthickness=1)
            style.map(sty,
                      background=[("disabled", "#ededed"), ("pressed", pressed), ("active", hover)],
                      bordercolor=[("disabled", "#dce0e5"), ("pressed", edge), ("active", edge)],
                      lightcolor=[("disabled", "#ededed"), ("pressed", pressed), ("active", hover)],
                      darkcolor=[("disabled", "#ededed"), ("pressed", pressed), ("active", hover)],
                      foreground=[("disabled", "#687180")])

        for state, fill in (("Send", BLUE), ("Halt", "#a11f2d"), ("Status", "#edf1f7")):
            style.configure(f"MP.{state}.TFrame", background=fill,
                            borderwidth=1 if state == "Status" else 0,
                            relief="solid" if state == "Status" else "flat")
            style.configure(f"MP.{state}.TLabel", background=fill,
                            foreground="#ffffff" if state in ("Send", "Halt") else INK)

    def card(self, parent, title=None, *, padding=12):
        outer = tk.Frame(parent, background=SURFACE, highlightthickness=1, highlightbackground=LINE, highlightcolor=LINE)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)
        inner = ttk.Frame(outer, style="MP.TFrame", padding=padding)
        inner.grid(row=0, column=0, sticky="nsew")
        inner.columnconfigure(0, weight=1)
        outer.content = inner
        if title:
            ttk.Label(inner, text=title, style="MP.TLabel", font=HEADING).grid(row=0, column=0, sticky="w", pady=(0, 8))
        return outer

    def _icon(self, key, ink=MUTED):
        marks = {
            "gear": ("...###...", ".#.#.#.#.", "..#####..", "###...###", ".##...##.",
                     "###...###", "..#####..", ".#.#.#.#.", "...###..."),
            "save": ("########.", "#.#..#.##", "#.####.##", "#......##", "#.####.##",
                     "#.#..#.##", "#.#..#.##", "#########"),
            "load": (".........", "####.....", "#..#####.", "#......#.", "########.",
                     "#.......#", ".#.....#.", "..#####.."),
            "lock": ("..#####..", ".#.....#.", ".#.....#.", "#########", "#.......#",
                     "#...#...#", "#...#...#", "#########"),
            "remove": ("#.....#", ".#...#.", "..#.#..", "...#...", "..#.#..", ".#...#.", "#.....#"),
            "reset": ("..#####..", ".#.....#.", "###.....#", ".#......#", "........#",
                      ".......#.", "..#####.."),
        }
        image_key = key, ink
        if image_key not in self._icons:
            art = marks[key]
            image = tk.PhotoImage(master=self.root, width=13, height=13)
            x0, y0 = (13 - len(art[0])) // 2, (13 - len(art)) // 2
            for y, line in enumerate(art):
                for x, mark in enumerate(line):
                    if mark == "#":
                        image.put(ink, (x + x0, y + y0))
            self._icons[image_key] = image
        return self._icons[image_key]

    def _placeholder(self, parent, variable, text):
        shell = ttk.Frame(parent, style="MP.TFrame")
        shell.columnconfigure(0, weight=1)
        field = ttk.Entry(shell, textvariable=variable, style="MP.Field.TEntry")
        field.grid(sticky="ew")
        overlay = ttk.Label(shell, text=text, foreground=MUTED, background="white", takefocus=False)
        def update(*_):
            if not variable.get():
                overlay.place(x=10, rely=.5, anchor="w")
                overlay.lift()
            else:
                overlay.place_forget()
        overlay.bind("<Button-1>", lambda _event: field.focus_set())
        trace = variable.trace_add("write", update)
        shell.bind("<Destroy>", lambda event: variable.trace_remove("write", trace) if event.widget is shell else None)
        Hint(field, text)
        update()
        return shell, field

    def _chrome(self):
        self.shell = ttk.Frame(self.root, style="MP.TFrame", padding=(24, 16, 24, 12))
        self.shell.pack(fill="both", expand=True)
        self.shell.columnconfigure(0, weight=1)
        self.shell.rowconfigure(2, weight=1)
        bar = ttk.Frame(self.shell, style="MP.TFrame")
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        bar.columnconfigure(3, weight=1)
        self.mode_buttons = {}
        for col, (mode, label, help_text) in enumerate((
            ("quick", "Quick Send", "Quick Send"), ("advanced", "Advanced", "Advanced"), ("options", "", "Options"),
        )):
            button = ttk.Button(bar, text=label, width=3 if mode == "options" else 11,
                                command=lambda m=mode: self.show_view(m))
            if mode == "options":
                button.configure(image=self._icon("gear"))
            button.grid(row=0, column=col, sticky="w", padx=(0, 6))
            self.mode_buttons[mode] = button
            if mode == "options":
                Hint(button, help_text)
        self.setup_bar = ttk.Frame(bar, style="MP.TFrame")
        self.setup_bar.grid(row=0, column=4, sticky="e")
        self.save_setup = ttk.Button(self.setup_bar, text="Save", image=self._icon("save"), compound="left", width=7, command=lambda: self.model.open_setup(True))
        self.load_setup = ttk.Button(self.setup_bar, text="Load", image=self._icon("load"), compound="left", width=7, command=lambda: self.model.open_setup(False))
        self.save_setup.pack(side="left", padx=(0, 4))
        self.load_setup.pack(side="left")
        Hint(self.save_setup, lambda: "Save setup (unsaved changes)" if self.model.setup_dirty() else "Save setup")
        Hint(self.load_setup, "Load setup")
        ttk.Separator(self.shell).grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self.view_host = ttk.Frame(self.shell, style="MP.TFrame")
        self.view_host.grid(row=2, column=0, sticky="nsew")
        self.views = {}
        for mode in ("quick", "advanced", "options", "log"):
            pane = ttk.Frame(self.view_host, style="MP.TFrame")
            pane.columnconfigure(0, weight=1)
            pane.rowconfigure(0, weight=1)
            self.views[mode] = pane
        self.options_scroll = ScrollArea(self.views["options"])
        self.options_scroll.grid(row=0, column=0, sticky="nsew")
        self.footer = ttk.Frame(self.shell, style="MP.TFrame")
        footer_height = max(44, self._label_font.metrics("linespace") + 22)
        self.footer.configure(height=footer_height)
        self.footer.grid_propagate(False)
        self.footer.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        self.footer.columnconfigure(0, weight=1)
        self.footer.rowconfigure(0, weight=1)
        self.status_area = ttk.Frame(self.footer, style="MP.Status.TFrame", padding=(7, 3))
        self.status_area.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.status_area.columnconfigure(0, weight=1)
        self.status_area.rowconfigure(0, weight=1)
        self.status_label = ttk.Label(self.status_area, textvariable=self.status, style="MP.Status.TLabel", width=1, anchor="w")
        self.status_label.grid(row=0, column=0, sticky="ew", padx=(4, 0))
        Hint(self.status_label, self.status.get)
        self.progress_count = ttk.Label(self.status_area, textvariable=self.progress_text, style="MP.Status.TLabel", padding=(5, 0, 0, 0))
        self.progress_count.grid(row=0, column=1, sticky="e")
        self.progress = ttk.Progressbar(self.status_area, mode="determinate", maximum=1, value=0, length=10)
        # Place the thin progress fill inside the status track without changing its preferred height.
        self.option_feedback = ttk.Frame(self.footer, style="MP.Status.TFrame", padding=(10, 4))
        self.option_feedback.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        option_label = ttk.Label(self.option_feedback, textvariable=self.options_status,
                                 style="MP.Status.TLabel", width=1, anchor="w")
        option_label.pack(fill="both", expand=True)
        Hint(option_label, self.options_status.get)
        self.log_button = ttk.Button(self.footer, text="Log", width=5, command=self._toggle_log)
        self.log_button.grid(row=0, column=1, sticky="ns", padx=(0, 5))
        send_width = max(112, self._label_font.measure("Stopping…") + 43)
        self.send_control = ttk.Frame(self.footer, style="MP.Send.TFrame",
                                      width=send_width, padding=(3, 4, 5, 4))
        self.send_control.grid_propagate(False)
        self.send_control.grid(row=0, column=2, sticky="ns")
        self.send_control.columnconfigure(0, weight=1)
        self.send_control.rowconfigure(0, weight=1)
        self.send_button = ttk.Button(self.send_control, width=7, padding=(3, 3), command=self._send_or_stop)
        Hint(self.send_button, self.send_context)
        self.send_button.grid(row=0, column=0, sticky="nsew")
        self.quantity_entry = ttk.Entry(self.send_control, width=3, justify="center", textvariable=self.count, style="MP.Quantity.TEntry")
        self.quantity_entry.grid(row=0, column=1, sticky="ns")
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
        fields = ttk.Frame(parent, style="MP.TFrame", padding=(1, 2, 1, 12))
        fields.grid(row=0, column=0, sticky="ew")
        fields.columnconfigure(1, weight=4)
        fields.columnconfigure(3, weight=1)
        self.quick_template = tk.StringVar(self.root)
        self.quick_from = tk.StringVar(self.root)
        self.use_template = tk.BooleanVar(self.root, True)
        self.quick_to = tk.StringVar(self.root)
        for index, title in enumerate(("Template", "From", "To")):
            ttk.Label(fields, text=title, style="MP.TLabel", width=10).grid(row=index, column=0, sticky="w", pady=3)
        self.template_combo = ttk.Combobox(fields, state="readonly", textvariable=self.quick_template,
                                           style="MP.Field.TCombobox")
        self.template_combo.grid(row=0, column=1, columnspan=3, sticky="ew", pady=3)
        self.template_combo.bind("<<ComboboxSelected>>", self._quick_selection)
        self.quick_from_entry = ttk.Entry(fields, textvariable=self.quick_from, style="MP.Field.TEntry")
        self.quick_from_entry.grid(row=1, column=1, sticky="ew", pady=3)
        self.use_template_button = ttk.Checkbutton(fields, text="Use template", variable=self.use_template,
                                                   style="MP.TCheckbutton", command=self._quick_source_changed)
        self.use_template_button.grid(row=1, column=2, sticky="w", padx=(7, 0))
        self.quick_to_entry = ttk.Entry(fields, textvariable=self.quick_to, style="MP.Field.TEntry")
        self.quick_to_entry.grid(row=2, column=1, sticky="ew", pady=3)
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
        history_card = self.card(parent, "Send history", padding=(12, 10))
        history_card.grid(row=1, column=0, sticky="nsew")
        history = history_card.content
        history.rowconfigure(1, weight=1)
        self.history = ttk.Treeview(history, columns=("time", "send", "result"), show="headings",
                                    selectmode="browse", height=6, style="MP.History.Treeview")
        for col, label, width in (("time", "Time", 126), ("send", "Send", 245), ("result", "Result", 260)):
            self.history.heading(col, text=label)
            self.history.column(col, width=width, minwidth=82, anchor="w")
        self.history_scroll = ttk.Scrollbar(history, orient="vertical", command=self.history.yview)
        self.history.configure(yscrollcommand=lambda first, last: self._history_scroll(first, last))
        self.history.grid(row=1, column=0, sticky="nsew")
        self.history_scroll.grid(row=1, column=1, sticky="ns")
        self.history_empty = ttk.Label(history, text="No sends yet.", padding=(8, 8), style="MP.Muted.TLabel")
        self.history_empty.grid(row=1, column=0, sticky="nw", pady=(28, 0))
        Hint(self.template_combo, "Choose a template from the configured Templates folder.")
        Hint(self.quick_to_entry, "Required. Enter comma-separated email addresses.")
        self._locked_widgets.extend((self.template_combo, self.quick_from_entry, self.use_template_button, self.quick_to_entry))

    def _build_advanced(self):
        parent = self.views["advanced"]
        self.advanced = ttk.Frame(parent, style="MP.TFrame")
        self.advanced.grid(row=0, column=0, sticky="nsew")
        self.advanced.columnconfigure(0, weight=1)
        self.templates_panel = self.card(self.advanced, "Templates")
        self.attachments_panel = self.card(self.advanced, "Attachments")
        templates = self.templates_panel.content
        attachments = self.attachments_panel.content
        templates.rowconfigure(2, weight=1)
        attachments.rowconfigure(1, weight=1)
        labels = ttk.Frame(templates, style="MP.TFrame")
        labels.grid(row=1, column=0, sticky="ew", padx=(28, 22), pady=(0, 4))
        labels.columnconfigure(0, weight=1)
        ttk.Label(labels, text="Template", foreground=MUTED).grid(row=0, column=0, sticky="w")
        ttk.Label(labels, text="Weight", foreground=MUTED).grid(row=0, column=1, sticky="e")
        self.templates_scroll = ScrollArea(templates)
        self.templates_scroll.grid(row=2, column=0, sticky="nsew")
        self.attachments_scroll = ScrollArea(attachments)
        self.attachments_scroll.grid(row=1, column=0, sticky="nsew")
        self.header_panel = self.card(self.advanced, padding=(12, 9))
        header = self.header_panel.content
        header.rowconfigure(3, weight=1)
        title = ttk.Frame(header, style="MP.TFrame")
        title.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        title.columnconfigure(0, weight=1)
        self.header_title = ttk.Label(title, style="MP.TLabel", font=HEADING, anchor="w")
        self.header_title.grid(row=0, column=0, sticky="ew")
        Hint(self.header_title, lambda: getattr(self, "_heading_hint", ""))
        self.edited_label = ttk.Label(title, text="Edited in memory", style="MP.Warn.TLabel")
        self.edited_label.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self.header_tools = ttk.Frame(header, style="MP.TFrame")
        self.header_tools.grid(row=1, column=0, sticky="ew", pady=(0, 5))
        self.header_tools.columnconfigure(0, weight=1)
        self.header_query = tk.StringVar(self.root)
        search, self.header_search = self._placeholder(self.header_tools, self.header_query, "Search headers")
        search.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.header_query.trace_add("write", lambda *_: self._search_changed())
        self.add_standard = ttk.Button(self.header_tools, text="Add standard", command=self._standard_dialog)
        self.add_custom = ttk.Button(self.header_tools, text="Add custom", command=self._add_custom)
        self.add_standard.grid(row=0, column=1, padx=(0, 4))
        self.add_custom.grid(row=0, column=2)
        ttk.Separator(header).grid(row=2, column=0, sticky="ew")
        self.headers_scroll = ScrollArea(header)
        self.headers_scroll.grid(row=3, column=0, sticky="nsew")
        self.advanced_note = tk.StringVar(self.root)
        self.advanced_feedback = ttk.Frame(self.advanced, style="MP.TFrame")
        self.advanced_feedback.columnconfigure(0, weight=1)
        ttk.Label(self.advanced_feedback, textvariable=self.advanced_note, style="MP.Warn.TLabel",
                  wraplength=480).grid(row=0, column=0, sticky="w")
        self.advanced_options = ttk.Button(self.advanced_feedback, text="Options", command=lambda: self.show_view("options"))
        self.advanced_options.grid(row=0, column=1, sticky="e")
        self._locked_widgets.extend((self.header_search, self.add_standard, self.add_custom,
                                     self.save_setup, self.load_setup))

    def _build_log(self):
        parent = self.views["log"]
        card = self.card(parent, padding=8)
        card.grid(row=0, column=0, sticky="nsew")
        log_panel = card.content
        log_panel.rowconfigure(0, weight=1)
        self.log = tk.Text(log_panel, wrap="word", font=("Consolas", 10), state="disabled",
                           borderwidth=0, highlightthickness=1, highlightbackground=LINE,
                           highlightcolor=BLUE, relief="flat", background="white", foreground=INK,
                           padx=8, pady=8, undo=False, takefocus=True)
        sb = ttk.Scrollbar(log_panel, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        Hint(self.log, "Read-only status log. Select text to copy.")

    def _schedule_reflow(self, event):
        if event.widget is self.shell and self._reflow_id is None:
            self._reflow_id = self.root.after_idle(self._reflow)

    def _reflow(self):
        if self._reflow_id is not None:
            self.root.after_cancel(self._reflow_id)
            self._reflow_id = None
        width = self.root.winfo_width()
        if width <= 1:
            width = self.root.winfo_reqwidth()
        height = self.root.winfo_height()
        if (width, height) == self._layout_size:
            return
        self._layout_size = width, height
        wide = width >= self._wide_threshold
        rows = 2 if wide else 3
        if wide != self._wide:
            self._wide = wide
            self._panel_height = None
            if wide:
                self.templates_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 5), pady=0)
                self.attachments_panel.grid(row=0, column=1, sticky="nsew", padx=(5, 0), pady=0)
                self.header_panel.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(7, 0))
                self.advanced.columnconfigure(1, weight=1, uniform="file-panels")
                self.advanced.columnconfigure(0, uniform="file-panels")
            else:
                self.templates_panel.grid(row=0, column=0, sticky="nsew", padx=0, pady=0)
                self.attachments_panel.grid(row=1, column=0, sticky="nsew", padx=0, pady=(4, 0))
                self.header_panel.grid(row=2, column=0, columnspan=1, sticky="nsew", pady=(6, 0))
                self.advanced.columnconfigure(1, weight=0, uniform="")
                self.advanced.columnconfigure(0, uniform="")
            self.advanced_feedback.grid(row=rows, column=0, columnspan=2 if wide else 1, sticky="ew", pady=(3, 0))
        # Keep file-list heights stable inside each vertical band. Short windows
        # reserve the remaining workspace for the editor, including scaled fonts.
        if wide:
            # Preserve the reference's 236 px at launch, but don't stretch the
            # file panels into the header area at intermediate heights.
            desired = 236 if height >= 730 else max(104, min(224, ((height - 500) // 32) * 16 + 104))
        else:
            desired = 74 if height <= 620 else min(114, 74 + ((height - 620) // 40) * 10)
        if desired != self._panel_height:
            self._panel_height = desired
            for index in range(4):
                self.advanced.rowconfigure(index, weight=1 if index == rows - 1 else 0,
                                           minsize=desired if index < rows - 1 else 0)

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
            self.progress.place(x=7, rely=1, y=-8, relwidth=1, width=-14, height=4)
            self.progress_text.set(f"0 / {total}" if total else "")
        elif mode is None and was_running:
            self.progress.place_forget()
            self._unlock_after_run()
        self._update_footer()

    def _lock_for_run(self):
        targets = list(self._locked_widgets)
        for panel in (self.templates_scroll.canvas, self.attachments_scroll.canvas, self.headers_scroll.body):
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
        self.send_control.configure(style="MP.Halt.TFrame" if self.active_mode else "MP.Send.TFrame")
        if self.active_mode:
            self.send_button.configure(text="Stopping…" if self.stopping else "Stop",
                                       style="MP.Stop.TButton", state="disabled" if self.stopping else "normal")
            display_count = str(self.active_total)
            quantity_state = "disabled"
        else:
            self.send_button.configure(text="Send", style="MP.Primary.TButton", state="normal")
            display_count = "1" if self.composer == "quick" else self.model.quantity
            quantity_state = "readonly" if self.composer == "quick" else "normal"
        self._syncing = True
        try:
            self.count.set(display_count)
            self.quantity_entry.configure(state=quantity_state)
        finally:
            self._syncing = False

    def send_context(self):
        if self.view == "log" and not self.active_mode:
            return "Send using " + ("Quick Send" if self.composer == "quick" else "Advanced")
        return ""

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
                pane.place(x=0, y=0, relwidth=1, relheight=1)
            else:
                pane.place_forget()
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
        dirty = self.model.setup_dirty()
        self.save_setup.configure(style="MP.Primary.TButton" if dirty else "TButton",
                                  image=self._icon("save", "white" if dirty else MUTED))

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

    def _shorten(self, label, pixels):
        if self._label_font.measure(label) <= pixels:
            return label
        lo, hi = 0, len(label)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._label_font.measure(label[:mid] + "…") <= pixels:
                lo = mid
            else:
                hi = mid - 1
        return label[:lo] + "…"

    @staticmethod
    def _clear(body):
        for child in body.winfo_children():
            child.destroy()

    def _render_templates(self):
        area = self.templates_scroll
        offset = area.canvas.yview()[0]
        area.set_file_rows(())
        self._clear(area.body)
        file_rows = []
        self._template_entries = {}
        self._template_indices = {}
        if not self.model.templates:
            ttk.Label(area.body, text="No templates found.", style="MP.Muted.TLabel").grid(row=0, column=0, sticky="w")
        for index, (key, row) in enumerate(self.model.templates.items()):
            included = tk.BooleanVar(area.canvas, row.included)
            check = ttk.Checkbutton(area.canvas, variable=included, style="MP.TCheckbutton",
                                    command=lambda k=key, v=included: self._include(k, v))
            select = tk.Label(area.canvas, text=self._shorten(row.ref.name, 220), takefocus=True,
                              anchor="w", width=1, background=SURFACE, foreground=INK,
                              highlightthickness=1, highlightbackground=SURFACE, highlightcolor=BLUE)
            for seq in ("<ButtonRelease-1>", "<Return>", "<space>"):
                select.bind(seq, lambda _event, k=key, w=select: self._activate_template(k, w))
            weight = tk.StringVar(area.canvas, str(row.weight))
            entry = ttk.Entry(area.canvas, textvariable=weight, width=5, justify="right", style="MP.Field.TEntry",
                              state="normal" if row.included else "disabled")
            weight.trace_add("write", lambda *_, k=key, v=weight: self._weight(k, v))
            self._template_entries[key] = (check, select, entry)
            self._template_indices[key] = index
            file_rows.append((check, select, entry))
            Hint(check, f"Include {row.ref.name} in Advanced sends")
            Hint(select, f"Edit headers for {row.ref.name}")
            Hint(entry, f"Positive whole-number weight for {row.ref.name}")
        area.set_file_rows(file_rows, self._label_font.metrics("linespace") + 20, "templates")
        self._paint_template(self.model.selected, True)
        area.canvas.yview_moveto(offset)

    def _paint_template(self, key, selected):
        if key not in self._template_entries:
            return
        check, label, _ = self._template_entries[key]
        color = SELECT_FILL if selected else SURFACE
        self.templates_scroll.highlight_file_row(self._template_indices[key], selected)
        label.configure(background=color, highlightbackground=color)
        check.configure(style="MP.Selected.TCheckbutton" if selected else "MP.TCheckbutton")

    def _activate_template(self, key, label):
        if not self.active_mode:
            label.focus_set()
            self._select(key)
        return "break"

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
        if previous != key:
            self._paint_template(previous, False)
        self._paint_template(key, True)
        self._syncing = True
        try:
            self.header_query.set("")
        finally:
            self._syncing = False
        self._render_headers(reset_scroll=True)

    def _render_attachments(self):
        area = self.attachments_scroll
        offset = area.canvas.yview()[0]
        area.set_file_rows(())
        self._clear(area.body)
        file_rows = []
        self._attachment_entries = {}
        keys = ["all", "random", *(k for k, row in self.model.templates.items() if row.included)]
        labels = ["All", "Random", *(self.model.templates[k].ref.name for k in keys[2:])]
        if not self.model.attachments:
            ttk.Label(area.body, text="No attachments found.", style="MP.Muted.TLabel").grid(row=0, column=0, sticky="w")
        for key, row in self.model.attachments.items():
            enabled = tk.BooleanVar(area.canvas, row.enabled)
            check = ttk.Checkbutton(area.canvas, variable=enabled, style="MP.TCheckbutton",
                                    command=lambda k=key, v=enabled: self._attachment_enabled(k, v))
            name = ttk.Label(area.canvas, text=self._shorten(row.ref.name, 132), style="MP.TLabel", width=1, anchor="w")
            combo = ttk.Combobox(area.canvas, values=labels, width=14, style="MP.Field.TCombobox",
                                 state="readonly" if row.enabled else "disabled")
            if row.route in keys:
                combo.current(keys.index(row.route))
            else:
                combo.set("Choose placement")
            combo.bind("<<ComboboxSelected>>", lambda _, k=key, cb=combo, routes=keys: self._attachment_route(k, cb, routes))
            gear = ttk.Button(area.canvas, image=self._icon("gear"), padding=(6, 5), command=lambda k=key: self._mime_dialog(k))
            self._attachment_entries[key] = (check, combo, gear)
            file_rows.append((check, name, combo, gear))
            Hint(name, row.ref.name)
            Hint(check, f"Enable {row.ref.name}")
            Hint(combo, f"Placement for {row.ref.name}")
            Hint(gear, f"Attachment options for {row.ref.name}")
        area.set_file_rows(file_rows, self._label_font.metrics("linespace") + 20, "attachments")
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
        base.insert(0, ("to:0", "To", row.to, "Edited" if row.to else "Default"))
        order = {name.casefold(): index for index, name in enumerate(PINNED)}
        return sorted(base, key=lambda row: order.get(row[1].casefold(), len(order)))

    def _search_changed(self):
        if not self._syncing and hasattr(self, "model") and not self.active_mode:
            self._render_headers(reset_scroll=True)

    def _update_edited(self):
        row = self._selected()
        if row and (row.edits or row.to or any(any(pair) for pair in row.custom_headers)):
            self.edited_label.grid()
        else:
            self.edited_label.grid_remove()
        self.update_setup_dirty()

    def _render_headers(self, reset_scroll=False):
        area = self.headers_scroll
        offset = 0 if reset_scroll else area.canvas.yview()[0]
        self._clear(area.body)
        self._header_entries = {}
        self._custom_entries = {}
        row = self._selected()
        heading = f"{row.ref.name} | Header Editor" if row else "Header Editor"
        self.header_title.configure(text=heading, width=1)
        self._heading_hint = heading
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
        custom = [(i, name, val) for i, (name, val) in enumerate(row.custom_headers) if query in name.casefold()]
        if not values and not custom:
            ttk.Label(area.body, text="No matching headers.", style="MP.Muted.TLabel").grid(row=0, column=0, sticky="w")
        pinned = {name.casefold() for name in PINNED}
        # One shared grid keeps columns aligned and avoids an HWND for each row.
        line = area.body
        name_width = max(136, self._label_font.measure("To") + 18)
        line.columnconfigure(0, weight=0, minsize=name_width)
        line.columnconfigure(1, weight=1)
        line.columnconfigure(2, minsize=33)
        line.columnconfigure(3, minsize=33)
        for index, (key, name, value, source) in enumerate(values):
            shown = name
            label = ttk.Label(line, text=self._shorten(shown, name_width - 10), style="MP.TLabel", width=1, anchor="w")
            label.grid(row=index, column=0, sticky="ew", padx=(3, 4))
            field = tk.StringVar(line, value if value is not None else "")
            color = SOURCE_COLOR.get(source, SURFACE)
            entry = tk.Entry(line, textvariable=field, background=color, disabledbackground=color,
                             disabledforeground=MUTED, foreground=INK, insertbackground=INK, relief="flat",
                             borderwidth=3, highlightthickness=1, highlightbackground=FIELD_EDGE,
                             highlightcolor=BLUE, state="disabled" if value is None else "normal")
            entry.grid(row=index, column=1, sticky="ew", ipady=3, padx=(0, 4), pady=(1, 2))
            state = {"source": source}
            field.trace_add("write", lambda *_, k=key, n=name, v=field, w=entry, s=state: self._edit_header(k, n, v, w, s))
            suffix = {"to": "Delivery address for this template only.",
                      "cc": "Display header only; does not route email.",
                      "bcc": "Stripped from outgoing email; does not route email."}.get(name.casefold(), "")
            phrase = {"Default": "Default value", "Imported": "From template", "Edited": "Edited in memory", "Suppressed": "Suppressed"}
            Hint(entry, lambda s=state, n=shown, a=suffix: f"{n}: {phrase.get(s['source'], s['source'])}. {a}".strip())
            Hint(label, f"{shown}. {suffix}".strip())
            if name.casefold() in pinned:
                lock = ttk.Label(line, image=self._icon("lock"), anchor="center", style="MP.Muted.TLabel")
                lock.grid(row=index, column=2, padx=(0, 3))
                Hint(lock, f"{shown} is required; its value can be edited.")
            else:
                remove = ttk.Button(line, image=self._icon("remove"), padding=(6, 4), state="normal" if value is not None else "disabled",
                                    command=lambda k=key, n=name: self._remove_header(k, n))
                remove.grid(row=index, column=2, padx=(0, 3))
                Hint(remove, f"Suppress {name}")
            reset = ttk.Button(line, image=self._icon("reset"), padding=(6, 4), command=lambda k=key: self._reset_header(k))
            reset.grid(row=index, column=3, padx=(0, 3))
            Hint(reset, f"Reset {shown}")
            self._header_entries[key] = (entry, reset)
        for position, (index, name, value) in enumerate(custom):
            self._render_custom_header(line, len(values) + 2 * position, row, index, name, value)
        self._show_custom_errors(row)
        area.canvas.yview_moveto(offset)

    def _edit_header(self, key, name, variable, widget, state):
        value = variable.get()
        row = self._selected()
        if key == "to:0":
            row.to = value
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
        row = self._selected()
        if key == "to:0":
            row.to = ""
        else:
            self._selected().edits.pop(key, None)
        self._render_headers()
        target = self._header_entries[key][1] if key in self._header_entries else self.header_search
        target.focus_set()

    def _render_custom_header(self, parent, grid_row, template, index, name, value):
        name_var = tk.StringVar(parent, name)
        value_var = tk.StringVar(parent, value)
        name_box, name_entry = self._placeholder(parent, name_var, "Header name")
        value_box, value_entry = self._placeholder(parent, value_var, "Header value")
        name_entry.configure(width=14)
        name_box.grid(row=grid_row, column=0, sticky="ew", padx=(3, 4), pady=(1, 2))
        value_box.grid(row=grid_row, column=1, sticky="ew", padx=(0, 4), pady=(1, 2))
        remove = ttk.Button(parent, image=self._icon("remove"), padding=(6, 4),
                            command=lambda: self._delete_custom(index))
        remove.grid(row=grid_row, column=2, padx=(0, 3))
        Hint(remove, "Delete this custom header")
        warning = ttk.Label(parent, style="MP.Warn.TLabel", width=1, anchor="w")
        warning.grid(row=grid_row + 1, column=0, columnspan=3, sticky="ew", padx=(3, 4), pady=(0, 2))
        warning.grid_remove()
        self._custom_entries[index] = (name_entry, value_entry, warning)
        Hint(warning, lambda: str(warning.cget("text")))

        def update(*_):
            if self._selected() is template and not self.active_mode:
                template.custom_headers[index] = (name_var.get(), value_var.get())
                self._show_custom_errors(template)
                self._update_edited()

        for variable, widget in ((name_var, name_box), (value_var, value_box)):
            trace = variable.trace_add("write", update)
            widget.bind("<Destroy>", lambda e, v=variable, w=widget, t=trace:
                        v.trace_remove("write", t) if e.widget is w else None, add="+")

    def _show_custom_errors(self, row):
        occupied = [h.name for h in self._headers_for(self.model.selected)]
        occupied.extend(name for name, _ in row.edits.values())
        errors = custom_header_errors(row.custom_headers, occupied)
        for index, (name_entry, value_entry, warning) in self._custom_entries.items():
            field, text = errors.get(index, ("", ""))
            name_entry.configure(style="MP.Invalid.TEntry" if field == "name" else "MP.Field.TEntry")
            value_entry.configure(style="MP.Invalid.TEntry" if field == "value" else "MP.Field.TEntry")
            if text:
                warning.configure(text=text)
                warning.grid()
            else:
                warning.grid_remove()

    def _add_custom(self):
        row = self._selected()
        if row is None or self.active_mode:
            return
        row.custom_headers.append(("", ""))
        self._focus_custom(len(row.custom_headers) - 1, "name", bottom=True)

    def _delete_custom(self, index):
        row = self._selected()
        if row is None or self.active_mode:
            return
        del row.custom_headers[index]
        self._render_headers()
        next_index = min(index, len(row.custom_headers) - 1)
        if next_index in self._custom_entries:
            self.headers_scroll.show_control(self._custom_entries[next_index][0])
        else:
            self.add_custom.focus_set()

    def _focus_custom(self, index, field, *, bottom=False):
        self._syncing = True
        try:
            self.header_query.set("")
        finally:
            self._syncing = False
        self._render_headers()
        if index in self._custom_entries:
            self.root.update_idletasks()
            if bottom:
                self.headers_scroll.canvas.yview_moveto(1)
            self.headers_scroll.show_control(self._custom_entries[index][1 if field == "value" else 0])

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
        elif field == "custom_header" and key:
            template, index, part = key
            self.show_view("advanced")
            if template in self.model.templates:
                if self.model.selected != template:
                    self._select(template)
                self._focus_custom(index, part)
        elif field == "advanced_to" and key in self.model.templates:
            self.show_view("advanced")
            if self.model.selected != key:
                self._select(key)
            self._focus_header("to:0")
        elif field in ("placement", "weight", "header"):
            self.show_view("advanced")
            if field == "placement" and key in self._attachment_entries:
                self.attachments_scroll.show_control(self._attachment_entries[key][1])
            elif field == "weight" and key in self._template_entries:
                self.templates_scroll.show_control(self._template_entries[key][2])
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
        body = ttk.Frame(dialog, padding=16, style="MP.TFrame")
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
        query = tk.StringVar(dialog)
        search, entry = self._placeholder(body, query, "Search standard headers")
        search.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        listing = ttk.Frame(body, style="MP.TFrame")
        listing.grid(row=2, column=0, sticky="nsew")
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        results = tk.Listbox(listing, height=8, exportselection=False, activestyle="dotbox",
                             background="white", foreground=INK, selectbackground=SELECT_FILL, selectforeground=INK,
                             highlightthickness=1, highlightbackground=LINE, highlightcolor=BLUE)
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
        custom_names = {name.casefold() for name, _ in row.custom_headers if name}
        for name in STANDARD:
            lower = name.casefold()
            candidates = [r for r in all_rows if r[1].casefold() == lower]
            if lower not in pinned and lower not in custom_names and not any(r[2] is not None for r in candidates):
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
        self._open_modal(dialog, entry, 380)

    def _mime_dialog(self, key):
        row = self.model.attachments.get(key)
        if not row or self.active_mode:
            return
        dialog, body, close = self._modal("Attachment options", self._attachment_entries[key][2])
        heading = ttk.Frame(body, style="MP.TFrame")
        heading.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        heading.columnconfigure(1, weight=1)
        ttk.Label(heading, text="Attachment Options", style="MP.TLabel", font=HEADING).grid(row=0, column=0, sticky="w")
        filename = ttk.Label(heading, text=self._shorten(row.ref.name, 200),
                             style="MP.Muted.TLabel", width=1, anchor="w")
        filename.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        Hint(filename, row.ref.name)
        ttk.Separator(heading).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(7, 0))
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
                widget = ttk.Combobox(field, values=list(choices.values()), textvariable=variables[name], state="readonly", width=17,
                                      style="MP.Field.TCombobox")
            else:
                widget = ttk.Entry(field, textvariable=variables[name], width=17, style="MP.Field.TEntry")
            widget.grid(row=1, column=0, sticky="ew")
            widgets[name] = widget
        ttk.Label(body, text="Header preview", style="MP.TLabel", font=HEADING).grid(row=2, column=0, sticky="w", pady=(4, 3))
        preview = tk.Text(body, background="white", height=5, width=44, state="disabled", wrap="word",
                          font=("Consolas", 9), padx=8, pady=7, takefocus=True, borderwidth=0,
                          highlightthickness=1, highlightbackground=LINE, highlightcolor=BLUE)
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
        self._open_modal(dialog, widgets["disposition"], 440)


def main():
    root = tk.Tk()
    MailProbeApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
