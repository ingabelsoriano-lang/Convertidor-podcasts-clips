"""Modo En vivo: graba un directo, lo transcribe por tramos, busca momentos virales
(transcripción + picos del chat de Kick/Twitch) y crea los clips solos."""
from __future__ import annotations

import asyncio
import json
import queue
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db, jobs
from .ai import LocalProvider, get_provider
from .config import LIVE, load_settings
from .download import detect_platform, live_info
from .errors import AppError, Cancelled
from .jobs import Job
from .pipeline import _decisions, _disc, clip_filename, clip_public
from .render import quick_preview, render_clip
from .selector import find_moments
from .tools import NO_WINDOW, ffmpeg_bin, fmt_hms, run
from .transcribe import extract_audio, get_model, transcribe_audio

STAGES = [
    ("conectar", "Conectando con el directo"),
    ("grabar", "Grabando"),
    ("transcribir", "Transcribiendo"),
    ("buscar", "Buscando momentos virales"),
    ("crear", "Creando clips"),
]
CHUNK_SEC = 30.0        # se transcribe cada ~30 s de directo
PER_REVIEW = 2          # máximo de clips por revisión

_active: set[str] = set()
_SESSIONS: dict[str, "Session"] = {}


def active_ids() -> set[str]:
    return set(_active)


def player_info(url: str) -> dict:
    """Cómo incrustar el reproductor oficial del directo."""
    try:
        platform = detect_platform(url)
    except AppError:
        return {"type": "none"}
    u = urlparse(url)
    parts = [p for p in u.path.split("/") if p]
    if platform == "youtube":
        vid = parse_qs(u.query).get("v", [""])[0]
        if not vid and parts and parts[0] in ("live", "shorts") and len(parts) > 1:
            vid = parts[1]
        if not vid and u.hostname and "youtu.be" in u.hostname and parts:
            vid = parts[0]
        if vid:
            return {"type": "iframe", "src": f"https://www.youtube.com/embed/{vid}?autoplay=1&mute=1"}
        return {"type": "pending"}
    if platform == "twitch" and parts:
        return {"type": "iframe", "src": f"https://player.twitch.tv/?channel={parts[0]}&parent=localhost&parent=127.0.0.1&muted=true&autoplay=true"}
    if platform == "kick" and parts:
        return {"type": "iframe", "src": f"https://player.kick.com/{parts[0]}?muted=true&autoplay=true"}
    return {"type": "none"}


def add_clips(job_id: str, n: int) -> dict:
    """Sube el máximo de un directo en marcha: n clips más a partir de ahora (lo ya creado no cuenta)."""
    s = _SESSIONS.get(job_id)
    if not s or s.ended or s.job.cancelled():
        raise AppError("Este directo ya terminó. Para más clips, empieza otro o usa 'Buscar más' en la biblioteca.")
    s.job.params["max_clips"] = len(s.chosen) + n
    s.job.log(f"Pediste {n} clips más: el límite ahora es {s.job.params['max_clips']}. "
              f"Se buscarán en lo que se grabó desde el último clip y en lo que siga.")
    s.wake.set()
    s.push(max_clips=s.job.params["max_clips"], chosen=len(s.chosen))
    return {"max_clips": s.job.params["max_clips"]}


def start(params: dict) -> Job:
    url = (params.get("url") or "").strip()
    if not url.lower().endswith(".m3u8"):
        detect_platform(url)
    job = jobs.start("vivo", params, run_live)
    return job


# ------------------------------------------------------------------ sesión

