# Approvisionnement multi-boutiques (D1–D9)

Tous les endpoints sont préfixés `/api`. Les modules sont des `APIRouter` ajoutés à `server.py`.
Les index sont créés au démarrage (`setup_*`), sans migration destructive : tout est additif.

## Modules backend

| Module | Rôle |
|---|---|
| `geo_rules.py` | Provenance local / externe / international, cohérente avec pays et ville de la boutique |
| `sourcing_points.py` | Profil commercial (`sales_profile` INDEPENDENT / DEPENDENT sur `MERCHANT`), points de vente dédupliqués |
| `geo.py` | Géocodage Nominatim, routage OSRM, limite de 40 requêtes / 60 s / utilisateur |
| `product_matching.py`, `sourcing_offers.py` | Offres fournisseur et rapprochement vérifiable |
| `pricing_rules.py` (pur), `pricing_admin.py` | Moteur de frais, configuration, taux de change, zones à risque |
| `sourcing_optimizer.py` (pur), `sourcing_search.py` | Recherche et plans d'approvisionnement |
| `ledger.py` | Grand livre append-only et idempotent |
| `sourcing_orders.py` | Espace de travail, statuts, changements de prix, transfert |
| `sourcing_cancellation.py` | Annulation complète avec pénalités |
| `admin_alerts.py`, `sourcing_admin.py` | Alertes, litiges, vues admin, contrôle financier |

## Collections

`sale_points`, `product_offers`, `product_matches`, `offer_price_history`, `pricing_configs` (versionnées par pays),
`fx_rates` (append-only, avec source et date), `risk_zones`, `risk_reports`, `sourcing_searches` (TTL), `sourcing_plans`,
`sourcing_orders` (index unique `order_id`), `sourcing_items`, `price_changes`, `sourcing_order_events` (append-only),
`ledger_entries` (index unique `idempotency_key`), `admin_alerts` (index unique sparse `open_key`).
Le portefeuille reste `wallet_transactions` ; chaque écriture du grand livre y référence `ledger_id`.

## API

- Profil et points de vente : `GET/PUT /seller/profile`, `GET /admin/sellers`, `POST/GET /sale-points`, `GET/PUT /sale-points/{id}`.
- Carte : `GET /geocode`, `GET /reverse`, `POST /route`.
- Offres : `POST/GET /offers`, `PUT /offers/{id}`, `GET /offers/{id}/history`, `GET /offers/{id}/suggestions`,
  `POST /offers/{id}/matches`, `GET /products/{id}/offers`.
- Tarification (admin) : `GET /admin/pricing/configs`, `PUT /admin/pricing/configs/{pays}`, `POST/GET /admin/fx-rates`,
  `POST/GET /admin/risk-zones`, `PUT /admin/risk-zones/{id}`, `GET /admin/risk-reports`,
  `POST /admin/risk-reports/{id}/review`. Signalement : `POST /risk-reports`. Devis : `POST /pricing/quote`.
