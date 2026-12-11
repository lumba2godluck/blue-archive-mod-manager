"""Blue Archive Mod Manager - GUI CustomTkinter (Python 3.10+)."""
from __future__ import annotations

import queue
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageTk

import system_utils as su
from ba_style import (BG, BORDER, CARD, CARD2, CYAN, DANGER, FIELD, GROUP, GROUP_H, LOG_BG, LOG_COLORS, LOG_TEXT, MUTED,
                      PREVIEW_BG, SB_ACTIVE, SB_HOVER, SB_MUTED, SB_TEXT, SIDEBAR, TEAL, TEAL_H, TEXT, YELLOW, BAButton,
                      apply_theme, page_title, tag)
from character_names import CREDIT, CharacterNames
from config_manager import ConfigManager, app_dir
from mod_converter import ModConverter
from mod_engine import EngineError, ModEngine, describe
from mod_organizer import organize_all
from mod_previewer import ModPreviewer
from platform_check import PlatformChecker
from mod_updater import ModUpdater

apply_theme()  # Blue Archive look (see ba_style.py)


class PreviewWindow(ctk.CTkToplevel):
    """Shows the assembled character: mouse wheel = zoom, drag = move. Optionally with the whole scene."""

    def __init__(self, app: "App", title: str, folder: Path, image: Image.Image):
        super().__init__(app)
        self.app, self.folder, self.image = app, Path(folder), image
        self.title(f"Preview - {title}")
        self.geometry("980x780")
        self.minsize(520, 420)
        self.configure(fg_color=BG)
        self.zoom, self.offset, self.photo, self._drag, self._busy = 1.0, [0.0, 0.0], None, None, False

        bar = ctk.CTkFrame(self, fg_color=CARD, corner_radius=0)
        bar.pack(fill="x")
        self.v_bg = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(bar, text="Show background", variable=self.v_bg, command=self._rerender, fg_color=TEAL,
                        hover_color=TEAL_H).pack(side="left", padx=14, pady=10)
        BAButton(bar, "Fit", self.fit, kind="pale", height=30, width=64, font_size=12).pack(side="left", padx=4)
        BAButton(bar, "Save PNG", self._save, kind="pale", height=30, font_size=12).pack(side="left", padx=4)
        if app.cfg.skeleton_viewer_jar.strip():
            BAButton(bar, "Skeleton Viewer (animation)", lambda: app.bg(app.previewer.open_viewer, self.folder), kind="pale",
                     height=30, font_size=12).pack(side="left", padx=4)
        self.status = ctk.CTkLabel(bar, text="Mouse wheel: zoom   Drag: move", text_color=MUTED)
        self.status.pack(side="right", padx=14)
        self.canvas = tk.Canvas(self, bg=PREVIEW_BG, highlightthickness=0, cursor="fleur")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Button-4>", lambda e: self._zoom_at(e, 1.15))
        self.canvas.bind("<Button-5>", lambda e: self._zoom_at(e, 1 / 1.15))
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<Configure>", lambda e: self._draw())
        self.after(60, self.fit)
        self.after(150, self.lift)

    def fit(self) -> None:
        cw, ch = max(self.canvas.winfo_width(), 50), max(self.canvas.winfo_height(), 50)
        self.zoom = min(cw / self.image.width, ch / self.image.height, 1.0)
        self.offset = [(cw - self.image.width * self.zoom) / 2, (ch - self.image.height * self.zoom) / 2]
        self._draw()

    def _draw(self) -> None:
        w, h = max(int(self.image.width * self.zoom), 1), max(int(self.image.height * self.zoom), 1)
        resample = Image.Resampling.LANCZOS if self.zoom < 1 else Image.Resampling.BILINEAR
        self.photo = ImageTk.PhotoImage(self.image.resize((w, h), resample))
        self.canvas.delete("all")
        self.canvas.create_image(self.offset[0], self.offset[1], image=self.photo, anchor="nw")

    def _zoom_at(self, event, factor: float) -> None:
        new = min(max(self.zoom * factor, 0.05), 4096 / max(self.image.width, self.image.height))
        factor = new / self.zoom
        self.offset = [event.x - (event.x - self.offset[0]) * factor, event.y - (event.y - self.offset[1]) * factor]
        self.zoom = new
        self._draw()

    def _wheel(self, event) -> None:
        self._zoom_at(event, 1.15 if event.delta > 0 else 1 / 1.15)

    def _press(self, event) -> None:
        self._drag = (event.x, event.y, self.offset[0], self.offset[1])

    def _move(self, event) -> None:
        if self._drag:
            self.offset = [self._drag[2] + event.x - self._drag[0], self._drag[3] + event.y - self._drag[1]]
            self.canvas.coords("all", self.offset[0], self.offset[1])

    def _rerender(self) -> None:
        if self._busy:
            return
        self._busy = True
        self.status.configure(text="Rendering...")

        def done(img):
            self._busy = False
            if not self.winfo_exists():
                return
            if img is not None:
                self.image = img
                self.fit()
            self.status.configure(text="Mouse wheel: zoom   Drag: move")

        self.app.bg(self.app.previewer.render, self.folder, self.v_bg.get(), done=done)

    def _save(self) -> None:
        p = filedialog.asksaveasfilename(parent=self, title="Save preview", defaultextension=".png",
                                         initialfile="preview.png", filetypes=[("PNG image", "*.png")])
        if p:
            self.image.save(p)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"{su.APP_NAME}  v{su.APP_VERSION}")
        self.geometry("1120x740")
        self.minsize(960, 640)
        self.configure(fg_color=BG)
        ico = su.resource_path("icon.ico")
        if ico.exists():  # CustomTkinter resets the icon at ~200 ms, so set it afterwards
            self.after(300, lambda: self._set_icon(ico))

        self.log_q: queue.Queue = queue.Queue()
        self.ui_q: queue.Queue = queue.Queue()
        self.cfgm = ConfigManager(log=self.log)
        self.cfgm.load()
        self.engine = ModEngine(self.cfgm, self.log)
        self.previewer = ModPreviewer(self.engine, self.log)
        self.names = CharacterNames(log=self.log)
        self.names.load()
        self.updater = ModUpdater(self.engine, self.log, self.names)  # results go to the character folders
        self.converter = ModConverter(self.engine, self.log, self.names)  # Android -> PC
        self.platform = PlatformChecker(log=self.log)  # Android / PC detection of mod bundles
        self.platform.load()
        self._scanning = False
        self.executor = ThreadPoolExecutor(max_workers=1)  # file operations run sequentially; the UI never freezes
        self.tray: su.TrayController | None = None
        self.groups: dict = {}
        self.collapsed: set[str] = set()
        self.count_labels: dict = {}
        self.consoles: list[ctk.CTkTextbox] = []
        self._search_job = None
        self._last_refresh = 0.0
        self._unmap_job = None

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar()
        self.content = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)
        self.pages: dict[str, ctk.CTkFrame] = {}
        self._build_mods_page()
        self._build_settings_page()
        self._build_update_page()
        self._build_console_page()
        self.show_page("mods")

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind("<Unmap>", self._on_unmap)
        self.bind("<FocusIn>", self._on_focus)
        self.after(100, self._pump)
        self.log(f"{su.APP_NAME} v{su.APP_VERSION} ready. Mode: PERMANENT (Direct Apply & Manual Restore).", "info")
        self.refresh_mods()

    def _set_icon(self, ico: Path) -> None:
        try:
            self.iconbitmap(str(ico))
        except tk.TclError:
            pass

    # ------------------------------------------------------------ infra
    def log(self, msg: str, level: str = "info") -> None:
        """Thread-safe."""
        self.log_q.put((time.strftime("%H:%M:%S"), level, msg))

    def _pump(self) -> None:
        try:
            while True:
                ts, level, msg = self.log_q.get_nowait()
                self._append_log(ts, level, msg)
        except queue.Empty:
            pass
        try:
            while True:
                self.ui_q.get_nowait()()
        except queue.Empty:
            pass
        except Exception:
            self._append_log(time.strftime("%H:%M:%S"), "error", "UI callback error: " + traceback.format_exc(limit=1))
        self.after(100, self._pump)

    def _append_log(self, ts: str, level: str, msg: str) -> None:
        line = f"[{ts}] {level.upper():<5} {msg}\n"
        for tb in self.consoles:
            tb.configure(state="normal")
            tb.insert("end", line, level)
            if int(tb.index("end-1c").split(".")[0]) > 1500:
                tb.delete("1.0", "300.0")
            tb.configure(state="disabled")
            tb.see("end")

    def bg(self, fn, *args, done=None) -> None:
        def task():
            try:
                res = fn(*args)
            except EngineError as exc:
                self.log(str(exc), "error")
                res = None
            except Exception as exc:  # noqa: BLE001
                self.log(f"{getattr(fn, '__name__', 'task')} failed: {exc}", "error")
                self.log(traceback.format_exc(limit=3).strip().splitlines()[-1], "error")
                res = None
            if done:
                self.ui_q.put(lambda: done(res))

        self.executor.submit(task)

    # ------------------------------------------------------------ sidebar
    def _build_sidebar(self) -> None:
        sb = ctk.CTkFrame(self, width=220, fg_color=SIDEBAR, corner_radius=0)
        sb.grid(row=0, column=0, sticky="nsw")
        sb.grid_propagate(False)
        sb.grid_rowconfigure(6, weight=1)
        page_title(sb, "✦ BLUE ARCHIVE", color="#FFFFFF", size=20).grid(row=0, column=0, padx=20, pady=(26, 0), sticky="w")
        ctk.CTkLabel(sb, text="MOD MANAGER", font=ctk.CTkFont(size=12, weight="bold"), text_color=YELLOW
                     ).grid(row=1, column=0, padx=22, pady=(6, 22), sticky="w")
        self.nav: dict[str, ctk.CTkButton] = {}
        for i, (key, label) in enumerate([("mods", "▦   Mods"), ("update", "⟳   Update Old Mods"), ("settings", "⚙   Settings"), ("console", "▤   Console Log")]):
            b = ctk.CTkButton(sb, text=label, anchor="w", height=40, corner_radius=8, fg_color="transparent",
                              hover_color=SB_HOVER, text_color=SB_TEXT, font=ctk.CTkFont(size=14),
                              command=lambda k=key: self.show_page(k))
            b.grid(row=2 + i, column=0, padx=14, pady=3, sticky="ew")
            self.nav[key] = b
        sb.grid_columnconfigure(0, weight=1)
        bottom = ctk.CTkFrame(sb, fg_color="transparent")
        bottom.grid(row=7, column=0, padx=14, pady=18, sticky="ew")
        bottom.grid_columnconfigure(0, weight=1)
        BAButton(bottom, "Apply Changes", self.apply_changes, kind="yellow", height=44, width=186, font_size=14
                 ).grid(row=0, column=0, pady=(0, 10))
        BAButton(bottom, "▶  Launch Game", self.launch_game, kind="cyan", height=44, width=186, font_size=14
                 ).grid(row=1, column=0)
        ctk.CTkLabel(bottom, text=f"v{su.APP_VERSION}", text_color=SB_MUTED, font=ctk.CTkFont(size=11)
                     ).grid(row=2, column=0, pady=(10, 0))

    def show_page(self, key: str) -> None:
        self.pages[key].tkraise()
        for k, b in self.nav.items():
            b.configure(fg_color=SB_ACTIVE if k == key else "transparent", text_color=YELLOW if k == key else SB_TEXT)

    # ------------------------------------------------------------ console widgets
    def _make_console(self, parent, height=None) -> ctk.CTkTextbox:
        kw = {"height": height} if height else {}
        tb = ctk.CTkTextbox(parent, fg_color=LOG_BG, text_color=LOG_TEXT, border_width=1, border_color=BORDER, corner_radius=10,
                            font=ctk.CTkFont(family="Consolas", size=12), wrap="word", **kw)
        for lvl, col in LOG_COLORS.items():
            tb.tag_config(lvl, foreground=col)
        tb.configure(state="disabled")
        self.consoles.append(tb)
        return tb

    # ------------------------------------------------------------ Mods page
    def _build_mods_page(self) -> None:
        page = ctk.CTkFrame(self.content, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        self.pages["mods"] = page
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(2, weight=3)
        page.grid_rowconfigure(4, weight=1)

        head = ctk.CTkFrame(page, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=24, pady=(22, 8))
        head.grid_columnconfigure(0, weight=1)
        page_title(head, "Mods").grid(row=0, column=0, sticky="w")
        self.stat_label = ctk.CTkLabel(head, text="", text_color=MUTED)
        self.stat_label.grid(row=0, column=1, sticky="e")

        bar = ctk.CTkFrame(page, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        bar.grid(row=1, column=0, sticky="ew", padx=24, pady=(0, 10))
        bar.grid_columnconfigure(0, weight=1)
        self.search_var = ctk.StringVar()
        self.search_var.trace_add("write", self._on_search)
        # no textvariable here: CTkEntry only shows its placeholder text without one
        entry = ctk.CTkEntry(bar, placeholder_text="Search mods, folders or character names...", height=36,
                             fg_color=FIELD, border_color=BORDER)
        entry.grid(row=0, column=0, padx=12, pady=(12, 6), sticky="ew")
        entry.bind("<KeyRelease>", lambda e: self.search_var.set(entry.get()))
        btns = ctk.CTkFrame(bar, fg_color="transparent")
        btns.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 12))
        for txt, cmd, kind, side in [
            ("Open Mods Folder", self.open_mods_folder, "pale", "left"),
            ("Refresh", self.refresh_mods, "pale", "left"),
            ("Organize", self.organize_mods, "pale", "left"),
            ("Enable All", self.enable_all, "cyan", "left"),
            ("Disable All", self.disable_all, "pale", "left"),
            ("Restore Original", self.restore_original, "danger", "right"),
        ]:
            BAButton(btns, txt, cmd, kind=kind, height=34, font_size=12).pack(side=side, padx=(0, 4) if side == "left" else 0)

        self.list_frame = ctk.CTkScrollableFrame(page, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        self.list_frame.grid(row=2, column=0, sticky="nsew", padx=24, pady=(0, 10))
        self.list_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(page, text="CONSOLE LOG", font=ctk.CTkFont(size=11, weight="bold"), text_color=MUTED
                     ).grid(row=3, column=0, sticky="w", padx=26)
        self._make_console(page, height=150).grid(row=4, column=0, sticky="nsew", padx=24, pady=(2, 20))

    def _on_search(self, *_):
        if self._search_job:
            self.after_cancel(self._search_job)
        self._search_job = self.after(250, lambda: self.render_mods(self.groups))

    def _on_focus(self, event) -> None:
        """Auto-refresh the mod list when the window regains focus (e.g. after copying mods in Explorer)."""
        if event.widget is self and time.time() - self._last_refresh > 5:
            self.refresh_mods()

    def refresh_mods(self) -> None:
        self._last_refresh = time.time()
        self.bg(self.engine.scan_mods, done=self._on_scanned)

    def _on_scanned(self, groups) -> None:
        if groups is not None:
            self.render_mods(groups)
            self._start_platform_scan()

    def render_mods(self, groups) -> None:
        self.groups = groups or {}
        for w in self.list_frame.winfo_children():
            w.destroy()
        self.count_labels.clear()
        q = self.search_var.get().strip().lower()
        shown = 0
        for group, items in self.groups.items():
            vis = [m for m in items if not q or q in m.name.lower() or q in group.lower()
                   or q in self.names.decorate(m.label).lower()]
            if not vis:
                continue
            shown += len(vis)
            self._group_block(group, items, vis, expanded=bool(q) or group not in self.collapsed)
        if shown == 0:
            msg = "No mods match your search." if q else (f"No '{self.engine.ext}' mods found in:\n{self.cfg.mods_dir}\n\n"
                                                         "Place your mod files/folders there, then reopen this page.")
            ctk.CTkLabel(self.list_frame, text=msg, text_color=MUTED, justify="center").grid(row=0, column=0, pady=50)
        self._update_counts()

    @property
    def cfg(self):
        return self.cfgm.cfg

    def _group_block(self, group, all_items, vis, expanded: bool) -> None:
        block = ctk.CTkFrame(self.list_frame, fg_color="transparent")
        block.grid(sticky="ew", padx=6, pady=(6, 2))
        block.grid_columnconfigure(1, weight=1)
        head = ctk.CTkFrame(block, fg_color=GROUP, corner_radius=8)
        head.grid(row=0, column=0, columnspan=3, sticky="ew")
        head.grid_columnconfigure(1, weight=1)
        arrow = "▾" if expanded else "▸"
        ctk.CTkButton(head, text=f"{arrow}  📁 {group}", anchor="w", fg_color="transparent", hover_color=GROUP_H,
                      text_color="#FFFFFF", font=ctk.CTkFont(size=13, weight="bold"), height=34,
                      command=lambda g=group: self._toggle_collapse(g)).grid(row=0, column=0, padx=4, pady=3)
        cnt = ctk.CTkLabel(head, text="", text_color="#B7C7E2", font=ctk.CTkFont(size=11))
        cnt.grid(row=0, column=1, sticky="w", padx=6)
        self.count_labels[group] = (cnt, all_items)
        rels = [m.rel for m in vis]
        BAButton(head, "Enable All", lambda r=rels: self._enable_many(r), kind="cyan", height=26, font_size=11).grid(row=0, column=2, padx=(0, 6))
        BAButton(head, "Disable All", lambda r=rels: self.bg(self.engine.disable_many, r, done=lambda _: self.refresh_mods()),
                 kind="pale", height=26, font_size=11).grid(row=0, column=3, padx=(0, 8))
        mobile = [m.rel for m in all_items if self.platform.is_mobile(self.engine.mods_dir / m.rel)]
        if mobile:
            BAButton(head, f"Convert Android ({len(mobile)})", lambda r=mobile: self.convert_mods(r), kind="yellow", height=26,
                     font_size=11).grid(row=0, column=4, padx=(0, 8))
        if not expanded:
            return
        for i, m in enumerate(vis, start=1):
            var = ctk.BooleanVar(value=m.enabled)
            sw = ctk.CTkSwitch(block, text=self.names.decorate(m.label) or m.name, variable=var, progress_color=TEAL, text_color=TEXT,
                               command=lambda it=m, v=var: self._on_toggle(it, v))
            sw.grid(row=i, column=0, sticky="w", padx=(22, 8), pady=4)
            mobile_mod = self.platform.is_mobile(self.engine.mods_dir / m.rel)
            limit, keep = (28, 12) if mobile_mod else (64, 30)  # Android rows also hold a tag
            short = m.name if len(m.name) <= limit else m.name[:keep] + "…" + m.name[-keep:]
            info = ctk.CTkFrame(block, fg_color="transparent")
            info.grid(row=i, column=1, sticky="w", padx=8)
            ctk.CTkLabel(info, text=short, text_color=MUTED, font=ctk.CTkFont(size=10)).pack(side="left")
            if mobile_mod:
                tag(info, "Android - convert for Steam", DANGER).pack(side="left", padx=(8, 0))
            acts = ctk.CTkFrame(block, fg_color="transparent")
            acts.grid(row=i, column=2, sticky="e", padx=8)
            if mobile_mod:
                BAButton(acts, "Convert", lambda r=m.rel: self.convert_mods([r]), kind="yellow", height=26, width=74,
                         font_size=11).pack(side="left", padx=(0, 6))
            BAButton(acts, "Preview", lambda r=m.rel: self.preview_mod(r), kind="pale", height=26, width=74 if mobile_mod else None,
                     font_size=11).pack(side="left")

    # ------------------------------------------------------------ Android / PC check
    def _start_platform_scan(self) -> None:
        """Check new or changed mod files in the background (slow the first time, cached afterwards)."""
        if self._scanning:
            return
        paths = [self.engine.mods_dir / m.rel for items in self.groups.values() for m in items]
        todo = self.platform.pending(paths)
        if not todo:
            return
        self._scanning = True
        self.log(f"Checking {len(todo)} mod file(s): PC or Android format...", "info")

        def work() -> None:
            try:
                found = self.platform.scan(todo)
            except Exception as exc:  # noqa: BLE001
                found = []
                self.ui_q.put(lambda: self.log(f"Platform check failed: {exc}", "warn"))

            def finish() -> None:
                self._scanning = False
                if found:
                    self.log(f"{len(found)} Android mod file(s) found. The Steam version cannot use them until they are "
                             f"converted to PC format.", "warn")
                self.render_mods(self.groups)

            self.ui_q.put(finish)

        threading.Thread(target=work, daemon=True).start()

    def _confirm_mobile(self, rels, action: str) -> bool:
        """Warn before enabling / applying mods built for Android. True = go on."""
        bad = [r for r in rels if self.platform.is_mobile(self.engine.mods_dir / r)]
        if not bad:
            return True
        lines = []
        for r in bad[:6]:
            nm = Path(r).name
            lines.append(f"• {self.names.decorate(describe(nm)) or nm}  ({self.platform.reason(self.engine.mods_dir / r)})")
        if len(bad) > 6:
            lines.append(f"• ... and {len(bad) - 6} more")
        return messagebox.askyesno(
            "Android mod detected",
            f"{len(bad)} mod file(s) were built for Android, not for the Steam (PC) version:\n\n" + "\n".join(lines) +
            "\n\nThey have to be converted to PC format first. Otherwise the game can show an error "
            "(for example \"Not Exist CharacterId\") or fail to load the character.\n\n" + f"{action} anyway?",
            icon="warning", default="no", parent=self)

    def convert_mods(self, rels) -> None:
        """Android -> PC: the PC files go into the character folder and the Android originals are deleted."""
        rels = [r for r in rels if self.platform.is_mobile(self.engine.mods_dir / r)]
        if not rels:
            return
        if not messagebox.askyesno(
                "Convert to PC", f"Convert {len(rels)} Android mod file(s) to PC format?\n\n"
                "The PC files are saved in a folder named after the character. Each Android file is deleted after its "
                "PC version has been created (a file that fails to convert is kept).", parent=self):
            return
        self.log(f"Converting {len(rels)} Android mod file(s) to PC format (can take a few seconds each)...", "info")
        self.bg(self.converter.convert_files, rels, done=self._after_convert)

    def _after_convert(self, results) -> None:
        self.refresh_mods()
        if not results:
            return
        outs = [o for v in results.values() for o in v]
        folders = sorted({Path(o).parent.name for o in outs})
        if not messagebox.askyesno(
                "Conversion finished", f"{len(outs)} PC file(s) are ready in: {', '.join(folders)}.\n\n"
                "The Android originals were deleted. Enable the converted mods now?", parent=self):
            self.log("Converted files were not enabled. Toggle them ON in the list when you are ready.", "info")
            return
        self._enable_many(outs)

    def organize_mods(self) -> None:
        """Move loose mod files into one folder per character (home + spr together)."""
        if not messagebox.askyesno(
                "Organize mods", "Move every mod file into a folder named after its character (for example "
                "\"Hasumi (Track)\")?\n\nThe home and spr files of a character end up in the same folder. "
                "Mods that are switched on stay on.", parent=self):
            return
        self.log("Organizing the mods folder...", "info")
        self.bg(organize_all, self.engine, self.names, self.log, done=self._after_organize)

    def _after_organize(self, moved) -> None:
        if moved:
            root = self.engine.mods_dir
            for old, new in moved.items():  # keep the Android / PC check results: no re-scan after the move
                entry = self.platform.cache.pop(str(root / old), None)
                if entry:
                    self.platform.cache[str(root / new)] = entry
            self.platform.save()
        self.refresh_mods()

    def preview_mod(self, rel: str) -> None:
        self.log(f"Preparing preview: {rel}", "info")
        self.bg(self.previewer.build, rel, done=self._show_preview)

    def _show_preview(self, res) -> None:
        if res:
            folder, name, image = res
            PreviewWindow(self, self.names.decorate(describe(name)) or name, folder, image)

    def _toggle_collapse(self, group: str) -> None:
        self.collapsed.symmetric_difference_update({group})
        self.render_mods(self.groups)

    def _on_toggle(self, item, var) -> None:
        want = var.get()
        if want and not self._confirm_mobile([item.rel], "Enable"):
            var.set(False)
            return
        fn = self.engine.enable_mod if want else self.engine.disable_mod

        def done(ok):
            if not ok:
                var.set(not want)
            else:
                item.enabled = want
            self._update_counts()

        self.bg(fn, item.rel, done=done)

    def _update_counts(self) -> None:
        total = on = 0
        for group, items in self.groups.items():
            total += len(items)
            on += sum(1 for m in items if m.enabled)
        for group, (lbl, items) in self.count_labels.items():
            try:
                lbl.configure(text=f"{sum(1 for m in items if m.enabled)}/{len(items)} active")
            except tk.TclError:
                pass
        self.stat_label.configure(text=f"{on} active · {total} mods total · {len(self.groups)} groups")

    # ------------------------------------------------------------ toolbar actions
    def open_mods_folder(self) -> None:
        try:
            su.open_folder(self.cfg.mods_dir)
            self.log(f"Opening mods folder: {self.cfg.mods_dir}", "info")
        except Exception as exc:  # noqa: BLE001
            self.log(f"Failed to open folder: {exc}", "error")

    def _enable_many(self, rels) -> None:
        if self._confirm_mobile(rels, "Enable them"):
            self.bg(self.engine.enable_many, rels, done=lambda _: self.refresh_mods())

    def enable_all(self) -> None:
        if not self._confirm_mobile([m.rel for items in self.groups.values() for m in items], "Enable all"):
            return
        self.log("Running Enable All...", "info")
        self.bg(self.engine.enable_all, done=lambda _: self.refresh_mods())

    def disable_all(self) -> None:
        self.log("Running Disable All...", "info")
        self.bg(self.engine.disable_all, done=lambda _: self.refresh_mods())

    def restore_original(self) -> None:
        if not messagebox.askyesno("Restore Original",
                                   "Restore ALL original files from the backup folder to the game folder\n"
                                   "and disable all mods?", parent=self):
            return
        self.log("Running Restore Original...", "info")
        self.bg(self.engine.restore_all_original, done=lambda _: self.refresh_mods())

    def apply_changes(self) -> None:
        if not self._confirm_mobile([m.rel for items in self.groups.values() for m in items if m.enabled], "Apply"):
            return
        self.log("Apply Changes: syncing game files with the list of enabled mods...", "info")
        self.bg(self.engine.apply_enabled_mods, done=lambda _: self.refresh_mods())

    def launch_game(self) -> None:
        self.bg(self.engine.launch_game)

    # ------------------------------------------------------------ Settings page
    def _build_settings_page(self) -> None:
        page = ctk.CTkFrame(self.content, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        self.pages["settings"] = page
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)
        page_title(page, "Settings").grid(row=0, column=0, sticky="w", padx=24, pady=(22, 8))
        sc = ctk.CTkScrollableFrame(page, fg_color="transparent")
        sc.grid(row=1, column=0, sticky="nsew", padx=14)
        sc.grid_columnconfigure(0, weight=1)

        def card(title):
            f = ctk.CTkFrame(sc, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
            f.grid(sticky="ew", padx=10, pady=8)
            f.grid_columnconfigure(1, weight=1)
            tag(f, title).grid(row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(12, 6))
            return f

        c = self.cfg
        self.v_exe, self.v_mods, self.v_back = ctk.StringVar(value=c.game_exe), ctk.StringVar(value=c.mods_dir), ctk.StringVar(value=c.backups_dir)
        self.v_ext = ctk.StringVar(value=c.mod_ext)
        self.v_steam = ctk.StringVar(value=c.steam_app_id)
        self.v_jar = ctk.StringVar(value=c.skeleton_viewer_jar)
        self.v_tray, self.v_beta = ctk.BooleanVar(value=c.minimize_to_tray), ctk.BooleanVar(value=c.include_beta)
        self.v_crc = ctk.BooleanVar(value=c.crc_fix)

        paths = card("Paths")
        for r, (lbl, var, kind) in enumerate([("Game Executable", self.v_exe, "file"), ("Mods Directory", self.v_mods, "dir"),
                                              ("Backups Directory", self.v_back, "dir")], start=1):
            ctk.CTkLabel(paths, text=lbl, text_color=TEXT).grid(row=r, column=0, sticky="w", padx=(16, 10), pady=6)
            ctk.CTkEntry(paths, textvariable=var, fg_color=FIELD, border_color=BORDER).grid(row=r, column=1, sticky="ew", pady=6)
            ctk.CTkButton(paths, text="Browse", width=80, fg_color=CARD2, hover_color=BORDER,
                          command=lambda v=var, k=kind: self._browse(v, k)).grid(row=r, column=2, padx=12, pady=6)
        ctk.CTkLabel(paths, text="Mod Extension", text_color=TEXT).grid(row=4, column=0, sticky="w", padx=(16, 10), pady=6)
        ctk.CTkEntry(paths, textvariable=self.v_ext, width=140, fg_color=FIELD, border_color=BORDER
                     ).grid(row=4, column=1, sticky="w", pady=6)
        ctk.CTkLabel(paths, text="Steam App ID", text_color=TEXT).grid(row=5, column=0, sticky="w", padx=(16, 10), pady=(6, 14))
        ctk.CTkEntry(paths, textvariable=self.v_steam, width=140, fg_color=FIELD, border_color=BORDER,
                     placeholder_text="3557620").grid(row=5, column=1, sticky="w", pady=(6, 14))
        ctk.CTkLabel(paths, text="Launch Game starts the game through Steam. Leave empty to start the .exe directly.",
                     text_color=MUTED, font=ctk.CTkFont(size=11)).grid(row=6, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 12))

        pv = card("Mod Preview")
        ctk.CTkLabel(pv, text="Skeleton Viewer (.jar, optional)", text_color=TEXT).grid(row=1, column=0, sticky="w", padx=(16, 10), pady=6)
        ctk.CTkEntry(pv, textvariable=self.v_jar, fg_color=FIELD, border_color=BORDER).grid(row=1, column=1, sticky="ew", pady=6)
        ctk.CTkButton(pv, text="Browse", width=80, fg_color=CARD2, hover_color=BORDER,
                      command=lambda: self._browse(self.v_jar, "jar")).grid(row=1, column=2, padx=12, pady=6)
        ctk.CTkLabel(pv, text="Optional: only for the animation button in the preview window (needs Java 9+). Click Save after choosing the file.", text_color=MUTED,
                     font=ctk.CTkFont(size=11)).grid(row=2, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 12))

        cn = card("Character Names")
        self.names_label = ctk.CTkLabel(cn, text=self.names.status(), text_color=TEXT, anchor="w", justify="left")
        self.names_label.grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=6)
        ctk.CTkButton(cn, text="Update names", width=120, fg_color=CARD2, hover_color=BORDER, command=self.update_names
                      ).grid(row=1, column=2, padx=12, pady=6)
        ctk.CTkLabel(cn, text="Add a name", text_color=TEXT).grid(row=2, column=0, sticky="w", padx=(16, 10), pady=6)
        add_row = ctk.CTkFrame(cn, fg_color="transparent")
        add_row.grid(row=2, column=1, sticky="w", pady=6)
        self.e_code = ctk.CTkEntry(add_row, width=110, placeholder_text="ch0400", fg_color=FIELD, border_color=BORDER)
        self.e_code.pack(side="left")
        self.e_name = ctk.CTkEntry(add_row, width=260, placeholder_text="Name, e.g. Kokona (Swimsuit)", fg_color=FIELD,
                                   border_color=BORDER)
        self.e_name.pack(side="left", padx=(8, 0))
        ctk.CTkButton(cn, text="Add", width=120, fg_color=CARD2, hover_color=BORDER, command=self.add_name
                      ).grid(row=2, column=2, padx=12, pady=6)
        ctk.CTkLabel(cn, text="Shows \"Hasumi (Track)\" instead of CH0190 in the mod list, and the search finds mods by name.\n"
                              "For a new character that is not in the list yet, add its code and name here: your own names are "
                              "kept in character_names_custom.json and are never lost by Update names. Then click Organize "
                              "on the Mods page to rename the folders.\n" + CREDIT,
                     text_color=MUTED, font=ctk.CTkFont(size=11), justify="left", wraplength=620, anchor="w"
                     ).grid(row=3, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 12))

        beh = card("Behavior")
        ctk.CTkCheckBox(beh, text="Minimize to Tray when running", variable=self.v_tray, fg_color=TEAL, hover_color=TEAL_H
                        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(4, 6))
        if not su.TRAY_AVAILABLE:
            ctk.CTkLabel(beh, text="pystray/Pillow are not installed - tray feature disabled.", text_color="#FBBF24"
                         ).grid(row=2, column=0, columnspan=3, sticky="w", padx=16)
        ctk.CTkLabel(beh, text="Install mode: PERMANENT (Direct Apply & Manual Restore).", text_color=MUTED
                     ).grid(row=3, column=0, columnspan=3, sticky="w", padx=16, pady=(2, 6))
        ctk.CTkCheckBox(beh, text="Auto-fix CRC when applying mods (recommended; prevents \"Abnormal Client\")",
                        variable=self.v_crc, fg_color=TEAL, hover_color=TEAL_H
                        ).grid(row=4, column=0, columnspan=3, sticky="w", padx=16, pady=(4, 14))

        sh = card("Desktop Shortcuts")
        ctk.CTkButton(sh, text="Create Normal Shortcut", fg_color=CARD2, hover_color=BORDER,
                      command=lambda: self._shortcut(False)).grid(row=1, column=0, padx=16, pady=(4, 14), sticky="w")
        ctk.CTkButton(sh, text="Create Direct Launch Shortcut", fg_color=CARD2, hover_color=BORDER,
                      command=lambda: self._shortcut(True)).grid(row=1, column=1, padx=4, pady=(4, 14), sticky="w")

        up = card("Updates")
        ctk.CTkLabel(up, text=f"Current version: {su.APP_VERSION}", text_color=TEXT).grid(row=1, column=0, sticky="w", padx=16, pady=4)
        ctk.CTkCheckBox(up, text="Include Beta Releases", variable=self.v_beta, fg_color=TEAL, hover_color=TEAL_H
                        ).grid(row=1, column=1, sticky="w", padx=10)
        ctk.CTkButton(up, text="Check for Updates", fg_color=CARD2, hover_color=BORDER, command=self.check_updates
                      ).grid(row=1, column=2, padx=12)
        self.update_label = ctk.CTkLabel(up, text="", text_color=MUTED)
        self.update_label.grid(row=2, column=0, columnspan=3, sticky="w", padx=16, pady=(2, 12))

        BAButton(page, "Save", self.save_settings, kind="cyan", height=44, width=160, font_size=15
                 ).grid(row=2, column=0, sticky="e", padx=28, pady=14)

    def add_name(self) -> None:
        code, name = self.e_code.get(), self.e_name.get()
        try:
            key = self.names.add_custom(code, name)
        except EngineError as exc:
            self.log(str(exc), "error")
            return
        self.log(f"Name saved: {key} = {name.strip()}. Click Organize on the Mods page to rename the folders.", "ok")
        self.e_code.delete(0, "end")
        self.e_name.delete(0, "end")
        self.names_label.configure(text=self.names.status())
        self.refresh_mods()

    def update_names(self) -> None:
        self.names_label.configure(text="Downloading...")
        self.bg(self.names.update, done=self._on_names_updated)

    def _on_names_updated(self, count) -> None:
        self.names_label.configure(text=self.names.status())
        if count:
            self.refresh_mods()

    def _browse(self, var, kind) -> None:
        if kind == "file":
            p = filedialog.askopenfilename(parent=self, title="Select BlueArchive.exe",
                                           filetypes=[("Executable", "*.exe"), ("All files", "*.*")])
        elif kind == "jar":
            p = filedialog.askopenfilename(parent=self, title="Select Spine Skeleton Viewer",
                                           filetypes=[("Java archive", "*.jar"), ("All files", "*.*")])
        else:
            p = filedialog.askdirectory(parent=self, title="Select folder")
        if p:
            var.set(str(Path(p)))

    def save_settings(self) -> None:
        try:
            ext = self.v_ext.get().strip().lower() or ".bundle"
            c = self.cfg
            c.game_exe, c.mods_dir, c.backups_dir = self.v_exe.get().strip(), self.v_mods.get().strip(), self.v_back.get().strip()
            c.mod_ext = ext if ext.startswith(".") else "." + ext
            c.minimize_to_tray, c.include_beta = self.v_tray.get(), self.v_beta.get()
            c.crc_fix = self.v_crc.get()
            c.steam_app_id = self.v_steam.get().strip()
            c.skeleton_viewer_jar = self.v_jar.get().strip().strip('"')
            for d in (c.mods_dir, c.backups_dir):
                if d:
                    Path(d).mkdir(parents=True, exist_ok=True)
            if self.cfgm.save():
                self.log("Settings saved to config.json.", "ok")
            self.engine.reload()
            self.refresh_mods()
        except OSError as exc:
            self.log(f"Failed to save settings: {exc}", "error")

    def _shortcut(self, direct: bool) -> None:
        name = f"{su.APP_NAME} (Direct Launch)" if direct else su.APP_NAME
        self.bg(su.create_shortcut, name, direct, done=lambda p: self.log(f"Shortcut created: {p}", "ok") if p else None)

    def check_updates(self) -> None:
        self.update_label.configure(text="Checking for updates...")
        self.log("Checking for updates...", "info")
        self.bg(su.check_for_updates, self.v_beta.get(), done=self._on_update_result)

    def _on_update_result(self, res) -> None:
        if res is None:
            self.update_label.configure(text="Update check failed (see Console Log).")
            return
        if res["latest"] is None:
            txt = "No releases found."
        elif res["available"]:
            txt = f"New version available: {res['latest']}"
            self.log(f"{txt} - {res['url']}", "ok")
            if messagebox.askyesno("Update available", f"{txt}\nOpen the release page?", parent=self):
                webbrowser.open(res["url"])
        else:
            txt = f"You are up to date ({su.APP_VERSION})."
        self.update_label.configure(text=txt)
        self.log(txt, "info")

    # ------------------------------------------------------------ Update page
    def _build_update_page(self) -> None:
        page = ctk.CTkFrame(self.content, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        self.pages["update"] = page
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(3, weight=1)
        page_title(page, "Update Old Mods").grid(row=0, column=0, sticky="w", padx=24, pady=(22, 8))
        ctk.CTkLabel(page, justify="left", wraplength=780, text_color=MUTED,
                     text=("Older mods are a single bundle, but newer game versions split the same content into several files "
                           "(_000_, _001_, ...). Select the old mod file(s): each texture / text asset inside is copied into "
                           "the matching current game bundle, and the result is saved in the mods folder, in a folder named after the character. "
                           "The CRC is fixed automatically when you enable the updated mods.")
                     ).grid(row=1, column=0, sticky="w", padx=26, pady=(0, 10))
        bar = ctk.CTkFrame(page, fg_color=CARD, corner_radius=10)
        bar.grid(row=2, column=0, sticky="ew", padx=24, pady=(0, 10))
        self.v_autoen = ctk.BooleanVar(value=False)
        BAButton(bar, "Select Old Mod Files...", self._pick_old_files, kind="cyan", height=36).grid(row=0, column=0, padx=12, pady=12)
        BAButton(bar, "Select Folder...", self._pick_old_folder, kind="pale", height=36).grid(row=0, column=1, padx=(0, 12), pady=12)
        ctk.CTkCheckBox(bar, text="Enable updated mods automatically", variable=self.v_autoen, fg_color=TEAL,
                        hover_color=TEAL_H).grid(row=0, column=2, padx=8)
        self._make_console(page).grid(row=3, column=0, sticky="nsew", padx=24, pady=(0, 22))

    def _pick_old_files(self) -> None:
        files = filedialog.askopenfilenames(parent=self, title="Select old mod files",
                                            filetypes=[("Bundle", f"*{self.engine.ext}"), ("All files", "*.*")])
        if files:
            self.run_update([Path(f) for f in files])

    def _pick_old_folder(self) -> None:
        d = filedialog.askdirectory(parent=self, title="Select a folder with old mods")
        if d:
            files = sorted(Path(d).rglob(f"*{self.engine.ext}"))
            if not files:
                self.log(f"No '{self.engine.ext}' files found in {d}", "warn")
                return
            self.run_update(files)

    def run_update(self, paths) -> None:
        auto = self.v_autoen.get()
        self.log(f"Starting update of {len(paths)} old mod file(s)...", "info")

        def job():
            outs = self.updater.update_files(paths)
            if auto and outs:
                self.engine.enable_many(outs)
            return outs

        self.bg(job, done=lambda _: self.refresh_mods())

    # ------------------------------------------------------------ Console page
    def _build_console_page(self) -> None:
        page = ctk.CTkFrame(self.content, fg_color=BG, corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        self.pages["console"] = page
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)
        top = ctk.CTkFrame(page, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=24, pady=(22, 8))
        top.grid_columnconfigure(0, weight=1)
        page_title(top, "Console Log").grid(row=0, column=0, sticky="w")
        BAButton(top, "Clear", self._clear_logs, kind="pale", height=32, width=84).grid(row=0, column=1)
        self._make_console(page).grid(row=1, column=0, sticky="nsew", padx=24, pady=(0, 22))

    def _clear_logs(self) -> None:
        for tb in self.consoles:
            tb.configure(state="normal")
            tb.delete("1.0", "end")
            tb.configure(state="disabled")

    # ------------------------------------------------------------ tray / window
    def _on_unmap(self, event) -> None:
        if event.widget is self and self.cfg.minimize_to_tray and su.TRAY_AVAILABLE:
            if self._unmap_job:  # debounce: Unmap can fire several times in a row
                self.after_cancel(self._unmap_job)
            self._unmap_job = self.after(80, self._maybe_hide)

    def _maybe_hide(self) -> None:
        self._unmap_job = None
        if self.state() == "iconic":
            self.hide_to_tray()

    def on_close(self) -> None:
        if self.cfg.minimize_to_tray and su.TRAY_AVAILABLE:
            self.hide_to_tray()
        else:
            self.quit_app()

    def hide_to_tray(self) -> None:
        self.withdraw()
        if not self.tray:
            self.tray = su.TrayController(on_show=lambda: self.ui_q.put(self.show_window),
                                          on_launch=lambda: self.ui_q.put(self.launch_game),
                                          on_exit=lambda: self.ui_q.put(self.quit_app))
            self.tray.start()
            self.log("Application hidden to the system tray.", "info")

    def show_window(self) -> None:
        if self.tray:
            self.tray.stop()
            self.tray = None
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()

    def quit_app(self) -> None:
        if self.tray:
            self.tray.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.destroy()


def run_headless_launch() -> None:
    """--launch-game: apply enabled mods from config.json, then launch the game (no GUI)."""
    log_file = app_dir() / "manager.log"

    def log(msg, level="info"):
        try:
            with log_file.open("a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {level.upper():<5} {msg}\n")
        except OSError:
            pass

    cfgm = ConfigManager(log=log)
    cfgm.load()
    engine = ModEngine(cfgm, log)
    try:
        engine.apply_enabled_mods()
        engine.launch_game()
    except Exception as exc:  # noqa: BLE001
        log(f"Direct launch failed: {exc}", "error")
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(su.APP_NAME, f"Direct launch failed:\n{exc}\n\nDetails: {log_file}")
        root.destroy()


def acquire_single_instance():
    """Return None if another Mod Manager instance is already running (Windows named mutex)."""
    try:
        import ctypes
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\BlueArchiveModManager_SingleInstance")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return handle
    except Exception:  # not on Windows / unavailable: do not block startup
        return True


if __name__ == "__main__":
    if "--launch-game" in sys.argv:
        run_headless_launch()
    else:
        _instance = acquire_single_instance()
        if _instance is None:
            _root = tk.Tk()
            _root.withdraw()
            messagebox.showinfo(su.APP_NAME, "Mod Manager is already running.\nCheck the system tray or the taskbar.")
            _root.destroy()
            sys.exit(0)
        App().mainloop()