class Session:
    def __init__(self, job: Job):
        self.job = job
        _SESSIONS[job.id] = self
        self.dir = LIVE / job.id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.words: list[dict] = []
        self.words_lock = threading.Lock()
        self.transcribed_until = 0.0
        self.analyzed_until = 0.0
        self.reviews = 0
        self.chat: list[float] = []          # instantes (s desde el inicio de la grabación)
        self.chat_samples: list[str] = []
        self.chat_status = ""
        self.rec_start = 0.0
        self.rec_end = 0.0
        self.rec_proc: subprocess.Popen | None = None
        self.recording = False
        self.ended = False
        self.chosen: list[dict] = []
        self.clip_q: queue.Queue = queue.Queue()
        self.in_queue = 0
        self.ready = 0
        stages = list(STAGES)
        if job.params.get("full_rec"):
            stages.insert(2, ("archivo", "Guardando el directo completo"))
        self.stages = {k: {"key": k, "label": l, "state": "pendiente", "info": ""} for k, l in stages}
        self.info: dict = {}
        self.archive_ok = False
        self.wake = threading.Event()      # 'pedir más clips': revisa enseguida en vez de esperar

    def stage(self, key, state=None, info=None):
        s = self.stages[key]
        if state:
            s["state"] = state
        if info is not None:
            s["info"] = info
        self.push()

    def push(self, **extra):
        self.job.update(extra={"stages": list(self.stages.values()),
                               "rec_seconds": int(self.recorded_seconds()),
                               "chat_count": len(self.chat), "reviews": self.reviews, **extra})

    # ---- segmentos HLS grabados: [(archivo, inicio, duración)]
    def segments(self) -> list[tuple[Path, float, float]]:
        pl = self.dir / "index.m3u8"
        if not pl.exists():
            return []
        out, t, dur = [], 0.0, None
        for line in pl.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("#EXTINF:"):
                dur = float(line[8:].split(",")[0])
            elif line and not line.startswith("#") and dur is not None:
                out.append((self.dir / line.strip(), t, dur))
                t += dur
                dur = None
        return out

    def recorded_seconds(self) -> float:
        return sum(dur for _path, _start, dur in self.segments())


def run_live(job: Job):
    job.graceful = True
    s = Session(job)
    _active.add(job.id)
    p = job.params
    try:
        s.stage("conectar", "activo", "Buscando la señal…")
        url = p["url"].strip()
        if url.lower().endswith(".m3u8"):
            info = {"stream_url": url, "headers": {}, "title": "Directo (m3u8)", "platform": "otro", "channel": "", "video_id": ""}
        else:
            info = live_info(url)
        s.info = info
        player = player_info(url)
        if player["type"] == "pending" and info.get("video_id"):
            player = {"type": "iframe", "src": f"https://www.youtube.com/embed/{info['video_id']}?autoplay=1&mute=1"}
        job.update(extra={"title": info["title"], "platform": info["platform"], "player": player,
                          "hls": f"/live/{job.id}/index.m3u8"})
        db.save_session({"id": job.id, "url": url, "title": info["title"], "platform": info["platform"],
                         "started_at": time.time()})
        s.stage("conectar", "hecho", f"{info['platform'].capitalize()} · {info['title'][:60]}")
        job.log(f"Conectado: {info['title']}")
        threads = [threading.Thread(target=f, args=(s,), daemon=True) for f in (_transcriber, _analyzer, _clipper)]
        if p.get("full_rec"):
            from .archive import archiver
            threads.append(threading.Thread(target=archiver, args=(s, Path(p["rec_dir"]), p.get("rec_quality") or "1080"),
                                            daemon=True))
        if info["platform"] in ("twitch", "kick") and info.get("channel"):
            threads.append(threading.Thread(target=_chat, args=(s, info), daemon=True))
        else:
            s.chat_status = "Chat no disponible (solo Kick y Twitch)"
        _record(s, info, threads)
    finally:
        _active.discard(job.id)
        db.save_session({"id": job.id, "url": p.get("url"), "title": s.info.get("title"), "platform": s.info.get("platform"),
                         "started_at": s.rec_start or job.started, "ended_at": time.time(),
                         "summary": job.extra.get("summary"), "stats": {"clips": s.ready, "reviews": s.reviews,
                                                                        "chat": len(s.chat)}})


def _target_duration(url: str, headers: dict) -> float:
    """Duración de cada trozo en la lista HLS del directo (YouTube: 5 s; Twitch/Kick: 2 s)."""
    try:
        req = urllib.request.Request(url, headers=headers)
        txt = urllib.request.urlopen(req, timeout=10).read(200_000).decode("utf-8", "ignore")
        if "#EXT-X-STREAM-INF" in txt:  # lista maestra: se mira la primera variante
            sub = next(l for l in txt.splitlines() if l and not l.startswith("#"))
            req = urllib.request.Request(urllib.parse.urljoin(url, sub), headers=headers)
            txt = urllib.request.urlopen(req, timeout=10).read(200_000).decode("utf-8", "ignore")
        m = re.search(r"#EXT-X-TARGETDURATION:(\d+(?:\.\d+)?)", txt)
        return max(1.0, float(m.group(1))) if m else 5.0
    except Exception:
        return 5.0


