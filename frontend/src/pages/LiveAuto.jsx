import React, { useEffect, useState, useCallback } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { Plus, Trash2, Copy, ArrowUp, ArrowDown, Play, GripVertical } from "lucide-react";
import api, { apiErr } from "@/lib/api";
import { useMerchant } from "@/pages/Merchant";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";

const Sel = (p) => <select {...p} className="w-full h-9 rounded-md border bg-background px-2 text-sm" />;
const F = ({ label, children, span }) => <label className={`text-xs block ${span ? "col-span-2" : ""}`}><span className="text-muted-foreground">{label}</span>{children}</label>;
const num = (v) => (v === "" || v == null ? undefined : Number(v));
const VST = { READY: ["Prête", "bg-green-600"], PROCESSING: ["Vérification…", "bg-amber-500"], REJECTED: ["Refusée", "bg-red-600"], UPLOADING: ["Envoi…", "bg-amber-500"] };
const AST = { SCHEDULED: "Programmée", STARTING: "Démarrage", LIVE: "En direct", PAUSED: "En pause", COMPLETED: "Terminée", CANCELLED: "Annulée", FAILED: "Échec", DRAFT: "Brouillon" };

/* ---------------- Vidéos ---------------- */
function VideosTab({ shop, products }) {
  const [rows, setRows] = useState(null);
  const [busy, setBusy] = useState(false);
  const [prod, setProd] = useState("");
  const [play, setPlay] = useState(null);
  const load = useCallback(() => api.get("/live-auto/m/videos", { params: { shop_id: shop.id } }).then((r) => setRows(r.data)).catch(() => setRows([])), [shop.id]);
  useEffect(() => { load(); }, [load]);
  const upload = async (file, replaceId) => {
    if (!file) return;
    setBusy(true);
    try {
      const { data } = await api.post("/live-auto/m/videos/presign", { shop_id: shop.id, filename: file.name, size: file.size, product_id: prod || null, replace_id: replaceId || null });
      const put = await fetch(data.upload_url, { method: "PUT", headers: { "Content-Type": data.content_type }, body: file });
      if (!put.ok) throw new Error("Échec de l'envoi vers le stockage (vérifiez le CORS du bucket)");
      const r = await api.post(`/live-auto/m/videos/${data.id}/complete`);
      if (r.data.status === "REJECTED") toast.error(r.data.error); else toast.success("Vidéo prête");
    } catch (e) { toast.error(e.response ? apiErr(e) : e.message); }
    setBusy(false); load();
  };
  const patch = (v, b) => api.put(`/live-auto/m/videos/${v.id}`, b).then(load).catch((e) => toast.error(apiErr(e)));
  const del = (v) => window.confirm("Supprimer cette vidéo ?") && api.delete(`/live-auto/m/videos/${v.id}`).then(load).catch((e) => toast.error(apiErr(e)));
  const preview = (v) => api.get(`/live-auto/m/videos/${v.id}/play`).then((r) => setPlay({ url: r.data.url, v })).catch((e) => toast.error(apiErr(e)));
  if (!rows) return <Loading />;
  return (
    <div className="mt-3">
      <div className="flex flex-wrap gap-2 items-center mb-3">
        <Sel value={prod} onChange={(e) => setProd(e.target.value)} style={{ maxWidth: 260 }}><option value="">Produit associé (optionnel)</option>{products.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</Sel>
        <label className="inline-flex"><input type="file" accept=".mp4,.mov,.webm,video/mp4,video/quicktime,video/webm" className="hidden" disabled={busy} onChange={(e) => { upload(e.target.files[0]); e.target.value = ""; }} />
          <span className={`inline-flex items-center h-9 px-3 rounded-md bg-primary text-primary-foreground text-sm cursor-pointer ${busy ? "opacity-50" : ""}`}><Plus className="w-4 h-4 mr-1" />{busy ? "Envoi et vérification…" : "Importer une vidéo"}</span></label>
      </div>
      {rows.length === 0 ? <EmptyState title="Aucune vidéo" description="Importez des vidéos MP4, MOV ou WEBM." /> : (
        <div className="space-y-2">
          {rows.map((v) => (
            <div key={v.id} className="bg-card border rounded-lg p-3 flex flex-wrap items-center gap-3">
              <div className="flex-1 min-w-[200px]">
                <Input className="h-8 font-medium" defaultValue={v.title} onBlur={(e) => e.target.value !== v.title && patch(v, { title: e.target.value })} />
                <div className="text-xs text-muted-foreground mt-1 flex gap-2 flex-wrap">
                  <span className={`px-1.5 rounded text-white ${VST[v.status]?.[1]}`}>{VST[v.status]?.[0]}</span>
                  {v.meta?.duration && <span>{v.meta.duration}s · {v.meta.width}×{v.meta.height} · {(v.size / 1048576).toFixed(1)} Mo</span>}
                  {v.meta?.needs_transcode && <span className="text-amber-600">conversion nécessaire</span>}
                  {v.meta && v.meta.has_audio === false && <span className="text-amber-600">sans audio</span>}
                  {v.error && <span className="text-red-600">{v.error}</span>}
                </div>
              </div>
              <Sel style={{ maxWidth: 200 }} value={v.product_id || ""} onChange={(e) => patch(v, { product_id: e.target.value })}><option value="">Aucun produit</option>{products.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</Sel>
              <Input className="h-8 w-24" type="number" title="Durée de présentation (s)" defaultValue={v.present_seconds || ""} onBlur={(e) => e.target.value && patch(v, { present_seconds: Number(e.target.value) })} />
              <div className="flex gap-1">
                {v.status === "READY" && <Button size="sm" variant="outline" onClick={() => preview(v)}><Play className="w-4 h-4" /></Button>}
                <label className="inline-flex"><input type="file" accept=".mp4,.mov,.webm" className="hidden" onChange={(e) => { upload(e.target.files[0], v.id); e.target.value = ""; }} /><span className="inline-flex items-center h-8 px-2 rounded-md border text-xs cursor-pointer">Remplacer</span></label>
                <Button size="sm" variant="ghost" onClick={() => del(v)}><Trash2 className="w-4 h-4" /></Button>
              </div>
            </div>))}
        </div>)}
      <Dialog open={!!play} onOpenChange={() => setPlay(null)}><DialogContent><DialogHeader><DialogTitle>{play?.v.title}</DialogTitle></DialogHeader>{play && <video src={play.url} controls autoPlay className="w-full rounded bg-black" />}</DialogContent></Dialog>
    </div>
  );
}

/* ---------------- Playlists ---------------- */
const emptyItem = { video_id: "", product_id: "", name: "", description: "", mode: "AUCTION", start_price: "", increment: "", reserve_price: "", buy_now_price: "", duration_seconds: 120, extension_seconds: 15, qty: 1, max_winners: 1, payment_deadline_minutes: "", present_seconds: "", on_demand: false, delivery_days: "", supply_days: "", conditions: "", currency: "" };

function ItemDialog({ pl, item, videos, products, onClose }) {
  const [f, setF] = useState(item ? { ...emptyItem, ...Object.fromEntries(Object.entries(item).map(([k, v]) => [k, v ?? ""])) } : emptyItem);
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));
  const save = async () => {
    const body = { ...f, product_id: f.product_id || null, name: f.name || null, description: f.description || null, currency: f.currency || null, image: item?.image || null,
      start_price: num(f.start_price), increment: num(f.increment), reserve_price: num(f.reserve_price), buy_now_price: num(f.buy_now_price),
      duration_seconds: Number(f.duration_seconds), extension_seconds: Number(f.extension_seconds), qty: Number(f.qty), max_winners: Number(f.max_winners),
      payment_deadline_minutes: num(f.payment_deadline_minutes), present_seconds: num(f.present_seconds), delivery_days: num(f.delivery_days), supply_days: num(f.supply_days), tiers: item?.tiers || [] };
    try {
      if (item) await api.put(`/live-auto/m/playlists/${pl.id}/items/${item.id}`, body); else await api.post(`/live-auto/m/playlists/${pl.id}/items`, body);
      onClose(true);
    } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <Dialog open onOpenChange={() => onClose()}><DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
      <DialogHeader><DialogTitle>{item ? "Modifier le produit" : "Ajouter un produit"}</DialogTitle></DialogHeader>
      <div className="grid grid-cols-2 gap-2">
        <F label="Vidéo *" span><Sel value={f.video_id} onChange={(e) => set("video_id", e.target.value)}><option value="">Choisir…</option>{videos.filter((v) => v.status === "READY").map((v) => <option key={v.id} value={v.id}>{v.title}</option>)}</Sel></F>
        <F label="Produit du catalogue" span><Sel value={f.product_id} onChange={(e) => set("product_id", e.target.value)}><option value="">Aucun (article sur commande)</option>{products.map((p) => <option key={p.id} value={p.id}>{p.name} (stock {p.stock})</option>)}</Sel></F>
        <F label="Nom affiché"><Input value={f.name} onChange={(e) => set("name", e.target.value)} /></F>
        <F label="Mode"><Sel value={f.mode} onChange={(e) => set("mode", e.target.value)}><option value="AUCTION">Enchère</option><option value="DIRECT">Vente directe</option></Sel></F>
        <F label="Description" span><Textarea rows={2} value={f.description} onChange={(e) => set("description", e.target.value)} /></F>
        <F label="Prix de départ"><Input type="number" value={f.start_price} onChange={(e) => set("start_price", e.target.value)} /></F>
        <F label="Incrément minimum"><Input type="number" value={f.increment} onChange={(e) => set("increment", e.target.value)} /></F>
        <F label="Prix de réserve"><Input type="number" value={f.reserve_price} onChange={(e) => set("reserve_price", e.target.value)} /></F>
        <F label="Achat immédiat"><Input type="number" value={f.buy_now_price} onChange={(e) => set("buy_now_price", e.target.value)} /></F>
        <F label="Durée de l'enchère (s)"><Input type="number" value={f.duration_seconds} onChange={(e) => set("duration_seconds", e.target.value)} /></F>
        <F label="Prolongation auto (s)"><Input type="number" value={f.extension_seconds} onChange={(e) => set("extension_seconds", e.target.value)} /></F>
        <F label="Quantité"><Input type="number" value={f.qty} onChange={(e) => set("qty", e.target.value)} /></F>
        <F label="Gagnants max"><Input type="number" value={f.max_winners} onChange={(e) => set("max_winners", e.target.value)} /></F>
        <F label="Délai de paiement (min)"><Input type="number" value={f.payment_deadline_minutes} onChange={(e) => set("payment_deadline_minutes", e.target.value)} /></F>
        <F label="Durée de présentation (s)"><Input type="number" value={f.present_seconds} onChange={(e) => set("present_seconds", e.target.value)} /></F>
        <label className="col-span-2 text-sm flex items-center gap-2"><input type="checkbox" checked={f.on_demand} onChange={(e) => set("on_demand", e.target.checked)} /> ARTICLE SUR COMMANDE (pas de stock décrémenté)</label>
        {f.on_demand && <>
          <F label="Délai de livraison (jours)"><Input type="number" value={f.delivery_days} onChange={(e) => set("delivery_days", e.target.value)} /></F>
          <F label="Délai d'approvisionnement (jours)"><Input type="number" value={f.supply_days} onChange={(e) => set("supply_days", e.target.value)} /></F>
          <F label="Conditions de vente" span><Textarea rows={2} value={f.conditions} onChange={(e) => set("conditions", e.target.value)} /></F></>}
      </div>
      <DialogFooter><Button variant="outline" onClick={() => onClose()}>Annuler</Button><Button onClick={save}>Enregistrer</Button></DialogFooter>
    </DialogContent></Dialog>
  );
}

