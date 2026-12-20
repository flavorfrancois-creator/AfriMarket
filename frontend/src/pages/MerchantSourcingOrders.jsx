import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

const ORDER_LABELS = {
  ACCEPTED: "Acceptée", SOURCING_PLANNED: "Plan établi", SOURCING_IN_PROGRESS: "Approvisionnement en cours",
  AWAITING_CLIENT_APPROVAL: "En attente d'approbation du client", AWAITING_EXTRA_PAYMENT: "En attente de paiement complémentaire",
  SOURCED: "Approvisionnement terminé", IN_DELIVERY: "En livraison", DELIVERED: "Livrée", CANCELLED: "Annulée",
};
const ITEM_LABELS = {
  TO_SOURCE: "À acheter", PENDING_PRICE_APPROVAL: "Prix en attente du client", AWAITING_FUNDS: "Fonds insuffisants",
  PURCHASED: "Acheté", UNAVAILABLE: "Indisponible", CANCELLED: "Annulé",
};
const EVENT_LABELS = {
  ACCEPTED: "Commande acceptée", PURCHASED: "Article acheté", UNAVAILABLE: "Article indisponible", PRICE_INCREASE_PROPOSED: "Hausse de prix proposée",
  PRICE_DECREASE: "Baisse de prix remboursée", PRICE_ACCEPTED: "Prix accepté", AWAITING_FUNDS: "Fonds insuffisants",
  ITEM_CANCELLED: "Article annulé", SALE_POINT_CHANGED: "Changement de boutique",
  DELIVERY_STARTED: "Livraison démarrée", DELIVERED: "Commande livrée",
};
const fmt = (v, cur) => `${Number(v).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} ${cur}`;

