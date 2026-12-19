import { WhatsAppOptin } from "@/pages/LiveCast";
import React, { useEffect, useRef, useState, useCallback } from "react";
import { Link, useParams, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Room, RoomEvent, Track } from "livekit-client";
import {
  Radio, Users, Clock, Gavel, ShoppingBag, Send, Maximize, Volume2, VolumeX, Flag, Trash2, Ban, Bell, BellOff, Trophy, List, Plus, X,
} from "lucide-react";
import api, { apiErr } from "@/lib/api";
import { useAuth } from "@/context/AuthContext";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";

export const fmt = (n, cur = "") => `${Number(n || 0).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} ${cur || ""}`.trim();
const EMOJIS = ["👍", "🔥", "😍", "👏", "😂", "💰"];

export const LiveBadge = ({ status }) => {
  const m = {
    LIVE: ["bg-red-600 text-white animate-pulse", "EN DIRECT"],
    SCHEDULED: ["bg-blue-100 text-blue-800", "PROGRAMMÉ"],
    ENDED: ["bg-gray-200 text-gray-700", "TERMINÉ"],
    CANCELLED: ["bg-gray-200 text-gray-700", "ANNULÉ"],
    SUSPENDED: ["bg-red-100 text-red-800", "SUSPENDU"],
  }[status] || ["bg-gray-100", status];
  return <span className={`inline-block text-[11px] font-bold px-2 py-0.5 rounded ${m[0]}`}>{m[1]}</span>;
};

export const ItemBadge = ({ it }) => {
  if (it.state === "SOLD") return <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-gray-800 text-white">VENDU</span>;
  if (it.state === "AUCTION_RUNNING") return <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-red-600 text-white">ENCHÈRE EN COURS</span>;
  if (it.sale_type === "AUCTION") return <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-amber-500 text-white">ENCHÈRE</span>;
  return <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-green-600 text-white">ACHAT DIRECT</span>;
};

function LateBid({ liveId, item, needLogin }) {
  const [v, setV] = useState("");
  const send = async () => {
    if (needLogin()) return;
    try { await api.post(`/live-auto/${liveId}/late-bid`, { item_id: item.id, amount: Number(v) }); toast.success("Offre transmise au vendeur"); setV(""); } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div className="border rounded-lg p-2 space-y-1">
      <p className="text-xs text-muted-foreground">Enchère terminée, mais il reste du stock. Proposez un prix : le vendeur pourra rouvrir une enchère.</p>
      <div className="flex gap-2"><input type="number" value={v} onChange={(e) => setV(e.target.value)} placeholder="Votre offre" className="h-9 flex-1 rounded-md border bg-background px-2 text-sm" />
        <Button size="sm" onClick={send} disabled={!v}>Proposer</Button></div>
    </div>
  );
}

function useTick(ms = 250) {
  const [, setT] = useState(0);
  useEffect(() => { const i = setInterval(() => setT((x) => x + 1), ms); return () => clearInterval(i); }, [ms]);
}

