#!/usr/bin/env python3
"""JarvisOS search query guard proxy (spec 353).

A stdlib HTTP proxy listening on 127.0.0.1 only that forwards allowed GET requests
to a loopback SearXNG instance (default 127.0.0.1:8888) and blocks queries that
violate egress boundaries or match pack sensitivity terms/groups.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import http.server
import json
import os
import re
import sys
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path and BACKEND_DIR.is_dir():
    sys.path.insert(0, str(BACKEND_DIR))

from app.core import packs, paths, vault  # noqa: E402
from app.modules.agents.hermes.ip_boundary import (  # noqa: E402
    check_sensitivity_floor,
    sanitize_text,
)
from app.modules.ai.search_guard_summary import REASON_MESSAGES_IT  # noqa: E402
from app.modules.consult.outgoing_query import is_asymmetric_band  # noqa: E402

DEFAULT_GUARD_PORT = 8889
DEFAULT_UPSTREAM_PORT = 8888
DEFAULT_HOST = "127.0.0.1"
MAX_UPSTREAM_BYTES = 4 * 1024 * 1024  # 4 MB response limit
MAX_REQUEST_TARGET = 8192
MAX_REQUEST_HEADERS = 16384
ALLOWED_PATHS = frozenset({"/search", "/healthz", "/config"})


def is_loopback(host: str) -> bool:
    """Only the specified IPv4 loopback interface is supported."""
    return host == DEFAULT_HOST


def pack_is_ready() -> bool:
    """Check that a configured pack loads without exposing its error or path."""
    pack_path = os.getenv(packs.PACK_PATH_ENV, "").strip()
    if not pack_path:
        return True
    try:
        packs._load.cache_clear()
        return bool(packs.load_packs())
    except Exception:  # noqa: BLE001 - any pack failure must fail closed
        return False


def vault_is_ready() -> bool:
    """True when no vault is configured or the configured vault loads (spec 376); re-read on each call."""
    try:
        vault._load.cache_clear()
        vault.load_vault()
        return True
    except Exception:  # noqa: BLE001 - a broken vault must fail closed
        return False


def matches_min_groups(
    query: str,
    groups: tuple[tuple[str, ...], ...] | list[list[str]],
    min_groups: int,
) -> bool:
    """Check if query matches at least min_groups of synonyms groups (case-insensitive)."""
    if not groups or min_groups <= 0:
        return False
    lowered = " ".join(query.lower().split())
    matched_count = 0
    for group in groups:
        if any(" ".join(term.lower().split()) in lowered for term in group if term.strip()):
            matched_count += 1
    return matched_count >= min_groups


_UNIT_PATTERN = r"[a-zA-Z°µ%][a-zA-Z°µ%0-9]*(?:/[a-zA-Z°µ%][a-zA-Z°µ%0-9]*)?"
_RANGE_RE_A = re.compile(
    rf"(?:(?<![\w.])|(?<=[Øø]))(-?\d+(?:\.\d+)?)\s*(?:-|–|—|\bto\b)\s*(-?\d+(?:\.\d+)?)\s*({_UNIT_PATTERN})",
    re.IGNORECASE,
)
_RANGE_RE_B = re.compile(
    rf"\b(?:between|from)\s+(-?\d+(?:\.\d+)?)\s*(?:and|to|-|–|—)\s*(-?\d+(?:\.\d+)?)\s*({_UNIT_PATTERN})",
    re.IGNORECASE,
)
_RANGE_RE_C = re.compile(
    rf"(?:(?<![\w.])|(?<=[Øø]))(-?\d+(?:\.\d+)?)\s*({_UNIT_PATTERN})\s*(?:-|–|—|\bto\b)\s*(-?\d+(?:\.\d+)?)\s*({_UNIT_PATTERN})",
    re.IGNORECASE,
)
_DIM_RE = re.compile(
    rf"(?:(?<![\w.])|(?<=[Øø]))(\d+(?:\.\d+)?)\s*({_UNIT_PATTERN})",
    re.IGNORECASE,
)


def _normalize_unit(unit: str) -> str:
    u = unit.strip().lower()
    return "um" if u == "µm" else u


def _mask_generic_ranges(text: str) -> str:
    """Mask out generic ranges (> 20% relative width) and valid asymmetric widened bands."""
    masked = list(text)

    def mask_span(start: int, end: int, v1_str: str, v2_str: str, unit: str) -> None:
        try:
            v1 = float(v1_str)
            v2 = float(v2_str)
            low = min(v1, v2)
            high = max(v1, v2)
            if (
                (low > 0 and (high - low) / low > 0.20)
                or (high < 0 and (abs(low) - abs(high)) / abs(high) > 0.20)
                or is_asymmetric_band(low, high, unit)
            ):
                for idx in range(start, end):
                    masked[idx] = " "
        except (ValueError, ZeroDivisionError):
            pass

    for m in _RANGE_RE_B.finditer(text):
        mask_span(m.start(), m.end(), m.group(1), m.group(2), m.group(3))

    for m in _RANGE_RE_C.finditer(text):
        if _normalize_unit(m.group(2)) == _normalize_unit(m.group(4)):
            mask_span(m.start(), m.end(), m.group(1), m.group(3), m.group(4))

    for m in _RANGE_RE_A.finditer(text):
        mask_span(m.start(), m.end(), m.group(1), m.group(2), m.group(3))

    return "".join(masked)


def _matches_exact_combination(
    lowered_query: str,
    combinations: tuple[tuple[str, ...], ...],
) -> int | None:
    """Check if query matches ALL terms in any single protected combination."""
    for idx, combination in enumerate(combinations):
        if not combination:
            continue
        if all(" ".join(term.lower().split()) in lowered_query for term in combination if term.strip()):
            return idx
    return None


def _matches_protected_dimension(
    query: str,
    guard_cfg: packs.SearchGuardConfig,
) -> int | None:
    """Check if query mentions an exact protected dimension within tolerance alongside a context group."""
    if not guard_cfg.protected_dimensions:
        return None

    lowered = " ".join(query.lower().split())

    if guard_cfg.groups:
        has_context = any(
            any(" ".join(term.lower().split()) in lowered for term in group if term.strip())
            for group in guard_cfg.groups
        )
        if not has_context:
            return None

    searchable_text = _mask_generic_ranges(query) if guard_cfg.allow_generic_ranges else query

    for m in _DIM_RE.finditer(searchable_text):
        try:
            val = float(m.group(1))
            unit = _normalize_unit(m.group(2))
        except (ValueError, IndexError):
            continue

        for idx, dim in enumerate(guard_cfg.protected_dimensions):
            if _normalize_unit(dim.unit) == unit:
                min_val = dim.value * (1.0 - dim.tolerance_rel) - 1e-9
                max_val = dim.value * (1.0 + dim.tolerance_rel) + 1e-9
                if min_val <= val <= max_val:
                    return idx

    return None


def evaluate_query(query: str) -> tuple[bool, str, int | None]:
    """Evaluate whether a search query is allowed or blocked.

    Returns (allowed, reason_code, rule_index).
    """
    if not pack_is_ready():
        return False, "pack_load_error", None
    if not vault_is_ready():
        return False, "vault_load_error", None
    try:
        normalized = " ".join(query.split())
        if packs.mentions_pack_term(normalized):
            return False, "pack_term", None

        for pack in packs.load_packs():
            guard_cfg = pack.search_guard
            if guard_cfg.exact_combinations or guard_cfg.protected_dimensions:
                comb_idx = _matches_exact_combination(normalized.lower(), guard_cfg.exact_combinations)
                if comb_idx is not None:
                    return False, "exact_combination", comb_idx

                dim_idx = _matches_protected_dimension(normalized, guard_cfg)
                if dim_idx is not None:
                    return False, "protected_dimension", dim_idx
            elif matches_min_groups(normalized, guard_cfg.groups, guard_cfg.min_groups):
                return False, "guard_groups", None

        vault_dimensions = vault.vault_protected_dimensions()
        if vault_dimensions:
            merged = packs.search_guard()
            vault_cfg = packs.SearchGuardConfig(groups=merged.groups, protected_dimensions=vault_dimensions,
                                                allow_generic_ranges=merged.allow_generic_ranges)
            dim_idx = _matches_protected_dimension(normalized, vault_cfg)
            if dim_idx is not None:
                return False, "protected_dimension", dim_idx

        if sanitize_text(query) != query:
            return False, "sanitized_diff", None
        if check_sensitivity_floor(query) in {"S2", "S3", "S4"}:
            return False, "sensitivity_floor", None
    except Exception:  # noqa: BLE001 - any guard failure must fail closed
        return False, "guard_error", None

    return True, "ok", None


def resolve_log_file() -> Path:
    return paths.build_paths().search_guard_log_file


def log_query(
    query: str,
    status: str,
    log_file: Path | None = None,
    *,
    reason_code: str = "ok",
    reason_it: str | None = None,
    rule_index: int | None = None,
) -> bool:
    """Log one structured JSONL line per query: ts, status, sha256_prefix, reason_code, reason_it, optional rule_index.
    Never query text or pack literals."""
    try:
        target_path = log_file or resolve_log_file()
        target_path.parent.mkdir(parents=True, exist_ok=True)
        now_ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        sha_prefix = hashlib.sha256(query.encode("utf-8", errors="replace")).hexdigest()[:16]
        entry: dict[str, Any] = {
            "ts": now_ts,
            "status": status,
            "sha256_prefix": sha_prefix,
            "reason_code": reason_code,
            "reason_it": reason_it or REASON_MESSAGES_IT.get(reason_code, "Consentito" if status == "ok" else reason_code),
        }
        if rule_index is not None:
            entry["rule_index"] = rule_index
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with open(target_path, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
        return True
    except Exception:  # noqa: BLE001 - a logging failure must prevent egress
        return False


class SearchGuardHandler(http.server.BaseHTTPRequestHandler):
    """Proxy handler restricting allowed endpoints and blocking sensitive queries."""

    server: SearchGuardServer

    def log_message(self, format: str, *args: Any) -> None:
        # Override to suppress stderr logging that might print query parameters
        pass

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        # The base handler can echo a malformed request line, including a query.
        body = b"Request rejected"
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            return

    def send_error_502(self, detail: str = "bad gateway") -> None:
        body = json.dumps({"error": "bad_gateway", "detail": detail}).encode("utf-8")
        self.send_response(502)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self) -> None:
        if len(self.path) > MAX_REQUEST_TARGET or len(self.headers.as_bytes()) > MAX_REQUEST_HEADERS:
            self.send_error_502("request too large")
            return
        parsed = urllib.parse.urlsplit(self.path)
        path_only = parsed.path

        if parsed.scheme or parsed.netloc or parsed.fragment or path_only not in ALLOWED_PATHS:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "9")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(b"Not Found")
            except OSError:
                pass
            return

        if path_only == "/healthz":
            if not pack_is_ready():
                body = b'{"status":"not_ready","error":"pack_load_failed"}'
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass
                return
            if parsed.query:
                self.send_error_502("unexpected query parameters")
                return
            self._forward_to_upstream()
            return

        if path_only == "/config":
            if parsed.query:
                self.send_error_502("unexpected query parameters")
                return
            self._forward_to_upstream()
            return

        if path_only == "/search":
            try:
                query_params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True, max_num_fields=64)
            except ValueError:
                query_params = {}
            query_values = query_params.get("q", [])
            query_text = query_values[0] if len(query_values) == 1 else ""
            fmt = query_params.get("format", [""])[0].lower()
            valid_query = (len(query_values) == 1 and bool(query_text)
                           and "query" not in query_params and len(query_params.get("format", [])) <= 1
                           and all(32 <= ord(char) < 127 or ord(char) >= 160
                                   for values in query_params.values() for value in values for char in value))
            if valid_query:
                # Evaluate every parameter value, not only q: the whole request is forwarded upstream.
                from app.modules.consult.zone_c_guard import evaluate_zone_c_request

                query_to_eval = " ".join(value for values in query_params.values() for value in values)
                decision = evaluate_zone_c_request("web_search", query_to_eval)
                allowed, reason_code, rule_index = decision.allowed, decision.reason_code, decision.rule_index
            else:
                allowed, reason_code, rule_index = False, "invalid_query", None

            status_str = "ok" if allowed else "blocked"
            reason_it = REASON_MESSAGES_IT.get(reason_code, reason_code)

            if not log_query(
                query_text,
                status_str,
                self.server.log_file,
                reason_code=reason_code,
                reason_it=reason_it,
                rule_index=rule_index,
            ):
                self.send_error_502("query log unavailable")
                return

            if not allowed:
                if fmt == "json":
                    body = b'{"results":[]}'
                    content_type = "application/json; charset=utf-8"
                else:
                    body = (
                        b"<!DOCTYPE html>\n"
                        b"<html>\n"
                        b"<head><title>Search Results</title></head>\n"
                        b"<body>\n"
                        b'<div id="results"></div>\n'
                        b"</body>\n"
                        b"</html>\n"
                    )
                    content_type = "text/html; charset=utf-8"

                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass
                return

            self._forward_to_upstream()

    def do_POST(self) -> None:
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_PUT(self) -> None:
        self.do_POST()

    def do_DELETE(self) -> None:
        self.do_POST()

    def do_HEAD(self) -> None:
        self.do_POST()

    def _forward_to_upstream(self) -> None:
        conn = http.client.HTTPConnection(
            self.server.upstream_host,
            self.server.upstream_port,
            timeout=10.0,
        )
        try:
            conn.request("GET", self.path, headers={"Connection": "close", "Accept-Encoding": "identity"})
            resp = conn.getresponse()

            # Redirects from upstream are not followed
            if 300 <= resp.status < 400:
                self.send_error_502("upstream redirect not followed")
                conn.close()
                return

            # Response body is bounded
            body = resp.read(MAX_UPSTREAM_BYTES + 1)
            if len(body) > MAX_UPSTREAM_BYTES:
                self.send_error_502("upstream response exceeded size limit")
                conn.close()
                return

            # Upstream server errors -> 502
            if resp.status >= 500:
                self.send_error_502(f"upstream returned status {resp.status}")
                conn.close()
                return

            self.send_response(resp.status)
            for header_name, header_value in resp.getheaders():
                if header_name.lower() == "content-type":
                    media_type = header_value.split(";", 1)[0].strip().lower()
                    if media_type in {"application/json", "text/html", "text/plain", "application/xml", "text/xml"}:
                        self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (OSError, http.client.HTTPException, TimeoutError):
            self.send_error_502("upstream request failed")
        finally:
            conn.close()


class SearchGuardServer(http.server.ThreadingHTTPServer):
    """Threading HTTP server carrying upstream and log configuration."""

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[http.server.BaseHTTPRequestHandler],
        upstream_host: str = DEFAULT_HOST,
        upstream_port: int = DEFAULT_UPSTREAM_PORT,
        log_file: Path | None = None,
    ) -> None:
        if not is_loopback(server_address[0]):
            raise ValueError("Bind address must be loopback")
        if not is_loopback(upstream_host):
            raise ValueError("Upstream host must be loopback")
        super().__init__(server_address, RequestHandlerClass)
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.log_file = log_file


def create_server(
    bind_address: str = DEFAULT_HOST,
    port: int = DEFAULT_GUARD_PORT,
    upstream_host: str = DEFAULT_HOST,
    upstream_port: int = DEFAULT_UPSTREAM_PORT,
    log_file: Path | None = None,
) -> SearchGuardServer:
    """Create a configured SearchGuardServer instance."""
    return SearchGuardServer(
        (bind_address, port),
        SearchGuardHandler,
        upstream_host=upstream_host,
        upstream_port=upstream_port,
        log_file=log_file,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="JarvisOS search query guard proxy")
    parser.add_argument(
        "--bind",
        default=DEFAULT_HOST,
        help="Bind address (default 127.0.0.1, must be loopback)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("SEARCH_GUARD_PORT", str(DEFAULT_GUARD_PORT))),
        help="Port to listen on (default 8889)",
    )
    parser.add_argument(
        "--upstream-host",
        default=os.getenv("SEARCH_GUARD_UPSTREAM_HOST", DEFAULT_HOST),
        help="Upstream host (default 127.0.0.1, must be loopback)",
    )
    parser.add_argument(
        "--upstream-port",
        type=int,
        default=int(os.getenv("SEARCH_GUARD_UPSTREAM_PORT", str(DEFAULT_UPSTREAM_PORT))),
        help="Upstream port (default 8888)",
    )
    args = parser.parse_args()

    upstream_host = args.upstream_host
    upstream_port = args.upstream_port

    if not is_loopback(args.bind):
        sys.stderr.write("Refused: bind address must be loopback\n")
        return 2

    if not is_loopback(upstream_host):
        sys.stderr.write("Refused: upstream host must be loopback\n")
        return 2

    try:
        server = create_server(
            bind_address=args.bind,
            port=args.port,
            upstream_host=upstream_host,
            upstream_port=upstream_port,
        )
    except ValueError as exc:
        sys.stderr.write(f"Configuration error: {exc}\n")
        return 2

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
