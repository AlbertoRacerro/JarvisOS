"""Deterministic public weather, irradiance, SST, and wave profile fetcher (Spec 482)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from app.modules.agents.hermes.paper_pdf_tool import (
    PinnedHTTPSHandler,
    _DenyRedirects,
    resolve_and_verify_host,
)
from app.modules.environment import profiles as svc
from app.modules.events.service import utc_now

PARSER_VERSION = "jarvis-environment-weather-fetch/1"
MAX_FETCH_BYTES = 20 * 1024 * 1024  # 20 MiB
FETCH_TIMEOUT_SECONDS = 30.0
_CHUNK_BYTES = 64 * 1024

ALLOWED_HOSTS: frozenset[str] = frozenset({
    "re.jrc.ec.europa.eu",
    "power.larc.nasa.gov",
    "coastwatch.pfeg.noaa.gov",
    "pae-paha.pacioos.hawaii.edu",
})

SOURCE_CATALOG: dict[str, dict[str, Any]] = {
    "pvgis_hourly": {
        "id": "pvgis_hourly",
        "label": "PVGIS v5.3 hourly (solar + T2m + wind)",
        "source_name": "JRC PVGIS",
        "source_version": "v5.3",
        "dataset": "SARAH-3 / ERA5 hourly",
        "license": "CC-BY-4.0 / European Commission",
        "host": "re.jrc.ec.europa.eu",
        "base_url": "https://re.jrc.ec.europa.eu/api/v5_3/seriescalc",
        "channels": ["ghi", "dni", "dhi", "air_temperature", "wind_speed"],
        "resolution_minutes": 60,
        "grid_step_deg": {"lat": 0.05, "lon": 0.05},
        "notes": "Coverage typically ends 2023; DNI derived from horizontal beam Gb(i)/sin(H_sun) for H_sun >= 2 deg.",
    },
    "nasa_power_hourly": {
        "id": "nasa_power_hourly",
        "label": "NASA POWER hourly (solar + weather)",
        "source_name": "NASA POWER",
        "source_version": "API v2 (hourly point)",
        "dataset": "MERRA-2 (0.5x0.625 deg) & CERES SYN1deg (1.0x1.0 deg solar)",
        "license": "Public domain (NASA)",
        "host": "power.larc.nasa.gov",
        "base_url": "https://power.larc.nasa.gov/api/temporal/hourly/point",
        "channels": ["ghi", "dni", "dhi", "air_temperature", "wind_speed", "cloud_cover"],
        "resolution_minutes": 60,
        "grid_step_deg": {"lat": 0.5, "lon": 0.625},
        "notes": "T2M/WS10M on 0.5x0.625 deg MERRA-2 grid; ALLSKY_SFC_SW_* and CLOUD_AMT natively 1.0x1.0 deg CERES.",
    },
    "noaa_oisst": {
        "id": "noaa_oisst",
        "label": "NOAA OISST v2.1 daily (sea-surface temperature)",
        "source_name": "NOAA CoastWatch ERDDAP",
        "source_version": "OISST v2.1",
        "dataset": "ncdcOisst21Agg_LonPM180",
        "license": "Public domain (NOAA)",
        "host": "coastwatch.pfeg.noaa.gov",
        "base_url": "https://coastwatch.pfeg.noaa.gov/erddap/griddap/ncdcOisst21Agg_LonPM180.csv",
        "channels": ["sea_temperature"],
        "resolution_minutes": 1440,
        "grid_step_deg": {"lat": 0.25, "lon": 0.25},
        "notes": "Daily native cadence (1440 min). Land cells return an error rather than synthetic values.",
    },
    "wavewatch3": {
        "id": "wavewatch3",
        "label": "NOAA NCEP WaveWatch III (wave height & period)",
        "source_name": "PacIOOS ERDDAP (NOAA NCEP)",
        "source_version": "WW3 Global",
        "dataset": "ww3_global",
        "license": "Public domain (NOAA NCEP)",
        "host": "pae-paha.pacioos.hawaii.edu",
        "base_url": "https://pae-paha.pacioos.hawaii.edu/erddap/griddap/ww3_global.csv",
        "channels": ["wave_height", "wave_period"],
        "resolution_minutes": 60,
        "grid_step_deg": {"lat": 0.5, "lon": 0.5},
        "notes": "Coverage from 2017-01-01; latitude [-77.5, 77.5]; 60 min when hourly (irregular/None if 3-hourly).",
    },
}

FetcherFn = Callable[[str], bytes]


class WeatherFetchError(svc.EnvironmentProfileError):
    """Domain error for weather fetch validation, transport, or parsing failures."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def list_fetch_sources() -> list[dict[str, Any]]:
    """Return static metadata for the four supported keyless public sources."""
    return [
        {
            "id": meta["id"],
            "label": meta["label"],
            "channels": list(meta["channels"]),
            "resolution_minutes": meta["resolution_minutes"],
            "grid_step_deg": dict(meta["grid_step_deg"]),
            "license": meta["license"],
            "notes": meta["notes"],
        }
        for meta in SOURCE_CATALOG.values()
    ]


