# MISSING_FEATURES : fonctionnalités absentes ou incomplètes

## P0
- Passer les écritures d'argent restantes de `server.py` par le ledger idempotent (8 appels directs à `add_wallet_tx`).
- Limitation de débit globale (hors connexion), en-têtes de sécurité, restriction CORS aux origines connues.
- Sessions actives par appareil, révocation ciblée, jeton court + refresh.
- Historique des modifications de permissions (qui, quand, avant/après).

## P1
- RBAC par action : consulter, créer, modifier, supprimer, valider, rejeter, exporter, administrer ; configurable en base.
- Rôles personnalisables et multi-rôles par utilisateur (les profils existent déjà : à réutiliser).
- Restrictions de données (pays, boutique, agence) appliquées dans les requêtes.
- MFA TOTP (application) en plus du code e-mail/SMS.
- Découpage de `server.py` en routeurs par domaine, sans changer les URL.
- Index et pagination uniformes sur les collections volumineuses.

## P2
- Espace Support client (tickets, SLA) ; espace Fournisseur ; espace Légal/Conformité ; espace DevOps (santé, sauvegardes, webhooks).
- Entité Agence/Branche et Entreprise (multi-entreprises).
- Analytics configurable, exports planifiés, clôtures financières.
- Retraits par envoi d'argent Monity World (non faits).
- Sélecteur de thème de tableau de bord (voir `IMPLEMENTATION_ROADMAP.md`, étape 1).

## P3
- Entrepôts multi-sites, marketing plateforme, affiliation complète, tâches/planning employés.
