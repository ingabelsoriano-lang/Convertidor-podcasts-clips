"""Grabación completa del directo: una copia comprimida (buena para ver en el teléfono) en la carpeta que elija
el usuario. Los clips NO salen de aquí: se siguen creando desde la señal original, con su calidad completa.

Cómo funciona: el directo se graba en trozos de 10 s (data/live/<id>). Un ffmpeg aparte recibe esos trozos por
una tubería según se terminan y los recomprime con la tarjeta gráfica si se puede (AMD AMF, NVIDIA NVENC o Intel QSV;
si no, con el procesador). Escribe un MP4 fragmentado (.part.mp4) que se puede ver aunque se corte la luz; al terminar
se convierte en un MP4 normal.
"""
from __future__ import annotations

import ctypes
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .errors import AppError
from .tools import NO_WINDOW, ffmpeg_bin, fmt_hms, run, safe_name

QUALITIES = {
    "1080": {"label": "1080p · recomendada", "h": 1080, "vb": "4000k", "max": "6000k", "gb_h": 1.9},
    "720": {"label": "720p · ocupa menos", "h": 720, "vb": "2200k", "max": "3200k", "gb_h": 1.05},
    "original": {"label": "Original · sin recomprimir", "h": None, "gb_h": 3.5},
}
MIN_FREE = 1.5e9      # por debajo de esto se deja de guardar para no llenar la unidad
START_FREE = 3e9      # espacio mínimo para empezar

_encoder: str | None = None


def hw_encoder() -> str:
    """Primer codificador H.264 por hardware que funcione en este PC; si ninguno, libx264 (procesador)."""
    global _encoder
    if _encoder:
        return _encoder
    for enc in ("h264_amf", "h264_nvenc", "h264_qsv"):
        try:
            r = subprocess.run([ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                "testsrc2=s=640x360:r=30:d=0.5", "-c:v", enc, "-f", "null", "-"],
                               capture_output=True, timeout=20, creationflags=NO_WINDOW)
            if r.returncode == 0:
                _encoder = enc
                return enc
        except Exception:
            continue
    _encoder = "libx264"
    return _encoder


def encoder_label(enc: str) -> str:
    return {"h264_amf": "tarjeta AMD", "h264_nvenc": "tarjeta NVIDIA", "h264_qsv": "gráficos Intel"}.get(enc, "procesador")