def _validate_source(source: str) -> dict[str, Any]:
    if not isinstance(source, str) or not source.strip():
        raise WeatherFetchError("A weather data source id is required.")
    normalized = source.strip().lower()
    if "open-meteo" in normalized or "open_meteo" in normalized or normalized == "openmeteo":
        raise WeatherFetchError(
            "Open-Meteo is excluded because its free tier is non-commercial. "
            f"Choose one of: {', '.join(SOURCE_CATALOG)}."
        )
    if normalized not in SOURCE_CATALOG:
        raise WeatherFetchError(
            f"Unsupported weather source {source!r}. Supported sources: {', '.join(SOURCE_CATALOG)}."
        )
    return SOURCE_CATALOG[normalized]


def _validate_coords(latitude: Any, longitude: Any) -> tuple[float, float]:
    if isinstance(latitude, bool) or not isinstance(latitude, (int, float)) or not math.isfinite(latitude):
        raise WeatherFetchError("latitude must be a finite number in [-90, 90].")
    if isinstance(longitude, bool) or not isinstance(longitude, (int, float)) or not math.isfinite(longitude):
        raise WeatherFetchError("longitude must be a finite number in [-180, 180].")
    lat = float(latitude)
    lon = float(longitude)
    if not -90.0 <= lat <= 90.0:
        raise WeatherFetchError("latitude must be in [-90, 90].")
    if not -180.0 <= lon <= 180.0:
        raise WeatherFetchError("longitude must be in [-180, 180].")
    return lat, lon


def round_to_source_grid(source: str, latitude: float, longitude: float) -> dict[str, Any]:
    """Round coordinates to the source's native grid before constructing an outbound request."""
    meta = _validate_source(source)
    lat, lon = _validate_coords(latitude, longitude)
    sid = meta["id"]

    if sid == "pvgis_hourly":
        step_lat, step_lon = 0.05, 0.05
        rlat = round(max(-90.0, min(90.0, round(lat / step_lat) * step_lat)), 6)
        rlon = round(max(-180.0, min(180.0, round(lon / step_lon) * step_lon)), 6)
        cell_id = f"{rlat:.2f},{rlon:.2f}"
    elif sid == "nasa_power_hourly":
        step_lat, step_lon = 0.5, 0.625
        rlat = round(max(-90.0, min(90.0, round(lat / step_lat) * step_lat)), 6)
        rlon = round(max(-180.0, min(180.0, round(lon / step_lon) * step_lon)), 6)
        cell_id = f"{rlat:.3f},{rlon:.3f}"
    elif sid == "noaa_oisst":
        step_lat, step_lon = 0.25, 0.25
        k_lat = round((lat + 89.875) / step_lat)
        k_lon = round((lon + 179.875) / step_lon)
        rlat = round(max(-89.875, min(89.875, -89.875 + step_lat * k_lat)), 6)
        rlon = round(max(-179.875, min(179.875, -179.875 + step_lon * k_lon)), 6)
        cell_id = f"{rlat:.3f},{rlon:.3f}"
    elif sid == "wavewatch3":
        step_lat, step_lon = 0.5, 0.5
        if not -77.5 <= lat <= 77.5:
            raise WeatherFetchError(
                f"WaveWatch III latitude {lat} is outside the global model domain [-77.5, 77.5]."
            )
        rlat = round(max(-77.5, min(77.5, round(lat / step_lat) * step_lat)), 6)
        lon_360 = lon % 360.0
        rlon = round(max(0.0, min(359.5, round(lon_360 / step_lon) * step_lon)), 6)
        cell_id = f"{rlat:.2f},{rlon:.2f}"
    else:  # pragma: no cover
        raise WeatherFetchError(f"Unsupported weather source {source!r}.")

    return {
        "rounded_lat": rlat,
        "rounded_lon": rlon,
        "grid_step_lat_deg": step_lat,
        "grid_step_lon_deg": step_lon,
        "cell_id": cell_id,
    }


