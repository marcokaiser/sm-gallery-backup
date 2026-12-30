import argparse
import sys
import webbrowser

if sys.version_info < (3, 9):
    sys.exit("sm-gallery-backup braucht Python 3.9 oder neuer.")

from .server import App, make_server  # noqa: E402


def main():
    parser = argparse.ArgumentParser(prog="sm_gallery_backup", description="Lädt alle Originale aus SmugMug.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="Browser nicht automatisch öffnen")
    args = parser.parse_args()
    app = App()
    try:
        server = make_server(app, args.port)
    except OSError:
        sys.exit(f"Port {args.port} ist belegt. Läuft die App schon? Sonst: --port 8766")
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"sm-gallery-backup läuft unter {url}\nBeenden mit Strg+C.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        app.stop({})
        if app.thread:
            app.thread.join(5)
        print("\nBeendet.")


main()
