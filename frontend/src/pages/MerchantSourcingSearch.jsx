import React, { useEffect, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PageHeader, EmptyState } from "@/components/common";
import { MapPicker, RouteMap } from "@/components/MapPicker";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

const TAGS = { BEST_OVERALL: "Meilleur coût global", CHEAPEST_GOODS: "Produits les moins chers", SHORTEST_ROUTE: "Trajet le plus court", FEWEST_STOPS: "Moins d'arrêts" };
const fmt = (v, cur) => `${Number(v).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} ${cur}`;

function ProductPicker({ onAdd }) {
  const [q, setQ] = useState("");
  const [rows, setRows] = useState([]);
  useEffect(() => {
    if (q.trim().length < 2) { setRows([]); return undefined; }
    const t = setTimeout(() => api.get("/products", { params: { q: q.trim() } }).then((r) => setRows(r.data.products.slice(0, 8))).catch(() => setRows([])), 300);
    return () => clearTimeout(t);
  }, [q]);
  return (
    <div className="relative">
      <Input placeholder="Ajouter un produit de la commande" value={q} onChange={(e) => setQ(e.target.value)} data-testid="ss-product-q" />
      {rows.length > 0 && (
        <ul className="absolute z-10 mt-1 w-full bg-background border rounded-md max-h-52 overflow-y-auto text-sm shadow">
          {rows.map((p) => <li key={p.id}><button type="button" className="w-full text-left px-3 py-1.5 hover:bg-accent" onClick={() => { onAdd(p); setQ(""); setRows([]); }}>{p.name}</button></li>)}
        </ul>
      )}
    </div>
  );
}

function SolutionCard({ sol, cur, selected, onSelect, onSave, saving }) {
  const q = sol.quote;
  return (
    <div className={`border rounded-lg p-3 text-sm ${selected ? "border-primary ring-1 ring-primary" : ""}`} data-testid={`solution-${sol.rank}`}>
      <div className="flex flex-wrap items-center gap-2 justify-between">
        <div className="font-semibold">Option {sol.rank} · {sol.stops.length} point(s) de vente</div>
        <div className="flex gap-1 flex-wrap">{sol.tags.map((t) => <span key={t} className="text-[11px] bg-accent px-2 py-0.5 rounded-full">{TAGS[t]}</span>)}</div>
      </div>
      <ol className="mt-2 space-y-2">
        {sol.stops.map((s, i) => (
          <li key={s.sale_point_id}>
            <b>{i + 1}. {s.sale_point.name}</b> <span className="text-xs text-muted-foreground">{[s.sale_point.address, s.sale_point.city].filter(Boolean).join(", ")}</span>
            <ul className="ml-4 text-xs">
              {s.items.map((l) => (
                <li key={l.item_id}>{l.qty} × {l.product_name} — {fmt(l.unit_price, cur)}{" "}
                  <span className="text-muted-foreground">(stock {l.qty_available ?? "non renseigné"}{l.stock_is_approx ? " ~" : ""})</span></li>
              ))}
            </ul>
          </li>
        ))}
      </ol>
      <dl className="grid grid-cols-2 md:grid-cols-4 gap-x-4 gap-y-1 mt-3 text-xs">
        <div><dt className="text-muted-foreground">Achats</dt><dd className="font-medium">{fmt(sol.goods_total, cur)}</dd></div>
        <div><dt className="text-muted-foreground">Distance totale</dt><dd className="font-medium">{sol.km_total} km{sol.distance_estimated ? " (estimée)" : ""}</dd></div>
        <div><dt className="text-muted-foreground">Durée</dt><dd className="font-medium">{Math.round(sol.duration_min)} min</dd></div>
        <div><dt className="text-muted-foreground">Déplacement approvisionnement</dt><dd className="font-medium">{fmt(q.supply_travel_fee, cur)}</dd></div>
        <div><dt className="text-muted-foreground">Déplacement livraison</dt><dd className="font-medium">{fmt(q.delivery_travel_fee, cur)}</dd></div>
        <div><dt className="text-muted-foreground">Frais d'opération</dt><dd className="font-medium">{fmt(q.operation.fee, cur)}</dd></div>
        {q.import_fee > 0 && <div><dt className="text-muted-foreground">Importation</dt><dd className="font-medium">{fmt(q.import_fee, cur)}</dd></div>}
        <div><dt className="text-muted-foreground">Coût global</dt><dd className="font-semibold text-base">{fmt(sol.total_cost, cur)}</dd></div>
      </dl>
      {q.segments.some((sg) => sg.risk_level) && <p className="text-xs text-amber-700 mt-2">Zones à risque traversées : {[...new Set(q.segments.flatMap((sg) => sg.risk_zones.map((z) => z.name)))].join(", ")}</p>}
      <div className="flex gap-2 mt-3">
        <Button size="sm" variant="outline" className="rounded-full" onClick={onSelect}>Voir l'itinéraire</Button>
        <Button size="sm" className="rounded-full" disabled={saving} onClick={onSave} data-testid={`solution-save-${sol.rank}`}>Choisir cette option</Button>
      </div>
    </div>
  );
}

