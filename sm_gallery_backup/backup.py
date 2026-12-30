"""Liest die Struktur der Site und lädt die Originale in passende Ordner."""
import errno
import hashlib
import http.client
import json
import os
import re
import shutil
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import paths
from .api import ApiError, AuthError, ConnectionLost, Stopped, link

SCAN_WORKERS = 4
DOWNLOAD_WORKERS = 4
FILE_ATTEMPTS = 3
MAX_LOST = 8  # so viele Dateien ohne Verbindung in Folge, dann Abbruch
CHUNK = 256 * 1024
MANIFEST = ".sm-gallery-backup.jsonl"
OLD_MANIFEST = ".smugmug-backup.jsonl"  # Name vor der Umbenennung der App
_PART = re.compile(r"^\.[\w-]+-\d+\.part$")
_FATAL_ERRNO = {errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EIO, errno.ENODEV, errno.ENXIO}


@dataclass
class Image:
    key: str
    name: str
    uri: str = ""
    size: int = 0
    md5: str = ""
    video: bool = False
    download_uri: str = ""
    sizes_uri: str = ""
    largest_video_uri: str = ""


@dataclass
class Album:
    id: str
    name: str
    path: str
    uri: str
    images: list = field(default_factory=list)
    scanned: bool = False
    error: str = ""
    done: int = 0
    failed: int = 0


class NoOriginal(Exception):
    pass


class Fatal(Exception):
    """Weiterarbeiten hat keinen Sinn, etwa bei voller Platte."""


def md5_of(path):
    digest = hashlib.md5()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


# --- Struktur lesen ----------------------------------------------------------


def scan(client, on_albums):
    """Liest erst den Ordnerbaum und dann die Bildlisten. on_albums meldet jede gefundene Galerie."""
    user = client.get("/api/v2!authuser")["User"]
    root = link(user, "Node")
    if not root:
        raise ApiError("Das Konto liefert keine Ordnerstruktur.")
    albums = []

    def walk(uri, prefix):
        nodes = [
            n for n in client.items(uri + "!children", "Node") if n.get("Type") in ("Folder", "Album")
        ]
        names = paths.unique([(paths.clean(n.get("Name")), n["NodeID"]) for n in nodes])
        for node, name in zip(nodes, names):
            path = f"{prefix}/{name}" if prefix else name
            if node["Type"] == "Folder":
                walk(node["Uri"], path)
                continue
            uri_ = link(node, "Album")
            album = Album(node["NodeID"], node.get("Name") or name, path, uri_ or "")
            if not uri_:
                album.error = "SmugMug nennt keine Adresse für diese Galerie."
            albums.append(album)
            on_albums(albums)

    walk(root, "")

    def read(album):
        if not album.uri:
            return
        try:
            album.images = _images(client.items(album.uri + "!images", "AlbumImage"))
            album.scanned = True
        except AuthError:
            raise
        except ApiError as e:
            album.error = str(e)

    with ThreadPoolExecutor(SCAN_WORKERS) as pool:
        futures = [pool.submit(read, a) for a in albums]
        try:
            for f in futures:
                f.result()
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return albums


def _images(raw):
    images = []
    for r in raw:
        video = bool(r.get("IsVideo"))
        images.append(Image(
            key=r["ImageKey"],
            name=paths.photo_name(r.get("FileName"), r["ImageKey"], r.get("Format"), video),
            uri=r.get("ArchivedUri") or "",
            size=int(r.get("ArchivedSize") or 0),
            md5=(r.get("ArchivedMD5") or "").lower(),
            video=video,
            download_uri=link(r, "ImageDownload") or "",
            sizes_uri=link(r, "ImageSizeDetails") or "",
            largest_video_uri=link(r, "LargestVideo") or "",
        ))
    for image, name in zip(images, paths.unique([(i.name, i.key) for i in images], True)):
        image.name = name
    return images


# --- Protokoll fertiger Dateien ------------------------------------------------


class Manifest:
    """Eine JSON-Zeile je fertiger Datei. Übersteht Abstürze mitten im Schreiben."""

    def __init__(self, target):
        self.path = os.path.join(target, MANIFEST)
        self.lock = threading.Lock()
        self.entries = {}
        self.copies = {}
        text = ""
        old = os.path.join(target, OLD_MANIFEST)
        if os.path.exists(old) and not os.path.exists(self.path):
            os.rename(old, self.path)
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        for line in text.splitlines():
            try:
                entry = json.loads(line)
                self._index(entry)
            except (ValueError, KeyError, TypeError):
                continue
        self.file = open(self.path, "a", encoding="utf-8")
        if text and not text.endswith("\n"):
            self.file.write("\n")

    def _index(self, entry):
        self.entries[entry["album"], entry["image"]] = entry
        if entry["remote_md5"] and entry["remote_md5"] == entry["md5"]:
            self.copies.setdefault((entry["image"], entry["md5"]), {})[entry["path"]] = True

    def get(self, album, image):
        return self.entries.get((album.id, image.key))

    def copies_of(self, image):
        with self.lock:
            return list(self.copies.get((image.key, image.md5), ())) if image.md5 else []

    def add(self, album, image, rel, size, md5, note=""):
        entry = {"album": album.id, "image": image.key, "path": rel, "size": size,
                 "md5": md5, "remote_md5": image.md5, "note": note}
        with self.lock:
            self._index(entry)
            self.file.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.file.flush()

    def close(self):
        self.file.close()


