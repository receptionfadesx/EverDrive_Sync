"""ROM name normalisation, region filtering, and series grouping."""
# pylint: disable=too-many-branches,too-many-statements,too-many-locals
import re
import unicodedata
import itertools
from pathlib import Path


# Characters FAT32 cannot store in filenames (plus control chars)
_FAT32_INVALID_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_fat32(name):
    """Make a file/folder name safe for FAT32 SD cards.

    Source filesystems (ext4, APFS) allow characters like ':' and '?' that
    FAT32 rejects, which would make the copy fail mid-sync."""
    cleaned = name.replace(':', ' -')
    cleaned = _FAT32_INVALID_RE.sub('-', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().rstrip('. ')
    return cleaned if cleaned else "_"


def get_clean_rom_name(base_name, preserve_tags=False):
    """Normalize a ROM base filename into a FAT32-safe display name."""
    clean = base_name
    suffix = ""
    if (
        re.search(r'(?i)\b(Hack|Translation|Patched)\b', clean)
        and not re.search(r'(?i)\[Hack\]', clean)
    ):
        suffix = " [Hack]"

    if not preserve_tags:
        clean = re.sub(r'\s*\([^)]+\)\s*', ' ', clean)
        clean = re.sub(r'\s*\[[^\]]+\]\s*', ' ', clean)

    # Strip accents
    clean_ascii = unicodedata.normalize('NFKD', clean).encode('ascii', 'ignore').decode('ascii')
    if clean_ascii.strip():
        clean = clean_ascii

    clean = sanitize_fat32(clean)
    clean = re.sub(r'_+', ' ', clean)
    clean = re.sub(r'\s+', ' ', clean).strip()

    match = re.match(r'(?i)^The\s+(.+)$', clean)
    if match:
        rest = match.group(1)
        if preserve_tags:
            tag_match = re.search(r'\s+(\([^)]*\)|\[[^\]]*\])', rest)
            if tag_match:
                clean = rest[:tag_match.start()] + ", The" + rest[tag_match.start():]
            else:
                clean = rest + ", The"
        else:
            clean = rest + ", The"

    final = (clean + suffix).strip()
    return sanitize_fat32(final) if final else sanitize_fat32(base_name)


def get_fuzzy_title(base_name):
    """Return a lowercased, tag-stripped title key for fuzzy ROM/save matching."""
    t = re.sub(r'^!+\s*', '', base_name)
    t = re.sub(r'\s*\([^)]+\)\s*', ' ', t)
    t = re.sub(r'\s*\[[^\]]+\]\s*', ' ', t)
    t = re.sub(r'[-_]', ' ', t)
    t = re.sub(r'\s+', ' ', t)
    return t.strip().lower()


def get_best_region_games(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    files, usa=True, world=True, eur=True, jpn=True,
    exclude_betas=False, exclude_unlicensed=False,
):
    """Select the single best ROM per title using region, revision, and status priority."""
    best_games = []
    grouped = {}

    for f in files:
        name = f.stem
        if exclude_betas and re.search(r'(?i)\((Beta|Proto|Demo|Sample)\b', name):
            continue
        if exclude_unlicensed and re.search(r'(?i)\((Unl|Pirate|Aftermarket)\b', name):
            continue
        clean = get_clean_rom_name(name)
        if clean not in grouped:
            grouped[clean] = []
        grouped[clean].append(f)

    for clean, group in grouped.items():
        best_game = None
        best_score = 9999

        for f in group:
            name = f.stem
            score = 500

            if re.search(r'\([^)]*\bUSA\b', name):
                if usa:
                    score = 100
                else:
                    continue
            elif re.search(r'\([^)]*\bWorld\b', name):
                if world:
                    score = 200
                else:
                    continue
            elif re.search(r'\([^)]*\bEurope\b', name):
                if eur:
                    score = 300
                else:
                    continue
            elif re.search(r'\([^)]*\bJapan\b', name):
                if jpn:
                    score = 800
                else:
                    continue
            else:
                score = 500

            if re.search(r'(?i)\((Beta|Proto|Demo|Sample|Unl)\b', name):
                score += 50

            rev_match = re.search(r'\(Rev ([0-9]+|[A-Z]+)\)', name)
            if rev_match:
                rev = rev_match.group(1)
                if rev.isdigit():
                    score -= min(int(rev), 20)
                elif len(rev) == 1 and rev.isalpha():
                    score -= min(ord(rev) - ord('A') + 1, 20)
                else:
                    score -= 2

            if re.search(r'(?i)Bugfix', name):
                score -= 5
            elif re.search(r'(?i)Hack', name):
                score -= 4

            if score < best_score:
                best_score = score
                best_game = f

        if best_game:
            best_games.append(best_game)

    return best_games


KNOWN_SERIES = [
    "Pokemon", "Mario", "Zelda", "Donkey Kong", "Wario", "Mega Man",
    "Castlevania", "Bomberman", "Final Fantasy", "Dragon Quest",
    "Kirby", "Tetris", "Metroid", "Street Fighter", "Mortal Kombat",
    "Tomb Raider", "Resident Evil", "Tony Hawk", "Pac-Man", "Crash Bandicoot",
    "Rayman", "Harvest Moon", "Star Wars", "Disney", "Batman", "Spider-Man",
    "X-Men", "Yu-Gi-Oh", "Harry Potter", "Ninja Turtles", "Contra",
    "Metal Gear", "Ghosts 'n Goblins", "Gex", "Earthworm Jim", "Bionic Commando",
    "Double Dragon", "Game & Watch", "R-Type", "Sonic", "Shantae", "Metal Slug",
    "Medabots", "Digimon", "Monster Rancher", "Micro Machines", "SimCity",
    "Chrono", "Fire Emblem", "F-Zero", "Star Fox", "Gradius",
    "Streets of Rage", "Shinobi", "Phantasy Star", "Golden Axe",
    "Shining Force", "Ninja Gaiden", "Punch-Out",
]


def get_series_groups(files):
    """Map absolute ROM paths to a franchise or shared-prefix series folder name."""
    mapping = {str(f.absolute()): "" for f in files}
    if len(files) < 2:
        return mapping

    assigned = set()
    for f in files:
        clean = get_clean_rom_name(f.stem)
        for k in KNOWN_SERIES:
            if re.search(rf'(?i)\b{re.escape(k)}\b', clean):
                mapping[str(f.absolute())] = k
                assigned.add(str(f.absolute()))
                break

    unassigned = [f for f in files if str(f.absolute()) not in assigned]
    if len(unassigned) < 2:
        return mapping

    file_info = []
    for f in unassigned:
        if not isinstance(f, Path):
            continue
        n = re.sub(r'\s*[:-].*', '', get_clean_rom_name(f.stem))
        w = [word for word in re.split(r'[\s_]+', n) if word.strip()]
        file_info.append((f, str(f.absolute()), w))

    buckets = {}
    for f, abs_path, w in file_info:
        if len(w) >= 2:
            key = (w[0].lower(), w[1].lower())
            buckets.setdefault(key, []).append((abs_path, w))

    prefix_files = {}
    for bucket in buckets.values():
        if len(bucket) < 2:
            continue
        for (abs1, w1), (abs2, w2) in itertools.combinations(bucket, 2):
            lcp = []
            for k in range(min(len(w1), len(w2))):
                if w1[k].lower() == w2[k].lower():
                    lcp.append(w1[k])
                else:
                    break

            if len(lcp) >= 2:
                prefix = " ".join(lcp)
                if prefix not in prefix_files:
                    prefix_files[prefix] = set()
                prefix_files[prefix].add(abs1)
                prefix_files[prefix].add(abs2)

    valid = [(p, len(p.split(" ")), f_set) for p, f_set in prefix_files.items()]
    sorted_pref = sorted(valid, key=lambda x: (x[1], -len(x[2])))

    for p, _words, f_set in sorted_pref:
        un = [f for f in f_set if f not in assigned]
        if len(un) >= 3:
            for f in un:
                mapping[str(f)] = p
                assigned.add(str(f))

    return mapping
