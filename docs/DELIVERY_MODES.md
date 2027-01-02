# Modes de livraison (produits locaux)

- Modes classiques : Moto → Taxi → Fourgonnette → Camionnette → Pickup → Camion → Camion-benne. Le vendeur coche 1 ou 2 modes **consécutifs** (jamais d'ajout automatique) ; validation côté backend (`backend/delivery_modes.py`).
- Fast Delivery (24 h) : tarif admin par pays, proposé si actif dans le pays.
- UltraFast Delivery : tarif vendeur par produit, facultatif ; sans tarif l'option n'apparaît pas, avec tarif elle est proposée immédiatement.
- Client : les modes classiques s'affichent « Un à trois jours ouvrés » (une ligne par mode sélectionné, avec son tarif) ; aucun nom de véhicule n'est exposé (ids d'options opaques, champs techniques retirés des réponses client).
- Produits internationaux et produits sans configuration : calcul historique inchangé.
- Collections : `delivery_tariffs` (country, mode_id, fee, currency, active, delay_label, conditions), `product_delivery_config` (product_id, modes, ultrafast_fee). Commandes : `delivery_lines` (instantané mode, tarif, devise, pays, délai, date).
- Admin : `/admin/delivery-tariffs`. API : `/api/delivery/options`, `/api/delivery/product/{id}`, `/api/products/{id}/delivery`, `/api/admin/delivery-tariffs/{pays}`.
- Tests : `backend/test_delivery_modes.py` (30 tests).