- Recherche : `POST /sourcing/search`, `POST/GET /sourcing/plans`, `GET /sourcing/plans/{id}`.
- Espace commercial dépendant : `POST/GET /sourcing-orders`, `GET /sourcing-orders/{id}`, actions
  `/sourcing-orders/{so}/items/{item}/{report-price|purchase|unavailable|transfer|cancel}`,
  puis `POST /sourcing-orders/{so}/start-delivery` (tous les articles actifs achetés) et `POST /sourcing-orders/{so}/complete-delivery`.
  Le démarrage de la livraison passe la commande d'origine en `EXPEDIEE` et bloque l'annulation ; la livraison la passe en `LIVREE`.
  Le client est notifié (`DELIVERY_STARTED`, `DELIVERED`, `ORDER_MODIFIED` lors d'un changement de boutique).
- Client : `GET /sourcing-orders-mine`, `POST /price-changes/{id}/respond`, `GET /ledger/mine`,
  `GET /sourcing-orders-mine/{id}/cancellation-preview`, `POST /sourcing-orders-mine/{id}/cancel`.
- Litige : `POST /sourcing-orders/{id}/dispute` (client ou commercial concerné).
- Admin : `GET /admin/ledger`, `GET /admin/sourcing-cancellations`, `POST /admin/sourcing-cancellations/{id}/resume`,
  `GET /admin/sourcing/orders[/{id}]`, `GET /admin/sourcing/refunds`, `GET /admin/alerts`,
  `POST /admin/alerts/{id}/resolve`, `POST /admin/sourcing/reconcile`.

## Permissions

- Commerçant dépendant (`require_sales_profile("DEPENDENT")`) : recherche, plans, espace de travail. Il ne voit que ses commandes (404 sinon).
- Client : ne répond qu'à ses propres changements de prix et annulations.
- Admin : module RBAC `orders` pour les vues d'approvisionnement ; tarification via le module correspondant. Les signalements
  de zones ne modifient jamais les coefficients sans validation admin.

## Règles de calcul

- Frais de déplacement = distance routière × tarif de base × coef. horaire × coef. de risque × coef. de charge.
  Périodes horaires configurables (y compris à cheval sur minuit). Un segment répété n'est facturé qu'une fois ;
  les segments d'approvisionnement (`SUPPLY`) sont distincts du segment de livraison (`DELIVERY`).
- Charge : bandes de poids et de volume ; poids et dimensions absents → coefficient par défaut de l'admin (scénario 10).
- Frais d'opération = montant éligible × % + marge fixe, borné par min et max, par pays.
- Frais d'import = `import_fee_pct` sur la part importée.
- Devises : aucune conversion implicite. Un taux enregistré (avec source et date) est obligatoire, sinon `rules_missing`
  et les retenues valent 0. La configuration utilisée est copiée (`finance.config_snapshot`) à la création de l'espace de travail.
- Changement de prix : hausse → article en attente d'approbation, seule la différence est débitée ;
  solde insuffisant → `AWAITING_FUNDS` ; refus → article annulé et remboursé ; baisse → remboursement automatique de la différence.
- Annulation complète : remboursement brut, puis retenue pénalité de livraison (`delivery_fee_pct`) et frais d'opération
  (si `keep_operation_fee`), plafonnés pour que le remboursement ne soit jamais négatif. Les montants affichés doivent
  correspondre (`expected_refund`, sinon 409). Statuts : `CANCELLATION_PENDING` → `REFUND_PENDING` → `REFUNDED`.

## Algorithme d'approvisionnement

1. Candidats : offres confirmées du commerçant, stock suffisant, devise convertible.
2. Distances estimées (vol d'oiseau × 1,4), puis vrais itinéraires OSRM pour les 5 meilleures solutions.
3. Une boutique couvrant tout est évaluée comme solution ; sinon combinaisons de boutiques (exhaustif jusqu'à un seuil,
   glouton au-delà, taille bornée). Un coût par arrêt décourage les boutiques superflues.
4. Classement sur le coût global (achats + déplacement + livraison), jamais sur le prix seul ou la distance seule.
   Les résultats sont mis en cache (TTL) ; le plan est refusé si un prix a changé depuis la recherche.

## Idempotence et sécurité financière

- Pas de replica set : chaque opération sensible utilise un `update_one` atomique (contrôle de `modified_count`)
  et/ou un index unique (`DuplicateKeyError`).
- Chaque écriture du grand livre a une clé d'idempotence ; une reprise après crash répare l'effet portefeuille manquant.
- Les anciennes écritures ne sont jamais modifiées. Contrôle : `POST /admin/sourcing/reconcile`.
- Le contrôle de solde et le débit sont protégés par un verrou à bail stocké dans MongoDB (`user_locks`, expire après 30 s),
  valable avec plusieurs processus. L'effet portefeuille porte `ledger_id` (index unique partiel) dès son insertion.
- Contrôle financier : lancé toutes les `RECONCILE_INTERVAL_S` secondes (3600 par défaut) et à la demande ; les opérations de moins de
  5 minutes sont ignorées (elles peuvent être en cours).
- Stock : le stock catalogue d'une ligne annulée (article ou commande complète) est restitué une seule fois (`stock_restored`).
- Recharge du portefeuille : l'application n'a pas de passerelle de paiement réelle ; aucun crédit libre n'est possible. À brancher
  sur le fournisseur de paiement choisi.

## Alertes

`REFUND_PROBLEM`, `FINANCIAL_ANOMALY`, `DISPUTE`, `SOURCING_PROBLEM` : une seule alerte ouverte par problème, notification aux admins.

## Tests

`cd backend && python -m pytest test_geo.py test_sourcing_d1.py test_sourcing_d3.py test_pricing_d4.py test_sourcing_d5.py test_sourcing_d6.py test_sourcing_d7.py test_sourcing_d8.py test_sourcing_d9.py -q`

Couverture des scénarios : 1–3 `test_sourcing_d5`, 4–6 `test_sourcing_d6`, 7 `test_sourcing_d7`,
8 et 10 `test_pricing_d4`, 9 `test_sourcing_d9`.

## Synchronisation automatique des taux de change

`backend/fx_sync.py` : une boucle (`FX_SYNC_INTERVAL_S`, défaut 3600 s) lit les taux en ligne (`FX_API_URL`, via `fx.get_rates`) et ajoute à `fx_rates` des paires `USD/<devise>` (`source = AUTO:<hôte>`, `as_of`, `auto: true`). Une écriture n'a lieu que si le taux a changé (> 0,01 %) ou a plus de 24 h. Un taux saisi manuellement depuis moins de `FX_MANUAL_HOLD_H` (24 h) n'est pas écrasé. Les paires croisées (ex. EUR→XOF) sont triangulées par USD dans `pricing_admin.convert_amount`, avec la date la plus ancienne. En cas d'échec : derniers taux conservés et alerte admin `FINANCIAL_ANOMALY` (une seule tant qu'elle est ouverte).
API (module `finance`) : `POST /api/admin/fx-rates/sync`, `GET /api/admin/fx-rates/status`.

Paramètres Monity World par pays : à venir (tableau de bord admin), non implémentés.

## Rechargement du portefeuille (Monity World)

`backend/wallet_topup.py` + `frontend/src/components/WalletTopup.jsx` (page Portefeuille du client, onglet « Rechargements » de l'admin).
- Paramètres par pays : API de paiement du pays (fournisseur `MONITY_WORLD`, type PAYMENT/BOTH) ; `merchant_id` = code du lien e-commerce (ex. `ECM…`), `api_url` = origine (défaut `https://monityworld.win`).
- Flux : `POST /api/wallet/topups` crée la demande → le client paie dans la fenêtre Monity World → le résultat `monity:result` est envoyé à `POST /api/wallet/topups/{id}/result`.
- **Ce résultat n'est qu'une déclaration** (falsifiable côté navigateur) : il ne crédite jamais. Le crédit se fait seulement via `verify_with_provider` (à brancher sur la vérification de statut Monity World, non documentée à ce jour) ou par confirmation d'un admin finance (`POST /api/admin/wallet-topups/{id}/confirm`). Crédit idempotent (`ledger` clé `topup:<id>`) ; un identifiant de transaction ne sert qu'une fois.

### Webhook Monity World
URL à renseigner chez Monity World : `https://<domaine>/api/payments/monity/webhook` (ex. `https://africashop.win/api/payments/monity/webhook`), une seule pour tous les pays. Corps JSON : `{status: "succeeded"|"failed", transaction_id, amount, currency, order_ref: "TOPUP-…", reason}`. Signature : HMAC-SHA256 hexadécimal du corps brut avec la clé secrète de l'API de paiement du pays, dans l'en-tête `X-Monity-Signature` (nom modifiable via `MONITY_SIGNATURE_HEADER`). Le crédit n'a lieu que si la signature, le montant, la devise et la référence correspondent ; il est idempotent. Format confirmé par Monity World (champs `event`, `link_code`, `created_at` aussi présents ; `transaction_id` absent en cas d'échec). Le secret `whsec_…` est propre à chaque lien : le saisir comme clé secrète de l'API de paiement du pays. L'URL doit être publique. **Le webhook n'est envoyé qu'une fois, sans nouvel essai** : un webhook perdu se règle dans l'onglet « Rechargements » (confirmation admin avec l'identifiant de transaction vérifié chez Monity World). Un « échec » déclaré par le navigateur ne ferme jamais un rechargement ; seul le webhook signé le fait.
