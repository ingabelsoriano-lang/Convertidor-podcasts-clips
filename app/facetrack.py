"""Encuadre automático 9:16: detecta caras (OpenCV YuNet) y sigue a quien habla.

Cómo decide:
- Caras ~3 veces por segundo. Quien habla = la cara cuya boca más se mueve, medida sobre la
  imagen a resolución completa (sirve aunque la cara sea pequeña) y solo mientras hay voz.
- Si no hay caras claras (gente de espaldas, planos muy abiertos), encuadra donde hay movimiento
  en vez de dejar un recorte centrado que puede caer en un sofá vacío.
- Si las caras salen pequeñas, acerca el plano para que la persona llene la pantalla vertical.
"""
from __future__ import annotations

import statistics
import urllib.request
from pathlib import Path

from .config import MODELS

YUNET_URL = "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
YUNET_PATH = MODELS / "face_detection_yunet_2023mar.onnx"
SAMPLE_FPS = 3.0
DET_W = 1280          # resolución para detectar: en planos abiertos las caras son pequeñas
FACE_TARGET = 0.11    # alto de cara deseado respecto al alto del encuadre vertical


def ensure_model(log=print) -> Path | None:
    if YUNET_PATH.exists() and YUNET_PATH.stat().st_size > 100_000:
        return YUNET_PATH
    try:
        log("Descargando detector de caras (una sola vez, ~230 KB)…")
        tmp = YUNET_PATH.with_suffix(".part")
        urllib.request.urlretrieve(YUNET_URL, tmp)
        tmp.replace(YUNET_PATH)
        return YUNET_PATH
    except Exception as e:  # sin internet: se usa el movimiento o un recorte centrado
        log(f"No se pudo descargar el detector de caras ({e}). Se encuadrará por movimiento.")
        return None


CUT_HZ = 10.0         # frecuencia con la que se buscan cambios de cámara


def _is_cut(a, b) -> bool:
    """¿Cambio de cámara entre dos miniaturas en gris? Cambia casi toda la imagen o su histograma."""
    import cv2

    diff = cv2.absdiff(a, b)
    frac = float((diff > 30).mean())
    ha = cv2.calcHist([a], [0], None, [32], [0, 256])
    hb = cv2.calcHist([b], [0], None, [32], [0, 256])
    corr = float(cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL))
    return frac > 0.5 or corr < 0.55


