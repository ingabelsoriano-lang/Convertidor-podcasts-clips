"""Proceso 'Crear clips': fuente → transcripción → momentos con IA → render."""
from __future__ import annotations

import re
import time
import uuid
from pathlib import Path

from . import db
from .ai import get_provider
from .config import UPLOADS, output_dir
from .download import download_video
from .errors import AppError
from .jobs import Job
from .render import render_clip
from .selector import find_moments
from .tools import fmt_hms, parse_hms, probe, safe_name
from .transcribe import transcribe_file

WORDS_MARGIN = 15.0   # segundos de transcripción guardados antes y después de cada clip (para poder alargarlo)
MAX_SHIFT = 15.0      # 'Editar clip': cuánto se puede mover el inicio o el fin

# peso de cada etapa en la barra de progreso
W_DL, W_TR, W_AI, W_RE = 0.15, 0.30, 0.10, 0.45


def clip_public(c: dict) -> dict:
    """Formato que entiende la interfaz."""
    return {
        "id": c["id"], "title": c.get("title", ""), "score": c.get("score", 0),
        "viral": int(round((c.get("score") or 0) * 10)),
        "start": c.get("start"), "end": c.get("end"),
        "range": f"{fmt_hms(c.get('start') or 0)}–{fmt_hms(c.get('end') or 0)}",
        "duration": c.get("duration"), "size_mb": round((c.get("size") or 0) / 1e6, 1),
        # ?v= cambia cuando el archivo cambia (p. ej. tras 'Ajustar encuadre') para que el navegador no use el viejo
        "url": f"/media/clip/{c['id']}?v={c.get('size') or 0}" if c.get("path") else None,
        "preview_url": f"/media/preview/{c['id']}" if c.get("preview") else None,
        "thumb": f"/media/thumb/{c['id']}?v={c.get('size') or 0}" if c.get("thumb") else None,
        "download": f"/api/clips/{c['id']}/download" if c.get("path") else None,
        "framing_ok": bool(c.get("framing_ok")), "status": c.get("status", "listo"),
        "source_type": c.get("source_type"), "source_title": c.get("source_title"),
        "created_at": c.get("created_at"), "reason": c.get("reason"), "topic": c.get("topic"),
        "session_id": c.get("session_id"), "job_id": c.get("job_id"),
        "caption": (c.get("meta") or {}).get("caption", "") if isinstance(c.get("meta"), dict) else "",
        "hashtags": (c.get("meta") or {}).get("hashtags", []) if isinstance(c.get("meta"), dict) else [],
        "can_more": bool(isinstance(c.get("meta"), dict) and c["meta"].get("src") and c.get("source_type") != "vivo"),
    }


def clip_filename(prefix: str, n: int, title: str) -> Path:
    base = f"{safe_name(prefix or 'clip', 30)}_{n:02d}_{safe_name(title, 40)}"
    out = output_dir() / f"{base}.mp4"
    if out.exists():
        out = output_dir() / f"{base}_{uuid.uuid4().hex[:4]}.mp4"
    return out


