import React, { useEffect, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PageHeader } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

/* Infobulle « ? » : survol (ordinateur) et toucher (mobile). */
export function InfoTip({ text, testid }) {
  const [open, setOpen] = useState(false);
  return (
    <span className="relative inline-block align-middle ml-1">
      <button
        type="button"
        aria-label={text}
        data-testid={testid}
        onMouseEnter={() => setOpen(true)}
        onMouseLeave={() => setOpen(false)}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={(e) => { e.preventDefault(); e.stopPropagation(); setOpen((o) => !o); }}
        className="inline-flex items-center justify-center w-4 h-4 rounded-full border border-muted-foreground/60 text-[10px] leading-none text-muted-foreground hover:bg-accent focus:outline-none focus:ring-1 focus:ring-primary"
      >?</button>
      {open && (
        <span role="tooltip" className="absolute z-50 left-1/2 -translate-x-1/2 bottom-full mb-1 w-max max-w-[220px] rounded-md bg-foreground text-background text-xs px-2 py-1 shadow-lg">
          {text}
        </span>
      )}
    </span>
  );
}

/* Ligne d'option de livraison (côté client : jamais de nom de véhicule). */
export function DeliveryOptionLabel({ option }) {
  return <span>{option.label}{option.help && <InfoTip text={option.help} testid={`tip-${option.kind}`} />}</span>;
}

/* Fiche produit : options proposées par le vendeur (lecture seule). */
export function ProductDeliveryInfo({ productId, country }) {
  const [d, setD] = useState(null);
  useEffect(() => {
    api.get(`/delivery/product/${productId}`, { params: country ? { country } : {} }).then((r) => setD(r.data)).catch(() => setD(null));
  }, [productId, country]);
  if (!d?.applicable || !(d.options || []).length || (d.options.length === 1 && d.options[0].kind === "CLASSIC")) return null;
  const fmt = (v) => `${Number(v).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} ${d.currency}`;
  return (
    <div className="mt-4 border border-border rounded-lg p-3 text-sm" data-testid="product-delivery-info">
      <div className="font-medium mb-1">Modes de livraison</div>
      {d.options.map((o) => (
        <div key={o.id} className="flex justify-between py-0.5"><DeliveryOptionLabel option={o} /><span className="font-mono">{fmt(o.fee)}</span></div>
      ))}
    </div>
  );
}

export const MODE_LIST = [
  ["MOTO", "Moto"], ["TAXI", "Taxi"], ["FOURGONNETTE", "Fourgonnette"], ["CAMIONNETTE", "Camionnette"],
  ["PICKUP", "Pickup"], ["CAMION", "Camion"], ["CAMION_BENNE", "Camion-benne"],
];
const ORDER = MODE_LIST.map((m) => m[0]);

export function modesProblem(sel) {
  const idx = (sel || []).map((m) => ORDER.indexOf(m)).sort((a, b) => a - b);
  if (idx.length > 2) return "Sélectionnez au maximum deux modes consécutifs.";
  if (idx.length === 2 && idx[1] - idx[0] !== 1) return "Les deux modes doivent être consécutifs dans la hiérarchie (un mode n'est compatible qu'avec celui directement supérieur).";
  return null;
}

/* Section « MODES DE LIVRAISON DISPONIBLES » du formulaire produit. */
export function DeliveryModesPicker({ modes, ultrafastFee, onModes, onFee, currency, required, international }) {
  if (international) {
    return (
      <div className="bg-accent/40 rounded-lg p-3 text-xs" data-testid="delivery-intl">
        <div className="font-semibold mb-1">MODES DE LIVRAISON DISPONIBLES</div>
        Produit international : le système de livraison internationale existant s'applique.
      </div>
    );
  }
  const sel = modes || [];
  const problem = modesProblem(sel);
  const toggle = (m) => onModes(sel.includes(m) ? sel.filter((x) => x !== m) : [...sel, m].sort((a, b) => ORDER.indexOf(a) - ORDER.indexOf(b)));
  return (
    <div className="bg-accent/40 rounded-lg p-3 space-y-3" data-testid="delivery-modes">
      <div className="text-xs font-semibold">MODES DE LIVRAISON DISPONIBLES</div>
      <div className="text-[11px] text-muted-foreground">
        Hiérarchie : Moto → Taxi → Fourgonnette → Camionnette → Pickup → Camion → Camion-benne.
        Un mode est compatible uniquement avec celui directement supérieur (ex. un produit adapté au Taxi peut aussi être livré en Fourgonnette, jamais en Moto).
        Cochez 1 ou 2 modes consécutifs : ils seront proposés tels quels, sans ajout automatique.
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
        {MODE_LIST.map(([id, label], i) => (
          <label key={id} className={`flex items-center gap-2 rounded-md border px-2 py-1.5 text-sm cursor-pointer ${sel.includes(id) ? "border-primary bg-primary/5" : "bg-background"}`}>
            <input type="checkbox" checked={sel.includes(id)} onChange={() => toggle(id)} data-testid={`mode-${id}`} />
            <span className="flex-1">{i + 1}. {label}</span>
            {i < MODE_LIST.length - 1 && <span className="text-[10px] text-muted-foreground">↔ {MODE_LIST[i + 1][1]}</span>}
          </label>
        ))}
      </div>
      {problem && <div className="text-xs text-destructive" data-testid="modes-problem">{problem}</div>}
      <div className="text-xs">
        <b>Fast Delivery</b> (livraison sous 24 h) : proposé automatiquement lorsque le service est activé par l'administrateur dans votre pays (tarif fixé par l'administrateur).
      </div>
      <div>
        <Label className="text-xs">UltraFast Delivery — livraison immédiate (facultatif) — tarif en {currency}</Label>
        <Input type="number" min="0" value={ultrafastFee ?? ""} onChange={(e) => onFee(e.target.value)} className="mt-1" data-testid="ultrafast-fee" placeholder="Laisser vide = non proposé" />
        <div className="text-[11px] text-muted-foreground mt-1">Sans tarif, UltraFast Delivery n'apparaît pas pour ce produit. Un tarif saisi est proposé aux clients dès l'enregistrement.</div>
      </div>
    </div>
  );
}

