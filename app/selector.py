"""Selección de momentos virales: ventanas → candidatos (IA) → ajuste a frases → duplicados."""
from __future__ import annotations

import math
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from .ai import AIProvider, LocalProvider
from .config import load_settings
from .errors import AppError, Cancelled

CANDIDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "momentos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "inicio": {"type": "number"},
                    "fin": {"type": "number"},
                    "puntaje": {"type": "number"},
                    "titulo": {"type": "string"},
                    "razon": {"type": "string"},
                    "tema": {"type": "string"},
                    "gancho_inicio": {"type": "number"},
                    "gancho_fin": {"type": "number"},
                    "texto_gancho": {"type": "string"},
                    "descripcion": {"type": "string"},
                    "pregunta": {"type": "string"},
                    "hashtags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["inicio", "fin", "puntaje", "titulo", "razon", "tema", "gancho_inicio", "gancho_fin",
                             "texto_gancho", "descripcion", "pregunta", "hashtags"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["momentos"],
    "additionalProperties": False,
}

R_DUP = "Ese momento o tema ya tiene clip"
R_LOW = "Puntaje bajo: no es lo bastante viral"


def r_full(n: int) -> str:
    return f"Ya se eligieron {n} mejores en esta revisión"


# ---------------------------------------------------------------- frases