function PlaylistEditor({ id, videos, products, onBack }) {
  const [pl, setPl] = useState(null);
  const [dlg, setDlg] = useState(null);
  const [drag, setDrag] = useState(null);
  const load = useCallback(() => api.get(`/live-auto/m/playlists/${id}`).then((r) => setPl(r.data)).catch((e) => toast.error(apiErr(e))), [id]);
  useEffect(() => { load(); }, [load]);
  const order = async (ids) => { try { await api.put(`/live-auto/m/playlists/${id}/order`, { ids }); load(); } catch (e) { toast.error(apiErr(e)); } };
  const move = (i, d) => { const ids = pl.items.map((x) => x.id); const j = i + d; if (j < 0 || j >= ids.length) return; [ids[i], ids[j]] = [ids[j], ids[i]]; order(ids); };
  const drop = (to) => { if (drag == null || drag === to) return; const ids = pl.items.map((x) => x.id); const [m] = ids.splice(drag, 1); ids.splice(to, 0, m); setDrag(null); order(ids); };
  const call = (p, m = "post") => api[m](`/live-auto/m/playlists/${id}/${p}`).then(load).catch((e) => toast.error(apiErr(e)));
  const vname = (it) => videos.find((v) => v.id === it.video_id)?.title || it.video_title || "—";
  if (!pl) return <Loading />;
  return (
    <div className="mt-3">
      <div className="flex items-center gap-2 mb-2"><Button variant="ghost" size="sm" onClick={onBack}>← Playlists</Button><b>{pl.name}</b>
        <Button size="sm" className="ml-auto" onClick={() => setDlg({})}><Plus className="w-4 h-4 mr-1" />Ajouter un produit</Button></div>
      {pl.items.length === 0 ? <EmptyState title="Playlist vide" description="Ajoutez des produits avec leur vidéo." /> : (
        <div className="overflow-x-auto"><table className="w-full text-sm bg-card border rounded-lg">
          <thead><tr className="text-left text-xs text-muted-foreground border-b"><th className="p-2">#</th><th>Vidéo</th><th>Produit</th><th>Départ</th><th>Incr.</th><th>Durée</th><th>Qté</th><th>Mode</th><th>Statut</th><th /></tr></thead>
          <tbody>{pl.items.map((it, i) => (
            <tr key={it.id} draggable onDragStart={() => setDrag(i)} onDragOver={(e) => e.preventDefault()} onDrop={() => drop(i)} className="border-b last:border-0">
              <td className="p-2 whitespace-nowrap"><GripVertical className="w-4 h-4 inline cursor-grab text-muted-foreground" /> {i + 1}</td>
              <td className="max-w-[140px] truncate">{vname(it)}</td><td className="max-w-[160px] truncate">{it.name}{it.on_demand && <span className="ml-1 text-[10px] px-1 rounded bg-blue-600 text-white">SUR COMMANDE</span>}</td>
              <td>{it.start_price} {it.currency}</td><td>{it.increment || "auto"}</td><td>{it.duration_seconds}s</td><td>{it.qty}</td><td>{it.mode === "AUCTION" ? "Enchère" : "Direct"}</td><td>{it.status === "PENDING" ? "En attente" : it.status}</td>
              <td className="whitespace-nowrap"><Button size="sm" variant="ghost" onClick={() => move(i, -1)}><ArrowUp className="w-4 h-4" /></Button><Button size="sm" variant="ghost" onClick={() => move(i, 1)}><ArrowDown className="w-4 h-4" /></Button>
                <Button size="sm" variant="ghost" onClick={() => setDlg(it)}>Modifier</Button><Button size="sm" variant="ghost" onClick={() => call(`items/${it.id}/duplicate`)}><Copy className="w-4 h-4" /></Button>
                <Button size="sm" variant="ghost" onClick={() => window.confirm("Supprimer ?") && call(`items/${it.id}`, "delete")}><Trash2 className="w-4 h-4" /></Button></td>
            </tr>))}</tbody></table></div>)}
      <p className="text-xs text-muted-foreground mt-2">Glissez-déposez les lignes pour réorganiser. La playlist est enregistrée à chaque modification.</p>
      {dlg && <ItemDialog pl={pl} item={dlg.id ? dlg : null} videos={videos} products={products} onClose={(r) => { setDlg(null); if (r) load(); }} />}
    </div>
  );
}