def _record(s: Session, info: dict, threads: list[threading.Thread]):
    job = s.job
    headers = "".join(f"{k}: {v}\r\n" for k, v in (info.get("headers") or {}).items())
    s.rec_start = time.time()
    s.recording = True
    s.stage("grabar", "activo", "0:00 grabado")
    for t in threads:
        t.start()
    retries = 0
    seg_start = 0
    err = ""
    cuts, lost = 0, 0.0
    back = 1                 # al empezar: el trozo más reciente. Tras un corte: se retrocede para rellenar el hueco
    last_seg = None          # cuándo llegó el último trozo (para saber cuánto se perdió en un corte)
    stall_limit = 30         # una señal sana publica un trozo cada 10 s; 30 s sin avance = atasco
    errlog = s.dir / "grabar_ffmpeg.log"
    while not job.cancelled():
        cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y"]

        def inp(url):
            opts = ["-headers", headers] if headers else []
            return opts + ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                           "-rw_timeout", "20000000", "-live_start_index", str(-back), "-i", url]
        cmd += inp(info["stream_url"])
        if info.get("audio_url"):  # YouTube: video y audio vienen por separado
            cmd += inp(info["audio_url"]) + ["-map", "0:v:0", "-map", "1:a:0"]
        else:
            cmd += ["-map", "0:v:0?", "-map", "0:a:0?"]
        cmd += ["-c", "copy", "-f", "hls", "-hls_time", "10", "-hls_list_size", "0", "-hls_playlist_type", "event",
                "-start_number", str(seg_start), "-hls_flags", "append_list+omit_endlist",
                "-hls_segment_filename", str(s.dir / "seg_%05d.ts"), str(s.dir / "index.m3u8")]
        # los mensajes de ffmpeg van a un archivo: una tubería sin leer se llena y deja a ffmpeg colgado
        ef = open(errlog, "ab")
        s.rec_proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=ef,
                                      creationflags=NO_WINDOW)
        progress_count = len(s.segments())
        last_progress = time.monotonic()
        stalled = False
        while s.rec_proc.poll() is None and not job.cancelled():
            time.sleep(1)
            current_count = len(s.segments())
            if current_count > progress_count:
                progress_count = current_count
                last_progress = last_seg = time.monotonic()
                retries = 0
            elif time.monotonic() - last_progress >= stall_limit:
                stalled = True
                job.log(f"La señal no genera segmentos desde hace {stall_limit} s. Reiniciando la captura…")
                try:
                    s.rec_proc.terminate()
                    s.rec_proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    s.rec_proc.kill()
                    s.rec_proc.wait(timeout=5)
                except OSError:
                    pass
                break
            secs = int(s.recorded_seconds())
            extra = f" · {cuts} cortes de YouTube/plataforma recuperados" if cuts else ""
            s.stage("grabar", info=f"{fmt_hms(secs)} grabado{extra}")
        if job.cancelled():
            try:
                s.rec_proc.stdin.write(b"q")
                s.rec_proc.stdin.flush()
                s.rec_proc.wait(8)
            except Exception:
                s.rec_proc.kill()
            ef.close()
            break
        ef.close()
        try:
            err = errlog.read_bytes()[-300:].decode("utf-8", "replace").strip()
        except OSError:
            err = ""
        if not stalled and not s.segments() and time.time() - s.rec_start < 40:
            # todavía no llegó la señal: esperamos sin gastar reintentos
            time.sleep(3)
            continue
        retries += 1
        if retries > 3:
            job.log("La señal del directo terminó o no se pudo recuperar después de 3 intentos.")
            s.stage("grabar", "error", "La señal terminó o no se pudo recuperar")
            break
        reason = "La señal se quedó parada" if stalled else "La señal del directo se cortó"
        s.stage("grabar", info=f"{fmt_hms(s.recorded_seconds())} grabado · reconectando…")
        job.log(f"{reason}. Reconectando (intento {retries} de 3)… {err[-160:]}")
        time.sleep(2)
        seg_start = len(s.segments())
        try:
            if not info["stream_url"].lower().endswith(".m3u8") or info.get("platform") != "otro":
                fresh = live_info(job.params["url"].strip())
                info["stream_url"], info["headers"] = fresh["stream_url"], fresh["headers"]
                info["audio_url"] = fresh.get("audio_url", "")
        except AppError as e:
            job.log(e.message)
            s.stage("grabar", "error", "El directo terminó")
            break
        if last_seg is not None:
            # se retrocede en la lista del directo lo que se perdió (YouTube guarda ~1 h; otras plataformas menos:
            # ffmpeg empieza en lo más antiguo que haya). Puede repetirse algún segundo; es mejor que perderlo.
            gap = time.monotonic() - last_seg
            td = _target_duration(info["stream_url"], info.get("headers") or {})
            back = max(1, min(900, int(gap / td) + 2))
            cuts += 1
            lost += gap
            job.log(f"Se recupera desde ~{fmt_hms(back * td)} atrás para no perder lo emitido durante el corte.")
    s.recording = False
    s.rec_end = time.time()
    if s.stages["grabar"]["state"] != "error":
        s.stage("grabar", "hecho", f"{fmt_hms(s.recorded_seconds())} grabado")
    s.ended = True
    job.log("Grabación detenida. Terminando lo pendiente…")
    for t in threads:
        t.join(timeout=3600)
    if job.params.get("full_rec") and job.params.get("rec_cleanup") and s.archive_ok:
        # la copia temporal a calidad original ya no hace falta: los clips tienen su propio archivo (src_*.mp4)
        freed = 0
        for f in list(s.dir.glob("seg_*.ts")) + [s.dir / "index.m3u8"]:
            try:
                freed += f.stat().st_size
                f.unlink()
            except OSError:
                pass
        job.log(f"Se borró la grabación temporal a calidad original ({freed / 1e9:.2f} GB): el directo completo ya "
                f"está guardado y los clips conservan su propio archivo.")
    s.push()
    if not s.segments() and not job.cancelled():
        raise AppError("No llegó señal del directo. Puede que esté caído o que la plataforma bloquee la grabación.", err)
    job.update(stage="Directo terminado")


