"""Crea un 'podcast' de prueba (≈2-3 min) con voz sintética para probar la app sin descargar nada.

Uso:  python scripts/crear_video_prueba.py   ->  data/uploads/podcast_prueba.mp4
"""
import asyncio
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import UPLOADS, TEMP  # noqa: E402

TEXTO = [
    ("es-MX-JorgeNeural", "Bienvenidos a un nuevo episodio. Hoy tenemos una historia que nadie se esperaba. Mi compadre me confesó algo increíble anoche."),
    ("es-DO-RamonaNeural", "¡No puede ser! ¿Qué te dijo? Cuéntalo todo, que la gente quiere saber."),
    ("es-MX-JorgeNeural", "Me dijo que dejó su trabajo de diez años para vender empanadas en la playa. Y ahora gana el triple que antes. El triple, imagínate."),
    ("es-DO-RamonaNeural", "Eso es lo que yo siempre digo. El miedo te cuesta más dinero que cualquier riesgo. La gente se queda en un trabajo que odia por pura costumbre."),
    ("es-MX-JorgeNeural", "Pero espera, que lo mejor viene ahora. El primer mes perdió todo. Se le quemaron las empanadas, llovió dos semanas seguidas y casi se rinde."),
    ("es-DO-RamonaNeural", "Jajaja, ¡qué desastre! ¿Y cómo salió de eso?"),
    ("es-MX-JorgeNeural", "Un influencer pasó por la playa, probó una empanada y grabó un video diciendo que era la mejor de su vida. Al día siguiente tenía una fila de cien personas."),
    ("es-DO-RamonaNeural", "Mira, eso te demuestra que una sola oportunidad te cambia la vida. Pero tienes que estar ahí cuando llegue. Si no hubiera abierto ese día, nada de esto pasa."),
    ("es-MX-JorgeNeural", "Cambiando de tema, ¿viste el partido del domingo? Qué aburrido, cero goles y nadie corrió."),
    ("es-DO-RamonaNeural", "Sí, lo vi, un partido normal. Nada especial. Bueno, sigamos con lo próximo."),
    ("es-MX-JorgeNeural", "Y ahora la polémica de la semana. Hay gente diciendo que trabajar desde casa te hace menos productivo. Yo digo que es mentira."),
    ("es-DO-RamonaNeural", "¡Totalmente mentira! El que no trabaja en casa tampoco trabaja en la oficina. Solo finge mejor delante del jefe."),
    ("es-MX-JorgeNeural", "Exacto. Y con eso cerramos. Si te gustó, compártelo con ese amigo que necesita escucharlo. Nos vemos la próxima semana."),
]


async def main():
    import edge_tts

    parts = []
    for i, (voz, txt) in enumerate(TEXTO):
        out = TEMP / f"prueba_{i:02d}.mp3"
        await edge_tts.Communicate(txt, voz).save(str(out))
        parts.append(out)
        print("voz", i + 1, "de", len(TEXTO))
    lista = TEMP / "prueba_lista.txt"
    lista.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    audio = TEMP / "prueba_audio.m4a"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lista),
                    "-c:a", "aac", "-b:a", "128k", str(audio)], check=True)
    dst = UPLOADS / "podcast_prueba.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30",
        "-i", str(audio), "-shortest", "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
        "-pix_fmt", "yuv420p", "-c:a", "copy", str(dst)], check=True)
    for p in parts + [lista, audio]:
        p.unlink(missing_ok=True)
    print("Listo:", dst)


if __name__ == "__main__":
    asyncio.run(main())