def _parse_date_range(start_date: str, end_date: str) -> tuple[date, date]:
    try:
        start = date.fromisoformat(str(start_date).strip())
        end = date.fromisoformat(str(end_date).strip())
    except ValueError as exc:
        raise WeatherFetchError("start_date and end_date must be valid ISO dates (YYYY-MM-DD).") from exc
    if start > end:
        raise WeatherFetchError("start_date must be on or before end_date.")
    span_seconds = (
        datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=UTC)
        - datetime(start.year, start.month, start.day, 0, 0, 0, tzinfo=UTC)
    ).total_seconds()
    if span_seconds > svc.MAX_SECONDS:
        raise WeatherFetchError("Date range span cannot exceed two years.")
    return start, end


def _http_fetch(url: str, *, fetcher: FetcherFn | None = None) -> bytes:
    parsed = urlsplit(url)
    hostname = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or hostname not in ALLOWED_HOSTS:
        raise WeatherFetchError(f"Blocked outbound request to disallowed host or scheme: {hostname!r}.")

    if fetcher is not None:
        raw = fetcher(url)
        if len(raw) > MAX_FETCH_BYTES:
            raise WeatherFetchError("Fetched response exceeds 20 MiB size limit.", status_code=413)
        return raw

    ok, ips = resolve_and_verify_host(hostname)
    if not ok or not ips:
        raise WeatherFetchError(
            f"DNS verification failed for {hostname!r}: host must resolve to a global public IP.",
            status_code=502,
        )

    opener = build_opener(
        ProxyHandler({}),
        _DenyRedirects(),
        PinnedHTTPSHandler(pinned_ip=ips[0], server_hostname=hostname),
    )
    req = Request(
        url,
        headers={
            "User-Agent": "JarvisOS-EnvironmentFetch/1.0",
            "Accept": "application/json, text/csv, */*",
        },
    )
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT_SECONDS) as resp:
            buf = bytearray()
            while True:
                chunk = resp.read(_CHUNK_BYTES)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_FETCH_BYTES:
                    raise WeatherFetchError("Fetched response exceeds 20 MiB size limit.", status_code=413)
            return bytes(buf)
    except WeatherFetchError:
        raise
    except HTTPError as exc:
        raise WeatherFetchError(f"Upstream weather source returned HTTP {exc.code}.", status_code=502) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise WeatherFetchError(f"Weather source request failed: {exc}", status_code=502) from exc