def run_create(job: Job):
    p = job.params
    t_start = time.time()
    clip_dur = float(p.get("clip_dur") or 45)
    if not 8 <= clip_dur <= 600:
        raise AppError("La duración de cada clip debe estar entre 8 segundos y 10 minutos.")
    count = int(p.get("count") or 5)
    if not 1 <= count <= 100:
        raise AppError("'Cuántos clips' debe estar entre 1 y 100.")
    quality = str(p.get("quality") or "1080")
    start, end = parse_hms(p.get("start")), parse_hms(p.get("end"))
    if start is not None and end is not None and end <= start:
        raise AppError("'Hasta' tiene que ser mayor que 'Desde'.")
    style = p.get("style") or {}
    prefix = p.get("prefix") or "clip"

    # ---------- 1. fuente
    if p.get("upload_id"):
        src = (UPLOADS / Path(p["upload_id"]).name)
        if not src.exists():
            raise AppError("No se encontró el archivo subido. Vuelve a subirlo.")
        source_type, source_url, source_title = "archivo", "", p.get("upload_name") or src.name
        job.update(stage="Preparando archivo", progress=0.02)
        info = probe(src)
        if not info["has_audio"]:
            raise AppError("El video no tiene audio, no se puede transcribir.")
        if start is not None or end is not None:
            from .tools import ffmpeg_bin, run
            s = start or 0
            e = end if end is not None else info["duration"]
            if s >= info["duration"]:
                raise AppError(f"'Desde' ({fmt_hms(s)}) es mayor que la duración del video ({fmt_hms(info['duration'])}).")
            cut = UPLOADS / f"tramo_{job.id}.mp4"
            job.log(f"Recortando el tramo {fmt_hms(s)} → {fmt_hms(e)}…")
            run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{s}", "-to", f"{e}", "-i", str(src),
                 "-c", "copy", "-avoid_negative_ts", "make_zero", str(cut)], cancel=job.cancelled)
            src = cut
        job.update(progress=W_DL)
    elif p.get("url"):
        source_type, source_url = "url", p["url"].strip()
        job.update(stage="Descargando video")
        job.log(f"Descargando {source_url}")
        src, meta = download_video(
            source_url, start, end, quality, log=job.log, cancel=job.cancelled,
            progress=lambda f: job.update(progress=W_DL * f))
        source_title = meta["title"]
        source_type = meta["platform"]
        job.log(f"Descargado: {meta['title']}")
        job.update(progress=W_DL)
    else:
        raise AppError("Pega una URL o sube un video de tu PC.")
    job.update(extra={"source_title": source_title})
    dur = probe(src)["duration"]
    job.log(f"Duración a procesar: {fmt_hms(dur)}")
    if dur < clip_dur * 0.8:
        raise AppError(f"El video ({fmt_hms(dur)}) es más corto que la duración de clip pedida ({clip_dur:.0f}s).")

    # ---------- 2. transcripción
    job.update(stage="Transcribiendo")
    data = transcribe_file(src, log=job.log, cancel=job.cancelled,
                           progress=lambda f, t: job.update(progress=W_DL + W_TR * f,
                                                            stage=f"Transcribiendo: minuto {int(t // 60)} de {int(dur // 60)}"))
    words = data["words"]
    job.update(progress=W_DL + W_TR)

    # ---------- 3. momentos
    job.update(stage="Buscando momentos virales")
    provider = get_provider()
    chosen, discarded = find_moments(words, clip_dur, count, provider, log=job.log, cancel=job.cancelled,
                                     progress=lambda f: job.update(progress=W_DL + W_TR + W_AI * f))
    if not chosen:
        raise AppError("No se encontraron momentos que valgan la pena. Prueba con otro tramo o baja el 'puntaje mínimo' en Ajustes de IA.")
    job.update(discarded=[_disc(d) for d in discarded], total=len(chosen), progress=W_DL + W_TR + W_AI)
    if len(chosen) < count:
        job.log(f"Solo se encontraron {len(chosen)} momentos buenos (pediste {count}).")

    # ---------- 4. render
    source = {"source_type": source_type, "source_url": source_url, "source_title": source_title}
    render_all(job, src, chosen, words, style, quality, prefix, source, provider.model,
               base=W_DL + W_TR + W_AI, weight=W_RE)
    job.update(stage=f"Listo: {len(chosen)} de {len(chosen)} · {int(time.time() - t_start)}s")
    job.log("¡Terminado!")


