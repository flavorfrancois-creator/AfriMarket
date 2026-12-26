import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { AdminTopups } from "@/components/WalletTopup";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const STATUS = {
  ACCEPTED: "Acceptées", SOURCING_PLANNED: "Plan établi", SOURCING_IN_PROGRESS: "En approvisionnement",
  AWAITING_CLIENT_APPROVAL: "En attente d'approbation client", AWAITING_EXTRA_PAYMENT: "En attente de paiement complémentaire",
  SOURCED: "Approvisionnées", IN_DELIVERY: "En livraison", DELIVERED: "Livrées", CANCELLED: "Annulées",
};
const CANCEL = { CANCELLATION_PENDING: "Annulation en attente", REFUND_PENDING: "Remboursement en attente", REFUNDED: "Remboursée" };
const KIND = { MESSAGING_PROBLEM: "Envoi e-mail/SMS", REFUND_PROBLEM: "Remboursement", FINANCIAL_ANOMALY: "Anomalie financière", DISPUTE: "Litige", SOURCING_PROBLEM: "Approvisionnement" };
const fmt = (v, cur) => `${Number(v).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} ${cur}`;

function OrderDetail({ id, onClose, onChanged }) {
  const [d, setD] = useState(null);
  useEffect(() => { api.get(`/admin/sourcing/orders/${id}`).then((r) => setD(r.data)).catch((e) => toast.error(apiErr(e))); }, [id]);
  const resume = async () => {
    try { await api.post(`/admin/sourcing-cancellations/${id}/resume`); toast.success("Remboursement finalisé"); onChanged(); onClose(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  const so = d?.sourcing_order;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
        <DialogHeader><DialogTitle>Commande {so?.order_ref}</DialogTitle></DialogHeader>
        {!d ? <Loading /> : (
          <div className="space-y-4 text-sm">
            <div>{STATUS[so.status] || so.status}{so.cancellation && <b> · {CANCEL[so.cancellation.status]}</b>}</div>
            <Table><TableHeader><TableRow><TableHead>Article</TableHead><TableHead>Qté</TableHead><TableHead>Prix</TableHead><TableHead>Boutique</TableHead><TableHead>Statut</TableHead></TableRow></TableHeader>
              <TableBody>{so.items.map((i) => (
                <TableRow key={i.id}><TableCell>{i.name}</TableCell><TableCell>{i.qty}</TableCell>
                  <TableCell>{fmt(i.unit_price, i.currency)}{i.unit_price !== i.initial_unit_price && <span className="text-xs text-muted-foreground"> (initial {fmt(i.initial_unit_price, i.currency)})</span>}</TableCell>
                  <TableCell>{i.sale_point?.name || "—"}</TableCell><TableCell>{i.status}</TableCell></TableRow>))}</TableBody></Table>
            <div><div className="font-semibold mb-1">Écritures financières</div>
              {d.ledger.length === 0 ? <p className="text-xs text-muted-foreground">Aucune écriture.</p> : (
                <ul className="text-xs space-y-0.5">{d.ledger.map((e) => <li key={e.id}>{e.created_at?.slice(0, 16).replace("T", " ")} — {e.kind} — {e.direction === "CREDIT" ? "+" : "−"}{fmt(e.amount, e.currency)} — {e.description}</li>)}</ul>)}</div>
            <div><div className="font-semibold mb-1">Historique</div>
              <ul className="text-xs space-y-0.5">{d.events.map((e) => <li key={e.id}>{e.created_at?.slice(0, 16).replace("T", " ")} — {e.kind}</li>)}</ul></div>
            {so.cancellation && so.cancellation.status !== "REFUNDED" && <Button onClick={resume} data-testid="resume-refund">Finaliser le remboursement</Button>}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Orders() {
  const [data, setData] = useState(null);
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(null);
  const load = useCallback(() => api.get("/admin/sourcing/orders", { params: { status: status || undefined, q: q || undefined } }).then((r) => setData(r.data)).catch(() => setData({ counts: {}, orders: [] })), [status, q]);
  useEffect(() => { load(); }, [load]);
  if (!data) return <Loading />;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant={status ? "outline" : "default"} onClick={() => setStatus("")}>Toutes</Button>
        {Object.keys(STATUS).map((s) => <Button key={s} size="sm" variant={status === s ? "default" : "outline"} onClick={() => setStatus(s)}>{STATUS[s]} ({data.counts[s] || 0})</Button>)}
        <Input className="w-40 h-8" placeholder="Référence" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {data.orders.length === 0 ? <EmptyState title="Aucune commande" /> : (
        <Table><TableHeader><TableRow><TableHead>Réf.</TableHead><TableHead>Statut</TableHead><TableHead>Annulation</TableHead><TableHead>Mise à jour</TableHead></TableRow></TableHeader>
          <TableBody>{data.orders.map((o) => (
            <TableRow key={o.id} className="cursor-pointer" onClick={() => setOpen(o.id)} data-testid={`as-${o.order_ref}`}>
              <TableCell className="font-mono">{o.order_ref}</TableCell><TableCell>{STATUS[o.status] || o.status}{o.partially_cancelled ? " · partielle" : ""}</TableCell>
              <TableCell>{o.cancellation_status ? CANCEL[o.cancellation_status] : "—"}</TableCell><TableCell>{o.updated_at?.slice(0, 16).replace("T", " ")}</TableCell></TableRow>))}</TableBody></Table>
      )}
      {open && <OrderDetail id={open} onClose={() => setOpen(null)} onChanged={load} />}
    </div>
  );
}

function Refunds() {
  const [d, setD] = useState(null);
  useEffect(() => { api.get("/admin/sourcing/refunds").then((r) => setD(r.data)).catch(() => setD({ entries: [], pending: [], totals: [] })); }, []);
  if (!d) return <Loading />;
  return (
    <div className="space-y-3 text-sm">
      {d.pending.length > 0 && <div className="border border-amber-300 bg-amber-50 rounded-lg p-2">En attente : {d.pending.map((p) => `${p.order_ref} (${CANCEL[p.status]})`).join(", ")}</div>}
      <div className="flex flex-wrap gap-2">{d.totals.map((t) => <span key={t.currency + t.kind} className="bg-accent rounded-full px-3 py-1 text-xs">{t.kind} : {fmt(t.amount, t.currency)}</span>)}</div>
      {d.entries.length === 0 ? <EmptyState title="Aucun remboursement" /> : (
        <Table><TableHeader><TableRow><TableHead>Date</TableHead><TableHead>Type</TableHead><TableHead>Montant</TableHead><TableHead>Description</TableHead></TableRow></TableHeader>
          <TableBody>{d.entries.map((e) => <TableRow key={e.id}><TableCell>{e.created_at?.slice(0, 16).replace("T", " ")}</TableCell><TableCell>{e.kind}</TableCell>
            <TableCell>{e.direction === "CREDIT" ? "+" : "−"}{fmt(e.amount, e.currency)}</TableCell><TableCell>{e.description}</TableCell></TableRow>)}</TableBody></Table>
      )}
    </div>
  );
}

function Alerts() {
  const [rows, setRows] = useState(null);
  const load = useCallback(() => api.get("/admin/alerts", { params: { status: "OPEN" } }).then((r) => setRows(r.data.alerts)).catch(() => setRows([])), []);
  useEffect(() => { load(); }, [load]);
  const resolve = async (a) => {
    const note = window.prompt("Note de résolution (facultatif)") ?? null;
    if (note === null) return;
    try { await api.post(`/admin/alerts/${a.id}/resolve`, { note }); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  const reconcile = async () => {
    try { const { data } = await api.post("/admin/sourcing/reconcile"); toast[data.anomalies.length ? "warning" : "success"](data.anomalies.length ? `${data.anomalies.length} anomalie(s) détectée(s)` : "Aucune anomalie"); load(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  if (!rows) return <Loading />;
  return (
    <div className="space-y-3">
      <Button size="sm" variant="outline" onClick={reconcile} data-testid="reconcile">Lancer le contrôle financier</Button>
      {rows.length === 0 ? <EmptyState title="Aucune alerte ouverte" /> : rows.map((a) => (
        <div key={a.id} className="border rounded-lg p-3 text-sm flex justify-between gap-3 items-center">
          <div><span className="text-[11px] bg-accent rounded-full px-2 py-0.5 mr-2">{KIND[a.kind]}</span>{a.message}<div className="text-xs text-muted-foreground">{a.created_at?.slice(0, 16).replace("T", " ")}</div></div>
          <Button size="sm" variant="outline" onClick={() => resolve(a)}>Résoudre</Button>
        </div>
      ))}
    </div>
  );
}

export function AdminSourcing() {
  return (
    <div>
      <PageHeader title="Commandes d'approvisionnement" subtitle="Suivi, remboursements et alertes" />
      <Tabs defaultValue="orders">
        <TabsList><TabsTrigger value="orders">Commandes</TabsTrigger><TabsTrigger value="refunds">Remboursements</TabsTrigger><TabsTrigger value="alerts">Alertes</TabsTrigger><TabsTrigger value="topups">Rechargements</TabsTrigger></TabsList>
        <TabsContent value="orders"><Orders /></TabsContent>
        <TabsContent value="refunds"><Refunds /></TabsContent>
        <TabsContent value="alerts"><Alerts /></TabsContent>
        <TabsContent value="topups"><AdminTopups /></TabsContent>
      </Tabs>
    </div>
  );
}
