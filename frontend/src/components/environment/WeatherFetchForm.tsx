import { useEffect, useState } from "react";

import { errorMessage, fetchWeatherProfile, listFetchSources } from "./api";
import type { FetchSource, Profile, Site } from "./types";
import NumericInput from "../ui/NumericInput";

type Props = {
  workspaceId: string;
  site: Site | null;
  disabled: boolean;
  onCreated: (profile: Profile) => void;
  onError: (message: string) => void;
};

function defaultDatesForSource(sourceId: string): { start: string; end: string } {
  if (sourceId === "pvgis_hourly") {
    return { start: "2023-06-01", end: "2023-06-07" };
  }
  const now = new Date();
  const end = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - 8));
  const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - 14));
  const fmt = (d: Date) => d.toISOString().slice(0, 10);
  return { start: fmt(start), end: fmt(end) };
}

export function WeatherFetchForm({ workspaceId, site, disabled, onCreated, onError }: Props) {
  const [sources, setSources] = useState<FetchSource[]>([]);
  const [source, setSource] = useState("pvgis_hourly");
  const initialDates = defaultDatesForSource("pvgis_hourly");
  const [startDate, setStartDate] = useState(initialDates.start);
  const [endDate, setEndDate] = useState(initialDates.end);
  const [datesTouched, setDatesTouched] = useState(false);
  const [latitude, setLatitude] = useState("");
  const [longitude, setLongitude] = useState("");
  const [name, setName] = useState("");
  const [fetching, setFetching] = useState(false);

  const handleSourceChange = (nextSource: string) => {
    setSource(nextSource);
    if (!datesTouched) {
      const next = defaultDatesForSource(nextSource);
      setStartDate(next.start);
      setEndDate(next.end);
    }
  };

  useEffect(() => {
    let cancelled = false;
    void listFetchSources(workspaceId)
      .then((items) => {
        if (cancelled) return;
        setSources(items);
        if (items.length && !items.some((item) => item.id === source)) {
          setSource(items[0].id);
        }
      })
      .catch(() => {
        if (!cancelled) setSources([]);
      });
    return () => { cancelled = true; };
  }, [workspaceId]);

  useEffect(() => {
    if (site) {
      setLatitude(String(site.latitude));
      setLongitude(String(site.longitude));
    }
  }, [site?.latitude, site?.longitude]);

  const selectedSource = sources.find((item) => item.id === source);

  const submit = async () => {
    const latNum = latitude.trim() ? Number(latitude) : undefined;
    const lonNum = longitude.trim() ? Number(longitude) : undefined;
    if ((latitude.trim() && !Number.isFinite(latNum)) || (longitude.trim() && !Number.isFinite(lonNum))) {
      onError("Enter finite latitude and longitude values.");
      return;
    }
    setFetching(true);
    onError("");
    try {
      const profile = await fetchWeatherProfile(workspaceId, {
        source,
        start_date: startDate,
        end_date: endDate,
        ...(latNum !== undefined ? { latitude: latNum } : {}),
        ...(lonNum !== undefined ? { longitude: lonNum } : {}),
        ...(name.trim() ? { name: name.trim() } : {}),
      });
      onCreated(profile);
    } catch (reason) {
      onError(errorMessage(reason));
    } finally {
      setFetching(false);
    }
  };

  return (
    <section className="environment-card">
      <h3>Fetch real weather</h3>
      <label>
        Source
        <select value={source} onChange={(event) => handleSourceChange(event.target.value)} disabled={disabled || fetching}>
          {sources.length ? (
            sources.map((item) => (
              <option key={item.id} value={item.id}>{item.label}</option>
            ))
          ) : (
            <>
              <option value="pvgis_hourly">PVGIS v5.3 hourly (solar + T2m + wind)</option>
              <option value="nasa_power_hourly">NASA POWER hourly (solar + weather)</option>
              <option value="noaa_oisst">NOAA OISST v2.1 daily (sea-surface temperature)</option>
              <option value="wavewatch3">NOAA NCEP WaveWatch III (wave height &amp; period)</option>
            </>
          )}
        </select>
      </label>
      {selectedSource && (
        <p className="environment-help">
          Channels: {selectedSource.channels.join(", ")} · Grid: {selectedSource.grid_step_deg.lat}° ×{" "}
          {selectedSource.grid_step_deg.lon}° · {selectedSource.license}
        </p>
      )}
      <div className="environment-form-row">
        <label>
          Latitude (°)
          <NumericInput
            min={-90}
            max={90}
            value={latitude}
            placeholder={site ? String(site.latitude) : "e.g. 43.3"}
            onValueChange={setLatitude}
            disabled={disabled || fetching}
          />
        </label>
        <label>
          Longitude (°)
          <NumericInput
            min={-180}
            max={180}
            value={longitude}
            placeholder={site ? String(site.longitude) : "e.g. 5.3"}
            onValueChange={setLongitude}
            disabled={disabled || fetching}
          />
        </label>
      </div>
      <div className="environment-form-row">
        <label>
          Start date (UTC)
          <input
            type="date"
            value={startDate}
            onChange={(event) => { setDatesTouched(true); setStartDate(event.target.value); }}
            disabled={disabled || fetching}
          />
        </label>
        <label>
          End date (UTC)
          <input
            type="date"
            value={endDate}
            onChange={(event) => { setDatesTouched(true); setEndDate(event.target.value); }}
            disabled={disabled || fetching}
          />
        </label>
      </div>
      <label>
        Profile name (optional)
        <input
          value={name}
          placeholder="Auto-named from source, grid cell, and dates"
          onChange={(event) => setName(event.target.value)}
          disabled={disabled || fetching}
        />
      </label>
      <button type="button" disabled={disabled || fetching} onClick={() => void submit()}>
        {fetching ? "Fetching…" : "Fetch weather"}
      </button>
    </section>
  );
}