function PlaylistsTab({ shop, videos, products }) {
  const [rows, setRows] = useState(null);
  const [open, setOpen] = useState(null);
  const load = useCallback(() => api.get("/live-auto/m/playlists", { params: { shop_id: shop.id } }).then((r) => setRows(r.data)).catch(() => setRows([])), [shop.id]);
  useEffect(() => { load(); }, [load]);
  const create = async () => { const name = window.prompt("Nom de la playlist"); if (!name) return; try { const r = await api.post("/live-auto/m/playlists", { name }, { params: { shop_id: shop.id } }); setOpen(r.data.id); } catch (e) { toast.error(apiErr(e)); } };
  if (open) return <PlaylistEditor id={open} videos={videos} products={products} onBack={() => { setOpen(null); load(); }} />;
  if (!rows) return <Loading />;
  return (
    <div className="mt-3">
      <Button size="sm" onClick={create}><Plus className="w-4 h-4 mr-1" />Nouvelle playlist</Button>
      <div className="space-y-2 mt-3">{rows.map((p) => (
        <div key={p.id} className="bg-card border rounded-lg p-3 flex items-center gap-2"><div className="flex-1"><b className="text-sm">{p.name}</b> <span className="text-xs text-muted-foreground">{p.count} produit(s)</span></div>
          <Button size="sm" variant="outline" onClick={() => setOpen(p.id)}>Ouvrir</Button>
          <Button size="sm" variant="ghost" onClick={() => api.post(`/live-auto/m/playlists/${p.id}/duplicate`).then(load)}><Copy className="w-4 h-4" /></Button>
          <Button size="sm" variant="ghost" onClick={() => window.confirm("Supprimer cette playlist ?") && api.delete(`/live-auto/m/playlists/${p.id}`).then(load)}><Trash2 className="w-4 h-4" /></Button></div>))}
        {!rows.length && <EmptyState title="Aucune playlist" description="Créez une playlist de vente (réutilisable)." />}</div>
    </div>
  );
}

