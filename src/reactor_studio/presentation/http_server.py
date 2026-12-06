"""Zero-dependency local HTTP + SSE + MP4 Range streaming server for Reactor Studio."""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from reactor_studio.application.studio_service import StudioError, StudioService
from reactor_studio.presentation.api_routes import (
    dispatch_api_request,
    match_reference_file_route,
    match_video_route,
)

MAX_REQUEST_BODY_BYTES = 24 * 1024 * 1024
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_HASHED_ASSET_RE = re.compile(r"^/assets/.+-[A-Za-z0-9_-]{8,}\.[A-Za-z0-9]+$")

STATIC_MIME_OVERRIDES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".mp4": "video/mp4",
    ".m4s": "video/iso.segment",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".wasm": "application/wasm",
}


def resolve_web_root(web_dir: Path) -> Path:
    """Serve the Vite build when present, otherwise fall back to the raw web folder."""
    dist = Path(web_dir) / "dist"
    if (dist / "index.html").is_file():
        return dist.resolve()
    return Path(web_dir).resolve()


class StudioHTTPServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server bound to StudioService and static web assets."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        service: StudioService,
        web_dir: Path,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
    ) -> None:
        self.service = service
        self.web_dir = resolve_web_root(web_dir)
        self.max_body_bytes = int(max_body_bytes)
        super().__init__(server_address, StudioRequestHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys

        exc_type = sys.exc_info()[0]
        if exc_type is not None and issubclass(
            exc_type, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)
        ):
            return
        super().handle_error(request, client_address)

    def server_close(self) -> None:
        try:
            self.service.shutdown()
        except Exception:  # noqa: BLE001 - cerrar el servidor no debe propagar fallos
            pass
        super().server_close()


