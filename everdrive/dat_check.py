"""No-Intro DAT verification — match ROM files by CRC32 against a Logiqx XML DAT."""
import json
import os
import zlib
import xml.etree.ElementTree as ET

from .utils import write_json_atomic


def load_dat_index(dat_path):
    """Parse a Logiqx XML DAT file. Returns {crc32_hex_lower: rom_name}."""
    with open(dat_path, "rb") as f:
        if b"<!ENTITY" in f.read(65536).upper():
            raise ValueError("DAT/XML files with custom ENTITY declarations are not allowed.")
    try:
        tree = ET.parse(dat_path)
    except ET.ParseError as e:
        raise ValueError(f"Not a valid DAT/XML file: {e}") from e
    index = {}
    for rom in tree.getroot().iter("rom"):
        crc = (rom.get("crc") or "").strip().lower()
        if crc:
            index[crc.zfill(8)] = rom.get("name") or ""
    return index


def load_crc_cache(cache_path):
    """Load persisted CRC32 cache from JSON; returns {} on missing/corrupt file."""
    if not cache_path or not os.path.exists(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    cleaned = {}
    for path, entry in data.items():
        if (
            isinstance(path, str)
            and isinstance(entry, dict)
            and isinstance(entry.get("size"), int)
            and isinstance(entry.get("mtime_ns"), int)
            and isinstance(entry.get("crc"), str)
        ):
            cleaned[path] = {
                "size": entry["size"],
                "mtime_ns": entry["mtime_ns"],
                "crc": entry["crc"],
            }
    return cleaned


def save_crc_cache(cache_path, cache):
    """Write CRC32 cache atomically. Returns True on success, False otherwise."""
    if not cache_path:
        return False
    return write_json_atomic(cache_path, cache, sort_keys=True)


def file_crc32(path, chunk_size=1 << 20):
    """CRC32 of a file, streamed; returns 8-char lowercase hex."""
    crc = 0
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk_size), b""):
            crc = zlib.crc32(block, crc)
    return f"{crc & 0xFFFFFFFF:08x}"


def _resolve_crc(path_str, crc_cache, cache_stats):
    """Return a file's CRC32, reusing *crc_cache* when size and mtime_ns match."""
    if crc_cache is None:
        return file_crc32(path_str)
    stat = os.stat(path_str)
    key = os.path.abspath(path_str)
    entry = crc_cache.get(key)
    if (
        isinstance(entry, dict)
        and entry.get("size") == stat.st_size
        and entry.get("mtime_ns") == stat.st_mtime_ns
        and isinstance(entry.get("crc"), str)
    ):
        if cache_stats is not None:
            cache_stats["hits"] = cache_stats.get("hits", 0) + 1
        return entry["crc"]
    crc = file_crc32(path_str)
    crc_cache[key] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "crc": crc}
    if cache_stats is not None:
        cache_stats["misses"] = cache_stats.get("misses", 0) + 1
    return crc


def verify_files_against_dat(files, dat_index, on_file=None, crc_cache=None, cache_stats=None):
    """Check each file's CRC32 against the DAT index.

    Returns (verified, unknown, duplicates):
      verified   — files whose CRC is in the DAT
      unknown    — (file, crc_or_None) pairs not in the DAT (None = unreadable)
      duplicates — (file, first_file) pairs with identical content
    """
    verified, unknown, duplicates = [], [], []
    seen = {}
    for f in files:
        if on_file:
            on_file(f)
        try:
            crc = _resolve_crc(str(f), crc_cache, cache_stats)
        except OSError:
            unknown.append((f, None))
            continue
        if crc in seen:
            duplicates.append((f, seen[crc]))
        else:
            seen[crc] = f
        if crc in dat_index:
            verified.append(f)
        else:
            unknown.append((f, crc))
    return verified, unknown, duplicates