# ------------------------------------------------------------------ transcripción por tramos

def _transcriber(s: Session):
    job = s.job
    st = load_settings()
    s.stage("transcribir", "activo", "Cargando modelo…")
    try:
        get_model(cancel=job.cancelled, log=job.log)
    except Cancelled:
        s.stage("transcribir", "hecho", "Cancelado")
        return
    except AppError as e:
        s.stage("transcribir", "error", e.message)
        job.log(e.message)
        return
    done_idx = 0
    s.stage("transcribir", info="Esperando audio…")
    while True:
        segs = s.segments()
        pending = segs[done_idx:]
        # el último segmento puede estar escribiéndose: lo dejamos salvo que la grabación terminó
        usable = pending if not s.recording else pending[:-1] if len(pending) > 1 else []
        total = sum(d for _, _, d in usable)
        if usable and (total >= CHUNK_SEC or not s.recording):
            chunk = []
            acc = 0.0
            for seg in usable:
                chunk.append(seg)
                acc += seg[2]
                if acc >= CHUNK_SEC:
                    break
            t0 = chunk[0][1]
            wav = s.dir / f"chunk_{done_idx}.wav"
            try:
                src = "concat:" + "|".join(str(c[0]) for c in chunk)
                extract_audio(src, wav)
                data = transcribe_audio(wav, st["language"], offset=t0, beam_size=1)
                with s.words_lock:
                    s.words.extend(data["words"])
            except Exception as e:
                job.log(f"No se pudo transcribir un tramo: {e}")
            finally:
                wav.unlink(missing_ok=True)
            done_idx += len(chunk)
            s.transcribed_until = t0 + acc
            s.stage("transcribir", info=f"hasta el minuto {int(s.transcribed_until // 60)}")
            continue
        if not s.recording and not pending:
            break
        if job.cancelled() and not s.recording and not usable:
            break
        time.sleep(2)
    s.stage("transcribir", "hecho", f"{int(s.transcribed_until // 60)} min transcritos")