def render_all(job: Job, src: Path, chosen: list[dict], words: list[dict], style: dict, quality: str,
               prefix: str, source: dict, model: str, base: float = 0.0, weight: float = 1.0, first_n: int = 1):
    """Renderiza los momentos elegidos y los guarda en la biblioteca."""
    for i, c in enumerate(chosen, 1):
        if job.cancelled():
            return
        job.update(stage=f"Creando clip {i} de {len(chosen)}")
        job.log(f"Clip {i}: {fmt_hms(c['start'])}–{fmt_hms(c['end'])} · {c['puntaje']:.1f}/10 · {c['titulo']}")
        out = clip_filename(prefix, first_n + i - 1, c["titulo"])
        r = render_clip(src, c, words, style, out, quality, log=job.log, cancel=job.cancelled,
                        progress=lambda f, i=i: job.update(progress=base + weight * ((i - 1 + f) / len(chosen))))
        rec = {
            "id": uuid.uuid4().hex[:12], "job_id": job.id, "title": c["titulo"], "score": c["puntaje"],
            "start": c["start"], "end": c["end"], "duration": r["duration"], "size": r["size"],
            "path": r["path"], "thumb": r["thumb"], **source,
            "reason": c["razon"], "topic": c["tema"], "transcript": c["texto"],
            "framing_ok": r["framing_ok"], "quality": quality, "style": style, "status": "listo",
            "meta": {"src": str(src),
                     "words": [w for w in words if c["start"] - WORDS_MARGIN <= w["s"] <= c["end"] + WORDS_MARGIN],
                     "decisions": _decisions(c, r, model), "rel_hook": c.get("hook"),
                     "caption": c.get("descripcion", ""), "hashtags": c.get("hashtags", [])},
        }
        db.save_clip(rec)
        job.update(clips=job.clips + [clip_public(rec)], done=i)


def _disc(d: dict) -> dict:
    return {"start": d["start"], "end": d["end"], "range": f"{fmt_hms(d['start'])}–{fmt_hms(d['end'])}",
            "score": round(d["puntaje"], 1), "title": d["titulo"], "reason": d["motivo"], "why": d.get("razon", "")}


def framing_text(r: dict) -> str:
    txt = {
        "split": "pantalla dividida (dos personas)",
        "track": "sigue a quien habla (caras + movimiento de boca + voz)",
        "motion": "sigue el movimiento (no se vieron caras claras)",
        "center": "recorte centrado (no se vieron caras ni movimiento)",
        "manual": "elegido a mano en 'Ajustar encuadre'",
    }.get(r.get("framing", ""), "sigue a quien habla" if r.get("framing_ok") else "recorte centrado")
    if (r.get("zoom") or 1) > 1.01:
        txt += f", acercado ×{r['zoom']:.2f}"
    if (r.get("scenes") or 1) > 1:
        txt += f", {r['scenes']} tomas de cámara con corte seco"
    return txt


def _decisions(c: dict, r: dict, model: str) -> list[str]:
    out = [
        f"Modelo: {model}",
        f"Propuesta original de la IA: {c['inicio']:.1f}s → {c['fin']:.1f}s",
        f"Ajustado a frases completas: {c['start']:.2f}s → {c['end']:.2f}s ({c['end'] - c['start']:.1f}s)",
        f"Puntaje viral: {c['puntaje']:.1f}/10 · tema: {c.get('tema', '')}",
        *([f"Ranking final entre tramos: {c['puntaje_tramo']:.1f} → {c['puntaje']:.1f}"] if "puntaje_tramo" in c else []),
        "Encuadre: " + framing_text(r),
    ]
    if r.get("hook"):
        out.append(f"Gancho al inicio: {r['hook']:.1f}s repetidos como avance ({c['hook'][0]:.1f}s → {c['hook'][1]:.1f}s)")
    if c.get("hook") and not r.get("hook"):
        out.append("La IA propuso un gancho, pero no se usó (desactivado, voz narradora o fuera del clip)")
    if c.get("chat"):
        out.append(f"Actividad del chat: {c['chat']}")
    return out