def build_sentences(words: list[dict]) -> list[dict]:
    """Agrupa palabras en frases usando puntuación y pausas largas."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        nxt = words[i + 1] if i + 1 < len(words) else None
        ends = bool(re.search(r"[.!?…]$", w["w"]))
        gap = (nxt["s"] - w["e"]) if nxt else 99
        if ends or gap > 0.9 or nxt is None:
            out.append({"i0": cur[0], "i1": cur[-1], "s": words[cur[0]]["s"], "e": words[cur[-1]]["e"]})
            cur = []
    return out


def loud_levels(words: list[dict]) -> tuple[float, float] | None:
    """Umbrales de volumen (dB) de este video, comparando frases con frases: percentil 88 ('alto')
    y 97 ('muy alto'). None si no hay datos de volumen (transcripciones antiguas)."""
    vals = []
    for s in build_sentences(words):
        v = sentence_loudness(words[s["i0"]: s["i1"] + 1])
        if v is not None:
            vals.append(v)
    if len(vals) < 15:
        return None
    vals.sort()
    hi, top = vals[int(len(vals) * 0.88)], vals[min(len(vals) - 1, int(len(vals) * 0.97))]
    med = vals[len(vals) // 2]
    # en un video de volumen muy parejo no se marca nada: hace falta destacar de verdad sobre lo normal
    return max(hi, med + 4), max(top, med + 8)


def sentence_loudness(ws: list[dict]) -> float | None:
    """Volumen de una frase: la segunda palabra más fuerte (una tos o un golpe sueltos no cuentan)."""
    vals = sorted((w["a"] for w in ws if "a" in w), reverse=True)
    if not vals:
        return None
    return vals[1] if len(vals) > 1 else vals[0]


def loud_mark(ws: list[dict], levels) -> str:
    if not levels:
        return ""
    v = sentence_loudness(ws)
    if v is None:
        return ""
    return " (¡MUY ALTO!)" if v >= levels[1] else " (alto)" if v >= levels[0] else ""


def transcript_text(words: list[dict], t0: float, t1: float) -> str:
    """Texto con inicio y fin de cada frase, y marca de volumen si se dijo con fuerza:
    '[123.4-127.9] (alto) Hola qué tal.'"""
    lines = []
    levels = loud_levels(words)
    sub = [w for w in words if t0 <= w["s"] < t1]
    for s in build_sentences(sub):
        ws = sub[s["i0"]: s["i1"] + 1]
        txt = " ".join(w["w"] for w in ws)
        lines.append(f"[{s['s']:.1f}-{s['e']:.1f}]{loud_mark(ws, levels)} {txt}")
    return "\n".join(lines)


FILLERS = {"eh", "ehh", "ehm", "em", "emm", "mm", "mmm", "ah", "ahh", "este", "bueno", "pues", "entonces",
           "osea", "digamos", "vale", "ok", "okay", "y", "pero", "o", "sea", "como", "no", "ya", "bien"}


def _bare(w: str) -> str:
    return re.sub(r"[^\wáéíóúñü]", "", w.lower())


def trim_fillers(start: float, end: float, words: list[dict], min_dur: float) -> float:
    """Salta las muletillas del arranque ('eh, bueno, entonces…'): el clip empieza en la primera palabra con
    contenido. Como mucho 2,5 s y sin dejar el clip por debajo de la duración mínima."""
    ws = [w for w in words if start - 0.05 <= w["s"] < end]
    k = 0
    while k < len(ws) and _bare(ws[k]["w"]) in FILLERS:
        k += 1
    if k == 0 or k >= len(ws):
        return start
    # retrocede si la última "muletilla" en realidad empieza la frase (p. ej. "no" + contenido sin pausa)
    while k > 0 and _bare(ws[k - 1]["w"]) in {"no", "y", "pero", "como", "ya", "bien"} and ws[k]["s"] - ws[k - 1]["e"] < 0.25:
        k -= 1
    if k == 0:
        return start
    new = ws[k]["s"] - 0.08
    prev_end = ws[k - 1]["e"]
    new = max(new, prev_end)
    if new - start > 2.5 or end - new < min_dur:
        return start
    return round(new, 2)


def snap_hook(gi: float, gf: float, start: float, end: float, words: list[dict]) -> tuple[float, float] | None:
    """Ajusta la frase gancho a palabras completas. Debe estar dentro del clip, no al principio, y durar 1–4,5 s."""
    if not gi or not gf or gf <= gi or gi < start + 2.5 or gf > end + 0.5:
        return None
    ws = [w for w in words if gi - 0.3 <= w["s"] and w["e"] <= gf + 0.3 and start <= w["s"] < end]
    if len(ws) < 2:
        return None
    hs, he = ws[0]["s"] - 0.05, ws[-1]["e"] + 0.1
    if not 1.0 <= he - hs <= 4.5:
        return None
    return round(hs, 2), round(he, 2)


def words_between(words, s, e) -> str:
    return " ".join(w["w"] for w in words if w["s"] >= s - 0.05 and w["e"] <= e + 0.05)


def dur_range(target: float) -> tuple[float, float]:
    """Duración mínima y máxima aceptada para un clip (p. ej. 45 s → 20–74 s)."""
    return max(8.0, target * 0.45), max(target * 1.65, 15.0)


def snap(cand: dict, words: list[dict], sents: list[dict], target: float) -> tuple[float, float] | None:
    """Ajusta inicio/fin a frases completas. Respeta el final que propone la IA si la duración
    queda dentro del rango mínimo–máximo; si no, lo acerca al límite más próximo."""
    if not sents:
        return None
    lo, hi = dur_range(target)
    # inicio: la frase que contiene (o empieza más cerca de) el inicio propuesto
    cs = cand["inicio"]
    start_sent = min(sents, key=lambda x: (0 if x["s"] - 0.3 <= cs <= x["e"] else 1, abs(x["s"] - cs)))
    start = start_sent["s"]
    want_end = min(max(cand["fin"], start + lo), start + hi)
    ends = [x["e"] for x in sents if start + lo <= x["e"] <= start + hi]
    if ends:
        end = min(ends, key=lambda e: abs(e - want_end))
    else:
        # frase muy larga: cortamos al final de la palabra más cercana (nunca a mitad de palabra)
        cands = [w["e"] for w in words if start + lo <= w["e"] <= start + hi]
        if not cands:
            cands = [w["e"] for w in words if w["e"] > start + 1]
            if not cands:
                return None
        end = min(cands, key=lambda e: abs(e - want_end))
    # pequeños márgenes sin pisar palabras vecinas
    prev_end = max([w["e"] for w in words if w["e"] <= start] or [start - 0.3])
    next_start = min([w["s"] for w in words if w["s"] >= end] or [end + 0.5])
    start = max(prev_end, start - 0.15, 0)
    end = min(next_start, end + 0.35)
    return round(start, 2), round(end, 2)


# ---------------------------------------------------------------- duplicados

def _norm(text: str) -> set[str]:
    t = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    stop = {"el", "la", "los", "las", "de", "del", "y", "en", "un", "una", "que", "con", "por", "para", "se", "su", "al", "lo"}
    return {w for w in re.findall(r"[a-z0-9]+", t) if w not in stop and len(w) > 2}


def same_topic(a: str, b: str) -> bool:
    A, B = _norm(a), _norm(b)
    if not A or not B:
        return False
    return len(A & B) / len(A | B) >= 0.5


def overlap(a: tuple, b: tuple) -> float:
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    return inter / max(0.1, min(a[1] - a[0], b[1] - b[0]))


def choose(cands: list[dict], n: int, min_score: float, existing: list[dict] | None = None):
    """Elige los n mejores sin duplicados. Devuelve (elegidos, descartados con razón)."""
    existing = list(existing or [])
    chosen, discarded = [], []
    for c in sorted(cands, key=lambda c: -c["puntaje"]):
        span = (c["start"], c["end"])
        dup = any(overlap(span, (x["start"], x["end"])) > 0.2 or same_topic(c["tema"], x["tema"])
                  for x in existing + chosen)
        if dup:
            discarded.append({**c, "motivo": R_DUP})
        elif c["puntaje"] < min_score:
            discarded.append({**c, "motivo": f"{R_LOW} ({c['puntaje']:.1f}/10)"})
        elif len(chosen) >= n:
            discarded.append({**c, "motivo": r_full(n)})
        else:
            chosen.append(c)
    chosen.sort(key=lambda c: c["start"])
    return chosen, discarded


# ---------------------------------------------------------------- candidatos

def _ai_window(provider: AIProvider, words, t0, t1, target, want, extra: str) -> list[dict]:
    st = load_settings()
    text = transcript_text(words, t0, t1)
    if len(text) < 80:
        return []
    user = (
        f"Duración de cada clip: idealmente unos {target:.0f} segundos, pero manda la historia: entre "
        f"{dur_range(target)[0]:.0f} y {dur_range(target)[1]:.0f} s. Termina justo en el remate; no rellenes ni cortes antes.\n"
        f"Devuelve hasta {want} momentos de este tramo (de {t0:.0f}s a {t1:.0f}s), ordenados del más viral al menos.\n"
        f"Cada frase lleva [inicio-fin] en segundos. 'inicio' debe ser el inicio de una frase y 'fin' el fin de otra.\n"
        f"(alto) y (¡MUY ALTO!) marcan frases dichas con mucha más fuerza de lo normal en este video (gritos, risas, "
        f"discusión, emoción): son pistas de reacción real, úsalas para puntuar.\n"
        f"'gancho_inicio' y 'gancho_fin': la frase más impactante DENTRO del momento (1 a 4 s, no la del principio) "
        f"que pondremos como avance al inicio del clip para que nadie pase de largo. Si el momento ya arranca fuerte, pon 0 y 0.\n"
        f"{COPY_RULES}\n"
        f"{extra}\n\nTRANSCRIPCIÓN:\n{text}"
    )
    data = provider.json(st["prompt"], user, CANDIDATE_SCHEMA)
    out = []
    for m in data.get("momentos", []):
        try:
            s, e = float(m["inicio"]), float(m["fin"])
        except (TypeError, ValueError, KeyError):
            continue
        if e <= s or s < t0 - 5 or s > t1 + 5:
            continue
        out.append({
            "inicio": s, "fin": e,
            "puntaje": max(0.0, min(10.0, float(m.get("puntaje", 0)))),
            "titulo": str(m.get("titulo", "")).upper().strip().strip('"'),
            "razon": str(m.get("razon", "")).strip(),
            "tema": str(m.get("tema", "")).strip(),
            "gancho": (float(m.get("gancho_inicio") or 0), float(m.get("gancho_fin") or 0)),
            "descripcion": compose_caption(m),
            "hashtags": clean_tags(m.get("hashtags")),
        })
    return out


COPY_RULES = """TEXTOS PARA PUBLICAR (el título va encima del video; el resto es el texto del post):
- 'titulo': lo que se lee en los 3 primeros segundos. MAYÚSCULAS, 3 a 8 palabras, concreto y con tensión: abre una
  pregunta en la cabeza sin contar el final (curiosidad), o plantea un conflicto, una cifra, una confesión o una opinión
  fuerte. Usa palabras del propio clip. Nada genérico ("MOMENTO INCREÍBLE", "NO TE LO VAS A CREER") y nada que el
  clip no cumpla. Ejemplos de estilo: "LE MINTIÓ A SU JEFE Y LO ASCENDIERON", "GANABA 300 DÓLARES Y LO DEJÓ TODO",
  "ESTO NADIE TE LO DICE DEL ALQUILER".
