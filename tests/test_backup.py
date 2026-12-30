import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
from fake_smugmug import ALBUMS, Fake  # noqa: E402
from sm_gallery_backup import api, backup, paths  # noqa: E402

CREDS = {"key": "key", "secret": "s", "token": "tok", "token_secret": "t"}


class Signature(unittest.TestCase):
    def test_oauth_core_example(self):
        # Beispiel aus OAuth Core 1.0a, Anhang A
        creds = {"key": "dpf43f3p2l4k3l03", "secret": "kd94hf93k423kf44",
                 "token": "nnch734d00sl2jdk", "token_secret": "pfkkdhi9sl3r4s00"}
        header = api.oauth_header("GET", "http://photos.example.net/photos?file=vacation.jpg&size=original",
                                  creds, nonce="kllo9940pd9333jh", timestamp=1191242096)
        self.assertIn('oauth_signature="tR3%2BTy81lMeYAr%2FFid0kMTYa%2FWM%3D"', header)

    def test_ascii_url(self):
        for given, expected in {
            "https://a.smugmug.com/Köln/a b.jpg?x=ü": "https://a.smugmug.com/K%C3%B6ln/a%20b.jpg?x=%C3%BC",
            "https://a.smugmug.com/K%C3%B6ln+1.jpg": "https://a.smugmug.com/K%C3%B6ln+1.jpg",
            "https://müller.de/x!y": "https://xn--mller-kva.de/x!y",
        }.items():
            self.assertEqual(api.ascii_url(given), expected)

    def test_only_smugmug_gets_signed_requests(self):
        self.assertTrue(api._trusted("https://photos.smugmug.com/x.jpg"))
        for url in ("http://photos.smugmug.com/x", "https://smugmug.com.evil.example/x", "https://evilsmugmug.com/x"):
            self.assertFalse(api._trusted(url), url)


