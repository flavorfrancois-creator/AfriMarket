# AUDIT_REPORT : état de l'existant (phases 1 à 3, lecture seule)

Aucun code n'a été modifié pour cet audit. Seuls ces documents ont été ajoutés. Les points marqués « à confirmer » n'ont pas été vérifiés par exécution.

## 1. Architecture actuelle
- **Backend** : FastAPI + MongoDB (Motor), `backend/server.py` monolithique (5 698 lignes, ~430 routes) + modules périphériques (`rbac`, `security`, `business`, `finance`, `ledger`, `payapis`, `logistics`, `live*`, `sourcing_*`, `pricing_*`, `fx*`, `wallet_topup`, `messaging`, `emailer`, `sms_relay`, `storage`, `supplier_import`).
- **Frontend** : React 19 (CRA/craco), Tailwind + composants `ui/` (shadcn), i18n maison (`lib/i18n.js`), 4 espaces : public, client (`/account`), vendeur (`/merchant`), admin (`/admin`), partenaire logistique (`/partner`), plus Live Shopping.
- **Déploiement** : Docker (`docker-compose.yml`, nginx qui relaie `/api/`), Coolify en production.
- **Base** : ~35 collections utilisées depuis `server.py` (users, shops, products, orders, wallet_transactions, withdrawal_requests, payouts, audit_logs, login_journal, login_attempts, otp_challenges, platform_settings, approval_requests…) + collections des modules (ledger_entries, pricing_configs, fx_rates, wallet_topups, pay_apis…).
- **Tests** : 128 tests backend (pytest + mongomock), centrés sur les modules récents. Aucun test automatisé du frontend ni de `server.py` en dehors des modules sourcing/geo/wallet. Pas de CI GitHub.

## 2. Authentification, rôles, permissions (existant)
- JWT HS256 (7 jours) en en-tête Bearer ou cookie, `token_version` pour révoquer les sessions, profils multiples (`profiles`) avec changement de profil actif.
- 2FA par code (e-mail/SMS), portée et canaux réglables dans `platform_settings`. Pas de TOTP/application d'authentification.
- Blocage des tentatives de connexion (`login_attempts`), journal des connexions (`login_journal`).
- RBAC : 7 rôles staff, **12 modules** cochables (`overview, shops, products, orders, users, finance, moderation, settings, reporting, audit, admins, live`), délégation temporaire (fenêtre début/fin), statut de compte, double validation (`approval_requests`) pour actions sensibles.
- Appliqué côté backend via `require_module(...)`, `require_super()`, `require_admin_level()`.

## 3. Points forts à préserver
- Permissions réellement appliquées côté API ; délégation temporaire ; double validation ; journal d'audit ; blocage de connexion.
- Ledger idempotent pour les flux d'approvisionnement ; rechargement par webhook signé ; synchro des taux ; multi-pays/multi-devises (pays, devises, API de paiement par pays).
- Identité visuelle définie (`design_guidelines.json` : orange #E85D04, Outfit / Plus Jakarta Sans, mode clair/sombre).

## 4. Problèmes constatés
Voir `SECURITY_AUDIT.md`, `DATABASE_REVIEW.md`, `API_REVIEW.md` pour le détail. Les plus importants :
1. **P0** CORS `allow_origins=["*"]` (credentials désactivés, donc limité, mais ouvert) ; jeton de 7 jours sans refresh ni révocation fine par appareil ; pas de limitation de débit hors connexion.
2. **P0** Une partie des mouvements financiers historiques écrit directement dans `wallet_transactions` (8 appels dans `server.py`) hors du ledger idempotent : risque de double écriture et pas de rapprochement.
3. **P1** `server.py` monolithique de ~5 700 lignes : difficile à tester, à revoir et à sécuriser.
4. **P1** Pas de modèle de permission par action (consultation/création/modification/suppression/validation/rejet/export) : le RBAC est par module seulement.
5. **P1** Pas d'isolation multi-entreprise/multi-agence ; seule la boutique et le pays existent.
6. **P2** Peu d'index déclarés dans `server.py` (17 `create_index` pour ~35 collections), pagination hétérogène (à confirmer route par route).
7. **P2** Rôles métier absents : Support client, Logistique/Entrepôt (partiel via `Partner`), Marketing, Légal, DevOps, Affilié (partiel via parrainage).

## 5. Architecture recommandée
Voir `TARGET_ARCHITECTURE.md`. Principe : évolution par modules, sans réécriture ; extraction progressive de `server.py` en routeurs ; RBAC par action configurable en base ; aucune table dupliquée.
