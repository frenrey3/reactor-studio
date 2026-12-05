"""CLI entry point for launching the Reactor Studio local Mission Control server."""

from __future__ import annotations

import argparse
import threading
import webbrowser
from typing import Sequence

from reactor_studio import __version__
from reactor_studio.application.studio_service import StudioService
from reactor_studio.config import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    IDLE_DISCONNECT_SECONDS,
    MAX_SESSION_DURATION_SECONDS,
    SESSION_BUDGET_CEILING_USD,
    RuntimeSettings,
)
from reactor_studio.presentation.http_server import create_studio_server


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="reactor-studio",
        description=(
            "Reactor Studio — sala de rodaje local en tiempo real sobre Reactor, "
            "con dirección creativa asistida por Meta Model API."
        ),
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"Host local (predeterminado: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Puerto local (predeterminado: {DEFAULT_PORT})")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Inicia el servidor sin abrir el navegador automáticamente.",
    )
    parser.add_argument(
        "--idle",
        type=int,
        default=IDLE_DISCONNECT_SECONDS,
        help=(
            "Segundos sin latido del navegador antes de terminar la sesión por seguridad "
            f"(predeterminado: {IDLE_DISCONNECT_SECONDS})."
        ),
    )
    parser.add_argument(
        "--budget",
        type=float,
        default=SESSION_BUDGET_CEILING_USD,
        help=f"Techo de gasto en USD por sesión (predeterminado: {SESSION_BUDGET_CEILING_USD}).",
    )
    parser.add_argument(
        "--session-cap",
        type=int,
        default=MAX_SESSION_DURATION_SECONDS,
        help=(
            "Tope duro de duración de sesión en segundos, impuesto por Reactor en el propio token "
            f"(predeterminado: {MAX_SESSION_DURATION_SECONDS})."
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    settings = RuntimeSettings(
        host=args.host,
        port=args.port,
        idle_disconnect_seconds=args.idle,
        session_budget_ceiling_usd=args.budget,
        max_session_duration_seconds=args.session_cap,
    )
    service = StudioService(settings=settings)
    server = create_studio_server(service, host=args.host, port=args.port)
    actual_host, actual_port = server.server_address[:2]
    url = f"http://{actual_host}:{actual_port}/"

    print(f"Reactor Studio v{__version__} // Flight Deck activo en {url}")
    print(
        f"Guardarraíles: techo ${args.budget:.2f}/sesión · corte por inactividad a los {args.idle}s · "
        f"tope duro de sesión {args.session_cap}s."
    )
    print("Presiona Ctrl+C para detener el servidor local.")

    if not args.no_browser:
        threading.Timer(0.45, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando Reactor Studio…")
    finally:
        # server_close() invoca service.shutdown(), que desadjunta el grabador y
        # detiene el event loop y el perro guardián.
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