# --- Herunterladen -------------------------------------------------------------


class Downloader:
    def __init__(self, client, target, videos_fallback=False, on_event=None):
        self.client = client
        self.target = target
        self.videos_fallback = videos_fallback
        self.on_event = on_event or (lambda *a, **k: None)
        self.fatal = None
        self.lost = 0

    def run(self, albums):
        os.makedirs(self.target, exist_ok=True)
        self.manifest = Manifest(self.target)
        jobs = iter([(a, i) for a in albums for i in a.images])
        lock = threading.Lock()

        def work():
            while not self.client.stop.is_set():
                with lock:
                    job = next(jobs, None)
                if job is None:
                    return
                try:
                    self._one(*job)
                except Stopped:
                    return
                except Exception as e:
                    self.fatal = self.fatal or e
                    self.client.stop.set()

        try:
            for album in albums:
                folder = self._folder(album)
                for name in os.listdir(folder):
                    if _PART.match(name):  # Rest eines hart beendeten Laufs
                        os.remove(os.path.join(folder, name))
            threads = [threading.Thread(target=work, daemon=True) for _ in range(DOWNLOAD_WORKERS)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            self.manifest.close()
        if self.fatal:
            raise self.fatal

    def _folder(self, album):
        if not os.path.isdir(self.target):
            raise Fatal("Der Zielordner ist nicht mehr erreichbar.")
        folder = os.path.join(self.target, *album.path.split("/"))
        os.makedirs(folder, exist_ok=True)
        return folder

    def _one(self, album, image):
        received = [0]

        def count(n):
            received[0] += n
            self.on_event("bytes", album, image, n)

        try:
            for attempt in range(FILE_ATTEMPTS):
                try:
                    outcome, note = self._fetch(album, image, count, last=attempt == FILE_ATTEMPTS - 1)
                    break
                except _Retry as e:
                    self.on_event("bytes", album, image, -received[0])
                    received[0] = 0
                    if attempt == FILE_ATTEMPTS - 1:
                        raise ApiError(str(e))
                    self.client.pause(2 ** attempt)
            self.lost = 0
            self.on_event(outcome, album, image, note)
        except Stopped:
            self.on_event("bytes", album, image, -received[0])
            raise
        except NoOriginal as e:
            self.on_event("missing", album, image, str(e))
        except (AuthError, Fatal):
            raise
        except ApiError as e:
            self.lost = self.lost + 1 if isinstance(e, ConnectionLost) else 0
            if self.lost >= MAX_LOST:
                raise Fatal("SmugMug ist nicht erreichbar. Prüfe die Internetverbindung und starte den Download erneut.")
            self.on_event("bytes", album, image, -received[0])
            self.on_event("failed", album, image, str(e))
        except OSError as e:
            if e.errno in _FATAL_ERRNO or not os.path.isdir(self.target):
                raise Fatal(f"Schreiben in den Zielordner ist gescheitert: {e.strerror or e}.")
            self.on_event("bytes", album, image, -received[0])
            self.on_event("failed", album, image, f"Datei ließ sich nicht schreiben: {e.strerror or e}.")
        except Exception as e:  # Eine einzelne Datei darf nie den ganzen Lauf beenden.
            traceback.print_exc()
            self.on_event("bytes", album, image, -received[0])
            self.on_event("failed", album, image, f"Unerwarteter Fehler: {type(e).__name__}: {e}")

    def _fetch(self, album, image, count, last):
        folder = self._folder(album)
        final = os.path.join(folder, image.name)
        rel = f"{album.path}/{image.name}"
        known = self.manifest.get(album, image)
        # Ersatzfassungen von Videos tragen eine zusätzliche Endung.
        if known and known["remote_md5"] == image.md5 and (
                known["path"] == rel or known["path"].startswith(rel + ".")):
            path = os.path.join(self.target, *known["path"].split("/"))
            if os.path.isfile(path) and os.path.getsize(path) == known["size"]:
                return "skipped", known.get("note", "")
        if os.path.isfile(final):
            size = os.path.getsize(final)
            if image.md5 and size == image.size and md5_of(final) == image.md5:
                self.manifest.add(album, image, rel, size, image.md5)
                return "skipped", ""

        part = os.path.join(folder, f".{image.key}-{threading.get_ident()}.part")
        try:
            if self._copy_local(image, part):
                self._place(part, final)
                self.manifest.add(album, image, rel, os.path.getsize(final), image.md5)
                return "copied", ""
            size, md5, substitute, ext = self._download(image, part, count)
            note = ""
            if substitute:
                note = "Kein Original vorhanden. Größte Videofassung geladen."
                if ext and ext.lower() != paths.split_ext(image.name)[1].lower():
                    final = os.path.join(folder, image.name + ext)
                    rel += ext
            elif image.md5 and md5 != image.md5:
                if not last:
                    raise _Retry("Die Prüfsumme stimmt nicht.")
                note = "Datei vollständig geladen, aber die Prüfsumme weicht von SmugMugs Angabe ab."
            self._place(part, final, md5)
            self.manifest.add(album, image, rel, size, md5, note)
            return ("warned" if note else "loaded"), note
        finally:
            if os.path.exists(part):
                os.remove(part)

    def _copy_local(self, image, part):
        """Dasselbe Bild in mehreren Galerien wird nur einmal übertragen."""
        for rel in self.manifest.copies_of(image):
            source = os.path.join(self.target, *rel.split("/"))
            if os.path.isfile(source):
                shutil.copyfile(source, part)
                if md5_of(part) == image.md5:
                    return True
        return False

    @staticmethod
    def _place(part, final, md5=None):
        """Verschiebt die fertige Datei an ihren Platz. Eine abweichende alte Datei bleibt erhalten."""
        if os.path.exists(final):
            if md5_of(final) != (md5 or md5_of(part)):
                folder, name = os.path.split(final)
                n = 1
                while os.path.exists(old := os.path.join(
                        folder, paths.add_suffix(name, f"frühere Fassung {n}", True))):
                    n += 1
                os.rename(final, old)
        os.replace(part, final)

    def _sources(self, image):
        """Mögliche Adressen des Originals. Alle nach der ersten werden erst bei Bedarf abgefragt."""
        if image.uri:
            yield image.uri, False
        if image.download_uri:
            data = self._lookup(image.download_uri, "ImageDownload")
            if data.get("Url") and data["Url"] != image.uri:
                yield data["Url"], False
        if image.sizes_uri:
            sizes = self._lookup(image.sizes_uri, "ImageSizeDetails")
            data = sizes.get("ImageSizeOriginal") or {}
            if data.get("Url") and not data.get("Watermarked"):
                yield data["Url"], False
        if image.video and self.videos_fallback and image.largest_video_uri:
            data = self._lookup(image.largest_video_uri, "LargestVideo")
            if data.get("Url"):
                yield data["Url"], True

    def _lookup(self, uri, kind):
        try:
            return self.client.get(uri).get(kind) or {}
        except ApiError as e:
            if e.status in (400, 403, 404):
                return {}
            raise

    def _download(self, image, part, count):
        reason = "SmugMug stellt für diese Datei kein Original bereit."
        denied = None
        for url, substitute in self._sources(image):
            response = None
            for signed in (True, False):
                try:
                    response = self.client.open(url, signed=signed)
                    break
                except ApiError as e:
                    if e.status not in (400, 401, 403, 404, 410):
                        raise
                    denied = e
            if response is None:
                continue
            with response:
                kind = response.headers.get_content_type()
                if kind.startswith("text/") or kind == "application/json":
                    raise _Retry("SmugMug hat statt der Datei eine Textseite geschickt.")
                if image.video and kind.startswith("image/"):
                    reason = "SmugMug liefert für dieses Video nur ein Vorschaubild."
                    denied = None
                    continue
                size, md5 = self._save(response, part, count)
            ext = os.path.splitext(url.split("?")[0])[1] if substitute else ""
            return size, md5, substitute, ext
        if denied and denied.status != 404:
            raise ApiError(f"SmugMug verweigert den Zugriff auf das Original (HTTP {denied.status}).")
        raise NoOriginal(reason)

    def _save(self, response, part, count):
        expected = response.headers.get("Content-Length")
        digest, size = hashlib.md5(), 0
        with open(part, "wb") as f:
            while True:
                if self.client.stop.is_set():
                    raise Stopped()
                try:
                    chunk = response.read(CHUNK)
                except (OSError, http.client.HTTPException):
                    raise _Retry("Die Übertragung ist abgebrochen.")
                if not chunk:
                    break
                f.write(chunk)
                digest.update(chunk)
                size += len(chunk)
                count(len(chunk))
        if size == 0 or (expected and int(expected) != size):
            raise _Retry("Die Übertragung ist unvollständig.")
        return size, digest.hexdigest()


class _Retry(Exception):
    pass
