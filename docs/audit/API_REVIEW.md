# API_REVIEW

- **Volume** : ~430 routes dans `server.py` et modules. Préfixe `/api`. Authentification par `get_current_user`, autorisation par `require_module`/`require_super`/`require_roles`.
- **Cohérence** : erreurs HTTP avec `detail` en français ; réponses JSON enveloppées (`{"orders": [...]}`) ; pagination et filtres hétérogènes selon les routes (à uniformiser : `page`, `limit`, `q`, tri).
- **Autorisation** : à auditer route par route avec une matrice rôle × route (étape 4). Les routes récentes (sourcing, pricing, wallet_topup) sont couvertes par des tests ; les routes historiques de `server.py` ne le sont pas.
- **Webhooks** : `POST /api/payments/monity/webhook` (signature HMAC) ; pas de limitation de débit.
- **Documentation** : OpenAPI automatique de FastAPI disponible ; à publier sous accès restreint en production.
- **Compatibilité mobile** : routes sans état avec jeton Bearer ; ne pas casser les contrats existants (versionner `/api/v2` pour toute rupture).
- **Dette** : `server.py` de 5 698 lignes ; extraction en routeurs sans changer les URL.
