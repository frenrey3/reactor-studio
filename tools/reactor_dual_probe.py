"""Valida el diseño híbrido: dos clientes sobre UNA sesión de Reactor.

Comprueba que el navegador puede llevar el vídeo en vivo mientras el backend se
adjunta a la misma sesión (token con `resources.sessions.bind`) para materializar
los MP4 con `download_clip()`, y que ambos comparten un único `session_id`.

    python tools/reactor_dual_probe.py
    python tools/reactor_dual_probe.py --seconds 10 --cap 120

No imprime la clave de API ni los JWT.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from reactor_probe import PROJECT_ROOT, fetch_rate, mint_token, read_api_key  # noqa: E402

DEFAULT_MODEL = "reactor/longlive-v2"


async def run(model: str, seconds: float, cap: int, ttl: int, out_dir: Path) -> dict[str, Any]:
    from reactor_sdk import Reactor, ReactorError, ReactorStatus, fetch_jwt

    api_key = read_api_key()
    report: dict[str, Any] = {
        "model": model,
        "primary_session_id": None,
        "secondary_session_id": None,
        "same_session": None,
        "primary_ready": False,
        "secondary_ready": False,
        "primary_frames": 0,
        "secondary_frames": 0,
        "secondary_clip": None,
        "primary_ready_seconds": 0.0,
        "secondary_ready_seconds": 0.0,
        "error": None,
    }

    # Token del cliente primario: puede CREAR una sesión.
    primary_jwt = mint_token(api_key, model, cap, ttl)
    primary = Reactor(model_name=model, jwt=primary_jwt)
    primary_ready = asyncio.Event()
    primary_started = asyncio.Event()
    primary_frames = 0
    primary_ready_at: float | None = None

    @primary.on_status(ReactorStatus.READY)
    async def on_primary_ready(_status: Any) -> None:
        nonlocal primary_ready_at
        if primary_ready_at is not None:
            return
        primary_ready_at = time.monotonic()
        report["primary_ready"] = True
        report["primary_session_id"] = primary.get_session_id()
        primary_ready.set()

        try:
            track = primary.tracks.with_direction("recvonly").with_kind("video").one()

            @track.on_raw_frame
            def _count(*_a: Any, **_k: Any) -> None:
                nonlocal primary_frames
                primary_frames += 1

        except (ReactorError, ValueError) as error:
            report["error"] = f"Primario: track no disponible: {error}"

        if model.endswith("longlive-v2"):
            try:
                await primary.send_command("set_shot", {
                    "prompt": "A lighthouse on a cliff at dusk, waves crashing below, slow dolly-in."
                })
                await primary.send_command("start", {})
            except ReactorError as error:
                report["error"] = f"Primario: set_shot/start rechazado ({getattr(error, 'code', error)})"
        primary_started.set()

    secondary_frames = 0
    secondary_ready_at: float | None = None
    secondary: Reactor | None = None

    try:
        await primary.connect()
        await asyncio.wait_for(primary_started.wait(), timeout=120)

        session_id = primary.get_session_id()
        if not session_id:
            report["error"] = "El primario no expuso session_id."
            return report

        # Token del cliente secundario: vinculado a la sesión existente (bind).
        secondary_jwt = fetch_jwt(
            api_key=api_key,
            models=[model],
            sessions=[session_id],
            max_session_duration_seconds=cap,
            expires_after=ttl,
        )
        secondary = Reactor(model_name=model, jwt=secondary_jwt)
        secondary_ready = asyncio.Event()

        @secondary.on_status(ReactorStatus.READY)
        def on_secondary_ready(_status: Any) -> None:
            nonlocal secondary_ready_at
            if secondary_ready_at is not None:
                return
            secondary_ready_at = time.monotonic()
            report["secondary_ready"] = True
            report["secondary_session_id"] = secondary.get_session_id()
            secondary_ready.set()

        try:
            await secondary.connect(session_id=session_id)
        except ReactorError as error:
            report["error"] = (
                f"El secundario no pudo adjuntarse a la sesión: "
                f"{type(error).__name__} {getattr(error, 'code', '')}"
            )
            return report

        await asyncio.wait_for(secondary_ready.wait(), timeout=60)
        report["same_session"] = report["primary_session_id"] == report["secondary_session_id"]

        try:
            track = secondary.tracks.with_direction("recvonly").with_kind("video").one()

            @track.on_raw_frame
            def _count_secondary(*_a: Any, **_k: Any) -> None:
                nonlocal secondary_frames
                secondary_frames += 1

        except (ReactorError, ValueError) as error:
            report["error"] = f"Secundario: track no disponible: {error}"

        await asyncio.sleep(seconds)

        report["primary_frames"] = primary_frames
        report["secondary_frames"] = secondary_frames
        if primary_ready_at is not None:
            report["primary_ready_seconds"] = round(time.monotonic() - primary_ready_at, 2)
        if secondary_ready_at is not None:
            report["secondary_ready_seconds"] = round(time.monotonic() - secondary_ready_at, 2)

        out_dir.mkdir(parents=True, exist_ok=True)
        clip_path = out_dir / f"dual_secondary_{model.split('/')[-1]}.mp4"
        try:
            await secondary.download_clip(seconds, clip_path)
            report["secondary_clip"] = str(clip_path)
            report["secondary_clip_bytes"] = clip_path.stat().st_size if clip_path.exists() else None
        except ReactorError as error:
            report["error"] = f"Secundario: download_clip falló ({getattr(error, 'code', error)})"

        return report
    except ReactorError as error:
        report["error"] = f"{type(error).__name__} {getattr(error, 'code', '')}: {getattr(error, 'message', error)}"
        return report
    finally:
        # El secundario se desconecta primero y NO debe terminar la sesión ajena.
        if secondary is not None:
            try:
                await secondary.disconnect()
                report["secondary_disconnected"] = True
            except ReactorError as error:
                report["secondary_disconnected"] = False
                report["error"] = f"disconnect del secundario falló: {error}"
        try:
            await primary.disconnect()
            report["primary_disconnected"] = True
        except ReactorError as error:
            report["primary_disconnected"] = False
            report["error"] = f"disconnect del primario falló (PODRÍA SEGUIR FACTURANDO): {error}"
        if primary_ready_at is not None:
            report["primary_ready_seconds"] = round(time.monotonic() - primary_ready_at, 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="reactor_dual_probe",
        description="Valida dos clientes sobre una misma sesión de Reactor (diseño híbrido).",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--cap", type=int, default=120, help="Tope duro de duración de sesión en el token")
    parser.add_argument("--ttl", type=int, default=300, help="Vida del JWT en segundos")
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args(argv)

    try:
        print(f"[OK] REACTOR_API_KEY detectada en memoria ({args.model}).")
        read_api_key()
    except Exception as error:  # noqa: BLE001
        print(f"[ERROR] {error}")
        return 2

    rate = fetch_rate(args.model)
    if rate is not None:
        print(f"[INFO] Tarifa {args.model}: {rate[1]} créditos/s = ${rate[0]:.4f}/s")
        print(f"[INFO] Coste estimado: ~${(args.seconds + 25.0) * rate[0]:.4f} (una sola sesión).")

    out_dir = Path(args.out_dir) if args.out_dir else PROJECT_ROOT / "outputs"
    report = asyncio.run(run(args.model, args.seconds, args.cap, args.ttl, out_dir))

    print("\n── Resultado de la sonda dual " + "─" * 35)
    for key, value in report.items():
        print(f"  {key}: {value}")

    if rate is not None and report.get("primary_ready_seconds"):
        print(
            f"\n[COSTE] Sesión única READY {report['primary_ready_seconds']}s × "
            f"${rate[0]:.4f}/s = ${report['primary_ready_seconds'] * rate[0]:.4f}"
        )

    if report.get("same_session") is False:
        print("[CRÍTICO] Los dos clientes NO comparten session_id: el diseño híbrido no es viable así.")
        return 6
    if not report.get("primary_disconnected") or not report.get("secondary_disconnected"):
        print("[CRÍTICO] Alguna desconexión no confirmó. Verifica tu panel de Reactor.")
        return 4
    return 0 if report.get("same_session") and report.get("secondary_ready") else 5


if __name__ == "__main__":
    raise SystemExit(main())
