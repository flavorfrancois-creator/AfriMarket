import React, { useEffect, useRef, useState, useCallback } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { Room, RoomEvent, Track } from "livekit-client";
import { QRCodeSVG } from "qrcode.react";
import api, { apiErr } from "@/lib/api";
import { PageHeader, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fmt } from "@/pages/Live";

const ST = {
  ACTIVE: ["Diffusion active", "bg-green-600"], PENDING: ["En attente", "bg-amber-500"], ERROR: ["Erreur de connexion", "bg-red-600"],
  ENDED: ["Diffusion terminée", "bg-gray-500"], DISABLED: ["Désactivée", "bg-gray-400"],
};
const Sel = (p) => <select {...p} className="w-full h-9 rounded-md border bg-background px-2 text-sm" />;

/* ---------- Page rendue par LiveKit Egress (source des flux sociaux) ---------- */
export function LiveOverlay() {
  const { id } = useParams();
  const [q] = useSearchParams();
  const vertical = q.get("layout") === "vertical";
  const video = useRef(null);
  const [st, setSt] = useState(null);
  const [meta, setMeta] = useState({});
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    document.body.style.margin = "0";
    const room = new Room();
    room.on(RoomEvent.TrackSubscribed, (track) => {
      if (track.kind === Track.Kind.Video && video.current) { track.attach(video.current); console.log("START_RECORDING"); }
      if (track.kind === Track.Kind.Audio) { const el = track.attach(); document.body.appendChild(el); }
    });
    room.on(RoomEvent.Disconnected, () => console.log("END_RECORDING"));
    room.connect(q.get("url"), q.get("token")).catch(() => {});
    return () => room.disconnect();
    // eslint-disable-next-line
  }, []);
  useEffect(() => {
    api.get(`/live/${id}`).then((r) => setMeta(r.data)).catch(() => {});
    const poll = () => api.get(`/live/${id}/poll`, { params: { vid: "overlay" } }).then((r) => setSt(r.data.state)).catch(() => {});
    poll(); const a = setInterval(poll, 1500); const b = setInterval(() => setNow(Date.now()), 500);
    return () => { clearInterval(a); clearInterval(b); };
  }, [id]);
  const a = st?.auction;
  const remaining = a ? Math.max(0, Math.ceil((Date.parse(a.ends_at) - now) / 1000)) : 0;
  const link = `${window.location.origin}/live/${id}`;
  const shop = meta.shop?.name || "";
  return (
    <div style={{ width: "100vw", height: "100vh", background: "#000", position: "relative", overflow: "hidden", fontFamily: "system-ui,sans-serif" }}>
      <video ref={video} autoPlay playsInline muted style={{ width: "100%", height: "100%", objectFit: "cover" }} />
      <div style={{ position: "absolute", left: 0, right: 0, bottom: 0, background: "linear-gradient(transparent,rgba(0,0,0,.85) 35%)", color: "#fff",
        padding: vertical ? "60px 18px 22px" : "50px 28px 20px", display: "flex", gap: 18, alignItems: "flex-end", flexDirection: vertical ? "column" : "row" }}>
        <div style={{ flex: 1, minWidth: 0, width: "100%" }}>
          <div style={{ fontWeight: 800, letterSpacing: 1, color: "#f59e0b", fontSize: vertical ? 18 : 20 }}>AFRICASHOP <span style={{ color: "#fff", fontWeight: 500 }}>· {shop}</span></div>
          {a ? (
            <>
              <div style={{ fontSize: vertical ? 26 : 30, fontWeight: 700, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{a.name}</div>
              <div style={{ display: "flex", gap: 24, alignItems: "baseline", flexWrap: "wrap" }}>
                <span style={{ fontSize: vertical ? 34 : 40, fontWeight: 800, color: "#4ade80" }}>{fmt(a.current_price, a.currency)}</span>
                <span style={{ fontSize: 24, fontWeight: 700, color: remaining <= 10 ? "#f87171" : "#fff" }}>⏱ {Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, "0")}</span>
              </div>
            </>
          ) : <div style={{ fontSize: 22 }}>{meta.live?.title || "Live shopping"}</div>}
          <div style={{ fontSize: 15, opacity: 0.9, marginTop: 4 }}>Enchérissez sur {link.replace(/^https?:\/\//, "")}</div>
        </div>
        <div style={{ background: "#fff", padding: 6, borderRadius: 8 }}><QRCodeSVG value={link} size={vertical ? 110 : 96} /></div>
      </div>
    </div>
  );
}

/* ---------- Mes comptes de diffusion ---------- */
const emptyF = { platform: "facebook", name: "", account: "", rtmp_url: "", stream_key: "", authorized: true };

export function MerchantDestinations() {
  const [rows, setRows] = useState(null);
  const [pf, setPf] = useState([]);
  const [f, setF] = useState(emptyF);
  const [edit, setEdit] = useState(null);
  const load = useCallback(() => {
    api.get("/live-cast/m/destinations").then((r) => setRows(r.data)).catch((e) => toast.error(apiErr(e)));
    api.get("/live-cast/platforms").then((r) => setPf(r.data.platforms)).catch(() => {});
  }, []);
  useEffect(() => { load(); }, [load]);
  const cur = pf.find((p) => p.id === f.platform);
  const save = async () => {
    try {
      if (edit) await api.put(`/live-cast/m/destinations/${edit}`, f); else await api.post("/live-cast/m/destinations", f);
      toast.success("Compte enregistré"); setF(emptyF); setEdit(null); load();
    } catch (e) { toast.error(apiErr(e)); }
  };
  const del = (d) => window.confirm(`Déconnecter ${d.name} ?`) && api.delete(`/live-cast/m/destinations/${d.id}`).then(load).catch((e) => toast.error(apiErr(e)));
  const auth = (d) => api.put(`/live-cast/m/destinations/${d.id}`, { platform: d.platform, name: d.name, account: d.account, authorized: !d.authorized }).then(load).catch((e) => toast.error(apiErr(e)));
  if (!rows) return <Loading />;
  return (
    <div data-testid="destinations">
      <PageHeader title="Mes comptes de diffusion" subtitle="Diffusez votre live Africashop sur vos réseaux sociaux. Les clés de diffusion sont chiffrées sur le serveur et jamais renvoyées au navigateur." />
      <div className="grid md:grid-cols-2 gap-3">
        {pf.filter((p) => p.allowed).map((p) => {
          const mine = rows.filter((d) => d.platform === p.id);
          return (
            <div key={p.id} className="bg-card border rounded-xl p-3">
              <div className="flex items-center justify-between"><b>{p.label}</b>
                <span className={`text-[11px] px-2 py-0.5 rounded text-white ${mine.length ? "bg-green-600" : "bg-gray-400"}`}>{mine.length ? "Connecté" : "Non connecté"}</span></div>
              {mine.map((d) => (
                <div key={d.id} className="text-sm mt-2 border-t pt-2">
                  <div>{d.name}{d.account ? ` · ${d.account}` : ""} <span className="text-xs text-muted-foreground">clé {d.key_hint}</span></div>
                  <div className="flex gap-2 mt-1 flex-wrap">
                    <label className="text-xs flex items-center gap-1"><input type="checkbox" checked={d.authorized} onChange={() => auth(d)} /> Diffusion autorisée</label>
                    <button className="text-xs text-primary" onClick={() => { setEdit(d.id); setF({ platform: d.platform, name: d.name, account: d.account, rtmp_url: d.rtmp_url, stream_key: "", authorized: d.authorized }); }}>Changer la clé</button>
                    <button className="text-xs text-red-600" onClick={() => del(d)}>Déconnecter</button>
                  </div>
                </div>))}
              {!mine.length && <Button size="sm" className="mt-2" onClick={() => { setEdit(null); setF({ ...emptyF, platform: p.id }); }}>Connecter</Button>}
            </div>);
        })}
      </div>
      <div className="bg-card border rounded-xl p-3 mt-4 max-w-2xl space-y-2">
        <div className="font-semibold text-sm">{edit ? "Modifier / faire tourner la clé" : "Ajouter une destination"}</div>
        <Sel value={f.platform} disabled={!!edit} onChange={(e) => setF({ ...f, platform: e.target.value, rtmp_url: "" })}>{pf.filter((p) => p.allowed).map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}</Sel>
        {cur && <p className="text-xs text-muted-foreground">{cur.hint}</p>}
        <div className="grid sm:grid-cols-2 gap-2">
          <Input placeholder="Nom (ex. Ma page Facebook)" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
          <Input placeholder="Compte connecté (@pseudo)" value={f.account} onChange={(e) => setF({ ...f, account: e.target.value })} />
        </div>
        <Input placeholder={`URL du serveur RTMP${cur?.url ? ` (défaut : ${cur.url})` : ""}`} value={f.rtmp_url} onChange={(e) => setF({ ...f, rtmp_url: e.target.value })} />
        <Input type="password" autoComplete="new-password" placeholder={edit ? "Nouvelle clé de diffusion" : "Clé de diffusion"} value={f.stream_key} onChange={(e) => setF({ ...f, stream_key: e.target.value })} />
        <div className="flex gap-2"><Button onClick={save} disabled={!edit && !f.stream_key}>Enregistrer</Button>{edit && <Button variant="outline" onClick={() => { setEdit(null); setF(emptyF); }}>Annuler</Button>}</div>
      </div>
    </div>
  );
}

/* ---------- Panneau du tableau de contrôle ---------- */
export function CastPanel({ liveId, isLive }) {
  const [dests, setDests] = useState([]);
  const [sel, setSel] = useState([]);
  const [layout, setLayout] = useState("horizontal");
  const [cast, setCast] = useState(null);
  const [wa, setWa] = useState(false);
  const refresh = useCallback(() => api.get(`/live-cast/m/lives/${liveId}`).then((r) => setCast(r.data.cast)).catch(() => {}), [liveId]);
  useEffect(() => {
    api.get("/live-cast/m/destinations").then((r) => { const ok = r.data.filter((d) => d.authorized); setDests(ok); setSel(ok.map((d) => d.id)); }).catch(() => {});
    api.get("/live-cast/platforms").then((r) => setWa(r.data.whatsapp)).catch(() => {});
    refresh(); const i = setInterval(refresh, 4000); return () => clearInterval(i);
  }, [refresh]);
  const act = (p, msg) => api.post(`/live-cast/m/lives/${liveId}/${p}`, p === "start" ? { destination_ids: sel, layout } : {}).then((r) => { if (msg) toast.success(msg); if (r.data?.cast !== undefined) setCast(r.data.cast); else refresh(); }).catch((e) => toast.error(apiErr(e)));
  const announce = (kind) => api.post(`/live-cast/m/lives/${liveId}/whatsapp`, { kind }).then((r) => toast.success(`WhatsApp : ${r.data.sent} envoyé(s), ${r.data.failed} échec(s)`)).catch((e) => toast.error(apiErr(e)));
  const active = cast?.status === "ACTIVE";
  return (
    <div className="bg-card border rounded-xl p-3" data-testid="cast-panel">
      <div className="font-semibold text-sm mb-2">DIFFUSER SUR MES RÉSEAUX SOCIAUX</div>
      {!active && (
        <>
          <label className="flex items-center gap-2 text-sm py-0.5"><input type="checkbox" checked disabled /> Africashop (toujours actif)</label>
          {dests.map((d) => (
            <label key={d.id} className="flex items-center gap-2 text-sm py-0.5"><input type="checkbox" checked={sel.includes(d.id)} onChange={(e) => setSel(e.target.checked ? [...sel, d.id] : sel.filter((x) => x !== d.id))} /> {d.label} · {d.name}</label>))}
          {!dests.length && <p className="text-xs text-muted-foreground">Aucun compte autorisé. Ajoutez-en dans « Mes comptes de diffusion ».</p>}
          <div className="grid grid-cols-2 gap-2 mt-2"><Sel value={layout} onChange={(e) => setLayout(e.target.value)}><option value="horizontal">Horizontal 16:9 (Facebook, YouTube)</option><option value="vertical">Vertical 9:16 (TikTok)</option></Sel>
            <Button className="bg-red-600 hover:bg-red-700" disabled={!isLive || !sel.length} onClick={() => act("start", "Multidiffusion démarrée")} data-testid="cast-start">DÉMARRER LA DIFFUSION MULTIPLATEFORME</Button></div>
          {!isLive && <p className="text-xs text-muted-foreground mt-1">Démarrez d'abord votre live.</p>}
        </>)}
      {cast && (
        <div className="mt-2 space-y-1">
          {cast.destinations.map((d) => (
            <div key={d.id} className="flex items-center gap-2 text-sm">
              <span className={`text-[10px] px-1.5 py-0.5 rounded text-white ${ST[d.status]?.[1]}`}>{ST[d.status]?.[0]}</span><span className="flex-1">{d.name}{d.error ? ` — ${d.error}` : ""}</span>
              {active && (d.status === "DISABLED" ? <button className="text-xs text-primary" onClick={() => act(`destinations/${d.id}/enable`)}>Réactiver</button>
                : <button className="text-xs text-red-600" onClick={() => act(`destinations/${d.id}/disable`)}>Désactiver</button>)}
            </div>))}
          {active && <Button size="sm" variant="destructive" onClick={() => act("stop", "Multidiffusion arrêtée")}>Arrêter la multidiffusion</Button>}
        </div>)}
      {wa && (
        <div className="mt-3 border-t pt-2"><div className="text-xs font-medium mb-1">WhatsApp Business (clients ayant accepté les alertes)</div>
          <div className="flex gap-1 flex-wrap">{[["start", "Annoncer le live"], ["reminder", "Rappel"], ["products", "Produits du jour"], ["results", "Résultats"]].map(([k, l]) => <Button key={k} size="sm" variant="outline" onClick={() => announce(k)}>{l}</Button>)}</div></div>)}
    </div>
  );
}

/* ---------- Consentement WhatsApp côté client ---------- */
export function WhatsAppOptin({ liveId }) {
  const [on, setOn] = useState(false);
  const [phone, setPhone] = useState("");
  const [open, setOpen] = useState(false);
  useEffect(() => { api.get(`/live-cast/whatsapp/optin/${liveId}`).then((r) => setOn(r.data.enabled)).catch(() => {}); }, [liveId]);
  const save = async (enabled) => { try { await api.post("/live-cast/whatsapp/optin", { live_id: liveId, enabled, phone }); setOn(enabled); setOpen(false); toast.success(enabled ? "Alertes WhatsApp activées" : "Alertes désactivées"); } catch (e) { toast.error(apiErr(e)); } };
  return (
    <div className="text-xs">
      {on ? <button className="underline" onClick={() => save(false)}>🔕 Arrêter les alertes WhatsApp de cette boutique</button>
        : open ? <div className="flex gap-1 items-center"><Input className="h-8" placeholder="N° WhatsApp (243…)" value={phone} onChange={(e) => setPhone(e.target.value)} /><Button size="sm" onClick={() => save(true)}>J'accepte</Button></div>
          : <button className="underline" onClick={() => setOpen(true)}>💬 Recevoir les alertes live par WhatsApp</button>}
    </div>
  );
}

/* ---------- Administration ---------- */
export function CastAdmin() {
  const [d, setD] = useState(null);
  const [s, setS] = useState(null);
  const load = useCallback(() => api.get("/live-cast/admin").then((r) => { setD(r.data); setS((x) => x || r.data.settings); }).catch((e) => toast.error(apiErr(e))), []);
  useEffect(() => { load(); }, [load]);
  if (!d || !s) return null;
  const w = s.whatsapp;
  const setW = (k, v) => setS({ ...s, whatsapp: { ...w, [k]: v } });
  const save = async () => { try { const r = await api.put("/live-cast/admin", s); setS({ ...r.data, whatsapp: { ...r.data.whatsapp } }); toast.success("Multidiffusion enregistrée"); load(); } catch (e) { toast.error(apiErr(e)); } };
  return (
    <div className="mt-4 max-w-2xl border rounded-lg p-3 space-y-2" data-testid="cast-admin">
      <div className="font-semibold text-sm">Multidiffusion réseaux sociaux (LiveKit Egress)</div>
      <div className="text-xs">Multidiffusions : <b>{d.stats.casts}</b> ({d.stats.active} actives) · {d.stats.minutes} min · coût estimé <b>{d.stats.cost_usd} $</b> · WhatsApp {d.stats.wa_sent} envoyés / {d.stats.wa_failed} échecs · {Object.entries(d.stats.by_platform).map(([k, v]) => `${d.platforms[k]} : ${v}`).join(", ")}</div>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!!s.enabled} onChange={(e) => setS({ ...s, enabled: e.target.checked })} /> Multidiffusion activée</label>
      <div className="flex flex-wrap gap-3 text-sm">{Object.entries(d.platforms).map(([k, l]) => <label key={k} className="flex items-center gap-1"><input type="checkbox" checked={!!s.platforms[k]} onChange={(e) => setS({ ...s, platforms: { ...s.platforms, [k]: e.target.checked } })} /> {l}</label>)}</div>
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs">Destinations max par live<Input type="number" value={s.max_destinations} onChange={(e) => setS({ ...s, max_destinations: e.target.value })} /></label>
        <label className="text-xs">Coût fournisseur ($/minute)<Input type="number" step="0.001" value={s.cost_per_minute_usd} onChange={(e) => setS({ ...s, cost_per_minute_usd: e.target.value })} /></label>
      </div>
      <div className="text-xs text-muted-foreground">Fournisseur de diffusion : {s.provider}. Nécessite l'Egress de votre projet LiveKit Cloud.</div>
      <div className="font-medium text-sm pt-2">WhatsApp Business (Cloud API Meta)</div>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!!w.enabled} onChange={(e) => setW("enabled", e.target.checked)} /> Activer</label>
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs">Phone number ID<Input value={w.phone_number_id} onChange={(e) => setW("phone_number_id", e.target.value)} /></label>
        <label className="text-xs">Langue des modèles<Input value={w.language} onChange={(e) => setW("language", e.target.value)} /></label>
        <label className="text-xs col-span-2">Jeton d'accès {w.token_set && "(déjà enregistré)"}<Input type="password" autoComplete="new-password" value={w.access_token} onChange={(e) => setW("access_token", e.target.value)} /></label>
        {[["start", "Modèle : début de live"], ["reminder", "Modèle : rappel"], ["products", "Modèle : produits du jour"], ["results", "Modèle : résultats"]].map(([k, l]) =>
          <label key={k} className="text-xs">{l}<Input value={w.templates[k]} onChange={(e) => setW("templates", { ...w.templates, [k]: e.target.value })} /></label>)}
      </div>
      <p className="text-[11px] text-muted-foreground">Chaque modèle (approuvé par Meta) reçoit 4 variables : {"{{1}}"} boutique, {"{{2}}"} titre, {"{{3}}"} lien du live, {"{{4}}"} détail.</p>
      <Button onClick={save}>Enregistrer</Button>
      {d.errors.length > 0 && <div className="text-xs"><b>Dernières erreurs</b>{d.errors.slice(0, 10).map((e) => <div key={e.id} className="text-red-600">{e.at.slice(0, 16)} · {e.kind} · {e.msg}</div>)}</div>}
    </div>
  );
}
