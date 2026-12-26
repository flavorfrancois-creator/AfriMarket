# IMPLEMENTATION_ROADMAP : modules indépendants, un à la fois

Règle : une étape = une PR, tests avant et après, migration réversible, aucune suppression sans accord.

| Étape | Contenu | Fichiers concernés | Migration | Risques | Tests |
|---|---|---|---|---|---|
| 1 | **Thèmes de tableau de bord sélectionnables** (voir ci-dessous) | `frontend/src/components/DashboardShell.jsx`, `index.css`, nouveau `lib/dashboardThemes.js`, `components/ThemePicker.jsx` ; backend : champ `ui_preferences` dans le profil (`PUT /api/me/preferences`) | Aucune (champ optionnel) | Faible : visuel uniquement | Build frontend ; test API de la préférence |
| 2 | Sécurité P0 rapide : CORS restreint, en-têtes de sécurité, limitation de débit globale, changement forcé du mot de passe de démonstration | `server.py` (middleware), `security.py` | Aucune | Moyen : peut bloquer une origine oubliée | Tests de route + vérification en pré-production |
| 3 | Ledger : migrer les 8 écritures directes du wallet | `server.py`, `ledger.py`, `business.py` | Rattrapage idempotent des anciennes lignes (réversible) | Élevé (argent) : un seul flux à la fois | Tests par flux + rapprochement |
| 4 | RBAC par action et rôles personnalisables | `rbac.py`, nouveau `rbac_admin.py`, `Admin.jsx` (écran des rôles) | Créer les collections et les remplir depuis les rôles actuels | Élevé : n'activer qu'en double lecture d'abord | Matrice de tests rôle × route |
| 5 | Sessions par appareil, jeton court + refresh, TOTP | `security.py`, routes d'auth, `AuthContext.jsx` | Nouvelle collection `sessions` | Élevé (déconnexions) | Tests d'auth, non-régression mobile |
| 6 | Découpage de `server.py` en routeurs | `server.py` → `routers/*.py` | Aucune | Moyen : imports circulaires | Tests existants + tests de route par domaine |
| 7 | Espaces manquants prioritaires : Support, Sécurité/Incidents, DevOps, Légal | Nouveaux modules et pages | Nouvelles collections | Moyen | Tests par module |
| 8 | Entreprises/agences et portées de données | modèles, requêtes | Champs optionnels | Élevé | Tests d'isolation |
| 9 | Retraits Monity World (envoi d'argent) | `payapis`, nouveau module | `withdrawal_requests` existants | Élevé | Test en mode TEST |

## Étape 1 : thèmes de tableau de bord (images fournies)
Chaque administrateur choisit son thème dans « Mon compte » ou dans l'en-tête ; mémorisé dans son profil. 8 images ont été reçues ; 7 sont lisibles (le fichier `.avif` n'a pas pu être lu : renvoyez-le en PNG/JPG si vous le souhaitez).

| Thème | Inspiré de | Caractéristiques |
|---|---|---|
| Violet doux | tableau « Hello, Bogdan » | menu latéral violet, cartes blanches arrondies, anneau et carte du monde |
| Sombre sécurité | tableau « Threat » | fond noir, accents bleu/violet, cartes KPI compactes |
| Verre clair | « Killian Robert » | cartes translucides sur fond flou, accent orange/vert |
| Corail analytique | « Analytics » | menu latéral sombre, grosse carte corail à dégradé |
| Applify | « Applify » | menu latéral clair, accent violet, panneau latéral de rappels |
| Projet vert/bleu/rose | « Cognify » | en-tête à onglets, cartes arrondies, barres hachurées |
| Lavande verre | « Samyak » | dégradé lavande, cartes verre, calendrier |
Thème par défaut : l'identité actuelle (orange, clair/sombre). Les thèmes changent couleurs, rayons, ombres, disposition du menu et densité des cartes ; ils ne changent ni les données ni les permissions. Le menu et les boutons restent ceux de l'utilisateur.

## Décision attendue
Autorisation explicite pour démarrer, en commençant par l'étape 1 (thèmes), puis l'étape 2 (sécurité).

## Statut d'exécution
- Étape 1 (thèmes) : FAIT — `PUT /api/me/preferences`, `lib/dashboardThemes.js`, sélecteur dans l'en-tête.
- Étape 2 (sécurité P0) : FAIT — CORS via `CORS_ORIGINS`, en-têtes de sécurité, limite `RATE_LIMIT_PER_MIN` (défaut 120/min/IP) sur auth/paiements/uploads, avertissement mot de passe admin par défaut.
- Étape 3 (ledger) : FAIT — `add_wallet_tx(..., idem_key=)` + index unique partiel `wallet_transactions.idem_key`; clés sur paiement/marge/bonus/recette de commande, remboursement, reversement vendeur, débit de retrait (les 2 chemins de retrait partagent `withdrawal-debit:<id>` : plus de double débit possible).
- Étape 4 (RBAC) : FAIT en additif — `rbac_ext.py` : actions (view/create/edit/delete/export/validate), rôles personnalisés, historique des permissions, dépendance `require(module, action)`. Les routes existantes n'ont PAS été migrées vers `require` (sans opt-in, comportement inchangé) : à faire route par route.
- Étape 5 (sessions/TOTP) : FAIT sauf refresh — TOTP (RFC 6238, secret chiffré, exigé à la connexion e-mail/mot de passe ; pas à la connexion Google) + sessions par appareil (`sid` dans le JWT, `user_sessions`, liste/révocation dans « Mon compte »). NON fait : JWT court + refresh token (change le contrat web/mobile, à planifier). Les anciens jetons sans `sid` ne sont pas suivis.
- Étape 6 (découpage de `server.py`) : PARTIEL — extraits dans `routers/` : notifications, clients privés, KYC, uploads (URLs identiques, 383 routes avant/après). Le reste dépend d'helpers de `server.py` (`_client_ip`, `_shop_or_404`…) à déplacer d'abord.
- Étape 7 (espaces manquants) : FAIT — Support (tickets), Incidents de sécurité, état du système (page « Support & exploitation »). L'espace Juridique existe déjà (contenus légaux, Module 7).
- Étape 8 (multi-entreprise) : RETIRÉE à la demande de l'utilisateur (non implémentée pour le moment).
- Étape 9 (retraits Monity) : EN SUSPENS à la demande de l'utilisateur (documentation API Monity « envoi d'argent » manquante).
