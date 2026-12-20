# Prompt à coller dans GitHub Copilot (reprise et finalisation)

Copie tout ce qui suit la ligne `---` dans GitHub Copilot (Chat ou agent), sur la branche `urban-goggles`.

---

Tu reprends le projet AfriMarket (repo `flavorfrancois-creator/AfriMarket`, branche `urban-goggles`, PR #1). Réponds en français, de façon concise.

## Contexte
Marketplace B2C avec approvisionnement multi-boutiques et livraison intelligente, ajoutée de façon additive à l'application existante : FastAPI 0.110 + MongoDB (Motor, sans ORM) et React 19 + Tailwind/shadcn. Rôles existants : CLIENT, MERCHANT, RELAY_MANAGER, CARRIER_AGENT et 7 rôles staff avec RBAC par module. `sales_profile` (INDEPENDENT / DEPENDENT) est porté par MERCHANT. Lis d'abord `docs/SOURCING.md` : modules, collections, API, permissions, règles de calcul, algorithme.

## Déjà fait (D1 à D9, commit `3e7f185`, 102 tests backend verts)
- D1 : profils commerciaux, points de vente dédupliqués, provenance local / externe / international.
- D2 : carte (Leaflet / OSM), géocodage Nominatim, distances routières OSRM.
- D3 : offres fournisseur et rapprochement de produits vérifiable.
- D4 : moteur de frais, tarification par pays, devises avec taux datés, zones à risque et signalements.
- D5 : optimiseur d'approvisionnement multi-boutiques et plans.
- D6 : espace de travail du commercial dépendant, changements de prix, grand livre idempotent.
- D7 : annulation complète avec pénalités configurables.
- D8 : back-office admin, alertes, litiges, contrôle financier.
- D9 : tests du scénario 9 et documentation.

## Règles à respecter
- Ne supprime aucune fonctionnalité existante, ne remplace pas les technologies, évite les doublons.
- Pas de replica set Mongo : l'idempotence passe par des `update_one` atomiques (contrôle de `modified_count`) et des index uniques.
- Ne jamais modifier une écriture financière existante : chaque opération crée une nouvelle écriture (`ledger.post` avec clé d'idempotence).
- Ne jamais mélanger des devises sans taux enregistré (`pricing_admin.convert_amount`).
- Les tests utilisent `mongomock_motor`. Ne modifie pas `addopts` de `pytest.ini` (`-n 2 --dist loadscope`).

## Lancer les tests
```
cd backend
python -m pytest test_geo.py test_sourcing_d*.py test_pricing_d4.py -q -p no:cacheprovider
```
Importer `server` demande : `MONGO_URL`, `DB_NAME`, `JWT_SECRET`, `EMAIL_ENCRYPTION_KEY` (clé Fernet) et `PYTHONPATH=.`.

## Mis à jour depuis (préparation au déploiement)
- Build frontend validé (`yarn build`) ; `yarn.lock` cohérent avec le registre. Parcours complet testé sur une vraie MongoDB 7 (HTTP réel).
- Commerçant dépendant sans boutique : accès aux 4 pages d'approvisionnement.
- Livraison des commandes d'approvisionnement (`start-delivery`, `complete-delivery`) avec notifications ; annulation bloquée ensuite.
- Verrou financier à bail dans MongoDB (multi-processus) ; effet portefeuille unique par écriture (`ledger_id`).
- Contrôle financier planifié (`RECONCILE_INTERVAL_S`) ; stock restitué à l'annulation ; configuration de déploiement et `DEPLOYMENT.md` mis à jour.

## À finaliser (par ordre de priorité)
1. **Recharge du portefeuille** : aucune passerelle de paiement réelle n'existe dans l'application (paiements simulés). Brancher le fournisseur choisi (Monity / Stripe / mobile money) sur un endpoint de recharge qui passe par `ledger.post`. Ne jamais créditer sans paiement confirmé et idempotent.
2. **Sécurité** : lancer secret scanning, revue de code et CodeQL sur la PR #1 ; vérifier les vulnérabilités de leaflet 1.9.4 et react-leaflet 5.0.0.
3. **Build Docker** : `@emergentbase/overlay` et `@emergentbase/visual-edits` sont téléchargés depuis `assets.emergent.sh` ; vérifier que le build Docker du frontend y accède.
4. **Services cartographiques** : héberger Nominatim, OSRM et les tuiles (`NOMINATIM_URL`, `OSRM_URL`, `REACT_APP_TILE_URL`), et renseigner `GEO_USER_AGENT` avec un contact réel.
5. **Configuration admin avant mise en service** : une configuration tarifaire active par pays et les taux de change (`/admin/pricing`), sinon les frais ne sont pas calculés.
6. **Limites fonctionnelles** : une offre doit couvrir toute la quantité d'un article ; la recherche n'utilise que les offres confirmées du commerçant ; les zones à risque ne se créent qu'en cercle dans l'interface.

## Méthode
Procède par étapes. Après chaque étape : exécute les tests, vérifie les permissions et les interactions avec l'existant, corrige avant de continuer. Mets à jour `docs/SOURCING.md` pour tout changement d'API, de règle ou de paramètre. Une fois terminé, mets à jour la PR #1.


## Mise à jour : rechargement Monity World
Fait : flux de rechargement (voir docs/SOURCING.md). Reste : implémenter `wallet_topup.verify_with_provider` avec l'API de statut de Monity World (confirmation automatique), puis les retraits (envoi d'argent).
