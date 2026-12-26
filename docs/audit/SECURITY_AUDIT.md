# SECURITY_AUDIT

Méthode : lecture de `security.py`, `rbac.py`, `server.py` (auth, upload, CORS). Aucun test d'intrusion exécuté.

| # | Constat | Gravité | Recommandation |
|---|---|---|---|
| 1 | CORS `allow_origins=["*"]`, `allow_credentials=False` | P1 | Limiter aux origines de `CORS_ORIGINS` (déjà défini dans docker-compose) |
| 2 | Jeton d'accès de 7 jours, pas de refresh, révocation globale seulement (`token_version`) | P0 | Jeton court (15-30 min) + refresh en cookie httpOnly, table de sessions par appareil |
| 3 | Jeton accepté en en-tête ou cookie : si cookie, il faut une protection CSRF | P1 | Double-submit ou SameSite strict si cookie utilisé pour l'authentification ; sinon Bearer seul |
| 4 | Limitation de débit uniquement sur la connexion | P1 | Limiteur par IP/utilisateur sur routes sensibles (OTP, reset, webhook, upload) |
| 5 | 2FA par code e-mail/SMS uniquement ; désactivation globale si l'envoi échoue (`two_factor_delivery_disabled`) | P1 | Ajouter TOTP, ne jamais désactiver la 2FA silencieusement pour les rôles staff |
| 6 | Compte administrateur de démonstration documenté (`admin@example.com`) | P0 | Forcer le changement du mot de passe au premier accès en production, supprimer les comptes de démonstration |
| 7 | Écritures wallet directes hors ledger | P0 | Migrer vers `ledger.post` avec clé d'idempotence ; interdire l'écriture directe |
| 8 | Webhook Monity World : signature HMAC vérifiée, montant et devise contrôlés, crédit idempotent | OK | À tester en mode TEST ; ajouter une limitation de débit et un horodatage anti-rejeu si Monity World le fournit |
| 9 | Clés API des moyens de paiement chiffrées (Fernet), masquées en lecture | OK | Prévoir la rotation de `EMAIL_ENCRYPTION_KEY` |
| 10 | Upload d'images : taille limitée à 6 Mo, type vérifié par `content_type` déclaré | P2 | Vérifier le contenu réel (signature), renommer, scanner |
| 11 | Journal d'audit sans protection contre la modification (même base) | P2 | Envoi vers un stockage en ajout seul, chaînage de hachage |
| 12 | Détection de comportements suspects et gestion des incidents absentes | P2 | Alertes sur connexions inhabituelles, pics de retraits ; registre d'incidents |
| 13 | Sauvegardes : procédure documentée (restauration), pas de planification vérifiée | P1 | Sauvegarde Mongo planifiée et test de restauration |
| 14 | Injections : MongoDB (pas de SQL) ; les entrées sont modélisées par Pydantic. Recherches par expressions régulières à vérifier | P2 | Échapper les saisies utilisées en `$regex` (à confirmer par route) |
| 15 | XSS : React échappe par défaut ; vérifier les usages de `dangerouslySetInnerHTML` | P2 | Revue ciblée |
| 16 | Opérations financières sensibles : double validation existante pour certaines actions | C | Étendre aux retraits élevés, ajustements et confirmations de rechargement |
