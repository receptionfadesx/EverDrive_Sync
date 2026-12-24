"""Sync ROMs and save files to EverDrive SD cards.

This module is a thin entry-point shim. All logic lives in the ``everdrive``
package; names are re-exported here so existing ``from sync_everdrive import``
statements continue to work. ``SyncApp`` is lazy-loaded so CLI invocations do
not require ``tkinter`` / ``customtkinter``.
"""
import sys

from everdrive import (  # noqa: F401  # pylint: disable=unused-import
    ALL_ROM_EXTS, CONFIG_FILE, SAVE_EXTS, BACKUP_SNAPSHOT_RE,
    CART_SPECS, OS_FOLDER_NAMES, SYSTEM_FOLDERS, SyncEngine, detect_sd_cards,
    SyncCancelled, check_cancel, mtimes_match,
    catalog_pop_match, catalog_discard_path, files_content_match,
    list_backup_snapshots, prune_backups,
    get_clean_rom_name, get_fuzzy_title,
    get_best_region_games, get_series_groups, KNOWN_SERIES, sanitize_fat32,
    VirtualNode, add_to_virtual_tree,
    load_dat_index, load_crc_cache, save_crc_cache,
    file_crc32, verify_files_against_dat,
    HeadlessApp, run_cli, build_arg_parser,
)


def __getattr__(name):
    if name == "SyncApp":
        from everdrive.sync_app import SyncApp  # pylint: disable=import-outside-toplevel
        return SyncApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        if sys.platform == "win32" and (getattr(sys, "frozen", False) or sys.stdout is None):
            import ctypes
            import msvcrt
            kernel32 = ctypes.windll.kernel32
            h_out = kernel32.GetStdHandle(-11)
            if h_out and h_out != -1:
                try:
                    fd = msvcrt.open_osfhandle(h_out, 0)
                    sys.stdout = open(fd, "w", encoding="utf-8", closefd=False)  # pylint: disable=consider-using-with
                except OSError:
                    pass
            h_err = kernel32.GetStdHandle(-12)
            if h_err and h_err != -1:
                try:
                    fd = msvcrt.open_osfhandle(h_err, 0)
                    sys.stderr = open(fd, "w", encoding="utf-8", closefd=False)  # pylint: disable=consider-using-with
                except OSError:
                    pass
            if sys.stdout is None or getattr(sys.stdout, "closed", False):
                if kernel32.AttachConsole(-1):
                    try:
                        sys.stdout = open("CONOUT$", "w", encoding="utf-8")  # pylint: disable=consider-using-with
                        sys.stderr = open("CONOUT$", "w", encoding="utf-8")  # pylint: disable=consider-using-with
                        if sys.stdin is None:
                            sys.stdin = open("CONIN$", "r", encoding="utf-8")  # pylint: disable=consider-using-with
                    except OSError:
                        pass
        sys.exit(run_cli())
    from everdrive.sync_app import SyncApp as _SyncApp
    app = _SyncApp()
    app.mainloop()
