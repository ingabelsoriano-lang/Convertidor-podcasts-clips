"""Fase 2: elegir momentos virales sobre un video ya transcrito.

Uso:  python scripts/probar_fase2.py data/uploads/podcast_prueba.mp4 30 3
      (video, duración de cada clip en segundos, cuántos clips)
Sin clave de Claude usa la heurística local.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ai import get_provider  # noqa: E402
from app.errors import AppError  # noqa: E402
from app.selector import find_moments  # noqa: E402
from app.transcribe import transcribe_file  # noqa: E402


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    path = Path(sys.argv[1])
    dur = float(sys.argv[2]) if len(sys.argv) > 2 else 30
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    try:
        data = transcribe_file(path, log=lambda m: print("  ", m))
        prov = get_provider()
        print("Proveedor:", prov.name, prov.model)
        chosen, disc = find_moments(data["words"], dur, n, prov, log=lambda m: print("  ", m))
        print("\nELEGIDOS")
        for c in chosen:
            print(f"  {c['start']:7.2f}-{c['end']:7.2f} ({c['end']-c['start']:.0f}s) {c['puntaje']:.1f}  {c['titulo']}")
            print(f"      {c['razon']}")
            print(f"      «{c['texto'][:120]}…»")
        print("\nDESCARTADOS (primeros 8)")
        for c in disc[:8]:
            print(f"  {c['start']:7.2f} {c['puntaje']:.1f}  {c['motivo']}  [{c['titulo'][:40]}]")
    except AppError as e:
        print("ERROR:", e.message, "\n", e.detail)


if __name__ == "__main__":
    main()
