"""Standard-library HTTP client for Meta Model API chat completions (text + vision)."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Callable

from reactor_studio.config import DEFAULT_META_MODEL, META_API_URL

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


ALLOWED_REASONING_EFFORTS = frozenset({"minimal", "low", "medium", "high", "xhigh", "max"})


class MetaAPIError(Exception):
    """An API, response, or network error safe to display in the UI."""


class MetaClient:
    """Single-shot Meta Chat Completions client supporting text and image_url vision arrays."""

    def __init__(
        self,
        api_key: str,
        model: str | None = None,
        urlopen_func: Callable[..., Any] | None = None,
        timeout: int = 90,
    ) -> None:
        clean_key = str(api_key or "").strip()
        if not clean_key:
            raise ValueError("Configura MODEL_API_KEY antes de crear el cliente de Meta.")
        self._api_key = clean_key
        self.model = model or os.environ.get("META_MODEL") or DEFAULT_META_MODEL
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", self.model):
            raise ValueError("El identificador de modelo de Meta no es válido.")
        self.urlopen_func = urlopen_func or urllib.request.urlopen
        self.timeout = timeout

    @staticmethod
    def _is_valid_content(content: Any) -> bool:
        if isinstance(content, str):
            return True
        if isinstance(content, list) and content:
            for part in content:
                if not isinstance(part, dict):
                    return False
                kind = part.get("type")
                if kind == "text" and isinstance(part.get("text"), str):
                    continue
                if (
                    kind == "image_url"
                    and isinstance(part.get("image_url"), dict)
                    and isinstance(part["image_url"].get("url"), str)
                    and part["image_url"]["url"].startswith(("data:image/", "https://"))
                ):
                    continue
                return False
            return True
        return False

    def complete(
        self,
        messages: list[dict[str, Any]],
        max_completion_tokens: int = 1200,
        reasoning_effort: str | None = None,
    ) -> str:
        if not isinstance(messages, list) or not messages:
            raise ValueError("La solicitud debe incluir al menos un mensaje.")
        if not isinstance(max_completion_tokens, int) or not 1 <= max_completion_tokens <= 32768:
            raise ValueError("El límite de tokens de respuesta no es válido.")
        if reasoning_effort is not None and reasoning_effort not in ALLOWED_REASONING_EFFORTS:
            raise ValueError("El nivel de reasoning_effort no es válido.")
        for message in messages:
            if (
                not isinstance(message, dict)
                or message.get("role") not in {"developer", "system", "user", "assistant"}
                or not self._is_valid_content(message.get("content"))
            ):
                raise ValueError("La conversación contiene un mensaje no válido.")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_completion_tokens": max_completion_tokens,
        }
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            META_API_URL,
            data=body,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )

        try:
            with self.urlopen_func(request, timeout=self.timeout) as response:
                response_body = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            raise MetaAPIError(
                f"Meta respondió HTTP {error.code}. Revisa la clave, el saldo, compatibilidad de visión del modelo y los límites."
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise MetaAPIError(
                "No se pudo conectar con Meta. No se realizó un reintento automático; verifica la conexión."
            ) from None

        if len(response_body) > MAX_RESPONSE_BYTES:
            raise MetaAPIError("La respuesta de Meta excede el tamaño permitido.")
        try:
            data = json.loads(response_body.decode("utf-8"))
            choice = data["choices"][0]
            message = choice["message"]
            raw_content = message.get("content")
            finish_reason = choice.get("finish_reason")
            refusal = message.get("refusal")
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError, AttributeError):
            raise MetaAPIError("Meta devolvió una respuesta vacía o con formato no válido.") from None

        content = self._extract_text(raw_content)
        if not content:
            if isinstance(refusal, str) and refusal.strip():
                raise MetaAPIError(f"Meta rechazó la solicitud: {refusal.strip()}")
            if finish_reason == "length":
                raise MetaAPIError(
                    "Meta agotó el límite de tokens en su razonamiento interno antes de responder. "
                    "Intenta con menos imágenes adjuntas o una indicación más breve."
                )
            raise MetaAPIError("Meta devolvió una respuesta vacía o con formato no válido.")
        return content

    @staticmethod
    def _extract_text(raw_content: Any) -> str:
        if isinstance(raw_content, str):
            return raw_content.strip()
        if isinstance(raw_content, list):
            parts = [
                part.get("text", "").strip()
                for part in raw_content
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
            ]
            return "\n".join(p for p in parts if p).strip()
        return ""
