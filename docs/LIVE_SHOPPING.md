# Live Shopping & enchères en direct

Module **additif** : aucune table existante n'est modifiée ni supprimée, aucun compte n'est touché.
Les nouvelles données sont dans des collections `live_*` ; les commandes live sont des commandes normales (`source: "LIVE"`).

## Architecture
- Backend : `backend/live.py` (router `/api/live`), module RBAC `live` (admin).
- Temps réel : polling HTTP 1 s (`/api/live/{id}/poll`), état dans MongoDB (compatible 4 workers uvicorn).
- Enchères : validation serveur atomique (`find_one_and_update`), anti-sniping, réserve, achat immédiat, clôture par tâche de fond.
- Commande gagnante : créée impayée, stock réservé, délai de paiement ; paiement via `/api/live/orders/{id}/pay` ; expiration automatique (stock restitué).
- Vidéo : LiveKit (WebRTC).

## Configuration LiveKit (obligatoire pour la vidéo)
1. Créer un projet sur https://cloud.livekit.io (offre gratuite) ou auto-héberger LiveKit.
2. Dans Coolify > api > Environment Variables :
   - `LIVEKIT_URL` = `wss://<projet>.livekit.cloud`
   - `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`
3. Redeploy.

## Utilisation
- Client : menu **LIVE SHOPPING** (`/live`), salle `/live/:id`, historique `Mon compte > Mes enchères live`.
- Commerçant : **Mes lives** (créer, articles du jour, statistiques) puis « DÉMARRER MON LIVE » (aperçu caméra/micro, tableau de contrôle).
- Admin : **Gestion Live Shopping** (lives, signalements, enchères, statistiques, commission, limites, catégories, règles).
