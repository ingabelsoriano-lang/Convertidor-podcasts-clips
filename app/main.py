"""Servidor web (FastAPI). Arranca con:  python run.py"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import db, jobs, live, pipeline
from .ai import active_label, get_provider
from .config import (APP_NAME, ASSETS, DATA, DEFAULT_PROMPT, DOWNLOADS, LIVE, MODELS, PROVIDERS, STATIC, TEMP,
                     UPLOADS, get_api_key, load_settings, output_dir, save_settings, set_api_key)
from .errors import AppError
from .render import INTRO_STYLES
from .tools import check_tools, dir_size, probe
from .tts import VOICES

def _quiet_disconnects(loop, context):
    """En Windows, cuando el navegador corta una conexión (cerrar la pestaña, saltar en un video, terminar el
    seguimiento de una tarea) asyncio imprime 'ConnectionResetError [WinError 10054]'. Es inofensivo: se ignora."""
    if isinstance(context.get("exception"), (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return
    loop.default_exception_handler(context)


@asynccontextmanager
async def _lifespan(_app):
    asyncio.get_running_loop().set_exception_handler(_quiet_disconnects)
    yield


app = FastAPI(title=APP_NAME, lifespan=_lifespan)
db.init()

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts", ".mpg", ".mpeg", ".wmv"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}


@app.middleware("http")
async def no_cache_static(request: Request, call_next):
    """Que el navegador siempre revise si hay una versión nueva de la interfaz."""
    resp = await call_next(request)
    if request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.exception_handler(AppError)
async def app_error(_req: Request, exc: AppError):
    return JSONResponse({"error": exc.message, "detail": exc.detail}, status_code=400)


# ------------------------------------------------------------------ estado general

@app.get("/api/status")
def status():
    st = load_settings()
    prov = get_provider()
    return {
        "app": APP_NAME, "ai_label": active_label(), "provider": st["provider"],
        "model": prov.model, "key_set": bool(get_api_key(st["provider"])), "tools": check_tools(),
        "voices": VOICES, "intro_styles": {k: v[3] for k, v in INTRO_STYLES.items()},
    }


# ------------------------------------------------------------------ subidas

async def _save_upload(f: UploadFile, folder: Path, allowed: set[str]) -> Path:
    ext = Path(f.filename or "").suffix.lower()
    if ext not in allowed:
        raise AppError(f"Formato no admitido ({ext or 'sin extensión'}). Usa: {', '.join(sorted(allowed))}.")
    dst = folder / f"{uuid.uuid4().hex[:10]}{ext}"
    with dst.open("wb") as out:
        while chunk := await f.read(4 * 1024 * 1024):
            out.write(chunk)
    return dst


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    dst = await _save_upload(file, UPLOADS, VIDEO_EXT)
    try:
        info = await asyncio.to_thread(probe, dst)
    except AppError:
        dst.unlink(missing_ok=True)
        raise
    return {"upload_id": dst.name, "name": file.filename, "duration": info["duration"],
            "size_mb": round(dst.stat().st_size / 1e6, 1)}


@app.post("/api/logo")
async def upload_logo(file: UploadFile = File(...)):
    dst = await _save_upload(file, ASSETS, IMAGE_EXT)
    return {"logo_path": str(dst), "url": f"/media/asset/{dst.name}"}


@app.get("/media/asset/{name}")
def asset(name: str):
    p = ASSETS / Path(name).name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


# ------------------------------------------------------------------ tareas

@app.post("/api/jobs/create")
async def create_job(req: Request):
    p = await req.json()
    if not p.get("url") and not p.get("upload_id"):
        raise AppError("Pega una URL o sube un video de tu PC.")
    if p.get("url"):
        from .download import detect_platform
        detect_platform(p["url"])
    from .tools import ffmpeg_bin
    ffmpeg_bin()
    job = jobs.start("crear", p, pipeline.run_create)
    return {"job_id": job.id}


@app.get("/api/jobs/{job_id}")
def job_state(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Tarea no encontrada")
    return job.snapshot()


async def _sse(job, interval: float = 10):
    version, log_idx = -1, 0
    while True:
        version = await asyncio.to_thread(job.wait_change, version, interval)
        snap = job.snapshot(log_idx)
        log_idx = snap["log_count"]
        yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"
        if snap["status"] in ("listo", "error", "cancelado"):
            break
        await asyncio.sleep(0.25)


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Tarea no encontrada")
    return StreamingResponse(_sse(job), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str):
    job = jobs.get(job_id)
    if job:
        job.cancel()
    return {"ok": True}


@app.get("/api/jobs/{job_id}/zip")
def job_zip(job_id: str):
    clips = db.list_clips(job_id=job_id)
    files = [Path(c["path"]) for c in clips if c.get("path") and Path(c["path"]).exists()]
    if not files:
        raise AppError("No hay clips para descargar.")
    zpath = TEMP / f"clips_{job_id}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
        for f in files:
            z.write(f, f.name)
    return FileResponse(zpath, filename=f"clips_{time.strftime('%Y%m%d_%H%M')}.zip", media_type="application/zip")


# ------------------------------------------------------------------ biblioteca

@app.get("/api/clips")
def clips(search: str = "", source: str = "", date_from: str = "", date_to: str = "", session_id: str = ""):
    def ts(d, end=False):
        if not d:
            return None
        t = time.mktime(time.strptime(d, "%Y-%m-%d"))
        return t + 86399 if end else t
    rows = db.list_clips(search.strip(), source, ts(date_from), ts(date_to, True), session_id=session_id)
    return [pipeline.clip_public(r) for r in rows]


@app.get("/api/clips/{clip_id}")
def clip_detail(clip_id: str):
    c = db.get_clip(clip_id)
    if not c:
        raise HTTPException(404, "Clip no encontrado")
    meta = c.get("meta") or {}
    rs, re_ = float(meta.get("rel_start", c["start"])), float(meta.get("rel_end", c["end"]))
    words = [w["w"] for w in meta.get("words", []) if rs - 0.05 <= w["s"] < re_]
    return {**pipeline.clip_public(c), "transcript": c.get("transcript"), "decisions": meta.get("decisions", []),
            "source_url": c.get("source_url"), "chat": meta.get("chat"), "sub_text": " ".join(words),
            "has_hook": bool(meta.get("rel_hook")), "src_ok": bool(meta.get("src") and Path(meta["src"]).exists())}


@app.post("/api/clips/{clip_id}/caption")
async def clip_caption(clip_id: str):
    """Genera (o regenera) la descripción y los hashtags para publicar el clip."""
    c = db.get_clip(clip_id)
    if not c:
        raise HTTPException(404)
    prov = get_provider()
    if prov.name == "local":
        raise AppError("Para escribir la descripción hace falta una IA: configura tu clave en 'Ajustes de IA'.")
    from .selector import make_caption
    d = await asyncio.to_thread(make_caption, prov, c.get("title", ""), c.get("transcript") or "")
    meta = c.get("meta") or {}
    db.update_clip(clip_id, meta={**meta, "caption": d["descripcion"], "hashtags": d["hashtags"]})
    return {"caption": d["descripcion"], "hashtags": d["hashtags"], "title": d["titulo"]}


@app.post("/api/clips/{clip_id}/edit")
async def clip_edit(clip_id: str, req: Request):
    body = await req.json()
    c = db.get_clip(clip_id)
    if not c:
        raise HTTPException(404)
    meta = c.get("meta") or {}
    only_text = (not float(body.get("d_start") or 0) and not float(body.get("d_end") or 0)
                 and (body.get("title") or "").strip().upper() == c.get("title")
                 and body.get("text") is None and bool(body.get("hook", True)) == bool(meta.get("rel_hook")))
    if only_text:  # solo cambió la descripción o los hashtags: no hace falta volver a renderizar
        from .selector import clean_tags
        db.update_clip(clip_id, meta={**meta, "caption": str(body.get("caption", "")).strip(),
                                      "hashtags": clean_tags(body.get("hashtags"))})
        return {"saved": True, "clip": pipeline.clip_public(db.get_clip(clip_id))}
    pipeline.clip_source(c)  # avisa ya si el original se borró
    if "hashtags" in body:
        from .selector import clean_tags
        body["hashtags"] = clean_tags(body["hashtags"])
    job = jobs.start("editar", {"clip_id": clip_id, **body}, pipeline.run_edit)
    return {"job_id": job.id}


@app.post("/api/clips/{clip_id}/more")
async def clip_more(clip_id: str, req: Request):
    body = await req.json()
    c = db.get_clip(clip_id)
    if not c:
        raise HTTPException(404)
    job = jobs.start("crear", {"clip_id": clip_id, "count": body.get("count"), "clip_dur": body.get("clip_dur"),
                               "style": body.get("style"), "quality": body.get("quality")}, pipeline.run_more)
    return {"job_id": job.id}


def _delete_clip(clip_id: str) -> bool:
    c = db.get_clip(clip_id)
    if not c:
        return False
    for k in ("path", "thumb", "preview"):
        if c.get(k) and not db.path_in_use(c[k], clip_id):
            try:
                Path(c[k]).unlink(missing_ok=True)
            except OSError:  # p. ej. el video está abierto en otro programa
                pass
    db.delete_clip(clip_id)
    jobs.forget_clip(clip_id)
    return True


@app.delete("/api/clips/{clip_id}")
def clip_delete(clip_id: str):
    if not _delete_clip(clip_id):
        raise HTTPException(404)
    return {"ok": True}


@app.post("/api/clips/delete")
async def clips_delete_many(req: Request):
    ids = (await req.json()).get("ids") or []
    if not isinstance(ids, list) or not ids:
        raise AppError("No seleccionaste ningún clip.")
    deleted = sum(1 for i in ids[:1000] if _delete_clip(str(i)))
    return {"deleted": deleted}


@app.post("/api/clips/{clip_id}/narrate")
async def clip_narrate(clip_id: str, req: Request):
    body = {}
    try:
        body = await req.json()
    except Exception:
        pass
    if not db.get_clip(clip_id):
        raise HTTPException(404)
    style = {"voice_mode": "narra", **(body.get("style") or {})}
    job = jobs.start("narrar", {"clip_id": clip_id, "style": style}, pipeline.run_rerender)
    return {"job_id": job.id}


@app.get("/api/clips/{clip_id}/frames")
async def clip_frames(clip_id: str):
    """Fotogramas del video ORIGINAL (16:9) para elegir a quién encuadrar."""
    c = db.get_clip(clip_id)
    if not c:
        raise HTTPException(404)
    src, start, end = pipeline.clip_source(c)
    folder = TEMP / "frames"
    folder.mkdir(exist_ok=True)
    from .tools import ffmpeg_bin, run

    frames = []
    for k, f in enumerate((0.15, 0.4, 0.65, 0.9)):
        t = start + (end - start) * f
        out = folder / f"{clip_id}_{k}.jpg"
        await asyncio.to_thread(run, [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}",
                                      "-i", str(src), "-frames:v", "1", "-vf", "scale=960:-2", "-q:v", "4", str(out)])
        frames.append({"url": f"/media/frame/{clip_id}/{k}?t={int(time.time())}", "time": round(t - start, 1)})
    info = await asyncio.to_thread(probe, src)
    st = c.get("style") or {}
    return {"frames": frames, "width": info["width"], "height": info["height"],
            "focus": {"x": st.get("focus_x"), "y": st.get("focus_y"), "zoom": st.get("focus_zoom") or 1.0}}


@app.get("/media/frame/{clip_id}/{k}")
def media_frame(clip_id: str, k: int):
    p = TEMP / "frames" / f"{Path(clip_id).name}_{int(k)}.jpg"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


@app.post("/api/clips/{clip_id}/reframe")
async def clip_reframe(clip_id: str, req: Request):
    body = await req.json()
    c = db.get_clip(clip_id)
    if not c:
        raise HTTPException(404)
    pipeline.clip_source(c)  # avisa ya si el original se borró
    try:
        x, y = float(body["x"]), float(body["y"])
        zoom = float(body.get("zoom") or 1.0)
    except (KeyError, TypeError, ValueError):
        raise AppError("Toca a la persona en la imagen para elegir el encuadre.")
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise AppError("El punto elegido está fuera de la imagen.")
    job = jobs.start("encuadre", {"clip_id": clip_id, "x": x, "y": y, "zoom": zoom}, pipeline.run_reframe)
    return {"job_id": job.id}


def _clip_file(clip_id: str, key: str) -> Path:
    c = db.get_clip(clip_id)
    if not c or not c.get(key) or not Path(c[key]).exists():
        raise HTTPException(404, "Archivo no encontrado")
    return Path(c[key])


@app.get("/media/clip/{clip_id}")
def media_clip(clip_id: str):
    return FileResponse(_clip_file(clip_id, "path"), media_type="video/mp4")


@app.get("/media/preview/{clip_id}")
def media_preview(clip_id: str):
    return FileResponse(_clip_file(clip_id, "preview"), media_type="video/mp4")


@app.get("/media/thumb/{clip_id}")
def media_thumb(clip_id: str):
    return FileResponse(_clip_file(clip_id, "thumb"), media_type="image/jpeg")


@app.get("/api/clips/{clip_id}/download")
def clip_download(clip_id: str):
    p = _clip_file(clip_id, "path")
    return FileResponse(p, filename=p.name, media_type="video/mp4")


# ------------------------------------------------------------------ en vivo

@app.post("/api/live/start")
async def live_start(req: Request):
    p = await req.json()
    from .tools import ffmpeg_bin
    ffmpeg_bin()
    if p.get("full_rec"):
        from .archive import QUALITIES, check_target
        p["rec_dir"] = str(await asyncio.to_thread(check_target, p.get("rec_dir") or ""))
        if p.get("rec_quality") not in QUALITIES:
            p["rec_quality"] = "1080"
    job = live.start(p)
    return {"job_id": job.id, "player": live.player_info(p.get("url", ""))}


@app.get("/api/drives")
async def drives():
    """Unidades para guardar el directo completo, calidades disponibles y con qué se comprime."""
    from .archive import QUALITIES, encoder_label, hw_encoder, list_drives
    enc = await asyncio.to_thread(hw_encoder)
    return {"drives": await asyncio.to_thread(list_drives), "encoder": encoder_label(enc),
            "qualities": [{"id": k, "label": v["label"], "gb_h": v["gb_h"]} for k, v in QUALITIES.items()]}


@app.post("/api/live/{job_id}/open_recording")
def live_open_recording(job_id: str):
    """Abre en el Explorador la carpeta donde se guardó el directo completo."""
    job = jobs.get(job_id)
    folder = (job.extra or {}).get("rec_dir") if job else None
    if not folder or not Path(folder).is_dir():
        raise AppError("Todavía no hay grabación completa de este directo.")
    import os
    import subprocess
    rec = (job.extra or {}).get("rec_file")
    if os.name == "nt" and rec and Path(rec).exists():
        subprocess.Popen(["explorer", "/select,", str(Path(rec))])
    elif os.name == "nt":
        os.startfile(folder)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", folder])
    return {"ok": True}


@app.post("/api/live/{job_id}/more")
async def live_more(job_id: str, req: Request):
    """Pide más clips a un directo en marcha sin parar la grabación."""
    n = int((await req.json()).get("count") or 0)
    if not 1 <= n <= 200:
        raise AppError("Elige entre 1 y 200 clips.")
    return live.add_clips(job_id, n)


@app.post("/api/live/{job_id}/stop")
def live_stop(job_id: str):
    job = jobs.get(job_id)
    if job:
        job.cancel()
    return {"ok": True}


@app.post("/api/live/{job_id}/summary")
async def live_summary(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404)
    text = await asyncio.to_thread(live.summary, job)
    return {"summary": text}


@app.get("/live/{job_id}/{name}")
def live_file(job_id: str, name: str):
    p = LIVE / Path(job_id).name / Path(name).name
    if not p.exists():
        raise HTTPException(404)
    mt = "application/vnd.apple.mpegurl" if p.suffix == ".m3u8" else "video/mp2t"
    return FileResponse(p, media_type=mt, headers={"Cache-Control": "no-cache"})


# ------------------------------------------------------------------ ajustes de IA

@app.get("/api/settings")
def get_settings():
    st = load_settings()
    keys = {}
    for p in PROVIDERS:
        k = get_api_key(p)
        keys[p] = {"set": bool(k), "hint": f"…{k[-4:]}" if len(k) > 8 else ""}
    cur = keys.get(st["provider"], {"set": False, "hint": ""})
    return {**st, "providers": PROVIDERS, "keys": keys, "key_set": cur["set"], "key_hint": cur["hint"],
            "default_prompt": DEFAULT_PROMPT}


@app.post("/api/settings")
async def post_settings(req: Request):
    body = await req.json()
    if "api_key" in body:
        k = (body.pop("api_key") or "").strip()
        if k:
            set_api_key(body.get("provider") or load_settings()["provider"], k)
    if "output_dir" in body:
        try:
            Path(body["output_dir"]).expanduser().mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise AppError("No se pudo usar esa carpeta de salida. Revisa la ruta.", str(e))
    if "min_score" in body:
        body["min_score"] = max(0.0, min(10.0, float(body["min_score"])))
    if "live_interval_min" in body:
        body["live_interval_min"] = max(1, min(30, int(body["live_interval_min"])))
    save_settings(body)
    return get_settings()


@app.post("/api/settings/test")
async def test_ai():
    prov = get_provider()
    if prov.name == "local":
        if load_settings()["provider"] == "local":
            raise AppError("Elegiste 'Sin IA': no hay nada que probar, funciona sin conexión.")
        raise AppError("Falta la clave de API de este proveedor: mientras tanto se usa 'Sin IA'.")
    t0 = time.time()
    txt = await asyncio.to_thread(prov.text, "Responde solo con la palabra OK.", "Prueba de conexión", 200)
    model = prov.model
    if getattr(prov, "switched", ""):
        model += f" (el elegido no respondió, así que se probó este; elígelo en Modelo y guarda)"
    return {"ok": True, "reply": txt[:80], "seconds": round(time.time() - t0, 1), "model": model}


# ------------------------------------------------------------------ almacenamiento

@app.get("/api/storage")
def storage():
    out = output_dir()
    items = [
        ("Descargas (videos originales)", DOWNLOADS), ("Videos subidos", UPLOADS), ("Grabaciones en vivo", LIVE),
        ("Clips creados", out), ("Temporales", TEMP), ("Modelos de IA local", MODELS),
    ]
    rows = [{"label": l, "path": str(p), "bytes": dir_size(p)} for l, p in items]
    unused = _unused_models()
    disk = shutil.disk_usage(out)
    return {"items": rows, "output_dir": str(out), "free": disk.free, "total": disk.total, "data_dir": str(DATA),
            "unused_models": [p.name.split("faster-whisper-")[-1] for p in unused],
            "unused_models_bytes": sum(dir_size(p) for p in unused),
            "temp_bytes": dir_size(TEMP), "cache_bytes": sum(p.stat().st_size for p in TEMP.glob("transcript_*"))}


class _Report:
    """Resultado de una limpieza: lo liberado, lo que se dejó a propósito y lo que Windows no dejó borrar."""

    def __init__(self):
        self.freed = 0
        self.deleted = 0
        self.kept = 0        # en uso por una tarea en curso (o caché que se conserva a propósito)
        self.failed: list[str] = []


def _wipe(folder: Path, rep: "_Report", keep=lambda p: False) -> None:
    if not folder.exists():
        return
    for p in list(folder.iterdir()):
        if keep(p):
            rep.kept += 1
            continue
        size = dir_size(p) if p.is_dir() else p.stat().st_size
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            rep.freed += size
            rep.deleted += 1
        except OSError:
            # p. ej. el video está abierto en un reproductor: se borra lo que se pueda de dentro
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
                rep.freed += max(0, size - dir_size(p)) if p.exists() else size
            rep.failed.append(p.name)


def _in_use_guard():
    """Archivos que un trabajo en curso puede estar usando: no se tocan al limpiar.
    Se protege todo lo creado desde que empezó el trabajo activo más antiguo (renders r_*, audio .wav,
    descargas, tramos recortados…) y el video original de los clips que se están regenerando."""
    running = [j for j in jobs.JOBS.values() if j.status in ("en_cola", "trabajando")]
    if not running:
        return lambda p: False
    since = min(j.started for j in running) - 120
    srcs = set()
    for j in running:
        cid = (j.params or {}).get("clip_id")
        c = db.get_clip(cid) if cid else None
        if c and (c.get("meta") or {}).get("src"):
            srcs.add(str(Path(c["meta"]["src"]).resolve()))

    def busy(p: Path) -> bool:
        try:
            if str(p.resolve()) in srcs or p.stat().st_mtime >= since:
                return True
            # carpetas: basta con que algo dentro sea reciente
            return p.is_dir() and any(x.stat().st_mtime >= since for x in p.rglob("*"))
        except OSError:
            return True
    return busy


def _unused_models() -> list[Path]:
    """Modelos de transcripción descargados que no son el elegido en 'Ajustes de IA'."""
    size = load_settings().get("whisper_model", "")
    return [p for p in MODELS.glob("models--*--faster-whisper-*")
            if p.is_dir() and not p.name.endswith(f"faster-whisper-{size}")]


@app.post("/api/storage/clean")
async def storage_clean(req: Request):
    body = await req.json()
    what = body.get("what", "temp")
    active = live.active_ids()
    busy = _in_use_guard()
    rep = _Report()
    if what == "temp":
        _wipe(TEMP, rep, keep=lambda p: p.name.startswith("transcript_") or busy(p))
        _wipe(LIVE, rep, keep=lambda p: p.name in active)
        rep.kept -= sum(1 for p in TEMP.glob("transcript_*"))  # la caché se conserva a propósito: no es 'en uso'
    elif what == "downloads":
        _wipe(DOWNLOADS, rep, keep=busy)
        _wipe(UPLOADS, rep, keep=busy)
    elif what == "cache":
        _wipe(TEMP, rep, keep=busy)
    elif what == "models":
        unused = {p.name for p in _unused_models()}
        _wipe(MODELS, rep, keep=lambda p: p.name not in unused)
        rep.kept = 0
    else:
        raise AppError("Opción de limpieza desconocida.")
    return {"freed": rep.freed, "deleted": rep.deleted, "kept": max(0, rep.kept), "failed": rep.failed[:10],
            "nfailed": len(rep.failed)}


# ------------------------------------------------------------------ frontend

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