def _build_request(
    source: str, grid: dict[str, Any], start: date, end: date
) -> tuple[str, dict[str, Any]]:
    rlat = grid["rounded_lat"]
    rlon = grid["rounded_lon"]
    if source == "pvgis_hourly":
        params = {
            "lat": f"{rlat:.2f}",
            "lon": f"{rlon:.2f}",
            "startyear": str(start.year),
            "endyear": str(end.year),
            "angle": "0",
            "components": "1",
            "outputformat": "json",
        }
        return f"{SOURCE_CATALOG[source]['base_url']}?{urlencode(params)}", params

    if source == "nasa_power_hourly":
        params = {
            "parameters": "ALLSKY_SFC_SW_DWN,ALLSKY_SFC_SW_DNI,ALLSKY_SFC_SW_DIFF,T2M,WS10M,CLOUD_AMT",
            "community": "RE",
            "longitude": f"{rlon:.3f}",
            "latitude": f"{rlat:.3f}",
            "start": start.strftime("%Y%m%d"),
            "end": end.strftime("%Y%m%d"),
            "format": "JSON",
            "time-standard": "UTC",
        }
        return f"{SOURCE_CATALOG[source]['base_url']}?{urlencode(params)}", params

    if source == "noaa_oisst":
        t0 = f"{start.isoformat()}T00:00:00Z"
        t1 = f"{end.isoformat()}T23:59:59Z"
        query = f"sst[({t0}):1:({t1})][(0.0)][({rlat:.3f})][({rlon:.3f})]"
        params = {"query": query}
        return f"{SOURCE_CATALOG[source]['base_url']}?{quote(query, safe='()[]:.,-+T')}", params

    if source == "wavewatch3":
        t0 = f"{start.isoformat()}T00:00:00Z"
        t1 = f"{end.isoformat()}T23:59:59Z"
        span = f"[({t0}):1:({t1})][(0.0)][({rlat:.2f})][({rlon:.2f})]"
        query = f"Thgt{span},Tper{span}"
        params = {"query": query}
        return f"{SOURCE_CATALOG[source]['base_url']}?{quote(query, safe='()[]:.,-+T')}", params

    raise WeatherFetchError(f"Unsupported weather source {source!r}.")


def _hourly_or_none(stamps: list[str], expected_seconds: int) -> int | None:
    if len(stamps) < 2:
        return expected_seconds // 60
    parsed = [datetime.fromisoformat(s.replace("Z", "+00:00")) for s in stamps]
    if all(int((b - a).total_seconds()) == expected_seconds for a, b in zip(parsed, parsed[1:], strict=False)):
        return expected_seconds // 60
    return None


def _float_or_none(value: Any, *, sentinel: float | None = None) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() in {"nan", "null", "none", "na"}:
            return None
        value = float(stripped)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval):
        return None
    if sentinel is not None and fval == sentinel:
        return None
    return fval


