"""Headless (CLI) adapter — lets the sync engine run without tkinter/customtkinter."""
# pylint: disable=missing-function-docstring,too-many-positional-arguments
# pylint: disable=too-many-instance-attributes
import argparse
import threading

from .constants import CONFIG_FILE
from .engine import SyncEngine, detect_sd_cards
from .profiles import (
    DEFAULT_PROFILE_NAME, blank_profile, get_profile, load_config_file, profile_names,
)
from .utils import list_backup_snapshots


class _StaticVar:
    """Minimal stand-in for a tkinter StringVar/BooleanVar."""

    def __init__(self, value=None):
        self._value = value

    def get(self):
        return self._value

    def set(self, v):
        self._value = v


class _StaticEntry:
    """Minimal stand-in for a tkinter Entry widget."""

    def __init__(self, value=""):
        self._value = value

    def get(self):
        return self._value

    def insert(self, _index, value):
        self._value = value

    def delete(self, _first, _last=None):
        self._value = ""


class _NullProgress:
    """No-op progress bar stand-in."""

    def set(self, _value):
        pass

    def get(self):
        return 0.0

    def configure(self, **_kwargs):
        pass


class HeadlessApp(SyncEngine):
    """CLI-friendly SyncEngine subclass that requires no tkinter installation."""

    def __init__(  # pylint: disable=too-many-locals,too-many-statements
        self, args: argparse.Namespace, config: dict = None
    ):
        self.cancel_event = threading.Event()
        self.session_log = []
        self.prog_max = 1
        self.dry_run = False
        self.had_error = False
        self._auto_yes = getattr(args, "yes", False)

        # Optionally seed paths/options from a saved GUI profile; explicit CLI
        # flags always win. --profile picks one by name, --use-saved-config
        # takes whichever profile the GUI last had active.
        cfg: dict = {}
        wanted = getattr(args, "profile", None)
        if wanted or getattr(args, "use_saved_config", False):
            if config is None:
                config = load_config_file(CONFIG_FILE)
            cfg = get_profile(config, wanted) or blank_profile()
            self.active_profile = (
                wanted
                or config.get("ActiveProfile")
                or getattr(self, "active_profile", DEFAULT_PROFILE_NAME)
            )
        cfg_opts = cfg.get("Options") if isinstance(cfg.get("Options"), dict) else {}

        def opt(key, default):
            return bool(cfg_opts.get(key, default))

        def resolve(arg_attr, key, default):
            val = getattr(args, arg_attr, None)
            if val is not None:
                return bool(val)
            return opt(key, default)

        source = args.source or cfg.get("Source") or ""
        hacks = args.hacks or cfg.get("Hacks") or ""
        gbcsys = getattr(args, "gbcsys", "") or cfg.get("GbcSysPayload") or ""
        dest = args.dest or cfg.get("Dest") or ""
        dat = getattr(args, "dat", "") or cfg.get("DatFile") or ""

        # Path entries
        self.txt_source = _StaticEntry(source)
        self.txt_hacks = _StaticEntry(hacks)
        self.txt_gbcsys = _StaticEntry(gbcsys)
        self.txt_dest = _StaticEntry(dest)
        self.txt_dat = _StaticEntry(dat)

        # Reorganise / structure
        self.chk_reorganize_var = _StaticVar(resolve("reorg", "Reorganize", True))
        self.chk_type_var = _StaticVar(resolve("type_folders", "TypeFolders", True))
        self.chk_series_var = _StaticVar(resolve("series", "SeriesFolders", True))
        self.chk_az_var = _StaticVar(resolve("az", "AZFolders", True))

        # 1G1R filter
        self.chk_1g1r_var = _StaticVar(resolve("one_game_one_rom", "OneGameOneRom", False))
        self.chk_usa_var = _StaticVar(resolve("usa", "RegionUSA", True))
        self.chk_world_var = _StaticVar(resolve("world", "RegionWorld", True))
        self.chk_eur_var = _StaticVar(resolve("europe", "RegionEurope", True))
        self.chk_jpn_var = _StaticVar(resolve("japan", "RegionJapan", True))
        self.chk_exclude_betas_var = _StaticVar(resolve("exclude_betas", "ExcludeBetas", False))
        self.chk_exclude_unl_var = _StaticVar(
            resolve("exclude_unlicensed", "ExcludeUnlicensed", False)
        )

        # Misc options
        restore_snap = (getattr(args, "restore_snapshot", None) or "").strip()
        restore_flag = getattr(args, "restore", None)
        if restore_snap and restore_flag is None:
            restore_enabled = True
        else:
            restore_enabled = resolve("restore", "Restore", False)

        self.chk_zip_var = _StaticVar(resolve("extract_zips", "ExtractZips", False))
        self.chk_tags_var = _StaticVar(resolve("tags", "KeepTags", True))
        self.chk_backups_var = _StaticVar(resolve("backup", "Backups", True))
        self.chk_restore_var = _StaticVar(restore_enabled)
        self.restore_snapshot_var = _StaticVar(restore_snap or "Latest")
        self.chk_folders_last_var = _StaticVar(resolve("folders_last", "FoldersLast", False))
        self.chk_recent_var = _StaticVar(resolve("sort_recent", "SortRecent", False))
        self.chk_fav_var = _StaticVar(resolve("favorites", "Favorites", False))
        self.chk_eject_var = _StaticVar(resolve("eject", "Eject", False))
        self.chk_verify_var = _StaticVar(resolve("verify", "VerifyWrites", False))
        self.chk_orphans_var = _StaticVar(resolve("archive_orphans", "ArchiveOrphans", False))
        # Deliberately NOT read from saved config: a leftover GUI dry-run
        # toggle silently turning every scripted sync into a no-op is worse
        # than requiring the explicit flag.
        self.chk_dryrun_var = _StaticVar(getattr(args, "dry_run", False))

        self.progress_bar = _NullProgress()

        self.config_data = {
            "Source": source, "Hacks": hacks, "GbcSysPayload": gbcsys,
            "Dest": dest, "DatFile": dat, "Options": dict(cfg_opts),
        }

    def ask_okcancel(self, _title, msg):
        if self._auto_yes:
            print(f"PROMPT (auto-yes): {msg}")
            return True
        answer = input(f"{msg} [y/N]: ").strip().lower()
        return answer in ("y", "yes")