# ------------------------------------------------------------------ análisis periódico

def chat_rate(s: Session, a: float, b: float) -> tuple[float, float]:
    """(mensajes/10s en [a,b], media general)."""
    if not s.chat:
        return 0.0, 0.0
    span = max(10.0, (s.chat[-1] if s.chat else 10) - 0)
    base = len(s.chat) / span * 10
    n = sum(1 for t in s.chat if a <= t <= b)
    return n / max(1.0, b - a) * 10, base


def chat_peaks(s: Session, a: float, b: float, top: int = 5) -> str:
    if len(s.chat) < 20:
        return ""
    buckets = Counter(int(t // 10) for t in s.chat if a <= t <= b)
    _, base = chat_rate(s, a, b)
    peaks = [(k * 10, n) for k, n in buckets.most_common(top) if n > base * 1.8]
    if not peaks:
        return ""
    peaks.sort()
    return ("PICOS DEL CHAT (mensajes cada 10 s; lo normal es ~%.0f). Un pico suele indicar un momento que la "
            "audiencia reaccionó: " % base) + ", ".join(f"[{t:.0f}s: {n}]" for t, n in peaks)


def _analyzer(s: Session):
    job = s.job
    st = load_settings()
    interval = float(st.get("live_interval_min", 3)) * 60
    target = float(job.params.get("clip_dur") or 60)
    s.stage("buscar", "activo", "Esperando transcripción…")
    last = time.time()
    prev_label = ""
    while True:
        ready = s.transcribed_until - s.analyzed_until
        finishing = not s.recording and s.stages["transcribir"]["state"] in ("hecho", "error")
        max_clips = int(job.params.get("max_clips") or 50)   # se puede subir con 'Pedir más clips'
        woke = s.wake.is_set()
        due = ((time.time() - last >= interval or woke) and ready >= max(target * 1.5, 60)) or (finishing and ready >= target)
        if len(s.chosen) >= max_clips and not finishing:
            s.stage("buscar", info=f"Límite de {max_clips} clips alcanzado · pide más sin parar la grabación")
        if due and len(s.chosen) < max_clips:
            s.wake.clear()
            last = time.time()
            # se relee en cada revisión: si guardas una clave a mitad del directo, se usa desde aquí
            try:
                provider = get_provider()
            except AppError as e:
                job.log(e.message)
                provider = LocalProvider()
            label = f"{provider.name}:{provider.model}"
            if label != prev_label:
                job.log("IA para elegir momentos: " + ("Sin IA (heurística local)" if provider.name == "local"
                                                        else f"{provider.name} · {provider.model}"))
                prev_label = label
            a = max(0.0, s.analyzed_until - target)          # un poco de contexto previo
            b = s.transcribed_until
            with s.words_lock:
                words = list(s.words)
            if words:
                s.reviews += 1
                s.stage("buscar", info=f"{s.reviews} revisiones · {len(s.chat)} mensajes del chat")
                job.log(f"Revisión {s.reviews}: {fmt_hms(a)} → {fmt_hms(b)}")

                def adjust(c):
                    rate, base = chat_rate(s, c["start"], c["end"])
                    if base > 0 and rate > base * 1.3:
                        boost = min(2.0, (rate / base - 1) * 0.8)
                        c = {**c, "puntaje": min(10.0, c["puntaje"] + boost),
                             "chat": f"{rate:.0f} msg/10s (normal {base:.0f}) → +{boost:.1f} puntos"}
                    return c
                try:
                    chosen, discarded = find_moments(
                        # si se acumuló mucho sin revisar (p. ej. tras llegar al límite), se piden más por revisión
                        words, target, min(max(PER_REVIEW, int((b - a) / interval * PER_REVIEW)),
                                           max_clips - len(s.chosen)), provider, log=job.log,
                        t_range=(a, b), existing=s.chosen, extra=chat_peaks(s, a, b), adjust=adjust,
                        window=900)
                except AppError as e:
                    job.log("Análisis: " + e.message)
                    chosen, discarded = [], []
                # descartados: solo los nuevos de esta revisión, los más recientes primero
                job.update(discarded=[_disc(d) for d in discarded][:20] + job.discarded[:40])
                for c in chosen:
                    s.chosen.append(c)
                    s.in_queue += 1
                    s.clip_q.put(c)
                s.analyzed_until = b
                s.stage("buscar", info=f"{s.reviews} revisiones · {len(s.chat)} mensajes del chat")
                s.push(max_clips=max_clips, chosen=len(s.chosen))
                _clip_stage(s)
        if finishing and s.transcribed_until - s.analyzed_until < target:
            break
        s.wake.wait(3)
        if s.chat and len(s.chosen) < int(job.params.get("max_clips") or 50):
            s.stage("buscar", info=f"{s.reviews} revisiones · {len(s.chat)} mensajes del chat")
    s.stage("buscar", "hecho", f"{s.reviews} revisiones · {len(s.chat)} mensajes del chat")
    s.clip_q.put(None)


def _clip_stage(s: Session):
    s.stage("crear", "activo" if s.in_queue else s.stages["crear"]["state"],
            f"{s.ready} listos · {s.in_queue} en cola")


# ------------------------------------------------------------------ creación de clips

def _source_for(s: Session, start: float, end: float, name: str) -> tuple[Path, float]:
    """Une los segmentos grabados que cubren [start, end] → (archivo, desplazamiento)."""
    segs = [x for x in s.segments() if x[1] + x[2] > start - 1 and x[1] < end + 1]
    if not segs:
        raise AppError("No se encontró el tramo grabado de ese momento.")
    out = s.dir / f"{name}.mp4"
    run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-i", "concat:" + "|".join(str(x[0]) for x in segs),
         "-c", "copy", "-bsf:a", "aac_adtstoasc", "-avoid_negative_ts", "make_zero", "-fflags", "+genpts", str(out)])
    return out, segs[0][1]


