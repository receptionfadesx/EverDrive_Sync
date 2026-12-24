# Sync Tool for EverDrive (GB/GBA/64)

<p align="center">
  <img src="assets/app_logo.png" width="600" alt="EverDrive Sync Logo">
</p>

*Disclaimer: This is an unofficial community tool and is not associated with, endorsed by, or affiliated with Krikzz or the official EverDrive brand in any way.*

**⚠️ WARNING: USE AT YOUR OWN RISK. It is highly recommended to test this tool using a secondary or backup SD card first before modifying your primary library.**

A comprehensive, power-user cross-platform GUI utility built in Python for managing, organizing, and syncing legally backed-up Game Boy, Game Boy Color, Game Boy Advance, Nintendo 64, SNES, NES, and Sega Genesis / Master System / Game Gear / 32X ROMs to EverDrive & FXPAK flash cartridges (including `EDGB`, `GBOS`, `GBCSYS`, `ED64`, `GBASYS`, `EDGBA`, `sd2snes`, `SPED`, `EDN8`, and `MEGA`). 

<img src="assets/Screenshot.png" width="400" alt="EverDrive Sync Tool GUI">

EverDrive cartridges often exhibit specific quirks such as requiring FAT32 alphabetical directory sorting, and strict folder structures for save files and OS files (e.g., `GBCSYS`, `EDGB`, `ED64`, `GBASYS`, `EDGBA`). This script automates the tedious process of formatting, organizing ROMs into series or A-Z folders, standardizing filenames, and ensuring your precious save files remain intact and correctly linked.

## Features

- **Intuitive GUI**: Easy-to-use graphical interface built directly in Python via `customtkinter`. Configures your source, destination, and sync options without needing to touch the command line.
- **Multi-System Profiles**: Keep a saved profile per system or per card (e.g. `Game Boy`, `GBA`, `N64`) — each remembers its own Source, ROM Hacks, GBCSYS, SD card, DAT file *and* every checkbox. Pick a profile from the dropdown instead of re-typing folders each time you swap cards, and drive the same profiles from the CLI with `--profile N64`.
- **Hardware-Compliant Copying**: Copies files strictly in alphabetical order to ensure menus sort correctly on the EverDrive hardware (which relies on FAT32 write-order).
- **Smart Sync**: Intelligently updates your SD card by moving existing ROMs/saves locally and only copying new files, drastically speeding up the sync process compared to a full wipe and copy. 
- **Force Full Copy**: Wipes the SD card and rewrites everything cleanly to fix stubborn alphabetical sorting issues on the flash cart. Protects crucial system folders (e.g., `GBCSYS`, `EDGB`) from being deleted.
- **Auto-Reorganization & Series Grouping**: 
  - **Auto-Reorganize**: Master toggle to place files onto the SD card in proper alphabetical order.
  - **System Type Folders**: Sub-option to separate games into distinct `GB` and `GBC` folders.
  - **Series Folders**: Sub-option to automatically identify known franchise titles (e.g., *Pokemon*, *Zelda*, *Mario*) and dynamically cluster similarly named games.
  - **A-Z Folders**: Sub-option to subdivide loose/remaining games into `A-Z` alphabetical folders to prevent directory limits and slow loading.
- **Advanced Sorting Options (DriveSort-inspired)**:
  - **Folders Last**: Checkbox to group your game files at the top of the menu and push system/sub-folders to the bottom.
  - **Recent Additions**: Checkbox to sort generated folders (like `[ROM Hacks]` or `[New Additions]`) by *Date Added* descending, instead of alphabetical, guaranteeing newly downloaded hacks show up first.
  - **Favorites Prefixing**: Automatically detects a `favorites.txt` in your Source folder. If found, it prefixes the filenames of any matching games with `!` so they get physically forced to the very top of the root SD card menu.
- **1G1R (1 Game 1 ROM) Filter**: Filters large "No-Intro" sets down to just one version per game, favoring regions in a customizable priority (USA > World > Europe > Japan), preferring newer revisions, bugfixes, and translation hacks over original base ROMs, and offering optional **Exclude Betas/Protos/Demos** and **Exclude Unlicensed/Pirate** toggles.
- **ROM Naming Sanitizer**:
  - Un-nests trailing suffixes. Restructures titles like *"The Legend of Zelda"* to *"Legend of Zelda, The"* for perfect alphabetical sorting.
  - Cleans up cluttered No-Intro tags such as `(Rev A)`, `(USA, Europe)`, and `[!]`.
  - Normalizes accents (e.g., *Pokémon* -> *Pokemon*) to guarantee reliable matching and filesystem safety.
  - Replaces characters FAT32 can't store (`: ? * " < > |` etc.) so files named on macOS/Linux always copy cleanly to the SD card.
