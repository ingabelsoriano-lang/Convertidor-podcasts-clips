"""Proveedores de IA. Para añadir otro proveedor, crea una clase con .json() y .text()
y regístrala en get_provider() y en config.PROVIDERS."""
from __future__ import annotations

import json

from .config import PROVIDERS, get_api_key, load_settings
from .errors import AppError


class AIProvider:
    name = "base"
    model = ""

    def json(self, system: str, user: str, schema: dict, max_tokens: int = 16000) -> dict:
        raise NotImplementedError

    def text(self, system: str, user: str, max_tokens: int = 4000) -> str:
        raise NotImplementedError


class ClaudeProvider(AIProvider):
    name = "claude"

    def __init__(self, model: str, api_key: str):
        import anthropic

        self.anthropic = anthropic
        self.model = model
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=300)

    def _call(self, system: str, user: str, max_tokens: int, output_format: dict | None = None):
        a = self.anthropic
        kwargs = dict(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "medium", **({"format": output_format} if output_format else {})},
        )
        # Si un filtro de seguridad rechaza la petición, la API reintenta sola con otro modelo.
        use_fallback = self.model in ("claude-opus-5-5", "claude-sonnet-5-5")
        try:
            if use_fallback:
                resp = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except a.AuthenticationError as e:
            raise AppError("La clave de API de Claude no es válida. Revísala en 'Ajustes de IA'.", str(e))
        except a.PermissionDeniedError as e:
            raise AppError("Tu clave de Claude no tiene permiso para ese modelo. Prueba otro modelo en 'Ajustes de IA'.", str(e))
        except a.NotFoundError as e:
            raise AppError(f"El modelo '{self.model}' no existe o no está disponible para tu cuenta.", str(e))
        except a.RateLimitError as e:
            raise AppError("Claude está limitando las peticiones (demasiadas o sin saldo). Espera un poco o revisa tu saldo.",
                           str(e), kind="limite")
        except a.BadRequestError as e:
            msg = str(e)
            if "credit" in msg.lower() or "balance" in msg.lower():
                raise AppError("Tu cuenta de Claude no tiene saldo suficiente.", msg)
            raise AppError("Claude rechazó la petición.", msg)
        except a.APIConnectionError as e:
            raise AppError("No se pudo conectar con Claude. Revisa tu internet.", str(e))
        except a.APIStatusError as e:
            raise AppError("Claude devolvió un error temporal. Inténtalo de nuevo en unos minutos.", str(e))
        if resp.stop_reason == "refusal":
            raise AppError("Claude no quiso analizar este fragmento (filtro de seguridad).")
        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        return text, resp.stop_reason

    def json(self, system, user, schema, max_tokens=16000):
        text, stop = self._call(system, user, max_tokens, {"type": "json_schema", "schema": schema})
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            if stop == "max_tokens":
                raise AppError("La respuesta de la IA se cortó por larga. Prueba con un tramo más corto.", text[-300:])
            raise AppError("La IA devolvió un formato inesperado.", text[:500] + str(e))

    def text(self, system, user, max_tokens=4000):
        return self._call(system, user, max_tokens)[0].strip()


