"""Lokaler Webserver: Oberfläche, Anmeldung und Steuerung der Arbeit."""
import json
import os
import shutil
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .api import ApiError, AuthError, Client, Stopped, authorize_url
from .backup import Downloader, Fatal, scan

STATIC = Path(__file__).parent / "static"
CONFIG = Path(os.environ.get("SM_GALLERY_BACKUP_CONFIG", Path.home() / ".sm-gallery-backup" / "config.json"))
OLD_CONFIG = Path.home() / ".smugmug-backup" / "config.json"  # Ort vor der Umbenennung der App
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
MAX_PROBLEMS = 1000


class UserError(Exception):
    pass


class App:
    def __init__(self):
        self.lock = threading.RLock()
        self.config = self._load()
        self.pending = None
        self.client = None
        self.thread = None
        self.phase = "idle"  # idle | scanning | downloading
        self.message = None
        self.reset()

    # --- Einstellungen ---

    def _load(self):
        try:
            if OLD_CONFIG.exists() and not CONFIG.exists() and "SM_GALLERY_BACKUP_CONFIG" not in os.environ:
                CONFIG.parent.mkdir(parents=True, exist_ok=True)
                os.replace(OLD_CONFIG, CONFIG)
        except OSError:
            pass
        try:
            return json.loads(CONFIG.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def _store(self):
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        # Nur für den eigenen Benutzer lesbar, denn hier stehen Zugangsdaten.
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            json.dump(self.config, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG)

    def reset(self):
        self.albums, self.scanned_at, self.problems, self.problem_count = [], None, [], 0
        self.run = None

    def _idle(self):
        if self.phase != "idle":
            raise UserError("Es läuft noch ein Vorgang. Halte ihn zuerst an.")

    # --- Anmeldung ---

    def connect(self, data):
        with self.lock:
            self._idle()
            creds = {"key": str(data.get("key", "")).strip(), "secret": str(data.get("secret", "")).strip()}
        if not creds["key"] or not creds["secret"]:
            raise UserError("Trage API-Schlüssel und Secret ein.")
        token, secret = Client(creds).request_token("oob")
        self.pending = {**creds, "token": token, "token_secret": secret}
        return {"url": authorize_url(token)}

    def verify(self, data):
        pending = self.pending
        if not pending:
            raise UserError("Starte die Anmeldung noch einmal.")
        code = "".join(str(data.get("code", "")).split())
        if not code:
            raise UserError("Trage den Code von SmugMug ein.")
        token, secret = Client(pending).access_token(code)
        creds = {**pending, "token": token, "token_secret": secret}
        user = Client(creds).get("/api/v2!authuser")["User"]
        with self.lock:
            self._idle()
            self.config.update(creds=creds, user=user.get("Name") or user.get("NickName") or "SmugMug")
            self._store()
            self.pending, self.message = None, None
            self.reset()

    def disconnect(self, data):
        with self.lock:
            self._idle()
            self.config.pop("creds", None)
            self.config.pop("user", None)
            self._store()
            self.pending, self.message = None, None
            self.reset()

    # --- Arbeit ---

    def _start(self, phase, work):
        with self.lock:
            self._idle()
            if not self.config.get("creds"):
                raise UserError("Verbinde zuerst dein SmugMug-Konto.")
            self.phase, self.message = phase, None
            self.client = Client(self.config["creds"])

        def run():
            try:
                message = work(self.client)
            except Stopped:
                message = {"tone": "info", "text": "Angehalten. Beim nächsten Start geht es dort weiter."}
            except (ApiError, Fatal) as e:
                message = {"tone": "danger", "text": str(e), "auth": isinstance(e, AuthError)}
            except OSError as e:
                message = {"tone": "danger", "text": f"Zugriff auf den Zielordner ist gescheitert: {e.strerror or e}."}
            except Exception as e:
                traceback.print_exc()
                message = {"tone": "danger", "text": f"Unerwarteter Fehler: {type(e).__name__}: {e}"}
            with self.lock:
                self.phase, self.message = "idle", message
                if self.run and not self.run.get("ended"):
                    self.run["ended"] = time.time()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def scan(self, data):
        def work(client):
            with self.lock:
                self.reset()

            def on_albums(albums):
                with self.lock:
                    self.albums = list(albums)

            scan(client, on_albums)
            with self.lock:
                self.scanned_at = time.time()
                failed = sum(bool(a.error) for a in self.albums)
            if failed:
                return {"tone": "warning", "text": f"{failed} Galerien ließen sich nicht vollständig lesen. "
                        "Sie fehlen im Download. Lies die Struktur noch einmal ein."}

        self._start("scanning", work)

    def download(self, data):
        raw = str(data.get("target", "")).strip()
        target = os.path.expanduser(raw)
        if not raw or not os.path.isabs(target):
            raise UserError("Gib den vollständigen Pfad des Zielordners an, etwa ~/Pictures/SmugMug.")
        ids = set(data.get("albums") or [])
        with self.lock:
            self._idle()
            albums = [a for a in self.albums if a.id in ids and a.scanned]
            if not self.scanned_at or not albums:
                raise UserError("Wähle mindestens eine Galerie aus.")
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            raise UserError(f"Der Zielordner lässt sich nicht anlegen: {e.strerror or e}.")
        if not os.access(target, os.W_OK):
            raise UserError("Der Zielordner ist schreibgeschützt.")
        videos = bool(data.get("videos"))

        def work(client):
            with self.lock:
                self.config.update(target=raw, videos=videos)
                self._store()
                for a in self.albums:
                    a.done = a.failed = 0
                self.problems, self.problem_count = [], 0
                self.run = {"files": sum(len(a.images) for a in albums), "loaded": 0, "skipped": 0,
                            "missing": 0, "failed": 0, "warned": 0, "received": 0, "handled": 0,
                            "size": sum(i.size for a in albums for i in a.images),
                            "started": time.time(), "ended": None, "target": target}
            Downloader(client, target, videos, self._event).run(albums)
            with self.lock:
                if client.stop.is_set():
                    raise Stopped()
                r = self.run
                self.run["ended"] = time.time()
                bad = r["failed"] + r["missing"]
                if bad:
                    return {"tone": "warning", "text": f"Fertig, aber {bad} Dateien fehlen. "
                            "Die Liste unten nennt den Grund."}
                if r["warned"]:
                    return {"tone": "warning", "text": f"Fertig. {r['warned']} Dateien solltest du prüfen, "
                            "siehe Liste unten."}
                return {"tone": "success", "text": "Alle ausgewählten Originale liegen im Zielordner."}

        self._start("downloading", work)

    def _event(self, kind, album, image, value):
        with self.lock:
            r = self.run
            if kind == "bytes":
                r["received"] += value
                return
            r["handled"] += image.size
            if kind in ("missing", "failed"):
                r[kind] += 1
                album.failed += 1
            else:
                r["skipped" if kind == "skipped" else "loaded"] += 1
                r["warned"] += bool(value)
                album.done += 1
            if value:
                kind = kind if kind in ("missing", "failed") else "warned"
                self.problem_count += 1
                if len(self.problems) < MAX_PROBLEMS:
                    self.problems.append({"kind": kind, "path": f"{album.path}/{image.name}", "text": value})

    def stop(self, data):
        with self.lock:
            if self.client and self.phase != "idle":
                self.client.stop.set()

    def state(self):
        with self.lock:
            creds = self.config.get("creds")
            target = self.config.get("target") or str(Path("~") / "Pictures" / "SmugMug")
            return {
                "connected": bool(creds), "user": self.config.get("user"),
                "phase": self.phase, "message": self.message, "target": target,
                "stopping": bool(self.phase != "idle" and self.client and self.client.stop.is_set()),
                "throttled": self.client.throttled_until if self.phase != "idle" else 0,
                "free": _free(target), "videos": bool(self.config.get("videos")),
                "scanned": bool(self.scanned_at), "run": self.run,
                "albums": [{"id": a.id, "path": a.path, "count": len(a.images), "ready": a.scanned,
                            "size": sum(i.size for i in a.images), "error": a.error,
                            "done": a.done, "failed": a.failed} for a in self.albums],
                "problems": self.problems, "problemCount": self.problem_count,
            }


def _free(target):
    path = Path(os.path.expanduser(target))
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def make_server(app, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _allowed(self):
            """Weist fremde Webseiten ab, die den lokalen Server ansprechen wollen."""
            port_ = self.server.server_address[1]
            return self.headers.get("Host") in (f"127.0.0.1:{port_}", f"localhost:{port_}")

        def _send(self, status, body, kind="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._allowed():
                return self._send(403, {"error": "Nicht erlaubt."})
            path = self.path.split("?")[0]
            if path == "/api/state":
                return self._send(200, app.state())
            file = (STATIC / (path.lstrip("/") or "index.html")).resolve()
            if STATIC.resolve() not in file.parents or not file.is_file() or file.suffix not in TYPES:
                return self._send(404, {"error": "Nicht gefunden."})
            self._send(200, file.read_bytes(), TYPES[file.suffix])

        def do_POST(self):
            # Den eigenen Header können fremde Seiten ohne CORS-Freigabe nicht setzen.
            if not self._allowed() or self.headers.get("X-SM-Gallery-Backup") != "1":
                return self._send(403, {"error": "Nicht erlaubt."})
            actions = {"/api/connect": app.connect, "/api/verify": app.verify, "/api/stop": app.stop,
                       "/api/disconnect": app.disconnect, "/api/scan": app.scan, "/api/download": app.download}
            action = actions.get(self.path)
            if not action:
                return self._send(404, {"error": "Nicht gefunden."})
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                self._send(200, action(data) or {})
            except (UserError, ApiError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:
                traceback.print_exc()
                self._send(500, {"error": f"Unerwarteter Fehler: {type(e).__name__}: {e}"})

    ThreadingHTTPServer.daemon_threads = True
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
