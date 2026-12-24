"""Main CustomTkinter GUI window for EverDrive SD card synchronization."""
# pylint: disable=missing-function-docstring,too-many-positional-arguments
# pylint: disable=too-many-public-methods,too-many-instance-attributes
import os
import platform
import queue
import shutil  # noqa: F401  # pylint: disable=unused-import
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

try:
    import customtkinter as ctk  # type: ignore
except ImportError:
    print("Error: customtkinter is not installed. Please run `pip install customtkinter`")
    sys.exit(1)

from .constants import CONFIG_FILE
from .engine import SYSTEM_FOLDERS, SyncEngine, detect_sd_cards
from .profiles import (
    blank_profile, load_config_file, profile_names,
    rename_profile as rename_profile_in_config, save_config_file,
    unique_profile_name,
)
from .utils import list_backup_snapshots

ctk.set_appearance_mode("System")
ctk.set_default_color_theme("blue")

__all__ = ["SyncApp", "SYSTEM_FOLDERS"]


# pylint: disable=attribute-defined-outside-init
class SyncApp(ctk.CTk, SyncEngine):
    """Main GUI window wired to :class:`SyncEngine`."""

    profiles_config = None
    profile_menu = None
    profile_buttons = ()
    btn_detect = None
    restore_snapshot_menu = None
    chk_exclude_betas = None
    chk_exclude_unl = None
    _log_queue = None
    _progress_done = 0
    _progress_value = None
    _ui_flush_scheduled = False

    def __init__(self):
        super().__init__()
        self.title("Sync Tool for EverDrive")
        self.geometry("680x760")
        self.resizable(True, True)
        self.minsize(640, 580)

        self.config_data = blank_profile()
        self.profiles_config = {"ActiveProfile": "", "Profiles": {}}
        self.cancel_event = threading.Event()
        self.session_log = []
        self._log_queue = queue.Queue()
        self._progress_done = 0
        self._progress_value = None
        self._ui_flush_scheduled = False
        self.prog_max = 1

        self.load_config()
        self.set_app_icon()
        self.create_widgets()
        self._apply_saved_options()
        self._refresh_restore_snapshots()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def on_close(self):
        if getattr(self, "_sync_running", False):
            if not messagebox.askokcancel(
                "Sync in progress",
                "A sync is currently running. Cancel after the current file and close?",
            ):
                return
            self._close_after_sync = True
            self.cancel_sync()
            return
        try:
            self.save_config()
        except Exception:  # pylint: disable=broad-exception-caught
            pass
        self.destroy()

    def get_asset_path(self, relative_path):
        # getattr satisfies static analysis as _MEIPASS is injected at runtime by PyInstaller
        base_path = getattr(sys, '_MEIPASS', os.path.abspath("."))
        return os.path.join(base_path, relative_path)

    def set_app_icon(self):
        ext = ".ico" if platform.system() == "Windows" else ".png"
        icon_path = self.get_asset_path(os.path.join("assets", f"icon{ext}"))
        if os.path.exists(icon_path):
            try:
                if platform.system() == "Windows":
                    self.iconbitmap(icon_path)
                else:
                    img = tk.PhotoImage(file=icon_path)
                    self.iconphoto(True, img)
            except Exception:  # pylint: disable=broad-exception-caught
                pass

    # ------------------------------------------------------------------ #
    # Config & Profiles                                                     #
    # ------------------------------------------------------------------ #

    def _profile_store(self):
        store = getattr(self, "profiles_config", None)
        if not isinstance(store, dict) or not store.get("Profiles"):
            store = {
                "ActiveProfile": self.active_profile,
                "Profiles": {self.active_profile: self.config_data},
            }
            self.profiles_config = store
        return store

    def load_config(self):
        store = load_config_file(CONFIG_FILE)
        self.profiles_config = store
        self.active_profile = store["ActiveProfile"]
        self.config_data = store["Profiles"][self.active_profile]

    def save_config(self):
        self.config_data["Source"] = self.txt_source.get()
        self.config_data["Hacks"] = self.txt_hacks.get()
        self.config_data["GbcSysPayload"] = self.txt_gbcsys.get()
        self.config_data["Dest"] = self.txt_dest.get()
        dat_widget = getattr(self, "txt_dat", None)
        if dat_widget is not None:
            self.config_data["DatFile"] = dat_widget.get()
        self.config_data["Options"] = {
            key: bool(getattr(self, attr).get())
            for key, attr, _default in self.OPTION_VARS
            if getattr(self, attr, None) is not None
        }
        store = self._profile_store()
        store["Profiles"][self.active_profile] = self.config_data
        store["ActiveProfile"] = self.active_profile
        save_config_file(CONFIG_FILE, store)

    def _refresh_profile_menu(self):
        menu = getattr(self, "profile_menu", None)
        if menu is not None:
            menu.configure(values=profile_names(self._profile_store()))
            menu.set(self.active_profile)

    def _load_active_profile_into_widgets(self):
        for key, entry in (
            ("Source", self.txt_source), ("Hacks", self.txt_hacks),
            ("GbcSysPayload", self.txt_gbcsys), ("Dest", self.txt_dest),
            ("DatFile", self.txt_dat),
        ):
            entry.delete(0, tk.END)
            entry.insert(0, self.config_data.get(key, ""))
        self._apply_saved_options()
        self._refresh_restore_snapshots()

    def switch_profile(self, name, save_current=True):
        store = self._profile_store()
        if name not in store["Profiles"]:
            return
        if save_current:
            self.save_config()
        self.active_profile = name
        self.config_data = store["Profiles"][name]
        store["ActiveProfile"] = name
        self._load_active_profile_into_widgets()
        self._refresh_profile_menu()
        save_config_file(CONFIG_FILE, store)

    def on_profile_selected(self, name):
        if name != self.active_profile:
            self.switch_profile(name)

    def _ask_profile_name(self, title, prompt, initial=""):
        dialog = ctk.CTkInputDialog(title=title, text=prompt)
        if initial:
            def _prefill():
                entry = getattr(dialog, "_entry", None)
                if entry is not None:
                    try:
                        entry.insert(0, initial)
                    except Exception:  # pylint: disable=broad-exception-caught
                        pass
            dialog.after(100, _prefill)
        name = (dialog.get_input() or "").strip()
        if not name:
            return None
        existing = profile_names(self._profile_store())
        if name.lower() != initial.lower() and name.lower() in {n.lower() for n in existing}:
            messagebox.showerror("Profile exists", f"A profile named '{name}' already exists.")
            return None
        return name

    def new_profile(self):
        name = self._ask_profile_name(
            "New Profile", "Name for the new profile (e.g. Game Boy, GBA, N64, SNES):"
        )
        if not name:
            return
        self.save_config()
        store = self._profile_store()
        store["Profiles"][name] = blank_profile()
        self.switch_profile(name, save_current=False)
        self.log_msg(f"Created profile '{name}'.")

    def duplicate_profile(self):
        self.save_config()
        store = self._profile_store()
        suggested = unique_profile_name(store, f"{self.active_profile} copy")
        name = self._ask_profile_name(
            "Duplicate Profile", "Name for the copy:", initial=suggested
        )
        if not name:
            return
        store["Profiles"][name] = dict(
            self.config_data, Options=dict(self.config_data.get("Options") or {})
        )
        self.switch_profile(name, save_current=False)
        self.log_msg(f"Duplicated profile into '{name}'.")

    def rename_profile(self):
        old = self.active_profile
        name = self._ask_profile_name("Rename Profile", "New name:", initial=old)
        if not name or name == old:
            return
        self.save_config()
        store = self._profile_store()
        if rename_profile_in_config(store, old, name):
            self.active_profile = name
            self.config_data = store["Profiles"][name]
            self._refresh_profile_menu()
            save_config_file(CONFIG_FILE, store)
            self.log_msg(f"Renamed profile '{old}' to '{name}'.")

    def delete_profile(self):
        store = self._profile_store()
        names = profile_names(store)
        if len(names) < 2:
            messagebox.showinfo(
                "Can't delete", "This is the only profile — create another one first."
            )
            return
        gone = self.active_profile
        if not messagebox.askokcancel(
            "Delete Profile",
            f"Delete profile '{gone}'?\n\nOnly the saved paths and options are"
            " removed — nothing on your SD card or PC is touched.",
        ):
            return
        store["Profiles"].pop(gone, None)
        remaining = profile_names(store)
        self.switch_profile(remaining[0], save_current=False)
        self.log_msg(f"Deleted profile '{gone}'.")

    # ------------------------------------------------------------------ #
    # Widget construction (compact 2-column scrollable layout)              #
    # ------------------------------------------------------------------ #

    def create_widgets(self):
        self._build_profile_frame()
        self._build_path_frame()
        self._build_options_frame()
        self._build_log_controls()

    def _build_profile_frame(self):
        frame = ctk.CTkFrame(self)
        frame.pack(pady=(10, 0), padx=16, fill="x")
        ctk.CTkLabel(frame, text="Profile:").pack(side="left", padx=(8, 4), pady=8)
        self.profile_menu = ctk.CTkOptionMenu(
            frame, width=190, values=profile_names(self._profile_store()),
            command=self.on_profile_selected,
        )
        self.profile_menu.set(self.active_profile)
        self.profile_menu.pack(side="left", padx=4, pady=8, fill="x", expand=True)
        self.profile_buttons = []
        for text, cmd in (
            ("New", self.new_profile), ("Copy", self.duplicate_profile),
            ("Rename", self.rename_profile), ("Delete", self.delete_profile),
        ):
            btn = ctk.CTkButton(frame, text=text, width=60, command=cmd)
            btn.pack(side="left", padx=2, pady=8)
            self.profile_buttons.append(btn)

    def _add_path_row(  # pylint: disable=too-many-arguments
        self, parent, row, label, key, file_picker=False, extra_button=None
    ):
        ctk.CTkLabel(parent, text=label).grid(row=row, column=0, padx=(8, 4), pady=4, sticky="w")
        entry = ctk.CTkEntry(parent)
        entry.insert(0, self.config_data.get(key, ""))
        entry.grid(row=row, column=1, padx=4, pady=4, sticky="ew")
        browse = self.browse_file if file_picker else self.browse_folder
        if extra_button is None:
            ctk.CTkButton(
                parent, text="Browse...", width=84,
                command=lambda e=entry: browse(e),
            ).grid(row=row, column=2, padx=(4, 8), pady=4, sticky="ew")
        else:
            btn_text, btn_cmd = extra_button
            btn_box = ctk.CTkFrame(parent, fg_color="transparent")
            btn_box.grid(row=row, column=2, padx=(4, 8), pady=4, sticky="ew")
            ctk.CTkButton(
                btn_box, text="Browse...", width=72,
                command=lambda e=entry: browse(e),
            ).pack(side="left", padx=(0, 3))
            extra = ctk.CTkButton(btn_box, text=btn_text, width=58, command=btn_cmd)
            extra.pack(side="left")
            self.btn_detect = extra
        return entry

    def _build_path_frame(self):
        frame = ctk.CTkFrame(self)
        frame.pack(pady=8, padx=16, fill="x")
        frame.columnconfigure(1, weight=1)
        self.txt_source = self._add_path_row(frame, 0, "Source:", "Source")
        self.txt_hacks = self._add_path_row(frame, 1, "ROM Hacks:", "Hacks")
        self.txt_gbcsys = self._add_path_row(frame, 2, "OS Payload:", "GbcSysPayload")
        self.txt_dest = self._add_path_row(
            frame, 3, "SD Card:", "Dest", extra_button=("Detect", self.detect_sd_card)
        )
        self.txt_dat = self._add_path_row(frame, 4, "DAT File:", "DatFile", file_picker=True)

    def _build_reorg_group(self, parent):
        self.chk_reorganize_var = tk.BooleanVar(value=True)
        self.chk_reorganize = ctk.CTkCheckBox(
            parent, text="Auto-Reorganize (Alphabetical)",
            variable=self.chk_reorganize_var, command=self.toggle_reorg,
        )
        self.chk_reorganize.pack(anchor="w", padx=6, pady=(4, 2))

        self.chk_type_var = tk.BooleanVar(value=True)
        self.chk_type = ctk.CTkCheckBox(
            parent, text="Separate Types (GB/GBA/N64/SNES/NES/MD)",
            variable=self.chk_type_var,
        )
        self.chk_type.pack(anchor="w", padx=24, pady=2)

        self.chk_series_var = tk.BooleanVar(value=True)
        self.chk_series = ctk.CTkCheckBox(
            parent, text="Auto-Create Series Folders", variable=self.chk_series_var
        )
        self.chk_series.pack(anchor="w", padx=24, pady=2)

        self.chk_az_var = tk.BooleanVar(value=True)
        self.chk_az = ctk.CTkCheckBox(parent, text="A-Z Folders", variable=self.chk_az_var)
        self.chk_az.pack(anchor="w", padx=24, pady=2)

    def _build_filter_group(self, parent):
        self.chk_1g1r_var = tk.BooleanVar(value=False)
        self.chk_1g1r = ctk.CTkCheckBox(
            parent, text="1G1R Filter",
            variable=self.chk_1g1r_var, command=self.toggle_1g1r,
        )
        self.chk_1g1r.pack(anchor="w", padx=6, pady=(10, 2))

        reg_grid = ctk.CTkFrame(parent, fg_color="transparent")
        reg_grid.pack(anchor="w", padx=24, pady=0)

        self.chk_usa_var = tk.BooleanVar(value=True)
        self.chk_usa = ctk.CTkCheckBox(
            reg_grid, text="USA (1)", variable=self.chk_usa_var, state="disabled"
        )
        self.chk_usa.grid(row=0, column=0, padx=(0, 8), pady=2, sticky="w")

        self.chk_world_var = tk.BooleanVar(value=True)
        self.chk_world = ctk.CTkCheckBox(
            reg_grid, text="World (2)", variable=self.chk_world_var, state="disabled"
        )
        self.chk_world.grid(row=0, column=1, padx=0, pady=2, sticky="w")

        self.chk_eur_var = tk.BooleanVar(value=True)
        self.chk_eur = ctk.CTkCheckBox(
            reg_grid, text="Europe (3)", variable=self.chk_eur_var, state="disabled"
        )
        self.chk_eur.grid(row=1, column=0, padx=(0, 8), pady=2, sticky="w")

        self.chk_jpn_var = tk.BooleanVar(value=True)
        self.chk_jpn = ctk.CTkCheckBox(
            reg_grid, text="Japan (4)", variable=self.chk_jpn_var, state="disabled"
        )
        self.chk_jpn.grid(row=1, column=1, padx=0, pady=2, sticky="w")

        self.chk_exclude_betas_var = tk.BooleanVar(value=False)
        self.chk_exclude_betas = ctk.CTkCheckBox(
            parent, text="Exclude Betas/Protos/Demos",
            variable=self.chk_exclude_betas_var, state="disabled",
        )
        self.chk_exclude_betas.pack(anchor="w", padx=24, pady=2)

        self.chk_exclude_unl_var = tk.BooleanVar(value=False)
        self.chk_exclude_unl = ctk.CTkCheckBox(
            parent, text="Exclude Unlicensed/Pirate",
            variable=self.chk_exclude_unl_var, state="disabled",
        )
        self.chk_exclude_unl.pack(anchor="w", padx=24, pady=2)

    def _build_misc_options(self, parent):
        options = [
            ("chk_zip", "Extract zip files", False),
            ("chk_tags", "Keep Tags", True),
            ("chk_backups", "Backup SD saves to PC", True),
        ]
        for attr, label, default in options:
            var = tk.BooleanVar(value=default)
            setattr(self, f"{attr}_var", var)
            chk = ctk.CTkCheckBox(parent, text=label, variable=var)
            chk.pack(anchor="w", padx=6, pady=2)
            setattr(self, attr, chk)

        restore_row = ctk.CTkFrame(parent, fg_color="transparent")
        restore_row.pack(anchor="w", padx=6, pady=2, fill="x")
        self.chk_restore_var = tk.BooleanVar(value=False)
        self.chk_restore = ctk.CTkCheckBox(
            restore_row, text="Restore saves",
            variable=self.chk_restore_var, command=self.toggle_restore,
        )
        self.chk_restore.pack(side="left")
        self.restore_snapshot_var = tk.StringVar(value="Latest")
        self.restore_snapshot_menu = ctk.CTkOptionMenu(
            restore_row,
            width=140,
            variable=self.restore_snapshot_var,
            values=["Latest"],
            state="disabled",
        )
        self.restore_snapshot_menu.pack(side="left", padx=(6, 0))

        more_options = [
            ("chk_verify", "Verify writes (slower, safer)", False),
            ("chk_orphans", "Archive orphaned saves to PC", False),
            ("chk_folders_last", "Advanced: Folders AFTER games", False),
            ("chk_recent", "Advanced: Sort Hacks by Date", False),
            ("chk_fav", "Advanced: Push favorites to top", False),
            ("chk_eject", "Eject SD card after sync", False),
            ("chk_dryrun", "Dry Run (preview only — no changes)", False),
        ]
        for attr, label, default in more_options:
            var = tk.BooleanVar(value=default)
            setattr(self, f"{attr}_var", var)
            chk = ctk.CTkCheckBox(parent, text=label, variable=var)
            chk.pack(anchor="w", padx=6, pady=2)
            setattr(self, attr, chk)

    def _build_options_frame(self):
        frame = ctk.CTkScrollableFrame(self, height=250)
        frame.pack(pady=4, padx=16, fill="both", expand=False)
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)

        left_col = ctk.CTkFrame(frame, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=2)
        right_col = ctk.CTkFrame(frame, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=2)

        self._build_reorg_group(left_col)
        self._build_filter_group(left_col)
        self._build_misc_options(right_col)

    def _build_log_controls(self):
        self.txt_log = ctk.CTkTextbox(self, height=150, font=("Consolas", 12))
        self.txt_log.pack(pady=(8, 4), padx=16, fill="both", expand=True)
        self.txt_log.insert("0.0", "Ready to sync.\n")
        self.txt_log.configure(state="disabled")

        self.progress_bar = ctk.CTkProgressBar(self)
        self.progress_bar.pack(pady=4, padx=16, fill="x")
        self.progress_bar.set(0)

        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(pady=(6, 10))
        self.btn_start = ctk.CTkButton(
            btn_frame, text="Start Sync", width=110, fg_color="green",
            hover_color="darkgreen", command=self.start_sync_thread,
        )
        self.btn_start.pack(side="left", padx=4)
        self.btn_cancel = ctk.CTkButton(
            btn_frame, text="Cancel", width=90, fg_color="firebrick",
            hover_color="darkred", state="disabled", command=self.cancel_sync,
        )
        self.btn_cancel.pack(side="left", padx=4)
        ctk.CTkButton(
            btn_frame, text="Open Backup", width=104, command=self.open_saves_backup
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            btn_frame, text="Last Log", width=90, command=self.open_last_log
        ).pack(side="left", padx=4)

    # ------------------------------------------------------------------ #
    # UI helpers, SD auto-detect, snapshot picker & OS opener               #
    # ------------------------------------------------------------------ #

    def toggle_reorg(self):
        state = "normal" if self.chk_reorganize_var.get() else "disabled"
        self.chk_type.configure(state=state)
        self.chk_series.configure(state=state)
        self.chk_az.configure(state=state)

    def toggle_1g1r(self):
        state = "normal" if self.chk_1g1r_var.get() else "disabled"
        for widget in (
            self.chk_usa, self.chk_world, self.chk_eur, self.chk_jpn,
            self.chk_exclude_betas, self.chk_exclude_unl,
        ):
            if widget is not None:
                widget.configure(state=state)

    def toggle_restore(self):
        self._refresh_restore_snapshots()
        menu = getattr(self, "restore_snapshot_menu", None)
        if menu is not None:
            menu.configure(state="normal" if self.chk_restore_var.get() else "disabled")

    def _refresh_restore_snapshots(self):
        menu = getattr(self, "restore_snapshot_menu", None)
        snap_var = getattr(self, "restore_snapshot_var", None)
        if menu is None or snap_var is None:
            return
        source = self.txt_source.get().strip() if hasattr(self, "txt_source") else ""
        hacks = self.txt_hacks.get().strip() if hasattr(self, "txt_hacks") else ""
        backup_root = SyncEngine._backup_root(source, hacks)  # pylint: disable=protected-access
        snaps = list_backup_snapshots(backup_root) if backup_root else []
        values = ["Latest"] + list(reversed(snaps))
        menu.configure(values=values)
        if snap_var.get() not in values:
            snap_var.set("Latest")

    def _apply_saved_options(self):
        opts = self.config_data.get("Options") or {}
        for key, attr, default in self.OPTION_VARS:
            var = getattr(self, attr, None)
            if var is not None:
                var.set(bool(opts.get(key, default)))
        self.toggle_reorg()
        self.toggle_1g1r()
        if hasattr(self, "chk_restore_var"):
            self.toggle_restore()

    def browse_folder(self, entry_widget):
        folder = filedialog.askdirectory()
        if folder:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, folder)
            if entry_widget in (self.txt_source, self.txt_hacks):
                self._refresh_restore_snapshots()

    def browse_file(self, entry_widget):
        path = filedialog.askopenfilename(
            filetypes=[("DAT files", "*.dat *.xml"), ("All files", "*.*")]
        )
        if path:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, path)

    def detect_sd_card(self):
        cards = detect_sd_cards()
        if not cards:
            messagebox.showinfo(
                "No SD Card Found",
                "No mounted drive containing a recognized EverDrive OS folder"
                " (EDGB, GBCSYS, GBOS, ED64, GBASYS, EDGBA, sd2snes, SPED, EDN8, MEGA)"
                " was detected.",
            )
            return
        if len(cards) == 1:
            mount, _os_dir, label = cards[0]
            self.txt_dest.delete(0, tk.END)
            self.txt_dest.insert(0, mount)
            self.log_msg(f"Detected EverDrive SD card: {mount} ({label})")
            return
        picker = ctk.CTkToplevel(self)
        picker.title("Select EverDrive SD Card")
        picker.geometry("380x220")
        picker.grab_set()
        ctk.CTkLabel(picker, text="Multiple EverDrive SD cards detected:").pack(pady=(12, 6))
        for mount, os_dir, label in cards:
            def _pick(selected=mount, lbl=label):
                self.txt_dest.delete(0, tk.END)
                self.txt_dest.insert(0, selected)
                self.log_msg(f"Selected EverDrive SD card: {selected} ({lbl})")
                picker.destroy()
            ctk.CTkButton(
                picker, text=f"{mount}  [{os_dir}]  {label}", command=_pick
            ).pack(fill="x", padx=16, pady=4)

    def _open_path_in_os(self, path):
        try:
            sysname = platform.system()
            if sysname == "Windows":
                os.startfile(path)  # pylint: disable=no-member
            elif sysname == "Darwin":
                subprocess.Popen(["open", path])  # pylint: disable=consider-using-with
            else:
                subprocess.Popen(["xdg-open", path])  # pylint: disable=consider-using-with
        except OSError as e:
            messagebox.showerror("Error", f"Could not open '{path}': {e}")

    def open_saves_backup(self):
        backup_root = SyncEngine._backup_root(  # pylint: disable=protected-access
            self.txt_source.get().strip(), self.txt_hacks.get().strip()
        )
        if not backup_root or not os.path.isdir(backup_root):
            messagebox.showinfo(
                "No Backups Yet",
                "Saves_Backup folder does not exist yet — run a sync with backups enabled first.",
            )
            return
        self._open_path_in_os(backup_root)

    def open_last_log(self):
        backup_root = SyncEngine._backup_root(  # pylint: disable=protected-access
            self.txt_source.get().strip(), self.txt_hacks.get().strip()
        )
        log_path = os.path.join(backup_root, "last_sync.log") if backup_root else ""
        if not log_path or not os.path.isfile(log_path):
            messagebox.showinfo(
                "No Sync Log Yet",
                "last_sync.log does not exist yet — run a non-dry-run sync first.",
            )
            return
        self._open_path_in_os(log_path)

    # ------------------------------------------------------------------ #
    # Throttled log & progress updates                                      #
    # ------------------------------------------------------------------ #

    def _schedule_ui_flush(self):
        if not self._ui_flush_scheduled:
            self._ui_flush_scheduled = True
            self.after(50, self._flush_ui_updates)

    def _flush_ui_updates(self):
        self._ui_flush_scheduled = False
        if self._log_queue is not None:
            lines = []
            while True:
                try:
                    lines.append(self._log_queue.get_nowait())
                except queue.Empty:
                    break
            if lines:
                self.txt_log.configure(state="normal")
                self.txt_log.insert("end", "\n".join(lines) + "\n")
                self.txt_log.see("end")
                self.txt_log.configure(state="disabled")
        if self._progress_value is not None:
            self.progress_bar.set(min(1.0, max(0.0, self._progress_value)))
            self._progress_value = None

    def log_msg(self, msg):
        print(msg)
        log = getattr(self, "session_log", None)
        if log is not None:
            log.append(msg)
        if self._log_queue is not None:
            self._log_queue.put(msg)
            self.after(0, self._schedule_ui_flush)

    def set_progress(self, value, maximum=100):
        if maximum > 0:
            self._progress_value = value / maximum
            self._progress_done = value
            self.after(0, self._schedule_ui_flush)

    def step_progress(self):
        self._progress_done += 1
        self._progress_value = self._progress_done / max(1, self.prog_max)
        self.after(0, self._schedule_ui_flush)

    def toggle_ui(self, enabled):
        if enabled:
            self._flush_ui_updates()
            self._refresh_restore_snapshots()
        state = "normal" if enabled else "disabled"
        for widget in (
            self.btn_start, self.txt_source, self.txt_dest,
            self.txt_hacks, self.txt_gbcsys, self.txt_dat,
        ):
            widget.configure(state=state)
        if self.btn_detect is not None:
            self.btn_detect.configure(state=state)
        if enabled:
            self.toggle_reorg()
            self.toggle_1g1r()
            self.toggle_restore()
        else:
            for w in (
                self.chk_type, self.chk_series, self.chk_az,
                self.chk_usa, self.chk_world, self.chk_eur, self.chk_jpn,
                self.chk_exclude_betas, self.chk_exclude_unl,
                self.restore_snapshot_menu,
            ):
                if w is not None:
                    w.configure(state="disabled")
        for w in [self.profile_menu] + list(self.profile_buttons):
            w.configure(state=state)
        for w in (
            self.chk_reorganize, self.chk_1g1r, self.chk_zip, self.chk_tags,
            self.chk_backups, self.chk_restore, self.chk_verify, self.chk_orphans,
            self.chk_fav, self.chk_folders_last,
            self.chk_recent, self.chk_eject, self.chk_dryrun,
        ):
            w.configure(state=state)
        self.btn_cancel.configure(state="disabled" if enabled else "normal")

    def show_error(self, title, msg):
        self.after(0, lambda: messagebox.showerror(title, msg))

    def show_info(self, title, msg):
        self.after(0, lambda: messagebox.showinfo(title, msg))

    def ask_okcancel(self, title, msg):
        if threading.current_thread() is threading.main_thread():
            return bool(messagebox.askokcancel(title, msg))
        result = {}
        done = threading.Event()

        def _ask():
            try:
                result["value"] = messagebox.askokcancel(title, msg)
            finally:
                done.set()

        self.after(0, _ask)
        done.wait()
        return bool(result.get("value"))

    def cancel_sync(self):
        self.cancel_event.set()
        self.btn_cancel.configure(state="disabled")
        self.log_msg("Cancelling sync after the current file...")

    def start_sync_thread(self):
        self.btn_start.configure(state="disabled")
        self.save_config()
        self.txt_log.configure(state="normal")
        self.txt_log.delete("0.0", "end")
        self.txt_log.configure(state="disabled")
        self.session_log.clear()
        self._progress_done = 0
        self._progress_value = 0.0
        self.cancel_event.clear()
        params = {
            "source": self.txt_source.get().strip(),
            "hacks": self.txt_hacks.get().strip(),
            "gbcsys": self.txt_gbcsys.get().strip(),
            "dest": self.txt_dest.get().strip(),
            "dat": self.txt_dat.get().strip(),
            "restore_snapshot": self.restore_snapshot_var.get(),
        }
        options_snapshot = {
            attr: bool(getattr(self, attr).get())
            for _key, attr, _default in self.OPTION_VARS
            if getattr(self, attr, None) is not None
        }
        params["options_snapshot"] = options_snapshot
        self._sync_running = True
        self._close_after_sync = False
        threading.Thread(target=lambda: self.run_sync(**params), daemon=True).start()