def run_rerender(job: Job):
    """Vuelve a generar un clip existente con otro estilo (p. ej. 'Pasar a narrado')."""
    clip = db.get_clip(job.params["clip_id"])
    if not clip:
        raise AppError("Ese clip ya no existe.")
    meta = clip.get("meta") or {}
    src = Path(meta.get("src", ""))
    if not src.exists():
        raise AppError("El video original de este clip ya se borró (limpieza de temporales). No se puede regenerar.")
    style = {**(clip.get("style") or {}), **job.params.get("style", {})}
    job.update(stage="Regenerando clip", total=1)
    old = Path(clip["path"]) if clip.get("path") else None
    # nombre único: narrar dos veces el mismo clip no debe pisar (ni luego borrar) el archivo del otro
    stem = re.sub(r"_narrado[0-9a-f]{4}$", "", old.stem) if old else clip_filename("clip", 1, clip["title"]).stem
    out = output_dir() / f"{stem}_narrado{uuid.uuid4().hex[:4]}.mp4"
    c = {"start": meta.get("rel_start", clip["start"]), "end": meta.get("rel_end", clip["end"]),
         "titulo": clip["title"], "hook": meta.get("rel_hook")}
    r = render_clip(src, c, meta.get("words", []), style, out, clip.get("quality") or "1080",
                    log=job.log, cancel=job.cancelled, progress=lambda f: job.update(progress=f))
    new_id = uuid.uuid4().hex[:12]
    rec = {**clip, "id": new_id, "path": r["path"], "thumb": r["thumb"], "size": r["size"], "style": style,
           "title": clip["title"], "created_at": time.time(), "framing_ok": r["framing_ok"], "job_id": job.id,
           "status": "listo", "preview": None}
    db.save_clip(rec)
    job.update(clips=[clip_public(rec)], done=1, stage="Listo")


def clip_source(clip: dict) -> tuple[Path, float, float]:
    """Video original del clip y su tramo dentro de ese archivo."""
    meta = clip.get("meta") or {}
    src = Path(meta.get("src", ""))
    if not meta.get("src") or not src.exists():
        raise AppError("El video original de este clip ya se borró (limpieza de descargas o temporales). "
                       "No se puede cambiar el encuadre.")
    return src, float(meta.get("rel_start", clip["start"])), float(meta.get("rel_end", clip["end"]))


def run_reframe(job: Job):
    """'Ajustar encuadre': regenera el clip centrado en el punto elegido y reemplaza el anterior."""
    clip = db.get_clip(job.params["clip_id"])
    if not clip:
        raise AppError("Ese clip ya no existe.")
    src, start, end = clip_source(clip)
    meta = clip.get("meta") or {}
    p = job.params
    style = {**(clip.get("style") or {}), "focus_x": float(p["x"]), "focus_y": float(p["y"]),
             "focus_zoom": float(p.get("zoom") or 1.0)}
    job.update(stage="Ajustando encuadre", total=1)
    old = Path(clip["path"]) if clip.get("path") else None
    # mismo nombre que antes + "_encuadre" + código corto (se quita el de un ajuste anterior)
    stem = re.sub(r"_encuadre[0-9a-f]{4}$", "", old.stem if old else clip_filename("clip", 1, clip["title"]).stem)
    out = output_dir() / f"{stem}_encuadre{uuid.uuid4().hex[:4]}.mp4"
    r = render_clip(src, {"start": start, "end": end, "titulo": clip["title"], "hook": meta.get("rel_hook")},
                    meta.get("words", []), style, out,
                    clip.get("quality") or "1080", log=job.log, cancel=job.cancelled,
                    progress=lambda f: job.update(progress=f))
    for k in ("path", "thumb"):  # el clip viejo se sustituye por el nuevo
        if clip.get(k) and clip[k] not in (r["path"], r["thumb"]):
            try:
                Path(clip[k]).unlink(missing_ok=True)
            except OSError:
                pass
    decisions = [d for d in meta.get("decisions", []) if not d.startswith("Encuadre:")] + ["Encuadre: " + framing_text(r)]
    db.update_clip(clip["id"], path=r["path"], thumb=r["thumb"], size=r["size"], style=style, framing_ok=1,
                   meta={**meta, "decisions": decisions})
    job.update(clips=[clip_public(db.get_clip(clip["id"]))], done=1, stage="Listo")


# ------------------------------------------------------------------ buscar más clips del mismo video

