"""Transcripción local con faster-whisper y marcas de tiempo por palabra."""
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from .config import MODELS, TEMP, load_settings
from .errors import AppError, Cancelled
from .tools import ffmpeg_bin, run

_models: dict = {}
_loading: dict = {}          # tamaño -> Future de la carga en curso (compartida entre trabajos)
_model_lock = threading.Lock()


def _load(size: str):
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise AppError("Falta instalar faster-whisper (pip install -r requirements.txt).", str(e))
    try:
        m = WhisperModel(
            size, device="cpu", compute_type="int8",
            cpu_threads=max(2, (os.cpu_count() or 4) - 1),
            download_root=str(MODELS),
        )
    except Exception as e:
        raise AppError(
            f"No se pudo cargar el modelo de transcripción '{size}'. La primera vez se descarga de internet (~250 MB a 1,6 GB).",
            str(e),
        )
    _models[size] = m
    return m


def _downloaded_mb() -> int:
    """MB ya bajados de un modelo que se está descargando (archivos .incomplete)."""
    try:
        return int(sum(p.stat().st_size for p in MODELS.rglob("*.incomplete")) / 1e6)
    except OSError:
        return 0


def get_model(size: str | None = None, cancel=lambda: False, log=None):
    """Carga (y la primera vez descarga) el modelo. La carga corre en su propio hilo: si el usuario
    pulsa Parar, el trabajo se cancela al momento y la descarga sigue de fondo para la próxima vez."""
    from concurrent.futures import Future, TimeoutError as FutTimeout
    size = size or load_settings()["whisper_model"]
    with _model_lock:
        if size in _models:
            return _models[size]
        fut = _loading.get(size)
        if fut is None:
            fut = Future()
            _loading[size] = fut

            def worker():
                try:
                    fut.set_result(_load(size))
                except BaseException as e:  # se entrega al trabajo que espera
                    fut.set_exception(e)
                finally:
                    with _model_lock:
                        _loading.pop(size, None)
            threading.Thread(target=worker, daemon=True, name=f"whisper-{size}").start()
    last_mb = -1
    while True:
        try:
            return fut.result(timeout=1)
        except FutTimeout:
            pass
        if cancel():
            raise Cancelled()
        mb = _downloaded_mb()
        if log and mb and mb // 100 != last_mb // 100:
            log(f"Descargando el modelo '{size}': {mb} MB (solo la primera vez)…")
            last_mb = mb


def extract_audio(src: Path, dst: Path, start: float | None = None, dur: float | None = None, cancel=None) -> Path:
    cmd = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if dur:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)]
    run(cmd, cancel=cancel)
    return dst


def load_wav(path: Path):
    """Lee un WAV 16 kHz mono como float32 (evita depender de PyAV)."""
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as w:
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _cache_key(path: Path, size: str, lang: str) -> str:
    st = path.stat()
    raw = f"{path.resolve()}|{st.st_size}|{int(st.st_mtime)}|{size}|{lang}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def transcribe_audio(wav: Path, language: str | None, offset: float = 0.0,
                     progress=None, cancel=lambda: False, total: float | None = None, beam_size: int = 5) -> dict:
    model = get_model(cancel=cancel)
    lang = None if (not language or language == "auto") else language
    audio = load_wav(wav)
    segments, info = model.transcribe(
        audio, language=lang, word_timestamps=True, vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500}, beam_size=beam_size,
        condition_on_previous_text=False,
    )
    total = total or info.duration or 1
    words, segs = [], []
    for seg in segments:
        if cancel():
            raise Cancelled()
        segs.append({"s": round(seg.start + offset, 2), "e": round(seg.end + offset, 2), "text": seg.text.strip()})
        for w in seg.words or []:
            t = w.word.strip()
            if t:
                words.append({"w": t, "s": round(w.start + offset, 2), "e": round(w.end + offset, 2)})
        if progress:
            progress(min(1.0, seg.end / total), seg.end)
    add_loudness(words, audio, offset)
    return {"words": words, "segments": segs, "language": info.language, "duration": info.duration}


def add_loudness(words: list[dict], audio, offset: float = 0.0, sr: int = 16000) -> None:
    """Añade a cada palabra 'a': volumen en dB (RMS). Sirve para detectar gritos, risas y subidas de tono,
    que la IA no puede 'oír' leyendo solo el texto."""
    import numpy as np

    n = len(audio)
    for w in words:
        a = max(0, int((w["s"] - offset) * sr))
        b = min(n, max(a + 160, int((w["e"] - offset) * sr)))
        seg = audio[a:b]
        if len(seg):
            rms = float(np.sqrt(np.mean(np.square(seg, dtype=np.float64))))
            w["a"] = round(20 * np.log10(max(rms, 1e-5)), 1)


def transcribe_file(path: Path, log=print, progress=None, cancel=lambda: False) -> dict:
    """Transcribe un video completo (con caché para no repetir trabajo)."""
    st = load_settings()
    size, lang = st["whisper_model"], st["language"]
    key = _cache_key(path, size, lang)
    cache = TEMP / f"transcript_{key}.json"
    if cache.exists():
        log("Transcripción encontrada en caché, se reutiliza.")
        return json.loads(cache.read_text(encoding="utf-8"))
    wav = TEMP / f"audio_{key}.wav"
    log(f"Cargando modelo de transcripción '{size}' (la primera vez se descarga)…")
    get_model(size, cancel=cancel, log=log)
    log("Extrayendo audio…")
    extract_audio(path, wav, cancel=cancel)
    log("Transcribiendo con marcas de tiempo por palabra…")
    try:
        data = transcribe_audio(wav, lang, progress=progress, cancel=cancel)
    finally:
        wav.unlink(missing_ok=True)
    if not data["words"]:
        raise AppError("No se detectó voz en el video. ¿Tiene audio? Prueba con otro tramo o revisa el idioma en Ajustes de IA.")
    cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    log(f"Transcripción lista: {len(data['words'])} palabras, idioma '{data['language']}'.")
    return data
