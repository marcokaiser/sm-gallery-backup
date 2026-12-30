# sm-gallery-backup

Lädt die Originaldateien deines SmugMug-Kontos herunter. Ordner und Galerien der Site werden zu lokalen Ordnern.

> Inoffizielle Anwendung zur Nutzung mit SmugMug. Sie stammt nicht von SmugMug und wird von SmugMug weder unterstützt noch empfohlen. „SmugMug“ ist eine Marke von SmugMug, Inc.

Die App läuft auf deinem Rechner und braucht nur Python 3.9 oder neuer, keine weiteren Pakete.

## Einrichten

1. API-Schlüssel beantragen: <https://api.smugmug.com/api/developer/apply>. SmugMug zeigt dir danach Schlüssel und Secret. Jeder Nutzer braucht einen eigenen Schlüssel. Gib deinen nicht weiter. Es gelten die [API-Bedingungen von SmugMug](https://api.smugmug.com/api/v2/doc/pages/termsandconditions.html).
2. App im entpackten Ordner starten (unter Windows `py` statt `python3`):

   ```bash
   python3 -m sm_gallery_backup
   ```

3. Im Browser Schlüssel und Secret eintragen, die Freigabe bei SmugMug erteilen und den Code übernehmen.
4. „Struktur einlesen“, Zielordner und Galerien prüfen, Download starten.

Teste am besten zuerst eine einzelne kleine Galerie. Der Rechner darf während des Downloads nicht schlafen. Auf dem Mac verhindert das dieser Start:

```bash
caffeinate -i python3 -m sm_gallery_backup
```

## So arbeitet die App

- **Nur Originale.** Stellt SmugMug kein Original bereit, landet die Datei auf der Liste „Auffällige Dateien“. Verkleinerte Bilder lädt die App nie. Für Videos lässt sich die größte verfügbare Fassung als Ersatz zuschalten.
- **Geprüft.** Größe und MD5-Prüfsumme werden mit den Angaben von SmugMug verglichen.
- **Fortsetzbar.** Ein neuer Start lädt nur, was fehlt oder sich bei SmugMug geändert hat. Den Stand hält `.sm-gallery-backup.jsonl` im Zielordner fest.
- **Löscht nichts.** Eine abweichende vorhandene Datei bleibt als „(frühere Fassung 1)“ erhalten. Benennst du eine Galerie bei SmugMug um, entsteht ein neuer Ordner und der alte bleibt liegen.
- **Namen.** Zeichen wie `/ : ?` werden zu `_`. Bei gleichen Namen im selben Ordner hängt die App die SmugMug-Kennung an.
- **Mehrfach verwendete Bilder** liegen in jeder Galerie, in der sie auf SmugMug vorkommen.

## Zugangsdaten

Schlüssel und Token stehen unverschlüsselt in `~/.sm-gallery-backup/config.json`. Auf Mac und Linux ist die Datei nur für deinen Benutzer lesbar. Die App fordert bei SmugMug nur Leserechte an. „Konto trennen“ löscht die Daten lokal. Die Freigabe selbst widerrufst du in den SmugMug-Einstellungen.

## Datenschutz

- Die App läuft nur auf deinem Rechner. Ihre Entwickler erhalten keine Daten, es gibt weder Nutzungsstatistik noch Werbung.
- Lokal gespeichert werden Zugangsdaten und Kontoname (siehe oben) sowie im Zielordner die Liste der geladenen Dateien.
- Verbindungen gehen an SmugMug für Anmeldung und Downloads und an Google Fonts für die Schriften der Oberfläche. Beide erfahren dabei deine IP-Adresse.

## Tests

```bash
python3 -m unittest discover -s tests
```

Die Tests laufen gegen einen Simulator der SmugMug-API (`tests/fake_smugmug.py`).

## Lizenz

[MIT](LICENSE). Die Lizenz gilt für diesen Code, nicht für die API, die Marken oder die Inhalte von SmugMug. Die Nutzung erfolgt auf eigene Gefahr.