- 'texto_gancho': primera línea del post (es lo único que se ve sin tocar 'más'). Máximo 90 caracteres. Debe parar
  el scroll y complementar el título, no repetirlo: una frase que genere intriga, polémica o identificación
  ("Lo que hizo al final no lo esperaba nadie 😳"). Puede llevar 1 emoji al principio o al final, no más.
- 'descripcion': 1 frase de contexto (quién / qué pasa) sin destripar el remate.
- 'pregunta': pregunta concreta que obligue a tomar postura o contar algo propio ("¿Tú lo habrías perdonado?"),
  nunca genérica ("¿Qué opinas?").
- 'hashtags': 3 a 5, sin #: 2-3 del tema concreto del clip, 1 del nicho o formato (p. ej. podcast, humor,
  emprendimiento) y como mucho 1 genérico de alcance (p. ej. parati). En español, sin inventar nombres."""


def compose_caption(m: dict) -> str:
    """Texto del post: gancho (primera línea visible) + contexto + pregunta para comentarios."""
    hook = str(m.get("texto_gancho", "")).strip()
    body = str(m.get("descripcion", "")).strip()
    ask = str(m.get("pregunta", "")).strip()
    if hook and body and body.lower().startswith(hook.lower()[:30]):
        body = body[len(hook):].strip()
    parts = [p for p in (hook, " ".join(x for x in (body, ask) if x)) if p]
    return "\n\n".join(parts)


def clean_tags(tags) -> list[str]:
    """Hashtags limpios: sin #, sin espacios ni símbolos, sin repetir, máximo 6."""
    out = []
    for t in tags if isinstance(tags, list) else []:
        t = re.sub(r"[^\wáéíóúñü]", "", str(t).replace("#", ""), flags=re.I)
        if t and t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out[:6]