- **Integrated `.zip` Extraction**: Can seamlessly extract `.gb` or `.gbc` ROMs directly from `.zip` archives during the sync process.
- **Dedicated ROM Hacks Support**: Treat ROM hacks as first-class citizens. Keeps them properly sorted with their own saves without clashing with base games.
- **Save File & RTC Management**:
  - Automatically backs up `.sav`, `.srm`, `.rtc`, `.fla`, `.eep`, `.sra`, and `.snap` files from your SD card to your PC before making drastic changes. Perfectly preserves original extensions.
  - **Timestamped backup snapshots**: Each sync creates a new dated snapshot under `Saves_Backup/` (the 5 most recent are kept), so a single bad sync can never destroy your only backup. Restores always use the newest snapshot.
  - Restores saves perfectly, matching them to dynamically renamed ROMs.
  - Routes save files into the correct hardware directory (e.g., `GBCSYS/SAVE`, `EDGB/SAVE`, `ED64/SAVE`, or GBA Pro's nested `edgba/gamedata` structure).
  - **Auto-renames existing saves on the SD card** to guarantee they match new ROM naming conventions (with safety guards protecting titles like *"Save the World"* or *"GBA Explorer"* from incorrect prefix stripping).
- **Dry Run Mode**: Preview exactly what a sync would copy, move, rename, or delete — without touching a single file. Perfect for a first run on a new SD card.
- **Free-Space Pre-Flight**: Refuses to start a sync the SD card can't hold, instead of failing halfway through with a full card.
- **Verify Writes**: Optional read-back verification of every file written to the SD card — catches silent corruption from failing or counterfeit cards.
- **Orphaned Save Handling**: Warns about saves whose ROM no longer exists; optionally archives them into the PC backup (`Saves_Backup/Orphaned/`) instead of leaving them stranded on the card.
- **SD Card Auto-Detect**: Click **Detect** next to the SD Card field (or run `--detect-sd`) to automatically locate mounted EverDrive/FXPAK cards across Windows, macOS, and Linux.
- **Restore Snapshot Picker**: Choose a specific timestamped snapshot from the GUI dropdown next to **Restore saves** (or pass `--restore-snapshot NAME` / `--list-snapshots` on the CLI), instead of always restoring the newest one.
- **No-Intro DAT Verification (with CRC Cache)**: Point the tool at a Logiqx `.dat` file and every source ROM's CRC32 is checked against it during the sync — modified, corrupt, or duplicate ROMs are called out in the log. Computed CRCs are cached in `Saves_Backup/crc_cache.json` by `(size, mtime)` so subsequent syncs skip re-hashing unchanged ROMs.
- **Open Backup & Last Log**: Quick-action buttons open `Saves_Backup/` or `Saves_Backup/last_sync.log` directly in your OS file manager or text viewer.
- **End-of-Sync Summary**: One closing line with totals — files copied (and MB written), moved, removed, renamed — so big syncs can be sanity-checked at a glance.
- **Cancel Button**: Safely stop a running sync after the current file finishes, instead of yanking the card mid-write.
- **True Headless CLI Mode**: Run syncs from the command line or scripts without `tkinter`/`customtkinter` installed — `python sync_everdrive.py --source ~/ROMs --dest /Volumes/EVERDRIVE --yes` (see `--help` for all options, including `--dry-run`, `--detect-sd`, `--list-snapshots`, and `--restore-snapshot`).
- **Auto-Eject**: Optionally eject the SD card automatically after a successful sync (macOS & Windows; flushes filesystem buffers on Linux).
- **Sync Reports**: Every real sync writes its full log to `Saves_Backup/last_sync.log` so you can audit what was changed afterwards (dry runs write nothing, not even the log).

### 🌟 1:1 PowerShell Legacy Parity
The Python logic engine has undergone a massive audit and is now **100% feature complete and 1:1 with the original advanced PowerShell script**. This includes edge cases like:
- Translating the `Hacks` folder cleanly into `[ROM Hacks]` with `1G1R`, Series sorting, and A-Z subdividing applied.
- Automatically routing extracted `.sav` / `.rtc` files from source and placing them directly into your EverDrive's OS save folders during sync.
- A fully robust **bypass mode** when *Auto-Reorganize* is unchecked.
- Passing through non-ROM files (readmes, images etc) gracefully from source to SD.

## Requirements

- **OS**: Windows, macOS, or Linux
- **Hardware**: Krikzz EverDrive-GB X7 (or compatible flash cartridge)

## Download (Recommended)

Pre-built executables for **Windows, macOS, and Linux** are available on the [**GitHub Releases page**](https://github.com/receptionfadesx/EverDrive_Sync/releases/latest).

1. Download the `.zip` for your OS from the latest release.
2. Extract and double-click the executable to launch the GUI — no Python or installation required!

> **macOS note:** On first launch, right-click the app → **Open** to bypass the Gatekeeper security warning (the app is unsigned).

## Quick Start (Build From Source)

If you prefer to build the executable yourself:
1. Ensure Python is installed.
2. Run the build script for your OS (`build_windows.bat`, `build_macos.sh`, or `build_linux.sh`).
3. The standalone executable will be generated in the `dist/` directory.

Then:
1. **Choose Source**: Select the folder containing your Game Boy and Game Boy Color ROMs.
2. **Choose SD Card**: Select the directory of your EverDrive SD card.
3. **Select Options**: Check the boxes matching your desired library configuration (e.g., 1G1R filtering, auto-sorting).
4. **Start Sync**: Click the green "Start Sync" button and let the script handle the heavy lifting!

> **Note:** The script will automatically save your selected paths and options to `~/.everdrive_sync_config.json` for your next session.

### Profiles (one per system / SD card)

If you own more than one EverDrive, use the **Profile** row at the top of the window instead of editing paths every time you swap cards:

- **Dropdown**: switch profiles. The profile you were on is saved first, then the new one's paths and checkboxes are loaded — nothing carries over between profiles.
- **New**: start a fresh profile (blank paths, default options). Name it after the system or card, e.g. `Game Boy`, `GBA`, `N64`.
- **Copy**: duplicate the current profile — handy for a second card that should keep the same options.
- **Rename** / **Delete**: manage the list. Deleting only removes saved settings; nothing on your SD card or PC is touched, and the last remaining profile can't be deleted.

All profiles live in the same `~/.everdrive_sync_config.json`, along with which one was last active. Upgrading from an older version is automatic: your existing paths and options become a profile named `Default` on first launch.

## Quick Start (Python Source)

Alternatively, if you prefer to run the script via Python directly:
1. Ensure you have Python installed.
2. Install the required packages: `pip install -r requirements.txt`
3. Run the script: `python sync_everdrive.py`

### Headless / CLI usage

Passing any argument skips the GUI and runs the sync directly — useful for scripting:

```bash
# Preview what a sync would do, without changing anything
python sync_everdrive.py --source ~/ROMs --dest /Volumes/EVERDRIVE --dry-run --yes

# Full sync, then eject the card
python sync_everdrive.py --source ~/ROMs --dest /Volumes/EVERDRIVE --eject --yes

# Reuse the paths and options you saved in the GUI (flags still override)
python sync_everdrive.py --use-saved-config --yes

# Run a specific saved profile — no need to repeat its folders
python sync_everdrive.py --profile N64 --yes

# See which profiles exist (the active one is marked with *)
python sync_everdrive.py --list-profiles

# Verify writes and check ROMs against a No-Intro DAT
python sync_everdrive.py --source ~/ROMs --dest /Volumes/EVERDRIVE --verify --dat ~/no-intro_gbc.dat --yes
```

Run `python sync_everdrive.py --help` for the full list of options (every GUI checkbox has a CLI flag).

## Legacy PowerShell version
The original PowerShell `.ps1` script is still available in the `legacy_cli/` directory for Windows power users who prefer it.

## Save Restorations

If you accidentally wipe your EverDrive or want to restore states from a previous sync, the script maintains your files in a local `Saves_Backup` directory in your Source ROM folder. Check the **Restore saves from PC (Saves_Backup) to SD card** checkbox on the GUI to safely push these back to the required system folders when you perform a sync.
## Legal & Trademarks

- **EverDrive** and **Krikzz** are trademarks of **Krikzz (EverDrive.me)**. 
- **Nintendo**, **Game Boy**, **Game Boy Color**, and related console names are trademarks of **Nintendo of America Inc.**
- **Pokémon** and related characters are trademarks of **Nintendo**, **Creatures Inc.**, and **Game Freak**.
- **Konami**, **Contra**, **Castlevania**, and **Metal Gear** are trademarks of **Konami Digital Entertainment**.
- **Capcom**, **Mega Man**, **Resident Evil**, **Street Fighter**, and **Ghosts 'n Goblins** are trademarks of **Capcom Co., Ltd.**
- **Square Enix**, **Final Fantasy**, and **Dragon Quest** are trademarks of **Square Enix Holdings Co., Ltd.**
- **Sega** and **Sonic the Hedgehog** are trademarks of **Sega Corporation**.
- **Bandai Namco**, **Digimon**, and **Pac-Man** are trademarks of **Bandai Namco Entertainment**.
- **Disney** is a trademark of **Disney Enterprises, Inc.**
- **Marvel**, **X-Men**, and **Spider-Man** are trademarks of **Marvel Characters, Inc.**
- **DC Comics** and **Batman** are trademarks of **DC Comics**.
- **Warner Bros** and **Harry Potter** are trademarks of **Warner Bros. Ent.**
- **Shantae** is a trademark of **WayForward Technologies, Inc.**
- **Metal Slug** is a trademark of **SNK Corporation**.
- All other game titles, series names, and characters mentioned in this project are the property of their respective trademark and copyright holders.

This project is an **unofficial community tool** and is not affiliated with, endorsed by, or supported by any of the aforementioned companies. It is intended for use with legally obtained backups of software the user owns. The developers of this tool do not condone or encourage software piracy.
