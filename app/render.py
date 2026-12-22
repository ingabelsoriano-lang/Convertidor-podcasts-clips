"""Render de clips 9:16: encuadre, subtítulos karaoke, título de intro, efectos, logo y voz."""
from __future__ import annotations

import re
import shutil
import uuid
from pathlib import Path

from . import facetrack
from .config import TEMP
from .errors import AppError
from .tools import ffmpeg_bin, probe, run

RES = {"720": (720, 1280), "1080": (1080, 1920), "2160": (2160, 3840)}

DEFAULT_STYLE = {
    "voice_mode": "none",          # none | narra | mezcla
    "voice": "es-MX-JorgeNeural",
    "voice_rate": 10,              # -50..+50 %
    "voice_volume": 100,           # 0..200 %
    "logo": False, "logo_path": "", "logo_corner": "tr", "logo_size": 18,
    "intro": True, "intro_style": "amarillo",
    "subs": True, "sub_color": "#FFFFFF", "sub_active": "#FFE600", "sub_size": "grande",
    "fx_zoom_cuts": True, "fx_slow_zoom": False, "fx_progress": True, "fx_vignette": False,
    "fx_split": True, "fx_cinema": False, "fx_flash": False,
    "fx_cut_silence": True,        # quita pausas largas entre palabras (jump cuts)
    "fx_loudnorm": True,           # normaliza a -14 LUFS (nivel de TikTok/Reels/Shorts)
    "fx_hook": True,               # repite delante la frase más fuerte (la elige la IA) como avance
    "autoframe": True,
}

INTRO_STYLES = {
    # nombre: (color texto, color caja o None, color contorno)
    "amarillo": ("#000000", "#FFE600", None, "Amarillo total"),
    "blanco": ("#000000", "#FFFFFF", None, "Blanco clásico"),
    "rojo": ("#FFFFFF", "#E50914", None, "Rojo impacto"),
    "neon": ("#00FFC8", None, "#000000", "Neón turquesa"),
}

SUB_SIZES = {"mediana": 74, "grande": 92, "enorme": 110}


def ass_color(hex_color: str, alpha: str = "00") -> str:
    h = (hex_color or "#FFFFFF").lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        h = "FFFFFF"
    return f"&H{alpha}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _clean_word(w: str) -> str:
    w = w.replace("{", "").replace("}", "").replace("\\", "")
    w = re.sub(r"^[\"'«“(]+|[\"'»”),.;:…]+$", "", w)
    return w.upper()


def build_ass(words: list[dict], cs: float, ce: float, style: dict, title: str,
              intro_dur: float, split: bool) -> str:
    sub_c = ass_color(style.get("sub_color", "#FFFFFF"))
    act_c = ass_color(style.get("sub_active", "#FFE600"))
    size = SUB_SIZES.get(style.get("sub_size", "grande"), 92)
    align, margin_v = (5, 0) if split else (2, 560)
    txt_c, box_c, out_c, _ = INTRO_STYLES.get(style.get("intro_style", "amarillo"), INTRO_STYLES["amarillo"])
    if box_c:
        intro_style = (f"Style: Intro,Arial Black,86,{ass_color(txt_c)},{ass_color(txt_c)},{ass_color(box_c)},"
                       f"{ass_color(box_c)},-1,0,0,0,100,100,0,0,3,16,0,8,90,90,230,1")
    else:
        intro_style = (f"Style: Intro,Arial Black,84,{ass_color(txt_c)},{ass_color(txt_c)},{ass_color(out_c)},"
                       f"&H80000000,-1,0,0,0,100,100,0,0,1,7,3,8,90,90,230,1")
    lines = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "WrapStyle: 0",
        "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Sub,Arial Black,{size},{sub_c},{sub_c},&H00000000,&H90000000,-1,0,0,0,100,100,0,0,1,8,3,{align},70,70,{margin_v},1",
        intro_style, "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    if style.get("intro") and title:
        t = title.replace("{", "").replace("}", "").upper()
        lines.append(f"Dialogue: 1,{ass_time(0)},{ass_time(intro_dur)},Intro,,0,0,0,,{{\\fad(120,200)}}{t}")
    if style.get("subs", True):
        cw = [w for w in words if w["s"] >= cs - 0.05 and w["e"] <= ce + 0.05 and _clean_word(w["w"])]
        groups, cur = [], []
        for w in cw:
            if cur and (len(cur) >= 3 or sum(len(x["w"]) for x in cur) + len(w["w"]) > 18
                        or w["s"] - cur[-1]["e"] > 0.6 or re.search(r"[.!?…]$", cur[-1]["w"])):
                groups.append(cur)
                cur = []
            cur.append(w)
        if cur:
            groups.append(cur)
        for gi, g in enumerate(groups):
            nxt_start = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else ce
            g_end = min(nxt_start, g[-1]["e"] + 0.4) if nxt_start - g[-1]["e"] < 0.8 else g[-1]["e"] + 0.3
            toks = [_clean_word(x["w"]) for x in g]
            for j, w in enumerate(g):
                st = w["s"] if j else min(w["s"], g[0]["s"])
                en = g[j + 1]["s"] if j + 1 < len(g) else g_end
                if en - st < 0.05:
                    continue
                parts = [f"{{\\c{act_c}\\fscx112\\fscy112}}{tok}{{\\r}}" if k == j else tok for k, tok in enumerate(toks)]
                lines.append(f"Dialogue: 0,{ass_time(st - cs)},{ass_time(en - cs)},Sub,,0,0,0,,{' '.join(parts)}")
    return "\n".join(lines) + "\n"