/* ---------------- Live list ---------------- */
export function LiveHome() {
  const { user } = useAuth();
  const [d, setD] = useState(null);
  const load = useCallback(() => api.get("/live/home").then((r) => setD(r.data)).catch(() => setD({ live: [], scheduled: [], popular: [] })), []);
  useEffect(() => { load(); const i = setInterval(load, 15000); return () => clearInterval(i); }, [load]);
  const remind = async (id) => {
    if (!user) return toast.error("Connectez-vous pour activer un rappel");
    try { const { data } = await api.post(`/live/${id}/remind`); toast.success(data.reminded ? "Rappel activé" : "Rappel désactivé"); load(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  if (!d) return <Loading />;
  return (
    <div className="max-w-7xl mx-auto px-4 py-8" data-testid="live-home">
      <PageHeader title="LIVE SHOPPING" subtitle="Regardez les commerçants en direct, enchérissez et achetez en temps réel"
        action={user ? <Link to="/account/live-bids"><Button variant="outline" size="sm"><Gavel className="w-4 h-4 mr-1" /> Mes enchères</Button></Link> : null} />
      <h2 className="font-display font-bold text-lg mb-3 flex items-center gap-2"><Radio className="w-5 h-5 text-red-600" /> Lives en cours</h2>
      {d.live.length === 0 ? <EmptyState title="Aucun live en cours" description="Revenez bientôt ou activez un rappel sur un live programmé." /> : (
        <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4 mb-10">
          {d.live.map((l) => (
            <div key={l.id} className="bg-card border border-border rounded-xl overflow-hidden" data-testid={`live-card-${l.id}`}>
              <div className="relative aspect-video bg-muted">
                {l.cover && <img src={l.cover} alt="" loading="lazy" className="w-full h-full object-cover" />}
                <span className="absolute top-2 left-2"><LiveBadge status="LIVE" /></span>
                <span className="absolute top-2 right-2 bg-black/60 text-white text-xs px-2 py-0.5 rounded flex items-center gap-1"><Users className="w-3 h-3" />{l.viewers}</span>
              </div>
              <div className="p-4">
                <div className="flex items-center gap-2 mb-1">
                  {l.shop_logo && <img src={l.shop_logo} alt="" className="w-7 h-7 rounded-full object-cover" />}
                  <span className="text-sm font-semibold">{l.shop_name}</span>
                  <span className="text-xs text-muted-foreground">· {l.merchant_name}</span>
                </div>
                <div className="font-display font-bold">{l.title}</div>
                <div className="text-xs text-muted-foreground mt-1">{l.category} · {l.products} produit(s)</div>
                <Link to={`/live/${l.id}`}><Button className="w-full mt-3 bg-red-600 hover:bg-red-700">REGARDER LE LIVE</Button></Link>
              </div>
            </div>
          ))}
        </div>
      )}
      <h2 className="font-display font-bold text-lg mb-3 flex items-center gap-2"><Clock className="w-5 h-5 text-primary" /> Lives programmés</h2>
      {d.scheduled.length === 0 ? <p className="text-sm text-muted-foreground mb-10">Aucun live programmé.</p> : (
        <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4 mb-10">
          {d.scheduled.map((l) => (
            <div key={l.id} className="bg-card border border-border rounded-xl overflow-hidden">
              <div className="relative aspect-video bg-muted">{l.cover && <img src={l.cover} alt="" loading="lazy" className="w-full h-full object-cover" />}</div>
              <div className="p-4">
                <div className="text-sm font-semibold">{l.shop_name}</div>
                <div className="font-display font-bold">{l.title}</div>
                <div className="text-xs text-primary mt-1">{l.scheduled_at ? new Date(l.scheduled_at).toLocaleString("fr-FR") : ""}</div>
                <p className="text-xs text-muted-foreground mt-1 line-clamp-2">{l.description}</p>
                <Button variant={l.reminded ? "secondary" : "outline"} className="w-full mt-3" onClick={() => remind(l.id)}>
                  {l.reminded ? <><BellOff className="w-4 h-4 mr-1" /> Rappel activé</> : <><Bell className="w-4 h-4 mr-1" /> ACTIVER UN RAPPEL</>}
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}
      <h2 className="font-display font-bold text-lg mb-3 flex items-center gap-2"><Trophy className="w-5 h-5 text-amber-500" /> Commerçants populaires</h2>
      {d.popular.length === 0 ? <p className="text-sm text-muted-foreground">Pas encore de statistiques.</p> : (
        <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {d.popular.map((p) => (
            <Link key={p.shop_id} to={`/shops/${p.shop_id}`} className="bg-card border border-border rounded-xl p-4 flex items-center gap-3 hover:border-primary">
              {p.shop_logo ? <img src={p.shop_logo} alt="" className="w-10 h-10 rounded-full object-cover" /> : <div className="w-10 h-10 rounded-full bg-muted" />}
              <div><div className="font-semibold text-sm">{p.shop_name}</div>
                <div className="text-xs text-muted-foreground">{p.lives} lives · {p.sold} ventes · {p.viewers} spectateurs</div></div>
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}

/* ---------------- Video (LiveKit) ---------------- */
function LiveVideo({ liveId, status, vid, quality }) {
  const wrap = useRef(null);
  const videoRef = useRef(null);
  const audioRef = useRef(null);
  const [state, setState] = useState("idle");
  const [muted, setMuted] = useState(false);
  const [vol, setVol] = useState(1);
  useEffect(() => {
    if (status !== "LIVE") return undefined;
    let room; let dead = false;
    (async () => {
      try {
        setState("connecting");
        const { data } = await api.get(`/live/${liveId}/token`, { params: { vid } });
        room = new Room({ adaptiveStream: true, dynacast: true });
        room.on(RoomEvent.TrackSubscribed, (track) => {
          if (track.kind === Track.Kind.Video && videoRef.current) track.attach(videoRef.current);
          if (track.kind === Track.Kind.Audio && audioRef.current) track.attach(audioRef.current);
          setState("playing");
        });
        room.on(RoomEvent.Disconnected, () => !dead && setState("lost"));
        await room.connect(data.url, data.token);
        if (quality && quality !== "auto") room.remoteParticipants.forEach((p) => p.trackPublications.forEach((pub) => pub.setVideoQuality && pub.setVideoQuality(quality === "480p" ? 0 : 2)));
        if (!dead && state !== "playing") setState((s) => (s === "playing" ? s : "waiting"));
      } catch (e) { if (!dead) setState(e?.response?.status === 503 ? "unconfigured" : "error"); }
    })();
    return () => { dead = true; if (room) room.disconnect(); };
    // eslint-disable-next-line
  }, [liveId, status, vid]);
  useEffect(() => { if (audioRef.current) { audioRef.current.volume = vol; audioRef.current.muted = muted; } }, [vol, muted]);
  const full = () => { const el = wrap.current; if (el?.requestFullscreen) el.requestFullscreen(); else if (videoRef.current?.webkitEnterFullscreen) videoRef.current.webkitEnterFullscreen(); };
  const msg = { connecting: "Connexion à la diffusion…", waiting: "En attente du flux vidéo du commerçant…", lost: "Connexion perdue", error: "Impossible de charger la vidéo", unconfigured: "Service vidéo non configuré" }[state];
  return (
    <div ref={wrap} className="relative bg-black aspect-video rounded-xl overflow-hidden group" data-testid="live-video">
      <video ref={videoRef} autoPlay playsInline muted className="w-full h-full object-contain" />
      <audio ref={audioRef} autoPlay />
      {status !== "LIVE" && <div className="absolute inset-0 grid place-items-center text-white text-sm">Ce live n'est pas en direct</div>}
      {status === "LIVE" && state !== "playing" && msg && <div className="absolute inset-0 grid place-items-center text-white text-sm bg-black/50">{msg}</div>}
      <div className="absolute bottom-2 right-2 flex items-center gap-2 bg-black/60 rounded-lg px-2 py-1 text-white">
        <button onClick={() => setMuted(!muted)} aria-label="Son">{muted || vol === 0 ? <VolumeX className="w-4 h-4" /> : <Volume2 className="w-4 h-4" />}</button>
        <input type="range" min="0" max="1" step="0.05" value={vol} onChange={(e) => { setVol(+e.target.value); setMuted(false); }} className="w-20 hidden sm:block" />
        <button onClick={full} aria-label="Plein écran"><Maximize className="w-4 h-4" /></button>
      </div>
    </div>
  );
}

/* ---------------- Bandeau ---------------- */
export function Bandeau({ items, onOpen, onList }) {
  const ref = useRef(null);
  const paused = useRef(false);
  const dir = useRef(1);
  useEffect(() => {
    const i = setInterval(() => {
      const el = ref.current;
      if (!el || paused.current || el.scrollWidth <= el.clientWidth) return;
      el.scrollLeft += dir.current;
      if (el.scrollLeft + el.clientWidth >= el.scrollWidth - 1) dir.current = -1;
      if (el.scrollLeft <= 0) dir.current = 1;
    }, 30);
    return () => clearInterval(i);
  }, []);
  return (
    <div className="mt-3" data-testid="live-bandeau">
      <div className="flex items-center justify-between mb-1">
        <span className="text-sm font-display font-bold">Articles du jour</span>
        <button className="text-xs text-primary flex items-center gap-1" onClick={onList}><List className="w-3 h-3" /> Liste complète</button>
      </div>
      <div ref={ref} className="flex gap-2 overflow-x-auto pb-2 snap-x touch-pan-x"
        onMouseEnter={() => { paused.current = true; }} onMouseLeave={() => { paused.current = false; }}
        onTouchStart={() => { paused.current = true; }} onTouchEnd={() => setTimeout(() => { paused.current = false; }, 3000)}>
        {items.length === 0 && <span className="text-xs text-muted-foreground">Aucun article pour le moment</span>}
        {items.map((it) => (
          <button key={it.id} onClick={() => onOpen(it)} className={`snap-start shrink-0 w-36 text-left bg-card border rounded-lg overflow-hidden ${it.state === "AUCTION_RUNNING" ? "border-red-500" : "border-border"}`}>
            <div className="aspect-square bg-muted relative">{it.image && <img src={it.image} alt="" loading="lazy" className="w-full h-full object-cover" />}
              <span className="absolute top-1 left-1"><ItemBadge it={it} /></span></div>
            <div className="p-2">
              <div className="text-xs font-semibold truncate">{it.name}</div>
              <div className="text-sm font-bold text-primary">{fmt(it.current_price ?? it.price ?? it.start_price, it.currency)}</div>
              {it.sale_type === "AUCTION" && it.start_price != null && <div className="text-[10px] text-muted-foreground">Départ {fmt(it.start_price)}</div>}
              <div className="text-[10px] text-muted-foreground">{it.state === "SOLD" ? "Épuisé" : `${it.qty} dispo`}</div>
            </div>
          </button>
        ))}
      </div>
    </div>
  );
}

/* ---------------- Pay dialog ---------------- */
function PayDialog({ order, onClose }) {
  const [address, setAddress] = useState("");
  const [busy, setBusy] = useState(false);
  if (!order) return null;
  const pay = async () => {
    setBusy(true);
    try { await api.post(`/live/orders/${order.order_id}/pay`, { address, payment_method: "MONITY_WORLD" }); toast.success("Paiement confirmé"); onClose(true); }
    catch (e) { toast.error(apiErr(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open onOpenChange={() => onClose(false)}>
      <DialogContent>
        <DialogHeader><DialogTitle>Payer ma commande</DialogTitle></DialogHeader>
        {order.total != null && <p className="text-sm">Total : <b>{fmt(order.total, order.currency)}</b>. Délai : {order.pay_deadline ? new Date(order.pay_deadline).toLocaleString("fr-FR") : ""}</p>}
        <Textarea placeholder="Adresse de livraison" value={address} onChange={(e) => setAddress(e.target.value)} />
        <DialogFooter>
          <Link to="/account/orders"><Button variant="outline">Payer plus tard</Button></Link>
          <Button disabled={busy || address.trim().length < 3} onClick={pay}>Payer maintenant</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/* ---------------- Room ---------------- */
export function LiveRoom() {
  const { id } = useParams();
  const { user } = useAuth();
  const navigate = useNavigate();
  const [d, setD] = useState(null);
  const [state, setState] = useState(null);
  const [chat, setChat] = useState([]);
  const [text, setText] = useState("");
  const [item, setItem] = useState(null);
  const [listOpen, setListOpen] = useState(false);
  const [bidOpen, setBidOpen] = useState(false);
  const [amount, setAmount] = useState("");
  const [payOrder, setPayOrder] = useState(null);
  const [report, setReport] = useState(null);
  const seq = useRef(0);
  const offset = useRef(0);
  const chatEnd = useRef(null);
  const vid = useRef(localStorage.getItem("am_vid") || (() => { const v = Math.random().toString(36).slice(2) + Date.now().toString(36); localStorage.setItem("am_vid", v); return v; })());
  useTick(250);

  const apply = (s) => { setState(s); offset.current = Date.parse(s.server_time) - Date.now(); };
  useEffect(() => {
    let dead = false; let timer;
    (async () => {
      try {
        const { data } = await api.get(`/live/${id}`);
        if (dead) return;
        setD(data); apply(data.state); setChat(data.chat); seq.current = data.seq;
      } catch (e) { toast.error(apiErr(e)); navigate("/live"); return; }
      const loop = async () => {
        try {
          const { data } = await api.get(`/live/${id}/poll`, { params: { since: seq.current, vid: vid.current } });
          if (dead) return;
          seq.current = data.seq; apply(data.state);
          if (data.chat.length) setChat((c) => {
            const map = new Map(c.map((m) => [m.id, m]));
            data.chat.forEach((m) => map.set(m.id, m));
            return [...map.values()].filter((m) => !m.deleted).sort((a, b) => a.seq - b.seq).slice(-150);
          });
        } catch (e) { /* transient */ }
        if (!dead) timer = setTimeout(loop, 1000);
      };
      loop();
    })();
    return () => { dead = true; clearTimeout(timer); };
    // eslint-disable-next-line
  }, [id]);
  useEffect(() => { chatEnd.current?.scrollIntoView({ block: "end" }); }, [chat.length]);

  const needLogin = () => { if (!user) { toast.error("Connectez-vous pour participer"); navigate("/login"); return true; } return false; };
  const send = async (t) => {
    if (needLogin() || !t.trim()) return;
    try { await api.post(`/live/${id}/chat`, { text: t }); setText(""); } catch (e) { toast.error(apiErr(e)); }
  };
  const a = state?.auction;
  const remaining = a ? Math.max(0, Math.ceil((Date.parse(a.ends_at) - (Date.now() + offset.current)) / 1000)) : 0;
  const bid = async () => {
    if (needLogin()) return;
    try { await api.post(`/live/${id}/auctions/${a.id}/bid`, { amount: parseFloat(amount) }); toast.success("Enchère enregistrée"); setBidOpen(false); }
    catch (e) { toast.error(apiErr(e)); }
  };
  const quickBid = async () => {
    if (needLogin()) return;
    try { await api.post(`/live/${id}/auctions/${a.id}/bid`, {}); toast.success("Enchère enregistrée"); }
    catch (e) { toast.error(apiErr(e)); }
  };
  const withdraw = async () => {
    if (!window.confirm("Vous retirer de cette enchère ? Vous ne pourrez plus enchérir sur cet article.")) return;
    try { await api.post(`/live/${id}/auctions/${a.id}/withdraw`); toast.success("Vous vous êtes retiré de l'enchère"); }
    catch (e) { toast.error(apiErr(e)); }
  };
  const buyNow = async () => {
    if (needLogin()) return;
    try { const { data } = await api.post(`/live/${id}/auctions/${a.id}/buy-now`); toast.success("Article acheté !"); setBidOpen(false); setPayOrderFrom(data); }
    catch (e) { toast.error(apiErr(e)); }
  };
  const setPayOrderFrom = (res) => { if (res.order_id) setPayOrder({ order_id: res.order_id, ref: "" }); };
  const buyDirect = async (it) => {
    if (needLogin()) return;
    try {
      const { data } = await api.post(`/live/${id}/items/${it.id}/buy`);
      toast.success("Commande créée");
      setItem(null);
      setPayOrder({ order_id: data.order_id, ref: data.ref, total: data.total, currency: data.currency, pay_deadline: data.pay_deadline });
    } catch (e) { toast.error(apiErr(e)); }
  };
  const del = (m) => api.delete(`/live/${id}/chat/${m.id}`).catch((e) => toast.error(apiErr(e)));
  const block = (m) => api.post(`/live/${id}/block`, { user_id: m.user_id }).then(() => toast.success("Utilisateur bloqué")).catch((e) => toast.error(apiErr(e)));
  const submitReport = async () => {
    try { await api.post(`/live/${id}/report`, { reason: report }); toast.success("Signalement envoyé"); setReport(null); } catch (e) { toast.error(apiErr(e)); }
  };
  if (!d || !state) return <Loading />;
  const canMod = d.is_owner || d.is_moderator;
  const lastWin = state.last_result;
  return (
    <div className="max-w-7xl mx-auto px-2 sm:px-4 py-4" data-testid="live-room">
      <div className="flex items-center gap-2 mb-2 flex-wrap">
        <LiveBadge status={state.status} />
        <h1 className="font-display font-bold text-lg">{d.live.title}</h1>
        <span className="text-sm text-muted-foreground">· {d.shop?.name} · {d.live.merchant_name}</span>
        <span className="ml-auto text-sm flex items-center gap-1"><Users className="w-4 h-4" /> {state.viewers}</span>
        {user && <Button size="sm" variant="ghost" onClick={() => setReport("")}><Flag className="w-4 h-4" /></Button>}
      </div>
      <div className="grid lg:grid-cols-[1fr_360px] gap-4">
        <div>
          <LiveVideo liveId={id} status={state.status} vid={vid.current} quality={d.quality} />
          {state.status === "ENDED" && <p className="mt-2 text-sm text-muted-foreground">Le live est terminé. <Link to="/live" className="text-primary underline">Voir les autres lives</Link></p>}
          {state.status === "LIVE" && user && <div className="mt-2"><WhatsAppOptin liveId={id} /></div>}
          <Bandeau items={state.items} onOpen={setItem} onList={() => setListOpen(true)} />
        </div>
        <div className="flex flex-col gap-3">
          <div className={`rounded-xl border p-3 ${a ? "border-red-500 bg-red-50/40" : "border-border bg-card"}`} data-testid="auction-panel">
            {a ? (
              <>
                <div className="flex gap-3">
                  {a.image && <img src={a.image} alt="" className="w-20 h-20 rounded-lg object-cover" />}
                  <div className="min-w-0"><span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-red-600 text-white">ENCHÈRE EN COURS</span>
                    <div className="font-semibold truncate">{a.name}</div>
                    <p className="text-xs text-muted-foreground line-clamp-2">{a.description}</p></div>
                </div>
                <div className="grid grid-cols-2 gap-2 text-sm mt-3">
                  <div>Départ<div className="font-semibold">{fmt(a.start_price, a.currency)}</div></div>
                  <div>Prix actuel<div className="font-bold text-lg text-primary">{fmt(a.current_price, a.currency)}</div></div>
                  <div>Dernier enchérisseur<div className="font-semibold">{a.last_bidder || "—"}{a.you_lead ? " (vous)" : ""}</div></div>
                  <div>Prochaine mise min.<div className="font-semibold">{fmt(a.min_next, a.currency)}</div></div>
                  <div>Temps restant<div className={`font-bold ${remaining <= 10 ? "text-red-600" : ""}`}>{Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, "0")}</div></div>
                  <div>Participants<div className="font-semibold">{a.bidders} · {a.bid_count} enchères</div></div>
                </div>
                {a.has_reserve && <p className="text-[11px] mt-1">{a.reserve_met ? "✅ Prix de réserve atteint" : "Prix de réserve non atteint"}</p>}
                <div className="flex gap-3 mt-3">
                  <button type="button" disabled={remaining <= 0 || d.is_owner || a.you_lead || a.you_withdrawn} onClick={quickBid} data-testid="bid-plus"
                    className="flex-1 h-20 rounded-2xl bg-green-600 hover:bg-green-700 active:scale-95 text-white flex flex-col items-center justify-center disabled:opacity-40 shadow-lg">
                    <Plus className="w-10 h-10" strokeWidth={4} /><span className="text-xs font-semibold">{a.you_lead ? "Vous êtes en tête" : a.you_withdrawn ? "Retiré" : `Enchérir ${fmt(a.min_next, a.currency)}`}</span>
                  </button>
                  <button type="button" disabled={!a.you_in} onClick={withdraw} data-testid="bid-withdraw"
                    className="w-24 h-20 rounded-2xl bg-red-600 hover:bg-red-700 active:scale-95 text-white flex flex-col items-center justify-center disabled:opacity-30 shadow-lg">
                    <X className="w-8 h-8" strokeWidth={4} /><span className="text-xs font-semibold">Me retirer</span>
                  </button>
                </div>
                <button type="button" className="text-[11px] underline mt-1" disabled={remaining <= 0 || d.is_owner}
                  onClick={() => { if (needLogin()) return; setAmount(String(a.min_next)); setBidOpen(true); }} data-testid="bid-button">Proposer un autre montant</button>
                {a.buy_now_price && a.current_price < a.buy_now_price && !d.is_owner && (
                  <Button variant="outline" className="w-full mt-2" onClick={buyNow}>Achat immédiat · {fmt(a.buy_now_price, a.currency)}</Button>)}
              </>
            ) : lastWin ? (
              <div className="text-sm"><span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-gray-800 text-white">ENCHÈRE TERMINÉE</span>
                <div className="font-semibold mt-1">{lastWin.name}</div>
                {lastWin.result === "SOLD" ? <div>Adjugé à <b>{lastWin.winner}</b> pour {fmt(lastWin.current_price, lastWin.currency)}</div> : <div>Non vendu</div>}
                {lastWin.you_won && lastWin.order_id && <Button className="w-full mt-2" onClick={() => setPayOrder({ order_id: lastWin.order_id, ref: "" })}>🎉 Vous avez gagné — payer</Button>}
              </div>
            ) : <p className="text-sm text-muted-foreground flex items-center gap-2"><Gavel className="w-4 h-4" /> Aucune enchère en cours</p>}
          </div>
          <div className="rounded-xl border border-border bg-card flex flex-col h-[340px] lg:h-[420px]" data-testid="live-chat">
            <div className="px-3 py-2 border-b border-border text-sm font-semibold">Discussion en direct</div>
            <div className="flex-1 overflow-y-auto px-3 py-2 space-y-1.5 text-sm">
              {chat.map((m) => (
                <div key={m.id} className="group flex items-start gap-1">
                  <div className="flex-1 break-words"><b className={m.role ? "text-primary" : ""}>{m.alias}{m.role === "HOST" ? " 🏪" : m.role === "MOD" ? " 🛡️" : ""}</b> {m.text}</div>
                  {canMod && m.role !== "HOST" && (
                    <span className="opacity-0 group-hover:opacity-100 flex gap-1">
                      <button onClick={() => del(m)} title="Supprimer"><Trash2 className="w-3 h-3" /></button>
                      <button onClick={() => block(m)} title="Bloquer"><Ban className="w-3 h-3" /></button>
                    </span>)}
                </div>
              ))}
              <div ref={chatEnd} />
            </div>
            <div className="px-2 pt-1 flex gap-1">{EMOJIS.map((e) => <button key={e} className="text-lg" onClick={() => send(e)}>{e}</button>)}</div>
            <form className="p-2 flex gap-2" onSubmit={(e) => { e.preventDefault(); send(text); }}>
              <Input value={text} maxLength={300} onChange={(e) => setText(e.target.value)} placeholder={d.blocked ? "Vous êtes bloqué" : "Écrire un message…"} disabled={d.blocked || state.status !== "LIVE"} />
              <Button type="submit" size="icon" disabled={d.blocked}><Send className="w-4 h-4" /></Button>
            </form>
          </div>
        </div>
      </div>

      <Dialog open={bidOpen} onOpenChange={setBidOpen}>
        <DialogContent>
          <DialogHeader><DialogTitle>Enchérir sur {a?.name}</DialogTitle></DialogHeader>
          {a && <>
            <p className="text-sm">Mise minimum : <b>{fmt(a.min_next, a.currency)}</b> · Temps restant : {remaining}s</p>
            <Input type="number" value={amount} min={a.min_next} step="0.01" onChange={(e) => setAmount(e.target.value)} data-testid="bid-amount" />
            <p className="text-[11px] text-muted-foreground">{d.rules}</p>
            <DialogFooter><Button className="bg-red-600 hover:bg-red-700" onClick={bid} data-testid="bid-confirm">Confirmer mon enchère</Button></DialogFooter>
          </>}
        </DialogContent>
      </Dialog>

      <Dialog open={!!item} onOpenChange={() => setItem(null)}>
        <DialogContent className="max-h-[90vh] overflow-y-auto">
          {item && <>
            <DialogHeader><DialogTitle>{item.name}</DialogTitle></DialogHeader>
            <div className="flex gap-2 overflow-x-auto">{(item.images?.length ? item.images : [item.image]).filter(Boolean).map((s) => <img key={s} src={s} alt="" className="h-40 rounded-lg" />)}</div>
            <ItemBadge it={item} />
            <p className="text-sm whitespace-pre-line">{item.description}</p>
            <div className="text-lg font-bold text-primary">{fmt(item.current_price ?? item.price ?? item.start_price, item.currency)}</div>
            {item.sale_type === "DIRECT" && item.state === "AVAILABLE" && !d.is_owner && <Button onClick={() => buyDirect(item)}><ShoppingBag className="w-4 h-4 mr-2" /> Acheter maintenant</Button>}
            {item.state === "AUCTION_RUNNING" && <Button className="bg-red-600 hover:bg-red-700" onClick={() => { setItem(null); if (!needLogin()) { setAmount(String(a.min_next)); setBidOpen(true); } }}>Participer à l'enchère</Button>}
            {state.auto?.item_status?.[item.id]?.late_ok && !d.is_owner && <LateBid liveId={d.live?.id || id} item={item} needLogin={needLogin} />}
            {item.sale_type === "AUCTION" && item.state === "AVAILABLE" && <p className="text-xs text-muted-foreground">Cet article sera mis aux enchères pendant le live.</p>}
          </>}
        </DialogContent>
      </Dialog>

      <Dialog open={listOpen} onOpenChange={setListOpen}>
        <DialogContent className="max-h-[90vh] overflow-y-auto">
          <DialogHeader><DialogTitle>Articles du jour</DialogTitle></DialogHeader>
          {state.items.map((it) => (
            <button key={it.id} className="flex items-center gap-3 text-left border rounded-lg p-2" onClick={() => { setListOpen(false); setItem(it); }}>
              <div className="w-14 h-14 bg-muted rounded overflow-hidden">{it.image && <img src={it.image} alt="" className="w-full h-full object-cover" />}</div>
              <div className="flex-1 min-w-0"><div className="text-sm font-semibold truncate">{it.name}</div><ItemBadge it={it} /></div>
              <div className="font-bold text-primary text-sm">{fmt(it.current_price ?? it.price ?? it.start_price, it.currency)}</div>
            </button>))}
        </DialogContent>
      </Dialog>

      <Dialog open={report !== null} onOpenChange={() => setReport(null)}>
        <DialogContent>
          <DialogHeader><DialogTitle>Signaler ce live</DialogTitle></DialogHeader>
          <Textarea value={report || ""} onChange={(e) => setReport(e.target.value)} placeholder="Motif (contenu inapproprié, fraude…)" />
          <DialogFooter><Button disabled={(report || "").length < 3} onClick={submitReport}>Envoyer</Button></DialogFooter>
        </DialogContent>
      </Dialog>
      <PayDialog order={payOrder} onClose={() => setPayOrder(null)} />
    </div>
  );
}

/* ---------------- Client bid history ---------------- */
export function ClientLiveBids() {
  const [rows, setRows] = useState(null);
  const [pay, setPay] = useState(null);
  useEffect(() => { api.get("/live/my/bids").then((r) => setRows(r.data)).catch(() => setRows([])); }, []);
  if (!rows) return <Loading />;
  return (
    <div>
      <PageHeader title="Mes enchères" subtitle="Historique de vos enchères Live Shopping" />
      {rows.length === 0 ? <EmptyState title="Aucune enchère" description="Participez à un live pour enchérir." /> : (
        <div className="space-y-2">
          {rows.map((b) => (
            <div key={b.id} className="bg-card border border-border rounded-lg p-3 flex items-center gap-3 text-sm">
              <div className="flex-1"><div className="font-semibold">{b.name}</div><div className="text-xs text-muted-foreground">{new Date(b.at).toLocaleString("fr-FR")}</div></div>
              <div>Mon offre : <b>{fmt(b.amount, b.currency)}</b></div>
              <div>{b.status === "RUNNING" ? <span className="text-red-600 font-bold">En cours</span> : b.won ? <span className="text-green-700 font-bold">Gagnée</span> : <span className="text-muted-foreground">Perdue / terminée</span>}</div>
              {b.won && b.order_id && <Button size="sm" onClick={() => setPay({ order_id: b.order_id })}>Payer</Button>}
            </div>))}
        </div>
      )}
      <PayDialog order={pay} onClose={() => setPay(null)} />
    </div>
  );
}