class GeminiProvider(AIProvider):
    """Google Gemini (tiene plan gratuito con límites por minuto y por día)."""

    name = "gemini"

    def __init__(self, model: str, api_key: str):
        try:
            from google import genai
            from google.genai import errors, types
        except ImportError as e:
            raise AppError("Falta instalar el paquete de Gemini: pip install -r requirements.txt", str(e))
        self.types, self.errors = types, errors
        self.model = model
        self.switched = ""
        # pocos reintentos: si un modelo está saturado, es mejor pasar al siguiente de la lista
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(
            timeout=180_000, retry_options=types.HttpRetryOptions(attempts=1)))

    def _call(self, system: str, user: str, max_tokens: int, schema: dict | None = None) -> str:
        """Prueba el modelo elegido y, si está saturado, sin cuota o no existe, los demás de la lista."""
        from .config import PROVIDERS
        order = [self.model] + [m["id"] for m in PROVIDERS["gemini"]["models"] if m["id"] != self.model]
        first_err = None
        for model in order:
            try:
                text = self._call_model(model, system, user, max_tokens, schema)
            except AppError as e:
                if e.kind not in ("limite", "modelo"):
                    raise
                first_err = first_err or e
                continue
            if model != self.model:
                self.switched = f"{self.model} no respondió ({first_err.message[:60]}…); se usó {model}"
                self.model = model
            return text
        raise first_err

    def _call_model(self, model: str, system: str, user: str, max_tokens: int, schema: dict | None) -> str:
        t = self.types
        cfg = dict(system_instruction=system, max_output_tokens=max_tokens, temperature=0.4)
        if schema:
            cfg.update(response_mime_type="application/json", response_json_schema=schema)
        try:
            resp = self.client.models.generate_content(
                model=model, contents=user, config=t.GenerateContentConfig(**cfg))
        except self.errors.ClientError as e:
            code, msg = getattr(e, "code", 0), str(e)
            if code == 429:
                raise AppError("Se agotó la cuota gratis de Gemini por ahora (límite por minuto o por día). "
                               "Espera un poco o vuelve mañana; la cuota diaria se reinicia a medianoche de California.",
                               msg, kind="limite")
            if code in (401, 403) or "API_KEY_INVALID" in msg or "API key not valid" in msg:
                raise AppError("La clave de Gemini no es válida. Revísala en 'Ajustes de IA'.", msg)
            if code == 404:
                raise AppError(f"El modelo '{model}' no existe o no está disponible en tu cuenta de Gemini. Prueba otro modelo.", msg, kind="modelo")
            if "location" in msg.lower() and "not supported" in msg.lower():
                raise AppError("Gemini no está disponible en tu país con el plan gratuito.", msg)
            raise AppError("Gemini rechazó la petición.", msg)
        except self.errors.ServerError as e:
            raise AppError("Gemini está saturado o tuvo un error temporal. Inténtalo en unos minutos.", str(e), kind="limite")
        except self.errors.APIError as e:
            raise AppError("Gemini devolvió un error.", str(e))
        except Exception as e:  # red caída, DNS, etc.
            if "getaddrinfo" in str(e) or "connect" in str(e).lower() or "timed out" in str(e).lower():
                raise AppError("No se pudo conectar con Gemini. Revisa tu internet.", str(e))
            raise
        cand = (resp.candidates or [None])[0]
        reason = str(getattr(cand, "finish_reason", "") or "")
        text = resp.text or ""
        if not text and ("SAFETY" in reason or "PROHIBITED" in reason or "BLOCK" in reason):
            raise AppError("Gemini no quiso analizar este fragmento (filtro de seguridad).")
        if not text and "MAX_TOKENS" in reason:
            raise AppError("La respuesta de Gemini se cortó por larga. Prueba con un tramo más corto.")
        return text

    def json(self, system, user, schema, max_tokens=16000):
        text = self._call(system, user, max_tokens, schema)
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise AppError("Gemini devolvió un formato inesperado.", text[:500] + " " + str(e))

    def text(self, system, user, max_tokens=4000):
        return self._call(system, user, max_tokens).strip()


class LocalProvider(AIProvider):
    """Sin IA: el selector usa una heurística propia (ver selector.heuristic_candidates)."""

    name = "local"
    model = "heuristica"

    def text(self, system, user, max_tokens=4000):
        raise AppError("El resumen necesita un proveedor de IA. Configura tu clave en 'Ajustes de IA'.")


def get_provider() -> AIProvider:
    st = load_settings()
    prov = st.get("provider", "claude")
    if prov not in PROVIDERS:
        prov = "claude"
    if prov == "local":
        return LocalProvider()
    key = get_api_key(prov)
    if not key:
        return LocalProvider()
    model_ids = [m["id"] for m in PROVIDERS[prov]["models"]]
    model = st.get("model") if st.get("model") in model_ids else model_ids[0]
    if prov == "gemini":
        return GeminiProvider(model, key)
    return ClaudeProvider(model, key)


def active_label() -> str:
    return {"claude": "Claude", "gemini": "Gemini"}.get(get_provider().name, "Sin IA")
