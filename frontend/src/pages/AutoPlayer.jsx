import React, { useEffect, useRef, useState, useCallback } from "react";
import { Link, useParams } from "react-router-dom";
import { toast } from "sonner";
import { Room, RoomEvent, Track, LocalVideoTrack, LocalAudioTrack } from "livekit-client";
import { Pause, Play, SkipForward, RotateCcw, Square, Gavel, XCircle, Radio, Server, Monitor } from "lucide-react";
import api, { apiErr } from "@/lib/api";
import { PageHeader, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";

const W = 1280, H = 720;
const PH = { INTRO: "Introduction", PLAYING: "Présentation", TRANSITION: "Transition", WAIT: "Attente / enchères", ENDED: "Terminée" };

function drawCard(ctx, lines) {
  const g = ctx.createLinearGradient(0, 0, W, H);
  g.addColorStop(0, "#0f172a"); g.addColorStop(1, "#1e293b");
  ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = "#fff"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
  const n = lines.length, gap = 80, y0 = H / 2 - ((n - 1) * gap) / 2;
  lines.forEach((l, i) => { ctx.font = `bold ${i === 0 ? 56 : 44}px sans-serif`; ctx.fillText(String(l).slice(0, 42), W / 2, y0 + i * gap); });
}

/* Lecteur navigateur : publie la vidéo programmée dans la salle LiveKit tant que cet onglet est ouvert.
   Quand il se ferme, le serveur prend automatiquement le relais. */
export default function AutoPlayer() {
  const { id } = useParams();
  const [mon, setMon] = useState(null);
  const [status, setStatus] = useState("idle");
  const canvasRef = useRef(null);
  const vidRef = useRef(null);
  const st = useRef({ seg: null, room: null, publishing: false, ctx: null, dest: null, loaded: "" });

  const loadMon = useCallback(() => api.get(`/live-auto/m/auto-lives/${id}/monitor`).then((r) => setMon(r.data)).catch(() => {}), [id]);
  useEffect(() => { loadMon(); const t = setInterval(loadMon, 3000); return () => clearInterval(t); }, [loadMon]);

  const cmd = (c) => api.post(`/live-auto/m/auto-lives/${id}/command`, { cmd: c }).then(() => { toast.success("Commande envoyée"); setTimeout(loadMon, 600); }).catch((e) => toast.error(apiErr(e)));

  const applySeg = (seg) => {
    const s = st.current, v = vidRef.current;
    s.seg = seg;
    if (seg.kind === "VIDEO" && seg.url) {
      if (s.loaded !== seg.key) {
        s.loaded = seg.key; v.src = seg.url; v.currentTime = seg.offset || 0;
        v.play().catch(() => {});
      } else if (Math.abs(v.currentTime - (seg.offset || 0)) > 2.5 && v.duration && Math.abs(v.currentTime - (seg.offset || 0)) < v.duration - 2.5) {
        v.currentTime = seg.offset || 0;
      }
    } else if (s.loaded) { s.loaded = ""; v.pause(); v.removeAttribute("src"); v.load(); }
  };

  const sync = useCallback(async () => {
    const s = st.current;
    try {
      const { data } = await api.post(`/live-auto/m/auto-lives/${id}/player/sync`, { publishing: s.publishing, position: vidRef.current?.currentTime || null });
      applySeg(data.segment);
      if (data.state && ["COMPLETED", "CANCELLED", "FAILED"].includes(data.state) && s.room) { s.room.disconnect(); s.room = null; s.publishing = false; setStatus("ended"); }
    } catch { /* réessai au prochain battement */ }
  }, [id]);

  const draw = () => {
    const c = canvasRef.current; if (!c) return;
    const ctx = c.getContext("2d"), v = vidRef.current, seg = st.current.seg;
    if (seg?.kind === "VIDEO" && v && v.readyState >= 2) {
      ctx.fillStyle = "#000"; ctx.fillRect(0, 0, W, H);
      const r = Math.min(W / v.videoWidth, H / v.videoHeight), w = v.videoWidth * r, h = v.videoHeight * r;
      ctx.drawImage(v, (W - w) / 2, (H - h) / 2, w, h);
    } else drawCard(ctx, seg?.lines || ["Africashop", "Chargement…"]);
  };

  const startPlayer = async () => {
    const s = st.current;
    try {
      setStatus("connecting");
      const AC = window.AudioContext || window.webkitAudioContext;
      s.ctx = new AC(); await s.ctx.resume();
      s.dest = s.ctx.createMediaStreamDestination();
      const src = s.ctx.createMediaElementSource(vidRef.current); src.connect(s.dest);
      const osc = s.ctx.createOscillator(), g = s.ctx.createGain(); g.gain.value = 0.0001; osc.connect(g); g.connect(s.dest); osc.start();
      await sync();
      const { data } = await api.post(`/live/m/lives/${s.live_id || mon.auto.live_id}/publisher-token`);
      const room = new Room();
      room.on(RoomEvent.Disconnected, () => { s.publishing = false; setStatus("lost"); });
      await room.connect(data.url, data.token);
      const vt = canvasRef.current.captureStream(30).getVideoTracks()[0];
      await room.localParticipant.publishTrack(new LocalVideoTrack(vt), { source: Track.Source.Camera, videoEncoding: { maxBitrate: 2_500_000, maxFramerate: 30 } });
      await room.localParticipant.publishTrack(new LocalAudioTrack(s.dest.stream.getAudioTracks()[0]), { source: Track.Source.Microphone });
      s.room = room; s.publishing = true; setStatus("live");
      // minuteur dans un Worker : non ralenti quand l'onglet est en arrière-plan
      const blob = new Blob(["let n=0;setInterval(()=>{n++;postMessage(n)},66)"], { type: "text/javascript" });
      s.worker = new Worker(URL.createObjectURL(blob));
      s.worker.onmessage = (e) => { draw(); if (e.data % 30 === 0) sync(); };
      toast.success("Lecteur actif : gardez cet onglet ouvert");
    } catch (e) { setStatus("error"); toast.error(apiErr(e) || String(e)); }
  };
  useEffect(() => () => { const s = st.current; s.worker?.terminate(); s.room?.disconnect(); s.ctx?.close(); }, []);
  useEffect(() => { if (mon && status === "idle") draw(); /* eslint-disable-next-line */ }, [mon]);

  if (!mon) return <Loading />;
  const a = mon.auto, active = ["STARTING", "LIVE", "PAUSED", "ENDING"].includes(a.state), L = mon.live, C = mon.counts;
  const fmtT = (s) => (s == null ? "—" : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`);
  return (
    <div>
      <PageHeader title={a.title} description={`${a.state} · ${PH[a.play?.phase] || ""}`} />
      <Link to="/merchant/auto-lives" className="text-xs underline">← Mes lives automatiques</Link>
      <a href={`/merchant/auto-lives/${id}/second`} target="_blank" rel="noreferrer" className="text-xs underline ml-3">Ouvrir le second écran ↗</a>
      <div className="grid lg:grid-cols-3 gap-4 mt-3">
        <div className="lg:col-span-2">
          <canvas ref={canvasRef} width={W} height={H} className="w-full bg-black rounded-lg aspect-video" />
          <video ref={vidRef} crossOrigin="anonymous" playsInline loop className="hidden" />
          <div className="flex flex-wrap items-center gap-2 mt-2 text-sm">
            {active && status !== "live" && <Button onClick={startPlayer} disabled={status === "connecting"}><Monitor className="w-4 h-4 mr-1" />Activer le lecteur dans ce navigateur</Button>}
            <span className={`px-2 py-0.5 rounded text-xs text-white ${mon.publisher === "BROWSER" ? "bg-green-600" : "bg-amber-600"}`}>
              {mon.publisher === "BROWSER" ? <><Monitor className="inline w-3 h-3 mr-1" />Diffusé par votre navigateur</> : <><Server className="inline w-3 h-3 mr-1" />Diffusé par le serveur{a.state === "SCHEDULED" ? " (au démarrage)" : ""}</>}
            </span>
            {status === "lost" && <span className="text-xs text-red-600">Connexion perdue : le serveur assure la diffusion. Réactivez le lecteur.</span>}
          </div>
          <p className="text-xs text-muted-foreground mt-1">Tant que cet onglet est ouvert et actif, la vidéo est diffusée depuis votre navigateur (sans coût serveur). Si vous le fermez, le serveur prend le relais automatiquement.</p>
        </div>
        <div className="space-y-3">
          <div className="bg-card border rounded-lg p-3 text-sm grid grid-cols-2 gap-2">
            <div>Spectateurs<div className="font-bold">{L.viewers}</div></div><div>Enchères<div className="font-bold">{L.bid_count}</div></div>
            <div>Présentés<div className="font-bold">{C.presented}</div></div><div>Vendus<div className="font-bold">{C.sold}</div></div>
            <div>Non vendus<div className="font-bold">{C.unsold}</div></div><div>CA<div className="font-bold">{L.revenue}</div></div>
            <div>Écoulé<div className="font-bold">{fmtT(mon.elapsed)}</div></div><div>Restant<div className="font-bold">{fmtT(mon.remaining)}</div></div>
          </div>
          {active && <div className="flex flex-wrap gap-2">
            {a.state === "PAUSED" ? <Button size="sm" onClick={() => cmd("resume")}><Play className="w-4 h-4 mr-1" />Reprendre</Button> : <Button size="sm" variant="outline" onClick={() => cmd("pause")}><Pause className="w-4 h-4 mr-1" />Pause</Button>}
            <Button size="sm" variant="outline" onClick={() => cmd("skip")}><SkipForward className="w-4 h-4 mr-1" />Suivant</Button>
            <Button size="sm" variant="outline" onClick={() => cmd("restart")}><RotateCcw className="w-4 h-4 mr-1" />Recommencer la vidéo</Button>
            <Button size="sm" variant="outline" onClick={() => cmd("stop_auction")}><Gavel className="w-4 h-4 mr-1" />Arrêter l'enchère</Button>
            <Button size="sm" variant="outline" onClick={() => window.confirm("Annuler les produits restants ?") && cmd("cancel_remaining")}><XCircle className="w-4 h-4 mr-1" />Annuler le reste</Button>
            <Button size="sm" variant="destructive" onClick={() => window.confirm("Arrêter le live ?") && cmd("stop_live")}><Square className="w-4 h-4 mr-1" />Arrêter le live</Button>
          </div>}
          {mon.open_auctions.length > 0 && <div className="bg-card border rounded-lg p-3 text-sm"><div className="font-semibold mb-1"><Radio className="inline w-4 h-4 mr-1" />Enchères ouvertes</div>
            {mon.open_auctions.map((x) => <div key={x.id} className="flex justify-between"><span>{x.name}</span><span>{x.current_price} {x.currency} · {x.bid_count} ench.</span></div>)}</div>}
        </div>
      </div>
      <div className="grid md:grid-cols-2 gap-4 mt-4">
        <div className="bg-card border rounded-lg p-3"><div className="font-semibold text-sm mb-2">Playlist</div>
          {a.items.map((i, n) => <div key={i.id} className="flex justify-between text-sm py-0.5"><span>{n + 1}. {i.name}{i.attempt ? ` (passage ${i.attempt + 1})` : ""}{i.on_demand ? " · sur commande" : ""}</span><span className="text-xs text-muted-foreground">{i.status}</span></div>)}</div>
        <div className="bg-card border rounded-lg p-3"><div className="font-semibold text-sm mb-2">Journal</div>
          <div className="max-h-64 overflow-auto text-xs space-y-0.5">{mon.events.map((e) => <div key={e.id} className={e.level === "error" ? "text-red-600" : ""}>{new Date(e.at).toLocaleTimeString("fr-FR")} — {e.msg}</div>)}</div></div>
      </div>
    </div>
  );
}

/* Second écran : enchères déjà passées sur lesquelles des clients continuent de proposer, et enchères parallèles ouvertes.
   L'enchère en cours reste sur l'écran principal (lecteur). */
export function AutoSecondScreen() {
  const { id } = useParams();
  const [mon, setMon] = useState(null);
  const load = useCallback(() => api.get(`/live-auto/m/auto-lives/${id}/monitor`).then((r) => setMon(r.data)).catch(() => {}), [id]);
  useEffect(() => { load(); const t = setInterval(load, 2000); return () => clearInterval(t); }, [load]);
  const reopen = (item_id) => api.post(`/live-auto/m/auto-lives/${id}/command`, { cmd: "reopen", item_id }).then(() => { toast.success("Enchère rouverte en parallèle"); setTimeout(load, 1200); }).catch((e) => toast.error(apiErr(e)));
  const stop = () => api.post(`/live-auto/m/auto-lives/${id}/command`, { cmd: "stop_auction" }).then(() => setTimeout(load, 800)).catch((e) => toast.error(apiErr(e)));
  if (!mon) return <Loading />;
  const cur = mon.auto.items.find((i) => i.id === mon.auto.play?.item_id);
  const parallel = mon.open_auctions.filter((x) => !cur || x.item_id !== cur.live_item_id);
  return (
    <div>
      <PageHeader title={`Second écran — ${mon.auto.title}`} description="Offres sur les articles déjà passés et enchères parallèles" />
      <Link to={`/merchant/auto-lives/${id}`} className="text-xs underline">← Écran principal</Link>
      <h3 className="font-semibold mt-4 mb-2">Offres clients sur articles encore en stock</h3>
      <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">
        {mon.late_bids.map((b) => (
          <div key={b.item_id} className="bg-card border rounded-lg p-3 flex gap-3">
            {b.image && <img src={b.image} alt="" className="w-16 h-16 rounded object-cover" />}
            <div className="flex-1 text-sm"><div className="font-semibold">{b.name}</div>
              <div className="text-xs text-muted-foreground">{b.count} offre(s) · meilleure : {b.top} {b.currency} · stock {b.qty}</div>
              <Button size="sm" className="mt-1" onClick={() => reopen(b.item_id)}><Gavel className="w-4 h-4 mr-1" />Rouvrir l'enchère</Button></div>
          </div>))}
        {!mon.late_bids.length && <p className="text-sm text-muted-foreground">Aucune offre pour le moment.</p>}
      </div>
      <h3 className="font-semibold mt-6 mb-2">Enchères parallèles ouvertes</h3>
      <div className="space-y-2">
        {parallel.map((x) => <div key={x.id} className="bg-card border rounded-lg p-3 flex justify-between text-sm"><span>{x.name}</span><span>{x.current_price} {x.currency} · {x.bid_count} ench. · fin {new Date(x.ends_at).toLocaleTimeString("fr-FR")}</span></div>)}
        {!parallel.length && <p className="text-sm text-muted-foreground">Aucune.</p>}
      </div>
      {mon.open_auctions.length > 0 && <Button size="sm" variant="outline" className="mt-3" onClick={stop}><Square className="w-4 h-4 mr-1" />Arrêter les enchères ouvertes</Button>}
    </div>
  );
}

export function AutoLivesAdmin() {
  const [rows, setRows] = useState(null);
  const [sel, setSel] = useState(null);
  const [lim, setLim] = useState(null);
  const load = useCallback(() => {
    api.get("/live-auto/admin/auto-lives").then((r) => setRows(r.data)).catch(() => setRows([]));
    api.get("/live-auto/admin/limits").then((r) => setLim(r.data)).catch(() => {});
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, [load]);
  const cmd = (aid, c) => window.confirm("Confirmer ?") && api.post(`/live-auto/admin/auto-lives/${aid}/command`, { cmd: c }).then(() => { toast.success("Envoyé"); setTimeout(load, 1200); }).catch((e) => toast.error(apiErr(e)));
  const detail = (aid) => api.get(`/live-auto/admin/auto-lives/${aid}`).then((r) => setSel(r.data)).catch((e) => toast.error(apiErr(e)));
  const saveLim = () => api.put("/live-auto/admin/limits", lim).then((r) => { setLim(r.data); toast.success("Limites enregistrées"); }).catch((e) => toast.error(apiErr(e)));
  if (!rows) return <Loading />;
  return (
    <div className="space-y-4">
      {lim && <div className="bg-card border rounded-lg p-3 flex flex-wrap gap-3 items-end text-xs">
        {[["max_total_minutes", "Durée max (min)"], ["max_concurrent", "Lives simultanés max"], ["max_server_publishers", "Diffusions serveur max"]].map(([k, l]) => (
          <label key={k}>{l}<input type="number" className="block h-9 w-32 rounded-md border bg-background px-2" value={lim[k]} onChange={(e) => setLim({ ...lim, [k]: e.target.value })} /></label>))}
        <Button size="sm" onClick={saveLim}>Enregistrer</Button></div>}
      <div className="space-y-2">
        {rows.map((a) => (
          <div key={a.id} className="bg-card border rounded-lg p-3 flex flex-wrap items-center gap-3 text-sm">
            <div className="flex-1 min-w-[200px]"><b>{a.title}</b> <span className="text-xs px-1.5 rounded bg-muted">{a.state}</span>
              <div className="text-xs text-muted-foreground">{a.shop_name} · {new Date(a.scheduled_at).toLocaleString("fr-FR")} · diffusion serveur : {Math.round(a.server_seconds / 60)} min</div></div>
            <Button size="sm" variant="outline" onClick={() => detail(a.id)}>Détails</Button>
            {a.state === "LIVE" && <Button size="sm" variant="outline" onClick={() => cmd(a.id, "pause")}>Suspendre</Button>}
            {a.state === "PAUSED" && <Button size="sm" variant="outline" onClick={() => cmd(a.id, "resume")}>Reprendre</Button>}
            {["SCHEDULED", "STARTING", "LIVE", "PAUSED", "ENDING"].includes(a.state) && <Button size="sm" variant="destructive" onClick={() => cmd(a.id, "stop_live")}>Arrêter</Button>}
          </div>))}
        {!rows.length && <p className="text-sm text-muted-foreground">Aucun live automatique.</p>}
      </div>
      {sel && <div className="bg-card border rounded-lg p-3 text-xs space-y-2">
        <div className="font-semibold text-sm">{sel.auto.title} — {sel.auto.state} · ventes {sel.live.revenue} · {sel.counts.sold} vendu(s) · {sel.counts.unsold} non vendu(s)</div>
        <div>Enchères : {sel.auctions.map((x) => `${x.name} (${x.status}, ${x.current_price})`).join(" · ") || "—"}</div>
        <div className="max-h-56 overflow-auto">{sel.events.map((e) => <div key={e.id} className={e.level === "error" ? "text-red-600" : ""}>{new Date(e.at).toLocaleString("fr-FR")} — {e.msg}</div>)}</div></div>}
    </div>
  );
}