def build_arg_parser() -> argparse.ArgumentParser:  # pylint: disable=too-many-statements
    parser = argparse.ArgumentParser(
        prog="everdrive-sync",
        description="Sync ROM library to an EverDrive SD card.",
    )
    parser.add_argument("--source", help="Source ROM library folder")
    parser.add_argument("--hacks", help="ROM Hacks folder")
    parser.add_argument("--gbcsys", help="EverDrive OS payload folder")
    parser.add_argument("--dest",
                        help="SD card destination path (required unless a profile"
                             " supplies it, see --use-saved-config / --profile)")
    parser.add_argument("--dat", help="No-Intro DAT file to verify ROM checksums against")
    parser.add_argument("--use-saved-config", action="store_true",
                        help="Load paths and options from the profile the GUI last used;"
                             " explicit flags override (--dry-run is never loaded"
                             " from config)")
    parser.add_argument("--profile", metavar="NAME",
                        help="Load a saved profile by name (e.g. --profile N64);"
                             " explicit flags still override its values")
    parser.add_argument("--list-profiles", action="store_true",
                        help="List saved profiles and exit")
    parser.add_argument("--detect-sd", action="store_true",
                        help="Detect mounted EverDrive SD cards and exit")
    parser.add_argument("--list-snapshots", action="store_true",
                        help="List saved backup snapshots and exit")
    parser.add_argument("--reorg", dest="reorg", action="store_true", default=None,
                        help="Enable auto-reorganise")
    parser.add_argument("--no-reorg", dest="reorg", action="store_false", default=None,
                        help="Disable auto-reorganise")
    parser.add_argument("--type", dest="type_folders", action="store_true", default=None,
                        help="Separate systems into type folders (GB/GBA/N64/SNES/NES/MD)")
    parser.add_argument("--no-type", dest="type_folders", action="store_false", default=None,
                        help="Don't separate systems into type folders")
    parser.add_argument("--series", dest="series", action="store_true", default=None,
                        help="Enable automatic series folders")
    parser.add_argument("--no-series", dest="series", action="store_false", default=None,
                        help="Disable automatic series folders")
    parser.add_argument("--1g1r", dest="one_game_one_rom", action="store_true", default=None,
                        help="Apply 1G1R region filter")
    parser.add_argument("--no-1g1r", dest="one_game_one_rom", action="store_false", default=None,
                        help="Disable 1G1R region filter")
    parser.add_argument("--usa", dest="usa", action="store_true", default=None,
                        help="1G1R: include USA region")
    parser.add_argument("--no-usa", dest="usa", action="store_false", default=None,
                        help="1G1R: exclude USA region")
    parser.add_argument("--world", dest="world", action="store_true", default=None,
                        help="1G1R: include World region")
    parser.add_argument("--no-world", dest="world", action="store_false", default=None,
                        help="1G1R: exclude World region")
    parser.add_argument("--europe", dest="europe", action="store_true", default=None,
                        help="1G1R: include Europe region")
    parser.add_argument("--no-europe", dest="europe", action="store_false", default=None,
                        help="1G1R: exclude Europe region")
    parser.add_argument("--japan", dest="japan", action="store_true", default=None,
                        help="1G1R: include Japan region")
    parser.add_argument("--no-japan", dest="japan", action="store_false", default=None,
                        help="1G1R: exclude Japan region")
    parser.add_argument(
        "--exclude-betas", dest="exclude_betas", action="store_true", default=None,
        help="1G1R: exclude Beta/Proto/Demo/Sample builds",
    )
    parser.add_argument(
        "--no-exclude-betas", dest="exclude_betas", action="store_false", default=None,
        help="1G1R: allow Beta/Proto/Demo/Sample builds",
    )
    parser.add_argument(
        "--exclude-unlicensed", dest="exclude_unlicensed", action="store_true", default=None,
        help="1G1R: exclude Unl/Pirate/Aftermarket builds",
    )
    parser.add_argument(
        "--no-exclude-unlicensed", dest="exclude_unlicensed", action="store_false", default=None,
        help="1G1R: allow Unl/Pirate/Aftermarket builds",
    )
    parser.add_argument("--extract-zips", dest="extract_zips", action="store_true", default=None,
                        help="Extract zip archives")
    parser.add_argument(
        "--no-extract-zips", dest="extract_zips", action="store_false", default=None,
        help="Don't extract zip archives",
    )
    parser.add_argument("--tags", dest="tags", action="store_true", default=None,
                        help="Keep No-Intro tags like (USA) in ROM names")
    parser.add_argument("--no-tags", dest="tags", action="store_false", default=None,
                        help="Strip No-Intro tags like (USA) from ROM names")
    parser.add_argument("--backup", dest="backup", action="store_true", default=None,
                        help="Enable save backup")
    parser.add_argument("--no-backup", dest="backup", action="store_false", default=None,
                        help="Skip save backup")
    parser.add_argument("--az", dest="az", action="store_true", default=None,
                        help="Enable A-Z sub-folders")
    parser.add_argument("--no-az", dest="az", action="store_false", default=None,
                        help="Disable A-Z sub-folders")
    parser.add_argument("--folders-last", dest="folders_last", action="store_true", default=None,
                        help="Sort folders after game files in each menu")
    parser.add_argument(
        "--no-folders-last", dest="folders_last", action="store_false", default=None,
        help="Sort folders before game files in each menu",
    )
    parser.add_argument("--sort-recent", dest="sort_recent", action="store_true", default=None,
                        help="Sort hack/recent folders by date added instead of name")
    parser.add_argument("--no-sort-recent", dest="sort_recent", action="store_false", default=None,
                        help="Sort hack/recent folders by name")
    parser.add_argument("--favorites", dest="favorites", action="store_true", default=None,
                        help="Prefix games listed in favorites.txt with '!'")
    parser.add_argument("--no-favorites", dest="favorites", action="store_false", default=None,
                        help="Disable favorites prefixing")
    parser.add_argument("--verify", dest="verify", action="store_true", default=None,
                        help="Verify every file written to the SD card (slower, safer)")
    parser.add_argument("--no-verify", dest="verify", action="store_false", default=None,
                        help="Skip read-back verification of written files")
    parser.add_argument(
        "--archive-orphans", dest="archive_orphans", action="store_true", default=None,
        help="Move orphaned SD saves into the PC backup instead of warning",
    )
    parser.add_argument(
        "--no-archive-orphans", dest="archive_orphans", action="store_false", default=None,
        help="Warn about orphaned SD saves without archiving them",
    )
    parser.add_argument("--restore", dest="restore", action="store_true", default=None,
                        help="Restore saves from PC to SD")
    parser.add_argument("--no-restore", dest="restore", action="store_false", default=None,
                        help="Don't restore saves from PC to SD")
    parser.add_argument(
        "--restore-snapshot", metavar="NAME", default=None,
        help="Restore saves from a specific backup snapshot (implies --restore unless"
             " --no-restore is set)",
    )
    parser.add_argument("--eject", dest="eject", action="store_true", default=None,
                        help="Eject SD card after sync")
    parser.add_argument("--no-eject", dest="eject", action="store_false", default=None,
                        help="Don't eject SD card after sync")
    parser.add_argument("--dry-run", action="store_true", help="Preview only — no changes made")
    parser.add_argument("--yes", "-y", action="store_true", help="Auto-confirm prompts")
    return parser