def analyze(src: Path, start: float, end: float, log=print) -> dict:
    """Muestras a ~3 fps: {t, cut, faces:[(cx, cy, w, h, act)], motion:(cx, fuerza)} en coordenadas 0-1.
    t sale de la marca de tiempo real de cada fotograma (el salto inicial cae en un fotograma clave y
    no es exacto). 'cut' = hubo cambio de cámara justo antes; se toma una muestra en ese instante."""
    import cv2
    import numpy as np

    try:
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
    except Exception:
        pass
    model = ensure_model(log)
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        return {"samples": [], "ok": False, "ratio": 0.0}
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    W = cap.get(cv2.CAP_PROP_FRAME_WIDTH)
    H = cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
    scale = DET_W / W if W > DET_W else 1.0
    dw, dh = int(W * scale), int(H * scale)
    det = cv2.FaceDetectorYN.create(str(model), "", (dw, dh), 0.6, 0.3, 80) if model else None
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    dur = end - start
    cut_step = max(1, int(round(fps / CUT_HZ)))
    max_frames = int((dur + 15) * fps) + 50       # margen por si el salto cayó antes del inicio
    samples = []
    prev_mouths: list[tuple[float, "np.ndarray"]] = []
    prev_tiny = None      # miniatura de la muestra anterior (movimiento)
    prev_cut = None       # miniatura del último chequeo de cambio de cámara
    next_t = 0.0
    i = 0
    use_pos = True
    while i < max_frames:
        if not cap.grab():
            break
        i += 1
        pm = cap.get(cv2.CAP_PROP_POS_MSEC) if use_pos else 0
        if use_pos and pm <= 0 and i > 2:
            use_pos = False       # este archivo no da marcas de tiempo: se cuentan fotogramas
        t = pm / 1000 - start if use_pos and pm > 0 else (i - 1) / fps
        if t < -0.02:
            continue
        if t > dur:
            break
        sample_due = t + 1e-3 >= next_t
        if not sample_due and i % cut_step:
            continue
        ok, frame = cap.retrieve()
        if not ok:
            break
        tiny_cut = cv2.resize(frame, (96, 54), interpolation=cv2.INTER_AREA)
        tiny_cut = cv2.cvtColor(tiny_cut, cv2.COLOR_BGR2GRAY)
        cut = prev_cut is not None and _is_cut(prev_cut, tiny_cut)
        prev_cut = tiny_cut
        if not (sample_due or cut):
            continue
        next_t = t + 1 / SAMPLE_FPS
        gray_full = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if cut:
            prev_mouths, prev_tiny = [], None
        out, mouths = [], []
        if det is not None:
            small = cv2.resize(frame, (dw, dh)) if scale != 1.0 else frame
            _, faces = det.detect(small)
            for f in (faces if faces is not None else []):
                x, y, w, h = [float(v) for v in f[:4]]
                if w < dw * 0.012:
                    continue
                # boca medida en la imagen original (más píxeles que en la reducida)
                X, Y, Wf, Hf = x / scale, y / scale, w / scale, h / scale
                x0, y0 = max(0, int(X + Wf * 0.2)), max(0, int(Y + Hf * 0.6))
                x1, y1 = min(int(W), int(X + Wf * 0.8)), min(int(H), int(Y + Hf * 1.0))
                cx = (x + w / 2) / dw
                act = 0.0
                if x1 - x0 > 3 and y1 - y0 > 3:
                    m = cv2.equalizeHist(cv2.resize(gray_full[y0:y1, x0:x1], (48, 24))).astype("float32")
                    near = [pm_ for pc, pm_ in prev_mouths if abs(pc - cx) < 0.06]
                    if near:
                        act = float(np.mean(np.abs(m - near[0])))
                    mouths.append((cx, m))
                out.append((cx, (y + h / 2) / dh, w / dw, h / dh, act))
        prev_mouths = mouths
        # movimiento: dónde cambia la imagen respecto a la muestra anterior
        tiny = cv2.GaussianBlur(cv2.resize(gray_full, (160, 90)), (5, 5), 0)
        motion = None
        if prev_tiny is not None:
            diff = cv2.absdiff(tiny, prev_tiny)
            mask = (diff > 22).astype("float32")
            total = float(mask.sum())
            if 15 < total < mask.size * 0.45:
                cols = mask.sum(axis=0)
                motion = (float((cols * np.arange(160)).sum() / total) / 160, total / mask.size)
        prev_tiny = tiny
        samples.append({"t": max(0.0, t), "cut": bool(cut), "faces": out, "motion": motion})
    cap.release()
    with_face = sum(1 for s in samples if s["faces"])
    ratio = with_face / max(1, len(samples))
    cuts = sum(1 for s in samples if s["cut"])
    return {"samples": samples, "ok": ratio >= 0.5, "ratio": ratio, "src_w": W, "src_h": H, "cuts": cuts}


def _tracks(samples: list[dict]) -> list[dict]:
    """Agrupa caras por posición horizontal en 'personas'."""
    tracks: list[dict] = []
    for s in samples:
        for f in s["faces"]:
            cx = f[0]
            best = min(tracks, key=lambda tr: abs(tr["cx"] - cx), default=None)
            if best and abs(best["cx"] - cx) < 0.1:
                best["pts"].append((s["t"], f))
                best["cx"] = 0.8 * best["cx"] + 0.2 * cx
            else:
                tracks.append({"cx": cx, "pts": [(s["t"], f)]})
    n = max(1, len(samples))
    return [t for t in tracks if len(t["pts"]) / n >= 0.12]


def _speaking(speech: list[tuple[float, float]] | None, t: float) -> bool:
    if not speech:
        return True
    return any(a - 0.3 <= t <= b + 0.3 for a, b in speech)


