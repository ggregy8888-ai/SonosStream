"""Tk views for the stream console. Network and audio work stay off the UI thread."""
from dataclasses import replace
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
import webbrowser

from level_meter import Levels
from speaker_status import StatusPoller, calibration_label
from studio import DEFAULT, LIMITS, Tuning, load_library, valid_name

BASE = "#101619"
PANEL = "#1a2226"
WELL = "#0e1518"
MINT = "#6fe0bf"
TEXT = "#eef4f3"
SUB = "#a8babd"
AMBER = "#ffc379"
RED = "#ff8278"
BUTTON = "#2b393f"
OFF = "#708288"
LINK = "https://support.sonos.com/en/article/automatic-trueplay-tm"


def theme(root):
    root.configure(background=BASE)
    style = ttk.Style(root)
    style.theme_use("clam")
    font = ("Segoe UI", 10)
    root.option_add("*TCombobox*Listbox.background", WELL)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", "#226b5c")
    root.option_add("*TCombobox*Listbox.selectForeground", "white")
    root.option_add("*TCombobox*Listbox.font", font)
    style.configure(".", font=font, background=PANEL, foreground=TEXT, bordercolor=BUTTON,
                    lightcolor=BUTTON, darkcolor=BUTTON, troughcolor=WELL, focuscolor=MINT)
    style.configure("Base.TFrame", background=BASE)
    style.configure("Base.TLabel", background=BASE, foreground=SUB)
    style.configure("Title.TLabel", background=BASE, foreground=TEXT, font=("Segoe UI", 16, "bold"))
    style.configure("Section.TLabel", foreground=MINT, font=("Segoe UI", 10, "bold"))
    style.configure("Field.TLabel", foreground=TEXT, font=("Segoe UI", 10, "bold"))
    style.configure("Accent.TLabel", foreground=MINT, font=("Consolas", 11, "bold"))
    style.configure("Hint.TLabel", foreground=SUB, font=("Segoe UI", 9))
    style.configure("Status.TLabel", font=("Segoe UI", 10, "bold"))
    style.configure("TSeparator", background="#304047")
    style.configure("TButton", background=BUTTON, padding=(9, 5), borderwidth=0, cursor="hand2")
    style.configure("Nudge.TButton", padding=(3, 4), font=("Segoe UI", 9))
    style.map("TButton", background=[("pressed", "#216558"), ("active", "#385158")],
              foreground=[("disabled", OFF)])
    style.configure("TCombobox", padding=5, background=WELL, arrowcolor=SUB,
                    fieldbackground=WELL, foreground=TEXT, bordercolor=BUTTON)
    style.map("TCombobox", fieldbackground=[("readonly", WELL)], foreground=[("disabled", OFF)],
              selectbackground=[("readonly", WELL)], selectforeground=[("readonly", TEXT)],
              bordercolor=[("focus", MINT)])
    style.configure("TCheckbutton", indicatorbackground=WELL, indicatorforeground=WELL, padding=2)
    style.map("TCheckbutton", background=[("active", PANEL)], foreground=[("disabled", OFF)],
              indicatorbackground=[("selected", MINT), ("!selected", WELL)])
    style.configure("Horizontal.TScale", background=MINT, borderwidth=0, sliderlength=15,
                    troughcolor="#34484c", gripcount=0, lightcolor=MINT, darkcolor=MINT)
    style.map("Horizontal.TScale", background=[("disabled", BUTTON), ("active", "#c2fff0")])
    return style