def _parse_pvgis_hourly(raw: bytes, start: date, end: date) -> dict[str, Any]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WeatherFetchError(f"Invalid PVGIS JSON response: {exc}", status_code=422) from exc

    rows = (payload.get("outputs") or {}).get("hourly")
    if not isinstance(rows, list) or not rows:
        raise WeatherFetchError("PVGIS response contains no hourly records.", status_code=422)

    start_dt = datetime(start.year, start.month, start.day, 0, 0, 0, tzinfo=UTC)
    end_dt = datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=UTC)

    timestamps: list[str] = []
    ghi: list[float | None] = []
    dni: list[float | None] = []
    dhi: list[float | None] = []
    air_temp: list[float | None] = []
    wind_speed: list[float | None] = []
    minute_offsets: set[int] = set()
    missing_count = 0

    for row in rows:
        if not isinstance(row, dict) or "time" not in row:
            continue
        raw_time = str(row["time"]).strip()
        try:
            dt = datetime.strptime(raw_time, "%Y%m%d:%H%M").replace(tzinfo=UTC)
        except ValueError as exc:
            raise WeatherFetchError(f"Invalid PVGIS timestamp {raw_time!r}.", status_code=422) from exc
        if not start_dt <= dt <= end_dt:
            continue
        if dt.minute != 0:
            minute_offsets.add(dt.minute)
        timestamps.append(dt.isoformat(timespec="seconds").replace("+00:00", "Z"))

        gb = _float_or_none(row.get("Gb(i)"))
        gd = _float_or_none(row.get("Gd(i)"))
        gr = _float_or_none(row.get("Gr(i)"))
        h_sun = _float_or_none(row.get("H_sun"))
        t2m = _float_or_none(row.get("T2m"))
        ws10 = _float_or_none(row.get("WS10m"))

        ghi_val = (gb + gd + gr) if (gb is not None and gd is not None and gr is not None) else None
        dhi_val = gd
        if gb is None:
            dni_val = None
        elif gb == 0.0:
            dni_val = 0.0
        elif h_sun is not None and h_sun >= 2.0:
            dni_val = gb / math.sin(math.radians(h_sun))
        else:
            dni_val = None

        t_k = (t2m + 273.15) if t2m is not None else None
        for v in (ghi_val, dni_val, dhi_val, t_k, ws10):
            if v is None:
                missing_count += 1

        ghi.append(ghi_val)
        dni.append(dni_val)
        dhi.append(dhi_val)
        air_temp.append(t_k)
        wind_speed.append(ws10)

    if not timestamps:
        raise WeatherFetchError("PVGIS returned no records within the requested date range.", status_code=422)

    extra_prov: dict[str, Any] = {}
    if minute_offsets:
        offsets_sorted = sorted(minute_offsets)
        extra_prov["irradiance_time_offset"] = (
            f":{offsets_sorted[0]:02d}"
            if len(offsets_sorted) == 1
            else [f":{m:02d}" for m in offsets_sorted]
        )

    return {
        "timestamps": timestamps,
        "channels": {
            "ghi": ghi,
            "dni": dni,
            "dhi": dhi,
            "air_temperature": air_temp,
            "wind_speed": wind_speed,
        },
        "resolution_minutes": _hourly_or_none(timestamps, 3600),
        "missing_values_count": missing_count,
        "extra_provenance": extra_prov,
    }


def _parse_nasa_power_hourly(raw: bytes, start: date, end: date) -> dict[str, Any]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WeatherFetchError(f"Invalid NASA POWER JSON response: {exc}", status_code=422) from exc

    params = ((payload.get("properties") or {}).get("parameter")) or {}
    if not isinstance(params, dict) or not params:
        raise WeatherFetchError("NASA POWER response contains no parameter series.", status_code=422)

    all_keys: set[str] = set()
    for series in params.values():
        if isinstance(series, dict):
            all_keys.update(series.keys())
    if not all_keys:
        raise WeatherFetchError("NASA POWER response contains no hourly timestamps.", status_code=422)

    start_dt = datetime(start.year, start.month, start.day, 0, 0, 0, tzinfo=UTC)
    end_dt = datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=UTC)

    parsed_keys: list[tuple[datetime, str]] = []
    for key in sorted(all_keys):
        try:
            dt = datetime.strptime(key, "%Y%m%d%H").replace(tzinfo=UTC)
        except ValueError as exc:
            raise WeatherFetchError(f"Invalid NASA POWER timestamp key {key!r}.", status_code=422) from exc
        if start_dt <= dt <= end_dt:
            parsed_keys.append((dt, key))

    if not parsed_keys:
        raise WeatherFetchError("NASA POWER returned no records within the requested date range.", status_code=422)

    timestamps: list[str] = []
    ghi: list[float | None] = []
    dni: list[float | None] = []
    dhi: list[float | None] = []
    air_temp: list[float | None] = []
    wind_speed: list[float | None] = []
    cloud_cover: list[float | None] = []
    missing_count = 0

    s_ghi = params.get("ALLSKY_SFC_SW_DWN") or {}
    s_dni = params.get("ALLSKY_SFC_SW_DNI") or {}
    s_dhi = params.get("ALLSKY_SFC_SW_DIFF") or {}
    s_t2m = params.get("T2M") or {}
    s_ws10 = params.get("WS10M") or {}
    s_cloud = params.get("CLOUD_AMT") or {}

    for dt, key in parsed_keys:
        timestamps.append(dt.isoformat(timespec="seconds").replace("+00:00", "Z"))
        v_ghi = _float_or_none(s_ghi.get(key), sentinel=-999.0)
        v_dni = _float_or_none(s_dni.get(key), sentinel=-999.0)
        v_dhi = _float_or_none(s_dhi.get(key), sentinel=-999.0)
        v_t2m = _float_or_none(s_t2m.get(key), sentinel=-999.0)
        v_ws10 = _float_or_none(s_ws10.get(key), sentinel=-999.0)
        v_cloud = _float_or_none(s_cloud.get(key), sentinel=-999.0)

        t_k = (v_t2m + 273.15) if v_t2m is not None else None
        cloud_frac = (v_cloud / 100.0) if v_cloud is not None else None
        for val in (v_ghi, v_dni, v_dhi, t_k, v_ws10, cloud_frac):
            if val is None:
                missing_count += 1

        ghi.append(v_ghi)
        dni.append(v_dni)
        dhi.append(v_dhi)
        air_temp.append(t_k)
        wind_speed.append(v_ws10)
        cloud_cover.append(cloud_frac)

    return {
        "timestamps": timestamps,
        "channels": {
            "ghi": ghi,
            "dni": dni,
            "dhi": dhi,
            "air_temperature": air_temp,
            "wind_speed": wind_speed,
            "cloud_cover": cloud_cover,
        },
        "resolution_minutes": _hourly_or_none(timestamps, 3600),
        "missing_values_count": missing_count,
        "extra_provenance": {
            "solar_grid_note": "ALLSKY_SFC_SW_* and CLOUD_AMT are natively 1.0x1.0 deg CERES; T2M/WS10M are 0.5x0.625 deg MERRA-2.",
        },
    }


