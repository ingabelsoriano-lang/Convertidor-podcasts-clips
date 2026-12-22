"""Fase 3: render de clips con subtítulos karaoke, intro, efectos y (opcional) voz.

Uso:  python scripts/probar_fase3.py data/uploads/podcast_prueba.mp4 [30] [2] [narra]
Los clips quedan en data/clips/prueba_fase3_*.mp4
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ai import get_provider  # noqa: E402
from app.config import output_dir  # noqa: E402
from app.errors import AppError  # noqa: E402
from app.render import render_clip  # noqa: E402
from app.selector import find_moments  # noqa: E402
from app.transcribe import transcribe_file  # noqa: E402


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    path = Path(sys.argv[1])
    dur = float(sys.argv[2]) if len(sys.argv) > 2 else 30
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    voice = sys.argv[4] if len(sys.argv) > 4 else "none"
    style = {"voice_mode": voice, "fx_zoom_cuts": True, "fx_progress": True, "fx_vignette": True,
             "fx_flash": True, "fx_slow_zoom": True, "intro": True}
    try:
        data = transcribe_file(path, log=lambda m: print("  ", m))
        chosen, _ = find_moments(data["words"], dur, n, get_provider(), log=lambda m: print("  ", m))
        for i, c in enumerate(chosen, 1):
            t0 = time.time()
            out = output_dir() / f"prueba_fase3_{i}.mp4"
            r = render_clip(path, c, data["words"], style, out, "1080", log=lambda m: print("  ", m),
                            progress=lambda p: print(f"\r   render {p*100:5.1f}%", end=""))
            print(f"\n  OK {out.name}: {r['duration']}s, {r['size']/1e6:.1f} MB, encuadre_ok={r['framing_ok']} "
                  f"({time.time()-t0:.0f}s)")
    except AppError as e:
        print("ERROR:", e.message, "\n", e.detail)


if __name__ == "__main__":
    main()