def _cuts(words: list[dict], cs: float, ce: float, min_gap: float, skip_until: float = 0.8) -> list[float]:
    """Inicios de frase relativos al clip, separados al menos min_gap segundos."""
    from .selector import build_sentences
    cw = [w for w in words if cs <= w["s"] < ce]
    out = []
    for s in build_sentences(cw):
        t = s["s"] - cs
        if t > skip_until and t < (ce - cs) - 1.0 and (not out or t - out[-1] >= min_gap):
            out.append(round(t, 2))
    return out


SILENCE_MIN = 0.6   # pausas más largas que esto se recortan
SILENCE_PAD = 0.12  # aire que se deja antes y después de cada palabra


def silence_keep(words: list[dict], cs: float, ce: float) -> list[tuple[float, float]]:
    """Tramos (relativos al clip) que se conservan al quitar las pausas largas entre palabras."""
    dur = ce - cs
    cw = sorted((max(0.0, w["s"] - cs), min(dur, w["e"] - cs)) for w in words if cs - 0.05 <= w["s"] < ce)
    if not cw:
        return [(0.0, dur)]
    keep, a = [], 0.0
    prev_end = 0.0
    for s, e in cw:
        if s - prev_end > SILENCE_MIN:
            keep.append((a, prev_end + SILENCE_PAD))
            a = s - SILENCE_PAD
        prev_end = max(prev_end, e)
    if dur - prev_end > SILENCE_MIN:
        keep.append((a, prev_end + SILENCE_PAD))
    else:
        keep.append((a, dur))
    # alineado a la rejilla de 30 fps: así audio y video quitan exactamente lo mismo y no se desincronizan
    g = lambda t: round(t * 30) / 30
    out = [(g(max(0.0, x)), g(min(dur, y))) for x, y in keep]
    return [(x, y) for x, y in out if y - x > 0.05]


def make_remap(keep: list[tuple[float, float]]):
    """Función tiempo relativo original → tiempo relativo ya sin silencios."""
    starts, acc = [], 0.0
    for a, b in keep:
        starts.append(acc)
        acc += b - a

    def f(r: float) -> float:
        for (a, b), base in zip(keep, starts):
            if r < a:
                return base
            if r <= b:
                return base + (r - a)
        return acc
    return f


def remap_words(words: list[dict], cs: float, keep: list[tuple[float, float]]) -> list[dict]:
    """Traslada las marcas de tiempo de las palabras a la línea de tiempo ya sin silencios."""
    f = make_remap(keep)
    return [{**w, "s": round(cs + f(w["s"] - cs), 3), "e": round(cs + f(w["e"] - cs), 3)} for w in words]


def _even(x: float) -> int:
    return int(x) // 2 * 2


