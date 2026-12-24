"""EverDrive sync package (lazy-loads GUI so CLI/engine stay tkinter-free)."""
from .constants import ALL_ROM_EXTS, BACKUP_SNAPSHOT_RE, CONFIG_FILE, SAVE_EXTS
from .dat_check import (
    file_crc32, load_crc_cache, load_dat_index, save_crc_cache,
    verify_files_against_dat,
)
from .engine import CART_SPECS, OS_FOLDER_NAMES, SYSTEM_FOLDERS, SyncEngine, detect_sd_cards
from .headless import HeadlessApp, build_arg_parser, run_cli
from .profiles import (
    DEFAULT_PROFILE_NAME, blank_profile, get_profile, load_config_file,
    normalize_config, profile_names, rename_profile, save_config_file,
    unique_profile_name,
)
from .rom_utils import (
    KNOWN_SERIES, get_best_region_games, get_clean_rom_name, get_fuzzy_title,
    get_series_groups, sanitize_fat32,
)
from .utils import (
    SyncCancelled, catalog_discard_path, catalog_pop_match, check_cancel,
    files_content_match, list_backup_snapshots, mtimes_match, prune_backups,
)
from .virtual_tree import VirtualNode, add_to_virtual_tree


def __getattr__(name):
    if name == "SyncApp":
        from .sync_app import SyncApp  # pylint: disable=import-outside-toplevel
        return SyncApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ALL_ROM_EXTS", "CONFIG_FILE", "SAVE_EXTS", "BACKUP_SNAPSHOT_RE",
    "CART_SPECS", "OS_FOLDER_NAMES", "SYSTEM_FOLDERS", "SyncEngine", "detect_sd_cards",
    "DEFAULT_PROFILE_NAME", "blank_profile", "normalize_config",
    "load_config_file", "save_config_file", "profile_names", "get_profile",
    "unique_profile_name", "rename_profile",
    "SyncCancelled", "check_cancel", "mtimes_match",
    "catalog_pop_match", "catalog_discard_path", "files_content_match",
    "list_backup_snapshots", "prune_backups",
    "get_clean_rom_name", "get_fuzzy_title",
    "get_best_region_games", "get_series_groups", "KNOWN_SERIES",
    "sanitize_fat32",
    "VirtualNode", "add_to_virtual_tree",
    "load_dat_index", "load_crc_cache", "save_crc_cache",
    "file_crc32", "verify_files_against_dat",
    "SyncApp",  # pylint: disable=undefined-all-variable
    "HeadlessApp", "run_cli", "build_arg_parser",
]
