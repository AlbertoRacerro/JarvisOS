"""Hash-pinned, typed access to the user's local FreeCAD add-on."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

from app.modules.bluecad.freecad_relay import ALLOWED_ERROR_CODES, sanitize_spreadsheet_error_details

FREECAD_ALLOWLIST = (
    "ping",
    "list_documents",
    "get_objects",
    "get_object",
    "edit_object",
    "list_spreadsheets",
    "get_spreadsheet_params",
    "set_spreadsheet_params",
)
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_RELAY = Path(__file__).with_name("freecad_relay.py")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_WIN_RELAY_PATH = re.compile(r"^(?:[A-Za-z]:\\|\\\\wsl(?:\.localhost|\$)\\)")
_WIN_FORBIDDEN = re.compile(r'[\x00-\x1f"<>|*?&%^]')


class FreecadBridgeError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 409,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.details: dict[str, Any] = details if isinstance(details, dict) else {}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _configured_runtime() -> tuple[Path | None, str, str | None]:
    raw_path = os.environ.get("JARVISOS_FREECAD_PYTHON_PATH")
    expected = os.environ.get("JARVISOS_FREECAD_PYTHON_SHA256", "").lower()
    if not raw_path:
        return None, expected, "FREECAD_BRIDGE_UNAVAILABLE"
    path = Path(raw_path).expanduser()
    if not path.is_file():
        return path, expected, "FREECAD_BRIDGE_UNAVAILABLE"
    if _DIGEST_RE.fullmatch(expected) is None:
        return path, expected, "FREECAD_BRIDGE_DIGEST_UNCONFIGURED"
    try:
        actual = _sha256(path)
    except OSError:
        return path, expected, "FREECAD_BRIDGE_UNAVAILABLE"
    if actual != expected:
        return path, expected, "FREECAD_BRIDGE_DIGEST_MISMATCH"
    return path, expected, None


def _relay_path(executable: Path) -> str:
    if executable.suffix.lower() == ".exe" and str(executable).lower().startswith("/mnt/"):
        try:
            completed = subprocess.run(
                ["wslpath", "-w", str(_RELAY)], shell=False, timeout=10, capture_output=True, text=True
            )
        except (OSError, subprocess.TimeoutExpired):
            raise FreecadBridgeError("FREECAD_BRIDGE_UNAVAILABLE", "wslpath could not convert relay path.", 502) from None
        value = str(completed.stdout or "").strip()
        if completed.returncode != 0 or _WIN_RELAY_PATH.match(value) is None or _WIN_FORBIDDEN.search(value) is not None:
            raise FreecadBridgeError("FREECAD_BRIDGE_UNAVAILABLE", "wslpath returned an unusable relay path.", 502)
        return value
    return str(_RELAY)


def _token() -> tuple[str | None, str | None]:
    path = Path(os.environ.get("JARVISOS_FREECAD_MCP_TOKEN_FILE", "~/.config/jarvis/freecad_mcp_token")).expanduser()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
                return None, "FREECAD_MCP_TOKEN_UNSAFE"
            if info.st_size > 4096:
                return None, "FREECAD_MCP_TOKEN_UNSAFE"
            with os.fdopen(fd, "rb", closefd=False) as stream:
                value = stream.read(4097).decode("utf-8").strip()
        finally:
            os.close(fd)
        if len(value) > 4096:
            return None, "FREECAD_MCP_TOKEN_UNSAFE"
        if not value or any(ord(char) < 33 or ord(char) > 126 for char in value):
            return None, "FREECAD_MCP_TOKEN_MISSING"
        return value, None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, "FREECAD_MCP_TOKEN_UNSAFE"
        return None, "FREECAD_MCP_TOKEN_MISSING"
    except UnicodeError:
        return None, "FREECAD_MCP_TOKEN_MISSING"


def _validate_identifier(value: Any) -> None:
    if not isinstance(value, str) or len(value) > 128 or _IDENTIFIER.fullmatch(value) is None:
        raise FreecadBridgeError("FREECAD_INVALID_IDENTIFIER", "Nome FreeCAD non valido.", 400)


def validate_spreadsheet_expression(value: Any) -> str:
    """Validate a FreeCAD spreadsheet parameter expression against injection and cross-doc links."""
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise FreecadBridgeError(
            "FREECAD_INVALID_EXPRESSION",
            "Espressione non valida: usa una stringa non vuota fino a 256 caratteri.",
            400,
        )
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise FreecadBridgeError(
            "FREECAD_INVALID_EXPRESSION",
            "Espressione non valida: i caratteri di controllo e le nuove righe non sono consentiti.",
            400,
        )
    if value.lstrip().startswith("'"):
        raise FreecadBridgeError(
            "FREECAD_INVALID_EXPRESSION",
            "Espressione non valida: il prefisso apice singolo non è consentito.",
            400,
        )
    if "#" in value or "<<" in value or ">>" in value:
        raise FreecadBridgeError(
            "FREECAD_CROSS_DOCUMENT_REFUSED",
            "I riferimenti tra documenti FreeCAD (# o <<...>>) non sono consentiti.",
            400,
        )
    return value


def validate_spreadsheet_edits(edits: Any, *, require_expected: bool) -> list[dict[str, str]]:
    """Validate a batch of FreeCAD spreadsheet alias edits (1..50, unique aliases)."""
    if not isinstance(edits, list) or not (1 <= len(edits) <= 50):
        raise FreecadBridgeError(
            "FREECAD_INVALID_EDIT",
            "Specifica tra 1 e 50 modifiche di parametri.",
            400,
        )
    expected_keys = {"alias", "expected_expression", "expression"} if require_expected else {"alias", "expression"}
    seen_aliases: set[str] = set()
    cleaned: list[dict[str, str]] = []
    for item in edits:
        if not isinstance(item, dict) or set(item) != expected_keys:
            raise FreecadBridgeError("FREECAD_INVALID_EDIT", "Formato modifica parametro non valido.", 400)
        alias = item["alias"]
        _validate_identifier(alias)
        if alias in seen_aliases:
            raise FreecadBridgeError("FREECAD_INVALID_EDIT", f"Alias duplicato nel batch: {alias}.", 400)
        seen_aliases.add(alias)
        expr = validate_spreadsheet_expression(item["expression"])
        if require_expected:
            expected = item["expected_expression"]
            if (
                not isinstance(expected, str)
                or len(expected) > 1024
                or any(ord(char) < 32 or ord(char) == 127 for char in expected)
            ):
                raise FreecadBridgeError(
                    "FREECAD_INVALID_EXPRESSION",
                    "Espressione attesa non valida.",
                    400,
                )
            cleaned.append({"alias": alias, "expected_expression": expected, "expression": expr})
        else:
            cleaned.append({"alias": alias, "expression": expr})
    return cleaned


_ERROR_RESPONSES: dict[str, tuple[str, int]] = {
    "FREECAD_ADDON_NOT_RUNNING": ("L'add-on MCP Bridge è spento: attiva MCP On in FreeCAD e riprova.", 503),
    "FREECAD_MCP_UNAUTHORIZED": ("Il token MCP non è stato accettato da FreeCAD.", 401),
    "FREECAD_MCP_DECLINED": ("Lo script Jarvis è stato rifiutato in FreeCAD.", 409),
    "FREECAD_MCP_PENDING": (
        "Lo script Jarvis attende ancora conferma in FreeCAD: se lo confermi ora non modificherà il documento.",
        504,
    ),
    "FREECAD_STALE_PREVIEW": ("Il valore in FreeCAD è cambiato dopo l'anteprima: rifai l'anteprima.", 409),
    "FREECAD_EDIT_EXPIRED": (
        "La conferma in FreeCAD è arrivata troppo tardi: il documento non è stato modificato.",
        409,
    ),
    "FREECAD_ROLLBACK_FAILED": ("FreeCAD non ha confermato il ripristino del valore precedente.", 502),
    "FREECAD_DOCUMENT_NOT_FOUND": ("Documento FreeCAD non trovato.", 404),
    "FREECAD_SHEET_NOT_FOUND": ("Foglio Spreadsheet FreeCAD non trovato nel documento.", 404),
    "FREECAD_ALIAS_NOT_FOUND": ("Alias parametro non trovato nel foglio FreeCAD.", 404),
    "FREECAD_INVALID_IDENTIFIER": ("Nome FreeCAD non valido.", 400),
    "FREECAD_INVALID_EDIT": ("Richiesta di modifica parametro non valida.", 400),
    "FREECAD_INVALID_EXPRESSION": ("Espressione parametro non valida.", 400),
    "FREECAD_CROSS_DOCUMENT_REFUSED": ("I riferimenti tra documenti FreeCAD (# o <<...>>) non sono consentiti.", 400),
    "FREECAD_PROPERTY_UNIT_MISMATCH": ("Il nuovo valore deve mantenere la stessa unità di misura.", 409),
    "FREECAD_CELL_EVAL_ERROR": ("Errore nella valutazione della cella nel foglio FreeCAD.", 409),
    "FREECAD_RECOMPUTE_FAILED": ("Il ricalcolo del documento FreeCAD non è riuscito.", 409),
}


def _property_info(obj: dict[str, Any], name: str) -> tuple[bool, Any, bool]:
    properties = obj.get("Properties", obj.get("properties", {}))
    if not isinstance(properties, dict) or name not in properties:
        return False, None, False
    entry = properties[name]
    if isinstance(entry, dict) and ("value" in entry or "Value" in entry):
        value = entry.get("value", entry.get("Value"))
        readonly = bool(entry.get("read_only", entry.get("readonly", entry.get("ReadOnly", False))))
        return True, value, readonly
    return True, entry, False


def _same_value(old: Any, new: Any) -> bool:
    if isinstance(old, bool):
        return isinstance(new, bool)
    if isinstance(old, (int, float)) and not isinstance(old, bool):
        return isinstance(new, (int, float)) and not isinstance(new, bool)
    return isinstance(old, str) and isinstance(new, str)


def _unit_suffix(value: str) -> str | None:
    match = re.search(r"\s([A-Za-z][A-Za-z0-9*/^.-]*)$", value)
    return match.group(1) if match else None


def validate_edit(obj: dict[str, Any], property_name: str, value: Any) -> Any:
    _validate_identifier(property_name)
    exists, old, readonly = _property_info(obj, property_name)
    if not exists:
        raise FreecadBridgeError("FREECAD_PROPERTY_NOT_FOUND", "La proprietà non esiste in questo oggetto.")
    if readonly:
        raise FreecadBridgeError("FREECAD_PROPERTY_READ_ONLY", "La proprietà è di sola lettura.")
    if not _same_value(old, value):
        raise FreecadBridgeError("FREECAD_PROPERTY_TYPE_MISMATCH", "Il nuovo valore deve essere dello stesso tipo di quello attuale.")
    if any(isinstance(item, float) and not math.isfinite(item) for item in (old, value)):
        raise FreecadBridgeError("FREECAD_INVALID_EDIT", "Il valore deve essere finito.", 400)
    if isinstance(old, str) and _unit_suffix(old) != _unit_suffix(value):
        raise FreecadBridgeError("FREECAD_PROPERTY_UNIT_MISMATCH", "Il nuovo valore deve mantenere la stessa unità di misura.")
    return old


class FreecadBridge:
    def __init__(self, timeout_s: float = 50.0) -> None:
        self.timeout_s = timeout_s

    def configuration(self) -> dict[str, Any]:
        path, _, reason = _configured_runtime()
        if reason is None:
            _, reason = _token()
        return {"configured": reason is None, "code": reason, "path": path}

    def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if method not in FREECAD_ALLOWLIST:
            raise FreecadBridgeError("FREECAD_METHOD_NOT_ALLOWED", "Operazione non consentita verso FreeCAD.", 400)
        params = params or {}
        for key in ("doc_name", "obj_name", "property", "sheet_name"):
            if key in params:
                _validate_identifier(params[key])
        if method == "set_spreadsheet_params":
            validate_spreadsheet_edits(params.get("edits"), require_expected=True)
            snapshot_digest = params.get("snapshot_digest")
            if snapshot_digest is not None and (
                not isinstance(snapshot_digest, str)
                or re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", snapshot_digest) is None
            ):
                raise FreecadBridgeError("FREECAD_INVALID_EDIT", "snapshot_digest non valido.", 400)
        executable, _, reason = _configured_runtime()
        if reason or executable is None:
            raise FreecadBridgeError(reason or "FREECAD_BRIDGE_UNAVAILABLE", "Il collegamento a FreeCAD non è configurato.")
        token, token_reason = _token()
        if token_reason or token is None:
            raise FreecadBridgeError(token_reason or "FREECAD_MCP_TOKEN_MISSING", "Token MCP FreeCAD non disponibile.")
        request = {"id": 1, "method": method, "params": params, "token": token}
        try:
            process = subprocess.Popen(
                [str(executable), _relay_path(executable)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                shell=False,
                text=True,
            )
            stdout, _ = process.communicate(json.dumps(request) + "\n", timeout=self.timeout_s)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            raise FreecadBridgeError("FREECAD_BRIDGE_TIMEOUT", "FreeCAD non ha risposto in tempo.", 504) from exc
        except OSError as exc:
            raise FreecadBridgeError("FREECAD_BRIDGE_UNAVAILABLE", "Il collegamento a FreeCAD non è partito.") from exc
        try:
            response = json.loads(stdout.splitlines()[0])
        except (IndexError, json.JSONDecodeError) as exc:
            raise FreecadBridgeError(
                "FREECAD_BRIDGE_PROTOCOL_ERROR", "Risposta non valida dal collegamento con FreeCAD.", 502
            ) from exc
        if response.get("ok") is not True:
            error = response.get("error") if isinstance(response.get("error"), dict) else {}
            raw_code = str(error.get("code") or "FREECAD_ADDON_ERROR")
            code = raw_code if raw_code in ALLOWED_ERROR_CODES else "FREECAD_BRIDGE_PROTOCOL_ERROR"
            details: dict[str, Any] = {}
            if (
                method == "set_spreadsheet_params"
                and code != "FREECAD_BRIDGE_PROTOCOL_ERROR"
                and isinstance(error.get("details"), dict)
            ):
                details = sanitize_spreadsheet_error_details(code, error["details"])
            if code in _ERROR_RESPONSES:
                message, status_code = _ERROR_RESPONSES[code]
                raise FreecadBridgeError(code, message, status_code, details=details)
            raise FreecadBridgeError(code, "FreeCAD ha rifiutato la richiesta.", 502, details=details)
        return response.get("result")

    def get_object(self, document: str, obj_name: str) -> dict[str, Any]:
        _validate_identifier(document)
        _validate_identifier(obj_name)
        result = self.request("get_object", {"doc_name": document, "obj_name": obj_name})
        if not isinstance(result, dict) or result.get("success") is False or not isinstance(result.get("Name"), str):
            raise FreecadBridgeError("FREECAD_OBJECT_NOT_FOUND", "Oggetto non trovato nel documento FreeCAD.", 404)
        return result

    def validate_edit(self, document: str, obj_name: str, property_name: str, value: Any) -> Any:
        return validate_edit(self.get_object(document, obj_name), property_name, value)


def validate_request(bridge: FreecadBridge, document: str, obj_name: str, property_name: str, value: Any) -> Any:
    if not document or not obj_name or not property_name:
        raise FreecadBridgeError("FREECAD_INVALID_EDIT", "Scegli documento, oggetto e proprietà.", 400)
    for name in (document, obj_name, property_name):
        _validate_identifier(name)
    return bridge.validate_edit(document, obj_name, property_name, value)
