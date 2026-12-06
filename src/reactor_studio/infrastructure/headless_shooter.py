"""Rodaje por lotes sin navegador: una sesión streamed efímera por plan.

El monitor en vivo factura cada segundo que la sesión existe, incluido el tiempo
que el operador pasa pensando delante de él. Este módulo mueve el rodaje al
backend: crea la sesión, ejecuta el plan toma por toma, descarga cada MP4 y la
cierra en el mismo instante en que termina, así el coste queda en los segundos de
generación más unos segundos de descarga por toma, sin ni un segundo ocioso.

Los dos flujos de motor son el espejo de ``web/src/useShoot.ts``: longlive-v2
programa cortes por índice de chunk y captura en cada frontera; fast-h3-omni
encola clips encadenados con ``continue_from_clip_id`` y captura tras
``clip_finished``. Ninguna función de este módulo escribe la clave o el JWT en
logs o errores.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from reactor_studio.config import MAX_SESSION_DURATION_SECONDS, MODEL_BY_ID
from reactor_studio.infrastructure.reactor_client import (
    AsyncLoop,
    CostMeter,
    ReactorClientError,
)

READY_TIMEOUT_SECONDS = 120.0
CLIP_TIMEOUT_SECONDS = 240.0
CONNECT_ATTEMPTS = 4
# La ráfaga de sesiones de la cuenta se repone ~1 cada 6 s: reintentar antes
# desperdicia una cuota y alarga el castigo.
CONNECT_BACKOFF_SECONDS = 6.0

ProgressFn = Callable[[str], None]
DestinationFn = Callable[[dict[str, Any], float], Path]
ReferenceLoader = Callable[[str], tuple[str, str, bytes]]


class BatchShootError(ReactorClientError):
    """Fallo del rodaje por lotes con un mensaje seguro para mostrar en la UI."""


@dataclass(frozen=True)
class BatchTake:
    """Un MP4 materializado por el rodaje por lotes."""

    scene_id: str
    scene_title: str
    seconds: float
    path: Path
    clip_id: str | None = None


@dataclass
class BatchResult:
    session_id: str | None
    takes: list[BatchTake]
    ready_seconds: float
    spent_usd: float | None
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Boundary:
    scene_id: str
    scene_title: str
    end_chunk: int
    seconds: float


def _message_kind(message: Any) -> str:
    if isinstance(message, dict):
        return str(message.get("type") or "")
    return str(getattr(message, "type", "") or "")


def _message_data(message: Any) -> dict[str, Any]:
    data = message.get("data") if isinstance(message, dict) else getattr(message, "data", None)
    return data if isinstance(data, dict) else {}


def _marker_id(value: Any, prefix: str) -> str | None:
    if isinstance(value, str) and value.startswith(f"{prefix}:"):
        return value.split(":", 1)[1] or None
    return None


class HeadlessShooter:
    """Crea y pilota una sesión streamed efímera, captura cada toma y corta al terminar."""

    def __init__(
        self,
        loop: AsyncLoop,
        *,
        model: str,
        jwt: str,
        meter: CostMeter | None = None,
        reference_loader: ReferenceLoader | None = None,
        on_progress: ProgressFn | None = None,
        client_factory: Callable[..., Any] | None = None,
        ready_timeout: float = READY_TIMEOUT_SECONDS,
        clip_timeout: float = CLIP_TIMEOUT_SECONDS,
        connect_backoff: float = CONNECT_BACKOFF_SECONDS,
    ) -> None:
        self._loop = loop
        self._model = model
        self._jwt = jwt
        self._meter = meter
        self._reference_loader = reference_loader
        self._on_progress = on_progress
        self._client_factory = client_factory
        self._ready_timeout = float(ready_timeout)
        self._clip_timeout = float(clip_timeout)
        self._connect_backoff = float(connect_backoff)
        self._queue: asyncio.Queue[Any] | None = None
        self._last_error: str | None = None

    # ── Entrada síncrona ──────────────────────────────────────────────────

    def shoot(self, plan: dict[str, Any], destination_for: DestinationFn) -> BatchResult:
        """Run the whole plan on one ephemeral session and return its takes."""
        if not list(plan.get("plan") or []):
            raise BatchShootError("El plan de rodaje no contiene ninguna escena.")
        timeout = MAX_SESSION_DURATION_SECONDS + self._ready_timeout + self._clip_timeout + 60.0
        return self._loop.run(self._shoot(plan, destination_for), timeout=timeout)

    # ── Ciclo de vida de la sesión ────────────────────────────────────────

    async def _shoot(self, plan: dict[str, Any], destination_for: DestinationFn) -> BatchResult:
        from reactor_sdk import Reactor, ReactorError, ReactorStatus

        factory = self._client_factory or Reactor

        def wire(client: Any) -> tuple[asyncio.Event, asyncio.Queue[Any]]:
            ready = asyncio.Event()
            queue: asyncio.Queue[Any] = asyncio.Queue()

            @client.on_status(ReactorStatus.READY)
            def _on_ready(_status: Any) -> None:
                ready.set()

            @client.on_message
            def _on_message(message: Any) -> None:
                queue.put_nowait(message)

            @client.on_error
            def _on_error(error: Any) -> None:
                self._last_error = f"{getattr(error, 'code', None)}: {getattr(error, 'message', error)}"

            return ready, queue

        takes: list[BatchTake] = []
        warnings: list[str] = []
        attempts_left = CONNECT_ATTEMPTS
        client: Any = None
        ready: asyncio.Event | None = None
        while True:
            attempts_left -= 1
            client = factory(model_name=self._model, jwt=self._jwt)
            ready, queue = wire(client)
            self._queue = queue
            try:
                await client.connect()
                break
            except ReactorError as error:
                await self._safe_disconnect(client)
                code = str(getattr(error, "code", "") or "")
                if code != "RATE_LIMITED" or attempts_left <= 0:
                    raise BatchShootError(self._connect_failure(code, error)) from None
                hint = getattr(error, "retry_after_ms", None)
                delay = (
                    max(self._connect_backoff, float(hint) / 1000.0)
                    if isinstance(hint, (int, float))
                    else self._connect_backoff
                )
                self._progress(
                    f"Reactor limitó la apertura (RATE_LIMITED); reintento en {delay:g}s · "
                    f"quedan {attempts_left} intento(s)."
                )
                await asyncio.sleep(delay)

        if client is None or ready is None:
            raise BatchShootError("No se pudo preparar el cliente de la sesión por lotes.")
        try:
            await asyncio.wait_for(ready.wait(), timeout=self._ready_timeout)
        except (TimeoutError, asyncio.TimeoutError):
            await self._safe_disconnect(client)
            raise BatchShootError(
                f"La sesión por lotes no llegó a READY en {self._ready_timeout:g}s."
            ) from None

        if self._meter is not None:
            self._meter.start()
        session_id = client.get_session_id()
        self._progress(
            f"Sesión por lotes {str(session_id)[:8]} en READY · {self._model} · facturando desde ya."
        )

        ready_seconds = 0.0
        try:
            entries = list(plan.get("plan") or [])
            if str(entries[0].get("command")) == "enqueue":
                await self._drive_omni(client, plan, entries, destination_for, takes)
            else:
                await self._drive_longlive(client, entries, destination_for, takes, warnings)
        finally:
            if self._meter is not None:
                ready_seconds = self._meter.stop()
            await self._safe_disconnect(client)
            self._progress(
                f"Sesión por lotes cerrada · READY {ready_seconds:.1f}s"
                + (f" · ~${self._meter.spent_usd:.4f}" if self._meter and self._meter.spent_usd else "")
                + "."
            )

        return BatchResult(
            session_id=str(session_id) if session_id else None,
            takes=takes,
            ready_seconds=ready_seconds,
            spent_usd=self._meter.spent_usd if self._meter is not None else None,
            warnings=warnings,
        )

    @staticmethod
    async def _safe_disconnect(client: Any) -> None:
        from reactor_sdk import ReactorError

        try:
            await client.disconnect()
        except ReactorError:
            pass

    @staticmethod
    def _connect_failure(code: str, error: Exception) -> str:
        if code == "RATE_LIMITED":
            return (
                "Reactor limitó la apertura de la sesión (RATE_LIMITED) tras varios reintentos: "
                "la cuenta admite ~10 sesiones/min con ráfaga de 3, y las sesiones en "
                "connecting/waiting también ocupan hueco. Cierra sesiones vivas o espera un minuto."
            )
        return f"No se pudo abrir la sesión por lotes: {code or error}"

    # ── longlive-v2: cortes programados por chunk ─────────────────────────

    async def _drive_longlive(
        self,
        client: Any,
        entries: list[dict[str, Any]],
        destination_for: DestinationFn,
        takes: list[BatchTake],
        warnings: list[str],
    ) -> None:
        spec = MODEL_BY_ID[self._model]
        chunk_seconds = float(spec.get("chunk_seconds") or 0.0)
        if chunk_seconds <= 0:
            raise BatchShootError(f"{self._model} no genera por chunks; usa el monitor en vivo.")

        boundaries: list[_Boundary] = []
        cursor = 0
        for entry in entries:
            chunks = int(entry.get("chunks") or 0)
            cursor += chunks
            boundaries.append(
                _Boundary(
                    str(entry.get("scene_id")),
                    str(entry.get("scene_title") or "Escena"),
                    cursor,
                    round(chunks * chunk_seconds, 3),
                )
            )

        await self._send(client, str(entries[0].get("command")), entries[0].get("data") or {})
        self._progress(f"Plano inicial: «{boundaries[0].scene_title}».")
        await self._send(client, "start", {})
        # El contador de chunks se pone a cero con `start`: los índices programados
        # solo cuentan a partir de ahí, igual que en el flujo del navegador.
        for entry in entries[1:]:
            await self._send(client, str(entry.get("command")), entry.get("data") or {})
            self._progress(
                f"Programado {entry.get('command')} en chunk {entry.get('at_session_chunk')}: "
                f"«{entry.get('scene_title')}»."
            )

        index = 0
        while index < len(boundaries):
            try:
                message = await asyncio.wait_for(
                    self._require_queue().get(), timeout=self._clip_timeout
                )
            except (TimeoutError, asyncio.TimeoutError) as error:
                raise BatchShootError(
                    f"El modelo dejó de emitir chunks durante {self._clip_timeout:g}s; "
                    "rodaje por lotes interrumpido."
                ) from error
            kind = _message_kind(message)
            data = _message_data(message)
            if kind == "command_error":
                raise BatchShootError(
                    f"Reactor rechazó {data.get('command', 'un comando')}: "
                    f"{data.get('reason', 'motivo desconocido')}"
                )
            if kind == "generation_complete":
                break
            if kind != "chunk_complete":
                continue
            chunk = int(data.get("session_chunk") or 0)
            while index < len(boundaries) and chunk >= boundaries[index].end_chunk:
                boundary = boundaries[index]
                index += 1
                await self._capture(
                    client,
                    {"scene_id": boundary.scene_id, "scene_title": boundary.scene_title},
                    boundary.seconds,
                    destination_for,
                    takes,
                )

        if index < len(boundaries):
            missed = [boundary.scene_title for boundary in boundaries[index:]]
            warnings.append(
                f"{len(missed)} escena(s) no alcanzaron su frontera de chunk y no se capturaron: "
                + ", ".join(missed[:3])
            )

    # ── fast-h3-omni: cola encadenada ─────────────────────────────────────

    async def _drive_omni(
        self,
        client: Any,
        plan: dict[str, Any],
        entries: list[dict[str, Any]],
        destination_for: DestinationFn,
        takes: list[BatchTake],
    ) -> None:
        aspect = plan.get("aspect")
        if aspect:
            await self._send(client, "set_canvas", {"aspect": aspect})
            self._progress(f"Canvas fijado a {aspect}.")
        await self._send(client, "set_autoplay", {"enabled": True})
        await self._send(client, "set_flush_on_clip_end", {"enabled": False})

        last_clip: str | None = None
        for entry in entries:
            data = await self._resolve_entry(client, entry, last_clip)
            self._progress(f"Encolando «{entry.get('scene_title')}»…")
            await self._send(client, "enqueue", data)

            generated = await self._wait_for("clip_generated")
            clip = generated.get("clip")
            clip_id = clip.get("clip_id") if isinstance(clip, dict) else None
            last_clip = clip_id if isinstance(clip_id, str) else None

            finished = await self._wait_for("clip_finished")
            done_clip = finished.get("clip")
            seconds = float(
                (done_clip.get("seconds") if isinstance(done_clip, dict) else None)
                or (entry.get("data") or {}).get("seconds")
                or 8.0
            )
            await self._capture(client, entry, seconds, destination_for, takes, clip_id=last_clip)

    async def _resolve_entry(
        self, client: Any, entry: dict[str, Any], last_clip: str | None
    ) -> dict[str, Any]:
        data = dict(entry.get("data") or {})

        images = data.get("reference_images")
        if isinstance(images, list):
            ids = [identifier for identifier in (_marker_id(item, "Picture") for item in images) if identifier]
            data["reference_images"] = [await self._upload(client, identifier) for identifier in ids]

        audios = data.get("reference_audios")
        if isinstance(audios, list):
            ids = [identifier for identifier in (_marker_id(item, "Audio") for item in audios) if identifier]
            data["reference_audios"] = [await self._upload(client, identifier) for identifier in ids]

        for key, prefix in (("first_frame_image", "Keyframe"), ("last_frame_image", "Keyframe")):
            identifier = _marker_id(data.get(key), prefix)
            if identifier:
                data[key] = await self._upload(client, identifier)

        if data.get("continue_from_clip_id") == "PREVIOUS_CLIP_ID":
            if last_clip:
                data["continue_from_clip_id"] = last_clip
            else:
                data.pop("continue_from_clip_id", None)
                data.pop("continue_mode", None)
        return data

    async def _upload(self, client: Any, reference_id: str) -> Any:
        if self._reference_loader is None:
            raise BatchShootError(f"No hay cargador de referencias para subir {reference_id}.")
        name, mime, payload = self._reference_loader(reference_id)
        return await client.upload_file(payload, name=name, mime_type=mime)

    # ── Piezas comunes ────────────────────────────────────────────────────

    def _require_queue(self) -> asyncio.Queue[Any]:
        if self._queue is None:
            raise BatchShootError("El rodaje por lotes no está en marcha.")
        return self._queue

    async def _wait_for(self, wanted: str) -> dict[str, Any]:
        while True:
            try:
                message = await asyncio.wait_for(
                    self._require_queue().get(), timeout=self._clip_timeout
                )
            except (TimeoutError, asyncio.TimeoutError) as error:
                raise BatchShootError(
                    f"El modelo no respondió con '{wanted}' en {self._clip_timeout:g}s."
                ) from error
            kind = _message_kind(message)
            if kind == wanted:
                return _message_data(message)
            if kind == "command_error":
                data = _message_data(message)
                raise BatchShootError(
                    f"Reactor rechazó {data.get('command', 'un comando')}: "
                    f"{data.get('reason', 'motivo desconocido')}"
                )

    async def _send(self, client: Any, command: str, data: dict[str, Any]) -> None:
        from reactor_sdk import ReactorError

        try:
            await client.send_command(command, data)
        except ReactorError as error:
            raise BatchShootError(
                f"Reactor rechazó {command}: {getattr(error, 'code', error)}"
            ) from None

    async def _capture(
        self,
        client: Any,
        entry: dict[str, Any],
        seconds: float,
        destination_for: DestinationFn,
        takes: list[BatchTake],
        clip_id: str | None = None,
    ) -> None:
        if self._meter is not None:
            self._meter.check()
        title = str(entry.get("scene_title") or "Escena")
        path = destination_for(entry, float(seconds))
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".part")
        self._progress(f"Capturando «{title}» ({seconds:g}s)…")
        try:
            await client.download_clip(seconds, temporary)
        except Exception as error:  # noqa: BLE001 - cualquier fallo de descarga aborta la toma
            temporary.unlink(missing_ok=True)
            raise BatchShootError(
                f"No se pudo descargar la toma «{title}»: {getattr(error, 'code', error)}"
            ) from None
        if not temporary.exists():
            raise BatchShootError(f"La descarga de «{title}» terminó sin producir archivo.")
        temporary.replace(path)
        takes.append(
            BatchTake(str(entry.get("scene_id")), title, float(seconds), path, clip_id=clip_id)
        )
        self._progress(f"Toma lista: {path.name} ({seconds:g}s).")

    def _progress(self, line: str) -> None:
        if self._on_progress is not None:
            self._on_progress(line)
