"""Utilidades de sistema: ffmpeg/ffprobe, tiempos y tamaños."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .errors import AppError

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

FFMPEG_HELP = (
    "No se encontró ffmpeg en tu computadora. Instálalo y vuelve a abrir la app: "
    "en Windows 'winget install Gyan.FFmpeg', en Mac 'brew install ffmpeg'."
)


def ffmpeg_bin() -> str:
    p = shutil.which("ffmpeg")
    if not p:
        raise AppError(FFMPEG_HELP)
    return p


def ffprobe_bin() -> str:
    p = shutil.which("ffprobe")
    if not p:
        raise AppError(FFMPEG_HELP)
    return p


def check_tools() -> dict:
    return {"ffmpeg": bool(shutil.which("ffmpeg")), "ffprobe": bool(shutil.which("ffprobe"))}


def run(cmd: list[str], cwd: str | Path | None = None, cancel=None, on_line=None) -> str:
    """Ejecuta un comando, permite cancelarlo y devuelve stderr+stdout."""
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
    )
    out_lines: list[str] = []
    assert proc.stdout
    for line in proc.stdout:
        out_lines.append(line)
        if len(out_lines) > 400:
            out_lines = out_lines[-200:]
        if on_line:
            on_line(line.rstrip())
        if cancel and cancel():
            proc.kill()
            from .errors import Cancelled
            raise Cancelled()
    proc.wait()
    out = "".join(out_lines)
    if proc.returncode != 0:
        tail = "\n".join(out.strip().splitlines()[-12:])
        raise AppError("ffmpeg falló al procesar el video.", tail)
    return out


def probe(path: str | Path) -> dict:
    out = subprocess.run(
        [ffprobe_bin(), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
    )
    if out.returncode != 0:
        raise AppError("No se pudo leer el video. ¿Está dañado o no es un video?", out.stderr[-500:])
    info = json.loads(out.stdout or "{}")
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    dur = float(info.get("format", {}).get("duration") or (v or {}).get("duration") or 0)
    fps = 30.0
    if v and v.get("avg_frame_rate") and v["avg_frame_rate"] != "0/0":
        n, d = v["avg_frame_rate"].split("/")
        fps = float(n) / float(d or 1) or 30.0
    return {
        "duration": dur,
        "width": int(v["width"]) if v else 0,
        "height": int(v["height"]) if v else 0,
        "fps": fps,
        "has_video": v is not None,
        "has_audio": a is not None,
    }


def parse_hms(value: str | None) -> float | None:
    """'1:02:03', '62:03', '3723' -> segundos. Vacío -> None."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if not re.fullmatch(r"\d+(:\d{1,2}){0,2}(\.\d+)?", s):
        raise AppError(f"El tiempo '{s}' no es válido. Usa el formato h:mm:ss, por ejemplo 1:05:30.")
    parts = [float(p) for p in s.split(":")]
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs


def fmt_hms(secs: float) -> str:
    secs = int(round(max(0, secs)))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def safe_name(text: str, maxlen: int = 60) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    t = re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_").lower()
    return (t[:maxlen] or "clip").strip("_")
