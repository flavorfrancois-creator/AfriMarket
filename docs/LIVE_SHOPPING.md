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

## Multidiffusion réseaux sociaux (LiveKit Egress)

- Le commerçant publie une seule source ; **LiveKit Egress (RoomComposite)** rend la page publique `/live-overlay/:id` (vidéo + bandeau Africashop : boutique, produit, prix, minuteur, lien, QR code dynamique) et l'envoie en RTMP(S) vers chaque destination. Formats : horizontal 16:9 ou vertical 9:16.
- Prérequis : Egress disponible sur votre projet LiveKit Cloud (coût au minute, à saisir dans Admin > Live > Multidiffusion).
- Commerçant : **Mes comptes de diffusion** (URL RTMP + clé, chiffrées côté serveur, jamais renvoyées en clair, rotation par « Changer la clé »). Panneau « DIFFUSER SUR MES RÉSEAUX SOCIAUX » dans le tableau de contrôle ; chaque destination peut être désactivée/réactivée sans couper les autres.
- Limites des plateformes : TikTok (RTMP réservé aux comptes éligibles, clé via LIVE Studio), Facebook (clé à usage unique par direct), YouTube (direct activé). L'OAuth officiel nécessite des applications développeur validées par chaque plateforme ; non inclus tant que ces identifiants n'existent pas.
- Les enchères restent uniquement sur Africashop ; aucun commentaire social n'est interprété comme une enchère.
- WhatsApp Business (Cloud API Meta) : notifications uniquement, aux clients ayant donné leur consentement. Renseigner Phone number ID, jeton et 4 modèles approuvés (début, rappel, produits, résultats) ; variables : {{1}} boutique, {{2}} titre, {{3}} lien, {{4}} détail.

## Live automatique (hybride navigateur / serveur)

- **Diffusion hybride** : la page « Lecteur & suivi » (`/merchant/auto-lives/:id`) publie la vidéo dans la salle LiveKit tant que l'onglet est ouvert et activé. Sans battement navigateur (> 8 s), le serveur prend le relais (FFmpeg → LiveKit Ingress RTMP) et se retire dès le retour du navigateur. Nécessite LiveKit **Ingress** et ffmpeg (Dockerfile).
- **Stockage vidéo** : S3 compatible (Admin → Live → Stockage). CORS du bucket : GET et PUT depuis africashop.win (GET anonyme requis pour le lecteur navigateur).
- **Une seule enchère à la fois.** S'il reste du stock après une vente, l'article est reprogrammé à la fin de la playlist. Les clients peuvent proposer un prix sur un article passé encore en stock ; le commerçant voit ces offres sur le **second écran** (`/merchant/auto-lives/:id/second`) et peut **rouvrir** l'enchère en parallèle (écran principal = enchère courante).
- Limites : Admin → Lives automatiques (durée max, lives simultanés, diffusions serveur).
- Non testé en production : à valider de bout en bout (S3, Ingress, FFmpeg).
