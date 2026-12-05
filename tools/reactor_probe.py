"""Sonda de conectividad, esquema y coste de Reactor para Reactor Studio.

Dos etapas independientes:

    python tools/reactor_probe.py --token-only
        Solo mintea un JWT de sesión acotado. No abre sesión y no gasta
        créditos: sirve para validar que REACTOR_API_KEY existe y es aceptada.

    python tools/reactor_probe.py
        Abre una sesión real (FACTURABLE) durante unos segundos, vuelca el
        esquema OpenAPI de comandos del modelo, cuenta frames, captura un
        clip MP4 y se desconecta. Informa del coste estimado al terminar.

La clave de API y el JWT nunca se imprimen ni se escriben a disco.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_MODEL = "reactor/longlive-v2"
DEFAULT_SECONDS = 12.0
DEFAULT_SESSION_CAP = 90
DEFAULT_TOKEN_TTL = 300
PRICING_URL = "https://api.reactor.inc/pricing"
API_URL = "https://api.reactor.inc"


class ProbeError(Exception):
    """Fallo de la sonda con un mensaje seguro para mostrar."""


def read_api_key() -> str:
    """Lee REACTOR_API_KEY del entorno del proceso o del registro de usuario de Windows."""
    raw = os.environ.get("REACTOR_API_KEY", "")
    key = raw.strip()
    if key:
        return key
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as handle:
                value, _kind = winreg.QueryValueEx(handle, "REACTOR_API_KEY")
                if isinstance(value, str) and value.strip():
                    return value.strip()
        except OSError:
            pass
    raise ProbeError(
        "REACTOR_API_KEY no está configurada. Defínela en tu terminal o en las "
        "variables de entorno de usuario de Windows y vuelve a ejecutar la sonda."
    )


def fetch_rate(model: str) -> tuple[float, int] | None:
    """Devuelve (usd_por_segundo, creditos_por_segundo) del modelo desde el endpoint público."""
    request = urllib.request.Request(
        PRICING_URL, headers={"Accept": "application/json", "User-Agent": "reactor-studio-probe/1.0"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read(4 * 1024 * 1024).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, UnicodeDecodeError):
        return None

    for entry in payload.get("models", []):
        if entry.get("name") != model:
            continue
        rate = entry.get("rate") or {}
        try:
            usd = float(rate.get("amount_per_sec_usd"))
            credits = int(rate.get("amount_per_sec"))
        except (TypeError, ValueError):
            return None
        return usd, credits
    return None


def mint_token(api_key: str, model: str, cap_seconds: int, ttl_seconds: int) -> str:
    """Mintea un JWT acotado a un único modelo, una sesión y una duración máxima."""
    from reactor_sdk import AuthError, fetch_jwt

    try:
        return fetch_jwt(
            api_key=api_key,
            api_url=API_URL,
            models=[model],
            max_sessions=1,
            max_session_duration_seconds=cap_seconds,
            expires_after=ttl_seconds,
        )
    except AuthError as error:
        raise ProbeError(
            f"Reactor rechazó la clave al mintear el token: {getattr(error, 'message', error)}"
        ) from None
    except Exception as error:  # noqa: BLE001 - la sonda debe reportar cualquier fallo de red
        raise ProbeError(f"No se pudo mintear el token de sesión: {type(error).__name__}") from None


async def run_session(
    jwt: str,
    model: str,
    seconds: float,
    out_path: Path,
    schema_path: Path,
    *,
    schema_only: bool = False,
) -> dict[str, Any]:
    """Abre una sesión, captura esquema/frames/clip y garantiza la desconexión."""
    from reactor_sdk import (
        InvalidStateError,
        Reactor,
        ReactorError,
        ReactorStatus,
        RecorderDisabledError,
    )

    reactor = Reactor(model_name=model, jwt=jwt, max_session_duration_seconds=None)
    report: dict[str, Any] = {
        "model": model,
        "session_id": None,
        "reached_ready": False,
        "ready_seconds": 0.0,
        "frames": 0,
        "clip_path": None,
        "clip_bytes": None,
        "schema_path": None,
        "stats": None,
        "error": None,
    }
    frame_count = 0
    ready_at: float | None = None
    started = asyncio.Event()
    message_types: dict[str, int] = {}

    @reactor.on_message
    def on_message(message: Any) -> None:
        kind = message.get("type") if isinstance(message, dict) else getattr(message, "type", None)
        name = str(kind or "desconocido")
        message_types[name] = message_types.get(name, 0) + 1
        if name in {"generation_started", "generation_complete", "scene_cut", "command_error"}:
            payload = message.get("data") if isinstance(message, dict) else getattr(message, "data", None)
            report.setdefault("message_samples", {})[name] = payload

    @reactor.on_status(ReactorStatus.READY)
    async def on_ready(_status: Any) -> None:
        nonlocal ready_at
        if ready_at is not None:
            return
        ready_at = time.monotonic()
        report["reached_ready"] = True
        report["session_id"] = reactor.get_session_id()

        try:
            schema = await reactor.request_schema()
            schema_path.parent.mkdir(parents=True, exist_ok=True)
            schema_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
            report["schema_path"] = str(schema_path)
            report["schema_commands"] = sorted(
                (schema.get("paths", {}) or {}).keys()
            )
            report["schema_messages"] = sorted((schema.get("components", {}).get("schemas", {}) or {}).keys())
        except (ReactorError, OSError, ValueError) as error:
            report["error"] = f"request_schema falló: {error}"

        if schema_only:
            started.set()
            return

        # on_raw_frame entrega bytes crudos: evita depender de numpy solo para contar.
        try:
            track = reactor.tracks.with_direction("recvonly").with_kind("video").one()

            @track.on_raw_frame
            def _on_raw_frame(*_args: Any, **_kwargs: Any) -> None:
                nonlocal frame_count
                frame_count += 1

        except (InvalidStateError, ReactorError, ValueError) as error:
            report["error"] = f"No se pudo adjuntar al track de vídeo: {error}"

        try:
            await reactor.send_command("set_shot", {
                "prompt": (
                    "A lighthouse on a cliff at dusk, waves crashing below, "
                    "slow dolly-in, anamorphic 35mm, volumetric light through sea mist."
                )
            })
            await reactor.send_command("start", {})
        except ReactorError as error:
            report["error"] = f"El modelo rechazó set_shot/start: {getattr(error, 'code', error)}"
            started.set()
            return
        started.set()

    @reactor.on_error
    def on_error(error: Any) -> None:
        code = getattr(error, "code", None)
        recoverable = getattr(error, "recoverable", None)
        report["error"] = f"Evento de error {code} (recuperable={recoverable})"

    try:
        await reactor.connect()
        await asyncio.wait_for(started.wait(), timeout=120)

        if schema_only:
            report["messages"] = dict(message_types)
            if ready_at is not None:
                report["ready_seconds"] = round(time.monotonic() - ready_at, 2)
            return report

        await asyncio.sleep(seconds)

        try:
            stats = await reactor.get_stats()
            report["stats"] = {
                "rtt_ms": stats.rtt_ms,
                "jitter_s": stats.jitter_s,
                "packet_loss_ratio": stats.packet_loss_ratio,
                "frames_per_second": stats.frames_per_second,
                "incoming_bitrate_bps": stats.incoming_bitrate_bps,
                "candidate_type": stats.candidate_type,
                "relay_protocol": stats.relay_protocol,
            }
        except (InvalidStateError, ReactorError) as error:
            report["stats"] = f"get_stats no disponible: {error}"

        report["frames"] = frame_count
        report["messages"] = dict(message_types)
        if ready_at is not None:
            report["ready_seconds"] = round(time.monotonic() - ready_at, 2)

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            written = await reactor.download_clip(seconds, out_path)
            report["clip_path"] = str(out_path) if written is None else None
            report["clip_bytes"] = None if written is None else len(written)
            if report["clip_path"] and out_path.exists():
                report["clip_size_bytes"] = out_path.stat().st_size
        except RecorderDisabledError as error:
            report["error"] = f"Este modelo/sesión no permite grabar clips: {error}"
        except (ReactorError, OSError) as error:
            report["error"] = f"download_clip falló: {getattr(error, 'code', error)}"

        if ready_at is not None:
            report["ready_seconds"] = round(time.monotonic() - ready_at, 2)
    except ReactorError as error:
        report["error"] = f"{type(error).__name__} {getattr(error, 'code', '')}: {getattr(error, 'message', error)}"
    except TimeoutError:
        report["error"] = "La sesión no llegó a READY en 120 s."
    finally:
        try:
            await reactor.disconnect()
            report["disconnected"] = True
        except ReactorError as error:
            report["disconnected"] = False
            report["error"] = f"disconnect falló (LA SESIÓN PODRÍA SEGUIR FACTURANDO): {error}"
        if ready_at is not None:
            report["ready_seconds"] = round(time.monotonic() - ready_at, 2)

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="reactor_probe",
        description="Valida credenciales, esquema de modelo y coste real de Reactor.",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Modelo a sondear (predeterminado: {DEFAULT_MODEL})")
    parser.add_argument("--seconds", type=float, default=DEFAULT_SECONDS, help="Segundos de sesión tras READY")
    parser.add_argument("--cap", type=int, default=DEFAULT_SESSION_CAP, help="Tope duro de duración de sesión")
    parser.add_argument("--ttl", type=int, default=DEFAULT_TOKEN_TTL, help="Vida del JWT en segundos")
    parser.add_argument("--token-only", action="store_true", help="Solo valida la clave; no abre sesión ni gasta créditos")
    parser.add_argument(
        "--schema-only",
        action="store_true",
        help="Conecta, vuelca el esquema OpenAPI del modelo y se desconecta (coste mínimo, sin rodaje)",
    )
    parser.add_argument("--out", default=None, help="Ruta del MP4 de prueba")
    parser.add_argument("--schema-out", default=None, help="Ruta del JSON con el esquema OpenAPI del modelo")
    args = parser.parse_args(argv)

    try:
        api_key = read_api_key()
    except ProbeError as error:
        print(f"[ERROR] {error}")
        return 2

    print(f"[OK] REACTOR_API_KEY detectada en memoria ({args.model}).")

    rate = fetch_rate(args.model)
    if rate is None:
        print("[AVISO] No se pudo leer la tarifa pública; el coste estimado se omitirá.")
    else:
        usd_per_sec, credits_per_sec = rate
        print(f"[INFO] Tarifa {args.model}: {credits_per_sec} créditos/s = ${usd_per_sec:.4f}/s")

    try:
        jwt = mint_token(api_key, args.model, args.cap, args.ttl)
    except ProbeError as error:
        print(f"[ERROR] {error}")
        return 3
    del api_key
    print("[OK] JWT de sesión minteado (acotado a 1 sesión y a {0}s de duración máxima).".format(args.cap))

    if args.token_only:
        print("[OK] Validación de credenciales completada sin abrir sesión. Coste: $0.00")
        return 0

    if rate is not None:
        estimated = (4.0 if args.schema_only else args.seconds + 12.0) * rate[0]
        modo = "solo esquema" if args.schema_only else "sesión de rodaje"
        print(f"[INFO] Coste estimado ({modo}): ~${estimated:.4f} (solo segundos en READY).")

    out_path = Path(args.out) if args.out else PROJECT_ROOT / "outputs" / f"probe_{args.model.split('/')[-1]}.mp4"
    schema_path = (
        Path(args.schema_out)
        if args.schema_out
        else PROJECT_ROOT / "data" / "schemas" / f"{args.model.replace('/', '__')}.json"
    )

    report = asyncio.run(
        run_session(jwt, args.model, args.seconds, out_path, schema_path, schema_only=args.schema_only)
    )
    del jwt

    print("\n── Resultado de la sonda " + "─" * 40)
    for key, value in report.items():
        if key == "stats" and isinstance(value, dict):
            print(f"  {key}:")
            for stat_key, stat_value in value.items():
                print(f"    {stat_key}: {stat_value}")
        else:
            print(f"  {key}: {value}")

    if rate is not None and report.get("ready_seconds"):
        spent = report["ready_seconds"] * rate[0]
        print(f"\n[COSTE] READY {report['ready_seconds']}s × ${rate[0]:.4f}/s = ${spent:.4f}")

    if not report.get("disconnected", False):
        print("[CRÍTICO] La sesión no confirmó disconnect. Verifica en tu panel de Reactor.")
        return 4
    return 0 if report.get("reached_ready") else 5


if __name__ == "__main__":
    raise SystemExit(main())
