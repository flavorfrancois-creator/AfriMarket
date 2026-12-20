import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { EmptyState } from "@/components/common";

const LABEL = { PENDING: "En attente de paiement", AWAITING_CONFIRMATION: "Paiement à confirmer", CREDITING: "Crédit en cours", CREDITED: "Crédité", FAILED: "Échoué" };

// Monity World widget: the popup result is only a claim; the server decides whether to credit.
export function TopupPanel({ currency, onDone }) {
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [list, setList] = useState([]);
  const pending = useRef(null);
  const load = useCallback(() => api.get("/wallet/topups").then((r) => setList(r.data.topups)).catch(() => {}), []);
  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    const onMsg = async (e) => {
      const p = pending.current;
      if (!p || e.origin !== p.origin || !e.data || e.data.type !== "monity:result") return;
      const r = e.data.result || {};
      pending.current = null;
      try {
        const res = await api.post(`/wallet/topups/${p.id}/result`, { status: r.status, transaction_id: r.transaction_id, reason: r.reason });
        const st = res.data.topup.status;
        toast[st === "FAILED" ? "error" : "success"](st === "CREDITED" ? "Portefeuille rechargé" : st === "FAILED" ? "Paiement échoué" : "Paiement reçu, en attente de confirmation");
      } catch (err) { toast.error(apiErr(err)); }
      load(); onDone && onDone();
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [load, onDone]);

  const start = async () => {
    setBusy(true);
    try {
      const { data } = await api.post("/wallet/topups", { amount: Number(amount) });
      const { topup, widget } = data;
      const q = new URLSearchParams({ phone: widget.phone, email: widget.email, amount: String(topup.amount), currency: topup.currency, ref: topup.ref, embed: "1" });
      const w = window.open(`${widget.origin}/ecommerce/${widget.link}?${q}`, "monity_pay", "width=460,height=720");
      if (!w) toast.error("Autorisez les fenêtres pop-up pour payer.");
      else pending.current = { id: topup.id, origin: widget.origin };
      load();
    } catch (err) { toast.error(apiErr(err)); }
    setBusy(false);
  };

  return (
    <div className="bg-card border border-border rounded-xl p-4 mb-6" data-testid="topup-panel">
      <h2 className="font-display font-bold mb-2">Recharger avec Monity World</h2>
      <div className="flex gap-2 max-w-sm">
        <Input type="number" min="0" step="0.01" placeholder={`Montant (${currency || ""})`} value={amount} onChange={(e) => setAmount(e.target.value)} />
        <Button onClick={start} disabled={busy || !(Number(amount) > 0)}>Payer</Button>
      </div>
      {list.length > 0 && (
        <ul className="mt-3 text-xs space-y-1">
          {list.slice(0, 5).map((t) => <li key={t.id}>{t.ref} · {t.amount} {t.currency} · {LABEL[t.status] || t.status}</li>)}
        </ul>
      )}
    </div>
  );
}

export function AdminTopups() {
  const [rows, setRows] = useState(null);
  const load = useCallback(() => api.get("/admin/wallet-topups").then((r) => setRows(r.data.topups)).catch(() => setRows([])), []);
  useEffect(() => { load(); }, [load]);
  const act = async (id, what, tx) => {
    try { await api.post(`/admin/wallet-topups/${id}/${what}`, what === "confirm" ? { transaction_id: tx || null } : {}); toast.success("Fait"); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  if (!rows) return null;
  if (!rows.length) return <EmptyState title="Aucun rechargement à confirmer" />;
  return (
    <div className="bg-card border border-border rounded-xl overflow-x-auto">
      <p className="text-xs text-muted-foreground p-3">Monity World n'envoie le webhook qu'une fois : en cas de webhook perdu, vérifiez la transaction dans Monity World avant de confirmer : le crédit n'est appliqué qu'une fois.</p>
      <Table>
        <TableHeader><TableRow><TableHead>Réf.</TableHead><TableHead>Montant</TableHead><TableHead>Transaction Monity</TableHead><TableHead /></TableRow></TableHeader>
        <TableBody>
          {rows.map((t) => (
            <TableRow key={t.id}>
              <TableCell className="text-xs">{t.ref}</TableCell>
              <TableCell className="font-mono">{t.amount} {t.currency}</TableCell>
              <TableCell className="font-mono text-xs">{t.provider_tx || "— (webhook non reçu)"}</TableCell>
              <TableCell className="text-right space-x-2">
                <Button size="sm" onClick={() => act(t.id, "confirm", t.provider_tx || window.prompt("Identifiant de transaction Monity World"))}>Confirmer</Button>
                <Button size="sm" variant="outline" onClick={() => act(t.id, "reject")}>Rejeter</Button>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
