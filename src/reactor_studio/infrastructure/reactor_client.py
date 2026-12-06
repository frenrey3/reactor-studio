"""Reactor session infrastructure: token minting, pricing, cost metering, clip recording.

El minteo de tokens y la lectura de tarifas usan solo la librería estándar, de modo
que la capa de presentación pueda dar tokens al navegador sin importar reactor_sdk.
La grabación de clips sí usa reactor_sdk, pilotado desde un event loop dedicado.

Ninguna función de este módulo escribe la clave de API ni un JWT en logs o errores.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from reactor_studio.config import (
    COST_REFRESH_SECONDS,
    MAX_SESSION_DURATION_SECONDS,
    REACTOR_API_URL,
    REACTOR_PRICING_URL,
    REACTOR_TOKENS_URL,
    TOKEN_MAX_SESSIONS,
    TOKEN_TTL_SECONDS,
)

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_TOKEN_SECONDS = 21_600
MAX_SESSION_CAP_SECONDS = 86_400
MAX_TOKEN_SESSIONS = 500
CLIP_READY_TIMEOUT_SECONDS = 300.0
CLIP_CAPTURE_TIMEOUT_SECONDS = 360.0


class ReactorClientError(Exception):
    """Base error whose message is safe to surface in the UI."""


class ReactorAuthError(ReactorClientError):
    """Reactor rechazó la clave o el token al mintear."""


class ReactorSessionError(ReactorClientError):
    """Fallo de sesión: conexión, estado inválido, transporte o grabación."""


class BudgetExceededError(ReactorClientError):
    """El techo de coste configurado se alcanzó antes de terminar."""


# ── Tarifas ────────────────────────────────────────────────────────────────


def fetch_pricing(
    *,
    urlopen_func: Callable[..., Any] | None = None,
    timeout: int = 30,
    url: str = REACTOR_PRICING_URL,
) -> dict[str, Any]:
    """Read the public pricing endpoint and return {model: {credits_per_sec, usd_per_sec}}."""
    opener = urlopen_func or urllib.request.urlopen
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "reactor-studio/1.0"},
    )
    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ReactorClientError("No se pudo leer la lista de tarifas de Reactor.") from error

    if len(raw) > MAX_RESPONSE_BYTES:
        raise ReactorClientError("La respuesta de tarifas excede el tamaño permitido.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReactorClientError("Reactor devolvió tarifas con formato no válido.") from error

    rates: dict[str, Any] = {}
    for entry in payload.get("models", []) if isinstance(payload, dict) else []:
        name = entry.get("name")
        rate = entry.get("rate") or {}
        if not isinstance(name, str) or not isinstance(rate, dict):
            continue
        try:
            rates[name] = {
                "credits_per_sec": int(rate.get("amount_per_sec", 0)),
                "usd_per_sec": float(rate.get("amount_per_sec_usd", 0.0)),
            }
        except (TypeError, ValueError):
            continue

    settings = payload.get("settings", {}) if isinstance(payload, dict) else {}
    return {
        "models": rates,
        "credits_per_dollar": int(settings.get("credits_per_dollar") or 10_000),
        "fetched_at": time.time(),
    }


class PricingCache:
    """Thread-safe TTL cache over the public pricing endpoint, with offline fallback."""

    def __init__(
        self,
        *,
        fallback: dict[str, dict[str, float]] | None = None,
        ttl_seconds: int = COST_REFRESH_SECONDS,
        fetcher: Callable[..., dict[str, Any]] = fetch_pricing,
    ) -> None:
        self._lock = threading.RLock()
        self._ttl = max(60, int(ttl_seconds))
        self._fetcher = fetcher
        self._data: dict[str, Any] = {"models": dict(fallback or {}), "credits_per_dollar": 10_000, "fetched_at": 0.0}
        self._last_error: str | None = None

    def rates(self) -> dict[str, dict[str, float]]:
        with self._lock:
            if time.time() - float(self._data.get("fetched_at") or 0.0) > self._ttl:
                self._refresh_locked()
            return dict(self._data.get("models", {}))

    def usd_per_sec(self, model: str) -> float | None:
        rate = self.rates().get(model)
        if not isinstance(rate, dict):
            return None
        try:
            return float(rate.get("usd_per_sec"))
        except (TypeError, ValueError):
            return None

    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error

    def _refresh_locked(self) -> None:
        try:
            fresh = self._fetcher()
        except ReactorClientError as error:
            # Sin red seguimos operando con las tarifas locales: mejor estimar que bloquear.
            self._last_error = str(error)
            return
        models = dict(self._data.get("models", {}))
        models.update(fresh.get("models", {}))
        self._data = {
            "models": models,
            "credits_per_dollar": fresh.get("credits_per_dollar", 10_000),
            "fetched_at": float(fresh.get("fetched_at") or time.time()),
        }
        self._last_error = None


# ── Tokens de sesión ───────────────────────────────────────────────────────


def mint_token(
    api_key: str,
    models: list[str],
    *,
    sessions: list[str] | None = None,
    max_sessions: int | None = TOKEN_MAX_SESSIONS,
    max_session_duration_seconds: int | None = MAX_SESSION_DURATION_SECONDS,
    expires_after: int | None = TOKEN_TTL_SECONDS,
    tokens_url: str = REACTOR_TOKENS_URL,
    urlopen_func: Callable[..., Any] | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Mint a session-scoped JWT via POST /tokens using only the standard library.

    El token se acota siempre por modelo y, opcionalmente, a sesiones existentes
    (`resources.sessions.bind`) para que un cliente secundario pueda adjuntarse
    sin poder crear sesiones nuevas.
    """
    clean_key = str(api_key or "").strip()
    if not clean_key:
        raise ReactorAuthError("Falta la clave de API de Reactor.")

    clean_models = [str(item).strip() for item in (models or []) if str(item).strip()]
    if not clean_models:
        raise ReactorAuthError("Debe indicarse al menos un modelo para el token.")
    for model in clean_models:
        if "/" not in model or len(model) > 200:
            raise ReactorAuthError("Identificador de modelo no válido.")

    clean_sessions = [str(item).strip() for item in (sessions or []) if str(item).strip()]

    if max_sessions is not None and not 1 <= int(max_sessions) <= MAX_TOKEN_SESSIONS:
        raise ReactorAuthError(f"max_sessions debe estar entre 1 y {MAX_TOKEN_SESSIONS}.")
    if max_session_duration_seconds is not None and not 1 <= int(max_session_duration_seconds) <= MAX_SESSION_CAP_SECONDS:
        raise ReactorAuthError(
            f"max_session_duration_seconds debe estar entre 1 y {MAX_SESSION_CAP_SECONDS}."
        )
    if expires_after is not None and not 1 <= int(expires_after) <= MAX_TOKEN_SECONDS:
        raise ReactorAuthError(f"expires_after debe estar entre 1 y {MAX_TOKEN_SECONDS} segundos.")

    resources: dict[str, Any] = {"models": {"match": clean_models}}
    if clean_sessions:
        resources["sessions"] = {"bind": clean_sessions}

    constraints: dict[str, Any] = {}
    if max_sessions is not None:
        constraints["max_sessions"] = int(max_sessions)
    if max_session_duration_seconds is not None:
        constraints["max_session_duration_seconds"] = int(max_session_duration_seconds)

    details: dict[str, Any] = {"type": "session", "resources": resources}
    if constraints:
        details["constraints"] = constraints

    body: dict[str, Any] = {"authorization_details": [details]}
    if expires_after is not None:
        body["expires_after"] = int(expires_after)

    opener = urlopen_func or urllib.request.urlopen
    request = urllib.request.Request(
        tokens_url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Reactor-API-Key": clean_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        # El cuerpo del error puede contener ecos de la petición: se descarta.
        raise ReactorAuthError(
            f"Reactor rechazó el minteo del token (HTTP {error.code}). "
            "Revisa la clave, el saldo y el acceso al modelo."
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ReactorAuthError("No se pudo contactar con Reactor para mintear el token.") from None

    if len(raw) > MAX_RESPONSE_BYTES:
        raise ReactorAuthError("La respuesta de tokens excede el tamaño permitido.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReactorAuthError("Reactor devolvió una respuesta de token no válida.") from error

    if not isinstance(payload, dict) or not isinstance(payload.get("jwt"), str) or not payload["jwt"]:
        raise ReactorAuthError("Reactor no devolvió un JWT utilizable.")
    return payload


def mint_bound_token(
    api_key: str,
    model: str,
    session_id: str,
    *,
    max_session_duration_seconds: int | None = MAX_SESSION_DURATION_SECONDS,
    expires_after: int | None = TOKEN_TTL_SECONDS,
    **kwargs: Any,
) -> dict[str, Any]:
    """Mint a token bound to an existing session so a recorder can attach to it."""
    clean_session = str(session_id or "").strip()
    if not clean_session:
        raise ReactorSessionError("Falta el identificador de la sesión a la que adjuntarse.")
    return mint_token(
        api_key,
        [model],
        sessions=[clean_session],
        max_session_duration_seconds=max_session_duration_seconds,
        expires_after=expires_after,
        **kwargs,
    )


def terminate_session(
    api_key: str,
    model: str,
    session_id: str,
    *,
    api_url: str = REACTOR_API_URL,
    urlopen_func: Callable[..., Any] | None = None,
    timeout: int = 30,
) -> None:
    """Hard-stop a session with DELETE /sessions/{id} using a token bound to it.

    Reactor solo detiene la facturación cuando el creador de la sesión la termina, y
    un corte de red NO la detiene. Este es el interruptor de emergencia del estudio:
    permite cortar una sesión creada por el navegador cuando se supera el techo de
    coste, cuando pasa el tiempo de inactividad o cuando la pestaña desaparece.
    """
    token = mint_bound_token(
        api_key, model, session_id, expires_after=300, urlopen_func=urlopen_func, timeout=timeout
    )
    opener = urlopen_func or urllib.request.urlopen
    request = urllib.request.Request(
        f"{api_url.rstrip('/')}/sessions/{quote(str(session_id), safe='')}",
        headers={"Authorization": f"Bearer {token['jwt']}", "Accept": "application/json"},
        method="DELETE",
    )
    try:
        with opener(request, timeout=timeout) as response:
            response.read(MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as error:
        # 404 significa que la sesión ya no existe: para nuestros efectos, terminada.
        if error.code == 404:
            return
        raise ReactorSessionError(
            f"Reactor no permitió terminar la sesión (HTTP {error.code})."
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ReactorSessionError("No se pudo contactar con Reactor para terminar la sesión.") from None


# ── Sesiones vivas de la cuenta ───────────────────────────────────────────


def _read_json(
    opener: Callable[..., Any],
    request: Any,
    timeout: int,
    network_message: str,
) -> Any:
    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise ReactorClientError(f"Reactor respondió HTTP {error.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ReactorClientError(network_message) from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ReactorClientError("La respuesta de Reactor excede el tamaño permitido.")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReactorClientError("Reactor devolvió una respuesta no válida.") from error


def fetch_account_id(
    api_key: str,
    *,
    api_url: str = REACTOR_API_URL,
    urlopen_func: Callable[..., Any] | None = None,
    timeout: int = 30,
) -> str:
    """Read the account id behind an API key via GET /me."""
    clean_key = str(api_key or "").strip()
    if not clean_key:
        raise ReactorAuthError("Falta la clave de API de Reactor.")
    opener = urlopen_func or urllib.request.urlopen
    request = urllib.request.Request(
        f"{api_url.rstrip('/')}/me",
        headers={"Authorization": f"Bearer {clean_key}", "Accept": "application/json"},
    )
    payload = _read_json(opener, request, timeout, "No se pudo consultar tu cuenta de Reactor.")
    if not isinstance(payload, dict):
        raise ReactorClientError("Reactor devolvió un /me no válido.")
    for key in ("account_id", "accountId"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    account = payload.get("account")
    if isinstance(account, dict) and isinstance(account.get("id"), str) and account["id"]:
        return str(account["id"])
    if isinstance(payload.get("id"), str) and payload["id"]:
        return str(payload["id"])
    raise ReactorClientError("Reactor no devolvió el identificador de cuenta en /me.")


def list_active_sessions(
    api_key: str,
    *,
    api_url: str = REACTOR_API_URL,
    urlopen_func: Callable[..., Any] | None = None,
    timeout: int = 30,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List the account's not-yet-closed sessions (Usage API, status=active).

    Son las sesiones que ocupan hueco en el límite de concurrentes: una olvidada
    en el sandbox o un monitor que se cerró mal dejan RATE_LIMITED todo intento
    nuevo hasta que alguien las termina.
    """
    clean_key = str(api_key or "").strip()
    if not clean_key:
        raise ReactorAuthError("Falta la clave de API de Reactor.")
    account_id = fetch_account_id(
        clean_key, api_url=api_url, urlopen_func=urlopen_func, timeout=timeout
    )
    opener = urlopen_func or urllib.request.urlopen
    url = (
        f"{api_url.rstrip('/')}/accounts/{quote(account_id, safe='')}/sessions"
        f"?status=active&limit={max(1, min(200, int(limit)))}"
    )
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {clean_key}", "Accept": "application/json"}
    )
    payload = _read_json(opener, request, timeout, "No se pudieron listar las sesiones de Reactor.")
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        raw_items = next(
            (
                value
                for value in (payload.get(key) for key in ("sessions", "items", "data"))
                if isinstance(value, list)
            ),
            [],
        )
    else:
        raw_items = []

    sessions: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        session_id = item.get("session_id") or item.get("id")
        if not isinstance(session_id, str) or not session_id:
            continue
        model = item.get("model")
        model_name = model.get("name") if isinstance(model, dict) else model
        sessions.append(
            {
                "session_id": session_id,
                "model": str(model_name or ""),
                "state": str(item.get("state") or ""),
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or ""),
            }
        )
    return sessions


# ── Medidor de coste ───────────────────────────────────────────────────────


class CostMeter:
    """Tracks wall-clock seconds in READY and enforces a USD ceiling.

    Reactor factura por segundo de pared desde READY, incluidos los ociosos, y un
    corte de red no detiene el contador. Este medidor existe para que el estudio
    corte la sesión antes de superar el techo configurado.
    """

    def __init__(self, usd_per_sec: float | None, ceiling_usd: float | None = None) -> None:
        self._lock = threading.RLock()
        self._rate = float(usd_per_sec) if usd_per_sec is not None else None
        self._ceiling = float(ceiling_usd) if ceiling_usd is not None else None
        self._started_at: float | None = None
        self._accumulated = 0.0

    @property
    def rate(self) -> float | None:
        with self._lock:
            return self._rate

    def set_rate(self, usd_per_sec: float | None) -> None:
        with self._lock:
            if self._started_at is not None:
                self._accumulated += self._elapsed_locked()
                self._started_at = time.monotonic()
            self._rate = float(usd_per_sec) if usd_per_sec is not None else None

    def start(self) -> None:
        with self._lock:
            if self._started_at is None:
                self._started_at = time.monotonic()

    def stop(self) -> float:
        with self._lock:
            self._accumulated += self._elapsed_locked()
            self._started_at = None
            return self._accumulated

    def _elapsed_locked(self) -> float:
        """Elapsed seconds since start. Pure: reading the meter must never lose time."""
        if self._started_at is None:
            return 0.0
        return max(0.0, time.monotonic() - self._started_at)

    @property
    def ready_seconds(self) -> float:
        with self._lock:
            return self._accumulated + self._elapsed_locked()

    @property
    def spent_usd(self) -> float | None:
        with self._lock:
            if self._rate is None:
                return None
            return round((self._accumulated + self._elapsed_locked()) * self._rate, 6)

    @property
    def remaining_usd(self) -> float | None:
        spent = self.spent_usd
        if spent is None or self._ceiling is None:
            return None
        return round(max(0.0, self._ceiling - spent), 6)

    def check(self) -> None:
        """Raise BudgetExceededError once the ceiling is reached."""
        with self._lock:
            spent = self.spent_usd
            if spent is None or self._ceiling is None:
                return
            if spent >= self._ceiling:
                raise BudgetExceededError(
                    f"Techo de coste alcanzado (${spent:.2f} de ${self._ceiling:.2f}). "
                    "Sesión interrumpida para proteger tu saldo."
                )


# ── Puente sync ↔ async ────────────────────────────────────────────────────


class AsyncLoop:
    """Dedicated background event loop bridging the sync HTTP server to reactor_sdk."""

    def __init__(self, name: str = "reactor-loop") -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._serve, name=name, daemon=True)
        self._started = False

    def _serve(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def start(self) -> None:
        if not self._started:
            self._thread.start()
            self._started = True

    def run(self, coro: Any, timeout: float | None = None) -> Any:
        """Run a coroutine on the loop from any thread and block for its result."""
        self.start()
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout)

    def stop(self, timeout: float = 5.0) -> None:
        if not self._started:
            return
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout)
        self._started = False
        self._loop.close()


# ── Grabador adjunto a una sesión ──────────────────────────────────────────


def _translate_download_error(error: Exception) -> ReactorSessionError:
    """Map an SDK/OS download failure onto a message safe to show in the UI."""
    if isinstance(error, TimeoutError):
        return ReactorSessionError(
            "Reactor tardó demasiado en preparar el clip. Genera video con «Rodar secuencia» y vuelve a capturarlo."
        )

    from reactor_sdk import InvalidStateError, RecorderDisabledError

    if isinstance(error, RecorderDisabledError):
        return ReactorSessionError(f"Este modelo o sesión no permite grabar clips: {error}")
    if isinstance(error, InvalidStateError):
        return ReactorSessionError(f"El grabador no está en estado READY para grabar: {error}")
    if isinstance(error, OSError):
        return ReactorSessionError(f"No se pudo escribir el clip en disco: {error}")
    return ReactorSessionError(f"Falló la descarga del clip: {getattr(error, 'code', error)}")


class SessionRecorder:
    """Second connection on a browser-owned session, used to materialize MP4s.

    Validado con tools/reactor_dual_probe.py: ambos clientes comparten session_id,
    reciben sus propios frames y la sesión factura una sola vez.
    """

    def __init__(self, loop: AsyncLoop, *, model: str, session_id: str, jwt: str) -> None:
        self._loop = loop
        self._model = model
        self._session_id = session_id
        self._jwt = jwt
        self._client: Any = None
        self._attached = False
        self._frames = 0
        self._messages: dict[str, int] = {}
        self._last_error: str | None = None

    @property
    def model(self) -> str:
        return self._model

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def attached(self) -> bool:
        return self._attached

    @property
    def frames(self) -> int:
        return self._frames

    @property
    def messages(self) -> dict[str, int]:
        return dict(self._messages)

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def attach(self, timeout: float = 120.0) -> None:
        self._loop.run(self._attach(), timeout=timeout)

    def detach(self, timeout: float = 30.0) -> None:
        """Disconnect the recorder without ending the browser's session."""
        if self._client is None:
            return
        self._loop.run(self._detach(), timeout=timeout)

    def record_clip(self, seconds: float, path: Path, timeout: float = CLIP_CAPTURE_TIMEOUT_SECONDS) -> Path:
        return self._loop.run(self._record_clip(float(seconds), Path(path)), timeout=timeout)

    def record_full(self, path: Path, timeout: float = 600.0) -> Path:
        return self._loop.run(self._record_full(Path(path)), timeout=timeout)

    def stats(self, timeout: float = 15.0) -> dict[str, Any] | None:
        return self._loop.run(self._stats(), timeout=timeout)

    # ── internal coroutines ──

    async def _attach(self) -> None:
        from reactor_sdk import Reactor, ReactorError, ReactorStatus

        client = Reactor(model_name=self._model, jwt=self._jwt)
        ready = asyncio.Event()

        @client.on_status(ReactorStatus.READY)
        def _on_ready(_status: Any) -> None:
            ready.set()

        @client.on_message
        def _on_message(message: Any) -> None:
            kind = message.get("type") if isinstance(message, dict) else getattr(message, "type", None)
            name = str(kind or "desconocido")
            self._messages[name] = self._messages.get(name, 0) + 1

        @client.on_error
        def _on_error(error: Any) -> None:
            self._last_error = f"{getattr(error, 'code', None)}: {getattr(error, 'message', error)}"

        try:
            await client.connect(session_id=self._session_id)
            await asyncio.wait_for(ready.wait(), timeout=90)
        except ReactorError as error:
            await self._safe_disconnect(client)
            raise ReactorSessionError(
                f"No se pudo adjuntar el grabador a la sesión: {getattr(error, 'code', error)}"
            ) from None
        except TimeoutError:
            await self._safe_disconnect(client)
            raise ReactorSessionError("El grabador no llegó a READY en 90 s.") from None

        self._client = client
        self._attached = True
        try:
            track = client.tracks.with_direction("recvonly").with_kind("video").one()

            @track.on_raw_frame
            def _count(*_args: Any, **_kwargs: Any) -> None:
                self._frames += 1

        except Exception:  # noqa: BLE001 - contar frames es diagnóstico, no crítico
            pass

    async def _detach(self) -> None:
        client, self._client = self._client, None
        self._attached = False
        if client is not None:
            await self._safe_disconnect(client)

    @staticmethod
    async def _safe_disconnect(client: Any) -> None:
        from reactor_sdk import ReactorError

        try:
            await client.disconnect()
        except ReactorError:
            pass

    async def _record_clip(self, seconds: float, path: Path) -> Path:
        if seconds <= 0:
            raise ReactorSessionError("La duración del clip debe ser positiva.")
        client = self._require_client()
        await self._download(
            lambda target: client.download_clip(
                seconds, target, ready_timeout=CLIP_READY_TIMEOUT_SECONDS
            ),
            path,
        )
        return path

    async def _record_full(self, path: Path) -> Path:
        client = self._require_client()
        await self._download(
            lambda target: client.download_recording(target, ready_timeout=CLIP_READY_TIMEOUT_SECONDS), path
        )
        return path

    def _require_client(self) -> Any:
        if not self._attached or self._client is None:
            raise ReactorSessionError("El grabador no está adjunto a ninguna sesión.")
        return self._client

    @staticmethod
    async def _download(factory: Callable[[Path], Any], path: Path) -> None:
        """Download to a sibling .part file and rename, so a failed take never looks complete."""
        from reactor_sdk import ReactorError

        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".part")
        try:
            await factory(temporary)
        except (ReactorError, OSError, TimeoutError) as error:
            temporary.unlink(missing_ok=True)
            raise _translate_download_error(error) from None

        if not temporary.exists():
            raise ReactorSessionError("La descarga terminó sin producir archivo.")
        temporary.replace(path)

    async def _stats(self) -> dict[str, Any] | None:
        from reactor_sdk import InvalidStateError, ReactorError

        if self._client is None:
            return None
        try:
            stats = await self._client.get_stats()
        except (InvalidStateError, ReactorError):
            return None
        return {
            "rtt_ms": stats.rtt_ms,
            "jitter_s": stats.jitter_s,
            "packet_loss_ratio": stats.packet_loss_ratio,
            "frames_per_second": stats.frames_per_second,
            "incoming_bitrate_bps": stats.incoming_bitrate_bps,
            "candidate_type": stats.candidate_type,
            "relay_protocol": stats.relay_protocol,
            "bytes_received": stats.bytes_received,
        }
