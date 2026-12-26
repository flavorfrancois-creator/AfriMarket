import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

const TICKET = { OPEN: "Ouvert", IN_PROGRESS: "En cours", RESOLVED: "Résolu", CLOSED: "Clos" };
const INCIDENT = { OPEN: "Ouvert", INVESTIGATING: "Investigation", MITIGATED: "Contenu", CLOSED: "Clos" };
const SEVERITY = { LOW: "Faible", MEDIUM: "Moyenne", HIGH: "Élevée", CRITICAL: "Critique" };

function Select({ value, onChange, options, testid }) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} className="h-9 rounded-md border border-input bg-background px-2 text-sm" data-testid={testid}>
      {Object.entries(options).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
    </select>
  );
}

function Tickets() {
  const [rows, setRows] = useState(null);
  const [reply, setReply] = useState({});
  const load = useCallback(() => api.get("/admin/support/tickets").then((r) => setRows(r.data)).catch((e) => toast.error(apiErr(e))), []);
  useEffect(() => { load(); }, [load]);
  const update = async (id, body) => {
    try { await api.put(`/admin/support/tickets/${id}`, body); setReply((p) => ({ ...p, [id]: "" })); load(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  if (!rows) return <Loading />;
  if (!rows.length) return <EmptyState title="Aucun ticket" />;
  return (
    <div className="space-y-3">
      {rows.map((t) => (
        <div key={t.id} className="bg-card border border-border rounded-xl p-4" data-testid={`ticket-${t.id}`}>
          <div className="flex justify-between gap-3 items-start">
            <div><div className="font-semibold">{t.subject}</div><div className="text-xs text-muted-foreground">{t.user_email} · {new Date(t.created_at).toLocaleString("fr-FR")}</div></div>
            <Select value={t.status} onChange={(v) => update(t.id, { status: v })} options={TICKET} testid={`ticket-status-${t.id}`} />
          </div>
          <div className="mt-3 space-y-1.5 text-sm">
            {t.messages.map((m, i) => <div key={i} className={m.from === "STAFF" ? "text-primary" : ""}><b>{m.from === "STAFF" ? "Support" : "Client"} :</b> {m.text}</div>)}
          </div>
          <div className="mt-3 flex gap-2">
            <Input value={reply[t.id] || ""} onChange={(e) => setReply({ ...reply, [t.id]: e.target.value })} placeholder="Répondre…" />
            <Button disabled={!(reply[t.id] || "").trim()} onClick={() => update(t.id, { reply: reply[t.id] })}>Envoyer</Button>
          </div>
        </div>
      ))}
    </div>
  );
}

function Incidents() {
  const [rows, setRows] = useState(null);
  const [f, setF] = useState({ title: "", severity: "MEDIUM", description: "" });
  const [note, setNote] = useState({});
  const load = useCallback(() => api.get("/admin/incidents").then((r) => setRows(r.data)).catch((e) => toast.error(apiErr(e))), []);
  useEffect(() => { load(); }, [load]);
  const create = async () => {
    try { await api.post("/admin/incidents", f); setF({ title: "", severity: "MEDIUM", description: "" }); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  const update = async (id, body) => {
    try { await api.put(`/admin/incidents/${id}`, body); setNote((p) => ({ ...p, [id]: "" })); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div className="space-y-4">
      <div className="bg-card border border-border rounded-xl p-4 flex flex-wrap gap-2 items-end">
        <Input className="flex-1 min-w-48" value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} placeholder="Titre de l'incident" data-testid="incident-title" />
        <Select value={f.severity} onChange={(v) => setF({ ...f, severity: v })} options={SEVERITY} testid="incident-severity" />
        <Button disabled={!f.title.trim()} onClick={create} data-testid="incident-create">Déclarer</Button>
      </div>
      {!rows ? <Loading /> : !rows.length ? <EmptyState title="Aucun incident" /> : rows.map((i) => (
        <div key={i.id} className="bg-card border border-border rounded-xl p-4" data-testid={`incident-${i.id}`}>
          <div className="flex flex-wrap justify-between gap-2">
            <div className="font-semibold">{i.title}</div>
            <div className="flex gap-2"><Select value={i.severity} onChange={(v) => update(i.id, { severity: v })} options={SEVERITY} /><Select value={i.status} onChange={(v) => update(i.id, { status: v })} options={INCIDENT} /></div>
          </div>
          <ul className="mt-2 text-xs text-muted-foreground space-y-0.5">{i.timeline.map((e, k) => <li key={k}>{new Date(e.at).toLocaleString("fr-FR")} — {e.event}</li>)}</ul>
          <div className="mt-2 flex gap-2">
            <Input value={note[i.id] || ""} onChange={(e) => setNote({ ...note, [i.id]: e.target.value })} placeholder="Ajouter une note à la chronologie" />
            <Button variant="outline" disabled={!(note[i.id] || "").trim()} onClick={() => update(i.id, { note: note[i.id] })}>Ajouter</Button>
          </div>
        </div>
      ))}
    </div>
  );
}

function System() {
  const [s, setS] = useState(null);
  useEffect(() => { api.get("/admin/system-status").then((r) => setS(r.data)).catch((e) => toast.error(apiErr(e))); }, []);
  if (!s) return <Loading />;
  const row = (k, v) => <div className="flex justify-between border-b border-border/50 py-1.5 text-sm"><span className="text-muted-foreground">{k}</span><span className="font-medium">{v}</span></div>;
  return (
    <div className="bg-card border border-border rounded-xl p-4 max-w-xl" data-testid="system-status">
      {row("Base de données", s.db.ok ? `OK (${s.db.latency_ms} ms)` : `ERREUR ${s.db.error}`)}
      {row("Disponibilité du processus", `${Math.floor(s.uptime_s / 3600)} h ${Math.floor((s.uptime_s % 3600) / 60)} min`)}
      {row("Tickets ouverts", s.open_tickets)}
      {row("Incidents ouverts", s.open_incidents)}
      {row("Alertes ouvertes", s.open_alerts)}
      {row("Dernière synchro des taux", s.last_fx_sync ? new Date(s.last_fx_sync).toLocaleString("fr-FR") : "—")}
      {Object.entries(s.config).map(([k, v]) => row(k, v ? "défini" : "non défini"))}
    </div>
  );
}

function Companies() {
  const [rows, setRows] = useState(null);
  const [f, setF] = useState({ name: "", kind: "COMPANY" });
  const load = useCallback(() => api.get("/admin/companies").then((r) => setRows(r.data)).catch((e) => toast.error(apiErr(e))), []);
  useEffect(() => { load(); }, [load]);
  const create = async () => {
    try { await api.post("/admin/companies", f); setF({ name: "", kind: "COMPANY" }); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div className="space-y-4">
      <div className="bg-card border border-border rounded-xl p-4 flex flex-wrap gap-2">
        <Input className="flex-1 min-w-48" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="Nom de l'entreprise ou agence" data-testid="company-name" />
        <Select value={f.kind} onChange={(v) => setF({ ...f, kind: v })} options={{ COMPANY: "Entreprise", AGENCY: "Agence" }} />
        <Button disabled={!f.name.trim()} onClick={create} data-testid="company-create">Créer</Button>
      </div>
      {!rows ? <Loading /> : !rows.length ? <EmptyState title="Aucune entreprise" description="Rattachez ensuite des boutiques via PUT /api/admin/shops/{id}/company." /> : rows.map((c) => (
        <div key={c.id} className="bg-card border border-border rounded-xl p-4">
          <div className="font-semibold">{c.name} <span className="text-xs text-muted-foreground">({c.kind === "AGENCY" ? "agence" : "entreprise"})</span></div>
          <div className="text-sm text-muted-foreground">{c.shops.length} boutique(s) : {c.shops.map((s) => s.name).join(", ") || "—"}</div>
          <div className="text-sm">Ventes : {Object.entries(c.sales_by_currency).map(([k, v]) => `${v.toLocaleString("fr-FR")} ${k}`).join(" · ") || "—"}</div>
        </div>
      ))}
    </div>
  );
}

export function AdminOps() {
  return (
    <div data-testid="admin-ops-page">
      <PageHeader title="Support, sécurité & exploitation" subtitle="Tickets clients, incidents de sécurité, état du système" />
      <Tabs defaultValue="tickets">
        <TabsList><TabsTrigger value="tickets">Support</TabsTrigger><TabsTrigger value="incidents">Incidents</TabsTrigger><TabsTrigger value="system">Système</TabsTrigger><TabsTrigger value="companies">Entreprises</TabsTrigger></TabsList>
        <TabsContent value="tickets"><Tickets /></TabsContent>
        <TabsContent value="incidents"><Incidents /></TabsContent>
        <TabsContent value="system"><System /></TabsContent>
        <TabsContent value="companies"><Companies /></TabsContent>
      </Tabs>
    </div>
  );
}
