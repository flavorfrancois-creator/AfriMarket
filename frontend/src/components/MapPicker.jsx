import React, { useEffect, useMemo, useRef, useState } from "react";
import { MapContainer, TileLayer, Marker, Popup, Polyline, useMap, useMapEvents } from "react-leaflet";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import iconUrl from "leaflet/dist/images/marker-icon.png";
import iconRetinaUrl from "leaflet/dist/images/marker-icon-2x.png";
import shadowUrl from "leaflet/dist/images/marker-shadow.png";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

// Self-host tiles in production: the public OSM tile servers forbid heavy use.
const TILE_URL = process.env.REACT_APP_TILE_URL || "https://tile.openstreetmap.org/{z}/{x}/{y}.png";

L.Icon.Default.mergeOptions({ iconUrl, iconRetinaUrl, shadowUrl });

const DEFAULT_CENTER = [4.05, 9.7];
const valid = (lat, lon) => Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180;
const toNum = (v) => (v === "" || v === null || v === undefined ? NaN : Number(v));

function Recenter({ position, zoom }) {
  const map = useMap();
  useEffect(() => {
    // The map often mounts inside a dialog whose size is only known after layout.
    const t = setTimeout(() => map.invalidateSize(), 150);
    return () => clearTimeout(t);
  }, [map]);
  useEffect(() => {
    if (position) map.flyTo(position, Math.max(map.getZoom(), zoom), { duration: 0.6 });
  }, [map, position, zoom]);
  return null;
}

function ClickToPlace({ onPlace }) {
  useMapEvents({ click: (e) => onPlace(e.latlng.lat, e.latlng.lng) });
  return null;
}

/**
 * Interactive picker: search an address/city, click the map or drag the marker to refine the position.
 * `onChange({lat, lon})` receives rounded GPS coordinates; `onAddress(parts, source)` receives
 * address parts from a search result ("search") or from the marker position ("marker").
 */
export function MapPicker({ lat, lon, onChange, onAddress, countryCode, height = 280 }) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState([]);
  const [busy, setBusy] = useState(false);
  const markerRef = useRef(null);
  const la = toNum(lat), lo = toNum(lon);
  const position = valid(la, lo) ? [la, lo] : null;

  const place = async (newLat, newLon, address) => {
    const p = { lat: Number(newLat.toFixed(6)), lon: Number(newLon.toFixed(6)) };
    onChange(p);
    if (address) { onAddress?.(address, "search"); return; }
    if (!onAddress) return;
    try {
      const { data } = await api.get("/geo/reverse", { params: p });
      if (data.result) onAddress(data.result, "marker");
    } catch (e) { /* the address stays editable by hand */ }
  };

  const search = async () => {
    if (query.trim().length < 3) { toast.error("Saisissez au moins 3 caractères."); return; }
    setBusy(true);
    try {
      const { data } = await api.get("/geo/geocode", { params: { q: query, country_code: countryCode || undefined } });
      setResults(data.results);
      if (!data.results.length) toast.info("Aucun résultat. Placez le marqueur sur la carte.");
    } catch (e) { toast.error(apiErr(e)); }
    setBusy(false);
  };

  const locate = () => {
    if (!navigator.geolocation) { toast.error("Géolocalisation indisponible"); return; }
    navigator.geolocation.getCurrentPosition(
      (pos) => place(pos.coords.latitude, pos.coords.longitude),
      () => toast.error("Impossible d'obtenir votre position"),
    );
  };

  const dragHandlers = useMemo(() => ({
    dragend() {
      const m = markerRef.current;
      if (m) { const { lat: a, lng: b } = m.getLatLng(); place(a, b); }
    },
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [onAddress, onChange]);

  return (
    <div className="space-y-2" data-testid="map-picker">
      <div className="flex gap-2">
        <Input value={query} placeholder="Rechercher une adresse ou une ville" onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); search(); } }} data-testid="map-search" />
        <Button type="button" variant="outline" onClick={search} disabled={busy} data-testid="map-search-btn">Chercher</Button>
        <Button type="button" variant="outline" onClick={locate} title="Utiliser ma position">GPS</Button>
      </div>
      {results.length > 0 && (
        <ul className="border rounded-md divide-y max-h-36 overflow-y-auto text-xs" data-testid="map-results">
          {results.map((r, i) => (
            <li key={`${r.lat}-${r.lon}-${i}`}>
              <button type="button" className="w-full text-left px-2 py-1.5 hover:bg-accent"
                onClick={() => { place(r.lat, r.lon, r); setResults([]); }}>{r.label}</button>
            </li>
          ))}
        </ul>
      )}
      <div style={{ height }} className="rounded-lg overflow-hidden border">
        <MapContainer center={position || DEFAULT_CENTER} zoom={position ? 15 : 5} style={{ height: "100%", width: "100%" }} scrollWheelZoom>
          <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' url={TILE_URL} />
          <ClickToPlace onPlace={(a, b) => place(a, b)} />
          <Recenter position={position} zoom={15} />
          {position && <Marker position={position} draggable ref={markerRef} eventHandlers={dragHandlers} />}
        </MapContainer>
      </div>
      <p className="text-[11px] text-muted-foreground">Cliquez sur la carte ou déplacez le marqueur pour préciser la position.</p>
    </div>
  );
}

