"""Errores con mensajes claros en español para mostrar al usuario."""


class AppError(Exception):
    """Error pensado para enseñarse tal cual en la interfaz."""

    def __init__(self, message: str, detail: str = "", kind: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.kind = kind  # p. ej. "limite": se agotó la cuota de la IA


class Cancelled(Exception):
    """El usuario paró la tarea."""
