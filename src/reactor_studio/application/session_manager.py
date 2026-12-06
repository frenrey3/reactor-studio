"""Reactor session orchestration: browser-driven live session plus an attached recorder.

División de responsabilidades del diseño híbrido:

* El **navegador** crea la sesión, envía los comandos del modelo y muestra el vídeo
  en vivo por WebRTC. Es el creador de la sesión y quien la termina normalmente.
* El **backend** se adjunta a esa misma sesión como segunda conexión para medir el
  coste en tiempo real, materializar los MP4 en ``outputs/`` y, si hace falta,
  terminar la sesión por su cuenta.

Ese segundo enlace está validado por ``tools/reactor_dual_probe.py``: ambos clientes
comparten ``session_id``, reciben sus propios frames y la sesión factura una sola vez.

La razón de existir del perro guardián es el modelo de facturación de Reactor: se
cobra por segundo de pared desde ``READY``, incluidos los ociosos, y un corte de red
NO detiene el contador. Si la pestaña del navegador se cierra o se congela, alguien
tiene que cortar la sesión, y ese alguien es este módulo.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from reactor_studio.application.events import EventBus
from reactor_studio.config import (
    IDLE_DISCONNECT_SECONDS,
    MAX_SESSION_DURATION_SECONDS,
    SESSION_BUDGET_CEILING_USD,
    TOKEN_MAX_SESSIONS,
    TOKEN_TTL_SECONDS,
)
from reactor_studio.infrastructure.reactor_client import (
    AsyncLoop,
    BudgetExceededError,
    CostMeter,
    PricingCache,
    ReactorClientError,
    SessionRecorder,
    mint_bound_token,
    mint_token,
    terminate_session,
)


class SessionManagerError(Exception):
    """Session lifecycle error with an HTTP-friendly status code."""

    def __init__(self, message: str, status_code: int = 409, code: str = "session_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class SessionManager:
    """Owns at most one attached Reactor session and its cost guardrails."""

    def __init__(
        self,
        *,
        events: EventBus,
        pricing: PricingCache,
        key_provider: Callable[[], str | None],
        outputs_dir: Path,
        idle_seconds: int = IDLE_DISCONNECT_SECONDS,
        budget_ceiling_usd: float = SESSION_BUDGET_CEILING_USD,
        max_session_duration_seconds: int = MAX_SESSION_DURATION_SECONDS,
        token_ttl_seconds: int = TOKEN_TTL_SECONDS,
        token_minter: Callable[..., dict[str, Any]] = mint_token,
        bound_minter: Callable[..., dict[str, Any]] = mint_bound_token,
        terminator: Callable[..., None] = terminate_session,
        recorder_factory: Callable[..., Any] | None = None,
        loop: AsyncLoop | None = None,
        clock: Callable[[], float] = time.monotonic,
        watchdog_interval: float = 2.0,
        autostart_watchdog: bool = True,
    ) -> None:
        self.events = events
        self.pricing = pricing
        self._key_provider = key_provider
        self.outputs_dir = Path(outputs_dir)
        self.idle_seconds = max(5, int(idle_seconds))
        self.budget_ceiling_usd = float(budget_ceiling_usd)
        self.max_session_duration_seconds = int(max_session_duration_seconds)
        self.token_ttl_seconds = int(token_ttl_seconds)

        self._token_minter = token_minter
        self._bound_minter = bound_minter
        self._terminator = terminator
        self._recorder_factory = recorder_factory or SessionRecorder
        self._loop = loop
        self._clock = clock
        self._watchdog_interval = max(0.5, float(watchdog_interval))

        self._lock = threading.RLock()
        self._recorder: Any = None
        self._meter: CostMeter | None = None
        self._session_id: str | None = None
        self._model: str | None = None
        self._last_activity: float = 0.0
        self._idle_warned = False
        self._budget_warned = False
        self._stop_event = threading.Event()
        self._watchdog: threading.Thread | None = None
        if autostart_watchdog:
            self.start_watchdog()

    # ── Estado ────────────────────────────────────────────────────────────

    @property
    def attached(self) -> bool:
        with self._lock:
            return self._recorder is not None

    @property
    def session_id(self) -> str | None:
        with self._lock:
            return self._session_id

    @property
    def model(self) -> str | None:
        with self._lock:
            return self._model

    def is_configured(self) -> bool:
        return bool((self._key_provider() or "").strip())

    def require_key(self) -> str:
        key = (self._key_provider() or "").strip()
        if not key:
            raise SessionManagerError(
                "Falta REACTOR_API_KEY. Configúrala en tu terminal y reinicia Reactor Studio.",
                status_code=503,
                code="missing_api_key",
            )
        return key

    def touch(self) -> None:
        """Mark the session as alive; the front-end calls this on a heartbeat."""
        with self._lock:
            self._last_activity = self._clock()
            self._idle_warned = False

    def snapshot(self, *, include_stats: bool = False) -> dict[str, Any]:
        with self._lock:
            meter = self._meter
            model = self._model
            session_id = self._session_id
            attached = self._recorder is not None
            idle_for = round(self._clock() - self._last_activity, 1) if self._last_activity else 0.0

        cost: dict[str, Any] = {
            "rate_usd_per_sec": meter.rate if meter else None,
            "ready_seconds": round(meter.ready_seconds, 2) if meter else 0.0,
            "spent_usd": meter.spent_usd if meter else None,
            "remaining_usd": meter.remaining_usd if meter else None,
            "ceiling_usd": self.budget_ceiling_usd,
        }
        payload: dict[str, Any] = {
            "attached": attached,
            "session_id": session_id,
            "model": model,
            "reactor_configured": self.is_configured(),
            "idle_for_seconds": idle_for,
            "idle_limit_seconds": self.idle_seconds,
            "session_cap_seconds": self.max_session_duration_seconds,
            "cost": cost,
        }
        if include_stats and attached:
            payload["connection"] = self.stats()
            payload["recorder"] = self._recorder_summary()
        return payload

    def _recorder_summary(self) -> dict[str, Any]:
        with self._lock:
            recorder = self._recorder
        if recorder is None:
            return {}
        return {
            "frames": getattr(recorder, "frames", 0),
            "messages": getattr(recorder, "messages", {}),
            "last_error": getattr(recorder, "last_error", None),
        }

    # ── Tokens ────────────────────────────────────────────────────────────

    def browser_token(self, model: str, session_id: str | None = None) -> dict[str, Any]:
        """Mint the short-lived JWT the browser connects with.

        Sin ``session_id`` el token puede crear una sesión de ese modelo y nada más.
        Con ``session_id`` se vincula a una sesión ya existente: un token
        session-scoped solo alcanza las sesiones que él mismo creó o a las que está
        vinculado, así que el navegador necesita uno vinculado para leer, subir o
        borrar una sesión que otro token abrió. Reactor además solo vincula sesiones
        propiedad de la clave, y esta ruta es local y está protegida por origen.
        """
        key = self.require_key()
        if not model or "/" not in model:
            raise SessionManagerError("Modelo de Reactor no válido.", status_code=422, code="invalid_model")
        clean_session = str(session_id or "").strip()
        try:
            if clean_session:
                token = self._bound_minter(key, model, clean_session, expires_after=self.token_ttl_seconds)
            else:
                token = self._token_minter(
                    key,
                    [model],
                    max_sessions=TOKEN_MAX_SESSIONS,
                    max_session_duration_seconds=self.max_session_duration_seconds,
                    expires_after=self.token_ttl_seconds,
                )
        except ReactorClientError as error:
            raise SessionManagerError(str(error), status_code=502, code="token_error") from error

        scope = f"vinculado a {clean_session[:8]}" if clean_session else "1 sesión nueva"
        self.events.emit_telemetry(
            "OK", "TOKEN", f"Token de sesión emitido para {model} ({scope}, {self.token_ttl_seconds}s)."
        )
        payload = {"jwt": token["jwt"], "expires_at": token.get("expires_at"), "model": model}
        if clean_session:
            payload["session_id"] = clean_session
        return payload

    # ── Ciclo de vida ─────────────────────────────────────────────────────

    def attach(self, session_id: str, model: str) -> dict[str, Any]:
        """Join a browser-created session as the recording/cost-control connection."""
        clean_session = str(session_id or "").strip()
        if not clean_session:
            raise SessionManagerError("Falta el session_id creado por el navegador.", 422, "missing_session_id")

        key = self.require_key()
        with self._lock:
            if self._recorder is not None:
                if self._session_id == clean_session:
                    return self.snapshot()
                raise SessionManagerError(
                    "Ya hay una sesión adjunta. Desconéctala antes de adjuntar otra.",
                    status_code=409,
                    code="already_attached",
                )

        try:
            token = self._bound_minter(key, model, clean_session, expires_after=self.token_ttl_seconds)
        except ReactorClientError as error:
            raise SessionManagerError(str(error), status_code=502, code="token_error") from error

        if self._loop is None:
            self._loop = AsyncLoop()
        recorder = self._recorder_factory(
            self._loop, model=model, session_id=clean_session, jwt=token["jwt"]
        )

        try:
            recorder.attach()
        except ReactorClientError as error:
            raise SessionManagerError(str(error), status_code=502, code="attach_failed") from error
        except Exception as error:  # noqa: BLE001 - nunca dejar una sesión sin vigilar
            raise SessionManagerError(
                f"El grabador no pudo adjuntarse: {type(error).__name__}", status_code=502, code="attach_failed"
            ) from error

        rate = self.pricing.usd_per_sec(model)
        meter = CostMeter(rate, ceiling_usd=self.budget_ceiling_usd)
        meter.start()

        with self._lock:
            self._recorder = recorder
            self._meter = meter
            self._session_id = clean_session
            self._model = model
            self._last_activity = self._clock()
            self._idle_warned = False
            self._budget_warned = False

        if rate is None:
            self.events.emit_telemetry(
                "WARN", "COSTE", f"Tarifa desconocida para {model}: el techo de coste no podrá aplicarse."
            )
            self.events.emit_telemetry(
                "OK", "SESIÓN", f"Grabador adjunto a {clean_session[:8]} ({model}) · tarifa desconocida."
            )
        else:
            self.events.emit_telemetry(
                "OK",
                "SESIÓN",
                f"Grabador adjunto a {clean_session[:8]} ({model}) · ${rate:.4f}/s · "
                f"techo ${self.budget_ceiling_usd:.2f} · idle {self.idle_seconds}s.",
            )
        return self.snapshot()

    def detach(self, *, reason: str = "manual", terminate: bool = False) -> dict[str, Any]:
        """Stop recording. The browser session keeps running unless terminate is set."""
        with self._lock:
            recorder, self._recorder = self._recorder, None
            meter, self._meter = self._meter, None
            session_id, model = self._session_id, self._model
            self._session_id = None
            self._model = None

        ready_seconds = meter.stop() if meter is not None else 0.0
        spent = round(ready_seconds * (meter.rate or 0.0), 4) if meter and meter.rate else None

        if recorder is not None:
            try:
                recorder.detach()
            except Exception as error:  # noqa: BLE001
                self.events.emit_telemetry("WARN", "SESIÓN", f"El grabador no se desadjuntó limpiamente: {error}")

        self.events.emit_telemetry(
            "INFO",
            "SESIÓN",
            f"Grabador desadjunto ({reason}) · READY {ready_seconds:.1f}s"
            + (f" · ~${spent:.4f}" if spent is not None else ""),
        )

        if terminate and session_id and model:
            self._terminate(session_id, model, reason=f"terminate solicitado ({reason})")

        return {"detached": True, "reason": reason, "ready_seconds": round(ready_seconds, 2), "spent_usd": spent}

    def _terminate(self, session_id: str, model: str, *, reason: str) -> bool:
        """Hard-stop a session so billing cannot continue without a live browser."""
        try:
            key = self.require_key()
        except SessionManagerError as error:
            self.events.emit_telemetry("ERROR", "SESIÓN", f"No se pudo terminar la sesión: {error.message}")
            return False
        try:
            self._terminator(key, model, session_id)
        except ReactorClientError as error:
            self.events.emit_telemetry("ERROR", "SESIÓN", f"Reactor no terminó la sesión: {error}")
            return False
        self.events.emit_telemetry("WARN", "SESIÓN", f"Sesión {session_id[:8]} terminada por el backend: {reason}.")
        return True

    def terminate(self, *, reason: str = "manual") -> dict[str, Any]:
        with self._lock:
            session_id, model = self._session_id, self._model
        if not session_id or not model:
            raise SessionManagerError("No hay ninguna sesión adjunta que terminar.", 409, "not_attached")
        self.detach(reason=reason, terminate=True)
        return {"terminated": True, "session_id": session_id, "reason": reason}

    def shutdown(self) -> None:
        """Detach, stop the watchdog and close the event loop. Called on server exit."""
        self._stop_event.set()
        watchdog, self._watchdog = self._watchdog, None
        if watchdog is not None and watchdog.is_alive():
            watchdog.join(timeout=3.0)
        if self.attached:
            try:
                self.detach(reason="apagado")
            except Exception:  # noqa: BLE001 - el apagado no debe propagar fallos
                pass
        with self._lock:
            loop, self._loop = self._loop, None
        if loop is not None:
            try:
                loop.stop()
            except RuntimeError:
                pass

    # ── Captura ───────────────────────────────────────────────────────────

    def capture_clip(self, seconds: float, destination: Path) -> Path:
        recorder = self._require_recorder()
        if seconds <= 0:
            raise SessionManagerError("La duración a capturar debe ser positiva.", 422, "invalid_duration")
        self.touch()
        self.events.emit_telemetry("INFO", "CAPTURA", f"Capturando los últimos {seconds:g}s de la sesión…")
        path = recorder.record_clip(float(seconds), Path(destination))
        self.events.emit_telemetry("OK", "CAPTURA", f"Clip materializado: {Path(path).name}")
        return Path(path)

    def capture_full(self, destination: Path) -> Path:
        recorder = self._require_recorder()
        self.touch()
        self.events.emit_telemetry("INFO", "CAPTURA", "Capturando la sesión completa…")
        path = recorder.record_full(Path(destination))
        self.events.emit_telemetry("OK", "CAPTURA", f"Sesión completa materializada: {Path(path).name}")
        return Path(path)

    def _require_recorder(self) -> Any:
        with self._lock:
            recorder = self._recorder
        if recorder is None:
            raise SessionManagerError(
                "No hay ninguna sesión adjunta. Conecta el monitor en vivo primero.",
                status_code=409,
                code="not_attached",
            )
        return recorder

    def stats(self) -> dict[str, Any] | None:
        recorder = self._require_recorder()
        try:
            return recorder.stats()
        except Exception:  # noqa: BLE001 - las stats son diagnóstico, nunca bloquean
            return None

    # ── Perro guardián ────────────────────────────────────────────────────

    def start_watchdog(self) -> None:
        with self._lock:
            if self._watchdog is not None and self._watchdog.is_alive():
                return
            self._stop_event.clear()
            self._watchdog = threading.Thread(
                target=self._watchdog_loop, name="reactor-guardian", daemon=True
            )
            self._watchdog.start()

    def _watchdog_loop(self) -> None:
        while not self._stop_event.wait(self._watchdog_interval):
            try:
                self._patrol()
            except Exception as error:  # noqa: BLE001 - el guardián nunca debe morir
                self.events.emit_telemetry("ERROR", "GUARDIÁN", f"Fallo interno: {error}")

    def _patrol(self) -> None:
        with self._lock:
            meter = self._meter
            session_id = self._session_id
            model = self._model
            last_activity = self._last_activity
            now = self._clock()

        if meter is None or not session_id or not model:
            return

        try:
            meter.check()
        except BudgetExceededError as error:
            self.events.emit_telemetry("ERROR", "COSTE", str(error))
            self.detach(reason="techo de coste", terminate=True)
            return

        spent = meter.spent_usd
        if spent is not None and not self._budget_warned and spent >= self.budget_ceiling_usd * 0.8:
            self._budget_warned = True
            self.events.emit_telemetry(
                "WARN",
                "COSTE",
                f"Has consumido ${spent:.2f} del techo de ${self.budget_ceiling_usd:.2f} en esta sesión.",
            )

        idle_for = now - last_activity if last_activity else 0.0
        if idle_for >= self.idle_seconds:
            self.events.emit_telemetry(
                "WARN",
                "GUARDIÁN",
                f"Sesión inactiva {idle_for:.0f}s (límite {self.idle_seconds}s). Terminando para detener la facturación.",
            )
            self.detach(reason=f"inactividad de {idle_for:.0f}s", terminate=True)
            return

        if not self._idle_warned and idle_for >= self.idle_seconds * 0.5:
            self._idle_warned = True
            self.events.emit_telemetry(
                "WARN",
                "GUARDIÁN",
                f"Sin actividad del navegador hace {idle_for:.0f}s. "
                f"Se terminará la sesión a los {self.idle_seconds}s para no gastar créditos.",
            )

        self.events.publish("cost", self.snapshot())
