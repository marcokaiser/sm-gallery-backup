"""SmugMug API v2: OAuth 1.0a, Wiederholungen, Seitenweises Lesen. Nur Standardbibliothek."""
import base64
import hashlib
import hmac
import http.client
import json
import os
import secrets
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = os.environ.get("SMUGMUG_API_BASE", "https://api.smugmug.com").rstrip("/")
USER_AGENT = "sm-gallery-backup/1.0"
TIMEOUT = 60
ATTEMPTS = 5


class ApiError(Exception):
    """Die Anfrage ist endgültig gescheitert."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class AuthError(ApiError):
    """SmugMug lehnt Schlüssel oder Zugriffstoken ab."""


class ConnectionLost(ApiError):
    """SmugMug ist nicht erreichbar."""


class Stopped(Exception):
    """Die Arbeit wurde angehalten."""


def _quote(value):
    return urllib.parse.quote(str(value), safe="-._~")


def ascii_url(url):
    """Wandelt Umlaute und Leerzeichen in %-Schreibweise. Vorhandene %-Folgen bleiben, wie sie sind."""
    parts = urllib.parse.urlsplit(url.strip())
    netloc = parts.netloc
    if not netloc.isascii():
        netloc = netloc.encode("idna").decode()
    path = urllib.parse.quote(parts.path, safe="/%:@!$&'()*+,;=-._~")
    query = urllib.parse.quote(parts.query, safe="/%:@!$&'()*+,;=-._~?")
    return urllib.parse.urlunsplit((parts.scheme, netloc, path, query, ""))


def oauth_header(method, url, creds, extra=None, nonce=None, timestamp=None, body=None):
    """Erzeugt den Authorization-Header nach RFC 5849 (HMAC-SHA1)."""
    parts = urllib.parse.urlsplit(url)
    oauth = {
        "oauth_consumer_key": creds["key"],
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(timestamp or int(time.time())),
        "oauth_version": "1.0",
    }
    if creds.get("token"):
        oauth["oauth_token"] = creds["token"]
    oauth.update(extra or {})
    params = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    params += list(oauth.items()) + list((body or {}).items())
    normalized = "&".join(
        f"{k}={v}" for k, v in sorted((_quote(k), _quote(v)) for k, v in params)
    )
    base_url = f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path}"
    base = "&".join(_quote(p) for p in (method.upper(), base_url, normalized))
    key = f"{_quote(creds['secret'])}&{_quote(creds.get('token_secret', ''))}"
    digest = hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()
    oauth["oauth_signature"] = base64.b64encode(digest).decode()
    return "OAuth " + ", ".join(f'{_quote(k)}="{_quote(v)}"' for k, v in sorted(oauth.items()))


def _ssl_context():
    ctx = ssl.create_default_context()
    # Python von python.org bringt auf dem Mac anfangs keine Zertifikate mit.
    if sys.platform == "darwin" and not ctx.get_ca_certs() and os.path.exists("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return ctx


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _trusted(url):
    """Nur SmugMug selbst bekommt signierte Anfragen zu sehen."""
    u = urllib.parse.urlsplit(url)
    if u.netloc == urllib.parse.urlsplit(API_BASE).netloc:
        return True
    host = u.hostname or ""
    return u.scheme == "https" and (host == "smugmug.com" or host.endswith(".smugmug.com"))


class Client:
    def __init__(self, creds, stop=None):
        self.creds = creds
        self.stop = stop or threading.Event()
        self.throttled_until = 0
        self._opener = urllib.request.build_opener(
            _NoRedirect, urllib.request.HTTPSHandler(context=_ssl_context())
        )

    def pause(self, seconds):
        if self.stop.wait(seconds):
            raise Stopped()

    def _open_once(self, url, accept, extra=None, signed=True):
        for _ in range(6):
            url = ascii_url(url)
            headers = {"Accept": accept, "User-Agent": USER_AGENT}
            if signed and _trusted(url):
                headers["Authorization"] = oauth_header("GET", url, self.creds, extra)
            try:
                return self._opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT)
            except urllib.error.HTTPError as e:
                location = e.headers.get("Location")
                if e.code not in (301, 302, 303, 307, 308) or not location:
                    raise
                e.close()
                # Python liest Header als Latin-1. So bleiben die gesendeten Bytes erhalten.
                location = urllib.parse.quote(location.encode("latin-1", "replace"), safe="%/:?#[]@!$&'()*+,;=-._~")
                target = urllib.parse.urljoin(url, location)
                if urllib.parse.urlsplit(target).scheme not in ("http", "https"):
                    raise ApiError("SmugMug leitet auf eine unzulässige Adresse weiter.")
                url = target
        raise ApiError("SmugMug leitet die Anfrage im Kreis weiter.")

    def open(self, url, accept="*/*", extra=None, signed=True):
        """Öffnet eine Adresse. Wiederholt bei Netzfehlern, Drosselung und Serverfehlern."""
        url = urllib.parse.urljoin(API_BASE + "/", url)
        for attempt in range(ATTEMPTS):
            if self.stop.is_set():
                raise Stopped()
            wait = 2 ** attempt
            try:
                return self._open_once(url, accept, extra, signed)
            except urllib.error.HTTPError as e:
                status = e.code
                retry_after = e.headers.get("Retry-After", "")
                e.close()
                if status == 401:
                    raise AuthError("SmugMug lehnt die Anmeldung ab. Verbinde das Konto neu.", 401)
                if status != 429 and status < 500:
                    raise ApiError(f"SmugMug antwortet mit HTTP {status}.", status)
                error = ApiError(f"SmugMug antwortet wiederholt mit HTTP {status}.", status)
                if retry_after.isdigit():
                    # Bei 429 nennt SmugMug die Sekunden bis zum Ende des Zeitfensters.
                    wait = max(wait, min(int(retry_after) + 1, 3600))
                    self.throttled_until = time.time() + wait
            except (OSError, http.client.HTTPException) as e:
                reason = getattr(e, "reason", e)
                if isinstance(reason, ssl.SSLCertVerificationError):
                    raise ApiError(
                        "Das TLS-Zertifikat ließ sich nicht prüfen. Auf dem Mac hilft es, einmal "
                        "„Install Certificates.command“ aus dem Python-Programmordner zu starten."
                    )
                error = ConnectionLost(f"Keine Verbindung zu SmugMug ({reason}).")
            if attempt == ATTEMPTS - 1:
                raise error
            self.pause(wait)

    def get(self, uri, **params):
        """Liest ein API-Objekt und gibt den Inhalt von „Response“ zurück."""
        url = urllib.parse.urljoin(API_BASE + "/", uri)
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
        query.update({k: str(v) for k, v in params.items()})
        query["_verbosity"] = "1"
        url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))
        for attempt in range(ATTEMPTS):
            try:
                with self.open(url, "application/json") as r:
                    data = json.loads(r.read())
                return data["Response"]
            except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
                if attempt == ATTEMPTS - 1:
                    raise ApiError("SmugMug hat eine unvollständige Antwort geschickt.")
                self.pause(2 ** attempt)

    def items(self, uri, kind, count=100):
        """Liest eine Liste vollständig. Laut SmugMug können beim Blättern Einträge doppelt
        kommen oder fehlen, wenn sich das Konto gerade ändert. Dann wird neu gelesen."""
        for attempt in range(3):
            entries, total = self._pages(uri, kind, count)
            unique = list({e.get("Uri") or id(e): e for e in entries}.values())
            if total is None or len(unique) >= int(total):
                return unique
            self.pause(2 ** attempt)
        raise ApiError(f"SmugMug hat nur {len(unique)} von {total} Einträgen geliefert.")

    def _pages(self, uri, kind, count):
        result, seen, total = [], set(), None
        page = self.get(uri, start=1, count=count)
        while True:
            entries = page.get(kind) or []
            result += entries if isinstance(entries, list) else [entries]
            pages = page.get("Pages") or {}
            total = pages.get("Total", total)
            following = pages.get("NextPage")
            if not following or following in seen:
                break
            seen.add(following)
            page = self.get(following)
        return result, total

    # --- Anmeldung -------------------------------------------------------

    def _token_call(self, name, extra):
        try:
            with self.open(f"/services/oauth/1.0a/{name}", extra=extra) as r:
                data = dict(urllib.parse.parse_qsl(r.read().decode()))
        except AuthError:
            raise AuthError("SmugMug lehnt die Zugangsdaten ab. Prüfe API-Schlüssel, Secret und Code.", 401)
        if "oauth_token" not in data or "oauth_token_secret" not in data:
            raise ApiError("SmugMug hat kein Token geliefert.")
        return data["oauth_token"], data["oauth_token_secret"]

    def request_token(self, callback):
        return self._token_call("getRequestToken", {"oauth_callback": callback})

    def access_token(self, verifier):
        return self._token_call("getAccessToken", {"oauth_verifier": verifier})


def authorize_url(token):
    query = urllib.parse.urlencode({"oauth_token": token, "Access": "Full", "Permissions": "Read",
                                    "allowThirdPartyLogin": "1"})
    return f"{API_BASE}/services/oauth/1.0a/authorize?{query}"


def link(obj, name):
    """Liest einen Verweis aus „Uris“, egal in welcher Ausführlichkeit er kommt."""
    value = (obj.get("Uris") or {}).get(name)
    return value.get("Uri") if isinstance(value, dict) else value
