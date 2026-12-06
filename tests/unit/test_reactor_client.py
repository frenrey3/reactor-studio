"""Pruebas unitarias de reactor_client: tokens, tarifas y medidor de coste.

Ninguna prueba toca la red ni consume créditos: el transporte HTTP se inyecta.
"""

from __future__ import annotations

import asyncio
import io
import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path

from reactor_studio.config import REACTOR_TOKENS_URL
from reactor_studio.infrastructure.reactor_client import (
    BudgetExceededError,
    CostMeter,
    PricingCache,
    ReactorAuthError,
    ReactorClientError,
    ReactorSessionError,
    SessionRecorder,
    fetch_pricing,
    list_active_sessions,
    mint_bound_token,
    mint_token,
)

FAKE_KEY = "rk_clave_de_prueba_no_real"


class FakeResponse:
    """Minimal stand-in for the object urllib.request.urlopen returns."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, *_args: object) -> bytes:
        return self._payload

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


def make_opener(payload: dict | bytes, error: Exception | None = None):
    """Build an injectable urlopen replacement that records every request."""
    calls: list[tuple] = []

    def opener(request, timeout=None):
        calls.append((request, timeout))
        if error is not None:
            raise error
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        return FakeResponse(raw)

    return opener, calls


def headers_of(request) -> dict[str, str]:
    return {key.lower(): value for key, value in request.headers.items()}


def body_of(request) -> dict:
    return json.loads(request.data.decode("utf-8"))


class TokenMintingTest(unittest.TestCase):
    def test_rejects_empty_key(self) -> None:
        with self.assertRaises(ReactorAuthError):
            mint_token("   ", ["reactor/longlive-v2"])

    def test_rejects_empty_model_list(self) -> None:
        with self.assertRaises(ReactorAuthError):
            mint_token(FAKE_KEY, [])

    def test_rejects_malformed_model(self) -> None:
        with self.assertRaises(ReactorAuthError):
            mint_token(FAKE_KEY, ["sin-organizacion"])

    def test_rejects_out_of_range_constraints(self) -> None:
        cases = {
            "max_sessions": (0, 501),
            "max_session_duration_seconds": (0, 86_401),
            "expires_after": (0, 21_601),
        }
        for field, (too_low, too_high) in cases.items():
            for value in (too_low, too_high):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ReactorAuthError):
                        mint_token(FAKE_KEY, ["reactor/longlive-v2"], **{field: value})

    def test_key_travels_in_header_only(self) -> None:
        opener, calls = make_opener({"jwt": "token-falso", "expires_at": 1})
        mint_token(FAKE_KEY, ["reactor/longlive-v2"], urlopen_func=opener)

        request, _timeout = calls[0]
        self.assertEqual(request.full_url, REACTOR_TOKENS_URL)
        self.assertEqual(headers_of(request)["reactor-api-key"], FAKE_KEY)
        self.assertNotIn(FAKE_KEY, request.full_url)
        self.assertNotIn(FAKE_KEY, request.data.decode("utf-8"))

    def test_body_carries_model_match_and_constraints(self) -> None:
        opener, calls = make_opener({"jwt": "token-falso", "expires_at": 1})
        mint_token(
            FAKE_KEY,
            ["reactor/fast-h3-omni"],
            max_sessions=1,
            max_session_duration_seconds=600,
            expires_after=900,
            urlopen_func=opener,
        )

        body = body_of(calls[0][0])
        self.assertEqual(body["expires_after"], 900)
        details = body["authorization_details"][0]
        self.assertEqual(details["type"], "session")
        self.assertEqual(details["resources"]["models"]["match"], ["reactor/fast-h3-omni"])
        self.assertEqual(details["constraints"]["max_sessions"], 1)
        self.assertEqual(details["constraints"]["max_session_duration_seconds"], 600)

    def test_bound_token_binds_existing_session(self) -> None:
        opener, calls = make_opener({"jwt": "token-falso", "expires_at": 1})
        mint_bound_token(FAKE_KEY, "reactor/longlive-v2", "sesion-123", urlopen_func=opener)

        resources = body_of(calls[0][0])["authorization_details"][0]["resources"]
        self.assertEqual(resources["sessions"]["bind"], ["sesion-123"])
        self.assertEqual(resources["models"]["match"], ["reactor/longlive-v2"])

    def test_bound_token_requires_session_id(self) -> None:
        with self.assertRaises(ReactorClientError):
            mint_bound_token(FAKE_KEY, "reactor/longlive-v2", "  ")

    def test_http_error_never_leaks_response_body(self) -> None:
        error = urllib.error.HTTPError(
            REACTOR_TOKENS_URL, 401, "Unauthorized", {}, io.BytesIO(b"detalle-interno-secreto")
        )
        opener, _calls = make_opener({}, error=error)
        with self.assertRaises(ReactorAuthError) as caught:
            mint_token(FAKE_KEY, ["reactor/longlive-v2"], urlopen_func=opener)

        message = str(caught.exception)
        self.assertIn("401", message)
        self.assertNotIn(FAKE_KEY, message)
        self.assertNotIn("detalle-interno-secreto", message)

    def test_network_failure_reports_without_key(self) -> None:
        opener, _calls = make_opener({}, error=urllib.error.URLError("sin red"))
        with self.assertRaises(ReactorAuthError) as caught:
            mint_token(FAKE_KEY, ["reactor/longlive-v2"], urlopen_func=opener)
        self.assertNotIn(FAKE_KEY, str(caught.exception))

    def test_response_without_jwt_is_rejected(self) -> None:
        opener, _calls = make_opener({"expires_at": 1})
        with self.assertRaises(ReactorAuthError):
            mint_token(FAKE_KEY, ["reactor/longlive-v2"], urlopen_func=opener)


class PricingTest(unittest.TestCase):
    SAMPLE = {
        "settings": {"credits_per_dollar": 10_000},
        "models": [
            {"name": "reactor/longlive-v2", "rate": {"amount_per_sec": 17, "amount_per_sec_usd": "0.0017"}},
            {"name": "reactor/fast-h3-omni", "rate": {"amount_per_sec": 250, "amount_per_sec_usd": "0.0250"}},
        ],
    }

    def test_fetch_pricing_parses_rates(self) -> None:
        opener, _calls = make_opener(self.SAMPLE)
        result = fetch_pricing(urlopen_func=opener)

        self.assertEqual(result["credits_per_dollar"], 10_000)
        self.assertEqual(result["models"]["reactor/longlive-v2"]["credits_per_sec"], 17)
        self.assertAlmostEqual(result["models"]["reactor/fast-h3-omni"]["usd_per_sec"], 0.025)

    def test_fetch_pricing_reports_network_failure(self) -> None:
        opener, _calls = make_opener({}, error=urllib.error.URLError("sin red"))
        with self.assertRaises(ReactorClientError):
            fetch_pricing(urlopen_func=opener)

    def test_cache_falls_back_to_local_rates_offline(self) -> None:
        def failing_fetcher(**_kwargs):
            raise ReactorClientError("sin red")

        cache = PricingCache(
            fallback={"reactor/longlive-v2": {"credits_per_sec": 17, "usd_per_sec": 0.0017}},
            fetcher=failing_fetcher,
        )
        self.assertAlmostEqual(cache.usd_per_sec("reactor/longlive-v2"), 0.0017)
        self.assertIn("sin red", cache.last_error() or "")

    def test_cache_refreshes_after_ttl(self) -> None:
        calls = {"count": 0}

        def fetcher(**_kwargs):
            calls["count"] += 1
            return {
                "models": {"reactor/longlive-v2": {"credits_per_sec": 17, "usd_per_sec": 0.002}},
                "credits_per_dollar": 10_000,
                "fetched_at": time.time(),
            }

        cache = PricingCache(ttl_seconds=60, fetcher=fetcher)
        self.assertAlmostEqual(cache.usd_per_sec("reactor/longlive-v2"), 0.002)
        self.assertAlmostEqual(cache.usd_per_sec("reactor/longlive-v2"), 0.002)
        self.assertEqual(calls["count"], 1, "Dentro del TTL no debe volver a consultar.")

    def test_unknown_model_has_no_rate(self) -> None:
        cache = PricingCache(fallback={}, fetcher=lambda **_k: {"models": {}, "fetched_at": time.time()})
        self.assertIsNone(cache.usd_per_sec("reactor/inexistente"))


class CostMeterTest(unittest.TestCase):
    def test_zero_ceiling_raises_immediately(self) -> None:
        meter = CostMeter(0.0017, ceiling_usd=0.0)
        meter.start()
        with self.assertRaises(BudgetExceededError):
            meter.check()

    def test_spent_grows_while_ready(self) -> None:
        meter = CostMeter(1.0, ceiling_usd=100.0)
        meter.start()
        time.sleep(0.05)
        spent = meter.spent_usd
        self.assertIsNotNone(spent)
        self.assertGreaterEqual(spent, 0.04)
        meter.check()
        total = meter.stop()
        self.assertGreaterEqual(total, 0.04)

    def test_repeated_reads_do_not_lose_time(self) -> None:
        """Regression: reading the meter must never consume the accumulated time."""
        meter = CostMeter(1.0, ceiling_usd=100.0)
        meter.start()
        time.sleep(0.05)
        first = meter.spent_usd
        for _ in range(5):
            meter.spent_usd
            meter.ready_seconds
            meter.remaining_usd
        total = meter.stop()
        self.assertIsNotNone(first)
        self.assertGreaterEqual(total, first)
        self.assertGreaterEqual(total, 0.04)

    def test_ceiling_trips_after_spending(self) -> None:
        meter = CostMeter(1000.0, ceiling_usd=0.01)
        meter.start()
        time.sleep(0.02)
        with self.assertRaises(BudgetExceededError):
            meter.check()

    def test_unknown_rate_never_raises(self) -> None:
        meter = CostMeter(None, ceiling_usd=5.0)
        meter.start()
        time.sleep(0.01)
        self.assertIsNone(meter.spent_usd)
        meter.check()
        self.assertGreater(meter.ready_seconds, 0.0)

    def test_stop_freezes_accumulated_time(self) -> None:
        meter = CostMeter(1.0, ceiling_usd=100.0)
        meter.start()
        time.sleep(0.02)
        frozen = meter.stop()
        time.sleep(0.05)
        self.assertAlmostEqual(meter.ready_seconds, frozen, delta=0.001)

    def test_remaining_usd_reflects_ceiling(self) -> None:
        meter = CostMeter(1.0, ceiling_usd=5.0)
        meter.start()
        meter.stop()
        remaining = meter.remaining_usd
        self.assertIsNotNone(remaining)
        self.assertLessEqual(remaining, 5.0)


class RecorderDownloadErrorTest(unittest.TestCase):
    def test_clip_timeout_is_translated_and_partial_file_removed(self) -> None:
        async def timeout_download(_path: Path) -> None:
            raise TimeoutError

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "toma.mp4"
            partial = destination.with_name(destination.name + ".part")
            partial.write_bytes(b"incompleto")

            with self.assertRaisesRegex(ReactorSessionError, "Reactor tardó demasiado"):
                asyncio.run(SessionRecorder._download(timeout_download, destination))

            self.assertFalse(partial.exists())
            self.assertFalse(destination.exists())


class LiveSessionsTest(unittest.TestCase):
    @staticmethod
    def make_sequence_opener(payloads: dict[str, dict]):
        requests: list = []

        def opener(request, timeout=None):
            requests.append(request)
            path = request.full_url.replace("https://api.reactor.inc", "").split("?")[0]
            return FakeResponse(json.dumps(payloads[path]).encode("utf-8"))

        return opener, requests

    def test_lists_active_sessions_after_looking_up_the_account(self) -> None:
        opener, requests = self.make_sequence_opener(
            {
                "/me": {"account_id": "cuenta-1"},
                "/accounts/cuenta-1/sessions": {
                    "sessions": [
                        {
                            "session_id": "s-1",
                            "model": {"name": "reactor/longlive-v2"},
                            "state": "ACTIVE",
                            "created_at": "2026-12-05T01:00:00Z",
                            "updated_at": "2026-12-05T01:00:09Z",
                        },
                        {"id": "s-2", "model": "reactor/fast-h3-omni", "state": "WAITING"},
                        {"sin_identificador": True},
                    ]
                },
            }
        )
        sessions = list_active_sessions(FAKE_KEY, urlopen_func=opener)

        self.assertEqual([item["session_id"] for item in sessions], ["s-1", "s-2"])
        self.assertEqual(sessions[0]["model"], "reactor/longlive-v2")
        self.assertEqual(sessions[1]["model"], "reactor/fast-h3-omni")
        self.assertEqual(sessions[0]["state"], "ACTIVE")
        self.assertIn("status=active", requests[1].full_url)
        self.assertEqual(headers_of(requests[0])["authorization"], f"Bearer {FAKE_KEY}")
        self.assertEqual(headers_of(requests[1])["authorization"], f"Bearer {FAKE_KEY}")

    def test_missing_account_id_is_a_client_error(self) -> None:
        opener, _requests = self.make_sequence_opener({"/me": {"sin_cuenta": True}})
        with self.assertRaises(ReactorClientError):
            list_active_sessions(FAKE_KEY, urlopen_func=opener)

    def test_empty_key_is_rejected_before_any_request(self) -> None:
        opener, requests = self.make_sequence_opener({})
        with self.assertRaises(ReactorAuthError):
            list_active_sessions("  ", urlopen_func=opener)
        self.assertEqual(requests, [])


if __name__ == "__main__":
    unittest.main()