class DeviceHeader(ttk.Frame):
    def __init__(self, master, compact):
        super().__init__(master, style="Base.TFrame")
        self.poller = StatusPoller()
        self.compact = compact
        self.columnconfigure(1, weight=1)
        icon = tk.Canvas(self, width=34, height=34, background=BASE, highlightthickness=0)
        icon.grid(row=0, column=0, rowspan=2, padx=(0, 9))
        for i, size in enumerate((5, 11, 16, 8, 12, 4)):
            icon.create_line(4+i*5, 17-size, 4+i*5, 17+size, width=3, capstyle="round", fill=MINT)
        ttk.Label(self, text="Sonos Stream", style="Title.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Label(self, text="STUDIO    /    1.6.2", style="Base.TLabel",
                  font=("Consolas", 9, "bold"), foreground=MINT).grid(row=1, column=1, sticky="w")
        box = ttk.Frame(self, style="Base.TFrame")
        box.grid(row=2 if compact else 0, column=0 if compact else 2, rowspan=2,
                 columnspan=3 if compact else 1, sticky="ew", pady=(6, 0) if compact else 0)
        box.columnconfigure(0, weight=1)
        self.model = ttk.Label(box, text="Select a room", style="Base.TLabel", anchor="e")
        self.model.grid(row=0, column=0, sticky="e", padx=(0, 10))
        self.calibration = ttk.Label(box, text="Trueplay  --", style="Base.TLabel")
        self.calibration.grid(row=1, column=0, sticky="e", padx=(0, 10))
        self.battery = tk.Canvas(box, width=34, height=18, highlightthickness=0, bg=BASE)
        self.battery.grid(row=0, column=1, padx=(4, 5))
        self.charge = ttk.Label(box, style="Base.TLabel", text="--", foreground=TEXT,
                                font=("Segoe UI", 10, "bold"))
        self.charge.grid(row=0, column=2, sticky="w")
        ttk.Button(box, text="Auto Trueplay guide", style="Nudge.TButton",
                   command=self.guide).grid(row=1, column=1, columnspan=2, sticky="ew", pady=(3, 0))
        self.show(None)
        self.timer = self.after(400, self.tick)

    def select(self, ip, uid):
        self.poller.select(ip, uid)
        self.show(None)

    def destroy(self):
        self.after_cancel(self.timer)
        super().destroy()

    def tick(self):
        value = self.poller.poll()
        if value != self.displayed:
            self.show(value)
        self.timer = self.after(400, self.tick)

    def show(self, info):
        self.displayed = info
        level = info.level if info else None
        name = info.model if info else ("Reading speaker…" if self.poller.selected else "Select a room")
        self.model.config(text=(info.error if info and info.error else name)[:31])
        self.calibration.config(text=calibration_label(info))
        color = OFF if level is None else RED if level <= 10 else AMBER if level <= 25 else MINT
        self.battery.delete("all")
        self.battery.create_rectangle(1, 2, 29, 16, outline=color, width=2)
        self.battery.create_rectangle(31, 6, 33, 12, outline="", fill=color)
        if level:
            self.battery.create_rectangle(4, 5, 4+22*level/100, 13, fill=color, outline="")
        label = "Battery  --" if level is None else f"{level}%"
        if info and info.power:
            label += "  ·  " + info.power
        self.charge.config(text=label, foreground=SUB if level is None else color)

    def guide(self):
        win = tk.Toplevel(self)
        win.title("Auto Trueplay")
        win.transient(self.winfo_toplevel())
        win.resizable(False, False)
        panel = ttk.Frame(win, padding=20)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Auto Trueplay  /  Move 2", style="Section.TLabel").pack(anchor="w")
        for text in ("1. Enable the microphone on your Move 2. For a stereo pair, enable both microphones.",
                     "2. In Sonos on your phone, open Settings and choose the speaker under Your System.",
                     "3. Open Sound > Trueplay and switch Auto Trueplay tuning on or off. Play music to tune the room.",
                     "Move 2 does not report Auto Trueplay on/off through the local calibration query used here. Check its current setting in the Sonos app. The desktop cannot confirm that automatic tuning is active."):
            ttk.Label(panel, text=text, wraplength=355, justify="left").pack(anchor="w", pady=6)
        ttk.Button(panel, text="Sonos guide", command=lambda: webbrowser.open(LINK)).pack(side="left", pady=(10, 0))
        ttk.Button(panel, text="Close", command=win.destroy).pack(side="right", pady=(10, 0))
        win.bind("<Escape>", lambda e: win.destroy())