def render_clip(src: Path, clip: dict, words: list[dict], style: dict, out_path: Path,
                quality: str = "1080", log=print, cancel=lambda: False, progress=None) -> dict:
    """Crea el clip final. clip = {start, end, titulo}. Devuelve datos del resultado."""
    st = {**DEFAULT_STYLE, **(style or {})}
    cs, ce = float(clip["start"]), float(clip["end"])
    dur = ce - cs
    src_dur = dur  # tramo que se lee del original (dur cambia si se quitan silencios)
    if dur < 1:
        raise AppError("El clip es demasiado corto.")
    W, H = RES.get(str(quality), RES["1080"])
    info = probe(src)
    if not info["has_video"]:
        raise AppError("El archivo no tiene imagen de video.")
    sw, sh = info["width"], info["height"]
    work = TEMP / f"r_{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        has_audio = bool(info.get("has_audio", True))
        # ---------- encuadre
        manual = st.get("focus_x") is not None
        if manual:
            # el usuario tocó a la persona en "Ajustar encuadre"
            fx, fy = float(st["focus_x"]), float(st.get("focus_y") if st.get("focus_y") is not None else 0.4)
            pl = {"mode": "manual", "shots": [(0.0, fx, fy, False)], "ok": True, "split": None, "face_h": None, "cy": fy}
            zoom = max(1.0, min(2.0, float(st.get("focus_zoom") or 1.0)))
            log(f"Encuadre manual: x={fx:.2f}, acercamiento ×{zoom:.2f}")
        elif st["autoframe"] or st["fx_split"]:
            log("Buscando caras para el encuadre 9:16…")
            speech = [(w["s"] - cs, w["e"] - cs) for w in words if cs - 0.5 <= w["s"] <= ce]
            pl = facetrack.plan(facetrack.analyze(src, cs, ce, log=log), dur, speech=speech)
            zoom = facetrack.auto_zoom(pl.get("face_h"), sh) if pl["mode"] == "track" else 1.0
        else:
            pl = {"mode": "center", "shots": [(0.0, 0.5, 0.5, False)], "ok": True, "split": None, "face_h": None, "cy": 0.5}
            zoom = 1.0
        if not manual and not st["autoframe"] and pl["mode"] in ("track", "motion"):
            pl = {**pl, "shots": [(0.0, 0.5, 0.5, False)]}
            zoom = 1.0
        shots = facetrack.norm_shots(pl["shots"], float(pl.get("cy") or 0.5))
        split = bool(not manual and st["fx_split"] and pl.get("split"))
        framing_ok = bool(pl.get("ok"))
        if sw / sh > 9 / 16:
            cw, ch = _even(sh * 9 / 16), _even(sh)
        else:
            cw, ch = _even(sw), _even(min(sh, sw * 16 / 9))
        yc = (sh - ch) // 2
        zoomed = zoom > 1.01 and not split
        if zoomed:
            # acercar: recorte más pequeño, con la cara de cada plano a ~38 % desde arriba
            cw, ch = _even(cw / zoom), _even(ch / zoom)
            log(f"Las personas salen pequeñas: acercando el plano ×{zoom:.2f}.")

        def x_at(cx: float) -> int:
            return int(min(max(cx * sw - cw / 2, 0), sw - cw))

        def y_at(cy: float) -> int:
            return int(min(max(cy * sh - ch * 0.38, 0), sh - ch)) if zoomed else yc

        def base_chain(inp: str, out: str, xe: str, ye: str, tag: str) -> str:
            if split:
                scw = _even(min(sw, sh * 9 / 8))
                sch = _even(scw * 8 / 9)
                sy = (sh - sch) // 2
                xs = [int(min(max(cx * sw - scw / 2, 0), sw - scw)) for cx in pl["split"]]
                return (f"{inp}split=2[{tag}a][{tag}b];[{tag}a]crop={scw}:{sch}:{xs[0]}:{sy},scale={W}:{H // 2}[{tag}t];"
                        f"[{tag}b]crop={scw}:{sch}:{xs[1]}:{sy},scale={W}:{H // 2}[{tag}u];"
                        f"[{tag}t][{tag}u]vstack=2,fps=30,setsar=1{out}")
            return f"{inp}crop={cw}:{ch}:'{xe}':'{ye}',scale={W}:{H}:flags=lanczos,fps=30,setsar=1{out}"

        if split:
            log("Dos personas a la vez: pantalla dividida.")
        elif pl["mode"] == "track":
            log(f"Encuadre siguiendo a quien habla ({len(shots)} plano(s)).")
        elif pl["mode"] == "motion":
            log(f"No se vieron caras claras: encuadre siguiendo el movimiento ({len(shots)} plano(s)). Revisa el encuadre.")
        elif pl["mode"] == "center":
            log("No se detectaron caras ni movimiento claro: recorte centrado (revisa el encuadre).")
        if (pl.get("scenes") or 1) > 1:
            log(f"{pl['scenes']} tomas de cámara: cada una se encuadra por separado y el cambio es un corte seco.")
        chains = []
        xexpr = facetrack.crop_x_expr(shots, sw, cw)
        yexpr = facetrack.crop_y_expr(shots, sh, ch) if zoomed else str(yc)
        chains.append(base_chain("[0:v]", "[mv0]", xexpr, yexpr, "m"))
        mv = "[mv0]"
        # ---------- quitar silencios (después del encuadre, que usa los tiempos originales)
        src_words = words
        words = [w for w in words if cs - 0.05 <= w["s"] < ce]
        keep = silence_keep(words, cs, ce) if st["fx_cut_silence"] else [(0.0, dur)]
        cut_silence = len(keep) > 1 or (keep and (keep[0][0] > 0.05 or keep[-1][1] < dur - 0.05))
        fmap = make_remap(keep) if cut_silence else (lambda r: r)
        sel = ""
        if cut_silence:
            new_dur = sum(b - a for a, b in keep)
            sel = "+".join(f"gte(t,{a - 0.001:.4f})*lt(t,{b - 0.001:.4f})" for a, b in keep)
            log(f"Quitando silencios: {dur:.1f}s → {new_dur:.1f}s ({len(keep) - 1} corte(s)).")
            chains.append(f"[mv0]select='{sel}',setpts=N/30/TB[mv]")
            mv = "[mv]"
            words = remap_words(words, cs, keep)
            dur = new_dur
        # ---------- gancho: la frase más fuerte del clip, repetida delante como avance
        hook = clip.get("hook")
        hd, use_hook = 0.0, False
        if hook and st["fx_hook"] and has_audio:
            hs, he = float(hook[0]), float(hook[1])
            if not (cs <= hs < he <= cs + src_dur + 0.05 and 0.8 <= he - hs <= 5.0):
                log("Gancho descartado: no cae dentro del clip.")
            elif st["voice_mode"] != "none":
                log("Gancho omitido: la voz narradora ya ocupa el inicio del clip.")
            else:
                use_hook = True
                hd = round((he - hs) * 30) / 30
        inputs = ["-ss", f"{cs:.3f}", "-t", f"{src_dur:.3f}", "-i", str(src)]
        idx = 1
        main_a = "[0:a]"
        if has_audio and cut_silence:
            chains.append(f"[0:a]asetnsamples=n=64:p=0,aselect='{sel}',asetpts=N/SR/TB[acut]")
            main_a = "[acut]"
        v, a_src = mv, main_a
        hook_shot = None
        if use_hook:
            inputs += ["-ss", f"{hs:.3f}", "-t", f"{hd:.3f}", "-i", str(src)]
            idx = 2
            hook_shot = [x for x in shots if x[0] <= hs - cs + 0.01][-1] if shots else (0.0, 0.5, 0.5, False)
            chains.append(base_chain("[1:v]", "[hv]", str(x_at(hook_shot[1])), str(y_at(hook_shot[2])), "h"))
            fmt = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
            chains.append(f"[1:a]{fmt}[ha];{main_a}{fmt}[ma];[hv][ha]{mv}[ma]concat=n=2:v=1:a=1[cv][ca]")
            v, a_src = "[cv]", "[ca]"
            hook_words = [{**w, "s": round(cs + w["s"] - hs, 3), "e": round(cs + w["e"] - hs, 3)}
                          for w in src_words if hs - 0.05 <= w["s"] and w["e"] <= hs + hd + 0.05]
            words = hook_words + [{**w, "s": w["s"] + hd, "e": w["e"] + hd} for w in words]
            dur += hd
            log(f"Gancho al inicio: {hd:.1f}s de la frase más fuerte como avance.")
        ce = cs + dur
        post = []
        # ---------- zoom (hacia la cara, no al centro de la imagen)
        zcuts = _cuts(words, cs, ce, 3.0) if st["fx_zoom_cuts"] else []
        if st["fx_zoom_cuts"] or st["fx_slow_zoom"]:
            z = "1"
            if st["fx_slow_zoom"]:
                z = f"(1+0.07*in_time/{dur:.2f})"
            if zcuts:
                bounds = zcuts + [dur + 1]
                terms = "+".join(f"between(in_time,{bounds[i]:.2f},{bounds[i + 1]:.2f})"
                                 for i in range(0, len(bounds) - 1, 2))
                z = f"{z}*(1+0.12*({terms}))"
            xz, yz = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
            if not split:
                def face_pt(sh_):
                    fxo = min(1.0, max(0.0, (sh_[1] * sw - x_at(sh_[1])) / cw))
                    fyo = min(1.0, max(0.0, (sh_[2] * sh - y_at(sh_[2])) / ch))
                    return fxo, fyo
                pts = []
                if hook_shot:
                    pts.append((0.0,) + face_pt(hook_shot))
                for t, *_rest in shots:
                    pts.append((hd + fmap(t),) + face_pt((t, *_rest)))
                pts.sort(key=lambda p_: p_[0])
                fxe = facetrack.piecewise_expr([(t, round(fx_, 3), True) for t, fx_, _ in pts], "in_time", 0)
                fye = facetrack.piecewise_expr([(t, round(fy_, 3), True) for t, _, fy_ in pts], "in_time", 0)
                xz = f"max(0,min(iw-iw/zoom,({fxe})*iw-iw/zoom/2))"
                yz = f"max(0,min(ih-ih/zoom,({fye})*ih-ih/zoom/2))"
            post.append(f"zoompan=z='{z}':x='{xz}':y='{yz}':d=1:s={W}x{H}:fps=30")
        if st["fx_vignette"]:
            post.append("vignette=angle=PI/5")
        if st["fx_cinema"]:
            bh = _even(H * 0.07)
            post.append(f"drawbox=x=0:y=0:w=iw:h={bh}:color=black:t=fill,drawbox=x=0:y=ih-{bh}:w=iw:h={bh}:color=black:t=fill")
        if use_hook:
            # destello corto al pasar del avance al clip
            post.append(f"eq=brightness='0.3*max(0,1-abs(t-{hd:.3f})/0.1)':eval=frame")
        # ---------- voz
        audio_inputs = []
        tts_dur = 0.0
        if st["voice_mode"] in ("narra", "mezcla") and clip.get("titulo"):
            from .tts import synthesize
            log("Generando voz narradora del título…")
            mp3 = synthesize(clip["titulo"], work / "voz.mp3", st["voice"], int(st["voice_rate"]))
            tts_dur = probe(mp3)["duration"]
            audio_inputs.append(mp3)
        intro_dur = max(3.0, min(6.0, tts_dur + 0.3)) if tts_dur else 3.0
        if st["fx_flash"]:
            fl = sorted(set(([intro_dur] if st["intro"] else []) + _cuts(words, cs, ce, 6.0, 2.0)))
            if fl:
                terms = "+".join(f"max(0,1-abs(t-{c:.2f})/0.12)" for c in fl[:12])
                post.append(f"eq=brightness='0.45*({terms})':eval=frame")
        # ---------- subtítulos e intro
        (work / "subs.ass").write_text(build_ass(words, cs, ce, st, clip.get("titulo", ""), intro_dur, split),
                                       encoding="utf-8")
        post.append("ass=subs.ass")
        chains.append(f"{v}{','.join(post)}[vs]")
        v = "[vs]"
        # ---------- logo
        logo = Path(st.get("logo_path") or "")
        if st["logo"] and logo.is_file():
            inputs += ["-i", str(logo)]
            lw = _even(W * max(5, min(40, int(st["logo_size"]))) / 100)
            m = int(W * 0.04) + (_even(H * 0.07) if st["fx_cinema"] else 0)
            pos = {"tl": (f"{int(W * 0.04)}", f"{m}"), "tr": (f"W-w-{int(W * 0.04)}", f"{m}"),
                   "bl": (f"{int(W * 0.04)}", f"H-h-{m}"), "br": (f"W-w-{int(W * 0.04)}", f"H-h-{m}")}
            x, y = pos.get(st["logo_corner"], pos["tr"])
            chains.append(f"[{idx}:v]scale={lw}:-1,format=rgba[lg];{v}[lg]overlay=x={x}:y={y}[vl]")
            v = "[vl]"
            idx += 1
        # ---------- barra de progreso
        if st["fx_progress"]:
            bh = max(8, _even(H * 0.008))
            y = f"H-h-{_even(H * 0.07)}" if st["fx_cinema"] else "H-h"
            chains.append(f"color=c=0xFF2D55:s={W}x{bh}:r=30:d={dur:.3f}[pb];"
                          f"{v}[pb]overlay=x='-W+W*t/{dur:.3f}':y={y}:eof_action=pass[vp]")
            v = "[vp]"
        # ---------- audio
        loud = ",loudnorm=I=-14:TP=-1.5:LRA=11" if st["fx_loudnorm"] else ""
        if audio_inputs and has_audio:
            inputs += ["-i", str(audio_inputs[0])]
            vol = max(0, min(200, int(st["voice_volume"]))) / 100
            base_vol = 0 if st["voice_mode"] == "narra" else 0.22
            td = tts_dur + 0.15
            # se normaliza el audio original antes de mezclar: la voz se pone encima a su volumen elegido
            chains.append(f"{a_src}{loud.lstrip(',') or 'anull'},volume='if(lt(t,{td:.2f}),{base_vol},1)':eval=frame[a0];"
                          f"[{idx}:a]volume={vol:.2f}[a1];[a0][a1]amix=inputs=2:duration=first:normalize=0,"
                          f"alimiter=limit=0.95[aout]")
            amap = "[aout]"
        elif has_audio and (cut_silence or loud or use_hook):
            chains.append(f"{a_src}{loud.lstrip(',') or 'anull'}[aout]")
            amap = "[aout]"
        else:
            amap = "0:a?"
        (work / "filter.txt").write_text(";\n".join(chains), encoding="utf-8")
        preset, crf = ("faster", "22") if W >= 2000 else ("veryfast", "21")
        cmd = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
               *inputs, "-/filter_complex", "filter.txt", "-map", v, "-map", amap,
               "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p", "-r", "30",
               "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart",
               "-t", f"{dur:.3f}", str(out_path.resolve())]

        def on_line(line):
            if progress and line.startswith("out_time_us="):
                try:
                    progress(min(1.0, int(line.split("=")[1]) / 1e6 / dur))
                except ValueError:
                    pass
        log(f"Renderizando {W}x{H}…")
        run(cmd, cwd=work, cancel=cancel, on_line=on_line)
        thumb = out_path.with_suffix(".jpg")
        thumbnail(out_path, thumb, min(dur / 2, intro_dur + 0.5))
        return {
            "path": str(out_path), "thumb": str(thumb), "duration": round(dur, 2),
            "size": out_path.stat().st_size, "framing_ok": framing_ok, "split": split,
            "framing": "split" if split else pl["mode"], "zoom": zoom, "hook": hd,
            "scenes": pl.get("scenes") or 1,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def quick_preview(src: Path, start: float, end: float, out_path: Path, cancel=lambda: False) -> Path:
    """Vista rápida: recorte centrado 540x960, sin efectos (para el modo En vivo)."""
    info = probe(src)
    sw, sh = info["width"], info["height"]
    cw = _even(min(sw, sh * 9 / 16))
    run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
         "-i", str(src), "-vf", f"crop={cw}:{_even(sh)},scale=540:960,setsar=1", "-c:v", "libx264",
         "-preset", "ultrafast", "-crf", "28", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
         str(out_path)], cancel=cancel)
    return out_path


def thumbnail(video: Path, out: Path, t: float = 1.0) -> Path | None:
    try:
        run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video),
             "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", str(out)])
        return out
    except AppError:
        return None