def run_more(job: Job):
    """Más clips del mismo video: reutiliza el archivo y la transcripción (caché), sin repetir los ya hechos."""
    base_clip = db.get_clip(job.params["clip_id"])
    if not base_clip:
        raise AppError("Ese clip ya no existe.")
    meta = base_clip.get("meta") or {}
    src = Path(meta.get("src", ""))
    if base_clip.get("source_type") == "vivo":
        raise AppError("En los clips del modo En vivo no se puede: cada clip guarda solo su trocito del directo.")
    if not meta.get("src") or not src.exists():
        raise AppError("El video original ya se borró (limpieza de descargas). Vuelve a pegar el enlace en 'Crear clips'.")
    p = job.params
    clip_dur = float(p.get("clip_dur") or 45)
    count = int(p.get("count") or 5)
    if not 8 <= clip_dur <= 600 or not 1 <= count <= 50:
        raise AppError("Revisa la duración (8 s a 10 min) y cuántos clips (1 a 50).")
    style = p.get("style") or base_clip.get("style") or {}
    quality = str(p.get("quality") or base_clip.get("quality") or "1080")
    t_start = time.time()
    job.update(extra={"source_title": base_clip.get("source_title")})
    job.update(stage="Transcripción (reutilizando la guardada)")
    dur = probe(src)["duration"]
    data = transcribe_file(src, log=job.log, cancel=job.cancelled,
                           progress=lambda f, t: job.update(progress=0.4 * f,
                                                            stage=f"Transcribiendo: minuto {int(t // 60)} de {int(dur // 60)}"))
    words = data["words"]
    # todos los clips ya hechos de este mismo archivo: no se repiten ni el tramo ni el tema
    same = [c for c in db.list_clips(limit=5000) if (c.get("meta") or {}).get("src") == str(src)]
    existing = [{"start": c["start"], "end": c["end"], "tema": c.get("topic") or ""} for c in same]
    job.log(f"Ya hay {len(existing)} clip(s) de este video: se buscan momentos distintos.")
    job.update(stage="Buscando momentos virales", progress=0.4)
    provider = get_provider()
    chosen, discarded = find_moments(words, clip_dur, count, provider, log=job.log, cancel=job.cancelled,
                                     existing=existing, progress=lambda f: job.update(progress=0.4 + 0.1 * f))
    job.update(discarded=[_disc(d) for d in discarded], total=len(chosen), progress=0.5)
    if not chosen:
        raise AppError("No quedan más momentos buenos en este video (o se parecen a los que ya tienes). "
                       "Prueba otra duración o baja el 'puntaje mínimo' en Ajustes de IA.")
    if len(chosen) < count:
        job.log(f"Solo se encontraron {len(chosen)} momentos nuevos (pediste {count}).")
    source = {k: base_clip.get(k) for k in ("source_type", "source_url", "source_title")}
    prefix = re.sub(r"_\d{2}_.*$", "", Path(base_clip.get("path") or "clip").stem) or "clip"
    render_all(job, src, chosen, words, style, quality, prefix, source, provider.model,
               base=0.5, weight=0.5, first_n=len(same) + 1)
    job.update(stage=f"Listo: {len(chosen)} clip(s) nuevos · {int(time.time() - t_start)}s")
    job.log("¡Terminado!")


# ------------------------------------------------------------------ editar clip

def realign_words(old: list[dict], new_text: str) -> list[dict]:
    """Aplica el texto corregido a mano conservando los tiempos: las palabras iguales mantienen su tiempo,
    las cambiadas heredan el de las que sustituyen (repartido si cambia la cantidad) y las borradas desaparecen."""
    import difflib

    new = new_text.split()
    if not old:
        return []
    norm = lambda w: re.sub(r"[^\wáéíóúñü]", "", w.lower())
    sm = difflib.SequenceMatcher(a=[norm(w["w"]) for w in old], b=[norm(w) for w in new], autojunk=False)
    out: list[dict] = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or (op == "replace" and i2 - i1 == j2 - j1):
            out += [{**old[i1 + k], "w": new[j1 + k]} for k in range(i2 - i1)]
        elif op in ("replace", "insert"):
            if op == "replace":
                s, e = old[i1]["s"], old[i2 - 1]["e"]
            else:  # palabra añadida: comparte el hueco con la palabra anterior (o la siguiente)
                ref = out[-1] if out else old[min(i1, len(old) - 1)]
                s, e = (ref["s"], ref["e"])
                if out:
                    mid = (s + e) / 2
                    out[-1] = {**out[-1], "e": round(mid, 3)}
                    s = mid
            n = j2 - j1
            step = max(0.05, (e - s) / n)
            out += [{"w": new[j1 + k], "s": round(s + k * step, 3), "e": round(min(e, s + (k + 1) * step), 3)}
                    for k in range(n)]
        # 'delete': se quitan
    return out


