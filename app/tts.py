"""Voz narradora del título con edge-tts (gratis, necesita internet)."""
from __future__ import annotations

import asyncio
from pathlib import Path

from .errors import AppError

VOICES = [
    {"id": "es-MX-JorgeNeural", "label": "Jorge (México, hombre)"},
    {"id": "es-MX-DaliaNeural", "label": "Dalia (México, mujer)"},
    {"id": "es-DO-EmilioNeural", "label": "Emilio (Rep. Dominicana, hombre)"},
    {"id": "es-DO-RamonaNeural", "label": "Ramona (Rep. Dominicana, mujer)"},
    {"id": "es-ES-AlvaroNeural", "label": "Álvaro (España, hombre)"},
    {"id": "es-US-AlonsoNeural", "label": "Alonso (EE. UU., hombre)"},
]


def synthesize(text: str, out: Path, voice: str = "es-MX-JorgeNeural", rate: int = 10) -> Path:
    try:
        import edge_tts
    except ImportError as e:
        raise AppError("Falta instalar edge-tts para la voz narradora.", str(e))
    rate_s = f"{'+' if rate >= 0 else ''}{int(rate)}%"

    async def go():
        await edge_tts.Communicate(text.capitalize(), voice, rate=rate_s).save(str(out))

    try:
        asyncio.run(go())
    except Exception as e:
        raise AppError("No se pudo generar la voz narradora (necesita internet).", str(e))
    if not out.exists() or out.stat().st_size < 500:
        raise AppError("La voz narradora salió vacía. Prueba otra voz.")
    return out
