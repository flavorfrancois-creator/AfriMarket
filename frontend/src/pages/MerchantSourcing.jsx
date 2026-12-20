import React, { useEffect, useState, useCallback } from "react";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { MapPicker, SalePointsMap } from "@/components/MapPicker";
import { PageHeader, EmptyState, Loading } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from "@/components/ui/dialog";

const PROFILES = {
  INDEPENDENT: { label: "Commercial indépendant", help: "Vous vendez les produits de vos propres boutiques." },
  DEPENDENT: { label: "Commercial dépendant", help: "Vous achetez les produits dans des boutiques et marchés tiers pour livrer vos clients." },
};
const KINDS = {
  SHOP: "Boutique", SUPERMARKET: "Supermarché", MARKET: "Marché", WHOLESALER: "Grossiste", DEPOT: "Dépôt", OTHER: "Autre",
};
const emptyPoint = { kind: "SHOP", name: "", address: "", district: "", city: "", country: "", lat: "", lon: "", phone: "" };

function ProfileCard({ profile, onChange }) {
  const set = async (p) => {
    try { await api.put("/seller/profile", { sales_profile: p }); toast.success("Profil commercial mis à jour"); onChange(); }
    catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <div className="grid md:grid-cols-2 gap-3 mb-6" data-testid="sales-profile-cards">
      {Object.entries(PROFILES).map(([key, p]) => (
        <button key={key} type="button" onClick={() => profile !== key && set(key)} data-testid={`profile-${key}`}
          className={`text-left rounded-xl border p-4 transition ${profile === key ? "border-primary bg-primary/5" : "hover:bg-accent/40"}`}>
          <div className="font-semibold text-sm">{p.label}{profile === key && " ✓"}</div>
          <div className="text-xs text-muted-foreground mt-1">{p.help}</div>
        </button>
      ))}
    </div>
  );
}