/* ---------------- Émissions ---------------- */
const tzs = (() => { try { return Intl.supportedValuesOf("timeZone"); } catch { return ["UTC"]; } })();
const localTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const defSet = { auction_mode: "VIDEO_BOUND", transition_seconds: 8, max_present_seconds: 600, unsold_policy: "END_OF_PLAYLIST", max_repeats: 1, retry_delay_seconds: 30, retry_price_drop_pct: 0, all_sold_policy: "END", end_open_auctions: "CLOSE", reservation_policy: "ON_WIN", offer_second_bidder: false };

function AutoForm({ shop, playlists, live, onClose }) {
  const [f, setF] = useState(live ? { ...live } : { title: "", description: "", cover: "", category: "", date: "", time: "18:00", timezone: localTz, duration_mode: "PLAYLIST", total_minutes: 30, max_safety_minutes: 240, playlist_id: "", visibility: "PUBLIC", settings: defSet });
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));
  const st = (k, v) => setF((x) => ({ ...x, settings: { ...x.settings, [k]: v } }));
  const s = f.settings;
  const save = async () => {
    const body = { ...f, total_minutes: Number(f.total_minutes), max_safety_minutes: Number(f.max_safety_minutes), settings: { ...s,
      transition_seconds: Number(s.transition_seconds), max_present_seconds: Number(s.max_present_seconds), max_repeats: Number(s.max_repeats), retry_delay_seconds: Number(s.retry_delay_seconds), retry_price_drop_pct: Number(s.retry_price_drop_pct) } };
    try { if (live) await api.put(`/live-auto/m/auto-lives/${live.id}`, body); else await api.post("/live-auto/m/auto-lives", body, { params: { shop_id: shop.id } }); toast.success("Live automatique programmé"); onClose(true); } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <Dialog open onOpenChange={() => onClose()}><DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
      <DialogHeader><DialogTitle>PROGRAMMER UN LIVE AUTOMATIQUE</DialogTitle></DialogHeader>
      <div className="grid grid-cols-2 gap-2">
        <F label="Nom de l'émission *" span><Input value={f.title} onChange={(e) => set("title", e.target.value)} /></F>
        <F label="Description" span><Textarea rows={2} value={f.description} onChange={(e) => set("description", e.target.value)} /></F>
        <F label="Date *"><Input type="date" value={f.date} onChange={(e) => set("date", e.target.value)} /></F>
        <F label="Heure de démarrage *"><Input type="time" value={f.time} onChange={(e) => set("time", e.target.value)} /></F>
        <F label="Fuseau horaire" span><Sel value={f.timezone} onChange={(e) => set("timezone", e.target.value)}>{[...new Set([localTz, ...tzs])].map((z) => <option key={z}>{z}</option>)}</Sel></F>
        <F label="Playlist *" span><Sel value={f.playlist_id} onChange={(e) => set("playlist_id", e.target.value)}><option value="">Choisir…</option>{playlists.map((p) => <option key={p.id} value={p.id}>{p.name} ({p.count})</option>)}</Sel></F>
        <F label="Gestion du temps"><Sel value={f.duration_mode} onChange={(e) => set("duration_mode", e.target.value)}><option value="PLAYLIST">Playlist complète</option><option value="FIXED">Durée fixe</option></Sel></F>
        {f.duration_mode === "FIXED" ? <F label="Durée totale (min)"><Input type="number" value={f.total_minutes} onChange={(e) => set("total_minutes", e.target.value)} /></F>
          : <F label="Durée max de sécurité (min)"><Input type="number" value={f.max_safety_minutes} onChange={(e) => set("max_safety_minutes", e.target.value)} /></F>}
        <F label="Mode d'enchères"><Sel value={s.auction_mode} onChange={(e) => st("auction_mode", e.target.value)}><option value="VIDEO_BOUND">Limitée à la durée de la vidéo</option><option value="INDEPENDENT">Indépendante de la vidéo</option></Sel></F>
        <F label="Transition (s)"><Input type="number" value={s.transition_seconds} onChange={(e) => st("transition_seconds", e.target.value)} /></F>
        <F label="Produit non vendu"><Sel value={s.unsold_policy} onChange={(e) => st("unsold_policy", e.target.value)}><option value="END_OF_PLAYLIST">Reporter en fin de playlist</option><option value="RETRY_NOW">Nouvelle tentative immédiate</option><option value="CATALOG">Retour au catalogue</option><option value="STOP">Ne plus le présenter</option></Sel></F>
        <F label="Répétitions max"><Input type="number" value={s.max_repeats} onChange={(e) => st("max_repeats", e.target.value)} /></F>
        <F label="Baisse du prix de départ (%) à la répétition"><Input type="number" value={s.retry_price_drop_pct} onChange={(e) => st("retry_price_drop_pct", e.target.value)} /></F>
        <F label="Enchères ouvertes à la fin"><Sel value={s.end_open_auctions} onChange={(e) => st("end_open_auctions", e.target.value)}><option value="CLOSE">Clôturer à la fin</option><option value="WAIT">Attendre leur fin</option></Sel></F>
        <F label="Si tout est vendu"><Sel value={s.all_sold_policy} onChange={(e) => st("all_sold_policy", e.target.value)}><option value="END">Arrêter le live</option><option value="WAIT_DURATION">Attendre la durée prévue</option></Sel></F>
        <F label="Visibilité"><Sel value={f.visibility} onChange={(e) => set("visibility", e.target.value)}><option value="PUBLIC">Public</option><option value="UNLISTED">Non répertorié</option></Sel></F>
      </div>
      <DialogFooter><Button variant="outline" onClick={() => onClose()}>Annuler</Button><Button onClick={save}>Programmer</Button></DialogFooter>
    </DialogContent></Dialog>
  );
}

