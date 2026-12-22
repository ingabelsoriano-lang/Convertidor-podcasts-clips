"""Tareas en segundo plano con estado observable (se envía al navegador por SSE)."""
from __future__ import annotations

import threading
import time
import traceback
import uuid

from .errors import AppError, Cancelled


class Job:
    def __init__(self, kind: str, params: dict):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.params = params
        self.status = "en_cola"        # en_cola | trabajando | listo | error | cancelado
        self.stage = "En cola"
        self.progress = 0.0            # 0..1
        self.done = 0
        self.total = 0
        self.logs: list[str] = []
        self.clips: list[dict] = []
        self.discarded: list[dict] = []
        self.error = ""
        self.error_detail = ""
        self.extra: dict = {}
        self.started = time.time()
        self.finished: float | None = None
        self.version = 0
        self._cancel = threading.Event()
        self._cond = threading.Condition()
        self.forgotten: set[str] = set()   # clips borrados por el usuario: no se vuelven a mostrar

    # --- helpers usados por los procesos
    def log(self, msg: str):
        stamp = time.strftime("%H:%M:%S")
        with self._cond:
            self.logs.append(f"[{stamp}] {msg}")
            if len(self.logs) > 3000:
                self.logs = self.logs[-2000:]
            self._bump()

    def update(self, **kw):
        with self._cond:
            for k, v in kw.items():
                if k == "extra":
                    self.extra.update(v)
                else:
                    setattr(self, k, v)
            self._bump()

    def _bump(self):
        self.version += 1
        self._cond.notify_all()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self):
        self._cancel.set()
        self.log("Parando…")

    def wait_change(self, version: int, timeout: float = 15) -> int:
        with self._cond:
            if self.version == version:
                self._cond.wait(timeout)
            return self.version

    def snapshot(self, log_from: int = 0) -> dict:
        with self._cond:
            return {
                "id": self.id, "kind": self.kind, "status": self.status, "stage": self.stage,
                "progress": round(self.progress, 4), "done": self.done, "total": self.total,
                "elapsed": round((self.finished or time.time()) - self.started),
                "logs": self.logs[log_from:], "log_count": len(self.logs),
                "clips": self.clips, "discarded": self.discarded[:60],
                "error": self.error, "error_detail": self.error_detail, "extra": self.extra,
                "version": self.version,
            }


JOBS: dict[str, Job] = {}


def forget_clip(clip_id: str):
    """Quita un clip borrado de las pantallas de todas las tareas (p. ej. la del directo que sigue en marcha)."""
    for job in list(JOBS.values()):
        with job._cond:
            job.forgotten.add(clip_id)
            if any(c.get("id") == clip_id for c in job.clips):
                job.clips = [c for c in job.clips if c.get("id") != clip_id]
                job._bump()


def start(kind: str, params: dict, target) -> Job:
    job = Job(kind, params)
    JOBS[job.id] = job

    def runner():
        job.update(status="trabajando")
        try:
            target(job)
            if job.cancelled():
                job.update(status="cancelado", stage="Cancelado")
            else:
                job.update(status="listo", progress=1.0)
        except Cancelled:
            job.update(status="cancelado", stage="Cancelado")
            job.log("Tarea cancelada.")
        except AppError as e:
            job.log("ERROR: " + e.message + (f"\n{e.detail}" if e.detail else ""))
            job.update(status="error", error=e.message, error_detail=e.detail)
        except Exception as e:  # error inesperado: lo mostramos igual en español
            job.log(traceback.format_exc())
            job.update(status="error", error="Ocurrió un error inesperado. Mira 'Ver detalle técnico'.",
                       error_detail=repr(e))
        finally:
            job.update(finished=time.time())

    threading.Thread(target=runner, daemon=True, name=f"job-{job.id}").start()
    return job


def get(job_id: str) -> Job | None:
    return JOBS.get(job_id)