def _parse_erddap_csv(raw: bytes) -> tuple[list[str], list[list[str]]]:
    text = raw.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 3:
        raise WeatherFetchError("ERDDAP CSV response has no data rows (expected 2-row header + data).", status_code=422)
    header = [col.strip() for col in rows[0]]
    # Skip row 0 (column names) and row 1 (units).
    data_rows = [row for row in rows[2:] if row and any(cell.strip() for cell in row)]
    if not data_rows:
        raise WeatherFetchError("ERDDAP CSV response returned zero data rows.", status_code=422)
    return header, data_rows


def _parse_noaa_oisst(raw: bytes) -> dict[str, Any]:
    header, data_rows = _parse_erddap_csv(raw)
    try:
        idx_time = header.index("time")
        idx_sst = header.index("sst")
    except ValueError as exc:
        raise WeatherFetchError("NOAA OISST CSV missing expected 'time' or 'sst' columns.", status_code=422) from exc

    timestamps: list[str] = []
    sea_temp: list[float | None] = []
    missing_count = 0

    for row in data_rows:
        dt = datetime.fromisoformat(row[idx_time].strip().replace("Z", "+00:00")).astimezone(UTC)
        timestamps.append(dt.isoformat(timespec="seconds").replace("+00:00", "Z"))
        sst_c = _float_or_none(row[idx_sst])
        if sst_c is None:
            missing_count += 1
            sea_temp.append(None)
        else:
            sea_temp.append(sst_c + 273.15)

    if all(v is None for v in sea_temp):
        raise WeatherFetchError(
            "NOAA OISST returned only NaN values for this grid cell (likely a land cell or out-of-coverage date).",
            status_code=422,
        )

    return {
        "timestamps": timestamps,
        "channels": {"sea_temperature": sea_temp},
        "resolution_minutes": _hourly_or_none(timestamps, 86400),
        "missing_values_count": missing_count,
        "extra_provenance": {},
    }


