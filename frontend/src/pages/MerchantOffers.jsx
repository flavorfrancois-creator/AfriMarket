import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from "@/components/ui/dialog";

const emptyOffer = { sale_point_id: "", label: "", brand: "", category: "", unit_price: "", qty_available: "", stock_is_approx: false, lead_time_days: "", conditions: "" };
const LEVELS = { HIGH: ["Forte", "text-green-700"], MEDIUM: ["Moyenne", "text-amber-700"], LOW: ["Faible", "text-muted-foreground"], INCOMPATIBLE: ["Incompatible", "text-red-700"] };
const num = (v) => (v === "" || v === null || v === undefined ? null : Number(v));

function OfferDialog({ open, onOpenChange, points, onSaved }) {
  const [f, setF] = useState(emptyOffer);
  useEffect(() => { if (open) setF(emptyOffer); }, [open]);
  const upd = (k, v) => setF((x) => ({ ...x, [k]: v }));
  const save = async () => {
    if (!f.sale_point_id || f.label.trim().length < 2 || !(num(f.unit_price) > 0)) {
      toast.error("Point de vente, article et prix constaté (> 0) sont obligatoires."); return;
    }
    try {
      await api.post("/offers", { ...f, unit_price: num(f.unit_price), qty_available: num(f.qty_available), lead_time_days: num(f.lead_time_days) });
      toast.success("Offre enregistrée"); onOpenChange(false); onSaved();
    } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl max-h-[90vh] overflow-y-auto">
        <DialogHeader><DialogTitle>Nouvelle offre fournisseur</DialogTitle><DialogDescription>Un article, un point de vente, le prix que vous y avez constaté.</DialogDescription></DialogHeader>
        <div className="grid grid-cols-2 gap-3">
          <div className="col-span-2"><Label>Point de vente</Label>
            <Select value={f.sale_point_id} onValueChange={(v) => upd("sale_point_id", v)}>
              <SelectTrigger className="mt-1" data-testid="offer-sp"><SelectValue placeholder="Choisir" /></SelectTrigger>
              <SelectContent>{points.map((p) => <SelectItem key={p.id} value={p.id}>{p.name} — {p.city}</SelectItem>)}</SelectContent>
            </Select>
          </div>
          <div className="col-span-2"><Label>Article (tel qu'affiché en boutique)</Label><Input className="mt-1" value={f.label} onChange={(e) => upd("label", e.target.value)} data-testid="offer-label" /></div>
          <div><Label>Marque</Label><Input className="mt-1" value={f.brand} onChange={(e) => upd("brand", e.target.value)} /></div>
          <div><Label>Catégorie</Label><Input className="mt-1" value={f.category} onChange={(e) => upd("category", e.target.value)} /></div>
          <div><Label>Prix constaté</Label><Input className="mt-1" type="number" min="0" value={f.unit_price} onChange={(e) => upd("unit_price", e.target.value)} data-testid="offer-price" /></div>
          <div><Label>Quantité disponible</Label><Input className="mt-1" type="number" min="0" value={f.qty_available} onChange={(e) => upd("qty_available", e.target.value)} /></div>
          <div><Label>Délai (jours)</Label><Input className="mt-1" type="number" min="0" value={f.lead_time_days} onChange={(e) => upd("lead_time_days", e.target.value)} /></div>
          <label className="flex items-center gap-2 text-sm mt-6"><input type="checkbox" checked={f.stock_is_approx} onChange={(e) => upd("stock_is_approx", e.target.checked)} /> Quantité approximative</label>
          <div className="col-span-2"><Label>Conditions d'approvisionnement</Label><Input className="mt-1" value={f.conditions} onChange={(e) => upd("conditions", e.target.value)} /></div>
        </div>
        <Button className="rounded-full mt-2" onClick={save} data-testid="offer-save">Enregistrer</Button>
      </DialogContent>
    </Dialog>
  );
}

function MatchDialog({ offer, onClose }) {
  const [rows, setRows] = useState(null);
  const load = useCallback(() => {
    api.get(`/offers/${offer.id}/suggestions`).then((r) => setRows(r.data.suggestions)).catch((e) => { toast.error(apiErr(e)); setRows([]); });
  }, [offer.id]);
  useEffect(load, [load]);
  const decide = async (pid, status) => {
    try { await api.post(`/offers/${offer.id}/matches`, { product_id: pid, status }); toast.success(status === "CONFIRMED" ? "Rapprochement confirmé" : "Suggestion écartée"); load(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
        <DialogHeader><DialogTitle>Rapprochement : {offer.label}</DialogTitle>
          <DialogDescription>Vérifiez chaque suggestion : une ressemblance de nom ne suffit pas.</DialogDescription></DialogHeader>
        {rows === null ? <Loading /> : rows.length === 0 ? <EmptyState title="Aucun produit similaire" /> : (
          <ul className="space-y-2" data-testid="match-list">
            {rows.map((s) => {
              const [label, cls] = LEVELS[s.level];
              return (
                <li key={s.product.id} className="border rounded-lg p-3 text-sm">
                  <div className="flex justify-between gap-2">
                    <div><b>{s.product.name}</b><div className="text-xs text-muted-foreground">{s.product.shop_name} · {s.product.category}</div></div>
                    <div className={`text-xs font-semibold ${cls}`}>{label} ({Math.round(s.score * 100)} %)</div>
                  </div>
                  {s.reasons.length > 0 && <p className="text-xs mt-1">✓ {s.reasons.join(" · ")}</p>}
                  {s.conflicts.length > 0 && <p className="text-xs mt-1 text-red-700">✗ {s.conflicts.join(" · ")}</p>}
                  <div className="flex gap-2 mt-2">
                    {s.match_status === "CONFIRMED" ? <span className="text-xs text-green-700 font-semibold">Confirmé</span> : (
                      <Button size="sm" className="rounded-full" disabled={s.conflicts.length > 0} onClick={() => decide(s.product.id, "CONFIRMED")}>Confirmer</Button>
                    )}
                    <Button size="sm" variant="outline" className="rounded-full" onClick={() => decide(s.product.id, "REJECTED")}>Écarter</Button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function MerchantOffers() {
  const [offers, setOffers] = useState(undefined);
  const [points, setPoints] = useState([]);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [matching, setMatching] = useState(null);

  const load = useCallback(() => {
    api.get("/offers", { params: { mine: true, q: q || undefined } }).then((r) => setOffers(r.data.offers)).catch(() => setOffers([]));
  }, [q]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { api.get("/sale-points", { params: { mine: true } }).then((r) => setPoints(r.data.sale_points)).catch(() => {}); }, []);

  const patch = async (o, body, msg) => {
    try { await api.put(`/offers/${o.id}`, body); toast.success(msg); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  const changePrice = (o) => {
    const v = window.prompt(`Nouveau prix constaté pour « ${o.label} » (${o.currency})`, o.unit_price);
    if (v === null) return;
    const price = Number(v);
    if (!(price > 0)) { toast.error("Prix invalide"); return; }
    patch(o, { unit_price: price }, "Prix mis à jour");
  };

  if (offers === undefined) return <Loading />;
  return (
    <div>
      <PageHeader title="Offres fournisseurs" subtitle="Où acheter chaque article, à quel prix et en quelle quantité" />
      <div className="flex gap-2 mb-3">
        <Input placeholder="Rechercher un article" value={q} onChange={(e) => setQ(e.target.value)} className="max-w-xs" data-testid="offer-search" />
        <Button className="rounded-full ml-auto" size="sm" onClick={() => setOpen(true)} disabled={!points.length} data-testid="offer-new">Ajouter une offre</Button>
      </div>
      {!points.length && <p className="text-xs text-muted-foreground mb-3">Enregistrez d'abord un point de vente dans « Approvisionnement ».</p>}
      {offers.length === 0 ? <EmptyState title="Aucune offre" /> : (
        <Table data-testid="offer-table">
          <TableHeader><TableRow><TableHead>Article</TableHead><TableHead>Point de vente</TableHead><TableHead>Prix</TableHead><TableHead>Stock</TableHead><TableHead /></TableRow></TableHeader>
          <TableBody>
            {offers.map((o) => (
              <TableRow key={o.id} className={o.available ? "" : "opacity-60"}>
                <TableCell>{o.label}<div className="text-xs text-muted-foreground">{[o.brand, o.category].filter(Boolean).join(" · ")}</div></TableCell>
                <TableCell>{o.sale_point?.name}<div className="text-xs text-muted-foreground">{o.sale_point?.city}</div></TableCell>
                <TableCell>{o.unit_price} {o.currency}<div className="text-[11px] text-muted-foreground">vu le {String(o.price_checked_at).slice(0, 10)}</div></TableCell>
                <TableCell>{o.available ? (o.qty_available ?? "—") : "Indisponible"}{o.stock_is_approx && o.available ? " ~" : ""}</TableCell>
                <TableCell className="space-x-1 whitespace-nowrap">
                  <Button size="sm" variant="outline" onClick={() => changePrice(o)}>Prix</Button>
                  <Button size="sm" variant="outline" onClick={() => patch(o, { available: !o.available }, "Disponibilité mise à jour")}>{o.available ? "Épuisé" : "Disponible"}</Button>
                  <Button size="sm" variant="outline" onClick={() => setMatching(o)} data-testid="offer-match">Rapprocher</Button>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      <OfferDialog open={open} onOpenChange={setOpen} points={points} onSaved={load} />
      {matching && <MatchDialog offer={matching} onClose={() => setMatching(null)} />}
    </div>
  );
}