function SchedulesTab({ shop, playlists }) {
  const [rows, setRows] = useState(null);
  const [form, setForm] = useState(null);
  const load = useCallback(() => api.get("/live-auto/m/auto-lives", { params: { shop_id: shop.id } }).then((r) => setRows(r.data)).catch(() => setRows([])), [shop.id]);
  useEffect(() => { load(); }, [load]);
  const cancel = (a) => window.confirm("Annuler cette programmation ?") && api.post(`/live-auto/m/auto-lives/${a.id}/cancel`).then(load).catch((e) => toast.error(apiErr(e)));
  const edit = async (a) => { const r = await api.get(`/live-auto/m/auto-lives/${a.id}`); setForm({ id: a.id, title: a.title, description: r.data.live?.description || "", cover: r.data.live?.cover || "", category: r.data.live?.category || "", date: a.local_date, time: a.local_time, timezone: a.timezone, duration_mode: a.duration_mode, total_minutes: a.total_minutes, max_safety_minutes: a.max_safety_minutes, playlist_id: a.playlist_id, visibility: r.data.live?.visibility || "PUBLIC", settings: { ...defSet, ...a.settings } }); };
  if (!rows) return <Loading />;
  return (
    <div className="mt-3">
      <Button onClick={() => setForm(false)} disabled={!playlists.length}><Plus className="w-4 h-4 mr-1" />PROGRAMMER UN LIVE AUTOMATIQUE</Button>
      {!playlists.length && <span className="text-xs text-muted-foreground ml-2">Créez d'abord une playlist.</span>}
      <div className="space-y-2 mt-3">{rows.map((a) => (
        <div key={a.id} className="bg-card border rounded-lg p-3 flex flex-wrap items-center gap-3">
          <div className="flex-1 min-w-[180px]"><div className="font-semibold text-sm">{a.title} <span className="text-xs px-1.5 rounded bg-muted">{AST[a.state] || a.state}</span></div>
            <div className="text-xs text-muted-foreground">{new Date(a.scheduled_at).toLocaleString("fr-FR")} · {a.timezone} · {a.item_count} produit(s)</div></div>
          {["SCHEDULED", "STARTING", "LIVE", "PAUSED", "ENDING"].includes(a.state) && <Link to={`/merchant/auto-lives/${a.id}`}><Button size="sm">Lecteur & suivi</Button></Link>}
          {a.state === "SCHEDULED" && <><Button size="sm" variant="outline" onClick={() => edit(a)}>Modifier</Button><Button size="sm" variant="ghost" onClick={() => cancel(a)}>Annuler</Button></>}
        </div>))}
        {!rows.length && <EmptyState title="Aucune émission automatique" description="Programmez une émission à partir d'une playlist." />}</div>
      {form !== null && <AutoForm shop={shop} playlists={playlists} live={form || null} onClose={(r) => { setForm(null); if (r) load(); }} />}
    </div>
  );
}

export function MerchantAutoLives() {
  const { shop } = useMerchant();
  const [products, setProducts] = useState([]);
  const [videos, setVideos] = useState([]);
  const [playlists, setPlaylists] = useState([]);
  const [tab, setTab] = useState("schedules");
  useEffect(() => { api.get("/products/mine?all_shops=true").then((r) => setProducts((r.data.products || []).filter((p) => p.shop_id === shop.id))).catch(() => {}); }, [shop.id]);
  useEffect(() => {
    api.get("/live-auto/m/videos", { params: { shop_id: shop.id } }).then((r) => setVideos(r.data)).catch(() => {});
    api.get("/live-auto/m/playlists", { params: { shop_id: shop.id } }).then((r) => setPlaylists(r.data)).catch(() => {});
  }, [shop.id, tab]);
  return (
    <div data-testid="auto-lives">
      <PageHeader title="Mes lives automatiques" subtitle="Vidéos préparées, enchères automatiques. Le planning et les enchères tournent sur le serveur ; la lecture se fait dans votre navigateur (page « Lecteur »)."
        action={<Link to="/merchant/lives"><Button variant="outline" size="sm">Live manuel</Button></Link>} />
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList><TabsTrigger value="schedules">Émissions</TabsTrigger><TabsTrigger value="playlists">Playlists de vente</TabsTrigger><TabsTrigger value="videos">Vidéos</TabsTrigger></TabsList>
        <TabsContent value="schedules"><SchedulesTab shop={shop} playlists={playlists} /></TabsContent>
        <TabsContent value="playlists"><PlaylistsTab shop={shop} videos={videos} products={products} /></TabsContent>
        <TabsContent value="videos"><VideosTab shop={shop} products={products} /></TabsContent>
      </Tabs>
    </div>
  );
}

export function StorageAdmin() {
  const [c, setC] = useState(null);
  const load = useCallback(() => api.get("/live-auto/admin/storage").then((r) => setC({ ...r.data, secret_key: "" })).catch(() => {}), []);
  useEffect(() => { load(); }, [load]);
  if (!c) return null;
  const set = (k, v) => setC({ ...c, [k]: v });
  const save = async () => { try { await api.put("/live-auto/admin/storage", c); toast.success("Stockage enregistré"); load(); } catch (e) { toast.error(apiErr(e)); } };
  const test = async () => { try { await api.post("/live-auto/admin/storage/test"); toast.success("Stockage opérationnel"); } catch (e) { toast.error(apiErr(e)); } };
  return (
    <div className="mt-4 max-w-2xl border rounded-lg p-3 space-y-2" data-testid="storage-admin">
      <div className="font-semibold text-sm">Stockage vidéo (compatible S3) — lives automatiques</div>
      <div className="grid grid-cols-2 gap-2">
        <F label="Endpoint (https://…)" span><Input value={c.endpoint} onChange={(e) => set("endpoint", e.target.value)} /></F>
        <F label="Bucket"><Input value={c.bucket} onChange={(e) => set("bucket", e.target.value)} /></F>
        <F label="Région"><Input value={c.region} onChange={(e) => set("region", e.target.value)} /></F>
        <F label="Access key"><Input value={c.access_key} onChange={(e) => set("access_key", e.target.value)} /></F>
        <F label={`Secret key ${c.secret_set ? "(déjà enregistrée)" : ""}`}><Input type="password" autoComplete="new-password" value={c.secret_key} onChange={(e) => set("secret_key", e.target.value)} /></F>
        <F label="Taille max (Mo)"><Input type="number" value={c.max_mb} onChange={(e) => set("max_mb", e.target.value)} /></F>
        <F label="Durée max d'une vidéo (s)"><Input type="number" value={c.max_seconds} onChange={(e) => set("max_seconds", e.target.value)} /></F>
        <F label="Résolution min (hauteur px)"><Input type="number" value={c.min_height} onChange={(e) => set("min_height", e.target.value)} /></F>
      </div>
      <p className="text-[11px] text-muted-foreground">Le bucket doit autoriser le CORS (méthodes PUT, GET et en-tête Content-Type) depuis https://africashop.win.</p>
      <div className="flex gap-2"><Button onClick={save}>Enregistrer</Button><Button variant="outline" onClick={test}>Tester</Button></div>
    </div>
  );
}
