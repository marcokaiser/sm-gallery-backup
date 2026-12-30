"""Macht aus SmugMug-Namen Datei- und Ordnernamen, die auf Mac, Windows und Linux gelten."""
import re
import unicodedata
from collections import Counter

_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)
_MAX_BYTES = 180
_PHOTO_EXT = {"JPG": (".jpg", ".jpeg", ".jpe"), "PNG": (".png",), "GIF": (".gif",)}


def split_ext(name):
    stem, dot, ext = name.rpartition(".")
    if dot and stem and 0 < len(ext) <= 10 and " " not in ext:
        return stem, "." + ext
    return name, ""


def clean(name, is_file=False):
    name = unicodedata.normalize("NFC", str(name or ""))
    name = _FORBIDDEN.sub("_", name).strip().rstrip(". ")
    if not name:
        name = "Ohne Namen"
    if _RESERVED.match(name):
        name = "_" + name
    stem, ext = split_ext(name) if is_file else (name, "")
    room = _MAX_BYTES - len(ext.encode())
    if len(stem.encode()) > room:
        stem = stem.encode()[:room].decode(errors="ignore").rstrip(". ")
    return stem + ext


def add_suffix(name, suffix, is_file=False):
    stem, ext = split_ext(name) if is_file else (name, "")
    return f"{stem} ({suffix}){ext}"


def photo_name(filename, key, fmt, is_video):
    """Dateiname eines Bildes. Ergänzt die Endung, wenn SmugMug das Format gewandelt hat."""
    fmt = (fmt or "").upper()
    if not filename:
        return clean(f"{key}.{(fmt or ('mp4' if is_video else 'jpg')).lower()}", True)
    name = clean(filename, True)
    expected = _PHOTO_EXT.get(fmt)
    if expected and not is_video and split_ext(name)[1].lower() not in expected:
        name += expected[0]
    return name


def unique(entries, is_file=False):
    """entries: Liste aus (Name, Schlüssel). Gleiche Namen bekommen alle ihren Schlüssel angehängt.

    So hängt der Name nie von der Reihenfolge ab, und kein Bild überschreibt ein anderes.
    """
    counts = Counter(name.casefold() for name, _ in entries)
    result, used = [], set()
    for name, key in entries:
        if counts[name.casefold()] > 1:
            name = add_suffix(name, clean(key), is_file)
        candidate, n = name, 2
        while candidate.casefold() in used:
            candidate, n = add_suffix(name, n, is_file), n + 1
        used.add(candidate.casefold())
        result.append(candidate)
    return result