def encode_args(quality: str) -> list[str]:
    q = QUALITIES.get(quality) or QUALITIES["1080"]
    if not q["h"]:
        return ["-c", "copy", "-bsf:a", "aac_adtstoasc"]
    enc = hw_encoder()
    vb, mx = q["vb"], q["max"]
    video = {
        "h264_amf": ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "vbr_peak", "-b:v", vb, "-maxrate", mx],
        "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-b:v", vb, "-maxrate", mx],
        "h264_qsv": ["-c:v", "h264_qsv", "-b:v", vb, "-maxrate", mx],
    }.get(enc, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", mx, "-bufsize", mx])
    return ["-vf", f"scale=-2:'min({q['h']},ih)',fps=30", "-pix_fmt", "yuv420p", "-g", "60", *video,
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]


# ------------------------------------------------------------------ unidades

def list_drives() -> list[dict]:
    """Unidades donde se puede guardar (discos, USB y unidades de red), con su espacio libre."""
    out = []
    if sys.platform == "win32":
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
        for i in range(26):
            if not mask & (1 << i):
                continue
            root = f"{chr(65 + i)}:\\"
            kind = k32.GetDriveTypeW(root)
            if kind not in (2, 3, 4, 6):  # extraíble, fijo, red, RAM (no CD ni desconocidas)
                continue
            try:
                du = shutil.disk_usage(root)
            except OSError:
                continue  # p. ej. lector de tarjetas vacío
            name = ctypes.create_unicode_buffer(261)
            k32.GetVolumeInformationW(root, name, 261, None, None, None, None, 0)
            label = name.value or {2: "USB", 4: "Red"}.get(kind, "Disco local")
            out.append({"root": root, "label": f"{label} ({root[:2]})", "free": du.free, "total": du.total,
                        "kind": {2: "usb", 3: "disco", 4: "red", 6: "ram"}[kind]})
    else:
        for root in ["/"] + [str(p) for p in Path("/Volumes").glob("*")] + [str(p) for p in Path("/media").glob("*/*")]:
            try:
                du = shutil.disk_usage(root)
                out.append({"root": root, "label": root, "free": du.free, "total": du.total, "kind": "disco"})
            except OSError:
                pass
    return out


def check_target(folder: str) -> Path:
    """Valida la carpeta elegida: ruta completa, se puede crear y escribir, y hay espacio para empezar."""
    folder = (folder or "").strip().strip('"')
    p = Path(folder).expanduser()
    if not folder or not p.is_absolute():
        raise AppError("Elige la unidad y la carpeta donde guardar el directo completo (por ejemplo D:\\ClipViral Directos).")
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / f".prueba_{int(time.time())}"
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as e:
        raise AppError(f"No se puede guardar en {p}. ¿La unidad está conectada y tienes permiso?", str(e))
    free = shutil.disk_usage(p).free
    if free < START_FREE:
        raise AppError(f"La unidad de {p} tiene solo {free / 1e9:.1f} GB libres. Elige otra o libera espacio.")
    return p


# ------------------------------------------------------------------ grabación

def archiver(s, folder: Path, quality: str):
    """Hilo del modo En vivo: va pasando los trozos grabados al compresor hasta que el directo termina."""
    job = s.job
    q = QUALITIES.get(quality) or QUALITIES["1080"]
    title = safe_name(s.info.get("title") or "directo", 50)
    base = f"{time.strftime('%Y-%m-%d_%H%M')}_{title}"
    part = folder / f"{base}.part.mp4"
    final = folder / f"{base}.mp4"
    errlog = s.dir / "archivo_ffmpeg.log"
    how = "sin recomprimir" if not q["h"] else f"{q['h']}p con {encoder_label(hw_encoder())}"
    s.stage("archivo", "activo", f"Esperando señal · {how}")
    job.log(f"Guardando el directo completo en {final} ({how}; ~{q['gb_h']:.1f} GB por hora).")
    with open(errlog, "wb") as ef:
        proc = subprocess.Popen(
            [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-fflags", "+genpts+discardcorrupt",
             "-f", "mpegts", "-i", "pipe:0", "-map", "0:v:0?", "-map", "0:a:0?", *encode_args(quality),
             "-movflags", "+frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", str(part)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=ef, creationflags=NO_WINDOW)
        done, saved, stopped = 0, 0.0, ""
        while True:
            segs = s.segments()
            # el último trozo puede estar escribiéndose: se espera a que llegue el siguiente o termine el directo
            usable = segs[done:] if not s.recording else segs[done:-1]
            for path, _t, dur in usable:
                try:
                    if shutil.disk_usage(folder).free < MIN_FREE:
                        stopped = "la unidad está casi llena"
                        break
                    proc.stdin.write(path.read_bytes())
                except FileNotFoundError:
                    pass  # trozo borrado (limpieza manual): se salta
                except (BrokenPipeError, OSError) as e:
                    stopped = f"el compresor se detuvo ({e})"
                    break
                done += 1
                saved += dur
                size = part.stat().st_size / 1e9 if part.exists() else 0
                s.stage("archivo", info=f"{fmt_hms(saved)} guardado · {size:.2f} GB · {folder}")
            if stopped or (not s.recording and done >= len(s.segments())):
                break
            time.sleep(2)
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=600)
        except subprocess.TimeoutExpired:
            proc.kill()
    err = errlog.read_text(encoding="utf-8", errors="replace")[-400:].strip() if errlog.exists() else ""
    if not part.exists() or part.stat().st_size < 1000:
        part.unlink(missing_ok=True)
        s.stage("archivo", "error", "No se pudo guardar el directo completo")
        job.log(f"No se pudo guardar el directo completo. {err}")
        return
    # MP4 normal (con índice al principio): se abre y se adelanta mejor en el teléfono
    s.stage("archivo", info="Terminando el archivo…")
    try:
        run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(part), "-c", "copy",
             "-movflags", "+faststart", str(final)])
        part.unlink(missing_ok=True)
        out = final
    except AppError as e:
        final.unlink(missing_ok=True)
        out = part  # el .part.mp4 ya se puede ver tal cual
        job.log(f"No se pudo terminar de convertir el archivo; queda {part.name}, que también se puede ver. {e.detail}")
    gb = out.stat().st_size / 1e9
    s.archive_ok = not stopped
    if stopped:
        s.stage("archivo", "error", f"Guardado hasta {fmt_hms(saved)}: se detuvo porque {stopped} · {out}")
        job.log(f"El directo completo se guardó solo hasta {fmt_hms(saved)} porque {stopped}: {out}")
    else:
        s.stage("archivo", "hecho", f"{fmt_hms(saved)} · {gb:.2f} GB · {out}")
        job.log(f"Directo completo guardado: {out} ({gb:.2f} GB).")
    job.update(extra={"rec_file": str(out), "rec_dir": str(folder)})
