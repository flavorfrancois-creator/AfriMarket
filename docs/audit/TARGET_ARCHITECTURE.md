# TARGET_ARCHITECTURE : évolution, pas reconstruction

## Principes
1. Garder FastAPI, MongoDB, React, les URL et les données actuelles. Aucune migration destructive.
2. Extraire `server.py` par domaine en routeurs (`auth`, `users`, `shops`, `products`, `orders`, `finance`, `admin`, …), un domaine à la fois, tests avant/après.
3. Tout mouvement d'argent passe par `ledger` (idempotent) ; aucun écrasement de solde.

## RBAC cible
- Collections : `roles` (rôles système + personnalisés), `permissions` (module, menu, action), `role_permissions`, `user_roles` (multi-rôles, portée), `user_scopes` (entreprise, boutique, agence, pays), `access_grants` (accès temporaires avec début/fin), `permission_history` (audit des changements).
- Actions : `view, create, update, delete, approve, reject, export, admin`. Les 12 modules actuels et les rôles par défaut (`DEFAULT_ROLE_PERMISSIONS`) sont convertis en données initiales : même comportement au premier jour.
- Application côté backend par une dépendance unique `require(module, action, scope)` qui remplace progressivement `require_module`. Un champ `permissions` déjà présent sur `users` est lu en repli : compatibilité ascendante.
- Filtres de portée appliqués dans les requêtes (pays/boutique/agence), pas dans l'interface.

## Entités multi-niveaux
`company → shops / agencies → users`, avec `country` et `currency` déjà présents. Ajout de `company_id`/`agency_id` optionnels (nullable) sur les documents existants, rempli progressivement.

## Menus et tableaux de bord
- Un registre de menus côté backend (`/api/me/navigation`) renvoie les menus autorisés pour l'utilisateur ; le frontend l'affiche. Plus de logique `can(...)` dupliquée.
- Chaque dashboard = un jeu de widgets (cartes KPI, graphiques, tableaux filtrés) réutilisant l'API existante. Le **thème visuel** est indépendant du dashboard : préférence utilisateur (`ui_preferences.dashboard_theme`), choisie par chaque administrateur.

## Transverses
Notifications (collection `notifications` existante) centralisées ; paiements (`payapis`, `wallet_topup`, ledger) ; documents (`storage`) ; journal/audit (`audit_logs`) ; reporting (agrégations Mongo + exports).
