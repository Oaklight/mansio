"""Minimal OpenAI-compatible HTTPS client for Rosetta model calls.

Supports an optional curl-style ``connect_to`` TLS tunnel
(``HOST:PORT:DEST_HOST:DEST_PORT``) so lambda10 can reach Rosetta through its
existing loopback forward while keeping the target SNI and certificate check.
API keys are passed in memory only and are never logged or serialized.
"""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
from urllib.parse import urlsplit


class _TunnelHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that dials a local tunnel while keeping target SNI."""

    def __init__(
        self,
        host: str,
        port: int,
        dest_host: str,
        dest_port: int,
        timeout_s: float,
    ) -> None:
        super().__init__(
            host, port, timeout=timeout_s, context=ssl.create_default_context()
        )
        self._dest = (dest_host, dest_port)

    def connect(self) -> None:
        raw = socket.create_connection(self._dest, self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _resolve_connect_to(api_base: str, connect_to: str) -> tuple[str, int] | None:
    parsed = urlsplit(api_base)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not connect_to:
        return None
    parts = connect_to.split(":")
    if len(parts) != 4:
        raise ValueError(f"invalid connect_to {connect_to!r}")
    target_host, target_port, dest_host, dest_port = parts
    if target_host != host or int(target_port) != port:
        return None
    return dest_host, int(dest_port)


class ModelHTTPClient:
    """Sequential HTTP client for one API base and key; never logs the key."""

    def __init__(
        self,
        *,
        api_base: str,
        connect_to: str,
        api_key: str,
        default_timeout_s: float = 30.0,
    ) -> None:
        self.api_base = api_base.rstrip("/")
        self.connect_to = connect_to
        self._api_key = api_key
        self.default_timeout_s = default_timeout_s
        parsed = urlsplit(self.api_base)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError(f"unsupported api base: {api_base!r}")
        self._host = parsed.hostname
        self._port = parsed.port or 443
        self._base_path = parsed.path.rstrip("/")

    def _connection(self, timeout_s: float) -> http.client.HTTPSConnection:
        tunnel = _resolve_connect_to(self.api_base, self.connect_to)
        if tunnel is None:
            return http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=timeout_s,
                context=ssl.create_default_context(),
            )
        dest_host, dest_port = tunnel
        return _TunnelHTTPSConnection(
            self._host, self._port, dest_host, dest_port, timeout_s
        )

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict:
        """Perform one request and return status/body/latency without raising."""
        timeout = self.default_timeout_s if timeout_s is None else timeout_s
        body_bytes = (
            json.dumps(payload).encode("utf-8") if payload is not None else None
        )
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        if body_bytes is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body_bytes))
        started = time.perf_counter_ns()
        try:
            conn = self._connection(timeout)
            try:
                conn.request(
                    method, self._base_path + path, body=body_bytes, headers=headers
                )
                response = conn.getresponse()
                status = int(response.status)
                text = response.read().decode("utf-8", errors="replace")
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            elapsed_ms = round((time.perf_counter_ns() - started) / 1_000_000.0, 4)
            return {
                "ok": False,
                "http_status": None,
                "latency_ms": elapsed_ms,
                "error_type": type(exc).__name__,
                "error": str(exc)[:300],
                "raw": "",
            }
        elapsed_ms = round((time.perf_counter_ns() - started) / 1_000_000.0, 4)
        parsed = None
        parse_error = None
        try:
            parsed = json.loads(text) if text else None
        except json.JSONDecodeError as exc:
            parse_error = f"{exc}: {text[:160]}"
        return {
            "ok": 200 <= status < 300,
            "http_status": status,
            "latency_ms": elapsed_ms,
            "error_type": None if 200 <= status < 300 else "HTTPStatus",
            "error": None if 200 <= status < 300 else text[:300],
            "parsed": parsed,
            "raw": text[:4000],
            "parse_error": parse_error,
        }

    def list_models(self, *, timeout_s: float | None = None) -> dict:
        """GET /v1/models and return status/parsed/latency."""
        return self.request_json("GET", "/v1/models", timeout_s=timeout_s)

    def chat_completion(self, payload: dict, *, timeout_s: float | None = None) -> dict:
        """POST /v1/chat/completions."""
        return self.request_json(
            "POST", "/v1/chat/completions", payload, timeout_s=timeout_s
        )