/** Read-only map showing several sale points. */
export function SalePointsMap({ points, height = 300 }) {
  const withPos = points.filter((p) => valid(Number(p.lat), Number(p.lon)));
  const center = withPos.length ? [Number(withPos[0].lat), Number(withPos[0].lon)] : DEFAULT_CENTER;
  return (
    <div style={{ height }} className="rounded-lg overflow-hidden border mb-4" data-testid="sale-points-map">
      <MapContainer center={center} zoom={withPos.length ? 11 : 5} style={{ height: "100%", width: "100%" }}>
        <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' url={TILE_URL} />
        <Recenter position={null} zoom={11} />
        {withPos.map((p) => (
          <Marker key={p.id} position={[Number(p.lat), Number(p.lon)]}>
            <Popup><b>{p.name}</b><br />{p.address}<br />{p.city}, {p.country}</Popup>
          </Marker>
        ))}
      </MapContainer>
    </div>
  );
}

/** Itinerary: stops in order, then the customer, with the road geometry of each leg (SUPPLY blue, DELIVERY green). */
export function RouteMap({ stops, delivery, segments = [], height = 320 }) {
  const pts = [...stops.map((s) => [Number(s.lat), Number(s.lon)]), delivery].filter((p) => valid(p[0], p[1]));
  const bounds = pts.length > 1 ? L.latLngBounds(pts) : null;
  return (
    <div style={{ height }} className="rounded-lg overflow-hidden border" data-testid="route-map">
      <MapContainer bounds={bounds || undefined} boundsOptions={{ padding: [30, 30] }} center={pts[0] || DEFAULT_CENTER} zoom={bounds ? undefined : 12} style={{ height: "100%", width: "100%" }}>
        <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' url={TILE_URL} />
        <Recenter position={null} zoom={11} />
        {segments.filter((sg) => !sg.duplicate).map((sg, i) => (
          <Polyline key={i} positions={sg.geometry} pathOptions={{ color: sg.kind === "DELIVERY" ? "#16a34a" : "#2563eb", weight: 4 }} />
        ))}
        {stops.map((s, i) => <Marker key={s.id} position={[Number(s.lat), Number(s.lon)]}><Popup><b>{i + 1}. {s.name}</b><br />{s.address}</Popup></Marker>)}
        {valid(delivery[0], delivery[1]) && <Marker position={delivery}><Popup>Client</Popup></Marker>}
      </MapContainer>
    </div>
  );
}
