# DASHBOARD_COMPARISON : 20 espaces de référence vs existant

Catégories : A = développée et fonctionnelle ; B = développée mais incomplète ; C = existante, à améliorer ; D = absente ; E = inadaptée/redondante.
Priorité P0 à P3, difficulté : F (facile), M (moyenne), E (élevée).

| # | Dashboard | Existant (espace / rôle / pages) | Catégorie | Manques principaux | Prio | Diff. |
|---|---|---|---|---|---|---|
| 1 | Super Admin | `/admin` rôle SUPER_ADMIN : tous les modules, gestionnaires (`/admin/staff`), sécurité, paramétrage global, journal | A/C | Pas de gestion des rôles personnalisables en base, pas d'historique des changements de permissions, pas de MFA TOTP | P1 | M |
| 2 | Admin | `/admin` rôle ADMIN : tout sauf `admins`, validations (`/admin/approvals`) | A | Permissions par action | P2 | M |
| 3 | Management | Statistiques + Reporting ventes (`/admin/statistics`, `/admin/reporting`) | B | Pas de vue direction dédiée (KPI consolidés par pays/boutique, objectifs) | P2 | M |
| 4 | Employee | Rôles PRODUCT_MANAGER, ORDER_MANAGER, SHOP_ADMIN via cases à cocher | B | Pas de tâches, planning, présence ; menus restreints par module seulement | P3 | M |
| 5 | Branch / Agence | Réseau logistique (`/admin/logistics`), points relais (`/partner/relay-points`) | B | Pas d'entité « agence » avec ses employés et ses données cloisonnées | P2 | E |
| 6 | Supplier | Import fournisseur (`supplier_import`), offres de sourcing (`/merchant/offers`) | B | Pas d'espace fournisseur dédié (catalogue, commandes d'achat, paiements) | P2 | E |
| 7 | Logistics | `/partner` (colis, points relais, messages), transporteurs, tarification et zones | B | Suivi de tournée, preuve de livraison, incidents ; routes déjà présentes pour le cycle de livraison sourcing | P2 | M |
| 8 | Warehouse | Stock vendeur (`/merchant/stock`, `inventory_movements`) | B | Pas d'entrepôt multi-site, réception/inventaire/emplacements | P3 | E |
| 9 | Customer Support | `ORDER_MANAGER` « Commandes / SAV » ; signalements, messages partenaire | B | Pas de tickets, SLA, file d'attente, réponses types | P2 | M |
| 10 | Moderator | `/admin/reviews`, `/admin/reports`, modération produits, Live admin | A | Historique de décisions et motifs normalisés | P3 | F |
| 11 | Seller / Merchant | `/merchant` : produits, lives, commandes, clients, stock, stats, fidélité, promos, offres du jour, sourcing | A/C | Multi-boutiques par vendeur (à confirmer), rôles d'équipe boutique | P2 | M |
| 12 | Customer | `/account` : commandes, favoris, portefeuille (+ rechargement), retraits, parrainage, sécurité | A | Suivi unifié des commandes d'approvisionnement : fait ; centre de notifications dédié | P3 | F |
| 13 | Finance | `/admin/withdrawals`, `payouts`, `earnings`, `countries`, rechargements, tarification, taux de change | A/C | Écritures historiques hors ledger (P0), pas de clôture périodique | P0 | M |
| 14 | Accounting | `ACCOUNTANT`, dépenses (`expenses`), TVA/douane (`tax_rules`, `customs_rules`) | B | Plan comptable, exports comptables, rapprochement bancaire | P2 | E |
| 15 | Marketing | Promotions, offres du jour, fidélité côté vendeur ; e-mails (`CommSettings`) | B | Pas d'espace marketing plateforme (campagnes, segments, bannières) | P3 | M |
| 16 | Analytics | `/admin/statistics`, reporting, stats vendeur | C | Graphiques peu configurables, pas d'export planifié | P2 | M |
| 17 | Security | `/admin/security`, journal connexions, audit | B | Pas d'incidents, détection d'anomalies, sessions actives, révocation par appareil | P0 | M |
| 18 | Technical / DevOps | Cron (`cron_runs`), boucles de fond (FX, rapprochement), export d'app | D | Santé du système, files, sauvegardes, versions, statut des webhooks | P2 | M |
| 19 | Legal & Compliance | Suppressions de comptes, consentements visiteurs, CGU, KYC marchands | B | Registre RGPD, conservation, demandes d'accès/export, revues KYC | P2 | M |
| 20 | Affiliate / Partner | Parrainage (`referrals`), invitation partenaire, `/partner` | B | Liens/commissions d'affilié, relevés, paiements | P3 | M |

## Menus et boutons (existant, admin)
Le menu admin compte 26 entrées filtrées par permission côté frontend (`can(...)`) et par `require_module` côté API. Incohérences à corriger : menus de même nom pour des rôles différents (« Statistiques » et « Reporting ventes » se recoupent, E), « Demander une boutique » visible seulement pour ADMIN. Les boutons des pages de sourcing, de rechargement et de tarification sont reliés à des routes testées ; les autres pages admin n'ont pas de tests automatisés (à confirmer manuellement).