class Names(unittest.TestCase):
    def test_clean(self):
        for given, expected in {"a/b: c?": "a_b_ c_", "..": "Ohne Namen", "": "Ohne Namen", "Ende. ": "Ende",
                                "CON": "_CON", "Ko\u0308ln": "Köln"}.items():
            self.assertEqual(paths.clean(given), expected)
        long = paths.clean("ä" * 300 + ".jpg", True)
        self.assertTrue(long.endswith(".jpg") and len(long.encode()) <= 180)

    def test_unique_is_order_independent(self):
        a, b = ("Bild.jpg", "k1"), ("bild.jpg", "k2")
        self.assertEqual(paths.unique([a, b], True), ["Bild (k1).jpg", "bild (k2).jpg"])
        self.assertEqual(paths.unique([b, a], True), ["bild (k2).jpg", "Bild (k1).jpg"])


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        patcher = mock.patch.object(api, "API_BASE", self.fake.base)
        patcher.start()
        self.addCleanup(patcher.stop)
        pause = api.Client.pause  # kürzere Wartezeiten im Test
        faster = mock.patch.object(api.Client, "pause", lambda client, s: pause(client, s / 50))
        faster.start()
        self.addCleanup(faster.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "ziel"

    def run_backup(self, videos=False, client=None):
        client = client or api.Client(CREDS)
        albums = backup.scan(client, lambda a: None)
        events, lock = [], threading.Lock()

        def on_event(kind, album, image, value):
            with lock:
                events.append((kind, image.key, value))

        backup.Downloader(client, str(self.target), videos, on_event).run(albums)
        self.received = sum(v for k, _, v in events if k == "bytes")
        self.kinds = {(k, i) for k, i, _ in events if k != "bytes"}
        return Counter(k for k, _, _ in events if k != "bytes")

    def files(self):
        return {str(p.relative_to(self.target)) for p in self.target.rglob("*") if p.is_file()} - {backup.MANIFEST}

    def test_full_backup_and_second_run(self):
        result = self.run_backup()
        files = self.files()
        self.assertEqual(len([f for f in files if f.startswith("Reisen/2024/Sommer/")]), 230)
        for expected in ("Reisen/Köln_ Dom_Altstadt_/Grüße aus Köln.jpg",
                         "Reisen/2024/Familie (gleich)/Bild (g1).jpg", "Reisen/2024/Familie (gleich)/bild (g2).JPG",
                         "Reisen/2024/Familie (gleich)/Beide.jpg", "Reisen/2024/Familie (zwei)/Beide.jpg",
                         "Reisen/2024/Familie (zwei)/Handy.HEIC.jpg", "Reisen/2024/Familie (zwei)/ohne.png",
                         "Reisen/2024/Störungen/Umweg.jpg", "Reisen/2024/Störungen/Kurz.jpg",
                         "Reisen/2024/Störungen/Nur Groessen.jpg", "Reisen/2024/Störungen/Film.MP4"):
            self.assertIn(expected, files)
        self.assertTrue((self.target / "Leer").is_dir())
        for name in ("Grüße aus Köln.jpg", "Brücke.jpg", "Tür.jpg"):
            self.assertIn(f"Reisen/Köln_ Dom_Altstadt_/{name}", files)
        self.assertEqual(self.fake.hits["/orig/u2/Br%FCcke.jpg"], 1)
        self.assertEqual(self.fake.hits["/orig/u3/T%C3%BCr.jpg"], 1)
        self.assertFalse([f for f in files if f.endswith(".part") or "Über mich" in f])
        self.assertEqual({i for k, i in self.kinds if k == "missing"}, {"fehlt", "klein", "clip", "vorschau"})
        self.assertEqual({i for k, i in self.kinds if k == "warned"}, {"falsch"})
        self.assertEqual(result["failed"], 0)
        originals = {p["key"]: p["body"] for photos in ALBUMS.values() for p in photos}
        self.assertEqual((self.target / "Reisen/2024/Störungen/Kurz.jpg").read_bytes(), originals["kurz"])
        self.assertEqual((self.target / "Reisen/2024/Sommer/IMG_0229.JPG").read_bytes(), originals["s229"])
        for path, header in self.fake.auth:
            self.assertTrue(header.startswith("OAuth "), path)

        self.fake.hits.clear()
        second = self.run_backup()
        self.assertEqual(second["loaded"] + second["copied"] + second["warned"], 0)
        self.assertEqual(self.received, 0)
        self.assertEqual(self.files(), files)

    def test_progress_from_before_the_rename_is_kept(self):
        self.run_backup()
        (self.target / backup.MANIFEST).rename(self.target / backup.OLD_MANIFEST)
        self.fake.hits.clear()
        self.run_backup()
        self.assertEqual(self.received, 0)
        self.assertFalse((self.target / backup.OLD_MANIFEST).exists())

    def test_shared_image_after_manifest_known_is_copied(self):
        self.run_backup()
        os.remove(self.target / "Reisen/2024/Familie (zwei)/Beide.jpg")
        self.fake.hits.clear()
        self.assertEqual(self.run_backup()["copied"], 1)
        self.assertEqual(self.fake.hits["/orig/shared"], 0)

    def test_video_fallback(self):
        self.run_backup(videos=True)
        clip = self.target / "Reisen/2024/Störungen/Clip.MOV.mp4"
        self.assertEqual(clip.read_bytes(), b"mp4" * 9000)
        self.fake.hits.clear()
        self.run_backup(videos=True)
        self.assertEqual(self.fake.hits["/big/clip.mp4"], 0)

    def test_existing_files_are_never_lost(self):
        folder = self.target / "Reisen/2024/Familie (gleich)"
        folder.mkdir(parents=True)
        (folder / "Beide.jpg").write_bytes(b"eigene Datei")
        same = next(p for p in ALBUMS["gleich"] if p["key"] == "g1")
        (folder / "Bild (g1).jpg").write_bytes(same["body"])
        self.run_backup()
        self.assertEqual((folder / "Beide (frühere Fassung 1).jpg").read_bytes(), b"eigene Datei")
        self.assertIn(("skipped", "g1"), self.kinds)

    def test_damaged_file_and_manifest_are_repaired(self):
        self.run_backup()
        victim = self.target / "Reisen/2024/Sommer/IMG_0005.JPG"
        victim.write_bytes(b"kaputt")
        manifest = self.target / backup.MANIFEST
        manifest.write_text(manifest.read_text("utf-8")[:-20], "utf-8")
        leftover = victim.parent / ".s005-123.part"
        leftover.write_bytes(b"rest")
        self.run_backup()
        body = next(p["body"] for p in ALBUMS["sommer"] if p["key"] == "s005")
        self.assertEqual(hashlib.md5(victim.read_bytes()).digest(), hashlib.md5(body).digest())
        self.assertFalse(leftover.exists())
        lines = manifest.read_text("utf-8").splitlines()
        self.assertTrue(json.loads(lines[-1]))

    def test_stop_and_resume(self):
        client = api.Client(CREDS)
        albums = backup.scan(client, lambda a: None)
        n = [0]

        def on_event(kind, *rest):
            n[0] += kind == "loaded"
            if n[0] == 20:
                client.stop.set()

        backup.Downloader(client, str(self.target), False, on_event).run(albums)
        before = len(self.files())
        self.assertLess(before, 40)
        self.assertEqual(self.run_backup()["skipped"], before)

    def test_unexpected_error_affects_only_one_file(self):
        original = backup.Downloader._download

        def broken(downloader, image, *args):
            if image.key == "s005":
                raise ValueError("kaputt")
            return original(downloader, image, *args)

        with mock.patch.object(backup.Downloader, "_download", broken), mock.patch("traceback.print_exc"):
            result = self.run_backup()
        self.assertEqual(result["failed"], 1)
        self.assertEqual(len([f for f in self.files() if "/Sommer/" in f]), 229)

    def test_connection_loss_stops_the_run(self):
        client = api.Client(CREDS)
        albums = backup.scan(client, lambda a: None)
        self.fake.close()
        with mock.patch.object(client, "pause"), self.assertRaises(backup.Fatal):
            backup.Downloader(client, str(self.target)).run(albums)

    def test_incomplete_listing_is_an_error(self):
        client = api.Client(CREDS)
        page = {"Node": [{}], "Pages": {"Total": 5}}
        with mock.patch.object(client, "get", return_value=page), self.assertRaises(api.ApiError):
            client.items("/x", "Node")

    def test_duplicates_while_paging_trigger_a_second_read(self):
        client = api.Client(CREDS)
        page = lambda *uris: {"Node": [{"Uri": u} for u in uris], "Pages": {"Total": 2}}  # noqa: E731
        with mock.patch.object(client, "get", side_effect=[page("a", "a"), page("a", "b")]):
            self.assertEqual([n["Uri"] for n in client.items("/x", "Node")], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