class MeterPanel(tk.Canvas):
    def __init__(self, master, get_meter, scale):
        super().__init__(master, bg=WELL, height=int(108*scale), width=1, highlightthickness=0)
        self.get_meter = get_meter
        self.scale = scale
        self.previous = None
        self.bind("<Configure>", lambda event: self.draw(force=True))
        self.bind("<Button-1>", self.reset)
        self.bind("<Return>", self.reset)
        self.configure(takefocus=True, cursor="hand2")
        self.timer = self.after(80, self.tick)

    def reset(self, *_):
        meter = self.get_meter()
        if meter:
            meter.reset.set()

    def destroy(self):
        self.after_cancel(self.timer)
        super().destroy()

    def tick(self):
        self.draw()
        self.timer = self.after(65, self.tick)

    def draw(self, force=False):
        meter = self.get_meter()
        v = meter.latest if meter else Levels()
        if time.monotonic() - v.at > 0.8:
            v = Levels(true_peak=v.true_peak, overload=v.overload)
        if v == self.previous and not force:
            return
        self.previous = v
        self.delete("all")
        scale = self.scale
        w = self.winfo_width()/scale
        def label(x, y, text, color=SUB, size=9, anchor="w"):
            self.create_text(x*scale, y*scale, text=text, fill=color, anchor=anchor,
                             font=("Consolas", size, "bold"))
        def rect(x, y, x1, y1, color):
            self.create_rectangle(x*scale, y*scale, x1*scale, y1*scale, outline="", fill=color)
        def number(x):
            return f"{x:+.1f}" if x > -100 else "--"
        x0, x1 = 36, w-254
        if x1 <= x0:
            return
        label(14, 17, "OUTPUT   /   dBFS")
        label(x1+54, 17, "PEAK", anchor="e")
        label(x1+112, 17, "RMS", anchor="e")
        for i in range(2):
            y = 41 + i*25
            label(15, y, "LR"[i], TEXT, 11)
            rect(x0, y-6, x1, y+6, "#253538")
            def pos(db):
                return x0 + (x1-x0)*max(0, min(1, (60 + db)/60))
            for low, high, color in [(-60, -12, MINT), (-12, -3, AMBER), (-3, 0, RED)]:
                if v.peak[i] > low:
                    rect(pos(low), y-6, pos(min(high, v.peak[i])), y+6, color)
            for x in range(x0+6, int(x1), 7):
                rect(x, y-6, x+1, y+6, WELL)
            if v.rms[i] > -60:
                rect(pos(v.rms[i])-1, y-8, pos(v.rms[i])+1, y+8, TEXT)
            label(x1+54, y, number(v.peak[i]), TEXT, 10, "e")
            label(x1+112, y, number(v.rms[i]), SUB, 10, "e")
        for mark in (-60, -36, -18, 0) if w < 580 else (-60, -48, -36, -24, -12, -6, 0):
            label(pos(mark), 89, str(mark), OFF, 8, "center")
        rect(w-126, 14, w-125, 94, BUTTON)
        center = w-63
        hot = v.true_peak > 0
        label(center, 18, "TRUE PEAK", SUB, 9, "center")
        label(center, 43, number(v.true_peak), RED if hot else MINT, 17, "center")
        label(center, 66, "CLIP" if v.overload else "OVER" if hot else "dBTP", RED if hot else SUB, 9, "center")
        label(center, 89, "Click to reset", SUB, 8, "center")

