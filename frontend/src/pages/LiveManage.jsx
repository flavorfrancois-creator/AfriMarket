import { CastPanel } from "@/pages/LiveCast";
import React, { useEffect, useRef, useState, useCallback } from "react";
import { Link, useParams, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Room, RoomEvent, createLocalTracks } from "livekit-client";
import { Plus, Trash2, Copy, Play, Square, Gavel, ArrowUp, ArrowDown, Video, Mic, Users, Star, Shield } from "lucide-react";
import api, { apiErr, uploadImage } from "@/lib/api";
import { useMerchant } from "@/pages/Merchant";
import { PageHeader, StatCard, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { LiveBadge, ItemBadge, fmt } from "@/pages/Live";

const Sel = (p) => <select {...p} className={`h-10 w-full rounded-md border border-input bg-background px-2 text-sm ${p.className || ""}`} />;
const Field = ({ label, children }) => <label className="block text-xs font-medium space-y-1"><span>{label}</span>{children}</label>;
const today = () => new Date().toISOString().slice(0, 10);
const toLocalInput = (iso) => { if (!iso) return ""; const d = new Date(iso); return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16); };

/* ---------------- Live form ---------------- */
function LiveForm({ live, shopId, cfg, onClose }) {
  const [f, setF] = useState(live ? { ...live, scheduled_at: toLocalInput(live.scheduled_at) } : {
    title: "", description: "", cover: "", category: cfg.categories?.[0] || "", scheduled_at: "", item_ids: [],
    sale_mode: "MIXED", visibility: "PUBLIC", quality: "auto", payment_deadline_minutes: cfg.default_payment_deadline_minutes });
  const [items, setItems] = useState([]);
  const day = (f.scheduled_at || new Date().toISOString()).slice(0, 10);
  useEffect(() => { api.get("/live/m/daily", { params: { shop_id: shopId, date: day } }).then((r) => setItems(r.data)).catch(() => {}); }, [day, shopId]);
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));
  const up = async (e) => { const file = e.target.files?.[0]; if (!file) return; try { set("cover", await uploadImage(file)); } catch (er) { toast.error(apiErr(er)); } };
  const toggle = (id) => set("item_ids", f.item_ids.includes(id) ? f.item_ids.filter((i) => i !== id) : [...f.item_ids, id]);
  const save = async () => {
    const body = { title: f.title, description: f.description, cover: f.cover, category: f.category,
      scheduled_at: f.scheduled_at ? new Date(f.scheduled_at).toISOString() : null, item_ids: f.item_ids, sale_mode: f.sale_mode,
      visibility: f.visibility, quality: f.quality, payment_deadline_minutes: f.payment_deadline_minutes ? +f.payment_deadline_minutes : null };
    try {
      if (live) await api.put(`/live/m/lives/${live.id}`, body); else await api.post("/live/m/lives", body, { params: { shop_id: shopId } });
      toast.success("Live enregistré"); onClose(true);
    } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <Dialog open onOpenChange={() => onClose(false)}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader><DialogTitle>{live ? "Modifier le live" : "Créer un live"}</DialogTitle></DialogHeader>
        <Field label="Titre"><Input value={f.title} onChange={(e) => set("title", e.target.value)} /></Field>
        <Field label="Description"><Textarea value={f.description} onChange={(e) => set("description", e.target.value)} /></Field>
        <Field label="Image de couverture"><input type="file" accept="image/*" onChange={up} />{f.cover && <img src={f.cover} alt="" className="h-20 rounded mt-1" />}</Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Catégorie"><Sel value={f.category} onChange={(e) => set("category", e.target.value)}>{(cfg.categories || []).map((c) => <option key={c}>{c}</option>)}</Sel></Field>
          <Field label="Date et heure"><Input type="datetime-local" value={f.scheduled_at} onChange={(e) => set("scheduled_at", e.target.value)} /></Field>
          <Field label="Mode de vente"><Sel value={f.sale_mode} onChange={(e) => set("sale_mode", e.target.value)}><option value="DIRECT">Vente directe</option><option value="AUCTION">Vente aux enchères</option><option value="MIXED">Vente mixte</option></Sel></Field>
          <Field label="Visibilité"><Sel value={f.visibility} onChange={(e) => set("visibility", e.target.value)}><option value="PUBLIC">Public</option><option value="UNLISTED">Non listé (lien)</option></Sel></Field>
          <Field label="Qualité vidéo"><Sel value={f.quality} onChange={(e) => set("quality", e.target.value)}><option value="auto">Adaptative</option><option value="720p">720p</option><option value="480p">480p</option></Sel></Field>
          <Field label="Délai de paiement (min)"><Input type="number" value={f.payment_deadline_minutes || ""} onChange={(e) => set("payment_deadline_minutes", e.target.value)} /></Field>
        </div>
        <div>
          <div className="text-xs font-medium mb-1">Produits à présenter (articles du jour du {day}) — aucun coché = tous les articles du jour</div>
          {items.length === 0 ? <p className="text-xs text-muted-foreground">Aucun article ce jour. Ajoutez-en dans l'onglet « Articles du jour ».</p> :
            items.map((i) => <label key={i.id} className="flex items-center gap-2 text-sm py-0.5"><input type="checkbox" checked={f.item_ids.includes(i.id)} onChange={() => toggle(i.id)} /> {i.name} <ItemBadge it={{ ...i, state: "AVAILABLE" }} /></label>)}
        </div>
        <DialogFooter><Button disabled={f.title.trim().length < 3} onClick={save}>Enregistrer</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/* ---------------- Daily list ---------------- */
function DailyTab({ shop }) {
  const [date, setDate] = useState(today());
  const [items, setItems] = useState([]);
  const [dates, setDates] = useState([]);
  const [products, setProducts] = useState([]);
  const [edit, setEdit] = useState(null);
  const load = useCallback(() => {
    api.get("/live/m/daily", { params: { shop_id: shop.id, date } }).then((r) => setItems(r.data)).catch(() => {});
    api.get("/live/m/daily-dates", { params: { shop_id: shop.id } }).then((r) => setDates(r.data)).catch(() => {});
  }, [shop.id, date]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { api.get("/products/mine?all_shops=true").then((r) => setProducts((r.data.products || []).filter((p) => p.shop_id === shop.id))).catch(() => {}); }, [shop.id]);
  const toggleActive = (i) => api.put(`/live/m/daily/${i.id}`, { active: !i.active }).then(load).catch((e) => toast.error(apiErr(e)));
  const del = (i) => window.confirm("Supprimer cet article ?") && api.delete(`/live/m/daily/${i.id}`).then(load).catch((e) => toast.error(apiErr(e)));
  const move = async (idx, dir) => {
    const j = idx + dir; if (j < 0 || j >= items.length) return;
    const a = items[idx]; const b = items[j];
    await Promise.all([api.put(`/live/m/daily/${a.id}`, { order: j }), api.put(`/live/m/daily/${b.id}`, { order: idx })]).catch((e) => toast.error(apiErr(e)));
    load();
  };
  const dup = async () => {
    const from = window.prompt("Dupliquer la liste du jour (AAAA-MM-JJ) :", dates.find((d) => d.date !== date)?.date || "");
    if (!from) return;
    try { await api.post("/live/m/daily-duplicate", { from_date: from, to_date: date }, { params: { shop_id: shop.id } }); toast.success("Liste dupliquée"); load(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div>
      <div className="flex flex-wrap gap-2 items-end mb-3">
        <Field label="Journée"><Input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></Field>
        <Button onClick={() => setEdit({})}><Plus className="w-4 h-4 mr-1" /> Ajouter un article</Button>
        <Button variant="outline" onClick={dup}><Copy className="w-4 h-4 mr-1" /> Dupliquer une journée</Button>
      </div>
      {dates.length > 0 && <div className="flex flex-wrap gap-1 mb-3 text-xs">{dates.slice(0, 14).map((d) => <button key={d.date} onClick={() => setDate(d.date)} className={`px-2 py-1 rounded border ${d.date === date ? "bg-primary text-white" : ""}`}>{d.date} ({d.count})</button>)}</div>}
      {items.length === 0 ? <EmptyState title="Aucun article ce jour" description="Ajoutez les produits que vous présenterez pendant vos lives." /> : (
        <div className="space-y-2">
          {items.map((i, idx) => (
            <div key={i.id} className={`bg-card border rounded-lg p-2 flex items-center gap-3 ${i.active ? "" : "opacity-50"}`}>
              <div className="w-14 h-14 bg-muted rounded overflow-hidden">{i.image && <img src={i.image} alt="" className="w-full h-full object-cover" />}</div>
              <div className="flex-1 min-w-0">
                <div className="font-semibold text-sm truncate">{i.name}</div>
                <div className="text-xs text-muted-foreground">{i.sale_type === "AUCTION" ? `Enchère dès ${fmt(i.start_price, i.currency)}` : `Vente directe ${fmt(i.price, i.currency)}`} · qté {i.qty}</div>
              </div>
              <div className="flex gap-1 flex-wrap justify-end">
                <Button size="icon" variant="ghost" onClick={() => move(idx, -1)}><ArrowUp className="w-4 h-4" /></Button>
                <Button size="icon" variant="ghost" onClick={() => move(idx, 1)}><ArrowDown className="w-4 h-4" /></Button>
                <Button size="sm" variant="outline" onClick={() => toggleActive(i)}>{i.active ? "Désactiver" : "Activer"}</Button>
                <Button size="sm" variant="outline" onClick={() => setEdit(i)}>Modifier</Button>
                <Button size="icon" variant="ghost" onClick={() => del(i)}><Trash2 className="w-4 h-4" /></Button>
              </div>
            </div>))}
        </div>)}
      {edit && <ItemForm item={edit} date={date} shop={shop} products={products} onClose={(r) => { setEdit(null); if (r) load(); }} />}
    </div>
  );
}

function ItemForm({ item, date, shop, products, onClose, quickLiveId }) {
  const isNew = !item.id;
  const [f, setF] = useState(isNew ? { product_id: "", currency: shop?.currency || "", name: "", description: "", image: "", price: "", qty: 1, sale_type: "DIRECT", start_price: "", reserve_price: "", increment: "", duration_seconds: 120, extension_seconds: 20, buy_now_price: "", available_from: "", available_to: "" }
    : { ...item, available_from: toLocalInput(item.available_from), available_to: toLocalInput(item.available_to) });
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));
  const pick = (pid) => { const p = products.find((x) => x.id === pid); setF((x) => ({ ...x, product_id: pid, name: p?.name || x.name, image: p?.image || x.image, description: p?.description || x.description, price: p?.price_simple ?? x.price })); };
  const up = async (e) => { const file = e.target.files?.[0]; if (!file) return; try { set("image", await uploadImage(file)); } catch (er) { toast.error(apiErr(er)); } };
  const num = (v) => (v === "" || v == null ? null : +v);
  const save = async () => {
    const body = { currency: f.currency || null, name: f.name, description: f.description, image: f.image, price: num(f.price), qty: +f.qty, sale_type: f.sale_type,
      start_price: num(f.start_price), reserve_price: num(f.reserve_price), increment: num(f.increment), duration_seconds: +f.duration_seconds,
      extension_seconds: +f.extension_seconds, buy_now_price: num(f.buy_now_price),
      available_from: f.available_from ? new Date(f.available_from).toISOString() : null, available_to: f.available_to ? new Date(f.available_to).toISOString() : null };
    try {
      if (isNew && quickLiveId) await api.post(`/live/m/lives/${quickLiveId}/quick-item`, { ...body, date, product_id: f.product_id || null });
      else if (isNew) await api.post("/live/m/daily", { ...body, date, product_id: f.product_id || null }, { params: { shop_id: shop.id } });
      else await api.put(`/live/m/daily/${item.id}`, body);
      toast.success("Article enregistré"); onClose(true);
    } catch (e) { toast.error(apiErr(e)); }
  };
  const auction = f.sale_type === "AUCTION";
  return (
    <Dialog open onOpenChange={() => onClose(false)}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader><DialogTitle>{isNew ? "Ajouter un article" : "Modifier l'article"} — {date}</DialogTitle></DialogHeader>
        {isNew && <Field label="Produit de ma boutique (facultatif)"><Sel value={f.product_id} onChange={(e) => pick(e.target.value)}><option value="">— Article libre (hors boutique en ligne) —</option>{products.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</Sel></Field>}
        <Field label="Nom"><Input value={f.name || ""} onChange={(e) => set("name", e.target.value)} /></Field>
        <Field label="Description"><Textarea value={f.description || ""} onChange={(e) => set("description", e.target.value)} /></Field>
        <Field label="Photo"><input type="file" accept="image/*" onChange={up} />{f.image && <img src={f.image} alt="" className="h-16 rounded mt-1" />}</Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Type de vente"><Sel value={f.sale_type} onChange={(e) => set("sale_type", e.target.value)}><option value="DIRECT">Vente directe</option><option value="AUCTION">Enchère</option></Sel></Field>
          <Field label="Quantité"><Input type="number" min="1" value={f.qty} onChange={(e) => set("qty", e.target.value)} /></Field>
          {!auction && <Field label="Prix de vente"><Input type="number" value={f.price ?? ""} onChange={(e) => set("price", e.target.value)} /></Field>}
          {auction && <>
            <Field label="Prix de départ"><Input type="number" value={f.start_price ?? ""} onChange={(e) => set("start_price", e.target.value)} /></Field>
            <Field label="Prix de réserve (facultatif)"><Input type="number" value={f.reserve_price ?? ""} onChange={(e) => set("reserve_price", e.target.value)} /></Field>
            <Field label="Incrément minimum"><Input type="number" value={f.increment ?? ""} onChange={(e) => set("increment", e.target.value)} /></Field>
            <Field label="Durée (secondes)"><Input type="number" value={f.duration_seconds} onChange={(e) => set("duration_seconds", e.target.value)} /></Field>
            <Field label="Prolongation auto (s)"><Input type="number" value={f.extension_seconds} onChange={(e) => set("extension_seconds", e.target.value)} /></Field>
            <Field label="Achat immédiat (facultatif)"><Input type="number" value={f.buy_now_price ?? ""} onChange={(e) => set("buy_now_price", e.target.value)} /></Field>
          </>}
          <Field label="Disponible à partir de"><Input type="datetime-local" value={f.available_from || ""} onChange={(e) => set("available_from", e.target.value)} /></Field>
          <Field label="Disponible jusqu'à"><Input type="datetime-local" value={f.available_to || ""} onChange={(e) => set("available_to", e.target.value)} /></Field>
        </div>
        <Field label="Monnaie des prix (ex. XOF, XAF, CDF, NGN, USD, EUR)"><Input value={f.currency || ""} maxLength={5} onChange={(e) => set("currency", e.target.value.toUpperCase())} /></Field>
        <p className="text-[11px] text-muted-foreground">Prix de départ, incrément et prix de vente sont dans cette monnaie. Vous pouvez aussi les modifier au moment du live.</p>
        <DialogFooter><Button disabled={isNew && !f.product_id && !(f.name || "").trim()} onClick={save}>Enregistrer</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/* ---------------- Stats ---------------- */
function StatsTab({ shop }) {
  const [s, setS] = useState(null);
  useEffect(() => { api.get("/live/m/stats", { params: { shop_id: shop.id } }).then((r) => setS(r.data)).catch(() => setS({})); }, [shop.id]);
  if (!s) return <Loading />;
  return <StatsView s={s} />;
}
export function StatsView({ s }) {
  return (
    <div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <StatCard label="Lives" value={s.lives ?? 0} />
        <StatCard label="Spectateurs" value={s.viewers_total ?? 0} />
        <StatCard label="Moy. spectateurs" value={s.viewers_avg ?? 0} />
        <StatCard label="Durée totale (min)" value={Math.round((s.duration_seconds || 0) / 60)} />
        <StatCard label="Enchères" value={s.bids ?? 0} />
        <StatCard label="Ventes" value={s.sold ?? 0} />
        <StatCard label="Chiffre d'affaires" value={fmt(s.revenue)} />
        <StatCard label="Conversion" value={`${s.conversion ?? 0}%`} />
      </div>
      <div className="grid md:grid-cols-2 gap-4 mt-4 text-sm">
        <div className="bg-card border rounded-lg p-3"><b>Produits populaires</b>{(s.top_products || []).map((p) => <div key={p.name} className="flex justify-between"><span>{p.name}</span><span>{p.qty}</span></div>)}</div>
        <div className="bg-card border rounded-lg p-3"><b>Meilleurs clients</b>{(s.top_customers || []).map((c, i) => <div key={i} className="flex justify-between"><span>{c.name}</span><span>{fmt(c.total)}</span></div>)}</div>
      </div>
    </div>
  );
}

/* ---------------- Merchant lives page ---------------- */
export function MerchantLives() {
  const { shop } = useMerchant();
  const navigate = useNavigate();
  const [lives, setLives] = useState(null);
  const [cfg, setCfg] = useState(null);
  const [form, setForm] = useState(null);
  const load = useCallback(() => api.get("/live/m/lives", { params: { shop_id: shop.id } }).then((r) => setLives(r.data)).catch(() => setLives([])), [shop.id]);
  useEffect(() => { load(); api.get("/live/config").then((r) => setCfg(r.data)); }, [load]);
  const cancel = (l) => window.confirm("Annuler ce live ?") && api.post(`/live/m/lives/${l.id}/cancel`).then(load).catch((e) => toast.error(apiErr(e)));
  if (!lives || !cfg) return <Loading />;
  return (
    <div data-testid="merchant-lives">
      <PageHeader title="Mes lives" subtitle="Créez et diffusez vos émissions de vente en direct"
        action={<><Link to="/merchant/auto-lives"><Button variant="outline" className="mr-2">Mode automatique</Button></Link><Button onClick={() => setForm({})}><Plus className="w-4 h-4 mr-1" /> Créer un live</Button></>} />
      {!cfg.video_configured && <div className="mb-3 p-3 rounded-lg bg-amber-50 border border-amber-300 text-sm">Le service vidéo (LiveKit) n'est pas encore configuré par l'administrateur : la diffusion est indisponible.</div>}
      <Tabs defaultValue="lives">
        <TabsList><TabsTrigger value="lives">Mes lives</TabsTrigger><TabsTrigger value="daily">Articles du jour</TabsTrigger><TabsTrigger value="stats">Statistiques</TabsTrigger></TabsList>
        <TabsContent value="lives">
          {lives.length === 0 ? <EmptyState title="Aucun live" description="Créez votre premier live." /> : (
            <div className="space-y-2 mt-3">
              {lives.map((l) => (
                <div key={l.id} className="bg-card border rounded-lg p-3 flex flex-wrap items-center gap-3">
                  <div className="w-20 h-12 bg-muted rounded overflow-hidden">{l.cover && <img src={l.cover} alt="" className="w-full h-full object-cover" />}</div>
                  <div className="flex-1 min-w-[160px]">
                    <div className="font-semibold text-sm">{l.title} <LiveBadge status={l.status} /></div>
                    <div className="text-xs text-muted-foreground">{l.scheduled_at ? new Date(l.scheduled_at).toLocaleString("fr-FR") : "Non programmé"} · {l.total_viewers || 0} spectateurs · {l.sold_count || 0} vendus · {fmt(l.revenue)} · {l.bid_count || 0} enchères</div>
                  </div>
                  <div className="flex gap-1">
                    {(l.status === "SCHEDULED" || l.status === "LIVE") && <Button size="sm" onClick={() => navigate(`/merchant/lives/${l.id}/control`)}><Play className="w-4 h-4 mr-1" />{l.status === "LIVE" ? "Tableau de contrôle" : "DÉMARRER MON LIVE"}</Button>}
                    {l.status === "SCHEDULED" && <Button size="sm" variant="outline" onClick={() => setForm(l)}>Modifier</Button>}
                    {l.status === "SCHEDULED" && <Button size="sm" variant="ghost" onClick={() => cancel(l)}>Annuler</Button>}
                    {(l.status === "ENDED" || l.status === "SUSPENDED") && <Link to={`/merchant/lives/${l.id}/control`}><Button size="sm" variant="outline">Détails</Button></Link>}
                  </div>
                </div>))}
            </div>)}
        </TabsContent>
        <TabsContent value="daily"><DailyTab shop={shop} /></TabsContent>
        <TabsContent value="stats"><StatsTab shop={shop} /></TabsContent>
      </Tabs>
      {form && <LiveForm live={form.id ? form : null} shopId={shop.id} cfg={cfg} onClose={(r) => { setForm(null); if (r) load(); }} />}
    </div>
  );
}

/* ---------------- Control panel ---------------- */
export function MerchantLiveControl() {
  const { id } = useParams();
  const [live, setLive] = useState(null);
  const [chat, setChat] = useState([]);
  const [mods, setMods] = useState([]);
  const [chatters, setChatters] = useState([]);
  const [bids, setBids] = useState({});
  const [quick, setQuick] = useState(false);
  const [order, setOrder] = useState([]);
  const [devices, setDevices] = useState({ cams: [], mics: [] });
  const [cam, setCam] = useState("");
  const [mic, setMic] = useState("");
  const [camOn, setCamOn] = useState(true);
  const [micOn, setMicOn] = useState(true);
  const [pub, setPub] = useState("idle");
  const [override, setOverride] = useState(null);
  const preview = useRef(null);
  const tracks = useRef([]);
  const room = useRef(null);
  const seq = useRef(0);
  const reload = useCallback(async () => {
    try { const { data } = await api.get(`/live/m/lives/${id}`); setLive(data); setOrder((o) => (o.length ? o : data.items.map((i) => i.id))); } catch (e) { toast.error(apiErr(e)); }
  }, [id]);
  useEffect(() => { reload(); const i = setInterval(reload, 2000); return () => clearInterval(i); }, [reload]);
  useEffect(() => {
    if (!live || live.status !== "LIVE") return undefined;
    const i = setInterval(async () => {
      try { const { data } = await api.get(`/live/${id}/poll`, { params: { since: seq.current } }); seq.current = data.seq; if (data.chat.length) setChat((c) => [...c, ...data.chat].slice(-100)); } catch (e) { /* ignore */ }
    }, 1500);
    return () => clearInterval(i);
  }, [id, live?.status]); // eslint-disable-line
  const loadMods = () => { api.get(`/live/m/lives/${id}/moderators`).then((r) => setMods(r.data)).catch(() => {}); api.get(`/live/m/lives/${id}/chatters`).then((r) => setChatters(r.data)).catch(() => {}); };
  useEffect(() => { loadMods(); }, [id]); // eslint-disable-line

  const startPreview = useCallback(async () => {
    tracks.current.forEach((t) => t.stop());
    try {
      const t = await createLocalTracks({ audio: micOn ? (mic ? { deviceId: mic } : true) : false, video: camOn ? (cam ? { deviceId: cam, resolution: { width: 1280, height: 720 } } : { resolution: { width: 1280, height: 720 } }) : false });
      tracks.current = t;
      const v = t.find((x) => x.kind === "video");
      if (v && preview.current) v.attach(preview.current);
      const list = await navigator.mediaDevices.enumerateDevices();
      setDevices({ cams: list.filter((d) => d.kind === "videoinput"), mics: list.filter((d) => d.kind === "audioinput") });
    } catch (e) { toast.error("Caméra/micro inaccessible : autorisez l'accès dans le navigateur"); }
  }, [cam, mic, camOn, micOn]);
  useEffect(() => { if (live && live.status !== "ENDED" && live.status !== "SUSPENDED" && live.status !== "CANCELLED" && pub !== "live") startPreview(); /* eslint-disable-next-line */ }, [live?.status, cam, mic, camOn, micOn]);
  useEffect(() => () => { tracks.current.forEach((t) => t.stop()); room.current?.disconnect(); }, []);

  const connectPublisher = async () => {
    try {
      const { data } = await api.post(`/live/m/lives/${id}/publisher-token`);
      const r = new Room();
      r.on(RoomEvent.Disconnected, () => setPub("lost"));
      await r.connect(data.url, data.token);
      for (const t of tracks.current) await r.localParticipant.publishTrack(t);
      room.current = r; setPub("live");
    } catch (e) { setPub("error"); toast.error(apiErr(e)); }
  };
  const start = async () => {
    try { await api.post(`/live/m/lives/${id}/start`); await connectPublisher(); reload(); toast.success("Vous êtes en direct"); } catch (e) { toast.error(apiErr(e)); }
  };
  const end = async () => {
    if (!window.confirm("Terminer le live ?")) return;
    try { await api.post(`/live/m/lives/${id}/end`); room.current?.disconnect(); tracks.current.forEach((t) => t.stop()); setPub("idle"); reload(); } catch (e) { toast.error(apiErr(e)); }
  };
  useEffect(() => { if (live?.status === "LIVE" && pub === "idle" && tracks.current.length) connectPublisher(); /* eslint-disable-next-line */ }, [live?.status]);

  const launch = async (item, over = {}) => {
    try { await api.post(`/live/m/lives/${id}/auctions`, { item_id: item.id, ...over }); toast.success("Enchère lancée"); setOverride(null); reload(); } catch (e) { toast.error(apiErr(e)); }
  };
  const validateA = (a) => window.confirm(`Valider l'enchère de ${a.last_bidder} à ${fmt(a.current_price, a.currency)} ?`) && api.post(`/live/m/lives/${id}/auctions/${a.id}/validate`).then(() => { toast.success("Enchère validée : le client passe au paiement"); reload(); }).catch((e) => toast.error(apiErr(e)));
  const stopA = (a) => api.post(`/live/m/lives/${id}/auctions/${a.id}/stop`).then(() => { toast.success("Enchère arrêtée"); reload(); }).catch((e) => toast.error(apiErr(e)));
  const feature = (i) => api.post(`/live/m/lives/${id}/feature`, { item_id: i.id }).then(() => toast.success("Article mis en avant")).catch((e) => toast.error(apiErr(e)));
  const saveOrder = (o) => { setOrder(o); api.put(`/live/m/lives/${id}/items`, { item_ids: o }).then(reload).catch((e) => toast.error(apiErr(e))); };
  const move = (idx, d) => { const o = [...order]; const j = idx + d; if (j < 0 || j >= o.length) return; [o[idx], o[j]] = [o[j], o[idx]]; saveOrder(o); };
  const delMsg = (m) => api.delete(`/live/${id}/chat/${m.id}`).then(() => setChat((c) => c.filter((x) => x.id !== m.id))).catch((e) => toast.error(apiErr(e)));
  const block = (u) => api.post(`/live/${id}/block`, { user_id: u }).then(() => toast.success("Bloqué")).catch((e) => toast.error(apiErr(e)));
  const addMod = (u) => api.post(`/live/m/lives/${id}/moderators`, { user_id: u }).then(loadMods).catch((e) => toast.error(apiErr(e)));
  const rmMod = (u) => api.delete(`/live/m/lives/${id}/moderators/${u}`).then(loadMods).catch((e) => toast.error(apiErr(e)));
  const showBids = (a) => api.get(`/live/m/lives/${id}/auctions/${a.id}/bids`).then((r) => setBids((b) => ({ ...b, [a.id]: r.data }))).catch((e) => toast.error(apiErr(e)));

  if (!live) return <Loading />;
  const byId = Object.fromEntries(live.items.map((i) => [i.id, i]));
  const stateById = Object.fromEntries((live.state?.items || []).map((i) => [i.id, i]));
  const running = live.state?.auction;
  const isLive = live.status === "LIVE";
  const finished = ["ENDED", "SUSPENDED", "CANCELLED"].includes(live.status);
  return (
    <div data-testid="live-control">
      <PageHeader title={live.title} subtitle={<span className="flex items-center gap-2"><LiveBadge status={live.status} /> {isLive && <><Users className="w-4 h-4" /> {live.state.viewers} spectateurs</>}</span>}
        action={<Link to="/merchant/lives"><Button variant="outline" size="sm">Retour</Button></Link>} />
      <div className="grid lg:grid-cols-2 gap-4">
        <div className="space-y-3">
          {!finished && <CastPanel liveId={id} isLive={isLive} />}
          {!finished && (
            <div className="bg-card border rounded-xl p-3">
              <video ref={preview} autoPlay muted playsInline className="w-full aspect-video bg-black rounded-lg" />
              <div className="grid grid-cols-2 gap-2 mt-2">
                <Sel value={cam} onChange={(e) => setCam(e.target.value)}><option value="">Caméra par défaut</option>{devices.cams.map((d) => <option key={d.deviceId} value={d.deviceId}>{d.label || "Caméra"}</option>)}</Sel>
                <Sel value={mic} onChange={(e) => setMic(e.target.value)}><option value="">Micro par défaut</option>{devices.mics.map((d) => <option key={d.deviceId} value={d.deviceId}>{d.label || "Micro"}</option>)}</Sel>
              </div>
              <div className="flex flex-wrap gap-2 mt-2">
                <Button size="sm" variant={camOn ? "secondary" : "outline"} onClick={() => setCamOn(!camOn)}><Video className="w-4 h-4 mr-1" />{camOn ? "Caméra activée" : "Caméra coupée"}</Button>
                <Button size="sm" variant={micOn ? "secondary" : "outline"} onClick={() => setMicOn(!micOn)}><Mic className="w-4 h-4 mr-1" />{micOn ? "Micro activé" : "Micro coupé"}</Button>
                <span className="text-xs self-center">Connexion : {navigator.onLine ? "✅ en ligne" : "❌ hors ligne"} · Diffusion : {pub === "live" ? "✅ active" : pub === "error" ? "❌ erreur" : pub === "lost" ? "⚠️ perdue" : "en attente"}</span>
              </div>
              <div className="flex gap-2 mt-3">
                {live.status === "SCHEDULED" && <Button className="bg-red-600 hover:bg-red-700" onClick={start}><Play className="w-4 h-4 mr-1" /> DÉMARRER MON LIVE</Button>}
                {isLive && pub !== "live" && <Button variant="outline" onClick={connectPublisher}>Reconnecter la diffusion</Button>}
                {isLive && <Button variant="destructive" onClick={end}><Square className="w-4 h-4 mr-1" /> Terminer le live</Button>}
              </div>
            </div>)}
          <div className="bg-card border rounded-xl p-3">
            <div className="flex items-center justify-between mb-2"><div className="font-semibold text-sm">Articles du jour (ordre du bandeau)</div>
              <Button size="sm" variant="outline" onClick={() => setQuick(true)} data-testid="quick-item">+ Ajouter un article</Button></div>
            {order.map((iid, idx) => {
              const it = byId[iid]; const st = stateById[iid]; if (!it) return null;
              return (
                <div key={iid} className="flex items-center gap-2 py-1.5 border-b last:border-0">
                  <div className="w-10 h-10 bg-muted rounded overflow-hidden">{it.image && <img src={it.image} alt="" className="w-full h-full object-cover" />}</div>
                  <div className="flex-1 min-w-0"><div className="text-sm font-medium truncate">{it.name}</div><div className="text-xs"><ItemBadge it={st || it} /> qté {it.qty}</div></div>
                  <div className="flex gap-1 flex-wrap justify-end">
                    <Button size="icon" variant="ghost" onClick={() => move(idx, -1)}><ArrowUp className="w-4 h-4" /></Button>
                    <Button size="icon" variant="ghost" onClick={() => move(idx, 1)}><ArrowDown className="w-4 h-4" /></Button>
                    {isLive && <Button size="icon" variant="ghost" title="Mettre en avant" onClick={() => feature(it)}><Star className="w-4 h-4" /></Button>}
                    {isLive && it.sale_type === "AUCTION" && it.qty > 0 && !running && <>
                      <Button size="sm" className="bg-red-600 hover:bg-red-700" onClick={() => launch(it)}><Gavel className="w-4 h-4 mr-1" />Lancer</Button>
                      <Button size="sm" variant="outline" onClick={() => setOverride({ item: it, start_price: it.start_price, duration_seconds: it.duration_seconds, increment: it.increment })}>Régler</Button></>}
                  </div>
                </div>);
            })}
            {order.length === 0 && <p className="text-xs text-muted-foreground">Aucun article. Ajoutez-en dans « Articles du jour ».</p>}
          </div>
        </div>
        <div className="space-y-3">
          {running && (
            <div className="border border-red-500 bg-red-50/40 rounded-xl p-3">
              <div className="flex items-center justify-between gap-2"><b>{running.name}</b><Button size="sm" variant="destructive" onClick={() => stopA(running)}>Arrêter l'enchère</Button></div>
              <Button className="w-full mt-2 bg-green-600 hover:bg-green-700 text-base h-12" disabled={!running.last_bidder} onClick={() => validateA(running)} data-testid="validate-bid">✔ VALIDER l'enchère de {running.last_bidder || "—"}</Button>
              <div className="text-sm mt-1">Prix actuel <b>{fmt(running.current_price, running.currency)}</b> · {running.bid_count} enchères · {running.bidders} participants · dernier : {running.last_bidder || "—"}</div>
              <Button size="sm" variant="ghost" onClick={() => showBids(running)}>Voir les enchères reçues</Button>
            </div>)}
          <div className="bg-card border rounded-xl p-3">
            <div className="font-semibold text-sm mb-2">Enchères</div>
            {live.auctions.length === 0 ? <p className="text-xs text-muted-foreground">Aucune enchère.</p> : live.auctions.map((a) => (
              <div key={a.id} className="text-sm py-1 border-b last:border-0">
                <div className="flex justify-between"><span>{a.name}</span><span>{a.status === "RUNNING" ? "En cours" : a.result === "SOLD" ? `Vendu ${fmt(a.current_price, a.currency)}` : a.result === "UNSOLD" ? "Non vendu" : a.status}</span></div>
                <button className="text-xs text-primary" onClick={() => showBids(a)}>Voir les enchères ({a.bid_count})</button>
                {bids[a.id] && <div className="text-xs mt-1 pl-2">{bids[a.id].map((b) => <div key={b.id}>{new Date(b.at).toLocaleTimeString("fr-FR")} · {b.alias} · {fmt(b.amount, a.currency)}</div>)}</div>}
              </div>))}
          </div>
          <div className="bg-card border rounded-xl p-3">
            <div className="font-semibold text-sm mb-2">Discussion & modération</div>
            <div className="h-48 overflow-y-auto text-sm space-y-1">
              {chat.map((m) => <div key={m.id} className="flex gap-1 items-start"><div className="flex-1"><b>{m.alias}</b> {m.text}</div>
                {m.role !== "HOST" && <><button title="Supprimer" onClick={() => delMsg(m)}><Trash2 className="w-3 h-3" /></button><button title="Bloquer" onClick={() => block(m.user_id)}>🚫</button><button title="Nommer modérateur" onClick={() => addMod(m.user_id)}><Shield className="w-3 h-3" /></button></>}</div>)}
              {chat.length === 0 && <p className="text-xs text-muted-foreground">Aucun message.</p>}
            </div>
            {mods.length > 0 && <div className="mt-2 text-xs">Modérateurs : {mods.map((m) => <span key={m.user_id} className="inline-flex items-center gap-1 mr-2">{m.alias || m.user_id}<button onClick={() => rmMod(m.user_id)}>✕</button></span>)}</div>}
            {chatters.length > 0 && <div className="mt-1 text-[11px] text-muted-foreground">Participants au chat : {chatters.map((c) => c.alias).join(", ")}</div>}
          </div>
          <div className="bg-card border rounded-xl p-3">
            <div className="font-semibold text-sm mb-2">Commandes du live ({live.orders.length})</div>
            {live.orders.map((o) => <div key={o.id} className="flex justify-between text-sm"><span>{o.ref} · {o.customer_name}</span><span>{fmt(o.total, o.currency)} · {o.payment_status}</span></div>)}
          </div>
          <div className="grid grid-cols-3 gap-2 text-center text-xs">
            <div className="bg-card border rounded-lg p-2"><b className="text-base">{live.total_viewers || 0}</b><br />spectateurs</div>
            <div className="bg-card border rounded-lg p-2"><b className="text-base">{live.sold_count || 0}</b><br />vendus</div>
            <div className="bg-card border rounded-lg p-2"><b className="text-base">{fmt(live.revenue)}</b><br />CA</div>
          </div>
        </div>
      </div>
      {quick && <ItemForm item={{}} date={new Date().toISOString().slice(0, 10)} shop={{ id: live.shop_id }} products={[]} quickLiveId={id} onClose={(r) => { setQuick(false); if (r) reload(); }} />}
      {override && (
        <Dialog open onOpenChange={() => setOverride(null)}>
          <DialogContent>
            <DialogHeader><DialogTitle>Régler l'enchère — {override.item.name}</DialogTitle></DialogHeader>
            <Field label="Prix de départ"><Input type="number" value={override.start_price ?? ""} onChange={(e) => setOverride({ ...override, start_price: e.target.value })} /></Field>
            <Field label="Incrément minimum"><Input type="number" value={override.increment ?? ""} onChange={(e) => setOverride({ ...override, increment: e.target.value })} /></Field>
            <Field label="Durée (secondes)"><Input type="number" value={override.duration_seconds ?? ""} onChange={(e) => setOverride({ ...override, duration_seconds: e.target.value })} /></Field>
            <DialogFooter><Button onClick={() => launch(override.item, { start_price: override.start_price ? +override.start_price : undefined, increment: override.increment ? +override.increment : undefined, duration_seconds: override.duration_seconds ? +override.duration_seconds : undefined })}>Lancer</Button></DialogFooter>
          </DialogContent>
        </Dialog>)}
    </div>
  );
}
