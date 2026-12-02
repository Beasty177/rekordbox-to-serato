# -*- coding: utf-8 -*-
"""Window for copying Rekordbox playlists into Serato on the same disk."""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

from rb_to_serato import (
    CommitResult,
    PlaylistView,
    TrackView,
    commit,
    drive_title,
    inspect_drive,
    is_removable,
    library_drives,
    load_playlists,
    read_analysis,
)

BG = "#090909"
PANEL = "#141414"
INK = "#f3f0e6"
MUTED = "#9a978c"
ACID = "#dff25a"
LINE = "#2c2c2c"
MISS = "#e07a7a"
HAVE = "#8d8d82"


def asset(name: str) -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")) / name
    return Path(__file__).resolve().parent / "assets" / name


def log_file() -> Path:
    folder = Path(os.environ.get("LOCALAPPDATA", ".")) / "rb-to-serato"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "app.log"


def remember(text: str) -> None:
    try:
        with log_file().open("a", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n")
    except OSError:
        pass


def track_mark(track: TrackView) -> str:
    if not track.exists:
        return "file missing"
    if not track.taggable:
        return "crate only, Serato won't tag this format"
    if track.has_serato:
        return "already in Serato"
    if track.note:
        return track.note
    if track.grid or track.cues or track.loops:
        return "will write"
    return "no cues or beatgrid"


def playlist_meta(playlist: PlaylistView) -> str:
    parts = [f"{len(playlist.tracks)} tracks"]
    if not playlist.crate_exists:
        parts.append("new crate")
    elif playlist.same_order:
        parts.append("crate already exists, same order")
    elif playlist.same_set:
        parts.append("crate already exists, different order")
    elif playlist.same_order is None:
        parts.append("crate already exists")
    else:
        parts.append("crate already exists, different tracks")
    points = sum(len(track.cues) + len(track.loops) for track in playlist.tracks)
    if points:
        parts.append(f"{points} cues and loops")
    return " · ".join(parts)


def self_check() -> int:
    lines = []
    code = 0
    try:
        drives = library_drives()
        lines.append("drives " + ", ".join(str(drive) for drive in drives))
        if not drives:
            lines.append("no library")
        else:
            drive = drives[0]
            rows = load_playlists(drive / "PIONEER" / "rekordbox" / "exportLibrary.db", False)
            lines.append(f"playlists {len(rows)}")
            sample = next((track for playlist in rows for track in playlist["tracks"]), None)
            if sample is not None:
                from rb_to_serato import anlz_for_track, drive_relative

                folder = anlz_for_track(drive, sample, {})
                lines.append(f"anlz {folder}")
                if folder is not None:
                    grid, cues, loops = read_analysis(folder)
                    lines.append(f"grid {len(grid)} cues {len(cues)} loops {len(loops)}")
        lines.append("ok")
    except Exception:
        lines.append(traceback.format_exc())
        code = 1
    report = Path(os.environ.get("TEMP", ".")) / "rb-serato-exe-check.txt"
    report.write_text("\n".join(lines), encoding="utf-8")
    remember("\n".join(lines))
    return code


class App(tk.Tk):
    def __init__(self, preview: bool = False) -> None:
        super().__init__()
        self.preview = preview
        self.title("Rekordbox to Serato")
        self.geometry("1120x740")
        self.minsize(920, 600)
        self.configure(bg=BG)
        self.queue: queue.Queue = queue.Queue()
        self.generation = 0
        self.writing = False
        self.drive: Path | None = None
        self.playlists: list[PlaylistView] = []
        self.rows: list[dict] = []
        self.selected: PlaylistView | None = None
        self.selected_widgets: dict | None = None
        self.drive_buttons: dict[str, tk.Button] = {}
        self._logo = None
        self._build()
        self.after(100, self._drain)
        self.protocol("WM_DELETE_WINDOW", self._close)
        if preview and "--sample" in sys.argv:
            self.after(50, self._show_sample)
        else:
            self.after(50, self.refresh_drives)

    def _build(self) -> None:
        self._icon()
        shell = tk.Frame(self, bg=BG)
        shell.pack(fill="both", expand=True)
        tk.Frame(shell, bg=ACID, width=8).pack(side="left", fill="y")
        body = tk.Frame(shell, bg=BG)
        body.pack(side="left", fill="both", expand=True)

        header = tk.Frame(body, bg=BG)
        header.pack(fill="x", padx=18, pady=(16, 8))
        logo_path = asset("beasty.png")
        if logo_path.is_file():
            self._logo = tk.PhotoImage(file=str(logo_path))
            scale = max(1, round(self._logo.width() / 72))
            if scale > 1:
                self._logo = self._logo.subsample(scale, scale)
            tk.Label(header, image=self._logo, bg=BG).pack(side="left", padx=(0, 14))
        titles = tk.Frame(header, bg=BG)
        titles.pack(side="left", fill="x", expand=True)
        tk.Label(titles, text="Rekordbox to Serato", bg=BG, fg=INK, font=("Segoe UI", 20, "bold"), anchor="w").pack(fill="x")
        tk.Label(
            titles,
            text="Playlist order, cue points and beatgrid. The audio stays on this drive.",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 10),
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        bar = tk.Frame(body, bg=BG)
        bar.pack(fill="x", padx=18, pady=(4, 10))
        self.drive_box = tk.Frame(bar, bg=BG)
        self.drive_box.pack(side="left", fill="x", expand=True)
        tk.Button(
            bar,
            text="Refresh",
            command=self.refresh_drives,
            bg="#1c1c1c",
            fg=INK,
            activebackground="#2a2a2a",
            activeforeground=INK,
            relief="flat",
            padx=12,
            pady=6,
            font=("Segoe UI", 10),
        ).pack(side="right")

        panes = tk.PanedWindow(body, bg=BG, sashwidth=6, sashrelief="flat", bd=0, opaqueresize=False)
        panes.pack(fill="both", expand=True, padx=18, pady=(0, 8))

        left = tk.Frame(panes, bg=PANEL)
        right = tk.Frame(panes, bg=PANEL)
        panes.add(left, width=420)
        panes.add(right)

        left_head = tk.Frame(left, bg=PANEL)
        left_head.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(left_head, text="Playlists", bg=PANEL, fg=INK, font=("Segoe UI", 11, "bold")).pack(side="left")
        tk.Button(left_head, text="none", command=lambda: self._set_all(False), bg=PANEL, fg=MUTED, relief="flat", font=("Segoe UI", 9)).pack(side="right")
        tk.Button(left_head, text="all", command=lambda: self._set_all(True), bg=PANEL, fg=MUTED, relief="flat", font=("Segoe UI", 9)).pack(side="right")

        self.list_canvas = tk.Canvas(left, bg=PANEL, highlightthickness=0, bd=0)
        list_scroll = ttk.Scrollbar(left, orient="vertical", command=self.list_canvas.yview)
        self.list_inner = tk.Frame(self.list_canvas, bg=PANEL)
        self.list_inner.bind("<Configure>", lambda _event: self.list_canvas.configure(scrollregion=self.list_canvas.bbox("all")))
        self.list_window = self.list_canvas.create_window((0, 0), window=self.list_inner, anchor="nw")
        self.list_canvas.bind("<Configure>", lambda event: self.list_canvas.itemconfigure(self.list_window, width=event.width))
        self.list_canvas.configure(yscrollcommand=list_scroll.set)
        self.list_canvas.pack(side="left", fill="both", expand=True)
        list_scroll.pack(side="right", fill="y")
        self.list_canvas.bind("<Enter>", lambda _e: self.list_canvas.bind_all("<MouseWheel>", self._wheel))
        self.list_canvas.bind("<Leave>", lambda _e: self.list_canvas.unbind_all("<MouseWheel>"))

        right_head = tk.Frame(right, bg=PANEL)
        right_head.pack(fill="x", padx=10, pady=(10, 4))
        self.track_title = tk.Label(right_head, text="Tracks", bg=PANEL, fg=INK, font=("Segoe UI", 11, "bold"), anchor="w")
        self.track_title.pack(fill="x")

        columns = ("n", "cues", "loops", "bpm", "file", "mark")
        self.tree = ttk.Treeview(right, columns=columns, show="headings", selectmode="browse")
        headings = [("n", "#", 36), ("cues", "cues", 58), ("loops", "loops", 58), ("bpm", "bpm", 64), ("file", "file", 280), ("mark", "result", 170)]
        for key, title, width in headings:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w", stretch=key in {"file", "mark"}, minwidth=36 if key != "file" else 120)
        tree_scroll = ttk.Scrollbar(right, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=(0, 8))
        tree_scroll.pack(side="right", fill="y", pady=(0, 8), padx=(0, 4))
        self.tree.tag_configure("have", foreground=HAVE)
        self.tree.tag_configure("miss", foreground=MISS)
        self.tree.tag_configure("write", foreground=INK)

        footer = tk.Frame(body, bg=BG)
        footer.pack(side="bottom", fill="x", padx=18, pady=(0, 14))
        self.status = tk.Label(footer, text="Looking for rekordbox drives.", bg=BG, fg=MUTED, font=("Segoe UI", 10), anchor="w")
        self.status.pack(fill="x", pady=(0, 6))
        actions = tk.Frame(footer, bg=BG)
        actions.pack(fill="x")
        self.replace_tags = tk.BooleanVar(value=False)
        tk.Checkbutton(
            actions,
            text="Replace cue points and beatgrids Serato already wrote",
            variable=self.replace_tags,
            command=self._update_status,
            bg=BG,
            fg=MUTED,
            selectcolor=BG,
            activebackground=BG,
            activeforeground=INK,
            font=("Segoe UI", 9),
        ).pack(side="left")
        self.transfer = tk.Button(
            actions,
            text="Transfer",
            command=self._transfer,
            bg=ACID,
            fg=BG,
            activebackground="#e9ff7a",
            activeforeground=BG,
            disabledforeground="#6d6d62",
            relief="flat",
            padx=18,
            pady=8,
            font=("Segoe UI", 11, "bold"),
            state="disabled",
        )
        self.transfer.pack(side="right")

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "Treeview",
            background=PANEL,
            fieldbackground=PANEL,
            foreground=INK,
            borderwidth=0,
            rowheight=24,
            font=("Segoe UI", 10),
            bordercolor=PANEL,
            lightcolor=PANEL,
            darkcolor=PANEL,
        )
        style.configure("Treeview.Heading", background="#1c1c1c", foreground=MUTED, relief="flat", font=("Segoe UI", 9))
        style.map("Treeview", background=[("selected", "#2c2c22")], foreground=[("selected", INK)])
        style.configure("Vertical.TScrollbar", background="#2a2a2a", troughcolor=BG, arrowcolor=INK, borderwidth=0)

    def _icon(self) -> None:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Beasty.RbToSerato")
        except Exception:
            pass
        png = asset("beasty.png")
        ico = asset("beasty.ico")
        if png.is_file():
            try:
                image = tk.PhotoImage(file=str(png))
                self.iconphoto(True, image)
                self._icon_image = image
            except tk.TclError:
                pass
        if ico.is_file():
            try:
                self.iconbitmap(default=str(ico))
            except tk.TclError:
                pass

    def _wheel(self, event) -> None:
        if sys.platform == "darwin":
            step = -1 if event.delta > 0 else 1
        else:
            step = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
        self.list_canvas.yview_scroll(step, "units")

    def _close(self) -> None:
        if self.writing and not messagebox.askyesno("Close", "A transfer is still running. Close the window?"):
            return
        self.destroy()

    def _show_sample(self) -> None:
        from rb_to_serato import Tempo

        def tracks(count: int, marked: int = 0) -> list[TrackView]:
            rows = []
            for index in range(count):
                rows.append(
                    TrackView(
                        f"MUSIC/DEMO/{index + 1:02d} Track Name.mp3",
                        True,
                        [],
                        [],
                        [Tempo(position=0.03, bpm=174.0)],
                        "",
                        index < marked,
                        True,
                    )
                )
            return rows

        self.drive = Path("D:/")
        self.playlists = [
            PlaylistView(["DNB DARK"], tracks(12), "DNB DARK.crate", False, None, None),
            PlaylistView(["LIQUID FUNK LIGHT"], tracks(8, 3), "LIQUID FUNK LIGHT.crate", True, False, True),
            PlaylistView(["JUNGLE ATMOSFERIC"], tracks(6, 6), "JUNGLE ATMOSFERIC.crate", True, True, True),
        ]
        self._render_playlists()
        self._update_status()
        self.status.configure(text=self.status.cget("text") + "  Sample only, nothing is written.")
        self.after(300, self._grab)

    def refresh_drives(self, prefer: Path | None = None) -> None:
        if self.writing:
            return
        self.drives = library_drives()
        for child in self.drive_box.winfo_children():
            child.destroy()
        self.drive_buttons.clear()
        if not self.drives:
            tk.Label(
                self.drive_box,
                text="No rekordbox library on a drive. Plug in the USB stick and press Refresh.",
                bg=BG,
                fg=MUTED,
                font=("Segoe UI", 10),
            ).pack(side="left")
            self.status.configure(text="No rekordbox library found.")
            return
        for drive in self.drives:
            text = drive_title(drive)
            button = tk.Button(
                self.drive_box,
                text=text,
                command=lambda chosen=drive: self.choose_drive(chosen),
                relief="flat",
                padx=12,
                pady=6,
                font=("Segoe UI", 10),
            )
            button.pack(side="left", padx=(0, 6))
            self.drive_buttons[str(drive)] = button
        choice = prefer if prefer in self.drives else None
        if choice is None and self.drive in self.drives:
            choice = self.drive
        if choice is None:
            removable = [drive for drive in self.drives if is_removable(drive)]
            choice = removable[0] if removable else self.drives[0]
        self.choose_drive(choice)

    def _paint_drives(self) -> None:
        current = str(self.drive) if self.drive else ""
        for key, button in self.drive_buttons.items():
            on = key == current
            button.configure(bg=ACID if on else "#1c1c1c", fg=BG if on else INK, activebackground=ACID if on else "#2a2a2a", activeforeground=BG if on else INK)

    def choose_drive(self, drive: Path) -> None:
        if self.writing:
            return
        self.drive = drive
        self._paint_drives()
        self.generation += 1
        generation = self.generation
        self.playlists = []
        self.selected = None
        self._clear_playlists()
        self._clear_tracks()
        tk.Label(
            self.list_inner,
            text="Reading cue points and the beatgrid…",
            bg=PANEL,
            fg=MUTED,
            font=("Segoe UI", 10),
        ).pack(anchor="w", padx=12, pady=12)
        self.transfer.configure(state="disabled")
        self.status.configure(text="Opening playlists…")
        threading.Thread(target=self._scan, args=(drive, generation), daemon=True).start()

    def _scan(self, drive: Path, generation: int) -> None:
        def progress(done: int, total: int, _text: str) -> None:
            self.queue.put(("progress", generation, done, total))

        try:
            playlists = inspect_drive(drive, progress=progress)
            self.queue.put(("ready", generation, playlists))
        except Exception:
            self.queue.put(("error", generation, traceback.format_exc()))

    def _drain(self) -> None:
        try:
            while True:
                message = self.queue.get_nowait()
                self._on_message(message)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(100, self._drain)

    def _on_message(self, message) -> None:
        kind = message[0]
        generation = message[1]
        if generation != self.generation and kind != "wrote":
            return
        if kind == "progress":
            _kind, _gen, done, total = message
            if self.writing:
                self.status.configure(text=f"Writing, {done} of {total}")
            else:
                self.status.configure(text=f"Reading cue points and the beatgrid, {done} of {total}")
        elif kind == "ready":
            self.playlists = message[2]
            self._render_playlists()
            self._update_status()
            if self.preview:
                self.after(400, self._grab)
        elif kind == "wrote":
            self.writing = False
            result: CommitResult = message[2]
            self._render_playlists()
            self._update_status()
            self._report(result)
        elif kind == "error":
            self.writing = False
            remember(message[2])
            self.status.configure(text="Something went wrong. Details are in the log.")
            messagebox.showerror("Rekordbox to Serato", message[2][-1200:])

    def _clear_playlists(self) -> None:
        for child in self.list_inner.winfo_children():
            child.destroy()
        self.rows.clear()
        self.selected_widgets = None

    def _clear_tracks(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self.track_title.configure(text="Tracks")

    def _render_playlists(self) -> None:
        previous = self.selected.label if self.selected is not None else ""
        self._clear_playlists()
        if not self.playlists:
            tk.Label(self.list_inner, text="No playlists with tracks.", bg=PANEL, fg=MUTED, font=("Segoe UI", 10)).pack(anchor="w", padx=12, pady=12)
            self._clear_tracks()
            return
        first = None
        restore = None
        for playlist in self.playlists:
            row = self._make_row(playlist)
            self.rows.append(row)
            if first is None:
                first = row
            if playlist.label == previous:
                restore = row
        self._select(restore or first)

    def _make_row(self, playlist: PlaylistView) -> dict:
        include = tk.BooleanVar(value=True)
        overwrite = tk.BooleanVar(value=False)
        frame = tk.Frame(self.list_inner, bg=PANEL, cursor="hand2")
        frame.pack(fill="x", padx=6, pady=2)
        bar = tk.Frame(frame, bg=PANEL, width=4)
        bar.pack(side="left", fill="y")
        bar.pack_propagate(False)
        body = tk.Frame(frame, bg=PANEL)
        body.pack(side="left", fill="x", expand=True, padx=4, pady=6)
        top = tk.Frame(body, bg=PANEL)
        top.pack(fill="x")
        check = tk.Checkbutton(
            top,
            variable=include,
            command=self._update_status,
            bg=PANEL,
            fg=INK,
            selectcolor=BG,
            activebackground=PANEL,
            activeforeground=INK,
        )
        check.pack(side="left")
        name = tk.Label(top, text=playlist.label, bg=PANEL, fg=INK, font=("Segoe UI", 11), anchor="w")
        name.pack(side="left", fill="x", expand=True)
        meta_row = tk.Frame(body, bg=PANEL)
        meta_row.pack(fill="x", padx=(28, 8))
        meta = tk.Label(meta_row, text=playlist_meta(playlist), bg=PANEL, fg=MUTED, font=("Segoe UI", 9), anchor="w", justify="left", wraplength=360)
        meta.pack(fill="x")
        order = None
        different = playlist.crate_exists and not playlist.same_order
        if different:
            order = tk.Checkbutton(
                body,
                text="replace the order in this crate",
                variable=overwrite,
                command=self._update_status,
                bg=PANEL,
                fg=INK,
                selectcolor=BG,
                activebackground=PANEL,
                activeforeground=INK,
                font=("Segoe UI", 9),
            )
            order.pack(anchor="w", padx=(24, 0))
        widgets = {"frame": frame, "bar": bar, "body": body, "top": top, "name": name, "meta_row": meta_row, "meta": meta, "check": check, "order": order, "include": include, "overwrite": overwrite, "playlist": playlist}
        for widget in (frame, body, top, name, meta_row, meta):
            widget.bind("<Button-1>", lambda _event, item=widgets: self._select(item))
        return widgets

    def _paint_row(self, row: dict, selected: bool) -> None:
        bg = "#1c1c16" if selected else PANEL
        accent = ACID if selected else PANEL
        row["bar"].configure(bg=accent)
        for key in ("frame", "body", "top", "meta_row", "name", "meta", "check"):
            widget = row[key]
            if widget is not None:
                widget.configure(bg=bg)
        if row["order"] is not None:
            row["order"].configure(bg=bg)
        row["name"].configure(fg=INK)
        row["meta"].configure(fg=MUTED)

    def _select(self, row: dict | None) -> None:
        if row is None:
            return
        if self.selected_widgets is not None:
            self._paint_row(self.selected_widgets, False)
        self.selected_widgets = row
        self.selected = row["playlist"]
        self._paint_row(row, True)
        self._fill_tracks(row["playlist"])

    def _fill_tracks(self, playlist: PlaylistView) -> None:
        self._clear_tracks()
        self.track_title.configure(text=playlist.label)
        for index, track in enumerate(playlist.tracks, start=1):
            mark = track_mark(track)
            if not track.exists:
                tag = "miss"
            elif track.has_serato or not track.taggable:
                tag = "have"
            else:
                tag = "write"
            name = track.relative.replace("\\", "/").rsplit("/", 1)[-1]
            self.tree.insert("", "end", values=(index, len(track.cues), len(track.loops), track.bpm_text, name, mark), tags=(tag,))

    def _set_all(self, value: bool) -> None:
        for row in self.rows:
            row["include"].set(value)
        self._update_status()

    def _chosen(self) -> list[dict]:
        return [row for row in self.rows if row["include"].get()]

    def _update_status(self) -> None:
        chosen = self._chosen()
        if self.drive is None or not self.playlists:
            self.transfer.configure(state="disabled")
            return
        files_write: set[str] = set()
        files_skip: set[str] = set()
        new_crates = 0
        for row in chosen:
            playlist = row["playlist"]
            if not playlist.crate_exists or row["overwrite"].get():
                new_crates += 1
            for track in playlist.tracks:
                if not track.exists or not track.taggable:
                    continue
                key = track.relative.lower()
                if track.has_serato and not self.replace_tags.get():
                    files_skip.add(key)
                elif track.grid or track.cues or track.loops:
                    files_write.add(key)
        files_write -= files_skip
        self.status.configure(
            text=f"Selected {len(chosen)}. Crates to write: {new_crates}. Files to tag: {len(files_write)}. Already in Serato, left alone: {len(files_skip)}."
        )
        self.transfer.configure(state="normal" if chosen and not self.writing else "disabled")

    def _transfer(self) -> None:
        if self.drive is None or self.writing:
            return
        chosen = self._chosen()
        if not chosen:
            return
        lines = [f"Drive {self.drive}", ""]
        fresh = [row["playlist"].label for row in chosen if not row["playlist"].crate_exists]
        replaced = [row["playlist"].label for row in chosen if row["playlist"].crate_exists and row["overwrite"].get()]
        kept = [row["playlist"].label for row in chosen if row["playlist"].crate_exists and not row["overwrite"].get()]
        if fresh:
            lines.append("New crates: " + ", ".join(fresh))
        if replaced:
            lines.append("Order will be replaced: " + ", ".join(replaced))
        if kept:
            lines.append("These crates stay as they are: " + ", ".join(kept))
        lines.append("")
        lines.append(self.status.cget("text"))
        if self.replace_tags.get():
            lines.append("Existing Serato cue points will be replaced.")
        lines.append("")
        lines.append("Transfer?")
        if not messagebox.askyesno("Transfer", "\n".join(lines)):
            return
        self.writing = True
        self.transfer.configure(state="disabled")
        self.status.configure(text="Writing…")
        playlists = [row["playlist"] for row in chosen]
        overwrite = {row["playlist"].filename for row in chosen if row["overwrite"].get()}
        replace = self.replace_tags.get()
        generation = self.generation
        threading.Thread(target=self._write, args=(self.drive, playlists, overwrite, replace, generation), daemon=True).start()

    def _write(self, drive: Path, playlists, overwrite: set[str], replace: bool, generation: int) -> None:
        def progress(done: int, total: int, _text: str) -> None:
            self.queue.put(("progress", generation, done, total))

        try:
            result = commit(drive, playlists, overwrite=overwrite, replace_tags=replace, progress=progress)
            self.queue.put(("wrote", generation, result))
        except Exception:
            self.queue.put(("error", generation, traceback.format_exc()))

    def _report(self, result: CommitResult) -> None:
        text = (
            f"Crates written: {result.crates}.\n"
            f"Tags written: {result.tagged}.\n"
            f"Already had Serato tags, skipped: {result.skipped_tags}.\n"
            f"Missing files: {result.missing}.\n"
            f"Format Serato won't tag: {result.unsupported}."
        )
        if result.errors:
            text += "\n\n" + "\n".join(result.errors[:8])
        messagebox.showinfo("Done", text)

    def _grab(self) -> None:
        self.update_idletasks()
        try:
            from PIL import ImageGrab

            x = self.winfo_rootx()
            y = self.winfo_rooty()
            image = ImageGrab.grab(bbox=(x, y, x + self.winfo_width(), y + self.winfo_height()))
            target = Path(os.environ.get("TEMP", ".")) / "rb-serato-window.png"
            image.save(target)
        except Exception:
            remember(traceback.format_exc())
        self.destroy()


def main() -> int:
    if "--self-check" in sys.argv:
        return self_check()
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    preview = "--preview" in sys.argv
    app = App(preview=preview)
    app.mainloop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        remember(traceback.format_exc())
        raise
