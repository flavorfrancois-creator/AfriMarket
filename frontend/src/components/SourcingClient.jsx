import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { Button } from "@/components/ui/button";

const fmt = (v, cur) => `${Number(v).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} ${cur}`;

/** Client side of price changes: shows old/new price, the difference only, and accept / refuse. Renders nothing when empty. */
export function PriceApprovals() {
  const [orders, setOrders] = useState([]);
  const [busy, setBusy] = useState(null);
  const load = useCallback(() => api.get("/sourcing-orders-mine").then((r) => setOrders(r.data.sourcing_orders)).catch(() => setOrders([])), []);
  useEffect(() => { load(); }, [load]);

  const pending = orders.flatMap((o) => o.items.flatMap((i) => i.price_changes
    .filter((c) => ["PENDING", "AWAITING_FUNDS"].includes(c.status)).map((c) => ({ o, i, c }))));
  if (!pending.length) return null;

  const respond = async (c, accept) => {
    if (!accept && !window.confirm("Refuser ce prix annulera cet article. Il sera remboursé sur votre portefeuille.")) return;
    setBusy(c.id);
    try {
      const { data } = await api.post(`/price-changes/${c.id}/respond`, { accept });
      if (data.result === "AWAITING_FUNDS") toast.warning(`Solde insuffisant : il manque ${fmt(data.missing, data.currency)}. Approvisionnez votre portefeuille puis réessayez.`);
      else toast.success(accept ? "Nouveau prix accepté" : "Article annulé et remboursé");
      load();
    } catch (e) { toast.error(apiErr(e)); }
    setBusy(null);
  };

  return (
    <div className="mb-4 space-y-2" data-testid="price-approvals">
      {pending.map(({ o, i, c }) => (
        <div key={c.id} className="border border-amber-300 bg-amber-50 rounded-xl p-3 text-sm" data-testid={`price-change-${c.id}`}>
          <div className="font-semibold">Prix modifié — commande {o.order_ref}</div>
          <div>{i.name} × {c.qty}</div>
          <div className="text-xs mt-1">
            Ancien prix : <b>{fmt(c.old_unit_price, c.currency)}</b> · Nouveau prix : <b>{fmt(c.new_unit_price, c.currency)}</b> ·
            Différence : <b>{fmt(c.difference, c.currency)}</b>
          </div>
          <div className="text-xs">Seule la différence de <b>{fmt(c.difference, c.currency)}</b> sera débitée de votre portefeuille.</div>
          {c.status === "AWAITING_FUNDS" && <div className="text-xs text-red-700">Solde insuffisant : approvisionnez votre portefeuille.</div>}
          <div className="flex gap-2 mt-2">
            <Button size="sm" className="rounded-full" disabled={busy === c.id} onClick={() => respond(c, true)} data-testid={`price-accept-${c.id}`}>Accepter</Button>
            <Button size="sm" variant="outline" className="rounded-full text-destructive" disabled={busy === c.id} onClick={() => respond(c, false)} data-testid={`price-refuse-${c.id}`}>Refuser</Button>
          </div>
        </div>
      ))}
    </div>
  );
}

const CANCEL_STATES = { CANCELLATION_PENDING: "Annulation en attente", REFUND_PENDING: "Remboursement en attente", REFUNDED: "Remboursement effectué" };

function CancelPanel({ so, onDone }) {
  const [pv, setPv] = useState(null);
  const [busy, setBusy] = useState(false);
  const open = async () => {
    try { setPv((await api.get(`/sourcing-orders-mine/${so.id}/cancellation-preview`)).data.preview); }
    catch (e) { toast.error(apiErr(e)); }
  };
  const confirm = async () => {
    setBusy(true);
    try {
      await api.post(`/sourcing-orders-mine/${so.id}/cancel`, { expected_refund: pv.refund });
      toast.success("Commande annulée et remboursée"); setPv(null); onDone();
    } catch (e) { toast.error(apiErr(e)); if (e?.response?.status === 409) open(); }
    setBusy(false);
  };
  if (!pv) return <Button size="sm" variant="outline" className="rounded-full text-destructive" onClick={open} data-testid={`sc-cancel-${so.order_ref}`}>Annuler la commande</Button>;
  const cur = pv.currency;
  const row = (label, v, bold) => <div className={`flex justify-between ${bold ? "font-semibold border-t pt-1 mt-1" : ""}`}><span>{label}</span><span>{fmt(v, cur)}</span></div>;
  return (
    <div className="border rounded-lg p-3 mt-2 text-xs max-w-sm" data-testid="cancel-preview">
      {row("Montant initial de la commande", pv.initial_total)}
      {row("Articles à rembourser", pv.goods_to_refund)}
      {row("Frais de livraison", pv.delivery_fee)}
      {row(`Pénalité d'annulation (${pv.delivery_penalty_pct}% des frais de livraison)`, -pv.delivery_penalty)}
      {row("Frais d'opération", -pv.operation_fee)}
      {row("Montant remboursé", pv.refund, true)}
      {pv.rules_missing && <p className="text-amber-700 mt-1">Aucune règle de pénalité n'est configurée pour ce pays.</p>}
      <div className="flex gap-2 mt-2">
        <Button size="sm" variant="destructive" disabled={busy} onClick={confirm} data-testid="cancel-confirm">Confirmer l'annulation</Button>
        <Button size="sm" variant="outline" onClick={() => setPv(null)}>Retour</Button>
      </div>
    </div>
  );
}

/** Orders being sourced by a dependent seller: item statuses and full cancellation with a transparent refund breakdown. */
export function SourcingOrdersPanel() {
  const [orders, setOrders] = useState([]);
  const load = useCallback(() => api.get("/sourcing-orders-mine").then((r) => setOrders(r.data.sourcing_orders)).catch(() => setOrders([])), []);
  useEffect(() => { load(); }, [load]);
  if (!orders.length) return null;
  return (
    <div className="mb-4 space-y-2" data-testid="sourcing-orders-panel">
      {orders.map((o) => (
        <div key={o.id} className="border rounded-xl p-3 text-sm">
          <div className="flex justify-between flex-wrap gap-2">
            <b>Commande {o.order_ref} — approvisionnement</b>
            <span className="text-xs">{o.cancellation ? CANCEL_STATES[o.cancellation.status] : o.status}</span>
          </div>
          <ul className="text-xs mt-1">{o.items.map((i) => <li key={i.id}>{i.qty} × {i.name} — {i.status}</li>)}</ul>
          {!o.cancellation && !["CANCELLED", "IN_DELIVERY", "DELIVERED"].includes(o.status) && <div className="mt-2"><CancelPanel so={o} onDone={load} /></div>}
        </div>
      ))}
    </div>
  );
}