def _clipper(s: Session):
    job = s.job
    quality = str(job.params.get("quality") or "1080")
    style = job.params.get("style") or {}
    n = 0
    while True:
        c = s.clip_q.get()
        if c is None:
            break
        n += 1
        cid = uuid.uuid4().hex[:12]
        rec = {"id": cid, "job_id": job.id, "session_id": job.id, "title": c["titulo"], "score": c["puntaje"],
               "start": c["start"], "end": c["end"], "duration": round(c["end"] - c["start"], 2), "size": 0,
               "source_type": "vivo", "source_url": job.params.get("url"), "source_title": s.info.get("title"),
               "reason": c["razon"], "topic": c["tema"], "transcript": c["texto"], "quality": quality,
               "style": style, "status": "editando", "framing_ok": None, "created_at": time.time()}
        try:
            src, off = _source_for(s, c["start"], c["end"], f"src_{cid}")
            local = {**c, "start": c["start"] - off, "end": c["end"] - off,
                     "hook": (c["hook"][0] - off, c["hook"][1] - off) if c.get("hook") else None}
            with s.words_lock:
                words = [{**w, "s": w["s"] - off, "e": w["e"] - off} for w in s.words
                         if c["start"] - 15 <= w["s"] <= c["end"] + 15]
            prev = s.dir / f"prev_{cid}.mp4"
            quick_preview(src, local["start"], local["end"], prev)
            rec["preview"] = str(prev)
            db.save_clip({**rec, "meta": {"src": str(src), "words": words,
                                          "rel_start": local["start"], "rel_end": local["end"]}})
            _set_clip(job, clip_public(rec))
            job.log(f"Vista rápida lista: {c['titulo']}")
            out = clip_filename("vivo", n, c["titulo"])
            r = render_clip(src, local, words, style, out, quality, log=job.log)
            rec.update({"path": r["path"], "thumb": r["thumb"], "size": r["size"], "framing_ok": r["framing_ok"],
                        "status": "listo", "duration": r["duration"]})
            # rel_start/rel_end: tiempos dentro del archivo fuente (para 'Pasar a narrado')
            meta = {"src": str(src), "words": words, "decisions": _decisions(c, r, get_provider().model),
                    "chat": c.get("chat"), "rel_start": local["start"], "rel_end": local["end"],
                    "rel_hook": local["hook"], "caption": c.get("descripcion", ""), "hashtags": c.get("hashtags", [])}
            db.save_clip({**rec, "meta": meta})
            s.ready += 1
            _set_clip(job, clip_public(rec))
            job.log(f"Clip listo: {c['titulo']}")
        except Exception as e:
            msg = e.message if isinstance(e, AppError) else str(e)
            job.log(f"No se pudo crear el clip '{c['titulo']}': {msg}")
            rec["status"] = "error"
            _set_clip(job, clip_public(rec))
        s.in_queue -= 1
        _clip_stage(s)
    s.stage("crear", "hecho", f"{s.ready} listos · 0 en cola")