CAPTION_SCHEMA = {
    "type": "object",
    "properties": {"titulo": {"type": "string"}, "texto_gancho": {"type": "string"}, "descripcion": {"type": "string"},
                   "pregunta": {"type": "string"}, "hashtags": {"type": "array", "items": {"type": "string"}}},
    "required": ["titulo", "texto_gancho", "descripcion", "pregunta", "hashtags"],
    "additionalProperties": False,
}


def make_caption(provider: AIProvider, title: str, text: str) -> dict:
    """Texto para publicar un clip ya hecho (p. ej. clips creados antes de que existiera esta función)."""
    user = (f"Clip corto ya editado. Título actual: {title}\nTranscripción del clip:\n{text}\n\n"
            f"Escribe los textos para publicarlo. Si el título actual ya cumple las reglas, puedes mantenerlo.\n\n{COPY_RULES}")
    d = provider.json("Eres copywriter de redes sociales en español (TikTok, Reels y Shorts). Escribes textos que "
                      "paran el scroll y generan comentarios, siempre fieles a lo que pasa en el clip.",
                      user, CAPTION_SCHEMA, 2000)
    return {"titulo": str(d.get("titulo", "")).upper().strip().strip('"') or title,
            "descripcion": compose_caption(d), "hashtags": clean_tags(d.get("hashtags"))}


HOT = ["increible", "increíble", "no puede ser", "mentira", "polemica", "polémica", "confes", "nadie", "nunca",
       "jaja", "jeje", "dinero", "millon", "millón", "secreto", "verdad", "pelea", "loco", "brutal", "imagina",
       "escandalo", "escándalo", "traicion", "traición", "odio", "amor", "miedo", "cambio la vida", "cambia la vida",
       "lo mejor", "lo peor", "en serio", "wow", "dios mio", "dios mío", "qué desastre", "que desastre"]


def heuristic_candidates(words, sents, t0, t1, target) -> list[dict]:
    """Puntuación sin IA: palabras 'calientes', exclamaciones, preguntas y ritmo de habla."""
    out = []
    levels = loud_levels(words)
    ss = [s for s in sents if t0 <= s["s"] < t1]
    for k, s in enumerate(ss):
        group = [x for x in ss[k:] if x["e"] <= s["s"] + target * 1.15]
        if not group:
            continue
        e = group[-1]["e"]
        txt = " ".join(w["w"] for w in words[s["i0"]: group[-1]["i1"] + 1])
        low = txt.lower()
        dur = max(1.0, e - s["s"])
        hot = sum(low.count(h) for h in HOT)
        excl = txt.count("!") + txt.count("¡")
        ques = txt.count("?")
        wps = len(txt.split()) / dur
        loud = 0
        if levels:
            for x in [s] + group:
                m = loud_mark(words[x["i0"]: x["i1"] + 1], levels)
                loud += 2 if "MUY" in m else 1 if m else 0
        score = (3.0 + min(4.0, hot * 1.2) + min(1.5, excl * 0.5) + min(1.0, ques * 0.4)
                 + min(1.0, max(0.0, wps - 2.2)) + min(2.5, loud * 0.6))
        first = " ".join(w["w"] for w in words[s["i0"]: s["i1"] + 1])
        title = re.sub(r"[^\w\sáéíóúñü¿?¡!]", "", first, flags=re.I).upper().split()
        topic = sorted(_norm(txt), key=lambda w: -len(w))[:3]
        out.append({
            "inicio": s["s"], "fin": e, "puntaje": round(min(10.0, score), 1),
            "titulo": " ".join(title[:8]),
            "razon": f"Heurística: {hot} palabras llamativas, {excl} exclamaciones, {loud} subidas de volumen, {wps:.1f} palabras/s.",
            "tema": " ".join(topic),
        })
    return out


