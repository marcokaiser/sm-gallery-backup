"""Simuliert die benutzten Teile der SmugMug-API samt typischer Störungen."""
import hashlib
import json
import re
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


def photo(key, name, body=None, **extra):
    body = body or f"Original {key} ".encode() * 5000
    return {"key": key, "name": name, "body": body, **extra}


SHARED = photo("shared", "Beide.jpg")
ALBUMS = {
    "sommer": [photo(f"s{n:03}", f"IMG_{n:04}.JPG") for n in range(230)],
    "gleich": [photo("g1", "Bild.jpg"), photo("g2", "bild.JPG"), SHARED],
    "zwei": [SHARED, photo("heic", "Handy.HEIC", format="JPG"), photo("ohne", "", format="PNG")],
    "stoerung": [
        photo("drossel", "Drossel.jpg", fault="429"), photo("kurz", "Kurz.jpg", fault="short"),
        photo("umleitung", "Umleitung.jpg", fault="redirect"), photo("falsch", "Falsche Summe.jpg", md5="0" * 32),
        photo("fehlt", "Fehlt.jpg", archived=False, download=False), photo("ersatz", "Umweg.jpg", archived=False),
        photo("groesse", "Nur Groessen.jpg", archived=False, download=False, sizes=True),
        photo("klein", "Nur Klein.jpg", archived=False, download=False, sizes=False),
        photo("clip", "Clip.MOV", video=True, archived=False, download=False, largest=b"mp4" * 9000),
        photo("vorschau", "Vorschau.MOV", video=True, mime="image/jpeg", download=False),
        photo("film", "Film.MP4", video=True),
    ],
    "leer": [],
    "umlaut": [
        photo("u1", "Grüße aus Köln.jpg", path="/Köln/Grüße aus Köln.jpg"),
        photo("u2", "Brücke.jpg", fault="redirect", location="/Brücke.jpg"),  # Latin-1 im Location-Header
        photo("u3", "Tür.jpg", fault="redirect", location="/Tür.jpg".encode().decode("latin-1")),  # UTF-8
    ],
}
TREE = {
    "root": [("reisen", "Folder", "Reisen"), ("leer", "Album", "Leer"), ("seite", "Page", "Über mich")],
    "reisen": [("j2024", "Folder", "2024"), ("umlaut", "Album", "Köln: Dom/Altstadt?")],
    "j2024": [("sommer", "Album", "Sommer"), ("gleich", "Album", "Familie"), ("zwei", "Album", "Familie"),
              ("stoerung", "Album", "Störungen")],
}