def _motion_plan(samples: list[dict], t0: float = 0.0, min_shot: float = 2.5) -> dict | None:
    """Plan por movimiento cuando no hay caras: sigue la zona con más acción, sin temblores."""
    pts = [(s["t"], s["motion"][0]) for s in samples if s.get("motion")]
    if len(pts) < max(3, len(samples) * 0.3):
        return None
    shots, cur, since = [], None, 0.0
    for k, (t, _) in enumerate(pts):
        window = [cx for _, cx in pts[max(0, k - 4): k + 5]]
        cx = statistics.median(window)
        if cur is None:
            cur, since = cx, t
            shots.append((t0, cx, 0.5))
        elif abs(cx - cur) > 0.18 and t - since >= min_shot:
            cur, since = cx, t
            shots.append((t, cx, 0.5))
    return {"mode": "motion", "shots": shots, "split": None, "face_h": None}


def _scene_plan(samples: list[dict], t0: float, speech, min_shot: float) -> dict:
    """Plan de una sola toma: shots [(t, cx, cy)]."""
    ratio = sum(1 for s in samples if s["faces"]) / max(1, len(samples))
    tracks = _tracks(samples) if ratio >= 0.35 else []
    if not tracks:
        return _motion_plan(samples, t0) or {"mode": "center", "shots": [(t0, 0.5, 0.5)], "split": None, "face_h": None}
    tracks.sort(key=lambda t: t["cx"])
    # ¿dos personas a la vez la mayor parte del tiempo?
    split = None
    if len(tracks) >= 2:
        a, b = tracks[0], tracks[-1]
        both = len({round(t, 2) for t, _ in a["pts"]} & {round(t, 2) for t, _ in b["pts"]}) / len(samples)
        if both >= 0.5 and b["cx"] - a["cx"] > 0.25:
            split = (statistics.median(f[0] for _, f in a["pts"]), statistics.median(f[0] for _, f in b["pts"]))
    # quién habla: la boca que más se mueve (suavizado), solo cuando la transcripción dice que hay voz
    act = {i: [] for i in range(len(tracks))}
    for s in samples:
        for i, tr in enumerate(tracks):
            f = next((f for f in s["faces"] if abs(f[0] - tr["cx"]) < 0.1), None)
            act[i].append(f[4] if f else -1.0)
    picks: list[tuple[float, int]] = []
    cur, cur_since = None, 0.0
    win = 4
    for k, s in enumerate(samples):
        t = s["t"]
        scores = []
        for i in act:
            seg = act[i][max(0, k - win): k + win + 1]
            present = [a for a in seg if a >= 0]
            scores.append(sum(present) / len(seg) if present else -1)
        best = max(range(len(scores)), key=lambda i: scores[i])
        if scores[best] < 0:
            continue
        if cur is None:
            cur, cur_since = best, t
            picks.append((t0, best))
        elif (best != cur and t - cur_since >= min_shot and scores[best] > scores[cur] * 1.25
              and _speaking(speech, t)):
            cur, cur_since = best, t
            picks.append((t, best))
    if not picks:
        picks = [(t0, 0)]
    # cada persona encuadrada con su posición mediana (sin temblores)
    pos = [(statistics.median(f[0] for _, f in tr["pts"]), statistics.median(f[1] for _, f in tr["pts"]))
           for tr in tracks]
    shots = [(t, pos[i][0], pos[i][1]) for t, i in picks]
    faces = [f for tr in tracks for _, f in tr["pts"]]
    return {"mode": "track", "shots": shots, "split": split, "face_h": statistics.median(f[3] for f in faces)}


