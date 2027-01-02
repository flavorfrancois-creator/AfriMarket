import React, { useEffect, useState } from "react";
import { useSearchParams, useParams, Link, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import api, { apiErr } from "@/lib/api";
import { PayApiPicker } from "@/components/PayApiPicker";
import { money as rawMoney } from "@/lib/currency";
import { useFx } from "@/context/CurrencyContext";
import { useI18n } from "@/lib/i18n";
import { useCart } from "@/context/CartContext";
import { useAuth } from "@/context/AuthContext";
import { usePrivateClient } from "@/context/PrivateClientContext";
import { ProductCard } from "@/components/ProductCard";
import { Loading, EmptyState, PageHeader } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { DeliveryOptionLabel, ProductDeliveryInfo } from "@/components/DeliveryModes";
import { Star, Trash2, Store, Minus, Plus, ShoppingCart, MapPin, Flag, MessageCircle, Share2 } from "lucide-react";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";

export function Products() {
  const { t } = useI18n();
  const { active } = usePrivateClient();
  const [sp] = useSearchParams();
  const [products, setProducts] = useState(null);
  const q = sp.get("q") || "";
  const category = sp.get("category") || "";
  const promo = sp.get("promo") || "";

  useEffect(() => {
    const params = {};
    if (q) params.q = q;
    if (category) params.category = category;
    if (promo) params.promo = true;
    if (active) params.for_client = true;
    setProducts(null);
    api.get("/products", { params }).then((r) => setProducts(r.data.products)).catch(() => setProducts([]));
  }, [q, category, promo, active]);

  const title = promo ? t("promos") : category || (q ? `${t("search")}: ${q}` : t("products"));

  return (
    <div className="max-w-7xl mx-auto px-4 py-10">
      <PageHeader title={title} subtitle={products ? `${products.length} article(s)` : ""} />
      {products === null ? (
        <Loading />
      ) : products.length === 0 ? (
        <EmptyState title="Aucun article trouvé" description="Essayez une autre recherche ou catégorie." />
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4">
          {products.map((p, i) => <ProductCard key={p.id} product={p} index={i} />)}
        </div>
      )}
    </div>
  );
}

export function Shops() {
  const { t } = useI18n();
  const [shops, setShops] = useState(null);
  const [q, setQ] = useState("");
  useEffect(() => {
    api.get("/shops").then((r) => setShops(r.data.shops)).catch(() => setShops([]));
  }, []);
  const filtered = (shops || []).filter((s) => s.name.toLowerCase().includes(q.toLowerCase()) || s.city.toLowerCase().includes(q.toLowerCase()));
  return (
    <div className="max-w-7xl mx-auto px-4 py-10">
      <PageHeader title={t("shops")} />
      <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Rechercher une boutique ou une ville..." className="max-w-md mb-6 rounded-full" data-testid="shop-search" />
      {shops === null ? <Loading /> : filtered.length === 0 ? <EmptyState title="Aucune boutique" /> : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          {filtered.map((s) => (
            <Link key={s.id} to={`/shops/${s.id}`} className="bg-card border border-border rounded-xl overflow-hidden card-lift" data-testid={`shop-${s.id}`}>
              <div className="p-5 flex items-center gap-4">
                <img src={s.logo} alt="" className="w-16 h-16 rounded-xl object-cover" />
                <div className="min-w-0">
                  <div className="font-display font-bold truncate">{s.name}</div>
                  <div className="text-xs text-muted-foreground flex items-center gap-1"><MapPin className="w-3 h-3" />{s.city}, {s.country}</div>
                  <div className="text-xs text-primary mt-1">{s.currency}</div>
                </div>
              </div>
              {s.description && <div className="px-5 pb-5 text-sm text-muted-foreground line-clamp-2">{s.description}</div>}
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}

export function ShopDetail() {
  const { id } = useParams();
  const [shop, setShop] = useState(null);
  const [products, setProducts] = useState([]);
  const [heroIndex, setHeroIndex] = useState(0);
  useEffect(() => {
    api.get(`/shops/${id}`).then((r) => setShop(r.data.shop)).catch(() => setShop(false));
    api.get("/products", { params: { shop_id: id } }).then((r) => setProducts(r.data.products)).catch(() => {});
  }, [id]);
  useEffect(() => {
    const images = shop?.homepage_images || [];
    if (images.length < 2) return undefined;
    const timer = window.setInterval(() => setHeroIndex((index) => (index + 1) % images.length), 5000);
    return () => window.clearInterval(timer);
  }, [shop?.homepage_images?.length]);
  if (shop === null) return <Loading full />;
  if (shop === false) return <div className="max-w-7xl mx-auto px-4 py-10"><EmptyState title="Boutique introuvable" /></div>;
  const heroImages = shop.homepage_images || [];
  const activeHeroIndex = heroImages.length ? heroIndex % heroImages.length : 0;
  return (
    <div>
      <div className="relative min-h-56 overflow-hidden bg-neutral-950 text-white">
        {heroImages.length > 0 && <img src={heroImages[activeHeroIndex]} alt="" className="absolute inset-0 h-full w-full object-cover" />}
        {heroImages.length > 0 && <div className="absolute inset-0 bg-neutral-950/65" />}
        <div className="relative max-w-7xl mx-auto px-4 py-12 flex items-center gap-5">
          <img src={shop.logo} alt="" className="w-20 h-20 rounded-2xl object-cover border-2 border-white/20" />
          <div>
            <h1 className="text-2xl md:text-3xl font-display font-extrabold">{shop.name}</h1>
            <div className="text-neutral-300 text-sm flex items-center gap-1 mt-1"><MapPin className="w-4 h-4" />{shop.city}, {shop.country} · {shop.currency}</div>
            {shop.description && <p className="text-neutral-400 text-sm mt-2 max-w-xl">{shop.description}</p>}
          </div>
        </div>
        {heroImages.length > 1 && (
          <div className="absolute bottom-3 right-4 flex gap-2" aria-label="Images de la boutique">
            {heroImages.map((image, index) => (
              <button key={`${image}-${index}`} type="button" onClick={() => setHeroIndex(index)}
                className={`h-2.5 w-2.5 rounded-full border border-white ${heroIndex === index ? "bg-white" : "bg-white/30"}`}
                aria-label={`Afficher l’image ${index + 1}`} />
            ))}
          </div>
        )}
      </div>
      <div className="max-w-7xl mx-auto px-4 py-10">
        <h2 className="font-display font-bold text-lg mb-5">Articles ({products.length})</h2>
        {products.length === 0 ? <EmptyState title="Aucun article pour le moment" /> : (
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4">
            {products.map((p, i) => <ProductCard key={p.id} product={p} index={i} />)}
          </div>
        )}
      </div>
    </div>
  );
}

const TYPE_LABEL = { SIMPLE: "Client Simple", PARTENAIRE: "Partenaire", PROFESSIONNEL: "Professionnel", ENTREPRISE: "Entreprise" };

function Stars({ value, onChange, size = "w-5 h-5" }) {
  return (
    <span className="inline-flex">
      {[1, 2, 3, 4, 5].map((n) => (
        <Star key={n} className={`${size} ${n <= Math.round(value) ? "fill-amber-400 text-amber-400" : "text-muted-foreground"} ${onChange ? "cursor-pointer" : ""}`}
          onClick={onChange ? () => onChange(n) : undefined} data-testid={onChange ? `rate-star-${n}` : undefined} />
      ))}
    </span>
  );
}

function ProductReviews({ productId, readOnly }) {
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [rating, setRating] = useState(0);
  const [comment, setComment] = useState("");
  const load = () => api.get(`/products/${productId}/reviews`).then((r) => setData(r.data)).catch(() => setData({ count: 0, average: 0, reviews: [] }));
  useEffect(() => { load(); }, [productId]); // eslint-disable-line react-hooks/exhaustive-deps
  const submit = async () => {
    if (!rating) { toast.error("Choisissez une note"); return; }
    try {
      await api.post(`/products/${productId}/reviews`, { rating, comment });
      toast.success("Merci pour votre avis"); setComment(""); setRating(0); load();
    } catch (e) { toast.error(apiErr(e)); }
  };
  if (!data) return null;
  return (
    <div className="mt-8" data-testid="product-reviews">
      <h3 className="font-display font-bold mb-2">Avis clients</h3>
      <div className="flex items-center gap-2 mb-3 text-sm">
        <Stars value={data.average} size="w-4 h-4" />
        <span>{data.count ? `${data.average}/5 (${data.count} avis)` : "Aucun avis pour le moment"}</span>
      </div>
      {!readOnly && (user ? (
        <div className="border border-border rounded-xl p-3 mb-4 space-y-2">
          <Stars value={rating} onChange={setRating} />
          <Textarea value={comment} onChange={(e) => setComment(e.target.value)} maxLength={1000} placeholder="Votre avis (optionnel)" data-testid="review-comment" />
          <Button size="sm" className="rounded-full" onClick={submit} data-testid="submit-review">Publier mon avis</Button>
        </div>
      ) : <p className="text-xs text-muted-foreground mb-4">Connectez-vous pour laisser un avis.</p>)}
      <div className="space-y-3">
        {data.reviews.map((r) => (
          <div key={r.id} className="text-sm border-b border-border pb-2" data-testid={`review-item-${r.id}`}>
            <div className="flex items-center gap-2"><Stars value={r.rating} size="w-3.5 h-3.5" /><span className="font-medium">{r.user_name}</span>
              <span className="text-xs text-muted-foreground">{(r.created_at || "").slice(0, 10)}</span></div>
            {r.comment && <p className="text-muted-foreground mt-1 whitespace-pre-line">{r.comment}</p>}
          </div>
        ))}
      </div>
    </div>
  );
}

export function ProductDetail() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const { add } = useCart();
  const { user } = useAuth();
  const { fmt: money, target } = useFx();
  const { active, client } = usePrivateClient();
  const [data, setData] = useState(null);
  const [qty, setQty] = useState(1);
  const [sel, setSel] = useState(null);
  const [mainImg, setMainImg] = useState(null);
  const [reportOpen, setReportOpen] = useState(false);
  const [reportReason, setReportReason] = useState("Contrefaçon");
  const [reportComment, setReportComment] = useState("");
  const preview = params.get("preview") === "pending";
  useEffect(() => {
    if (preview) {
      api.get(`/admin/products/${id}/preview`).then((r) => setData(r.data)).catch(() => setData(false));
      return;
    }
    const params = active ? { for_client: true } : {};
    api.get(`/products/${id}`, { params }).then((r) => setData(r.data)).catch(() => setData(false));
  }, [id, active, preview]);
  const [more, setMore] = useState(null);
  const curCat = data && data.product ? data.product.category : null;
  useEffect(() => {
    if (preview || !data || !data.product) return;
    api.get("/products", { params: active ? { for_client: true } : {} })
      .then((r) => {
        const others = (r.data.products || []).filter((x) => x.id !== id);
        const same = others.filter((x) => curCat && x.category === curCat);
        const rest = others.filter((x) => !(curCat && x.category === curCat));
        setMore({ same, rest: rest.slice(0, 24) });
      })
      .catch(() => setMore({ same: [], rest: [] }));
  }, [id, active, preview, curCat, !!data]); // eslint-disable-line react-hooks/exhaustive-deps
  const submitReport = async () => {
    try {
      await api.post(`/products/${id}/report`, { reason: reportReason, comment: reportComment });
      toast.success("Signalement envoyé. Merci.");
      setReportOpen(false); setReportComment("");
    } catch (e) { toast.error(apiErr(e)); }
  };
  if (data === null) return <Loading full />;
  if (data === false) return <div className="max-w-7xl mx-auto px-4 py-10"><EmptyState title="Article introuvable" /></div>;
  const p = data.product;
  const hasVariants = (p.variants || []).length > 0;
  const PF = { SIMPLE: "price_simple", PARTENAIRE: "price_partner", PROFESSIONNEL: "price_pro", ENTREPRISE: "price_enterprise" };
  const vprice = (v) => (active ? Number(v.price_simple || 0) : Number(v[PF[p.viewer_type]] ?? v.price_simple ?? 0));
  const selVar = hasVariants ? (p.variants.find((v) => v.id === (sel || params.get("variant"))) || null) : null;
  const gallery = [p.image, ...((p.gallery) || [])].filter(Boolean);
  const heroImg = mainImg || (selVar && selVar.image) || gallery[0] || "";
  const dispStock = selVar ? selVar.stock : p.stock;
  const canAdd = hasVariants ? !!(selVar && dispStock > 0) : p.stock > 0;
  const minVariantPrice = hasVariants ? Math.min(...p.variants.map((v) => vprice(v))) : 0;
  const doAdd = () => {
    if (preview) return;
    if (hasVariants) {
      if (!selVar) { toast.error("Veuillez choisir une variante"); return; }
      add(p, qty, { id: selVar.id, label: selVar.label, image: selVar.image || p.image, price: vprice(selVar), price_simple: Number(selVar.price_simple || 0) });
    } else add(p, qty);
  };
  const shareUrl = `${window.location.origin}/products/${p.id}${selVar ? `?variant=${encodeURIComponent(selVar.id)}` : ""}`;
  const shareText = `${p.name}${selVar ? ` — ${selVar.label}` : ""}`;
  const openShare = (channel) => {
    const url = channel === "whatsapp"
      ? `https://wa.me/?text=${encodeURIComponent(`${shareText}\n${shareUrl}`)}`
      : `https://www.tiktok.com/share?url=${encodeURIComponent(shareUrl)}&text=${encodeURIComponent(shareText)}`;
    window.open(url, "_blank", "noopener,noreferrer");
  };
  return (
    <div className="max-w-7xl mx-auto px-4 py-10 grid grid-cols-1 lg:grid-cols-2 gap-10">
      <div>
        <div className="relative aspect-square rounded-2xl overflow-hidden bg-muted border border-border" data-testid="detail-hero-image">
          {heroImg ? <img src={heroImg} alt={p.name} className="w-full h-full object-cover" /> : <div className="w-full h-full grid place-items-center text-muted-foreground"><Store className="w-10 h-10" /></div>}
          {p.daily_offer_active && (
            <span className={`absolute right-1/2 top-1/2 -translate-y-1/2 translate-x-1/2 rotate-[-12deg] whitespace-nowrap rounded-full px-4 py-2 text-base font-bold text-white shadow-lg ${Number(p.daily_offer?.discount_percent || 0) > 0 ? "bg-red-600/65" : "bg-amber-600/75"}`} data-testid="detail-daily-offer-badge">
              ★ {Number(p.daily_offer?.discount_percent || 0) > 0 ? `-${p.daily_offer.discount_percent}%` : "Sélection qualité"} ★
            </span>
          )}
        </div>
        {gallery.length > 1 && (
          <div className="mt-3 flex gap-2 flex-wrap" data-testid="detail-gallery">
            {gallery.map((g, idx) => (
              <button key={idx} onClick={() => setMainImg(g)} data-testid={`gallery-thumb-${idx}`}
                className={`w-16 h-16 rounded-lg overflow-hidden border-2 transition-colors ${heroImg === g ? "border-primary" : "border-border"}`}>
                <img src={g} alt="" className="w-full h-full object-cover" />
              </button>
            ))}
          </div>
        )}
      </div>
      <div>
        {preview && <div className="mb-4 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900" data-testid="pending-product-preview">Aperçu administrateur — cette version n’est pas encore en ligne.</div>}
        <Link to={`/shops/${p.shop_id}`} className="text-sm text-primary flex items-center gap-1 mb-2"><Store className="w-4 h-4" />{p.shop_name}</Link>
        <h1 className="text-2xl md:text-3xl font-display font-extrabold">{p.name}</h1>
        {p.origin_label && <span className="inline-block mt-2 text-xs font-semibold bg-accent text-accent-foreground rounded-full px-3 py-1" data-testid="detail-origin-label">{p.origin_label}</span>}
        {p.short_description && <p className="text-muted-foreground mt-2">{p.short_description}</p>}

        <div className="mt-5 flex items-end gap-3">
          {hasVariants ? (
            selVar ? (
              <span className="text-3xl font-display font-extrabold text-primary font-mono" data-testid="detail-variant-price">{money(vprice(selVar), p.currency)}</span>
            ) : (
              <span className="text-2xl font-display font-extrabold font-mono">À partir de {money(minVariantPrice, p.currency)}</span>
            )
          ) : p.is_promo ? (
            <>
              <span className="text-3xl font-display font-extrabold text-primary font-mono">{money(p.promo_price, p.currency)}</span>
              <span className="text-lg text-muted-foreground line-through font-mono">{money(p.display_price, p.currency)}</span>
            </>
          ) : (
            <span className="text-3xl font-display font-extrabold font-mono">{money(p.display_price, p.currency)}</span>
          )}
        </div>
        {target && p.currency && p.currency !== target && (
          <div className="mt-1 text-xs text-muted-foreground" data-testid="detail-original-price">
            Prix d'origine : {rawMoney(p.is_promo ? p.promo_price : p.display_price, p.currency)} — converti en {target} au taux du jour
          </div>
        )}
        <div className="mt-1 text-xs text-muted-foreground">
          {active ? <>Prix client simple — commande pour <strong>{client?.name}</strong></> : <>Prix {TYPE_LABEL[p.viewer_type] || "Client Simple"}</>}
        </div>
        {active && p.reseller_margin > 0 && (
          <div className="mt-2 inline-block text-sm text-green-700 bg-green-50 border border-green-200 rounded-lg px-3 py-1.5" data-testid="detail-margin">
            Votre marge revendeur estimée : <strong>{money(p.reseller_margin, p.currency)}</strong> / unité
          </div>
        )}

        {hasVariants && (
          <div className="mt-5" data-testid="detail-variants">
            <Label className="text-xs text-muted-foreground">Choisir une variante</Label>
            <div className="mt-2 flex flex-wrap gap-2">
              {p.variants.map((v) => (
                <button key={v.id} onClick={() => setSel(v.id)} disabled={v.stock < 1} data-testid={`variant-${v.id}`}
                  className={`px-3 py-2 rounded-lg border text-sm transition-colors disabled:opacity-40 disabled:line-through
                    ${sel === v.id ? "border-primary bg-primary/10 text-primary font-semibold" : "border-border hover:border-primary/50"}`}>
                  {v.label || "Variante"} {v.stock < 1 ? "(rupture)" : ""}
                </button>
              ))}
            </div>
          </div>
        )}

        {selVar && (selVar.type || selVar.description) && (
          <div className="mt-3 text-sm text-muted-foreground" data-testid="detail-variant-info">
            {selVar.type && <div><span className="font-semibold">{selVar.type} :</span> {selVar.label}</div>}
            {selVar.description && <p className="mt-1 whitespace-pre-line">{selVar.description}</p>}
          </div>
        )}

        <div className="mt-4 text-sm text-muted-foreground">
          Stock : <span className={`font-semibold ${dispStock > 0 ? "text-green-600" : "text-red-600"}`}>{dispStock > 0 ? `${dispStock} disponibles` : "Rupture"}</span> · SKU : <span className="font-mono">{(selVar && selVar.sku) || p.sku}</span>
        </div>

        <ProductDeliveryInfo productId={id} country={user?.country} />

        <div className="mt-6 flex items-center gap-3">
          <div className="flex items-center border border-border rounded-full">
            <Button variant="ghost" size="icon" className="rounded-full" onClick={() => setQty(Math.max(1, qty - 1))}><Minus className="w-4 h-4" /></Button>
            <span className="w-10 text-center font-mono font-semibold">{qty}</span>
            <Button variant="ghost" size="icon" className="rounded-full" onClick={() => setQty(qty + 1)}><Plus className="w-4 h-4" /></Button>
          </div>
          <Button className="rounded-full flex-1 h-12" disabled={preview || !canAdd} onClick={doAdd} data-testid="detail-add-cart">
            <ShoppingCart className="w-4 h-4 mr-2" /> {hasVariants && !selVar ? "Choisir une variante" : "Ajouter au panier"}
          </Button>
        </div>
        <div className="mt-3 flex flex-wrap gap-2" data-testid="product-share-links">
          <Button variant="outline" size="sm" className="rounded-full" onClick={() => openShare("whatsapp")} data-testid="share-whatsapp">
            <MessageCircle className="w-4 h-4 mr-1" /> WhatsApp
          </Button>
          <Button variant="outline" size="sm" className="rounded-full" onClick={() => openShare("tiktok")} data-testid="share-tiktok">
            <Share2 className="w-4 h-4 mr-1" /> TikTok
          </Button>
        </div>

        {(p.description || (p.description_images || []).length > 0) && (
          <div className="mt-8">
            <h3 className="font-display font-bold mb-2">Description</h3>
            {p.description && <p className="text-sm text-muted-foreground whitespace-pre-line">{p.description}</p>}
            <div className="mt-3 space-y-2">
              {(p.description_images || []).map((url, idx) => <img key={url + idx} src={url} alt="" loading="lazy" className="w-full rounded-lg" data-testid={`desc-image-${idx}`} />)}
            </div>
          </div>
        )}

        {!preview && <ProductReviews productId={p.id} />}

        {user && !preview && (
          <button className="mt-6 inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-destructive transition-colors" onClick={() => setReportOpen(true)} data-testid="report-product-btn">
            <Flag className="w-3.5 h-3.5" /> Signaler ce produit
          </button>
        )}
      </div>

      {!preview && more && (more.same.length > 0 || more.rest.length > 0) && (
        <div className="lg:col-span-2 mt-10" data-testid="more-products">
          {more.same.length > 0 && (
            <section className="mb-10">
              <h3 className="font-display font-bold text-xl mb-4">Produits de la même catégorie</h3>
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4" data-testid="same-category-products">
                {more.same.map((x, i) => <ProductCard key={x.id} product={x} index={i} />)}
              </div>
            </section>
          )}
          {more.rest.length > 0 && (
            <section>
              <h3 className="font-display font-bold text-xl mb-4">Autres catégories</h3>
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4" data-testid="other-category-products">
                {more.rest.map((x, i) => <ProductCard key={x.id} product={x} index={i} />)}
              </div>
            </section>
          )}
        </div>
      )}

      <Dialog open={reportOpen} onOpenChange={setReportOpen}>
        <DialogContent>
          <DialogHeader><DialogTitle>Signaler ce produit</DialogTitle>
            <DialogDescription>Aidez-nous à garder la marketplace sûre. Indiquez le motif du signalement.</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div>
              <Label className="text-xs">Motif</Label>
              <select value={reportReason} onChange={(e) => setReportReason(e.target.value)} data-testid="report-reason"
                className="mt-1 w-full h-10 rounded-md border border-border bg-background px-3 text-sm">
                <option>Contrefaçon</option>
                <option>Produit interdit / illégal</option>
                <option>Description trompeuse</option>
                <option>Prix abusif</option>
                <option>Contenu inapproprié</option>
                <option>Autre</option>
              </select>
            </div>
            <div>
              <Label className="text-xs">Commentaire (optionnel)</Label>
              <Textarea value={reportComment} onChange={(e) => setReportComment(e.target.value)} placeholder="Décrivez le problème..." data-testid="report-comment" className="mt-1" />
            </div>
          </div>
          <DialogFooter><Button className="rounded-full" onClick={submitReport} data-testid="submit-report">Envoyer le signalement</Button></DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export function Cart() {
  const { items, remove, setQty, clear } = useCart();
  const navigate = useNavigate();
  const { user } = useAuth();
  const { active, client } = usePrivateClient();
  const { fmt: money, convert, target } = useFx();
  const cur = target || items[0]?.currency || "";
  const linePrice = (i) => (active ? (i.price_simple ?? i.price) : i.price);
  const shownTotal = items.reduce((s, i) => s + convert(linePrice(i) * i.qty, i.currency).amount, 0);
  return (
    <div className="max-w-5xl mx-auto px-4 py-10">
      <PageHeader title="Mon panier" subtitle={`${items.length} article(s)`} />
      {active && (
        <div className="bg-primary/10 border border-primary/30 rounded-xl p-3 mb-4 text-sm" data-testid="cart-private-notice">
          🧾 Commande pour votre client <strong>{client?.name}</strong> — prix client simple appliqués.
        </div>
      )}
      {items.length === 0 ? (
        <EmptyState title="Votre panier est vide" description="Découvrez nos produits et ajoutez vos favoris." action={<Button onClick={() => navigate("/products")} className="rounded-full">Voir les produits</Button>} />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="lg:col-span-2 space-y-3">
            {items.map((i) => (
              <div key={i.key} className="bg-card border border-border rounded-xl p-3 flex items-center gap-3" data-testid={`cart-item-${i.product_id}`}>
                <img src={i.image} alt="" className="w-16 h-16 rounded-lg object-cover" />
                <div className="flex-1 min-w-0">
                  <div className="font-medium text-sm truncate">{i.name}</div>
                  {i.variant_label && <div className="text-xs text-primary">{i.variant_label}</div>}
                  <div className="text-xs text-muted-foreground">{i.shop_name}</div>
                  <div className="font-mono font-semibold text-sm mt-1">{money(linePrice(i), i.currency)}</div>
                </div>
                <div className="flex items-center border border-border rounded-full">
                  <Button variant="ghost" size="icon" className="rounded-full h-8 w-8" onClick={() => setQty(i.key, i.qty - 1)}><Minus className="w-3 h-3" /></Button>
                  <span className="w-8 text-center text-sm font-mono">{i.qty}</span>
                  <Button variant="ghost" size="icon" className="rounded-full h-8 w-8" onClick={() => setQty(i.key, i.qty + 1)}><Plus className="w-3 h-3" /></Button>
                </div>
                <Button variant="ghost" size="icon" className="text-destructive" onClick={() => remove(i.key)} data-testid={`remove-${i.product_id}`}><Trash2 className="w-4 h-4" /></Button>
              </div>
            ))}
          </div>
          <div className="bg-card border border-border rounded-xl p-5 h-fit">
            <h3 className="font-display font-bold mb-4">Récapitulatif</h3>
            <div className="flex justify-between text-sm mb-2"><span className="text-muted-foreground">Sous-total</span><span className="font-mono font-semibold" data-testid="cart-subtotal">{rawMoney(shownTotal, cur)}</span></div>
            <div className="text-xs text-muted-foreground mb-4">Frais de transport et de douane calculés à la commande.</div>
            <Button className="w-full rounded-full h-11" onClick={() => navigate(user ? "/checkout" : "/login", user ? undefined : { state: { from: "/cart" } })} data-testid="checkout-btn">
              {user ? "Passer commande" : "Se connecter pour commander"}
            </Button>
            <Button variant="ghost" className="w-full mt-2 text-muted-foreground" onClick={clear}>Vider le panier</Button>
          </div>
        </div>
      )}
    </div>
  );
}

export function Checkout() {
  const { items, totalMargin, clear } = useCart();
  const navigate = useNavigate();
  const { active, client, clear: clearPrivate } = usePrivateClient();
  const { fmt: money } = useFx();
  const { user: me } = useAuth();
  const myAddresses = me?.addresses || [];
  const fmtAddr = (a) => `${a.address}, ${a.city}`;
  const [address, setAddress] = useState("");
  useEffect(() => {
    const d = myAddresses.find((a) => a.is_default);
    if (d) setAddress((cur) => cur || fmtAddr(d));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [me?.addresses]);
  const [loading, setLoading] = useState(false);
  const [wallet, setWallet] = useState(null);
  const [useWallet, setUseWallet] = useState(false);
  const [quote, setQuote] = useState(null);
  const [customsMode, setCustomsMode] = useState("NOW");
  const [payApiId, setPayApiId] = useState(null);
  const [quoteError, setQuoteError] = useState("");
  const linePrice = (i) => (active ? (i.price_simple ?? i.price) : i.price);
  const [deliveryOpts, setDeliveryOpts] = useState({});
  const [choices, setChoices] = useState({});
  const productIdsKey = [...new Set(items.map((i) => i.product_id))].sort().join(",");
  useEffect(() => {
    if (!productIdsKey) return;
    api.post("/delivery/options", { product_ids: productIdsKey.split(",") }).then((r) => {
      const prods = r.data.products || {};
      setDeliveryOpts(prods);
      setChoices((c) => {
        const next = {};
        Object.entries(prods).forEach(([pid, p]) => {
          const opts = p.options || [];
          if (!p.applicable || !opts.length) return;
          next[pid] = opts.some((o) => o.id === c[pid]) ? c[pid] : [...opts].sort((a, b) => a.fee - b.fee)[0].id;
        });
        return next;
      });
    }).catch(() => {});
  }, [productIdsKey]);
  const baseItems = items.map((i) => ({ product_id: i.product_id, qty: i.qty, variant_id: i.variant_id || null, ...(choices[i.product_id] ? { delivery_option: choices[i.product_id] } : {}) }));
  const itemsKey = JSON.stringify(baseItems);
  const cur = quote?.buyer_currency || items[0]?.currency || "";

  useEffect(() => { api.get("/wallet").then((r) => setWallet(r.data)).catch(() => {}); }, []);
  useEffect(() => {
    if (!baseItems.length) { return; }
    const payload = { items: baseItems };
    if (active) payload.private_client = client;
    api.post("/orders/quote", payload).then((r) => { setQuote(r.data); setQuoteError(""); }).catch((e) => setQuoteError(apiErr(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [itemsKey, active]);
  const avail = wallet?.total_available || 0;
  const payable = quote ? (customsMode === "NOW" ? quote.total_with_customs : quote.total_without_customs) : 0;
  const walletApplied = useWallet ? Math.min(avail, payable) : 0;
  const toPay = Math.max(0, payable - walletApplied);

  const submit = async () => {
    if (items.length === 0) return;
    setLoading(true);
    try {
      const payload = {
        items: baseItems,
        address: active ? (client?.address || client?.city || "") : address,
        payment_method: "MOCK",
        use_wallet: useWallet,
        customs_payment: customsMode,
        payment_api_id: payApiId,
      };
      if (active) payload.private_client = client;
      const { data } = await api.post("/orders", payload);
      clear();
      if (active) clearPrivate();
      toast.success(`Commande passée ! (${data.orders.join(", ")})`);
      navigate("/account/orders");
    } catch (e) {
      toast.error(apiErr(e));
    } finally {
      setLoading(false);
    }
  };

  if (items.length === 0)
    return <div className="max-w-3xl mx-auto px-4 py-10"><EmptyState title="Panier vide" action={<Button onClick={() => navigate("/products")}>Voir les produits</Button>} /></div>;

  return (
    <div className="max-w-3xl mx-auto px-4 py-10">
      <PageHeader title="Commande" subtitle="Paiement simulé (MOCK) — extensible Mobile Money / Monity World" />
      <div className="space-y-4">
        {active ? (
          <div className="bg-primary/10 border border-primary/30 rounded-xl p-5" data-testid="checkout-private-client">
            <div className="text-xs font-semibold text-primary mb-2">🧾 Facture au nom de votre client (prix client simple)</div>
            <div className="grid grid-cols-2 gap-2 text-sm">
              <div><span className="text-muted-foreground text-xs">Nom</span><div className="font-medium">{client?.name}</div></div>
              <div><span className="text-muted-foreground text-xs">Téléphone</span><div className="font-medium">{client?.phone || "—"}</div></div>
              <div><span className="text-muted-foreground text-xs">Ville</span><div className="font-medium">{client?.city || "—"}</div></div>
              <div><span className="text-muted-foreground text-xs">Adresse</span><div className="font-medium">{client?.address || "—"}</div></div>
            </div>
          </div>
        ) : (
          <div className="bg-card border border-border rounded-xl p-5">
            <Label className="mb-2 block">Adresse de livraison</Label>
            {myAddresses.length > 0 ? (
              <select className="w-full h-9 rounded-md border border-input bg-background px-2 text-sm mb-2" value={address}
                onChange={(e) => setAddress(e.target.value)} data-testid="checkout-address-select">
                {myAddresses.map((a) => <option key={a.id} value={fmtAddr(a)}>{(a.label || "Adresse")}{a.is_default ? " (par défaut)" : ""} — {fmtAddr(a)}</option>)}
              </select>
            ) : (
              <p className="text-sm text-red-600 mb-2">Ajoutez d'abord une adresse par défaut dans <Link className="underline" to="/account/security">Mon compte</Link>.</p>
            )}
            <Textarea value={address} onChange={(e) => setAddress(e.target.value)} placeholder="Quartier, ville, repères..." data-testid="checkout-address" />
          </div>
        )}
        <div className="bg-card border border-border rounded-xl p-5">
          <h3 className="font-display font-bold mb-3">Articles</h3>
          {items.map((i) => (
            <div key={i.key} className="flex justify-between text-sm py-1">
              <span>{i.name}{i.variant_label ? ` (${i.variant_label})` : ""} × {i.qty}</span>
              <span className="font-mono">{money(linePrice(i) * i.qty, i.currency)}</span>
            </div>
          ))}
          <div className="border-t border-border mt-3 pt-3 flex justify-between font-semibold">
            <span>Sous-total</span><span className="font-mono" data-testid="checkout-subtotal">{rawMoney(quote?.subtotal, cur)}</span>
          </div>
          {active && totalMargin > 0 && (
            <div className="flex justify-between text-sm text-green-700 mt-1" data-testid="checkout-margin">
              <span>Votre marge revendeur estimée</span><span className="font-mono">{money(totalMargin, items[0]?.currency)}</span>
            </div>
          )}
        </div>

        {items.filter((i, idx) => items.findIndex((j) => j.product_id === i.product_id) === idx).map((i) => {
          const d = deliveryOpts[i.product_id];
          if (!d?.applicable || (d.options || []).length < 2) return null;
          return (
            <div key={i.product_id} className="bg-card border border-border rounded-xl p-5 space-y-2" data-testid={`delivery-choice-${i.product_id}`}>
              <div className="text-sm font-medium">Mode de livraison — {i.name}</div>
              {d.options.map((o) => (
                <label key={o.id} className={`flex items-center gap-2 border rounded-lg px-3 py-2 text-sm cursor-pointer transition-colors ${choices[i.product_id] === o.id ? "border-primary bg-primary/5" : "border-border"}`}>
                  <input type="radio" name={`delivery-${i.product_id}`} checked={choices[i.product_id] === o.id} onChange={() => setChoices((c) => ({ ...c, [i.product_id]: o.id }))} data-testid={`delivery-opt-${o.kind}`} />
                  <span className="flex-1"><DeliveryOptionLabel option={o} /></span>
                  <span className="font-mono">{rawMoney(o.fee, d.currency)}</span>
                </label>
              ))}
            </div>
          );
        })}

        {quoteError ? (
          <div className="bg-destructive/10 border border-destructive/30 text-destructive rounded-xl p-5 text-sm" data-testid="quote-error">{quoteError}</div>
        ) : <QuoteBreakdown quote={quote} customsMode={customsMode} setCustomsMode={setCustomsMode} payable={payable} />}

        <div className="bg-card border border-border rounded-xl p-5">
          <label className="flex items-center justify-between gap-2 cursor-pointer">
            <div>
              <div className="font-medium text-sm">Payer avec mon solde</div>
              <div className="text-xs text-muted-foreground">Solde disponible : <span className="font-mono">{rawMoney(avail, cur)}</span></div>
            </div>
            <input type="checkbox" checked={useWallet} disabled={avail <= 0} onChange={(e) => setUseWallet(e.target.checked)} data-testid="use-wallet-toggle" className="w-5 h-5" />
          </label>
          {useWallet && (
            <div className="mt-3 text-sm space-y-1 border-t border-border pt-3">
              <div className="flex justify-between"><span className="text-muted-foreground">Payé avec le solde</span><span className="font-mono text-green-700">−{rawMoney(walletApplied, cur)}</span></div>
              <div className="flex justify-between font-semibold"><span>Reste à payer ({items[0]?.shop_name ? "par commande" : ""})</span><span className="font-mono">{rawMoney(toPay, cur)}</span></div>
            </div>
          )}
        </div>

        <div className="bg-card border border-border rounded-xl p-5 space-y-3">
          <PayApiPicker kind="PAYMENT" value={payApiId} onChange={setPayApiId} />
          <div className="text-sm text-muted-foreground">Paiement en <span className="font-semibold text-foreground">simulation</span>. Aucun débit réel.</div>
        </div>
        <Button className="w-full rounded-full h-12" disabled={loading || !quote} onClick={submit} data-testid="confirm-order-btn">
          {loading ? "Traitement..." : `Confirmer et payer ${quote ? rawMoney(toPay, cur) : ""}`}
        </Button>
      </div>
    </div>
  );
}

function QuoteBreakdown({ quote, customsMode, setCustomsMode, payable }) {
  if (!quote) return <div className="bg-card border border-border rounded-xl p-5 text-sm text-muted-foreground" data-testid="quote-loading">Calcul du transport, de la douane et de la conversion...</div>;
  const cur = quote.buyer_currency;
  return (
    <div className="bg-card border border-border rounded-xl p-5 space-y-3" data-testid="checkout-quote">
      <h3 className="font-display font-bold">Transport, douane et conversion</h3>
      {quote.shops.map((s) => (
        <div key={s.shop_id} className="text-sm border-b border-border/50 pb-2" data-testid={`quote-shop-${s.shop_id}`}>
          <div className="font-medium">{s.shop_name} <span className="text-xs text-muted-foreground">({s.shop_country || "—"})</span></div>
          {s.shop_currency !== cur && (
            <div className="text-xs text-muted-foreground" data-testid={`quote-fx-${s.shop_id}`}>1 {s.shop_currency} = {Number(s.fx_rate).toLocaleString("fr-FR", { maximumFractionDigits: 4 })} {cur} (taux du {s.fx_updated_at ? new Date(s.fx_updated_at).toLocaleDateString("fr-FR") : "jour"})</div>
          )}
          <div className="flex justify-between"><span className="text-muted-foreground">Articles</span><span className="font-mono">{rawMoney(s.subtotal, cur)}</span></div>
          <div className="flex justify-between"><span className="text-muted-foreground">Transport{s.international ? ` international (${Math.round(s.distance_km)} km, ${s.weight_kg} kg)` : ""}</span><span className="font-mono" data-testid={`quote-shipping-${s.shop_id}`}>{rawMoney(s.shipping_buyer, cur)}</span></div>
          {s.customs_fee > 0 && <div className="flex justify-between"><span className="text-muted-foreground">Frais de douane ({s.customs_rate}%)</span><span className="font-mono" data-testid={`quote-customs-${s.shop_id}`}>{rawMoney(s.customs_fee, cur)}</span></div>}
        </div>
      ))}
      {quote.customs > 0 && (
        <div className="space-y-2" data-testid="customs-choice">
          <div className="text-sm font-medium">Paiement des frais de douane ({rawMoney(quote.customs, cur)})</div>
          {[["NOW", "Payer maintenant avec la commande"], ["ON_DELIVERY", "Payer à la livraison"]].map(([v, l]) => (
            <label key={v} className={`flex items-center gap-2 border rounded-lg px-3 py-2 text-sm cursor-pointer transition-colors ${customsMode === v ? "border-primary bg-primary/5" : "border-border"}`}>
              <input type="radio" name="customs" checked={customsMode === v} onChange={() => setCustomsMode(v)} data-testid={`customs-${v.toLowerCase()}`} />{l}
            </label>
          ))}
        </div>
      )}
      <div className="flex justify-between font-semibold pt-1"><span>Total à payer maintenant</span><span className="font-mono" data-testid="checkout-payable">{rawMoney(payable, cur)}</span></div>
      {quote.customs > 0 && customsMode === "ON_DELIVERY" && (
        <div className="flex justify-between text-sm text-amber-700"><span>À payer à la livraison (douane)</span><span className="font-mono" data-testid="checkout-due-delivery">{rawMoney(quote.customs, cur)}</span></div>
      )}
    </div>
  );
}

const STATIC_CONTENT = {
  faq: { title: "FAQ", body: "Comment créer un compte ? Cliquez sur « Créer un compte ». Comment vendre ? Créez un compte commerçant, vérifiez votre identité (KYC), créez votre boutique et soumettez-la à validation. Comment fonctionnent les recettes ? Selon votre type de client (Partenaire, Professionnel, Entreprise), chaque achat peut générer des recettes. Les articles en promotion sont vendus au prix promo et ne génèrent pas de bonus." },
  contact: { title: "Contact", body: "Pour toute question : support@afrimarket.demo. Ceci est une démonstration ; les coordonnées sont fictives." },
  terms: { title: "Conditions générales d’utilisation et de vente",
    body: `Dernière mise à jour : 25 octobre 2026

1. Objet et acceptation
AfriMarket est une place de marché en ligne qui permet aux utilisateurs de découvrir des boutiques, de commander des produits et, sous réserve d’acceptation, de proposer des produits à la vente. En créant un compte ou en utilisant le site, vous acceptez les présentes conditions. Les règles impératives de protection des consommateurs applicables dans votre pays restent pleinement applicables.

2. Rôle de la plateforme
Sauf indication contraire lors d’une commande, le vendeur identifié sur la fiche produit est le vendeur du produit et reste responsable de sa description, de sa disponibilité, de son emballage, de sa conformité et de l’exécution de la vente. AfriMarket fournit des outils de mise en relation, de commande, de paiement ou de suivi selon les services disponibles ; elle n’est pas le fabricant ni le vendeur des produits proposés par les boutiques tierces. Les informations de la commande précisent les parties à la vente et les éventuels services fournis par AfriMarket.

3. Compte et sécurité
Vous devez fournir des informations exactes et à jour, protéger vos identifiants et nous signaler toute utilisation non autorisée. Vous êtes responsable des opérations réalisées depuis votre compte, sous réserve des règles légales applicables. Un compte est personnel ; les comptes marchands doivent être créés par une personne habilitée à engager l’activité concernée. AfriMarket peut demander des vérifications raisonnables, notamment d’identité ou d’activité, avant d’activer certaines fonctions.

4. Commandes, prix et paiement
Les prix, la devise, les frais de livraison, taxes ou droits éventuels et le total estimé sont affichés avant validation de la commande, dans la mesure où ces montants sont connus. Le client vérifie sa commande avant de la confirmer. Une commande n’est acceptée qu’après la confirmation affichée par le site ou le vendeur. Le paiement est traité par le moyen proposé au moment de l’achat ; l’utilisation d’un prestataire de paiement peut être soumise à ses propres conditions. Ne communiquez jamais votre code secret Mobile Money ou mot de passe au vendeur ou au support. Les frais douaniers et taxes à l’importation, lorsqu’ils s’appliquent, sont à la charge de la partie indiquée au paiement et conformément au droit applicable.

5. Livraison, réclamations et retours
Les délais et modalités de livraison sont ceux indiqués lors de la commande et peuvent varier selon le pays, le transporteur et les circonstances. Le client doit fournir une adresse et des coordonnées exactes. En cas de retard, colis manquant, produit endommagé, non conforme ou différent de la commande, contactez le vendeur via les outils de la plateforme et conservez les justificatifs. Les retours, annulations, remboursements et garanties sont soumis aux informations présentées avant l’achat et aux droits impératifs du consommateur de son pays ; rien dans ces conditions ne supprime ces droits.

6. Règles applicables aux vendeurs
Le vendeur doit fournir des descriptions, prix, stocks et informations exacts, respecter les lois et obligations fiscales applicables, livrer les produits commandés et traiter les réclamations conformément au droit applicable. Il garantit disposer des droits nécessaires pour vendre les produits et ne pas proposer d’articles interdits, contrefaits, dangereux ou soumis à restriction sans autorisation. AfriMarket peut modérer une annonce, suspendre une boutique ou limiter un compte en cas de risque, de fraude, de violation de ces conditions ou d’obligation légale ; lorsque cela est approprié, le vendeur peut demander un réexamen.

7. Usages interdits
Il est interdit d’utiliser le site pour frauder, usurper une identité, contourner un paiement, publier un contenu illicite ou trompeur, porter atteinte aux droits d’autrui, perturber le service ou collecter les données d’autres utilisateurs sans autorisation. Les produits et activités interdits par la loi applicable ne peuvent pas être proposés ou achetés.

8. Disponibilité et responsabilité
AfriMarket cherche à assurer le bon fonctionnement du service, sans garantir une disponibilité continue ni l’absence d’erreurs. La plateforme peut être temporairement interrompue pour maintenance, sécurité ou raison technique. Dans la mesure permise par la loi, AfriMarket n’est pas responsable des actes ou omissions indépendants des vendeurs, transporteurs ou prestataires de paiement ; cette clause ne limite pas les responsabilités qui ne peuvent légalement être exclues, notamment en cas de faute, de dommage corporel ou de droits impératifs du consommateur.

9. Données personnelles et propriété intellectuelle
Les données sont traitées conformément à la Politique de confidentialité accessible sur le site. Les contenus et éléments de la plateforme sont protégés par les droits applicables. En publiant une annonce, le vendeur autorise AfriMarket à afficher et promouvoir le contenu dans le cadre du fonctionnement du service, sans transfert de propriété intellectuelle.

10. Réclamations, suspension et modification
Pour toute question ou réclamation, utilisez les coordonnées de contact publiées sur le site et indiquez la référence de commande si nécessaire. AfriMarket peut mettre à jour ces conditions pour refléter l’évolution du service ou du droit. La version applicable est celle présentée au moment de l’utilisation ou de la commande, sous réserve des règles de notification imposées par la loi. Les dispositions invalides sont écartées dans la seule mesure nécessaire, sans affecter les autres.

11. Droit applicable
Les présentes conditions sont soumises aux lois applicables dans le pays concerné, sans priver les consommateurs des protections impératives dont ils bénéficient. Les parties peuvent rechercher une solution amiable avant de saisir les autorités ou tribunaux compétents selon les règles applicables.` },
  merchant_terms: { title: "Conditions commerçant", body: `Dernière mise à jour : 26 octobre 2026

Ces conditions complètent les conditions générales AfriMarket. Le vendeur confirme être habilité à exercer son activité et s’engage à fournir des informations exactes sur son identité, ses boutiques, ses produits, ses prix et ses stocks. Il doit respecter les lois applicables, obtenir les autorisations professionnelles et fiscales nécessaires et ne proposer aucun produit illicite, contrefait, dangereux ou soumis à restriction sans autorisation.

Le commerçant honore les commandes acceptées, respecte les délais de préparation et de livraison annoncés, répond aux clients et traite les réclamations, retours, garanties et remboursements selon les règles impératives applicables. Il ne demande pas au client de contourner les paiements proposés sur la plateforme. Les commissions, frais, versements et réserves applicables sont ceux affichés par AfriMarket.

Un même profil commerçant peut gérer plusieurs boutiques. Chaque boutique doit avoir un nom et des informations propres. Le profil commerçant partage l’identité et les identifiants du compte client associé ; le commerçant reste responsable de l’utilisation de son compte et des activités de ses boutiques.

Les données des clients ne peuvent être utilisées que pour traiter les commandes et respecter les obligations légales. AfriMarket peut demander des justificatifs, modérer les annonces ou suspendre une boutique en cas de risque, de fraude, de violation des conditions ou d’obligation légale ; un réexamen peut être demandé lorsque cela est permis. Le commerçant demeure responsable de ses produits, ventes, obligations fiscales et professionnelles. Les protections légales impératives prévalent sur toute clause contraire.` },
  privacy: { title: "Politique de confidentialité", body: "Vos données sont utilisées uniquement pour le fonctionnement de la démonstration. Les documents d'identité (KYC) sont protégés et accessibles uniquement aux administrateurs autorisés." },
  mentions: { title: "Mentions légales", body: "AfriMarket — plateforme de démonstration. Éditeur, hébergeur et informations légales à compléter." },
};

export function StaticPage({ kind }) {
  const [c, setC] = useState(STATIC_CONTENT[kind]);
  useEffect(() => {
    let alive = true;
    api.get("/legal").then((r) => {
      const item = r.data?.content?.[kind];
      if (alive && item) setC(item);
    }).catch(() => {});
    return () => { alive = false; };
  }, [kind]);
  return (
    <div className="max-w-3xl mx-auto px-4 py-12" data-testid={`static-page-${kind}`}>
      <h1 className="text-3xl font-display font-extrabold mb-4" data-testid={`static-title-${kind}`}>{c.title}</h1>
      <p className="text-muted-foreground leading-relaxed whitespace-pre-line" data-testid={`static-body-${kind}`}>{c.body}</p>
    </div>
  );
}