class StudioRequestHandler(BaseHTTPRequestHandler):
    """Handles REST JSON endpoints, SSE live streams, MP4 Range requests, and static SPA files."""

    protocol_version = "HTTP/1.1"
    server: StudioHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        # Silence noisy default stderr access logs; operational telemetry flows through EventBus.
        return

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/api/events":
            self._handle_sse()
            return

        take_id = match_video_route(path)
        if take_id is not None:
            query = parse_qs(parsed.query)
            download = query.get("download", ["0"])[0] in {"1", "true", "yes"}
            self._handle_video_stream(take_id, as_attachment=download)
            return

        ref_file_id = match_reference_file_route(path)
        if ref_file_id is not None:
            self._handle_reference_file(ref_file_id)
            return

        if path.startswith("/api/"):
            self._handle_api("GET", path)
            return

        self._handle_static(path)

    def do_POST(self) -> None:
        self._handle_mutating("POST")

    def do_PATCH(self) -> None:
        self._handle_mutating("PATCH")

    def do_PUT(self) -> None:
        self._handle_mutating("PUT")

    def do_DELETE(self) -> None:
        self._handle_mutating("DELETE")

    def _handle_mutating(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not path.startswith("/api/"):
            self.close_connection = True
            self._send_json(404, {"error": "Ruta no encontrada."})
            return
        if not self._is_same_local_origin():
            self.close_connection = True
            self._send_json(403, {"error": "Origen no autorizado para peticiones locales."})
            return
        self._handle_api(method, path)

    def _is_same_local_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlparse(origin)
        return parsed.hostname in {"127.0.0.1", "localhost", "::1"}

    def _read_json_body(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if not length_header:
            return {}
        try:
            content_length = int(length_header)
        except ValueError as exc:
            raise StudioError("Cabecera Content-Length inválida.", 400) from exc
        if content_length < 0 or content_length > self.server.max_body_bytes:
            # Sin esto el cuerpo quedaría sin leer en el socket y desincronizaría HTTP/1.1.
            self.close_connection = True
            raise StudioError("El tamaño del cuerpo excede el límite permitido.", 413)
        if content_length == 0:
            return {}
        raw = self.rfile.read(content_length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StudioError("Cuerpo JSON inválido.", 400) from exc
        if not isinstance(parsed, dict):
            raise StudioError("El cuerpo JSON debe ser un objeto.", 400)
        return parsed

    def _handle_api(self, method: str, path: str) -> None:
        try:
            body = self._read_json_body() if method in {"POST", "PATCH", "PUT"} else {}
            status, payload = dispatch_api_request(self.server.service, method, path, body)
            self._send_json(status, payload)
        except StudioError as error:
            self._send_json(error.status_code, {"error": error.message, "code": error.code})
        except Exception:
            self._send_json(500, {"error": "Error interno inesperado en el servidor local."})

    def _handle_sse(self) -> None:
        subscriber = self.server.service.events.subscribe()
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()

            while True:
                try:
                    event = subscriber.get(timeout=15)
                    chunk = f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                    self.wfile.write(chunk.encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.server.service.events.unsubscribe(subscriber)

    def _handle_video_stream(self, take_id: str, *, as_attachment: bool = False) -> None:
        try:
            video_path = self.server.service.resolve_take_video_path(take_id)
        except StudioError as error:
            self._send_json(error.status_code, {"error": error.message, "code": error.code})
            return

        file_size = video_path.stat().st_size
        range_header = self.headers.get("Range")
        start = 0
        end = file_size - 1
        status = HTTPStatus.OK

        if range_header:
            match = _RANGE_RE.match(range_header.strip())
            if match:
                raw_start, raw_end = match.groups()
                if raw_start:
                    start = int(raw_start)
                    end = int(raw_end) if raw_end else file_size - 1
                elif raw_end:
                    suffix_len = int(raw_end)
                    start = max(0, file_size - suffix_len)
                    end = file_size - 1
                if start >= file_size or end < start:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, file_size - 1)
                status = HTTPStatus.PARTIAL_CONTENT

        content_length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(content_length))
        self.send_header("Cache-Control", "no-store")
        if as_attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{video_path.name}"')
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.end_headers()

        try:
            with video_path.open("rb") as handle:
                handle.seek(start)
                remaining = content_length
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _handle_reference_file(self, ref_id: str) -> None:
        try:
            ref_path, mime = self.server.service.resolve_reference_file(ref_id)
        except StudioError as error:
            self._send_json(error.status_code, {"error": error.message, "code": error.code})
            return

        data = ref_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _handle_static(self, raw_path: str) -> None:
        relative = "index.html" if raw_path in {"", "/"} else raw_path.lstrip("/")
        candidate = (self.server.web_dir / relative).resolve()
        try:
            inside = os.path.commonpath((str(self.server.web_dir), str(candidate))) == str(self.server.web_dir)
        except ValueError:
            inside = False

        if not inside or not candidate.is_file():
            # SPA fallback: cualquier ruta sin extensión la resuelve el router del cliente.
            if inside and "." not in Path(relative).name:
                candidate = self.server.web_dir / "index.html"
                if not candidate.is_file():
                    self._send_text(404, "Archivo no encontrado.")
                    return
            else:
                self._send_text(404, "Archivo no encontrado.")
                return

        mime = STATIC_MIME_OVERRIDES.get(candidate.suffix.lower())
        if mime is None:
            guessed, _ = mimetypes.guess_type(str(candidate))
            mime = guessed or "application/octet-stream"

        data = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Cache-Control",
            "public, max-age=31536000, immutable" if _HASHED_ASSET_RE.match(raw_path) else "no-cache",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(encoded)

    def _send_text(self, status_code: int, text: str) -> None:
        encoded = text.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def create_studio_server(
    service: StudioService,
    *,
    host: str | None = None,
    port: int | None = None,
    max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
) -> StudioHTTPServer:
    """Create a configured StudioHTTPServer bound to the given StudioService."""
    bind_host = host or service.settings.host
    bind_port = service.settings.port if port is None else port
    return StudioHTTPServer((bind_host, bind_port), service, service.settings.web_dir, max_body_bytes)