RANK_SCHEMA = {
    "type": "object",
    "properties": {
        "ranking": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "puntaje": {"type": "number"},
                    "titulo": {"type": "string"},
                    "razon": {"type": "string"},
                },
                "required": ["id", "puntaje", "titulo", "razon"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["ranking"],
    "additionalProperties": False,
}

R_RANK = "No llegó a la final: había candidatos mejores en otros tramos"


def final_ranking(provider: AIProvider, cands: list[dict], n: int, existing, extra: str, log, cancel):
    """Segunda pasada: las notas de cada tramo se dieron por separado y no son comparables.
    Se pasan los 2×N mejores (sin duplicados) con su texto completo para una nota final común.
    Devuelve (finalistas con nota nueva, resto descartado)."""
    pool, rest = [], []
    for c in sorted(cands, key=lambda c: -c["puntaje"]):
        span = (c["start"], c["end"])
        dup = any(overlap(span, (x["start"], x["end"])) > 0.2 or same_topic(c["tema"], x["tema"])
                  for x in list(existing or []) + pool)
        if dup or len(pool) >= 2 * n:
            rest.append({**c, "motivo": R_DUP if dup else R_RANK})
        else:
            pool.append(c)
    if len(pool) <= 1 or cancel():
        return pool, rest
    log(f"Ranking final: comparando los {len(pool)} mejores candidatos entre sí…")
    body = "\n\n".join(
        f"#{i} · {c['end'] - c['start']:.0f}s · nota previa {c['puntaje']:.1f} · título propuesto: {c['titulo']}\n{c['texto']}"
        for i, c in enumerate(pool))
    user = (
        "Estos candidatos salieron de tramos distintos del mismo video y se puntuaron por separado, así que sus notas "
        "no son comparables. Léelos todos y dales una nota FINAL de 0 a 10 comparándolos entre sí con la misma vara "
        f"(el mejor del grupo arriba; no infles). Vamos a quedarnos con los {n} mejores.\n"
        "Devuelve todos los ids, con un título mejorado si hace falta y la razón. Reglas del título: MAYÚSCULAS, "
        "3 a 8 palabras, concreto, que abra curiosidad o plantee un conflicto sin contar el final, con palabras del "
        "propio clip; nada genérico ni que el clip no cumpla.\n"
        f"{extra}\n\nCANDIDATOS:\n{body}"
    )
    try:
        data = provider.json(load_settings()["prompt"], user, RANK_SCHEMA)
    except AppError as e:
        log(f"Ranking final no disponible ({e.message}); se usan las notas de cada tramo.")
        return pool, rest
    seen = set()
    for r in data.get("ranking", []):
        try:
            i = int(r["id"])
            score = max(0.0, min(10.0, float(r["puntaje"])))
        except (TypeError, ValueError, KeyError):
            continue
        if not 0 <= i < len(pool) or i in seen:
            continue
        seen.add(i)
        c = pool[i]
        title = str(r.get("titulo", "")).upper().strip().strip('"')
        pool[i] = {**c, "puntaje": score, "titulo": title or c["titulo"],
                   "razon": str(r.get("razon", "")).strip() or c["razon"], "puntaje_tramo": c["puntaje"]}
    log(f"Ranking final: {len(seen)} de {len(pool)} candidatos re-puntuados.")
    return pool, rest


def find_moments(words: list[dict], target: float, n: int, provider: AIProvider, log=print,
                 cancel=lambda: False, t_range: tuple[float, float] | None = None,
                 existing: list[dict] | None = None, extra: str = "", progress=None,
                 window: float = 600.0, adjust=None) -> tuple[list[dict], list[dict]]:
    """Proceso completo. Devuelve (elegidos, descartados). Cada clip: start, end, puntaje, titulo, razon, tema, texto."""
    if not words:
        raise AppError("No hay transcripción para analizar.")
    st = load_settings()
    sents = build_sentences(words)
    t0 = t_range[0] if t_range else words[0]["s"]
    t1 = t_range[1] if t_range else words[-1]["e"] + 0.1
    total = t1 - t0
    nwin = max(1, math.ceil(total / window))
    step = total / nwin
    wins = [(t0 + i * step - (30 if i else 0), min(t1, t0 + (i + 1) * step + 30)) for i in range(nwin)]
    want = max(3, math.ceil(n * 2 / nwin) + 1)
    raw: list[dict] = []
    if isinstance(provider, LocalProvider):
        log("Sin IA: se usa la heurística local (configura una IA en 'Ajustes de IA' para mejores resultados).")
        raw = heuristic_candidates(words, sents, t0, t1, target)
    else:
        log(f"Analizando {nwin} ventana(s) con {provider.model}…")
        done = 0

        failures: list[AppError] = []

        def safe_window(a, b):
            if cancel():
                return []
            """Si la IA agota su cuota: espera y reintenta una vez. Si sigue fallando (o el tramo da otro
            error: filtro de seguridad, JSON roto, respuesta cortada), usa la heurística en ese tramo."""
            for intento in range(2):
                try:
                    return _ai_window(provider, words, a, b, target, want, extra)
                except AppError as e:
                    if e.kind != "limite":
                        failures.append(e)
                        log(f"Tramo {a / 60:.0f}–{b / 60:.0f} min: {e.message} Se usa la heurística local en ese tramo.")
                        return heuristic_candidates(words, sents, a, b, target)
                    if intento == 0:
                        log(f"{e.message} Espero 30 s y reintento…")
                        for _ in range(30):
                            if cancel():
                                raise Cancelled()
                            time.sleep(1)
            log(f"Tramo {a / 60:.0f}–{b / 60:.0f} min: sin cuota de IA, se usa la heurística local (Sin IA).")
            return heuristic_candidates(words, sents, a, b, target)

        # el plan gratis de Gemini limita peticiones por minuto: de una en una
        workers = 1 if provider.name == "gemini" else 4
        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = [ex.submit(safe_window, a, b) for a, b in wins]
            for f in futs:
                # se espera en pasos cortos para que 'Parar' responda aunque la IA tarde
                while not f.done():
                    if cancel():
                        raise Cancelled()
                    time.sleep(0.3)
                if cancel():
                    raise Cancelled()
                res = f.result()
                if getattr(provider, "switched", ""):
                    log(f"Cambio de modelo: {provider.switched}.")
                    provider.switched = ""
                raw += res
                done += 1
                log(f"Ventana {done}/{nwin}: {len(res)} candidatos")
                if progress:
                    progress(done / nwin)
        finally:
            # al cancelar no se espera a los tramos pendientes (la petición en curso termina sola de fondo)
            ex.shutdown(wait=False, cancel_futures=True)
        if failures and len(failures) == nwin:
            # fallaron todos los tramos (clave inválida, sin saldo…): mejor avisar que entregar solo heurística
            raise failures[0]
    cands = []
    for c in raw:
        sn = snap(c, words, sents, target)
        if not sn:
            continue
        start = trim_fillers(sn[0], sn[1], words, dur_range(target)[0])
        c = {**c, "start": start, "end": sn[1]}
        g = c.pop("gancho", None)
        c["hook"] = snap_hook(g[0], g[1], c["start"], c["end"], words) if g else None
        c["texto"] = words_between(words, c["start"], c["end"])
        if not c["titulo"]:
            c["titulo"] = " ".join(c["texto"].upper().split()[:7])
        cands.append(c)
    rest: list[dict] = []
    if not isinstance(provider, LocalProvider) and nwin > 1 and len(cands) > n:
        cands, rest = final_ranking(provider, cands, n, existing, extra, log, cancel)
    if adjust:
        cands = [adjust(c) for c in cands]
    chosen, discarded = choose(cands, n, float(st.get("min_score", 5)), existing)
    discarded += rest
    log(f"Candidatos: {len(cands)} · elegidos: {len(chosen)} · descartados: {len(discarded)}")
    return chosen, discarded
