"""Descarga de videos y directos con yt-dlp (YouTube, Kick, Twitch y más)."""
from __future__ import annotations

import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from .config import DOWNLOADS
from .errors import AppError, Cancelled
from .tools import ffmpeg_bin

QUALITY_HEIGHT = {"720": 720, "1080": 1080, "2160": 2160}


def detect_platform(url: str) -> str:
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        raise AppError("La URL no es válida. Debe empezar por http:// o https:// (por ejemplo https://www.youtube.com/watch?v=...).")
    host = (urlparse(url).hostname or "").lower()
    if not host or "." not in host:
        raise AppError("La URL no es válida. Revisa que esté completa.")
    if "youtube.com" in host or "youtu.be" in host:
        return "youtube"
    if "kick.com" in host:
        return "kick"
    if "twitch.tv" in host:
        return "twitch"
    return "otro"


def _friendly(err: Exception) -> AppError:
    msg = str(err)
    low = msg.lower()
    if "unsupported url" in low:
        return AppError("Esa página no tiene un video que se pueda descargar. Pega el enlace directo del video o del directo.", msg)
    if "private" in low:
        return AppError("El video es privado. Solo se pueden usar videos públicos.", msg)
    if "is offline" in low or "not currently live" in low or "offline" in low:
        return AppError("El directo está apagado o terminó. Si ya acabó, pega el enlace del video grabado (VOD).", msg)
    if "will begin" in low or "premieres" in low:
        return AppError("El directo todavía no ha empezado. Inténtalo cuando esté en vivo.", msg)
    if "sign in" in low or "age" in low and "confirm" in low:
        return AppError("YouTube pide iniciar sesión para ver ese video (edad o restricción). Prueba con otro o súbelo desde tu PC.", msg)
    if "unavailable" in low or "removed" in low or "404" in low:
        return AppError("El video no está disponible (borrado, bloqueado en tu país o el enlace está mal).", msg)
    if "getaddrinfo" in low or "connection" in low or "timed out" in low or "network" in low:
        return AppError("No hay conexión a internet o la página no responde. Revisa tu conexión o sube el video desde tu PC.", msg)
    if "ffmpeg" in low:
        return AppError("Falta ffmpeg para recortar el tramo. Instálalo (ver Ayuda).", msg)
    return AppError("No se pudo descargar el video.", msg)


class _Logger:
    def __init__(self, log):
        self.log = log

    def debug(self, msg):
        if msg.startswith("[debug]"):
            return
        self.log(msg)

    def info(self, msg):
        self.log(msg)

    def warning(self, msg):
        self.log("Aviso: " + msg)

    def error(self, msg):
        self.log("Error: " + msg)


def fetch_info(url: str) -> dict:
    """Información básica (título, duración, si es directo) sin descargar."""
    import yt_dlp

    detect_platform(url)
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(url, download=False) or {}
    except yt_dlp.utils.DownloadError as e:
        raise _friendly(e)


def download_video(url: str, start: float | None, end: float | None, quality: str,
                   log=print, cancel=lambda: False, progress=None) -> tuple[Path, dict]:
    """Descarga el video (o solo el tramo desde/hasta). Devuelve (ruta, info)."""
    import yt_dlp
    from yt_dlp.utils import download_range_func

    platform = detect_platform(url)
    ffmpeg = ffmpeg_bin()
    h = QUALITY_HEIGHT.get(str(quality), 1080)
    out_id = uuid.uuid4().hex[:10]
    outtmpl = str(DOWNLOADS / f"{out_id}.%(ext)s")

    def hook(d):
        if cancel():
            raise Cancelled()
        if d.get("status") == "downloading" and progress:
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            if total:
                progress(done / total)

    opts = {
        "format": f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/b[height<={h}]/b",
        "merge_output_format": "mp4",
        "outtmpl": outtmpl,
        "noplaylist": True,
        "ffmpeg_location": ffmpeg,
        "logger": _Logger(log),
        "progress_hooks": [hook],
        "concurrent_fragment_downloads": 4,
        "retries": 5,
        "fragment_retries": 5,
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
    }
    if start is not None or end is not None:
        s = start or 0
        e = end if end is not None else float("inf")
        if e <= s:
            raise AppError("'Hasta' tiene que ser mayor que 'Desde'.")
        opts["download_ranges"] = download_range_func(None, [(s, e)])
        opts["force_keyframes_at_cuts"] = False
        log(f"Bajando solo el tramo {s:.0f}s → {'final' if e == float('inf') else f'{e:.0f}s'} ({platform})")
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True) or {}
    except Cancelled:
        raise
    except yt_dlp.utils.DownloadError as e:
        exc = (getattr(e, "exc_info", None) or [None, None])[1]
        if isinstance(exc, Cancelled) or cancel():
            raise Cancelled()
        raise _friendly(e)
    files = sorted(DOWNLOADS.glob(f"{out_id}.*"), key=lambda p: p.stat().st_size, reverse=True)
    files = [f for f in files if f.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
    if not files:
        raise AppError("La descarga terminó pero no apareció el archivo de video.")
    return files[0], {
        "title": info.get("title") or "video",
        "platform": platform,
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": info.get("duration"),
    }


def live_info(url: str) -> dict:
    """Datos para grabar un directo: URL HLS, cabeceras, canal."""
    platform = detect_platform(url)
    info = fetch_info(url)
    if not info.get("is_live"):
        raise AppError("Ese enlace no es un directo en vivo ahora mismo. Para videos grabados usa la pestaña 'Crear clips'.")
    hls = [f for f in info.get("formats", []) if f.get("protocol", "").startswith("m3u8")]
    vids = [f for f in hls if f.get("vcodec") not in (None, "none")]
    if not vids:
        raise AppError("No se encontró la señal de video del directo.")
    # Con audio incluido (Twitch, Kick); YouTube a veces separa video y audio
    muxed = [f for f in vids if f.get("acodec") != "none"]
    audios = [f for f in hls if f.get("vcodec") == "none"]
    pool = muxed or vids
    # Preferimos ~720p para que grabar y procesar sea ligero
    pool.sort(key=lambda f: (abs((f.get("height") or 720) - 720), -(f.get("tbr") or 0)))
    f = pool[0]
    audio_url = ""
    if not muxed:
        if not audios:
            raise AppError("El directo no ofrece audio que se pueda grabar.")
        audios.sort(key=lambda a: (a.get("abr") or a.get("tbr") or 0, a.get("format_id") or ""), reverse=True)
        audio_url = audios[0]["url"]
    channel = ""
    path = urlparse(url).path.strip("/").split("/")
    if platform in ("kick", "twitch") and path:
        channel = path[0].lower()
    return {
        "stream_url": f["url"],
        "audio_url": audio_url,
        "headers": f.get("http_headers") or info.get("http_headers") or {},
        "title": info.get("title") or info.get("description") or "Directo",
        "platform": platform,
        "channel": channel or (info.get("uploader_id") or ""),
        "video_id": info.get("id") or "",
        "height": f.get("height"),
    }


def wait_file(path: Path, timeout: float = 10) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if path.exists():
            return True
        time.sleep(0.2)
    return False
