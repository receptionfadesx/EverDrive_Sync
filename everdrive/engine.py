"""Pure-Python EverDrive SD card sync engine (no tkinter/customtkinter dependency)."""
# pylint: disable=missing-function-docstring,too-many-positional-arguments
# pylint: disable=too-many-public-methods,too-many-instance-attributes,too-many-lines
import filecmp
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .constants import ALL_ROM_EXTS, BACKUP_SNAPSHOT_RE, SAVE_EXTS
from .dat_check import (
    load_crc_cache, load_dat_index, save_crc_cache, verify_files_against_dat,
)
from .profiles import DEFAULT_PROFILE_NAME
from .rom_utils import (
    get_best_region_games, get_clean_rom_name, get_fuzzy_title,
    get_series_groups, sanitize_fat32,
)
from .utils import (
    SyncCancelled, catalog_discard_path, catalog_pop_match, check_cancel,
    list_backup_snapshots, mtimes_match, prune_backups,
)
from .virtual_tree import VirtualNode, add_to_virtual_tree

# Data-driven EverDrive/flashcart OS folder registry (ordered by detection priority)
CART_SPECS: Dict[str, dict] = {
    "GBOS": {
        "rom_exts": {".gb", ".gbc"},
        "groups": {"GB": {".gb"}, "GBC": {".gbc"}},
        "save_base": "SAVES",
        "rtc_base": "SAVES",
        "label": "Game Boy (GBOS)",
    },
    "GBCSYS": {
        "rom_exts": {".gb", ".gbc"},
        "groups": {"GB": {".gb"}, "GBC": {".gbc"}},
        "save_base": "SAVE",
        "rtc_base": "RTC",
        "label": "EverDrive-GB X (GBCSYS)",
    },
    "ED64": {
        "rom_exts": {".z64", ".n64", ".v64"},
        "groups": {"N64": {".z64", ".n64", ".v64"}},
        "save_base": "SAVE",
        "rtc_base": "SAVE",
        "label": "EverDrive-64 (ED64)",
    },
    "GBASYS": {
        "rom_exts": {".gba"},
        "groups": {"GBA": {".gba"}},
        "save_base": "SAVE",
        "rtc_base": "SAVE",
        "label": "EverDrive-GBA (GBASYS)",
    },
    "EDGBA": {
        "rom_exts": {".gba"},
        "groups": {"GBA": {".gba"}},
        "save_base": "SAVE",
        "rtc_base": "SAVE",
        "label": "EverDrive-GBA Pro (EDGBA)",
    },
    "EDGB": {
        "rom_exts": {".gb", ".gbc"},
        "groups": {"GB": {".gb"}, "GBC": {".gbc"}},
        "save_base": "SAVE",
        "rtc_base": "RTC",
        "label": "EverDrive-GB (EDGB)",
    },
    "SD2SNES": {
        "rom_exts": {".sfc", ".smc"},
        "groups": {"SNES": {".sfc", ".smc"}},
        "save_base": "saves",
        "rtc_base": "saves",
        "label": "FXPAK / SD2SNES (sd2snes)",
    },
    "SPED": {
        "rom_exts": {".sfc", ".smc"},
        "groups": {"SNES": {".sfc", ".smc"}},
        "save_base": "SAVE",
        "rtc_base": "SAVE",
        "label": "Super EverDrive (SPED)",
    },
    "EDN8": {
        "rom_exts": {".nes", ".fds"},
        "groups": {"NES": {".nes", ".fds"}},
        "save_base": "SAVE",
        "rtc_base": "SAVE",
        "label": "EverDrive N8 (EDN8)",
    },
    "MEGA": {
        "rom_exts": {".md", ".gen", ".smd", ".sms", ".gg", ".32x"},
        "groups": {
            "Genesis": {".md", ".gen", ".smd"},
            "Master System": {".sms"},
            "Game Gear": {".gg"},
            "32X": {".32x"},
        },
        "save_base": "SAVE",
        "rtc_base": "SAVE",
        "label": "Mega EverDrive (MEGA)",
    },
}

OS_FOLDER_NAMES = {name.lower() for name in CART_SPECS}

# Folders on the SD card that must never be deleted or counted as reclaimable
SYSTEM_FOLDERS = OS_FOLDER_NAMES | {"system volume information", ".sync_temp"}

_SAVE_PREFIX_RE = re.compile(
    r'(?i)^(GBC|GB|GBA|EDGB|GBCSYS|GBOS|SAVE|RTC|SAVES|SD2SNES|SPED|EDN8|MEGA)_+'
)


def _candidate_mount_roots() -> List[str]:  # pylint: disable=too-many-branches
    """Return mounted removable/external volume paths to scan for EverDrive cards."""
    roots: List[str] = []
    sysname = platform.system()
    if sysname == "Windows":
        sys_drive = os.path.splitdrive(os.environ.get("SystemRoot", "C:"))[0].upper()
        for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
            drive = f"{letter}:\\"
            if f"{letter}:" == sys_drive:
                continue
            if os.path.isdir(drive):
                roots.append(drive)
    elif sysname == "Darwin":
        vol_root = "/Volumes"
        if os.path.isdir(vol_root):
            try:
                for entry in sorted(os.listdir(vol_root)):
                    full = os.path.join(vol_root, entry)
                    if os.path.isdir(full) and os.path.realpath(full) != "/":
                        roots.append(full)
            except OSError:
                pass
    else:
        user = os.environ.get("USER") or ""
        parents = ["/mnt"]
        if user:
            parents.extend([f"/media/{user}", f"/run/media/{user}"])
        parents.append("/media")
        seen = set()
        for parent in parents:
            if not os.path.isdir(parent):
                continue
            try:
                for entry in sorted(os.listdir(parent)):
                    full = os.path.join(parent, entry)
                    if os.path.isdir(full) and full not in seen:
                        seen.add(full)
                        roots.append(full)
            except OSError:
                continue
    return roots


def detect_sd_cards(roots: Optional[List[str]] = None) -> List[Tuple[str, str, str]]:
    """Scan mounted volumes (or *roots*) for EverDrive OS folders.

    Returns ``[(mount_path, actual_os_dir_name, cart_label), ...]``.
    """
    candidates = _candidate_mount_roots() if roots is None else list(roots)
    found: List[Tuple[str, str, str]] = []
    for mount in candidates:
        if not mount or not os.path.isdir(mount):
            continue
        try:
            entries = {item.upper(): item for item in os.listdir(mount)}
        except OSError:
            continue
        for spec_key, spec in CART_SPECS.items():
            actual = entries.get(spec_key)
            if actual and os.path.isdir(os.path.join(mount, actual)):
                found.append((mount, actual, spec["label"]))
                break
    return found


# Module-level (like check_cancel) so they also work when SyncEngine methods are
# invoked unbound on minimal stand-in instances in tests/headless mode.
def _stat_bump(instance, key, n=1):
    stats = getattr(instance, "stats", None)
    if stats is not None:
        stats[key] = stats.get(key, 0) + n


def _files_equal(src, dst):
    # filecmp.cmp caches by (path, size, mtime) — copy2 preserves mtime, so a
    # retried copy gets the same cache key and the stale verdict, and a later
    # sync in the same process could reuse a stale pass. Always re-read.
    filecmp.clear_cache()
    return filecmp.cmp(src, dst, shallow=False)


def _copy_verified(instance, src, dst):
    """copy2 with optional read-back verification (SD cards corrupt silently)."""
    shutil.copy2(src, dst)
    if not getattr(instance, "verify_writes", False):
        return
    if _files_equal(src, dst):
        return
    try:
        os.remove(dst)
    except OSError:
        pass
    shutil.copy2(src, dst)  # one retry before giving up
    if not _files_equal(src, dst):
        raise OSError(
            f"Verification failed after copying '{os.path.basename(dst)}'"
            " — the SD card may be failing or counterfeit."
        )