function SalePointDialog({ open, onOpenChange, initial, countries, onSaved }) {
  const [f, setF] = useState(emptyPoint);
  useEffect(() => { if (open) setF(initial ? { ...emptyPoint, ...initial } : emptyPoint); }, [open, initial]);
  const upd = (k, v) => setF((x) => ({ ...x, [k]: v }));
  const locate = () => {
    if (!navigator.geolocation) { toast.error("Géolocalisation indisponible"); return; }
    navigator.geolocation.getCurrentPosition(
      (pos) => setF((x) => ({ ...x, lat: pos.coords.latitude.toFixed(6), lon: pos.coords.longitude.toFixed(6) })),
      () => toast.error("Impossible d'obtenir votre position"),
    );
  };
  const onPick = ({ lat, lon }) => setF((x) => ({ ...x, lat: String(lat), lon: String(lon) }));
  // Only fills blank fields on marker moves, so manual edits are never overwritten; a search result fills everything it knows.
  const onAddress = (a, source) => setF((x) => {
    const hit = countries.find((c) => c.name.toLowerCase() === (a.country || "").toLowerCase());
    const fill = (cur, v) => (source === "search" ? v || cur : cur || v);
    return { ...x, address: fill(x.address, a.address), district: fill(x.district, a.district), city: fill(x.city, a.city), country: hit ? (source === "search" || !x.country ? hit.name : x.country) : x.country };
  });
  const save = async () => {
    const lat = parseFloat(f.lat), lon = parseFloat(f.lon);
    if (!f.name.trim() || !f.city.trim() || !f.country || Number.isNaN(lat) || Number.isNaN(lon)) {
      toast.error("Nom, ville, pays et coordonnées GPS sont obligatoires."); return;
    }
    const body = { kind: f.kind, name: f.name, address: f.address, district: f.district, city: f.city, country: f.country, lat, lon, phone: f.phone };
    try {
      if (initial?.id) {
        await api.put(`/sale-points/${initial.id}`, body);
        toast.success("Point de vente modifié");
      } else {
        const { data } = await api.post("/sale-points", body);
        toast.success(data.created ? "Point de vente créé" : "Ce point de vente existait déjà : il a été réutilisé");
      }
      onOpenChange(false); onSaved();
    } catch (e) { toast.error(apiErr(e)); }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>{initial?.id ? "Modifier le point de vente" : "Nouveau point de vente"}</DialogTitle>
          <DialogDescription>Un point de vente déjà enregistré à cet endroit est réutilisé automatiquement.</DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-3">
          <div><Label>Type</Label>
            <Select value={f.kind} onValueChange={(v) => upd("kind", v)}>
              <SelectTrigger className="mt-1" data-testid="sp-kind"><SelectValue /></SelectTrigger>
              <SelectContent>{Object.entries(KINDS).map(([k, l]) => <SelectItem key={k} value={k}>{l}</SelectItem>)}</SelectContent>
            </Select>
          </div>
          <div><Label>Nom</Label><Input className="mt-1" value={f.name} onChange={(e) => upd("name", e.target.value)} data-testid="sp-name" /></div>
          <div><Label>Pays</Label>
            <Select value={f.country} onValueChange={(v) => upd("country", v)}>
              <SelectTrigger className="mt-1" data-testid="sp-country"><SelectValue placeholder="Pays" /></SelectTrigger>
              <SelectContent className="max-h-60">{countries.map((c) => <SelectItem key={c.name} value={c.name}>{c.name}</SelectItem>)}</SelectContent>
            </Select>
          </div>
          <div><Label>Ville</Label><Input className="mt-1" value={f.city} onChange={(e) => upd("city", e.target.value)} data-testid="sp-city" /></div>
          <div><Label>Quartier</Label><Input className="mt-1" value={f.district} onChange={(e) => upd("district", e.target.value)} /></div>
          <div><Label>Téléphone</Label><Input className="mt-1" value={f.phone} onChange={(e) => upd("phone", e.target.value)} /></div>
          <div className="col-span-2"><Label>Adresse</Label><Input className="mt-1" value={f.address} onChange={(e) => upd("address", e.target.value)} /></div>
          <div className="col-span-2"><MapPicker lat={f.lat} lon={f.lon} onChange={onPick} onAddress={onAddress} /></div>
          <div><Label>Latitude</Label><Input className="mt-1" value={f.lat} onChange={(e) => upd("lat", e.target.value)} data-testid="sp-lat" /></div>
          <div><Label>Longitude</Label><Input className="mt-1" value={f.lon} onChange={(e) => upd("lon", e.target.value)} data-testid="sp-lon" /></div>
        </div>
        <div className="flex gap-2 justify-between mt-2">
          <Button type="button" variant="outline" className="rounded-full" onClick={locate}>Utiliser ma position</Button>
          <Button className="rounded-full" onClick={save} data-testid="sp-save">Enregistrer</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

export function MerchantSourcing() {
  const [profile, setProfile] = useState(undefined);
  const [points, setPoints] = useState([]);
  const [countries, setCountries] = useState([]);
  const [editing, setEditing] = useState(null);
  const [open, setOpen] = useState(false);

  const load = useCallback(() => {
    api.get("/seller/profile").then((r) => setProfile(r.data.sales_profile)).catch(() => setProfile(null));
    api.get("/sale-points", { params: { mine: true } }).then((r) => setPoints(r.data.sale_points)).catch(() => setPoints([]));
  }, []);
  useEffect(() => {
    load();
    api.get("/config/countries").then((r) => setCountries(r.data.countries)).catch(() => {});
  }, [load]);

  // Reports the seller's current position; administrators review it before any tariff changes.
  const reportZone = () => {
    const description = window.prompt("Décrivez le danger (au moins 5 caractères) :");
    if (!description) return;
    if (!navigator.geolocation) { toast.error("Géolocalisation indisponible"); return; }
    navigator.geolocation.getCurrentPosition(async (pos) => {
      const { latitude: lat, longitude: lon } = pos.coords;
      try {
        const rev = (await api.get("/geo/reverse", { params: { lat, lon } })).data.result || {};
        await api.post("/risk-reports", { description, lat, lon, country: rev.country || "Inconnu", city: rev.city || "" });
        toast.success("Signalement envoyé à l'administration");
      } catch (e) { toast.error(apiErr(e)); }
    }, () => toast.error("Impossible d'obtenir votre position"));
  };

  if (profile === undefined) return <Loading />;
  return (
    <div>
      <PageHeader title="Approvisionnement" subtitle="Votre profil commercial et vos points de vente" />
      <ProfileCard profile={profile} onChange={load} />
      {!profile ? (
        <EmptyState title="Choisissez un profil commercial" description="Il est nécessaire pour enregistrer des points de vente." />
      ) : (
        <>
          <div className="flex justify-between items-center mb-3">
            <h3 className="font-semibold text-sm">Mes points de vente</h3>
            <Button variant="outline" className="rounded-full ml-auto mr-2" size="sm" onClick={reportZone} data-testid="risk-report">Signaler une zone dangereuse</Button>
            <Button className="rounded-full" size="sm" onClick={() => { setEditing(null); setOpen(true); }} data-testid="sp-new">Ajouter</Button>
          </div>
          {points.length === 0 ? <EmptyState title="Aucun point de vente" /> : (
            <>
            <SalePointsMap points={points} />
            <Table data-testid="sp-table">
              <TableHeader><TableRow><TableHead>Nom</TableHead><TableHead>Type</TableHead><TableHead>Ville</TableHead><TableHead>GPS</TableHead><TableHead /></TableRow></TableHeader>
              <TableBody>
                {points.map((p) => (
                  <TableRow key={p.id}>
                    <TableCell>{p.name}<div className="text-xs text-muted-foreground">{p.address}</div></TableCell>
                    <TableCell>{KINDS[p.kind] || p.kind}</TableCell>
                    <TableCell>{p.city}, {p.country}</TableCell>
                    <TableCell className="text-xs">{p.lat}, {p.lon}</TableCell>
                    <TableCell><Button variant="outline" size="sm" onClick={() => { setEditing(p); setOpen(true); }}>Modifier</Button></TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            </>
          )}
        </>
      )}
      <SalePointDialog open={open} onOpenChange={setOpen} initial={editing} countries={countries} onSaved={load} />
    </div>
  );
}
