import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { MapPicker } from "@/components/MapPicker";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const LEVELS = ["LOW", "MEDIUM", "HIGH", "EXTREME"];
const KINDS = { ZONE: "Zone", DISTRICT: "Quartier", ROAD: "Route", JUNCTION: "Carrefour" };
const n = (v) => (v === "" || v === null || v === undefined ? null : Number(v));
const field = (label, value, onChange, props = {}) => (
  <div><Label className="text-xs">{label}</Label><Input className="mt-1" value={value ?? ""} onChange={(e) => onChange(e.target.value)} {...props} /></div>
);

const emptyCfg = {
  currency: "", base_km_rate: "", utc_offset_min: 0, time_default_coef: 1, time_periods: [],
  risk_coefs: { LOW: 1, MEDIUM: 1.3, HIGH: 1.8, EXTREME: 2.5 }, weight_bands: [], volume_bands: [], default_load_coef: 1,
  operation: { pct: 0, fixed: 0, min: "", max: "" }, cancellation: { delivery_fee_pct: 0 }, import_fee_pct: 0,
};

function Rows({ title, rows, cols, onChange }) {
  const set = (i, k, v) => onChange(rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)));
  return (
    <div className="col-span-2 space-y-2">
      <div className="flex justify-between items-center"><Label className="text-xs">{title}</Label>
        <Button type="button" size="sm" variant="outline" onClick={() => onChange([...rows, Object.fromEntries(cols.map((c) => [c.key, ""]))])}>Ajouter</Button></div>
      {rows.map((r, i) => (
        <div key={i} className="flex gap-2 items-end">
          {cols.map((c) => <div key={c.key} className="flex-1"><Input placeholder={c.label} title={c.label} value={r[c.key]} onChange={(e) => set(i, c.key, e.target.value)} /></div>)}
          <Button type="button" size="sm" variant="ghost" onClick={() => onChange(rows.filter((_, j) => j !== i))}>×</Button>
        </div>
      ))}
    </div>
  );
}