class Fake:
    def __init__(self):
        self.hits, self.auth, self.lock = Counter(), [], threading.Lock()
        self.faults, self.delay = set(), 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                fake.handle(self)

        ThreadingHTTPServer.daemon_threads = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def send(self, h, status, body, kind="application/json", headers=()):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        h.send_response(status)
        h.send_header("Content-Type", kind)
        h.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(body)

    def once(self, name):
        with self.lock:
            first = name not in self.faults
            self.faults.add(name)
            return first

    def handle(self, h):
        url = urlsplit(h.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        auth = h.headers.get("Authorization", "")
        with self.lock:
            self.hits[url.path] += 1
            self.auth.append((url.path, auth))
        ok = lambda body: self.send(h, 200, {"Response": body, "Code": 200})  # noqa: E731
        if url.path.startswith("/services/oauth/1.0a/"):
            if 'oauth_consumer_key="key"' not in auth:
                return self.send(h, 401, b"oauth_problem=consumer_key_unknown", "text/plain")
            if url.path.endswith("getRequestToken"):
                return self.send(h, 200, b"oauth_token=req&oauth_token_secret=reqs&oauth_callback_confirmed=true", "text/plain")
            if 'oauth_verifier="123456"' not in auth or 'oauth_token="req"' not in auth:
                return self.send(h, 401, b"oauth_problem=verifier_invalid", "text/plain")
            return self.send(h, 200, b"oauth_token=tok&oauth_token_secret=toks", "text/plain")
        if m := re.fullmatch(r"/(?:orig|big)/(\w+)(?:\.\w+)?(?:/.*)?", url.path):
            return self.file(h, m[1], url.path.startswith("/big"))
        if 'oauth_token="tok"' not in auth:
            return self.send(h, 401, {"Code": 401})
        if url.path == "/api/v2!authuser":
            return ok({"User": {"NickName": "demo", "Name": "Demo", "Uris": {"Node": "/api/v2/node/root"}}})
        if m := re.fullmatch(r"/api/v2/node/(\w+)!children", url.path):
            nodes = [{"NodeID": i, "Type": t, "Name": n, "Uri": f"/api/v2/node/{i}",
                      "Uris": {"Album": {"Uri": f"/api/v2/album/{i}"}} if t == "Album" else {}}
                     for i, t, n in TREE[m[1]]]
            return ok(self.page(url, query, "Node", nodes, 2))
        if m := re.fullmatch(r"/api/v2/album/(\w+)!images", url.path):
            return ok(self.page(url, query, "AlbumImage", [self.image(p) for p in ALBUMS[m[1]]], 100))
        if m := re.fullmatch(r"/api/v2/image/(\w+)!(download|largestvideo|sizedetails)", url.path):
            p = self.find(m[1])
            if m[2] == "download" and p.get("download", True):
                return ok({"ImageDownload": {"Url": f"{self.base}/orig/{p['key']}"}})
            if m[2] == "sizedetails" and "sizes" in p:
                sizes = {"ImageSizeX3Large": {"Url": f"{self.base}/big/{p['key']}.jpg"}}
                if p["sizes"]:
                    sizes["ImageSizeOriginal"] = {"Url": f"{self.base}/orig/{p['key']}"}
                return ok({"ImageSizeDetails": sizes})
            if m[2] == "largestvideo" and p.get("largest"):
                return ok({"LargestVideo": {"Url": f"{self.base}/big/{p['key']}.mp4"}})
        self.send(h, 404, {"Code": 404})

    def page(self, url, query, kind, entries, limit):
        start, count = int(query.get("start", 1)), min(int(query.get("count", 10)), limit)
        part = entries[start - 1:start - 1 + count]
        pages = {"Total": len(entries), "Start": start, "Count": len(part)}
        if start + count <= len(entries):
            pages["NextPage"] = f"{url.path}?start={start + count}&count={count}"
        return {"Pages": pages, **({kind: part} if part else {})}

    def find(self, key):
        return next(p for photos in ALBUMS.values() for p in photos if p["key"] == key)

    def image(self, p):
        r = {"ImageKey": p["key"], "FileName": p["name"], "Format": p.get("format", "JPG"),
             "IsVideo": p.get("video", False), "Uris": {"ImageDownload": f"/api/v2/image/{p['key']}!download",
                                                      "ImageSizeDetails": f"/api/v2/image/{p['key']}!sizedetails"},
             "Uri": f"/api/v2/image/{p['key']}"}
        if p.get("video"):
            r["Uris"]["LargestVideo"] = f"/api/v2/image/{p['key']}!largestvideo"
        if p.get("archived", True):
            r.update(ArchivedUri=f"{self.base}/orig/{p['key']}{p.get('path', '')}", ArchivedSize=len(p["body"]),
                     ArchivedMD5=p.get("md5") or hashlib.md5(p["body"]).hexdigest())
        return r

    def file(self, h, key, big):
        p = self.find(key)
        if self.delay:
            threading.Event().wait(self.delay)
        fault = p.get("fault")
        if fault == "429" and self.once(key):
            return self.send(h, 429, b"", headers=[("Retry-After", "1")])
        if fault == "redirect" and self.once(key):
            return self.send(h, 302, b"", headers=[("Location", f"/orig/{key}{p.get('location', '')}?x=1")])
        if fault == "short" and self.once(key):
            h.send_response(200)
            h.send_header("Content-Type", "image/jpeg")
            h.send_header("Content-Length", str(len(p["body"])))
            h.end_headers()
            h.wfile.write(p["body"][:1000])
            h.close_connection = True
            return
        self.send(h, 200, p["largest"] if big else p["body"], p.get("mime", "video/mp4" if p.get("video") else "image/jpeg"))
