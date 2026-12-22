"""Arranca la app y abre el navegador:  python run.py"""
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

HOST = os.environ.get("CLIP_HOST", "127.0.0.1")
PORT = int(os.environ.get("CLIP_PORT", "8765"))


def _already_running(url):
    import urllib.request
    try:
        with urllib.request.urlopen(url + "/api/status", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def main():
    import uvicorn

    from app.config import APP_NAME
    from app.tools import check_tools

    if not check_tools()["ffmpeg"]:
        print("\n⚠  No se encontró ffmpeg. Instálalo (Windows: winget install Gyan.FFmpeg · Mac: brew install ffmpeg)\n")
    url = f"http://{'localhost' if HOST in ('127.0.0.1', '0.0.0.0') else HOST}:{PORT}"
    if _already_running(url):
        print(f"\n  {APP_NAME} ya estaba abierta. Abriendo {url} en el navegador...\n")
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
        sys.exit(0)
    print(f"\n  {APP_NAME} está corriendo en {url}\n  Deja esta ventana abierta. Para cerrar la app pulsa Ctrl+C.\n")
    if "--no-browser" not in sys.argv:
        threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(url)), daemon=True).start()
    uvicorn.run("app.main:app", host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
