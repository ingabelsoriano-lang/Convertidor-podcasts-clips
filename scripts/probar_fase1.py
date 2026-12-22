"""Fase 1: descarga (opcional) + transcripción.

Uso:
  python scripts/probar_fase1.py data/uploads/podcast_prueba.mp4
  python scripts/probar_fase1.py "https://www.youtube.com/watch?v=..." 0:30 1:30
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.download import download_video  # noqa: E402
from app.errors import AppError  # noqa: E402
from app.tools import parse_hms, probe  # noqa: E402
from app.transcribe import transcribe_file  # noqa: E402


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    src = sys.argv[1]
    t0 = time.time()
    try:
        if src.startswith("http"):
            start = parse_hms(sys.argv[2]) if len(sys.argv) > 2 else None
            end = parse_hms(sys.argv[3]) if len(sys.argv) > 3 else None
            path, info = download_video(src, start, end, "720", log=lambda m: print("  ", m))
            print("Descargado:", path, info)
        else:
            path = Path(src)
        print("Video:", probe(path))
        data = transcribe_file(path, log=lambda m: print("  ", m),
                               progress=lambda p, t: print(f"\r   transcrito {p*100:5.1f}%", end=""))
        print()
        print("Primeras palabras:", " ".join(f"{w['w']}[{w['s']:.1f}]" for w in data["words"][:15]))
        print(f"OK en {time.time()-t0:.0f}s")
    except AppError as e:
        print("ERROR:", e.message, "\n", e.detail)


if __name__ == "__main__":
    main()
