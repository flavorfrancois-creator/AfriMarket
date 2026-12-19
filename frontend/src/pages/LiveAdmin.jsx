import { CastAdmin } from "@/pages/LiveCast";
import { StorageAdmin } from "@/pages/LiveAuto";
import React, { useEffect, useState, useCallback } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { LiveBadge, fmt } from "@/pages/Live";
import { AutoLivesAdmin } from "@/pages/AutoPlayer";
import { StatsView } from "@/pages/LiveManage";

export function AdminLive() {
  const [ov, setOv] = useState(null);
  const [lives, setLives] = useState([]);
  const [reports, setReports] = useState([]);
  const [auctions, setAuctions] = useState([]);
  const [bids, setBids] = useState({});
  const [s, setS] = useState(null);
  const load = useCallback(() => {
    api.get("/live/admin/overview").then((r) => { setOv(r.data); setS((x) => x || { ...r.data.settings, categories: (r.data.settings.categories || []).join(", ") }); }).catch((e) => toast.error(apiErr(e)));
    api.get("/live/admin/lives").then((r) => setLives(r.data)).catch(() => {});
    api.get("/live/admin/reports").then((r) => setReports(r.data)).catch(() => {});
    api.get("/live/admin/auctions").then((r) => setAuctions(r.data)).catch(() => {});
  }, []);
  useEffect(() => { load(); const i = setInterval(() => api.get("/live/admin/lives").then((r) => setLives(r.data)).catch(() => {}), 10000); return () => clearInterval(i); }, [load]);
  const suspend = async (l) => {
    const reason = window.prompt("Motif de l'interruption :", "Violation des règles"); if (reason === null) return;
    try { await api.post(`/live/admin/lives/${l.id}/suspend`, { reason }); toast.success("Live interrompu"); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  const blockShop = async (l, blocked) => {
    try { await api.post(`/live/admin/shops/${l.shop_id}/live-block`, { blocked }); toast.success(blocked ? "Boutique bloquée" : "Boutique débloquée"); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  const resolve = async (r) => {
    const resolution = window.prompt("Résolution :", "Traité"); if (resolution === null) return;
    try { await api.post(`/live/admin/reports/${r.id}/resolve`, { resolution }); load(); } catch (e) { toast.error(apiErr(e)); }
  };
  const showBids = (a) => api.get(`/live/admin/auctions/${a.id}/bids`).then((r) => setBids((b) => ({ ...b, [a.id]: r.data }))).catch((e) => toast.error(apiErr(e)));
  const save = async () => {
    const body = { ...s, categories: String(s.categories).split(",").map((c) => c.trim()).filter(Boolean),
      commission_percent: s.commission_percent === "" || s.commission_percent == null ? null : +s.commission_percent };
    delete body.blocked_shops;
    try { await api.put("/live/admin/settings", body); toast.success("Paramètres enregistrés"); } catch (e) { toast.error(apiErr(e)); }
  };
  if (!ov || !s) return <Loading />;
  const blocked = ov.settings.blocked_shops || [];
  const F = ({ k, label }) => <label className="block text-xs font-medium space-y-1"><span>{label}</span><Input type="number" value={s[k] ?? ""} onChange={(e) => setS({ ...s, [k]: e.target.value })} /></label>;
  return (
    <div data-testid="admin-live">
      <PageHeader title="Gestion Live Shopping" subtitle={`${ov.stats.live_now} live(s) en cours · ${ov.open_reports} signalement(s) ouvert(s)`} />
      <Tabs defaultValue="lives">
        <TabsList><TabsTrigger value="lives">Lives</TabsTrigger><TabsTrigger value="reports">Signalements</TabsTrigger><TabsTrigger value="auctions">Enchères</TabsTrigger><TabsTrigger value="autolives">Lives automatiques</TabsTrigger><TabsTrigger value="stats">Statistiques</TabsTrigger><TabsTrigger value="settings">Règles & commissions</TabsTrigger></TabsList>
        <TabsContent value="lives">
          {lives.length === 0 ? <EmptyState title="Aucun live" description="" /> : <div className="space-y-2 mt-3">{lives.map((l) => (
            <div key={l.id} className="bg-card border rounded-lg p-3 flex flex-wrap items-center gap-3 text-sm">
              <div className="flex-1 min-w-[180px]"><b>{l.title}</b> <LiveBadge status={l.status} /><div className="text-xs text-muted-foreground">{l.shop_name} · {l.merchant_name} · {l.status === "LIVE" ? `${l.viewers} spectateurs` : l.scheduled_at ? new Date(l.scheduled_at).toLocaleString("fr-FR") : ""}</div></div>
              {l.status === "LIVE" && <Link to={`/live/${l.id}`}><Button size="sm" variant="outline">Voir</Button></Link>}
              {(l.status === "LIVE" || l.status === "SCHEDULED") && <Button size="sm" variant="destructive" onClick={() => suspend(l)}>Suspendre</Button>}
              {blocked.includes(l.shop_id) ? <Button size="sm" variant="outline" onClick={() => blockShop(l, false)}>Débloquer la boutique</Button> : <Button size="sm" variant="ghost" onClick={() => blockShop(l, true)}>Bloquer la boutique</Button>}
            </div>))}</div>}
        </TabsContent>
        <TabsContent value="reports">
          {reports.length === 0 ? <EmptyState title="Aucun signalement ouvert" description="" /> : <div className="space-y-2 mt-3">{reports.map((r) => (
            <div key={r.id} className="bg-card border rounded-lg p-3 text-sm flex items-center gap-3"><div className="flex-1"><b>{r.target_type}</b> · {r.reason}<div className="text-xs text-muted-foreground">{new Date(r.at).toLocaleString("fr-FR")} · live {r.live_id}</div></div>
              {r.live_id && <Link to={`/live/${r.live_id}`}><Button size="sm" variant="outline">Voir</Button></Link>}<Button size="sm" onClick={() => resolve(r)}>Résoudre</Button></div>))}</div>}
        </TabsContent>
        <TabsContent value="auctions">
          <div className="space-y-2 mt-3">{auctions.map((a) => (
            <div key={a.id} className="bg-card border rounded-lg p-3 text-sm">
              <div className="flex justify-between"><span>{a.name} · {a.status}{a.result ? ` (${a.result})` : ""}</span><span>{fmt(a.current_price, a.currency)} · {a.bid_count} enchères</span></div>
              <button className="text-xs text-primary" onClick={() => showBids(a)}>Historique des enchères</button>
              {bids[a.id] && <div className="text-xs mt-1 pl-2">{bids[a.id].map((b) => <div key={b.id}>{new Date(b.at).toLocaleString("fr-FR")} · {b.alias} · {fmt(b.amount, a.currency)}{b.ip ? ` · ${b.ip}` : ""}</div>)}</div>}
            </div>))}{auctions.length === 0 && <EmptyState title="Aucune enchère" description="" />}</div>
        </TabsContent>
        <TabsContent value="autolives"><AutoLivesAdmin /></TabsContent>
        <TabsContent value="stats"><div className="mt-3"><StatsView s={ov.stats} /></div></TabsContent>
        <TabsContent value="settings">
          <LiveKitForm />
          <CastAdmin />
          <StorageAdmin />
          <div className="grid sm:grid-cols-2 gap-3 mt-3 max-w-2xl">
            <F k="commission_percent" label="Commission live (%) — vide = commission habituelle" />
            <F k="max_live_minutes" label="Durée maximale d'un live (min)" />
            <F k="min_auction_seconds" label="Durée minimale d'enchère (s)" />
            <F k="max_auction_seconds" label="Durée maximale d'enchère (s)" />
            <F k="default_payment_deadline_minutes" label="Délai de paiement par défaut (min)" />
            <F k="max_payment_deadline_minutes" label="Délai de paiement maximal (min)" />
            <label className="sm:col-span-2 block text-xs font-medium space-y-1"><span>Catégories (séparées par des virgules)</span><Input value={s.categories} onChange={(e) => setS({ ...s, categories: e.target.value })} /></label>
            <label className="sm:col-span-2 block text-xs font-medium space-y-1"><span>Règles générales des enchères</span><Textarea value={s.rules || ""} onChange={(e) => setS({ ...s, rules: e.target.value })} /></label>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!!s.enabled} onChange={(e) => setS({ ...s, enabled: e.target.checked })} /> Module Live Shopping activé</label>
            <div className="sm:col-span-2"><Button onClick={save}>Enregistrer</Button></div>
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}

function LiveKitForm() {
  const [f, setF] = useState({ url: "", api_key: "", api_secret: "" });
  const [st, setSt] = useState(null);
  const load = useCallback(() => api.get("/live/admin/livekit").then((r) => { setSt(r.data); setF((x) => ({ ...x, url: r.data.url, api_key: r.data.api_key })); }).catch((e) => toast.error(apiErr(e))), []);
  useEffect(() => { load(); }, [load]);
  const save = async () => {
    try { const r = await api.put("/live/admin/livekit", f); setSt(r.data); setF((x) => ({ ...x, api_secret: "" })); toast.success("Configuration LiveKit enregistrée"); } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div className="mt-3 max-w-2xl border rounded-lg p-3 space-y-2" data-testid="livekit-form">
      <div className="font-semibold text-sm">Diffusion vidéo — LiveKit Cloud {st && <span className={st.configured ? "text-green-600" : "text-red-600"}>· {st.configured ? "configuré" : "non configuré"}</span>}</div>
      <label className="block text-xs font-medium space-y-1"><span>URL du serveur (wss://votre-projet.livekit.cloud)</span><Input value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })} /></label>
      <label className="block text-xs font-medium space-y-1"><span>Clé API</span><Input value={f.api_key} onChange={(e) => setF({ ...f, api_key: e.target.value })} /></label>
      <label className="block text-xs font-medium space-y-1"><span>Secret API {st?.secret_set && "(déjà enregistré — laisser vide pour le conserver)"}</span><Input type="password" autoComplete="new-password" value={f.api_secret} onChange={(e) => setF({ ...f, api_secret: e.target.value })} /></label>
      <Button onClick={save}>Enregistrer LiveKit</Button>
    </div>
  );
}