def _print_profiles(config: dict) -> None:
    active = config.get("ActiveProfile")
    print("Saved profiles:")
    for name in profile_names(config):
        profile = config["Profiles"][name]
        marker = "*" if name == active else " "
        print(f" {marker} {name}")
        print(f"     source: {profile.get('Source') or '(unset)'}")
        print(f"     dest:   {profile.get('Dest') or '(unset)'}")
    print("\n(* = profile the GUI last used, i.e. what --use-saved-config picks)")


def _print_detected_cards() -> None:
    cards = detect_sd_cards()
    if not cards:
        print("No mounted EverDrive SD cards detected.")
        return
    print("Detected EverDrive SD cards:")
    for mount, os_dir, label in cards:
        print(f"  {mount}  [{os_dir}]  {label}")


def _print_snapshots(source: str, hacks: str) -> None:
    backup_root = SyncEngine._backup_root(source, hacks)  # pylint: disable=protected-access
    if not backup_root:
        print("No valid source or hacks folder supplied to look up backups.")
        return
    snaps = list_backup_snapshots(backup_root)
    if not snaps:
        print(f"No backup snapshots found in {backup_root}.")
        return
    print(f"Backup snapshots in {backup_root} (newest first):")
    for name in reversed(snaps):
        print(f"  {name}")


def run_cli(argv=None) -> int:
    """Run the sync in CLI/headless mode. Returns 0 on success, 1 on error."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    config = load_config_file(CONFIG_FILE)
    if args.list_profiles:
        _print_profiles(config)
        return 0
    if args.detect_sd:
        _print_detected_cards()
        return 0
    if args.profile and args.profile not in config["Profiles"]:
        parser.error(
            f"unknown profile {args.profile!r}; saved profiles: "
            + ", ".join(profile_names(config)))
    headless_app = HeadlessApp(args, config)
    if args.list_snapshots:
        _print_snapshots(
            headless_app.txt_source.get().strip(),
            headless_app.txt_hacks.get().strip(),
        )
        return 0
    if args.profile or args.use_saved_config:
        print(f"Using profile: {headless_app.active_profile}")
    if not headless_app.txt_dest.get().strip():
        parser.error("--dest is required (or save a Dest in a GUI profile and pass"
                     " --use-saved-config / --profile NAME)")
    try:
        headless_app.run_sync()
    except KeyboardInterrupt:
        headless_app.log_msg("\nSync cancelled by user (Ctrl+C).")
        return 130
    return 1 if getattr(headless_app, "had_error", False) else 0