class SoundPanel(ttk.Frame):
    """Factory programs and user snapshots share one selector."""
    def __init__(self, master, presets, choices, settings, initial, changed, scale):
        super().__init__(master, padding=round(16*scale))
        self.configs = presets
        self.choices = dict(choices)
        self.settings = settings
        self.changed = changed
        self.library = load_library(settings.get("sound_library"), presets)
        self.loading = False
        self.current = initial
        self.custom = None
        self.columnconfigure(0, weight=1)
        title = ttk.Frame(self)
        title.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(title, text="SOUND STUDIO", style="Section.TLabel").pack(side="left")
        self.compare = ttk.Button(title, text="Compare dry", style="Nudge.TButton", command=self.toggle)
        self.compare.pack(side="right")
        self.selector = ttk.Combobox(self, state="readonly", width=33, height=16)
        self.selector.grid(row=1, column=0, sticky="ew")
        self.selector.bind("<<ComboboxSelected>>", self.pick)
        self.description = ttk.Label(self, style="Hint.TLabel", wraplength=int(330 * scale))
        self.description.grid(row=2, column=0, sticky="nw", pady=(6, 8))
        self.rowconfigure(2, minsize=int(50*scale))
        self.editor = ttk.Frame(self)
        self.editor.grid(row=3, column=0, sticky="new")
        self.editor.columnconfigure(1, weight=1)
        self.controls = {}
        self.labels = {}
        self.values = {}
        names = ("Effect mix", "Warmth", "Saturation", "Noise", "Crackle", "Wow / flutter",
                 "Stereo width", "Output trim")
        for i, (k, (low, high)) in enumerate(LIMITS.items()):
            self.labels[k] = label = ttk.Label(self.editor, text=names[i])
            label.grid(row=i, column=0, sticky="w", padx=(0, 8), pady=4)
            self.controls[k] = slider = ttk.Scale(self.editor, from_=low, to=high, length=120,
                                                  command=lambda val, key=k: self.move(key, val))
            slider.grid(row=i, column=1, sticky="ew")
            self.values[k] = value = ttk.Label(self.editor, width=7, anchor="e", style="Accent.TLabel")
            value.grid(row=i, column=2, sticky="e")
            slider.bind("<Double-Button-1>", lambda e, key=k: self.default(key))
        ttk.Separator(self.editor).grid(row=8, column=0, columnspan=3, sticky="ew", pady=8)
        self.flags = {}
        for i, (key, name) in enumerate((("match", "Match saturation level"), ("protect", "Protect peaks"),
                                         ("mute", "Mute noise and crackle in silence"))):
            self.flags[key] = tk.BooleanVar()
            ttk.Checkbutton(self.editor, text=name, variable=self.flags[key], command=self.adjust
                            ).grid(row=9+i, column=0, columnspan=3, sticky="w")
        row = ttk.Frame(self.editor)
        row.grid(row=12, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Button(row, text="Save as…", command=self.save).pack(side="left")
        ttk.Button(row, text="Reset", command=self.restore).pack(side="left", padx=6)
        self.delete = ttk.Button(row, text="Delete", command=self.remove)
        self.delete.pack(side="right")
        self.quick = ttk.Frame(self)
        self.quick.grid(row=3, column=0, sticky="new")
        ttk.Label(self.quick, text="TRY AN ANALOG PROFILE", style="Section.TLabel").pack(anchor="w", pady=(6, 8))
        for key in ("lofi_focus", "vinyl_warm", "cassette_metal", "reel_to_reel"):
            ttk.Button(self.quick, text=self.choices[key], command=lambda pid=key: self.select(pid)
                       ).pack(fill="x", pady=3)
        ttk.Label(self.quick, style="Hint.TLabel", wraplength=int(330*scale),
                  text="Choose a profile to adjust its character, compare with clean audio and save your own sound."
                  ).pack(anchor="w", pady=10)
        self.rebuild()
        name = settings.get("active_sound")
        if not isinstance(name, str) or self.library.get(name, {}).get("preset") != initial:
            name = None
        self.selection = None
        self.select(initial, name, Tuning.load(settings.get("sound_controls")), notify=False)

    def rebuild(self):
        names = sorted(self.library, key=str.casefold)
        self.entries = [(k, None) for k in self.choices] + [(self.library[n]["preset"], n) for n in names]
        self.selector["values"] = list(self.choices.values()) + ["Saved  /  " + n for n in names]

    def pick(self, *_):
        i = self.selector.current()
        if i >= 0:
            self.select(*self.entries[i])

    def toggle(self):
        if self.selection is None:
            self.selection = self.tuning
            self.compare.config(text="Return to mix")
            self.changed("none", DEFAULT, False)
        else:
            self.selection = None
            self.compare.config(text="Compare dry")
            self.changed(self.current, self.tuning, False)

    def factory(self, key):
        cfg = self.configs.get(key)
        return replace(DEFAULT, mute=cfg.quiet_pauses) if cfg else DEFAULT

    def select(self, key, custom=None, tuning=None, notify=True):
        self.selection = None
        self.compare.config(text="Compare dry")
        self.current, self.custom = key, custom
        self.selector.current(self.entries.index((key, custom)))
        analog = key not in ("pure", "none")
        self.compare.state(["!disabled"] if analog else ["disabled"])
        self.delete.state(["!disabled"] if custom else ["disabled"])
        self.tuning = tuning or (Tuning.load(self.library[custom]["controls"]) if custom else self.factory(key))
        if analog:
            self.quick.grid_remove()
            self.editor.grid()
            cfg = self.configs[key]
            vinyl = cfg.media_type == "vinyl"
            self.labels["wear"].config(text="Crackle" if vinyl else "Dropouts")
            self.labels["noise"].config(text="Surface noise" if vinyl else "Tape hiss")
            self.loading = True
            for k, slider in self.controls.items():
                val = getattr(self.tuning, k)
                slider.state(["!disabled"])
                slider.set(val)
                self.display(k, val)
            for k, var in self.flags.items():
                var.set(getattr(self.tuning, k))
            self.loading = False
            has_wear = vinyl or cfg.dropout_wear > 0
            self.controls["wear"].state(["!disabled"] if has_wear else ["disabled"])
            if not has_wear:
                self.values["wear"].config(text="Off")
            self.labels["wear"].state(["!disabled"] if has_wear else ["disabled"])
        else:
            self.editor.grid_remove()
            self.quick.grid()
        if notify:
            self.commit()

    def commit(self):
        self.selection = None
        self.compare.config(text="Compare dry")
        self.settings.update(sound_controls=self.tuning.dump(), active_sound=self.custom,
                             sound_library=self.library)
        self.changed(self.current, self.tuning, True)

    def display(self, key, val):
        self.values[key].config(text=f"{val:+d} dB" if key in ("warmth", "trim") else f"{val}%")

    def move(self, key, val):
        if self.loading:
            return
        self.display(key, round(float(val)))
        self.adjust()

    def adjust(self):
        if self.loading or self.current in ("none", "pure"):
            return
        values = {k: round(v.get()) for k, v in self.controls.items()}
        values.update({k: var.get() for k, var in self.flags.items()})
        updated = Tuning.load(values)
        if updated != self.tuning:
            self.tuning = updated
            self.commit()

    def default(self, key):
        if not self.controls[key].instate(["disabled"]):
            self.controls[key].set(getattr(DEFAULT, key))
        return "break"

    def restore(self):
        self.select(self.current, self.custom)

    def save(self):
        name = simpledialog.askstring("Save sound", "Preset name (1–36 characters)",
                                      initialvalue=self.custom or "", parent=self)
        if name is None:
            return
        if not valid_name(name):
            messagebox.showwarning("Save sound", "Enter 1 to 36 printable characters.", parent=self)
            return
        name = name.strip()
        name = next((n for n in self.library if n.casefold() == name.casefold()), name)
        if name in self.library and not messagebox.askyesno("Replace preset", f"Replace {name}?", parent=self):
            return
        self.library[name] = {"preset": self.current, "controls": self.tuning.dump()}
        self.rebuild()
        self.select(self.current, name)

    def remove(self):
        if self.custom and messagebox.askyesno("Delete preset", f"Delete {self.custom}?", parent=self):
            del self.library[self.custom]
            self.rebuild()
            self.select(self.current)