def plan(analysis: dict, dur: float, speech: list[tuple[float, float]] | None = None,
         min_shot: float = 1.6) -> dict:
    """Plan de encuadre: {'mode', 'shots': [(t, cx, cy, corte_seco)], 'split', 'face_h', 'cy', 'ok', 'scenes'}.
    Con varias cámaras, cada toma se analiza aparte (las caras de una toma no se mezclan con las de otra)
    y al cambiar de cámara el encuadre salta en seco en vez de hacer un paneo.
    speech: intervalos (relativos al clip) en los que alguien habla, sacados de la transcripción."""
    samples = analysis.get("samples") or []
    center = {"mode": "center", "shots": [(0.0, 0.5, 0.5, False)], "ok": False, "split": None, "face_h": None,
              "cy": 0.5, "scenes": 1}
    if not samples:
        return center
    scenes, cur = [], []
    for s in samples:
        if s.get("cut") and cur:
            scenes.append(cur)
            cur = []
        cur.append(s)
    scenes.append(cur)
    shots, modes, face_hs, split = [], [], [], None
    for k, sc in enumerate(scenes):
        t0 = 0.0 if k == 0 else sc[0]["t"]
        p = _scene_plan(sc, t0, speech, min_shot)
        modes.append(p["mode"])
        if p.get("face_h"):
            face_hs.append(p["face_h"])
        if len(scenes) == 1:
            split = p.get("split")
        shots += [(t, cx, cy, k > 0 and j == 0) for j, (t, cx, cy) in enumerate(p["shots"])]
    mode = "track" if "track" in modes else "motion" if "motion" in modes else "center"
    # con varias tomas se acerca según la toma con caras más grandes, para no recortar de más los primeros planos
    face_h = max(face_hs) if face_hs else None
    cys = [cy for _, _, cy, _ in shots]
    return {"mode": mode, "shots": shots, "split": split, "ok": analysis.get("ok", False), "face_h": face_h,
            "cy": statistics.median(cys) if cys else 0.5, "scenes": len(scenes)}


def auto_zoom(face_h: float | None, src_h: int) -> float:
    """Cuánto acercar para que la cara no quede diminuta (limitado para no perder nitidez)."""
    if not face_h:
        return 1.0
    zmax = 1.7 if src_h >= 1000 else 1.35
    return round(max(1.0, min(zmax, FACE_TARGET / face_h)), 2)


def norm_shots(shots, cy_default: float = 0.5) -> list[tuple[float, float, float, bool]]:
    """Acepta planos viejos (t, cx) y nuevos (t, cx, cy, corte_seco)."""
    out = []
    for s in shots:
        t, cx = float(s[0]), float(s[1])
        cy = float(s[2]) if len(s) > 2 and s[2] is not None else cy_default
        hard = bool(s[3]) if len(s) > 3 else False
        out.append((t, cx, cy, hard))
    return out or [(0.0, 0.5, cy_default, False)]


def piecewise_expr(points: list[tuple[float, float, bool]], var: str = "t", ease: float = 0.35,
                   min_change: float = 0.0) -> str:
    """Expresión ffmpeg por tramos: [(t, valor, corte_seco)]. Entre tramos hace un paneo suave de 'ease'
    segundos, salvo en los cortes secos (cambio de cámara). Va entre comillas simples en el filtro."""
    clean = [points[0]]
    for t, x, hard in points[1:]:
        if abs(x - clean[-1][1]) > min_change or (hard and x != clean[-1][1]):
            clean.append((t, x, hard))

    def fmt(x):
        return f"{x:.4f}".rstrip("0").rstrip(".") if isinstance(x, float) else str(x)

    def seg(i):
        t, x, hard = clean[i]
        if i == 0 or hard or ease <= 0:
            return fmt(x)
        px = clean[i - 1][1]
        return f"if(lt({var},{t + ease:.2f}),{fmt(px)}+({fmt(x)}-{fmt(px)})*({var}-{t:.2f})/{ease},{fmt(x)})"

    expr = seg(len(clean) - 1)
    for i in range(len(clean) - 2, -1, -1):
        expr = f"if(lt({var},{clean[i + 1][0]:.2f}),{seg(i)},{expr})"
    return expr


def crop_x_expr(shots, src_w: int, crop_w: int, ease: float = 0.35) -> str:
    """Expresión ffmpeg (variable t) para la x del recorte, con paneo suave entre planos y salto seco
    en los cambios de cámara."""
    pts = [(t, int(min(max(cx * src_w - crop_w / 2, 0), src_w - crop_w)), hard)
           for t, cx, _, hard in norm_shots(shots)]
    return piecewise_expr(pts, "t", ease, crop_w * 0.08)


def crop_y_expr(shots, src_h: int, crop_h: int, ease: float = 0.35) -> str:
    """y del recorte cuando hay acercamiento: la cara de cada plano a ~38 % desde arriba."""
    pts = [(t, int(min(max(cy * src_h - crop_h * 0.38, 0), src_h - crop_h)), hard)
           for t, _, cy, hard in norm_shots(shots)]
    return piecewise_expr(pts, "t", ease, crop_h * 0.06)
