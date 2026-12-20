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

## À finaliser (par ordre de priorité)
1. **Frontend** : lancer `yarn install` (le `yarn.lock` a été édité à la main pour leaflet 1.9.4 et react-leaflet 5.0.0) puis un build complet. Corriger les erreurs. Seule une vérification de syntaxe esbuild a été faite.
2. **Sécurité** : lancer secret scanning, revue de code et CodeQL sur la PR #1. Vérifier les vulnérabilités de leaflet et react-leaflet.
3. **Commerçant dépendant sans boutique** : `MerchantLayout` redirige hors de `/merchant/*` les marchands sans boutique approuvée. Autoriser l'accès aux pages d'approvisionnement.
4. **Notifications manquantes** : début et fin de livraison pour les commandes d'approvisionnement, et « modification de commande ».
5. **Portefeuille client** : ajouter un écran de recharge, lié à la notification de fonds insuffisants (`FUNDS_REQUIRED`).
6. **Concurrence** : le contrôle de solde du grand livre utilise un verrou par processus (`ledger.user_lock`). Le rendre sûr en multi-processus.
7. **Limites fonctionnelles** :
   - une offre doit couvrir toute la quantité d'un article ;
   - la recherche n'utilise que les offres confirmées du commerçant ;
   - le stock n'est pas restauré après une annulation ;
   - les zones à risque ne se créent qu'en cercle dans l'interface ;
   - le contrôle financier (`POST /admin/sourcing/reconcile`) est manuel : le planifier.
8. **Production** : héberger Nominatim et OSRM soi-même (les serveurs publics sont limités en débit). Variables : `NOMINATIM_URL`, `OSRM_URL`, `GEO_USER_AGENT`.

## Méthode
Procède par étapes. Après chaque étape : exécute les tests, vérifie les permissions et les interactions avec l'existant, corrige avant de continuer. Mets à jour `docs/SOURCING.md` pour tout changement d'API, de règle ou de paramètre. Une fois terminé, mets à jour la PR #1.