def _parse_wavewatch3(raw: bytes) -> dict[str, Any]:
    header, data_rows = _parse_erddap_csv(raw)
    try:
        idx_time = header.index("time")
        idx_thgt = header.index("Thgt")
        idx_tper = header.index("Tper")
    except ValueError as exc:
        raise WeatherFetchError(
            "WaveWatch III CSV missing expected 'time', 'Thgt', or 'Tper' columns.", status_code=422
        ) from exc

    timestamps: list[str] = []
    wave_height: list[float | None] = []
    wave_period: list[float | None] = []
    missing_count = 0

    for row in data_rows:
        dt = datetime.fromisoformat(row[idx_time].strip().replace("Z", "+00:00")).astimezone(UTC)
        timestamps.append(dt.isoformat(timespec="seconds").replace("+00:00", "Z"))
        thgt = _float_or_none(row[idx_thgt])
        tper = _float_or_none(row[idx_tper])
        if thgt is None:
            missing_count += 1
        if tper is None:
            missing_count += 1
        wave_height.append(thgt)
        wave_period.append(tper)

    if all(v is None for v in wave_height) and all(v is None for v in wave_period):
        raise WeatherFetchError(
            "WaveWatch III returned no valid wave data (likely a land cell or out-of-coverage date).",
            status_code=422,
        )

    return {
        "timestamps": timestamps,
        "channels": {
            "wave_height": wave_height,
            "wave_period": wave_period,
        },
        "resolution_minutes": _hourly_or_none(timestamps, 3600),
        "missing_values_count": missing_count,
        "extra_provenance": {},
    }


def fetch_weather_profile(
    workspace_id: str,
    *,
    source: str,
    start_date: str,
    end_date: str,
    latitude: float | None = None,
    longitude: float | None = None,
    name: str | None = None,
    fetcher: FetcherFn | None = None,
) -> dict[str, Any]:
    """Fetch a real weather/ocean profile from an allowed public source and store it."""
    svc.require_workspace(workspace_id)
    meta = _validate_source(source)
    start, end = _parse_date_range(start_date, end_date)

    if latitude is None or longitude is None:
        site = svc.get_site(workspace_id)
        if site is None:
            raise WeatherFetchError(
                "Coordinates are required: supply latitude and longitude or save a workspace site first."
            )
        lat = float(site["latitude"]) if latitude is None else latitude
        lon = float(site["longitude"]) if longitude is None else longitude
    else:
        lat, lon = latitude, longitude

    grid = round_to_source_grid(meta["id"], lat, lon)
    url, request_params = _build_request(meta["id"], grid, start, end)
    raw = _http_fetch(url, fetcher=fetcher)
    raw_sha256 = hashlib.sha256(raw).hexdigest()

    sid = meta["id"]
    if sid == "pvgis_hourly":
        parsed = _parse_pvgis_hourly(raw, start, end)
    elif sid == "nasa_power_hourly":
        parsed = _parse_nasa_power_hourly(raw, start, end)
    elif sid == "noaa_oisst":
        parsed = _parse_noaa_oisst(raw)
    elif sid == "wavewatch3":
        parsed = _parse_wavewatch3(raw)
    else:  # pragma: no cover
        raise WeatherFetchError(f"Unsupported weather source {source!r}.")

    profile_name = (name or "").strip() or f"{meta['source_name']} ({grid['cell_id']}) · {start.isoformat()}..{end.isoformat()}"
    provenance: dict[str, Any] = {
        "kind": "fetch",
        "source": sid,
        "source_name": meta["source_name"],
        "source_version": meta["source_version"],
        "dataset": meta["dataset"],
        "license": meta["license"],
        "grid_cell": grid,
        "requested_coordinates": {"latitude": float(lat), "longitude": float(lon)},
        "date_range": {"start_date": start.isoformat(), "end_date": end.isoformat()},
        "downloaded_at": utc_now(),
        "request_params": request_params,
        "raw_sha256": raw_sha256,
        "parser": PARSER_VERSION,
        "missing_values_count": parsed["missing_values_count"],
        **parsed.get("extra_provenance", {}),
    }

    return svc.create_profile(
        workspace_id,
        name=profile_name[:200],
        timestamps=parsed["timestamps"],
        channels=parsed["channels"],
        resolution_minutes=parsed["resolution_minutes"],
        provenance=provenance,
    )