def run_edit(job: Job):
    """'Editar clip': mover inicio/fin, cambiar título y corregir subtítulos. Reemplaza el clip anterior."""
    clip = db.get_clip(job.params["clip_id"])
    if not clip:
        raise AppError("Ese clip ya no existe.")
    src, start, end = clip_source(clip)
    meta = clip.get("meta") or {}
    p = job.params
    d0, d1 = float(p.get("d_start") or 0), float(p.get("d_end") or 0)
    if abs(d0) > MAX_SHIFT or abs(d1) > MAX_SHIFT:
        raise AppError(f"El inicio y el fin solo se pueden mover hasta {MAX_SHIFT:.0f} segundos.")
    src_dur = probe(src)["duration"]
    ns, ne = max(0.0, start + d0), min(src_dur, end + d1)
    if ne - ns < 3:
        raise AppError("Con ese ajuste el clip quedaría demasiado corto.")
    title = (p.get("title") or clip["title"]).strip().upper()[:120] or clip["title"]
    words = list(meta.get("words", []))
    if words and (ns < words[0]["s"] - 1 or ne > words[-1]["e"] + 1):
        job.log("Aviso: la parte añadida no tiene transcripción guardada, así que irá sin subtítulos.")
    text = p.get("text")
    if text is not None and text.strip():
        inside = [w for w in words if ns - 0.05 <= w["s"] < ne]
        fixed = realign_words(inside, text)
        words = [w for w in words if w["s"] < ns - 0.05] + fixed + [w for w in words if w["s"] >= ne]
        job.log(f"Subtítulos corregidos: {len(fixed)} palabras.")
    hook = meta.get("rel_hook") if p.get("hook", True) else None
    style = clip.get("style") or {}
    job.update(stage="Regenerando el clip", total=1)
    old = Path(clip["path"]) if clip.get("path") else None
    stem = re.sub(r"_edit[0-9a-f]{4}$", "", old.stem if old else clip_filename("clip", 1, title).stem)
    out = output_dir() / f"{stem}_edit{uuid.uuid4().hex[:4]}.mp4"
    r = render_clip(src, {"start": ns, "end": ne, "titulo": title, "hook": hook}, words, style, out,
                    clip.get("quality") or "1080", log=job.log, cancel=job.cancelled,
                    progress=lambda f: job.update(progress=f))
    for k in ("path", "thumb"):
        if clip.get(k) and clip[k] not in (r["path"], r["thumb"]) and not db.path_in_use(clip[k], clip["id"]):
            try:
                Path(clip[k]).unlink(missing_ok=True)
            except OSError:
                pass
    # en la biblioteca, inicio/fin son tiempos del video original (en vivo: desde el inicio del directo)
    shift0, shift1 = ns - start, ne - end
    note = f"Editado a mano: inicio {shift0:+.1f}s, fin {shift1:+.1f}s" + (", subtítulos corregidos" if text else "")
    decisions = [d for d in meta.get("decisions", []) if not d.startswith("Editado a mano")] + [note]
    transcript = " ".join(w["w"] for w in words if ns - 0.05 <= w["s"] < ne)
    new_meta = {**meta, "words": words, "rel_start": ns, "rel_end": ne, "rel_hook": hook, "decisions": decisions,
                "caption": p.get("caption", meta.get("caption", "")),
                "hashtags": p.get("hashtags", meta.get("hashtags", []))}
    db.update_clip(clip["id"], path=r["path"], thumb=r["thumb"], size=r["size"], title=title,
                   start=round(clip["start"] + shift0, 2), end=round(clip["end"] + shift1, 2),
                   duration=r["duration"], transcript=transcript, meta=new_meta)
    job.update(clips=[clip_public(db.get_clip(clip["id"]))], done=1, stage="Listo")