# pylint: disable=attribute-defined-outside-init
class SyncEngine:
    """Core EverDrive SD card synchronisation engine without GUI dependencies."""

    dry_run = False
    verify_writes = False
    cancel_event = None
    session_log = None
    stats = None
    active_profile = DEFAULT_PROFILE_NAME
    _options_cache = None
    had_error = False
    _sync_running = False
    _close_after_sync = False
    prog_max = 1
    restore_snapshot_var = None
    chk_exclude_betas_var = None
    chk_exclude_unl_var = None
    txt_source = None
    txt_hacks = None
    txt_gbcsys = None
    txt_dest = None
    txt_dat = None

    # (config key, BooleanVar attribute, default) for every persisted option
    OPTION_VARS = [
        ("Reorganize", "chk_reorganize_var", True),
        ("TypeFolders", "chk_type_var", True),
        ("SeriesFolders", "chk_series_var", True),
        ("AZFolders", "chk_az_var", True),
        ("OneGameOneRom", "chk_1g1r_var", False),
        ("RegionUSA", "chk_usa_var", True),
        ("RegionWorld", "chk_world_var", True),
        ("RegionEurope", "chk_eur_var", True),
        ("RegionJapan", "chk_jpn_var", True),
        ("ExcludeBetas", "chk_exclude_betas_var", False),
        ("ExcludeUnlicensed", "chk_exclude_unl_var", False),
        ("ExtractZips", "chk_zip_var", False),
        ("KeepTags", "chk_tags_var", True),
        ("Backups", "chk_backups_var", True),
        ("Restore", "chk_restore_var", False),
        ("FoldersLast", "chk_folders_last_var", False),
        ("SortRecent", "chk_recent_var", False),
        ("Favorites", "chk_fav_var", False),
        ("Eject", "chk_eject_var", False),
        ("DryRun", "chk_dryrun_var", False),
        ("VerifyWrites", "chk_verify_var", False),
        ("ArchiveOrphans", "chk_orphans_var", False),
    ]

    # ------------------------------------------------------------------ #
    # Default UI hooks (overridden by SyncApp / HeadlessApp)                #
    # ------------------------------------------------------------------ #

    def after(self, _ms, func=None, *_args):  # pylint: disable=keyword-arg-before-vararg
        if func is not None:
            func(*_args)

    def update_idletasks(self):
        pass

    def log_msg(self, msg):
        print(msg)
        log = getattr(self, "session_log", None)
        if log is not None:
            log.append(msg)

    def set_progress(self, value, maximum=100):
        pass

    def step_progress(self):
        pass

    def toggle_ui(self, _enabled):
        pass

    def show_error(self, _title, msg):
        print(f"ERROR: {msg}")
        self.had_error = True

    def show_info(self, _title, msg):
        print(f"INFO: {msg}")

    def ask_okcancel(self, _title, msg):
        print(msg)
        return False

    def cancel_sync(self):
        ev = getattr(self, "cancel_event", None)
        if ev is not None:
            ev.set()

    def _opt(self, attr: str, default: bool = False) -> bool:
        cache = getattr(self, "_options_cache", None)
        if cache is not None and attr in cache:
            return bool(cache[attr])
        var = getattr(self, attr, None)
        return bool(var.get()) if var is not None else default

    def _filter_1g1r(self, files: List[Path]) -> List[Path]:
        return get_best_region_games(
            files,
            self._opt("chk_usa_var", True),
            self._opt("chk_world_var", True),
            self._opt("chk_eur_var", True),
            self._opt("chk_jpn_var", True),
            exclude_betas=self._opt("chk_exclude_betas_var", False),
            exclude_unlicensed=self._opt("chk_exclude_unl_var", False),
        )

    # ------------------------------------------------------------------ #
    # Virtual tree copy                                                     #
    # ------------------------------------------------------------------ #

    def copy_virtual_tree(  # pylint: disable=too-many-arguments,too-many-locals
        self, node, current_dest, sd_catalog, folders_last, recent_sort
    ):
        if not node.children:
            return

        # folder_sort_desc=True means folders should sort FIRST (lower key value)
        # Use != so matching folder_sort_desc yields False (sorted earlier)
        folder_sort_desc = not folders_last

        if recent_sort and re.search(r'(?i)\[?(ROM Hacks|New Additions|Recent)\]?', node.name):
            sorted_child = sorted(
                node.children,
                key=lambda c: (c.is_folder != folder_sort_desc, -c.last_write_time)
            )
        else:
            sorted_child = sorted(
                node.children,
                key=lambda c: (c.is_folder != folder_sort_desc, c.name.lower())
            )

        seen_targets = set()
        for child in sorted_child:
            check_cancel(self)
            target_name = sanitize_fat32(child.name)

            # Path Length Guard: Windows MAX_PATH is 260.
            # We target 240 as a safe limit for the full path.
            projected_path = os.path.join(current_dest, target_name)
            if len(projected_path) > 240:
                allowed_chars = 240 - len(current_dest) - 1
                if not child.is_folder and "." in target_name:
                    base, ext = os.path.splitext(target_name)
                    if allowed_chars > len(ext):
                        target_name = base[:allowed_chars - len(ext)].rstrip('. ') + ext
                elif allowed_chars > 0:
                    target_name = target_name[:allowed_chars].rstrip('. ')

            # FAT32 is case-insensitive, and truncation above can collide two
            # siblings — uniquify files so one doesn't overwrite the other.
            if not child.is_folder and target_name.lower() in seen_targets:
                base, ext = os.path.splitext(target_name)
                n = 1
                while f"{base}~{n}{ext}".lower() in seen_targets:
                    n += 1
                target_name = f"{base}~{n}{ext}"
            seen_targets.add(target_name.lower())

            target_path = os.path.join(current_dest, target_name)

            if child.is_folder:
                self._copy_folder_node(
                    child, current_dest, target_path, sd_catalog, folders_last, recent_sort
                )
            else:
                self._copy_file_node(child, current_dest, target_path, sd_catalog)

    def _assert_no_traversal(self, current_dest, target_path):
        dest_real = os.path.realpath(current_dest)
        target_real = os.path.realpath(target_path)
        try:
            is_safe = os.path.commonpath([dest_real, target_real]) == dest_real
        except ValueError:
            is_safe = False
        if not is_safe:
            raise ValueError(f"Path traversal detected: {target_path}")

    def _copy_folder_node(  # pylint: disable=too-many-arguments
        self, child, current_dest, target_path, sd_catalog, folders_last, recent_sort
    ):
        self._assert_no_traversal(current_dest, target_path)
        if not os.path.exists(target_path):
            if getattr(self, "dry_run", False):
                self.log_msg(f"[DRY RUN] Would create folder: {child.name}")
            else:
                os.makedirs(target_path, exist_ok=True)
                self.log_msg(f"Created Folder: {child.name}")
        self.copy_virtual_tree(child, target_path, sd_catalog, folders_last, recent_sort)

    def _copy_file_node(self, child, current_dest, target_path, sd_catalog):
        if not child.source_path:
            self.step_progress()
            return

        self._assert_no_traversal(current_dest, target_path)

        source_stat = os.stat(child.source_path)
        dry_run = getattr(self, "dry_run", False)

        if os.path.exists(target_path):
            dst_stat = os.stat(target_path)
            if (dst_stat.st_size == source_stat.st_size
                    and mtimes_match(dst_stat.st_mtime, source_stat.st_mtime)):
                catalog_discard_path(sd_catalog, source_stat.st_size, target_path)
                self.step_progress()
                return
            if dry_run:
                self.log_msg(f" -> [DRY RUN] Would replace: {child.name}")
                _stat_bump(self, "copied")
                _stat_bump(self, "bytes", source_stat.st_size)
                self.step_progress()
                return
            os.remove(target_path)

        # Check if exists elsewhere on SD for a quick move (size+mtime plus a
        # content sample, so renamed files are found but two different ROMs
        # that share size+mtime are never swapped)
        existing_path = catalog_pop_match(
            sd_catalog, source_stat.st_size, source_stat.st_mtime, child.source_path
        )
        if existing_path:
            if dry_run:
                self.log_msg(f" -> [DRY RUN] Would move (local): {child.name}")
            else:
                self.log_msg(f" -> Moving (Local): {child.name}")
                shutil.move(existing_path, target_path)
            _stat_bump(self, "moved")
            self.step_progress()
            return

        if dry_run:
            self.log_msg(f" -> [DRY RUN] Would copy: {child.name}")
        else:
            self.log_msg(f" -> Copying: {child.name}")
            _copy_verified(self, child.source_path, target_path)
        _stat_bump(self, "copied")
        _stat_bump(self, "bytes", source_stat.st_size)
        self.step_progress()

    # ------------------------------------------------------------------ #
    # Save backup / restore                                                 #
    # ------------------------------------------------------------------ #

    def backup_saves(  # pylint: disable=too-many-locals
        self, source: str, hacks: str, dest: str, os_folder: str
    ) -> Optional[str]:
        self.log_msg("Backing up save files to PC...")
        if source and os.path.isdir(source):
            backup_root = os.path.join(source, "Saves_Backup")
        elif hacks and os.path.isdir(hacks):
            backup_root = os.path.join(hacks, "Saves_Backup")
        else:
            self.log_msg("Warning: Cannot back up saves — no valid source folder found.")
            return None
        dry_run = getattr(self, "dry_run", False)
        backup_dir = os.path.join(backup_root, datetime.now().strftime("%Y-%m-%d_%H%M%S"))

        saves_found: List[str] = []
        for root, _, filenames in os.walk(dest):
            check_cancel(self)
            if any(x in root.split(os.sep) for x in ["System Volume Information", "Saves_Backup"]):
                continue
            for f in filenames:
                if os.path.splitext(f.lower())[1] in SAVE_EXTS:
                    src_file = os.path.join(root, f)
                    rel_path = f
                    root_parts_lower = [p.lower() for p in Path(root).parts]
                    if os_folder.lower() in root_parts_lower:
                        idx = root_parts_lower.index(os_folder.lower())
                        actual_os_path = os.path.join(*Path(root).parts[:idx+1])
                        rel_path = os.path.relpath(src_file, actual_os_path)
                    else:
                        try:
                            rel_path = os.path.relpath(src_file, dest)
                        except ValueError:
                            rel_path = f
                    if not dry_run:
                        save_dest = os.path.join(backup_dir, rel_path)
                        os.makedirs(os.path.dirname(save_dest), exist_ok=True)
                        shutil.copy2(src_file, save_dest)
                    saves_found.append(src_file)
        if dry_run:
            self.log_msg(f"[DRY RUN] Would back up {len(saves_found)} files to {backup_dir}.")
            return None
        self.log_msg(f"Backed up {len(saves_found)} files to {os.path.basename(backup_dir)}.")
        prune_backups(backup_root, keep=5, log=self.log_msg)
        return backup_dir if saves_found else None

    def restore_saves(  # pylint: disable=too-many-arguments,too-many-locals,too-many-branches
        self,
        source: str,
        dest: str,
        os_folder: str,
        exclude_snapshot: Optional[str] = None,
        snapshot_name: Optional[str] = None,
    ) -> None:
        backup_root = os.path.join(source, "Saves_Backup")
        if not os.path.isdir(backup_root):
            return
        snapshots = list_backup_snapshots(backup_root)
        wanted = (snapshot_name or "").strip()
        if wanted and wanted.lower() != "latest":
            if wanted not in snapshots:
                self.log_msg(
                    f"Warning: Requested backup snapshot '{wanted}' not found — skipping restore."
                )
                return
            backup_dir = os.path.join(backup_root, wanted)
            using_flat_fallback = False
        else:
            if exclude_snapshot:
                excluded_name = os.path.basename(exclude_snapshot)
                snapshots = [s for s in snapshots if s != excluded_name]
            using_flat_fallback = not snapshots
            backup_dir = os.path.join(backup_root, snapshots[-1]) if snapshots else backup_root

        dry_run = getattr(self, "dry_run", False)
        self.log_msg(f"Restoring saves from PC ({os.path.basename(backup_dir)}) to SD...")
        spec = CART_SPECS.get(os_folder.upper(), CART_SPECS["EDGB"])
        save_base, rtc_base = spec["save_base"], spec["rtc_base"]
        restored_files: List[str] = []
        for root, dirs, filenames in os.walk(backup_dir):
            if using_flat_fallback:
                dirs[:] = [
                    d for d in dirs
                    if d.lower() != "orphaned" and not BACKUP_SNAPSHOT_RE.match(d)
                ]
            check_cancel(self)
            for f in filenames:
                if os.path.splitext(f.lower())[1] in SAVE_EXTS:
                    src_file = os.path.join(root, f)
                    rel_path = os.path.relpath(src_file, backup_dir)
                    target_path = SyncEngine._restore_target_path(
                        f, rel_path, dest, os_folder, save_base, rtc_base
                    )
                    if dry_run:
                        self.log_msg(f" -> [DRY RUN] Would restore: {f}")
                    else:
                        os.makedirs(os.path.dirname(target_path), exist_ok=True)
                        _copy_verified(self, src_file, target_path)
                    restored_files.append(target_path)
        if dry_run:
            self.log_msg(f"[DRY RUN] Would restore {len(restored_files)} files.")
        else:
            self.log_msg(f"Restored {len(restored_files)} files.")

    @staticmethod
    def _restore_target_path(  # pylint: disable=too-many-arguments
        f, rel_path, dest, os_folder, save_base, rtc_base
    ):
        path_parts = Path(rel_path).parts
        if len(path_parts) == 1:
            if os_folder.lower() == "edgba":
                stem = os.path.splitext(f)[0]
                save_sub = os.path.join("gamedata", f"{stem}.gba")
                return os.path.join(dest, os_folder, save_sub, f)
            save_sub = rtc_base if f.lower().endswith('.rtc') else save_base
            return os.path.join(dest, os_folder, save_sub, f)
        return os.path.join(dest, os_folder, rel_path)

    # ------------------------------------------------------------------ #
    # SD card catalogue & housekeeping                                      #
    # ------------------------------------------------------------------ #

    def catalog_sd(self, dest: str, rom_exts: set) -> Dict[int, List[Tuple[int, str]]]:
        """Catalog existing ROMs on the SD by size so identical files can be
        moved locally instead of re-copied, even after a rename."""
        catalog: Dict[int, List[Tuple[int, str]]] = {}
        if os.path.isdir(dest):
            self.log_msg("Cataloging SD card for quick moves...")
            os_folders = SYSTEM_FOLDERS - {".sync_temp"}
            for root, dirs, filenames in os.walk(dest):
                dirs[:] = [d for d in dirs if d.lower() not in os_folders]
                if any(x.lower() in os_folders for x in Path(root).parts):
                    continue
                for f in filenames:
                    if os.path.splitext(f.lower())[1] in rom_exts:
                        f_path = os.path.join(root, f)
                        try:
                            f_stat = os.stat(f_path)
                            catalog.setdefault(int(f_stat.st_size), []).append(
                                (int(f_stat.st_mtime), f_path)
                            )
                        except OSError:
                            continue
        return catalog

    def clean_sd(self, dest: str, _os_folder: str = "") -> None:
        """Remove all non-system files/folders from the SD card root (Soft Format)."""
        self.log_msg("Cleaning SD card (preserving EverDrive OS folders)...")
        for item in os.listdir(dest):
            if item.lower() in SYSTEM_FOLDERS:
                continue
            full = os.path.join(dest, item)
            try:
                if getattr(self, "dry_run", False):
                    self.log_msg(f"[DRY RUN] Would remove: {item}")
                elif os.path.isdir(full):
                    shutil.rmtree(full)
                else:
                    os.remove(full)
                _stat_bump(self, "removed")
            except OSError as e:
                self.log_msg(f"Warning: Could not remove '{item}': {e}")

    # ------------------------------------------------------------------ #
    # Save rename helpers                                                   #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _fav_prefixed(name: str, favs) -> str:
        """Return name with the favorites '! ' prefix when its title is a favorite."""
        if (
            favs
            and not name.startswith("! ")
            and get_fuzzy_title(os.path.splitext(name)[0]) in favs
        ):
            return "! " + name
        return name

    @staticmethod
    def _can_rename_to(src: str, dst: str) -> bool:
        """True if dst does not exist or only differs in casing from src."""
        return (
            not os.path.exists(dst)
            or os.path.basename(src).lower() == os.path.basename(dst).lower()
        )

    @staticmethod
    def _do_rename(src: str, dst: str) -> None:
        """Rename src to dst using a two-step rename for case-only changes on FAT32/Windows."""
        if os.path.basename(src).lower() == os.path.basename(dst).lower() and os.path.exists(dst):
            tmp = f"{src}.__case_tmp_{os.getpid()}"
            os.rename(src, tmp)
            os.rename(tmp, dst)
        else:
            os.rename(src, dst)

    def rename_sd_saves(  # pylint: disable=too-many-arguments
        self, dest: str, os_folder: str, save_base: str, rtc_base: str,
        rom_name_map: dict, favs=None
    ) -> None:
        """Rename existing saves on the SD card to match current ROM naming settings."""
        if os_folder.lower() == "edgba":
            SyncEngine._rename_gba_pro_saves(self, dest, os_folder, rom_name_map, favs)
        else:
            SyncEngine._rename_standard_saves(
                self, dest, os_folder, save_base, rtc_base, rom_name_map, favs
            )

    def _rename_gba_pro_saves(  # pylint: disable=too-many-locals,too-many-branches,too-many-nested-blocks
        self, dest: str, os_folder: str, rom_name_map: dict, favs=None
    ) -> None:
        gamedata_path = os.path.join(dest, os_folder, "gamedata")
        if not os.path.isdir(gamedata_path):
            return
        self.log_msg("Checking GBA PRO gamedata folders for renames...")
        for item in os.listdir(gamedata_path):
            item_path = os.path.join(gamedata_path, item)
            if not (os.path.isdir(item_path) and item.lower().endswith(".gba")):
                continue
            stem = os.path.splitext(item)[0]
            matched = SyncEngine._match_save_stem(stem, rom_name_map)
            if not matched:
                continue
            new_folder_name = SyncEngine._fav_prefixed(matched + ".gba", favs)
            for f in os.listdir(item_path):
                f_path = os.path.join(item_path, f)
                if os.path.isfile(f_path):
                    f_stem, f_ext = os.path.splitext(f)
                    if f_stem.lower() == stem.lower():
                        new_f_name = SyncEngine._fav_prefixed(matched + f_ext, favs)
                        new_f_path = os.path.join(item_path, new_f_name)
                        if f != new_f_name and SyncEngine._can_rename_to(f_path, new_f_path):
                            if getattr(self, "dry_run", False):
                                self.log_msg(f" -> [DRY RUN] Would rename: {f} -> {new_f_name}")
                            else:
                                SyncEngine._do_rename(f_path, new_f_path)
                            _stat_bump(self, "renamed")
            if item != new_folder_name:
                new_folder_path = os.path.join(gamedata_path, new_folder_name)
                if SyncEngine._can_rename_to(item_path, new_folder_path):
                    if getattr(self, "dry_run", False):
                        self.log_msg(
                            f" -> [DRY RUN] Would rename GBA PRO folder:"
                            f" {item} -> {new_folder_name}"
                        )
                    else:
                        self.log_msg(f" -> Renaming GBA PRO folder: {item} -> {new_folder_name}")
                        SyncEngine._do_rename(item_path, new_folder_path)
                    _stat_bump(self, "renamed")

    def _rename_standard_saves(  # pylint: disable=too-many-arguments,too-many-locals
        self, dest: str, os_folder: str, save_base: str, rtc_base: str,
        rom_name_map: dict, favs=None
    ) -> None:
        save_dirs = list(dict.fromkeys([save_base, rtc_base]))
        sys_paths = [os.path.join(dest, os_folder, d) for d in save_dirs]
        for sp in sys_paths:
            if not os.path.isdir(sp):
                continue
            self.log_msg(f"Checking SD saves folder '{os.path.basename(sp)}' for renames...")
            for f in os.listdir(sp):
                full = os.path.join(sp, f)
                if not os.path.isfile(full):
                    continue
                stem, ext = os.path.splitext(f)
                matched = SyncEngine._match_save_stem(stem, rom_name_map)
                if not matched:
                    continue
                new_name = SyncEngine._fav_prefixed(matched + ext, favs)
                if f != new_name:
                    new_full = os.path.join(sp, new_name)
                    if SyncEngine._can_rename_to(full, new_full):
                        if getattr(self, "dry_run", False):
                            self.log_msg(f" -> [DRY RUN] Would rename SD save: {f} -> {new_name}")
                        else:
                            self.log_msg(f" -> Renaming SD save: {f} -> {new_name}")
                            SyncEngine._do_rename(full, new_full)
                        _stat_bump(self, "renamed")
                    else:
                        self.log_msg(
                            f"Warning: Could not rename '{f}' to '{new_name}'"
                            " because destination already exists."
                        )

    @staticmethod
    def _match_save_stem(stem: str, rom_name_map: dict) -> Optional[str]:
        """Match a save-file stem against rom_name_map, stripping known OS prefixes if needed."""
        matched = SyncEngine._fuzzy_match_rom(stem, rom_name_map)
        if matched is not None:
            return matched
        clean_stem = str(_SAVE_PREFIX_RE.sub('', stem))
        if not clean_stem or clean_stem == stem:
            return None
        return SyncEngine._fuzzy_match_rom(clean_stem, rom_name_map)

    @staticmethod
    def _fuzzy_match_rom(clean_stem: str, rom_name_map: dict) -> Optional[str]:
        """Fuzzy-match a save-file stem against the ROM name map."""
        matched = rom_name_map.get(get_fuzzy_title(clean_stem))
        if matched is not None:
            return matched
        # Only strip leading numeric prefixes (e.g. "001 - Game") rather than
        # arbitrary characters, so "Mario Golf" never hijacks "Golf".
        num_stripped = re.sub(r'^\d+[\s._-]+', '', clean_stem)
        if num_stripped and num_stripped != clean_stem:
            return rom_name_map.get(get_fuzzy_title(num_stripped))
        return None

    @staticmethod
    def _is_excluded_source_path(p: Path) -> bool:
        """True for macOS junk, backup snapshots, or EverDrive OS folders inside source/hacks."""
        excluded = OS_FOLDER_NAMES | {"saves_backup"}
        return (
            p.name.startswith("._")
            or p.name == ".DS_Store"
            or any(part.lower() in excluded for part in p.parts)
        )

    def _mirror_copy(self, src: str, dest: str) -> None:
        """Recursively mirror-copy src to dest, skipping files that match by size+mtime."""
        dry_run = getattr(self, "dry_run", False)
        if not dry_run:
            os.makedirs(dest, exist_ok=True)
        for item in os.listdir(src):
            check_cancel(self)
            if (
                item.lower() == "saves_backup"
                or item.lower() in SYSTEM_FOLDERS
                or item == ".DS_Store"
                or item.startswith("._")
            ):
                continue
            s = os.path.join(src, item)
            d = os.path.join(dest, sanitize_fat32(item))
            if os.path.isdir(s):
                self._mirror_copy(s, d)
            else:
                if os.path.exists(d):
                    s_stat = os.stat(s)
                    d_stat = os.stat(d)
                    if (
                        s_stat.st_size == d_stat.st_size
                        and mtimes_match(s_stat.st_mtime, d_stat.st_mtime)
                    ):
                        self.step_progress()
                        continue
                if dry_run:
                    self.log_msg(f" -> [DRY RUN] Would copy: {item}")
                else:
                    self.log_msg(f" -> Copying: {item}")
                    _copy_verified(self, s, d)
                _stat_bump(self, "copied")
                try:
                    _stat_bump(self, "bytes", os.path.getsize(s))
                except OSError:
                    pass
                self.step_progress()

    def mac_cleanup(self, path):
        if platform.system() == "Darwin":
            try:
                subprocess.run(
                    ["dot_clean", "-m", path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    check=False
                )
            except (FileNotFoundError, OSError):
                pass

    # ------------------------------------------------------------------ #
    # Input validation & OS detection                                       #
    # ------------------------------------------------------------------ #

    def _validate_inputs(self, source, hacks, dest) -> bool:  # pylint: disable=too-many-return-statements
        """Validate paths and warn about dangerous destinations. Returns True if valid."""
        if not source and not hacks:
            self.show_error("Error", "Source path required.")
            return False
        if not dest or not os.path.isdir(dest):
            self.show_error("Error", "Invalid Dest path.")
            return False
        real_dest = os.path.realpath(dest)
        if (source and os.path.realpath(source) == real_dest) or \
                (hacks and os.path.realpath(hacks) == real_dest):
            self.show_error("Error", "Source and Dest cannot match.")
            return False
        for label, p in (("Source", source), ("ROM Hacks", hacks)):
            if not p:
                continue
            real_p = os.path.realpath(p)
            if SyncEngine._path_contains(real_dest, real_p) or \
                    SyncEngine._path_contains(real_p, real_dest):
                self.show_error(
                    "Error",
                    f"{label} and Dest cannot be nested inside each other —"
                    " a sync could delete or rescan its own files."
                )
                return False
        if not self._confirm_dest_safe(dest, real_dest):
            return False
        existing_items = (
            {item.lower() for item in os.listdir(dest)} if os.path.isdir(dest) else set()
        )
        if not existing_items & OS_FOLDER_NAMES:
            self.show_error("Error", "Missing OS folder on SD.")
            return False
        return True

    @staticmethod
    def _path_contains(parent, child):
        try:
            return os.path.commonpath([parent, child]) == parent
        except ValueError:
            return False

    def _confirm_dest_safe(self, dest, real_dest) -> bool:
        """Warn and confirm if dest looks like a system or dangerous path."""
        sys_drive = (
            os.path.splitdrive(os.environ.get('SystemRoot', 'C:'))[0]
            if platform.system() == "Windows" else ""
        )
        if platform.system() == "Windows" and os.path.splitdrive(dest)[0] == sys_drive:
            return self.ask_okcancel("WARNING", f"Dest is System Drive ({sys_drive}). Proceed?")
        if platform.system() != "Windows" and real_dest in ["/", str(Path.home())]:
            return self.ask_okcancel(
                "WARNING", f"Dest '{dest}' looks like a system path. Proceed?"
            )
        return True

    def _check_free_space(  # pylint: disable=too-many-locals,too-many-branches,too-many-statements,too-many-nested-blocks
        self, source, hacks, dest, rom_exts=None
    ) -> bool:
        """Pre-flight: refuse to start when the card clearly can't hold the library."""
        try:
            free = shutil.disk_usage(dest).free
        except OSError:
            return True
        if rom_exts is None:
            rom_exts = ALL_ROM_EXTS
        required = 0
        reorg = self._opt("chk_reorganize_var", True)
        use_1g1r = reorg and self._opt("chk_1g1r_var", False)
        extract_zips = self._opt("chk_zip_var", False)
        for base in (source, hacks):
            if not (base and os.path.isdir(base)):
                continue
            roms_by_ext: Dict[str, List[Path]] = {}
            for p in Path(base).rglob("*"):
                try:
                    if not p.is_file():
                        continue
                    if SyncEngine._is_excluded_source_path(p):
                        continue
                    ext = p.suffix.lower()
                    if ext in (ALL_ROM_EXTS - rom_exts):
                        continue
                    if ext == ".zip" and not extract_zips:
                        continue
                    p_stat = p.stat()
                    if not reorg and base == source:
                        rel_parts = [sanitize_fat32(pt) for pt in p.relative_to(base).parts]
                        dst_path = os.path.join(dest, *rel_parts)
                        if os.path.exists(dst_path):
                            d_stat = os.stat(dst_path)
                            if (
                                d_stat.st_size == p_stat.st_size
                                and mtimes_match(d_stat.st_mtime, p_stat.st_mtime)
                            ):
                                continue
                            required += max(0, p_stat.st_size - d_stat.st_size)
                            continue
                    if use_1g1r and ext in rom_exts:
                        roms_by_ext.setdefault(ext, []).append(p)
                    else:
                        required += p_stat.st_size
                except OSError:
                    continue
            for roms_in_ext in roms_by_ext.values():
                for p in self._filter_1g1r(roms_in_ext):
                    try:
                        required += p.stat().st_size
                    except OSError:
                        continue
        reclaimable = 0
        if reorg:
            for item in os.listdir(dest):
                if item.lower() in SYSTEM_FOLDERS:
                    continue
                full = os.path.join(dest, item)
                try:
                    if os.path.isfile(full):
                        reclaimable += os.path.getsize(full)
                    else:
                        for root, _, files in os.walk(full):
                            for f in files:
                                try:
                                    reclaimable += os.path.getsize(os.path.join(root, f))
                                except OSError:
                                    continue
                except OSError:
                    continue
        available = free + reclaimable
        if required > available:
            msg = (
                f"Not enough space on the SD card: the library needs"
                f" ~{required / 1_000_000:.0f} MB but only"
                f" ~{available / 1_000_000:.0f} MB would be available."
            )
            if getattr(self, "dry_run", False):
                self.log_msg(f"Warning: {msg} (continuing — dry run)")
                return True
            self.show_error("Error", msg)
            return False
        return True

    def _detect_os_folder(self, dest) -> Tuple[str, str, str]:
        """Detect and return (os_folder, save_base, rtc_base) for the SD card."""
        found_map: Dict[str, str] = {}
        if os.path.isdir(dest):
            try:
                for item in os.listdir(dest):
                    found_map[item.upper()] = item
            except OSError:
                pass

        for spec_key, spec in CART_SPECS.items():
            if spec_key in found_map:
                return found_map[spec_key], spec["save_base"], spec["rtc_base"]

        default_spec = CART_SPECS["EDGB"]
        return "EDGB", default_spec["save_base"], default_spec["rtc_base"]

    # ------------------------------------------------------------------ #
    # Sync pipeline helpers                                                 #
    # ------------------------------------------------------------------ #

    def _prepare_sd_catalog(  # pylint: disable=too-many-nested-blocks
        self, dest, rom_exts
    ) -> Tuple[Dict[int, List[Tuple[int, str]]], Optional[str]]:
        """Catalog existing ROMs; if reorganizing, move them to a temp dir first."""
        sd_catalog = self.catalog_sd(dest, rom_exts)
        temp_sd_dir = None

        if self._opt("chk_reorganize_var", True) and sd_catalog and not self.dry_run:
            temp_sd_dir = os.path.join(dest, ".sync_temp")
            os.makedirs(temp_sd_dir, exist_ok=True)
            updated_catalog: Dict[int, List[Tuple[int, str]]] = {}
            file_counter = 0
            for size, entries in sd_catalog.items():
                check_cancel(self)
                new_entries = []
                for mtime, path in entries:
                    if os.path.exists(path):
                        if os.path.dirname(path) == temp_sd_dir:
                            new_entries.append((mtime, path))
                            continue
                        ext = os.path.splitext(path)[1]
                        while True:
                            temp_file_path = os.path.join(
                                temp_sd_dir, f"temp_{file_counter}{ext}"
                            )
                            file_counter += 1
                            if not os.path.exists(temp_file_path):
                                break
                        try:
                            shutil.move(path, temp_file_path)
                            new_entries.append((mtime, temp_file_path))
                        except OSError as e:
                            self.log_msg(f"Warning: Could not move {path} to temp SD location: {e}")
                if new_entries:
                    updated_catalog[size] = new_entries
            sd_catalog = updated_catalog

        return sd_catalog, temp_sd_dir

    def _extract_zips(  # pylint: disable=too-many-locals,too-many-branches
        self, source, rom_exts
    ) -> Optional[str]:
        """Extract ROM zips to a temp directory. Returns the temp dir path or None."""
        if not (self._opt("chk_zip_var", False) and source and os.path.isdir(source)):
            return None
        zip_files = list(Path(source).rglob("*.zip"))
        if not zip_files:
            return None
        temp_dir = tempfile.mkdtemp(prefix="EverDrive_")
        temp_dir_real = os.path.realpath(temp_dir)
        self.log_msg(f"Extracting {len(zip_files)} zip files to temp directory...")
        for idx, zf in enumerate(zip_files):
            check_cancel(self)
            try:
                zf_mtime = zf.stat().st_mtime
                with zipfile.ZipFile(zf, 'r') as zip_ref:
                    for info in zip_ref.infolist():
                        member = info.filename
                        member_ext = os.path.splitext(member.lower())[1]
                        if member_ext in rom_exts:
                            out_dir = temp_dir
                            out_real = temp_dir_real
                            target_path = os.path.realpath(os.path.join(out_dir, member))
                            try:
                                is_safe = os.path.commonpath([out_real, target_path]) == out_real
                            except ValueError:
                                is_safe = False
                            if is_safe and os.path.exists(target_path):
                                out_dir = os.path.join(temp_dir, f"zip_{idx}")
                                out_real = os.path.realpath(out_dir)
                                target_path = os.path.realpath(os.path.join(out_dir, member))
                                try:
                                    is_safe = (
                                        os.path.commonpath([out_real, target_path]) == out_real
                                    )
                                except ValueError:
                                    is_safe = False
                            if is_safe:
                                os.makedirs(out_dir, exist_ok=True)
                                extracted = zip_ref.extract(info, out_dir)
                                try:
                                    mtime = datetime(*info.date_time).timestamp()
                                except (ValueError, OverflowError, OSError):
                                    mtime = zf_mtime
                                try:
                                    os.utime(extracted, (mtime, mtime))
                                except OSError:
                                    pass
                            else:
                                self.log_msg(
                                    f"Warning: Skipped unsafe path in zip '{zf.name}': {member}"
                                )
            except (zipfile.BadZipFile, OSError) as e:
                self.log_msg(f"Failed to extract {zf.name}: {e}")
        return temp_dir

    def _load_favorites(self, source) -> set:
        """Load favorites.txt. Returns a set of fuzzy-matched titles."""
        favs: set = set()
        if not (self._opt("chk_fav_var", False) and source):
            return favs
        fav_path = os.path.join(source, "favorites.txt")
        if not os.path.exists(fav_path):
            return favs
        self.log_msg("Loading favorites from favorites.txt...")
        try:
            with open(fav_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        favs.add(get_fuzzy_title(line))
        except OSError as e:
            self.log_msg(f"Failed to load favorites: {e}")
        return favs

    def _scan_source_files(  # pylint: disable=too-many-arguments
        self, source, temp_unzip_dir, _rom_exts, save_exts, os_folder_upper
    ) -> Tuple[dict, list, list]:
        """Scan source for files. Returns (system_groups, sav_files, other_files)."""
        all_files = []
        if source and os.path.isdir(source):
            for p in Path(source).rglob("*"):
                if not p.is_file():
                    continue
                if SyncEngine._is_excluded_source_path(p):
                    continue
                if p.suffix.lower() == ".zip" and self._opt("chk_zip_var", False):
                    continue
                all_files.append(p)

        if temp_unzip_dir:
            all_files.extend(p for p in Path(temp_unzip_dir).rglob("*") if p.is_file())

        spec = CART_SPECS.get(os_folder_upper, CART_SPECS["EDGB"])
        system_groups = {
            group_name: [f for f in all_files if f.suffix.lower() in exts]
            for group_name, exts in spec["groups"].items()
        }

        sav_files = [f for f in all_files if f.suffix.lower() in save_exts]
        other_files = [
            f for f in all_files if f.suffix.lower() not in (ALL_ROM_EXTS | save_exts | {".zip"})
        ]
        return system_groups, sav_files, other_files

    def _build_reorganize_tree(  # pylint: disable=too-many-arguments,too-many-locals,too-many-branches
        self, source, hacks, os_folder, save_base, rtc_base,
        rom_exts, save_exts, system_groups, sav_files, other_files, favs
    ) -> Tuple[VirtualNode, Dict[str, str]]:
        """Build a virtual tree for reorganize mode. Returns (v_root, rom_name_map)."""
        if self._opt("chk_1g1r_var", False):
            self.log_msg("Applying 1G1R filter...")
            for sys_name, files in system_groups.items():
                system_groups[sys_name] = self._filter_1g1r(files)

        if self._opt("chk_series_var", True):
            self.log_msg("Analyzing files for series grouping...")

        rom_name_map: Dict[str, str] = {}
        v_root = VirtualNode("", True)

        for sys_name, files in system_groups.items():
            groups = get_series_groups(files) if self._opt("chk_series_var", True) else {}
            for f in files:
                group = groups.get(str(f.absolute()), "")
                parts = [sys_name] if self._opt("chk_type_var", True) else []
                if group:
                    parts.append(group)
                elif self._opt("chk_az_var", True):
                    fc = get_clean_rom_name(f.stem)
                    parts.append(fc[0].upper() if fc and fc[0].isalpha() else "#")
                clean_name = get_clean_rom_name(f.stem, self._opt("chk_tags_var", True))
                parts.append(clean_name + f.suffix)
                add_to_virtual_tree(v_root, str(f.absolute()), parts, False, favs)
                rom_name_map[get_fuzzy_title(f.stem)] = clean_name

        if hacks and os.path.isdir(hacks):
            self._add_hacks_to_tree(v_root, hacks, rom_exts, save_exts, rom_name_map, favs)

        for f in other_files:
            if source:
                try:
                    rel = os.path.relpath(str(f), source)
                    parts = rel.replace("\\", "/").split("/")
                    add_to_virtual_tree(v_root, str(f.absolute()), parts, False, favs)
                except ValueError:
                    pass

        if os_folder.lower() == "edgba":
            add_to_virtual_tree(v_root, "", [os_folder, "gamedata"], True, favs)
        else:
            add_to_virtual_tree(v_root, "", [os_folder, save_base], True, favs)
            add_to_virtual_tree(v_root, "", [os_folder, rtc_base], True, favs)

        all_saves = list(sav_files)
        if hacks and os.path.isdir(hacks):
            all_saves.extend(
                p for p in Path(hacks).rglob("*")
                if p.is_file() and not SyncEngine._is_excluded_source_path(p)
                and p.suffix.lower() in save_exts
            )

        for s in all_saves:
            self._place_save_in_tree(v_root, s, os_folder, save_base, rtc_base, rom_name_map, favs)

        return v_root, rom_name_map

    def _add_hacks_to_tree(  # pylint: disable=too-many-arguments,too-many-locals
        self, v_root, hacks, rom_exts, save_exts, rom_name_map, favs
    ):
        self.log_msg("Analyzing ROM Hacks...")
        hack_roms = [
            p for p in Path(hacks).rglob("*")
            if p.is_file() and not SyncEngine._is_excluded_source_path(p)
            and p.suffix.lower() in rom_exts
        ]
        if self._opt("chk_1g1r_var", False):
            hack_roms = self._filter_1g1r(hack_roms)
        hack_groups = get_series_groups(hack_roms) if self._opt("chk_series_var", True) else {}
        for f in hack_roms:
            group = hack_groups.get(str(f.absolute()), "")
            parts = ["[ROM Hacks]"]
            if group:
                parts.append(group)
            elif self._opt("chk_az_var", True):
                fc = get_clean_rom_name(f.stem)
                parts.append(fc[0].upper() if fc and fc[0].isalpha() else "#")
            clean_name = get_clean_rom_name(f.stem, self._opt("chk_tags_var", True))
            parts.append(clean_name + f.suffix)
            add_to_virtual_tree(v_root, str(f.absolute()), parts, False, favs)
            rom_name_map[get_fuzzy_title(f.stem)] = clean_name

        for p in Path(hacks).rglob("*"):
            if SyncEngine._is_excluded_source_path(p):
                continue
            if p.is_file() and p.suffix.lower() not in (ALL_ROM_EXTS | save_exts | {".zip"}):
                rel = os.path.relpath(str(p), hacks)
                hack_parts = ["[ROM Hacks]"] + rel.replace("\\", "/").split("/")
                add_to_virtual_tree(v_root, str(p.absolute()), hack_parts, False, favs)

    def _place_save_in_tree(  # pylint: disable=too-many-arguments
        self, v_root, s, os_folder, save_base, rtc_base, rom_name_map, favs
    ):
        final_ext = s.suffix
        matched_name = SyncEngine._fuzzy_match_rom(s.stem, rom_name_map)
        clean_base = s.stem
        if not matched_name:
            clean_base = str(_SAVE_PREFIX_RE.sub('', s.stem))
            if not clean_base:
                return
            matched_name = SyncEngine._fuzzy_match_rom(clean_base, rom_name_map)
        base_name = matched_name if matched_name else get_clean_rom_name(clean_base)
        final_save_name = SyncEngine._fav_prefixed(base_name + final_ext, favs)
        if os_folder.lower() == "edgba":
            rom_folder_name = SyncEngine._fav_prefixed(base_name + ".gba", favs)
            add_to_virtual_tree(
                v_root, str(s.absolute()),
                [os_folder, "gamedata", rom_folder_name, final_save_name], False, None
            )
        else:
            save_sub = rtc_base if final_ext.lower() == ".rtc" else save_base
            add_to_virtual_tree(
                v_root, str(s.absolute()), [os_folder, save_sub, final_save_name], False, None
            )

    def _run_bypass_mode(  # pylint: disable=too-many-arguments,too-many-nested-blocks
        self, source, hacks, dest, os_folder, save_base, rtc_base, rom_exts, save_exts
    ):
        self.log_msg("Reorganize is OFF — syncing source directly...")
        total = 0
        if source and os.path.isdir(source):
            total += sum(
                1 for p in Path(source).rglob("*")
                if p.is_file() and not SyncEngine._is_excluded_source_path(p)
            )
        if hacks and os.path.isdir(hacks):
            total += sum(
                1 for p in Path(hacks).rglob("*")
                if p.is_file() and not SyncEngine._is_excluded_source_path(p)
                and p.suffix.lower() in (rom_exts | save_exts)
            )
        self.prog_max = max(1, total)

        if source and os.path.isdir(source):
            self._mirror_copy(source, dest)

        if os_folder.lower() != "edgba":
            save_dirs = list(dict.fromkeys([save_base, rtc_base]))
            for sp in [os.path.join(dest, os_folder, d) for d in save_dirs]:
                if os.path.isdir(sp):
                    for sub in os.listdir(sp):
                        sub_path = os.path.join(sp, sub)
                        if os.path.isdir(sub_path):
                            if self.dry_run:
                                self.log_msg(
                                    f" -> [DRY RUN] Would remove invalid save subdirectory: {sub}"
                                )
                            else:
                                self.log_msg(f" -> Removing invalid save subdirectory: {sub}")
                                shutil.rmtree(sub_path, ignore_errors=True)

        if hacks and os.path.isdir(hacks):
            self._bypass_sync_hacks(
                hacks, dest, os_folder, save_base, rtc_base, rom_exts, save_exts
            )

    def _bypass_sync_hacks(  # pylint: disable=too-many-arguments,too-many-locals,too-many-branches,too-many-statements
        self, hacks, dest, os_folder, save_base, rtc_base, rom_exts, save_exts
    ):
        self.log_msg("Syncing ROM Hacks into '[ROM Hacks]' folder...")
        hacks_dest = os.path.join(dest, "[ROM Hacks]")
        if not self.dry_run:
            os.makedirs(hacks_dest, exist_ok=True)

        bypass_hack_roms = [
            p for p in Path(hacks).rglob("*")
            if p.is_file() and not SyncEngine._is_excluded_source_path(p)
            and p.suffix.lower() in rom_exts
        ]
        if self._opt("chk_1g1r_var", False):
            bypass_hack_roms = self._filter_1g1r(bypass_hack_roms)
        bypass_hack_groups = (
            get_series_groups(bypass_hack_roms) if self._opt("chk_series_var", True) else {}
        )
        bypass_rom_name_map: Dict[str, str] = {}

        for f in bypass_hack_roms:
            check_cancel(self)
            group = bypass_hack_groups.get(str(f.absolute()), "")
            dest_parts = []
            if group:
                dest_parts.append(group)
            elif self._opt("chk_az_var", True):
                fc = get_clean_rom_name(f.stem)
                dest_parts.append(fc[0].upper() if fc and fc[0].isalpha() else "#")
            clean_name = get_clean_rom_name(f.stem, self._opt("chk_tags_var", True))
            target_dir = hacks_dest
            for part in dest_parts:
                target_dir = os.path.join(target_dir, part)
            target_path = os.path.join(target_dir, clean_name + f.suffix)
            bypass_rom_name_map[get_fuzzy_title(f.stem)] = clean_name
            if os.path.exists(target_path):
                try:
                    s_stat = os.stat(str(f))
                    d_stat = os.stat(target_path)
                    if (
                        s_stat.st_size == d_stat.st_size
                        and mtimes_match(s_stat.st_mtime, d_stat.st_mtime)
                    ):
                        self.step_progress()
                        continue
                except OSError:
                    pass
            if self.dry_run:
                self.log_msg(f" -> [DRY RUN] Would copy hack: {clean_name + f.suffix}")
            else:
                os.makedirs(target_dir, exist_ok=True)
                _copy_verified(self, str(f), target_path)
            _stat_bump(self, "copied")
            try:
                _stat_bump(self, "bytes", os.path.getsize(str(f)))
            except OSError:
                pass
            self.step_progress()

        for p in Path(hacks).rglob("*"):
            check_cancel(self)
            if (
                p.is_file()
                and not SyncEngine._is_excluded_source_path(p)
                and p.suffix.lower() in save_exts
            ):
                matched_sav = SyncEngine._match_save_stem(p.stem, bypass_rom_name_map)
                clean_sav = str(_SAVE_PREFIX_RE.sub('', p.stem))
                final_sav_name = (
                    matched_sav if matched_sav else get_clean_rom_name(clean_sav)
                ) + p.suffix
                if os_folder.lower() == "edgba":
                    rom_folder_name = (
                        matched_sav if matched_sav else get_clean_rom_name(clean_sav)
                    ) + ".gba"
                    save_sub_dir = os.path.join(dest, os_folder, "gamedata", rom_folder_name)
                else:
                    save_sub_dir = os.path.join(
                        dest, os_folder,
                        rtc_base if p.suffix.lower() == ".rtc" else save_base
                    )
                if self.dry_run:
                    self.log_msg(f" -> [DRY RUN] Would place save: {final_sav_name}")
                else:
                    os.makedirs(save_sub_dir, exist_ok=True)
                    _copy_verified(self, str(p), os.path.join(save_sub_dir, final_sav_name))
                _stat_bump(self, "copied")
                try:
                    _stat_bump(self, "bytes", os.path.getsize(str(p)))
                except OSError:
                    pass
                self.step_progress()

    def _copy_gbcsys_payload(  # pylint: disable=too-many-locals,too-many-branches
        self, gbcsys, dest, os_folder
    ):
        if not (gbcsys and os.path.isdir(gbcsys)):
            return
        self.log_msg("Copying OS payload files...")
        target_os_dir = os.path.join(dest, os_folder)
        if not self.dry_run:
            os.makedirs(target_os_dir, exist_ok=True)
        os_names = OS_FOLDER_NAMES | {os_folder.lower()}
        payload_root = gbcsys
        try:
            entries = os.listdir(gbcsys)
            exact = next(
                (e for e in entries
                 if e.lower() == os_folder.lower() and os.path.isdir(os.path.join(gbcsys, e))),
                None,
            )
            if exact is not None:
                payload_root = os.path.join(gbcsys, exact)
            else:
                for entry in entries:
                    sub = os.path.join(gbcsys, entry)
                    if os.path.isdir(sub) and entry.lower() in os_names:
                        payload_root = sub
                        break
        except OSError:
            pass
        nested_os_dir = os.path.join(target_os_dir, os_folder)
        if os.path.isdir(nested_os_dir):
            if self.dry_run:
                self.log_msg(f" -> [DRY RUN] Would remove nested folder: {os_folder}/{os_folder}")
            else:
                shutil.rmtree(nested_os_dir, ignore_errors=True)
        for root, _, filenames in os.walk(payload_root):
            check_cancel(self)
            for f in filenames:
                if f.startswith("._") or f == ".DS_Store":
                    continue
                src_file = os.path.join(root, f)
                rel_path = os.path.relpath(src_file, payload_root)
                target_path = os.path.join(target_os_dir, rel_path)
                if os.path.exists(target_path):
                    try:
                        s_stat = os.stat(src_file)
                        d_stat = os.stat(target_path)
                        if (
                            s_stat.st_size == d_stat.st_size
                            and mtimes_match(s_stat.st_mtime, d_stat.st_mtime)
                        ):
                            continue
                    except OSError:
                        pass
                if self.dry_run:
                    self.log_msg(f" -> [DRY RUN] Would copy payload: {rel_path}")
                else:
                    os.makedirs(os.path.dirname(target_path), exist_ok=True)
                    _copy_verified(self, src_file, target_path)
                _stat_bump(self, "copied")
                try:
                    _stat_bump(self, "bytes", os.path.getsize(src_file))
                except OSError:
                    pass

    # ------------------------------------------------------------------ #
    # Main sync orchestrator                                                #
    # ------------------------------------------------------------------ #

    def run_sync(  # pylint: disable=too-many-arguments,too-many-locals,too-many-branches,too-many-statements
        self,
        source=None,
        hacks=None,
        gbcsys=None,
        dest=None,
        dat=None,
        options_snapshot=None,
        restore_snapshot=None,
    ):
        if options_snapshot is not None:
            self._options_cache = options_snapshot
        else:
            self._options_cache = {
                attr: bool(getattr(self, attr).get())
                for _key, attr, _default in self.OPTION_VARS
                if getattr(self, attr, None) is not None
            }

        if source is None:
            source = self.txt_source.get().strip()
        if hacks is None:
            hacks = self.txt_hacks.get().strip()
        if gbcsys is None:
            gbcsys = self.txt_gbcsys.get().strip()
        if dest is None:
            dest = self.txt_dest.get().strip()
        if dat is None:
            dat_widget = getattr(self, "txt_dat", None)
            dat = dat_widget.get().strip() if dat_widget else ""
        if restore_snapshot is None:
            snap_var = getattr(self, "restore_snapshot_var", None)
            restore_snapshot = snap_var.get() if snap_var is not None else ""

        self.dry_run = self._opt("chk_dryrun_var", False)
        self.verify_writes = self._opt("chk_verify_var", False)
        self._sync_running = True

        if not self._validate_inputs(source, hacks, dest):
            self._sync_running = False
            self.after(0, lambda: self.toggle_ui(True))
            return

        os_folder, save_base, rtc_base = self._detect_os_folder(dest)
        os_folder_upper = os_folder.upper()
        spec = CART_SPECS.get(os_folder_upper, CART_SPECS["EDGB"])
        rom_exts = set(spec["rom_exts"])
        save_exts = set(SAVE_EXTS)

        if not self._check_free_space(source, hacks, dest, rom_exts):
            self._sync_running = False
            self.after(0, lambda: self.toggle_ui(True))
            return

        self.after(0, lambda: self.toggle_ui(False))
        temp_unzip_dir = None
        temp_sd_dir = None
        created_backup_dir = None
        sync_ok = False
        self.stats = {
            "copied": 0, "moved": 0, "removed": 0,
            "renamed": 0, "archived": 0, "bytes": 0,
        }
        merged_name_map: Dict[str, str] = {}
        backup_root = SyncEngine._backup_root(source, hacks)
        try:
            if self.dry_run:
                self.log_msg("Starting DRY RUN — no changes will be made...")
            else:
                self.log_msg("Starting Python Sync...")
            self.prog_max = 1
            self.set_progress(0, 1)

            if self._opt("chk_backups_var", True) and os.path.isdir(dest):
                created_backup_dir = self.backup_saves(source, hacks, dest, os_folder)

            sd_catalog, temp_sd_dir = self._prepare_sd_catalog(dest, rom_exts)

            if self._opt("chk_reorganize_var", True):
                self.clean_sd(dest, os_folder)
                temp_unzip_dir = self._extract_zips(source, rom_exts)
            favs = self._load_favorites(source)

            system_groups, sav_files, other_files = self._scan_source_files(
                source, temp_unzip_dir, rom_exts, save_exts, os_folder_upper
            )

            if dat:
                self._verify_dat(dat, system_groups, backup_root=backup_root)

            persisted_name_map = SyncEngine._load_name_manifest(source, hacks)

            if self._opt("chk_reorganize_var", True):
                v_root, rom_name_map = self._build_reorganize_tree(
                    source, hacks, os_folder, save_base, rtc_base,
                    rom_exts, save_exts, system_groups, sav_files, other_files, favs
                )
                merged_name_map = SyncEngine._build_merged_name_map(
                    rom_name_map, persisted_name_map
                )

                def count_files(n):
                    c = sum(1 for ch in n.children if not ch.is_folder)
                    for ch in n.children:
                        if ch.is_folder:
                            c += count_files(ch)
                    return c

                self.prog_max = max(1, count_files(v_root))
                self.rename_sd_saves(dest, os_folder, save_base, rtc_base, merged_name_map, favs)
                self._handle_orphaned_saves(
                    dest, os_folder, save_base, rtc_base, merged_name_map, backup_root
                )
                self.copy_virtual_tree(
                    v_root, dest, sd_catalog,
                    self._opt("chk_folders_last_var", False), self._opt("chk_recent_var", False)
                )
            else:
                merged_name_map = persisted_name_map
                self._run_bypass_mode(
                    source, hacks, dest, os_folder, save_base, rtc_base, rom_exts, save_exts
                )

            self._copy_gbcsys_payload(gbcsys, dest, os_folder)

            if self._opt("chk_restore_var", False):
                restore_base = source if (source and os.path.isdir(source)) else hacks
                if restore_base and os.path.isdir(restore_base):
                    self.restore_saves(
                        restore_base,
                        dest,
                        os_folder,
                        exclude_snapshot=created_backup_dir,
                        snapshot_name=restore_snapshot,
                    )

            sync_ok = True
            if not self.dry_run:
                self._remove_sync_temp(dest, temp_sd_dir)
                self.mac_cleanup(dest)

            self._log_summary()

            if self.dry_run:
                self.log_msg("Dry run complete — no changes were made.")
                self.show_info("Dry Run", "Dry run complete! Check the log for planned changes.")
            else:
                self.log_msg("Sync Complete!")
                ejected = False
                if self._opt("chk_eject_var", False):
                    ejected = self.eject_sd(dest)
                if ejected:
                    self.show_info("Success", "Sync complete! SD card ejected — safe to remove.")
                else:
                    self.show_info("Success", "Sync complete! Safely eject your SD card.")

        except SyncCancelled:
            self.had_error = True
            self.log_msg("Sync cancelled by user.")
            self.show_info(
                "Cancelled",
                "Sync was cancelled. The SD card may be in a partial state"
                " — run a sync again to finish."
            )
        except Exception as e:  # pylint: disable=broad-exception-caught
            self.had_error = True
            self.log_msg(f"ERROR: {str(e)}")
            self.show_error("Error", str(e))
        finally:
            if temp_unzip_dir and os.path.exists(temp_unzip_dir):
                shutil.rmtree(temp_unzip_dir)
            if sync_ok and not self.dry_run:
                self._remove_sync_temp(dest, temp_sd_dir)
            elif temp_sd_dir and os.path.exists(temp_sd_dir):
                self.log_msg(
                    "Kept staged files in '.sync_temp' on the SD card —"
                    " they will be reused when you run the sync again."
                )
            if not self.dry_run and merged_name_map:
                self._save_name_manifest(source, hacks, merged_name_map)
            self._write_sync_report(source, hacks)
            self._sync_running = False
            if getattr(self, "_close_after_sync", False):
                self._close_after_sync = False
                self.after(0, self.on_close)
            else:
                self.after(0, lambda: self.toggle_ui(True))
                self.set_progress(0, 1)

    def _remove_sync_temp(self, dest, temp_sd_dir=None):
        """Remove .sync_temp from the SD card before ejecting so it never breaks EverDrive boot."""
        candidates = {os.path.join(dest, ".sync_temp")}
        if temp_sd_dir:
            candidates.add(temp_sd_dir)
        for path in candidates:
            if not path or not os.path.exists(path):
                continue
            for root, dirs, files in os.walk(path, topdown=False):
                for name in files:
                    fp = os.path.join(root, name)
                    try:
                        os.chmod(fp, 0o666)
                        os.remove(fp)
                    except OSError:
                        pass
                for name in dirs:
                    dp = os.path.join(root, name)
                    try:
                        os.rmdir(dp)
                    except OSError:
                        pass
            shutil.rmtree(path, ignore_errors=True)

    def _write_sync_report(self, source, hacks):
        """Persist the session log next to the save backups for post-sync auditing."""
        if getattr(self, "dry_run", False):
            return
        lines = getattr(self, "session_log", None)
        if not lines:
            return
        backup_root = SyncEngine._backup_root(source, hacks)
        if not backup_root:
            return
        try:
            os.makedirs(backup_root, exist_ok=True)
            with open(os.path.join(backup_root, "last_sync.log"), "w", encoding="utf-8") as f:
                f.write(
                    f"EverDrive Sync report — {datetime.now().isoformat(timespec='seconds')}\n\n"
                )
                f.write("\n".join(lines) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ #
    # Name manifest — persists fuzzy→clean mappings across syncs          #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _backup_root(source: str, hacks: str) -> Optional[str]:
        """Return the Saves_Backup directory to use, or None if neither path is valid."""
        for base in (source, hacks):
            if base and os.path.isdir(base):
                return os.path.join(base, "Saves_Backup")
        return None

    @staticmethod
    def _load_name_manifest(source: str, hacks: str) -> Dict[str, str]:
        """Load the persisted fuzzy→clean name map from the previous sync."""
        for base in (source, hacks):
            if not (base and os.path.isdir(base)):
                continue
            path = os.path.join(base, "Saves_Backup", "rom_name_map.json")
            if not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items()}
            except (json.JSONDecodeError, OSError):
                pass
        return {}

    @staticmethod
    def _build_merged_name_map(
        live_map: Dict[str, str], persisted_map: Dict[str, str]
    ) -> Dict[str, str]:
        """Merge live and persisted maps so saves survive clean-name changes."""
        live_clean_fuzzies: Dict[str, str] = {}
        for clean_name in live_map.values():
            live_clean_fuzzies[get_fuzzy_title(clean_name)] = clean_name

        merged: Dict[str, str] = {}
        merged.update(persisted_map)
        merged.update(live_clean_fuzzies)
        merged.update(live_map)

        live_word_sets: Dict[frozenset, str] = {}
        for k, v in live_map.items():
            words = frozenset(re.sub(r'[^\w\s]', '', k).split())
            if words:
                live_word_sets[words] = v
        for old_fuzzy in list(persisted_map.keys()):
            if old_fuzzy in live_map:
                continue
            old_words = frozenset(re.sub(r'[^\w\s]', '', old_fuzzy).split())
            if old_words and old_words in live_word_sets:
                merged[old_fuzzy] = live_word_sets[old_words]

        live_clean_names = set(live_map.values())
        return {k: v for k, v in merged.items() if v in live_clean_names}

    def _save_name_manifest(
        self, source: str, hacks: str, manifest: Dict[str, str]
    ) -> None:
        """Persist the merged fuzzy→clean name map for the next sync."""
        backup_root = SyncEngine._backup_root(source, hacks)
        if not backup_root:
            return
        try:
            os.makedirs(backup_root, exist_ok=True)
            with open(
                os.path.join(backup_root, "rom_name_map.json"), "w", encoding="utf-8"
            ) as f:
                json.dump(manifest, f, indent=2, sort_keys=True)
        except OSError:
            pass

    def _archive_orphan(self, path: str, backup_root: str) -> None:
        """Move an orphaned save (file, or GBA Pro gamedata folder) to the PC backup."""
        name = os.path.basename(path)
        if getattr(self, "dry_run", False):
            self.log_msg(f" -> [DRY RUN] Would archive orphaned save: {name}")
            _stat_bump(self, "archived")
            return
        orphan_dir = os.path.join(backup_root, "Orphaned")
        os.makedirs(orphan_dir, exist_ok=True)
        target = os.path.join(orphan_dir, name)
        base, ext = os.path.splitext(name)
        n = 1
        while os.path.exists(target):
            target = os.path.join(orphan_dir, f"{base} ({n}){ext}")
            n += 1
        try:
            shutil.move(path, target)
            self.log_msg(f" -> Archived orphaned save to PC: {name}")
            _stat_bump(self, "archived")
        except OSError as e:
            self.log_msg(f"Warning: could not archive orphaned save '{name}': {e}")

    def _handle_orphaned_saves(  # pylint: disable=too-many-arguments,too-many-locals
        self, dest: str, os_folder: str, save_base: str, rtc_base: str,
        merged_map: Dict[str, str], backup_root: Optional[str] = None
    ) -> None:
        """Warn about SD saves with no matching ROM; optionally archive them to the PC."""
        archive = self._opt("chk_orphans_var", False) and backup_root is not None

        def _handle(path, label):
            if archive:
                self._archive_orphan(path, backup_root)
            else:
                self.log_msg(
                    f"Warning: {label} has no matching ROM"
                    " — save may be orphaned (source ROM was renamed or removed)."
                )

        if os_folder.lower() == "edgba":
            gamedata = os.path.join(dest, os_folder, "gamedata")
            if not os.path.isdir(gamedata):
                return
            for folder in os.listdir(gamedata):
                full = os.path.join(gamedata, folder)
                if not (os.path.isdir(full) and folder.lower().endswith(".gba")):
                    continue
                stem = os.path.splitext(folder)[0]
                if SyncEngine._match_save_stem(stem, merged_map) is None:
                    _handle(full, f"save folder '{folder}'")
        else:
            save_dirs = list(dict.fromkeys([save_base, rtc_base]))
            for save_dir in save_dirs:
                sp = os.path.join(dest, os_folder, save_dir)
                if not os.path.isdir(sp):
                    continue
                for f in os.listdir(sp):
                    if not os.path.isfile(os.path.join(sp, f)):
                        continue
                    stem = os.path.splitext(f)[0]
                    if SyncEngine._match_save_stem(stem, merged_map) is None:
                        _handle(os.path.join(sp, f), f"save '{f}'")

    def _verify_dat(  # pylint: disable=too-many-locals
        self, dat_path: str, system_groups: dict, backup_root: Optional[str] = None
    ) -> None:
        """Verify source ROM CRC32s against a No-Intro (Logiqx XML) DAT file."""
        if not os.path.isfile(dat_path):
            self.log_msg(f"Warning: DAT file not found: {dat_path}")
            return
        try:
            dat_index = load_dat_index(dat_path)
        except (OSError, ValueError) as e:
            self.log_msg(f"Warning: could not read DAT file: {e}")
            return
        all_roms = [f for files in system_groups.values() for f in files]
        if not all_roms:
            return
        cache_path = os.path.join(backup_root, "crc_cache.json") if backup_root else None
        crc_cache = load_crc_cache(cache_path) if cache_path else None
        cache_stats: Dict[str, int] = {"hits": 0, "misses": 0}
        self.log_msg(
            f"Verifying {len(all_roms)} ROMs against DAT ({len(dat_index)} entries)..."
        )
        verified, unknown, dups = verify_files_against_dat(
            all_roms,
            dat_index,
            on_file=lambda _f: check_cancel(self),
            crc_cache=crc_cache,
            cache_stats=cache_stats,
        )
        if cache_path and crc_cache is not None and not getattr(self, "dry_run", False):
            save_crc_cache(cache_path, crc_cache)
        for f, crc in unknown:
            suffix = f" (CRC {crc})" if crc else ""
            self.log_msg(
                f"DAT: no match for '{f.name}'{suffix} — file may be modified or renamed."
            )
        for f, first in dups:
            self.log_msg(f"DAT: duplicate content — '{f.name}' is identical to '{first.name}'.")
        cache_note = f" ({cache_stats['hits']} cached)" if cache_stats["hits"] else ""
        self.log_msg(
            f"DAT check: {len(verified)}/{len(all_roms)} verified{cache_note},"
            f" {len(unknown)} unknown, {len(dups)} duplicates."
        )

    def _log_summary(self) -> None:
        s = getattr(self, "stats", None)
        if not s:
            return
        prefix = "[DRY RUN] Planned totals" if getattr(self, "dry_run", False) else "Summary"
        parts = [
            f"{s.get('copied', 0)} copied ({s.get('bytes', 0) / 1_000_000:.1f} MB)",
            f"{s.get('moved', 0)} moved",
            f"{s.get('removed', 0)} removed",
            f"{s.get('renamed', 0)} renamed",
        ]
        if s.get("archived"):
            parts.append(f"{s['archived']} orphaned saves archived")
        self.log_msg(f"{prefix}: " + ", ".join(parts) + ".")

    def eject_sd(self, dest) -> bool:
        sysname = platform.system()
        try:
            if sysname == "Darwin":
                real = os.path.realpath(dest)
                if real.startswith("/Volumes/") and len(real.split("/")) > 2:
                    volume = "/Volumes/" + real.split("/")[2]
                    self.log_msg(f"Ejecting {volume}...")
                    result = subprocess.run(
                        ["diskutil", "eject", volume],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        check=False
                    )
                    if result.returncode == 0:
                        self.log_msg("SD card ejected.")
                        return True
                self.log_msg("Warning: Could not eject automatically — eject manually.")
            elif sysname == "Linux":
                subprocess.run(["sync"], check=False)
                self.log_msg("Filesystem buffers flushed — unmount/eject the card manually.")
            elif sysname == "Windows":
                drive = os.path.splitdrive(dest)[0]
                if drive and re.fullmatch(r"[A-Za-z]:", drive):
                    self.log_msg(f"Ejecting drive {drive}...")
                    ps_cmd = [
                        "powershell", "-NoProfile", "-Command",
                        f"$sh = New-Object -ComObject Shell.Application; "
                        f"$item = $sh.Namespace(17).ParseName('{drive}'); "
                        f"if ($item) {{ $item.InvokeVerb('Eject'); write-output 'success' }} "
                        f"else {{ throw 'Drive not found' }}"
                    ]
                    result = subprocess.run(ps_cmd, capture_output=True, text=True, check=True)
                    if "success" in result.stdout.lower():
                        self.log_msg("SD card ejected.")
                        return True
                self.log_msg("Warning: Could not eject automatically — eject manually.")
            else:
                self.log_msg("Auto-eject is not supported on this platform — eject manually.")
        except Exception as e:  # pylint: disable=broad-exception-caught
            self.log_msg(f"Warning: Eject failed — eject manually. ({e})")
        return False
