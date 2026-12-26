# DATABASE_REVIEW (MongoDB)

- **Collections** : ~35 collections dans `server.py` + celles des modules ; nommage cohérent en minuscules avec `_`.
- **Identifiants** : `users` en ObjectId, autres documents en UUID `id` : à garder (déjà géré par `serialize`/`new_id`), à documenter.
- **Index** : seulement 17 `create_index` dans `server.py` pour ~35 collections. À vérifier/ajouter : `orders(shop_id, status, created_at)`, `orders(customer_id)`, `wallet_transactions(user_id, created_at)`, `products(shop_id, status)`, `audit_logs(created_at)`, `notifications(user_id, read, created_at)`. Les modules récents déclarent leurs index.
- **Argent** : deux circuits coexistent : `wallet_transactions` direct (historique) et `ledger_entries` (idempotent). Cible : un seul circuit, le ledger, avec la ligne de portefeuille déduite.
- **Pas de transactions multi-documents** (pas de replica set) : l'idempotence repose sur des claims atomiques et des index uniques. Pour la sécurité financière, envisager un replica set à moyen terme.
- **Données dupliquées** : `fx_rates` est utilisée à deux fins (cache USD par `_id: "USD"` dans `fx.py` et historique daté par paire dans `pricing_admin`/`fx_sync`) : même collection, schémas différents. À séparer (`fx_cache` / `fx_rates`) lors d'une migration réversible.
- **Rétention** : pas de politique visible pour `login_journal`, `audit_logs`, `notifications`. Prévoir TTL ou archivage.
- **Multi-entreprise** : absent (pas de `company_id`).