function Tariffs({ countries }) {
  const [country, setCountry] = useState("");
  const [cfg, setCfg] = useState(emptyCfg);
  const [version, setVersion] = useState(null);
  useEffect(() => {
    if (!country) return;
    const c = countries.find((x) => x.name === country);
    api.get("/admin/pricing/configs", { params: { country } }).then((r) => {
      const active = r.data.configs.find((x) => x.active);
      setVersion(active?.version ?? null);
      setCfg(active ? { ...emptyCfg, ...active, operation: { ...emptyCfg.operation, ...active.operation } } : { ...emptyCfg, currency: c?.currency || "" });
    }).catch((e) => toast.error(apiErr(e)));
  }, [country, countries]);
  const up = (k, v) => setCfg((x) => ({ ...x, [k]: v }));
  const save = async () => {
    const body = {
      ...cfg, base_km_rate: n(cfg.base_km_rate), utc_offset_min: n(cfg.utc_offset_min) || 0, time_default_coef: n(cfg.time_default_coef),
      default_load_coef: n(cfg.default_load_coef), import_fee_pct: n(cfg.import_fee_pct),
      time_periods: cfg.time_periods.map((p) => ({ ...p, coef: n(p.coef) })),
      risk_coefs: Object.fromEntries(LEVELS.map((l) => [l, n(cfg.risk_coefs[l])])),
      weight_bands: cfg.weight_bands.map((b) => ({ max_kg: n(b.max_kg), coef: n(b.coef) })),
      volume_bands: cfg.volume_bands.map((b) => ({ max_m3: n(b.max_m3), coef: n(b.coef) })),
      operation: { pct: n(cfg.operation.pct), fixed: n(cfg.operation.fixed), min: n(cfg.operation.min), max: n(cfg.operation.max) },
      cancellation: { delivery_fee_pct: n(cfg.cancellation.delivery_fee_pct), keep_operation_fee: cfg.cancellation.keep_operation_fee !== false },
    };
    try {
      const { data } = await api.put(`/admin/pricing/configs/${encodeURIComponent(country)}`, body);
      setVersion(data.config.version); toast.success(`Tarifs enregistrés (version ${data.config.version})`);
    } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div className="space-y-4" data-testid="pricing-tariffs">
      <div className="max-w-xs"><Label className="text-xs">Pays</Label>
        <Select value={country} onValueChange={setCountry}>
          <SelectTrigger className="mt-1"><SelectValue placeholder="Choisir un pays" /></SelectTrigger>
          <SelectContent className="max-h-60">{countries.map((c) => <SelectItem key={c.name} value={c.name}>{c.name}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      {country && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <p className="col-span-full text-xs text-muted-foreground">{version ? `Version active : ${version}. Chaque enregistrement crée une nouvelle version ; les commandes existantes gardent leur copie.` : "Aucune configuration : les devis sont refusés tant qu'elle n'existe pas."}</p>
          {field("Devise", cfg.currency, (v) => up("currency", v.toUpperCase()), { maxLength: 3 })}
          {field("Tarif / km", cfg.base_km_rate, (v) => up("base_km_rate", v), { type: "number" })}
          {field("Décalage UTC (min)", cfg.utc_offset_min, (v) => up("utc_offset_min", v), { type: "number" })}
          {field("Coef. horaire par défaut", cfg.time_default_coef, (v) => up("time_default_coef", v), { type: "number" })}
          <Rows title="Périodes horaires" rows={cfg.time_periods} onChange={(v) => up("time_periods", v)}
            cols={[{ key: "name", label: "Nom" }, { key: "start", label: "Début HH:MM" }, { key: "end", label: "Fin HH:MM" }, { key: "coef", label: "Coef." }]} />
          {LEVELS.map((l) => field(`Risque ${l}`, cfg.risk_coefs[l], (v) => up("risk_coefs", { ...cfg.risk_coefs, [l]: v }), { type: "number" }))}
          <Rows title="Tranches de poids (jusqu'à kg)" rows={cfg.weight_bands} onChange={(v) => up("weight_bands", v)} cols={[{ key: "max_kg", label: "Max kg" }, { key: "coef", label: "Coef." }]} />
          <Rows title="Tranches de volume (jusqu'à m³)" rows={cfg.volume_bands} onChange={(v) => up("volume_bands", v)} cols={[{ key: "max_m3", label: "Max m³" }, { key: "coef", label: "Coef." }]} />
          {field("Coef. charge par défaut (sans poids/dimensions)", cfg.default_load_coef, (v) => up("default_load_coef", v), { type: "number" })}
          {field("Frais d'opération (%)", cfg.operation.pct, (v) => up("operation", { ...cfg.operation, pct: v }), { type: "number" })}
          {field("Marge fixe", cfg.operation.fixed, (v) => up("operation", { ...cfg.operation, fixed: v }), { type: "number" })}
          {field("Opération min.", cfg.operation.min, (v) => up("operation", { ...cfg.operation, min: v }), { type: "number" })}
          {field("Opération max.", cfg.operation.max, (v) => up("operation", { ...cfg.operation, max: v }), { type: "number" })}
          {field("Pénalité annulation (% frais de livraison)", cfg.cancellation.delivery_fee_pct, (v) => up("cancellation", { ...cfg.cancellation, delivery_fee_pct: v }), { type: "number" })}
          {field("Frais d'importation (%)", cfg.import_fee_pct, (v) => up("import_fee_pct", v), { type: "number" })}
          <div className="col-span-full"><Button className="rounded-full" onClick={save} data-testid="pricing-save">Enregistrer une nouvelle version</Button></div>
        </div>
      )}
    </div>
  );
}

function Rates() {
  const [rows, setRows] = useState(null);
  const [f, setF] = useState({ base: "", quote: "", rate: "", source: "", as_of: "" });
  const load = useCallback(() => api.get("/admin/fx-rates").then((r) => setRows(r.data.rates)).catch(() => setRows([])), []);
  useEffect(() => { load(); }, [load]);
  const add = async () => {
    try {
      await api.post("/admin/fx-rates", { ...f, base: f.base.toUpperCase(), quote: f.quote.toUpperCase(), rate: n(f.rate), as_of: f.as_of ? new Date(f.as_of).toISOString() : null });
      toast.success("Taux enregistré"); setF({ base: "", quote: "", rate: "", source: "", as_of: "" }); load();
    } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div className="space-y-4" data-testid="pricing-rates">
      <div className="grid grid-cols-2 md:grid-cols-6 gap-2 items-end">
        {field("De", f.base, (v) => setF({ ...f, base: v }), { maxLength: 3, placeholder: "EUR" })}
        {field("Vers", f.quote, (v) => setF({ ...f, quote: v }), { maxLength: 3, placeholder: "XAF" })}
        {field("Taux", f.rate, (v) => setF({ ...f, rate: v }), { type: "number" })}
        {field("Source", f.source, (v) => setF({ ...f, source: v }))}
        {field("Date d'effet", f.as_of, (v) => setF({ ...f, as_of: v }), { type: "datetime-local" })}
        <Button onClick={add} className="rounded-full">Ajouter</Button>
      </div>
      <p className="text-xs text-muted-foreground">Les taux ne sont jamais modifiés : une correction est un nouveau taux plus récent.</p>
      {rows === null ? <Loading /> : rows.length === 0 ? <EmptyState title="Aucun taux" /> : (
        <Table><TableHeader><TableRow><TableHead>Paire</TableHead><TableHead>Taux</TableHead><TableHead>Source</TableHead><TableHead>Date d'effet</TableHead></TableRow></TableHeader>
          <TableBody>{rows.map((r) => <TableRow key={r.id}><TableCell>{r.base} → {r.quote}</TableCell><TableCell>{r.rate}</TableCell><TableCell>{r.source}</TableCell><TableCell className="text-xs">{String(r.as_of).slice(0, 16)}</TableCell></TableRow>)}</TableBody></Table>
      )}
    </div>
  );
}

const emptyZone = { name: "", kind: "ZONE", level: "MEDIUM", radius_m: 500, coef: "", country: "", city: "", lat: "", lon: "" };

function zoneBody(z) {
  return { name: z.name, kind: z.kind, shape: "CIRCLE", points: [[Number(z.lat), Number(z.lon)]], radius_m: n(z.radius_m), level: z.level,
    coef: n(z.coef), country: z.country, city: z.city, periods: z.periods || [], active: z.active !== false };
}

function Zones({ countries }) {
  const [zones, setZones] = useState(null);
  const [z, setZ] = useState(emptyZone);
  const load = useCallback(() => api.get("/admin/risk-zones").then((r) => setZones(r.data.zones)).catch(() => setZones([])), []);
  useEffect(() => { load(); }, [load]);
  const create = async () => {
    if (!(z.lat !== "" && z.lon !== "")) { toast.error("Placez la zone sur la carte."); return; }
    try { await api.post("/admin/risk-zones", zoneBody(z)); toast.success("Zone créée"); setZ(emptyZone); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  const toggle = async (zone) => {
    try { await api.put(`/admin/risk-zones/${zone.id}`, { ...zone, active: !zone.active }); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div className="space-y-4" data-testid="pricing-zones">
      <div className="grid md:grid-cols-2 gap-4">
        <div className="space-y-2">
          <div className="grid grid-cols-2 gap-2">
            {field("Nom", z.name, (v) => setZ({ ...z, name: v }))}
            <div><Label className="text-xs">Type</Label>
              <Select value={z.kind} onValueChange={(v) => setZ({ ...z, kind: v })}><SelectTrigger className="mt-1"><SelectValue /></SelectTrigger>
                <SelectContent>{Object.entries(KINDS).map(([k, l]) => <SelectItem key={k} value={k}>{l}</SelectItem>)}</SelectContent></Select></div>
            <div><Label className="text-xs">Niveau</Label>
              <Select value={z.level} onValueChange={(v) => setZ({ ...z, level: v })}><SelectTrigger className="mt-1"><SelectValue /></SelectTrigger>
                <SelectContent>{LEVELS.map((l) => <SelectItem key={l} value={l}>{l}</SelectItem>)}</SelectContent></Select></div>
            {field("Rayon (m)", z.radius_m, (v) => setZ({ ...z, radius_m: v }), { type: "number" })}
            {field("Coef. spécifique (facultatif)", z.coef, (v) => setZ({ ...z, coef: v }), { type: "number" })}
            <div><Label className="text-xs">Pays</Label>
              <Select value={z.country} onValueChange={(v) => setZ({ ...z, country: v })}><SelectTrigger className="mt-1"><SelectValue placeholder="Pays" /></SelectTrigger>
                <SelectContent className="max-h-60">{countries.map((c) => <SelectItem key={c.name} value={c.name}>{c.name}</SelectItem>)}</SelectContent></Select></div>
            {field("Ville", z.city, (v) => setZ({ ...z, city: v }))}
          </div>
          <Button className="rounded-full" onClick={create} data-testid="zone-create">Créer la zone</Button>
        </div>
        <MapPicker lat={z.lat} lon={z.lon} height={240} onChange={({ lat, lon }) => setZ((x) => ({ ...x, lat: String(lat), lon: String(lon) }))}
          onAddress={(a) => setZ((x) => ({ ...x, city: x.city || a.city }))} />
      </div>
      {zones === null ? <Loading /> : zones.length === 0 ? <EmptyState title="Aucune zone à risque" /> : (
        <Table><TableHeader><TableRow><TableHead>Zone</TableHead><TableHead>Niveau</TableHead><TableHead>Pays</TableHead><TableHead>Origine</TableHead><TableHead /></TableRow></TableHeader>
          <TableBody>{zones.map((r) => (
            <TableRow key={r.id} className={r.active ? "" : "opacity-50"}>
              <TableCell>{r.name}<div className="text-xs text-muted-foreground">{KINDS[r.kind]} · {r.radius_m ? `${r.radius_m} m` : r.shape}</div></TableCell>
              <TableCell>{r.level}{r.coef ? ` (×${r.coef})` : ""}</TableCell><TableCell>{r.country}</TableCell>
              <TableCell className="text-xs">{r.source === "REPORT" ? "Signalement" : "Admin"}</TableCell>
              <TableCell><Button size="sm" variant="outline" onClick={() => toggle(r)}>{r.active ? "Désactiver" : "Activer"}</Button></TableCell>
            </TableRow>))}</TableBody></Table>
      )}
    </div>
  );
}

function Reports() {
  const [rows, setRows] = useState(null);
  const load = useCallback(() => api.get("/admin/risk-reports").then((r) => setRows(r.data.reports)).catch(() => setRows([])), []);
  useEffect(() => { load(); }, [load]);
  const review = async (r, action) => {
    const body = { action };
    if (action !== "REJECT") {
      const level = window.prompt("Niveau de risque (LOW, MEDIUM, HIGH, EXTREME)", r.suggested_level);
      if (!level) return;
      const radius = window.prompt("Rayon de la zone en mètres", "300");
      if (!radius) return;
      body.zone = zoneBody({ name: `Signalement ${r.city || r.country}`, kind: "ZONE", level: level.toUpperCase(), radius_m: radius, country: r.country, city: r.city, lat: r.lat, lon: r.lon });
    }
    try { await api.post(`/admin/risk-reports/${r.id}/review`, body); toast.success("Signalement traité"); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  if (rows === null) return <Loading />;
  if (!rows.length) return <EmptyState title="Aucun signalement" />;
  return (
    <Table data-testid="pricing-reports"><TableHeader><TableRow><TableHead>Lieu</TableHead><TableHead>Description</TableHead><TableHead>Statut</TableHead><TableHead /></TableRow></TableHeader>
      <TableBody>{rows.map((r) => (
        <TableRow key={r.id}>
          <TableCell>{r.city || "—"}, {r.country}<div className="text-xs text-muted-foreground">{r.lat}, {r.lon}</div></TableCell>
          <TableCell className="max-w-xs text-sm">{r.description}<div className="text-xs text-muted-foreground">Niveau proposé : {r.suggested_level}</div></TableCell>
          <TableCell className="text-xs">{r.status}</TableCell>
          <TableCell className="space-x-1 whitespace-nowrap">{r.status === "PENDING" && (<>
            <Button size="sm" onClick={() => review(r, "VALIDATE")}>Valider</Button>
            <Button size="sm" variant="outline" onClick={() => review(r, "MODIFY")}>Modifier</Button>
            <Button size="sm" variant="outline" onClick={() => review(r, "REJECT")}>Rejeter</Button></>)}</TableCell>
        </TableRow>))}</TableBody></Table>
  );
}

export function AdminPricing() {
  const [countries, setCountries] = useState([]);
  useEffect(() => { api.get("/config/countries").then((r) => setCountries(r.data.countries)).catch(() => {}); }, []);
  return (
    <div>
      <PageHeader title="Tarification et zones à risque" subtitle="Tarifs par pays, taux de change, zones à risque et signalements" />
      <Tabs defaultValue="tariffs">
        <TabsList><TabsTrigger value="tariffs">Tarifs</TabsTrigger><TabsTrigger value="rates">Taux de change</TabsTrigger>
          <TabsTrigger value="zones">Zones à risque</TabsTrigger><TabsTrigger value="reports">Signalements</TabsTrigger></TabsList>
        <TabsContent value="tariffs"><Tariffs countries={countries} /></TabsContent>
        <TabsContent value="rates"><Rates /></TabsContent>
        <TabsContent value="zones"><Zones countries={countries} /></TabsContent>
        <TabsContent value="reports"><Reports /></TabsContent>
      </Tabs>
    </div>
  );
}