/* ------------- Administration : CONFIGURATION DES TARIFS DE LIVRAISON ------------- */
export function AdminDeliveryTariffs() {
  const [countries, setCountries] = useState([]);
  const [country, setCountry] = useState("");
  const [data, setData] = useState(null);
  const [rows, setRows] = useState([]);
  const [currency, setCurrency] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => { api.get("/config/countries").then((r) => setCountries(r.data.countries)).catch(() => {}); }, []);
  useEffect(() => {
    if (!country) return;
    api.get(`/admin/delivery-tariffs/${encodeURIComponent(country)}`).then((r) => {
      setData(r.data); setRows(r.data.rows); setCurrency(r.data.currency);
    }).catch((e) => toast.error(apiErr(e)));
  }, [country]);

  const upd = (id, k, v) => setRows((rs) => rs.map((r) => (r.mode_id === id ? { ...r, [k]: v } : r)));
  const save = async () => {
    setBusy(true);
    try {
      const payload = {
        currency,
        rows: rows.filter((r) => !r.locked).map((r) => ({ mode_id: r.mode_id, fee: Number(r.fee || 0), active: !!r.active, delay_label: r.delay_label || "", conditions: r.conditions || "" })),
      };
      const r = await api.put(`/admin/delivery-tariffs/${encodeURIComponent(country)}`, payload);
      setData(r.data); setRows(r.data.rows); setCurrency(r.data.currency);
      toast.success("Tarifs enregistrés");
    } catch (e) { toast.error(apiErr(e)); } finally { setBusy(false); }
  };

  return (
    <div data-testid="admin-delivery-tariffs">
      <PageHeader title="Configuration des tarifs de livraison" subtitle="Tarifs par pays des modes de livraison locale, exprimés dans la devise du pays." />
      <div className="flex flex-wrap items-end gap-3 mb-4">
        <div className="w-64">
          <Label className="text-xs">Pays</Label>
          <Select value={country} onValueChange={setCountry}>
            <SelectTrigger data-testid="tariff-country"><SelectValue placeholder="Choisir un pays" /></SelectTrigger>
            <SelectContent className="max-h-64">{countries.map((c) => <SelectItem key={c.name} value={c.name}>{c.name}</SelectItem>)}</SelectContent>
          </Select>
        </div>
        {data && (
          <div className="w-28">
            <Label className="text-xs">Devise</Label>
            <Input value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} maxLength={3} data-testid="tariff-currency" />
          </div>
        )}
      </div>
      {data && (
        <div className="space-y-2">
          <div className="hidden md:grid grid-cols-[1.3fr_1fr_1fr_80px_1fr_1.4fr] gap-2 text-xs font-semibold text-muted-foreground px-2">
            <div>Mode</div><div>Responsable</div><div>Tarif ({currency})</div><div>Actif</div><div>Délai indicatif</div><div>Conditions</div>
          </div>
          {rows.map((r) => (
            <div key={r.mode_id} className="grid grid-cols-2 md:grid-cols-[1.3fr_1fr_1fr_80px_1fr_1.4fr] gap-2 items-center border rounded-lg p-2 bg-card" data-testid={`tariff-row-${r.mode_id}`}>
              <div className="text-sm font-medium">{r.label}</div>
              <div className="text-xs text-muted-foreground">{r.owner}</div>
              {r.locked ? (
                <div className="col-span-2 md:col-span-4 text-xs text-muted-foreground">Tarif défini par le vendeur pour chaque produit (facultatif ; absent de la fiche produit s'il n'est pas défini) — indépendant de cette configuration.</div>
              ) : (
                <>
                  <Input type="number" min="0" value={r.fee} onChange={(e) => upd(r.mode_id, "fee", e.target.value)} data-testid={`tariff-fee-${r.mode_id}`} />
                  <Switch checked={!!r.active} onCheckedChange={(v) => upd(r.mode_id, "active", v)} data-testid={`tariff-active-${r.mode_id}`} />
                  <Input placeholder="ex. 1 à 3 jours" value={r.delay_label || ""} onChange={(e) => upd(r.mode_id, "delay_label", e.target.value)} />
                  <Input placeholder="Conditions opérationnelles" value={r.conditions || ""} onChange={(e) => upd(r.mode_id, "conditions", e.target.value)} />
                </>
              )}
            </div>
          ))}
          <div className="text-xs text-muted-foreground">{data.configured_products} produit(s) avec modes de livraison configurés.</div>
          <Button onClick={save} disabled={busy} data-testid="tariff-save">{busy ? "Enregistrement…" : "Enregistrer"}</Button>
        </div>
      )}
    </div>
  );
}