def _set_clip(job: Job, pub: dict):
    if pub["id"] in job.forgotten:
        return  # el usuario lo borró mientras se creaba
    clips = [c for c in job.clips if c["id"] != pub["id"]]
    job.update(clips=[pub] + clips)


# ------------------------------------------------------------------ chat

def _chat(s: Session, info: dict):
    try:
        asyncio.run(_chat_async(s, info))
    except Exception as e:
        s.chat_status = f"Chat desconectado: {e}"
        s.job.log(s.chat_status)


async def _chat_async(s: Session, info: dict):
    import websockets

    ch = info["channel"]

    def add(text: str):
        if s.rec_start:
            s.chat.append(time.time() - s.rec_start)
            s.chat_samples = (s.chat_samples + [text[:120]])[-50:]

    if info["platform"] == "twitch":
        async with websockets.connect("wss://irc-ws.chat.twitch.tv:443") as ws:
            await ws.send("PASS SCHMOOPIIE")
            await ws.send("NICK justinfan%d" % (int(time.time()) % 90000 + 10000))
            await ws.send(f"JOIN #{ch}")
            s.job.log(f"Leyendo el chat de Twitch de #{ch}")
            while not s.ended:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=5)
                except asyncio.TimeoutError:
                    continue
                for line in str(msg).split("\r\n"):
                    if line.startswith("PING"):
                        await ws.send("PONG :tmi.twitch.tv")
                    elif " PRIVMSG " in line:
                        add(line.split(" :", 1)[-1])
    elif info["platform"] == "kick":
        chatroom = await asyncio.to_thread(_kick_chatroom, ch)
        if not chatroom:
            s.chat_status = "No se pudo leer el chat de Kick (la página lo bloqueó)."
            s.job.log(s.chat_status)
            return
        url = "wss://ws-us2.pusher.com/app/32cbd69e4b950bf97679?protocol=7&client=js&version=8.4.0&flash=false"
        async with websockets.connect(url) as ws:
            await ws.send(json.dumps({"event": "pusher:subscribe",
                                      "data": {"auth": "", "channel": f"chatrooms.{chatroom}.v2"}}))
            s.job.log(f"Leyendo el chat de Kick de {ch}")
            while not s.ended:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=5)
                except asyncio.TimeoutError:
                    continue
                try:
                    d = json.loads(msg)
                except json.JSONDecodeError:
                    continue
                if d.get("event") == "pusher:ping":
                    await ws.send(json.dumps({"event": "pusher:pong", "data": {}}))
                elif "ChatMessage" in d.get("event", ""):
                    try:
                        add(json.loads(d["data"]).get("content", ""))
                    except Exception:
                        add("")


def _kick_chatroom(slug: str) -> int | None:
    for api in (f"https://kick.com/api/v2/channels/{slug}", f"https://kick.com/api/v1/channels/{slug}"):
        try:
            req = urllib.request.Request(api, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36",
                "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode())
                cid = (data.get("chatroom") or {}).get("id")
                if cid:
                    return int(cid)
        except Exception:
            continue
    return None


# ------------------------------------------------------------------ resumen

def summary(job: Job) -> str:
    s = _SESSIONS.get(job.id)
    words = list(s.words) if s else []
    if len(words) < 30:
        raise AppError("Todavía no hay suficiente transcripción para resumir. Espera unos minutos.")
    prov = get_provider()
    text = " ".join(w["w"] for w in words)
    out = prov.text(
        "Eres un productor de contenido. Resume en español lo que va del directo: temas principales en viñetas, "
        "momentos más fuertes con su minuto aproximado y una frase final con el tono general. Máximo 250 palabras.",
        f"Transcripción del directo hasta ahora (≈{int(words[-1]['e'] // 60)} min):\n\n{text}", 2000)
    job.update(extra={"summary": out})
    return out