export function MerchantSourcingSearch() {
  const [countries, setCountries] = useState([]);
  const [country, setCountry] = useState("");
  const [items, setItems] = useState([]);
  const [delivery, setDelivery] = useState({ lat: "", lon: "" });
  const [res, setRes] = useState(null);
  const [sel, setSel] = useState(0);
  const [busy, setBusy] = useState(false);
  const [plan, setPlan] = useState(null);

  useEffect(() => { api.get("/config/countries").then((r) => setCountries(r.data.countries)).catch(() => {}); }, []);

  const add = (p) => setItems((cur) => (cur.some((x) => x.id === p.id) ? cur : [...cur, { id: p.id, name: p.name, qty: 1 }]));
  const search = async () => {
    if (!country || !items.length || delivery.lat === "" || delivery.lon === "") { toast.error("Pays, produits et adresse de livraison sont obligatoires."); return; }
    setBusy(true); setRes(null); setSel(0);
    try {
      const { data } = await api.post("/sourcing/search", {
        country, delivery: { lat: Number(delivery.lat), lon: Number(delivery.lon) },
        items: items.map((i) => ({ product_id: i.id, qty: Number(i.qty) })),
      });
      setRes(data); data.warnings.forEach((w) => toast.warning(w));
    } catch (e) { toast.error(apiErr(e)); }
    setBusy(false);
  };
  const save = async (rank) => {
    setBusy(true);
    try {
      const { data } = await api.post("/sourcing/plans", { search_id: res.search_id, rank, supersedes: plan?.id });
      setPlan(data.plan); toast.success(data.created ? "Plan d'approvisionnement enregistré" : "Ce plan est déjà enregistré");
    } catch (e) { toast.error(apiErr(e)); }
    setBusy(false);
  };

  const cur = res?.currency || "";
  const chosen = res?.solutions[sel];
  return (
    <div>
      <PageHeader title="Recherche d'approvisionnement" subtitle="Comparez les combinaisons de points de vente pour une commande" />
      <div className="grid lg:grid-cols-2 gap-4">
        <div className="space-y-3">
          <div className="max-w-xs"><Label className="text-xs">Pays de la commande</Label>
            <Select value={country} onValueChange={setCountry}><SelectTrigger className="mt-1" data-testid="ss-country"><SelectValue placeholder="Pays" /></SelectTrigger>
              <SelectContent className="max-h-60">{countries.map((c) => <SelectItem key={c.name} value={c.name}>{c.name}</SelectItem>)}</SelectContent></Select></div>
          <ProductPicker onAdd={add} />
          {items.length > 0 && (
            <ul className="space-y-1" data-testid="ss-items">
              {items.map((i) => (
                <li key={i.id} className="flex items-center gap-2 text-sm">
                  <span className="flex-1 truncate">{i.name}</span>
                  <Input className="w-20" type="number" min="1" value={i.qty} onChange={(e) => setItems(items.map((x) => (x.id === i.id ? { ...x, qty: e.target.value } : x)))} />
                  <Button size="sm" variant="ghost" onClick={() => setItems(items.filter((x) => x.id !== i.id))}>×</Button>
                </li>
              ))}
            </ul>
          )}
          <Label className="text-xs">Adresse de livraison du client</Label>
          <MapPicker lat={delivery.lat} lon={delivery.lon} height={220} onChange={({ lat, lon }) => setDelivery({ lat: String(lat), lon: String(lon) })} />
          <Button className="rounded-full" onClick={search} disabled={busy} data-testid="ss-run">{busy ? "Calcul en cours…" : "Rechercher les meilleures options"}</Button>
        </div>
        <div>
          {!res ? <EmptyState title="Aucun résultat" description="Lancez une recherche pour comparer les options." /> : (
            <div className="space-y-3">
              {plan && <p className="text-xs text-green-700" data-testid="ss-plan">Plan actif : option {plan.rank} enregistrée.</p>}
              {res.solutions.length === 0 && <EmptyState title="Aucune combinaison possible" description="Enregistrez des offres confirmées pour ces produits (Offres fournisseurs)." />}
              {chosen && <RouteMap stops={chosen.stops.map((s) => s.sale_point)} delivery={[Number(delivery.lat), Number(delivery.lon)]} segments={chosen.quote.segments} />}
              {res.solutions.map((s, i) => <SolutionCard key={s.rank} sol={s} cur={cur} selected={i === sel} onSelect={() => setSel(i)} onSave={() => save(s.rank)} saving={busy} />)}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