function ItemRow({ so, item, salePoints, refresh }) {
  const [price, setPrice] = useState("");
  const [target, setTarget] = useState("");
  const act = async (path, body, ok) => {
    try { await api.post(`/sourcing-orders/${so.id}/items/${item.id}/${path}`, body); if (ok) toast.success(ok); refresh(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  const report = async () => {
    try {
      const { data } = await api.post(`/sourcing-orders/${so.id}/items/${item.id}/report-price`, { observed_unit_price: Number(price) });
      toast.success({ UNCHANGED: "Prix inchangé", REFUNDED: "Baisse de prix : le client a été crédité", PENDING_APPROVAL: "Demande envoyée au client" }[data.result]);
      setPrice(""); refresh();
    } catch (e) { toast.error(apiErr(e)); }
  };
  const open = item.status === "TO_SOURCE";
  return (
    <li className="border rounded-lg p-3 text-sm" data-testid={`item-${item.id}`}>
      <div className="flex justify-between gap-2 flex-wrap">
        <div><b>{item.qty} × {item.name}</b> {item.variant_label && <span className="text-xs text-muted-foreground">{item.variant_label}</span>}
          <div className="text-xs text-muted-foreground">
            {item.sale_point ? `${item.sale_point.name} — ${[item.sale_point.address, item.sale_point.city].filter(Boolean).join(", ")}` : "Point de vente non défini"}
          </div></div>
        <div className="text-right"><div>{fmt(item.unit_price, item.currency)} / unité</div>
          {item.unit_price !== item.initial_unit_price && <div className="text-xs text-muted-foreground">prix initial {fmt(item.initial_unit_price, item.currency)}</div>}
          <span className="text-[11px] bg-accent px-2 py-0.5 rounded-full">{ITEM_LABELS[item.status]}</span></div>
      </div>
      {(open || item.status === "UNAVAILABLE") && (
        <div className="flex flex-wrap gap-2 mt-2 items-center">
          {open && (<>
            <Input className="w-32 h-8" type="number" min="0" placeholder="Prix constaté" value={price} onChange={(e) => setPrice(e.target.value)} data-testid={`price-input-${item.id}`} />
            <Button size="sm" variant="outline" disabled={!price} onClick={report}>Signaler le prix</Button>
            <Button size="sm" onClick={() => act("purchase", null, "Article marqué acheté")} data-testid={`purchase-${item.id}`}>Acheté</Button>
            <Button size="sm" variant="outline" onClick={() => act("unavailable", null, "Article marqué indisponible")}>Indisponible</Button>
          </>)}
          <select className="h-8 border rounded-md text-xs px-1 bg-background" value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="">Changer de boutique…</option>
            {salePoints.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <Button size="sm" variant="outline" disabled={!target} onClick={() => act("transfer", { sale_point_id: target, reason: "Changement de point d'approvisionnement" }, "Point d'approvisionnement modifié")}>Transférer</Button>
          {item.status === "UNAVAILABLE" && <Button size="sm" variant="outline" className="text-destructive"
            onClick={() => window.confirm("Annuler cet article ? Le client sera remboursé de cet article uniquement.") && act("cancel", null, "Article annulé et remboursé")}>Annuler l'article</Button>}
        </div>
      )}
    </li>
  );
}

export function MerchantSourcingOrders() {
  const [list, setList] = useState(null);
  const [sel, setSel] = useState(null);
  const [detail, setDetail] = useState(null);
  const [salePoints, setSalePoints] = useState([]);
  const [orderId, setOrderId] = useState("");

  const loadList = useCallback(() => api.get("/sourcing-orders").then((r) => setList(r.data.sourcing_orders)).catch(() => setList([])), []);
  const loadDetail = useCallback((id) => api.get(`/sourcing-orders/${id}`).then((r) => setDetail(r.data)).catch((e) => toast.error(apiErr(e))), []);
  useEffect(() => { loadList(); api.get("/sale-points").then((r) => setSalePoints(r.data.sale_points || [])).catch(() => {}); }, [loadList]);
  useEffect(() => { if (sel) loadDetail(sel); }, [sel, loadDetail]);

  const refresh = () => { loadList(); if (sel) loadDetail(sel); };
  const delivery = async (path, ok) => {
    try { await api.post(`/sourcing-orders/${sel}/${path}`); toast.success(ok); refresh(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  const create = async () => {
    try {
      const { data } = await api.post("/sourcing-orders", { order_id: orderId.trim() });
      toast.success(data.created ? "Commande acceptée" : "Espace déjà ouvert"); setOrderId(""); loadList(); setSel(data.sourcing_order.id);
    } catch (e) { toast.error(apiErr(e)); }
  };
  if (list === null) return <Loading />;
  const so = detail?.sourcing_order;
  return (
    <div>
      <PageHeader title="Commandes à approvisionner" subtitle="Espace de travail du commercial dépendant" />
      <div className="flex gap-2 mb-4 max-w-md">
        <Input placeholder="Identifiant de la commande à accepter" value={orderId} onChange={(e) => setOrderId(e.target.value)} />
        <Button onClick={create} disabled={!orderId.trim()}>Accepter</Button>
      </div>
      <div className="grid lg:grid-cols-3 gap-4">
        <div className="space-y-2">
          {list.length === 0 ? <EmptyState title="Aucune commande acceptée" /> : list.map((o) => (
            <button key={o.id} type="button" onClick={() => setSel(o.id)} className={`w-full text-left border rounded-lg p-3 text-sm ${sel === o.id ? "border-primary" : ""}`} data-testid={`so-${o.order_ref}`}>
              <div className="font-mono font-semibold">{o.order_ref}</div>
              <div className="text-xs text-muted-foreground">{ORDER_LABELS[o.status] || o.status}{o.partially_cancelled ? " · partiellement annulée" : ""}</div>
            </button>
          ))}
        </div>
        <div className="lg:col-span-2">
          {!so ? <EmptyState title="Sélectionnez une commande" /> : (
            <div className="space-y-3">
              <div className="font-semibold">Commande {so.order_ref} — {ORDER_LABELS[so.status] || so.status}</div>
              {so.status === "SOURCED" && (
                <Button onClick={() => window.confirm("Démarrer la livraison ? La commande ne pourra plus être annulée.") && delivery("start-delivery", "Livraison démarrée")} data-testid="start-delivery">Démarrer la livraison</Button>
              )}
              {so.status === "IN_DELIVERY" && (
                <Button onClick={() => window.confirm("Confirmer que la commande a été remise au client ?") && delivery("complete-delivery", "Commande livrée")} data-testid="complete-delivery">Marquer comme livrée</Button>
              )}
              <ul className="space-y-2">{so.items.map((i) => <ItemRow key={i.id} so={so} item={i} salePoints={salePoints} refresh={refresh} />)}</ul>
              <div>
                <div className="text-sm font-semibold mb-1">Historique</div>
                <ul className="text-xs space-y-0.5">{detail.events.map((e) => <li key={e.id}>{e.created_at?.slice(0, 16).replace("T", " ")} — {EVENT_LABELS[e.kind] || e.kind}</li>)}</ul>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
