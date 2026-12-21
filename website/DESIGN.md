# Ma Réceptionniste · Design du site web

> Document de référence pour concevoir, rédiger et développer le site vitrine de **Ma Réceptionniste**.
> Il fait foi pour la direction artistique, les tokens, les composants, l’arborescence et le contenu des pages.
> Toute valeur marquée **[À définir]** ou **[À valider]** attend une décision produit avant publication.

**Statut** · v2, décembre 2026. Direction artistique **« Aubergine & Or »** retenue (voir §0).
**Périmètre** · site marketing public (vitrine, tarifs, contenus, contact). L’application (NiceGUI) adoptera la même palette dans un second temps (§11.4).
**Sources** · `README.md`, `docs/api.md`, `deploy/VPS.md`, `deploy/Caddyfile`, `src/ma_receptionniste/pages/theme.py`, `src/ma_receptionniste/pages/layout.py`, `src/ma_receptionniste/consultations.py`, `src/ma_receptionniste/assets/*.svg`, historique git.
**Fichiers de marque** · `website/public/brand/` (logos recolorés selon la nouvelle palette).

---

## Sommaire

0. [Décisions de direction](#0-décisions-de-direction)
1. [Produit et positionnement](#1-produit-et-positionnement)
2. [Identité visuelle et direction artistique](#2-identité-visuelle-et-direction-artistique)
3. [Système de design](#3-système-de-design)
4. [Architecture de l’information](#4-architecture-de-linformation)
5. [Landing page, section par section](#5-landing-page-section-par-section)
6. [Pages principales](#6-pages-principales)
7. [Responsive](#7-responsive)
8. [Accessibilité](#8-accessibilité)
9. [Recommandations techniques](#9-recommandations-techniques)
10. [Plan de livraison et checklist de lancement](#10-plan-de-livraison-et-checklist-de-lancement)
11. [Annexes](#11-annexes)

---

## 0. Décisions de direction

| Décision | Choix | Raison |
| --- | --- | --- |
| Direction artistique | **Aubergine & Or, sobre** (variante C1 de « Lavande de Grasse ») | Une identité mémorable et rare dans le logiciel hôtelier, avec un clin d’œil à Grasse (lavande, parfum), traitée de façon moderne et sérieuse. |
| Impression recherchée | **Moderne et efficace**, **sérieux et fiable**, **simple et accessible** | Réponse du porteur de projet. Exclut le registre « palace », les serifs de luxe et les décors floraux. |
| Directions écartées | Pétrole & Laiton (ancienne), Provence, Encre & Corail, Forêt & Sauge, Violet lavande vif (C2), Nuit aubergine (C3) | C2 jugée trop vive, C3 trop sombre pour un usage quotidien. |
| Logo | **On garde la cloche, recolorée** : carré aubergine, cloche blanche, poignée et socle or | Continuité de la marque, effort minimal. |
| Typographie | **Plus Jakarta Sans** (titres) + **Inter** (texte) | Sans-serif géométrique moderne pour les titres, Inter pour la continuité avec l’application. |
| Rôle de l’or | **Logo et détails uniquement** (filets, puces, un bouton par section sombre) | Garde l’ensemble sobre. L’aubergine porte l’interface. |
| Application | Même palette, migration après le site (§11.4) | Une seule marque du site au produit. |

---

## 1. Produit et positionnement

### 1.1 Ce que fait le produit (constaté dans le code)

Ma Réceptionniste est un **logiciel de gestion hôtelière (PMS) web, en français, pour les hôtels indépendants**. Le sous-titre du logo l’annonce : « GESTION HÔTELIÈRE ».

| Domaine | Fonctionnalités réelles | Où dans l’app |
| --- | --- | --- |
| Exploitation quotidienne | Dashboard du jour, planning des chambres en grille, fiche séjour, check-in, délogement, check-out groupé des séjours soldés, événements et blocages de chambres | `/dashboard`, `/`, `/reservations/{id}`, `/evenements` |
| Réservations | Liste et recherche, réservations Internet importées, statuts (Option devis, Confirmé, En cours, Parti, Annulée, No-show), étiquettes | `/reservations`, `/reservations-internet` |
| Clients | Fichier clients, recherche, historique | `/clients` |
| Facturation | Devis, factures, avoirs, PDF générés à partir de modèles ODT personnalisables, envoi direct par e-mail, modes de paiement, règlements, taxe de séjour (adultes, enfants exonérés), consommations et produits | `/devis-factures`, `/produits`, `/parametres/facturation`, `/parametres/taxe-sejour` |
| Channel manager | Connexion **WuBook** : import des types de chambres, envoi des disponibilités par delta, synchronisation automatique différée, protection contre la surréservation | `/disponibilites`, `/parametres/chambres` |
| Messagerie | Boîte e-mail par hôtel, échanges rattachés à chaque réservation, aperçus des e-mails | `/parametres/email`, fiche séjour |
| Analyses | Pilotage, Prévisions et pick-up, Statistiques, Recettes (exports), Trésorerie et audit, Veille tarifaire (compset, relevés, positionnement) | `/analyse/*`, `/recettes` |
| Équipe | Comptes utilisateurs, rôles (administrateur, réception), codes à quatre chiffres pour la relève au comptoir, verrouillage de session, historique des actions | `/parametres/utilisateurs` |
| Plateforme | Multi-établissements isolés par PostgreSQL Row-Level Security, API REST v1 (96 opérations, 22 permissions granulaires, journal d’appels, quotas), stockage S3 des PDF cloisonné par hôtel, sauvegardes chiffrées (restic) | `/parametres/api`, `deploy/` |
| En cours | Paiements en ligne via **Stripe** (phase 1 non publiée dans le dépôt) | `src/ma_receptionniste/paiements/` |

### 1.2 Cible

- **Cœur de cible** · hôtels indépendants de 8 à 60 chambres, en France. Le propriétaire-gérant est aussi réceptionniste, comptable et revenue manager.
- **Utilisateurs** · gérant ou directeur (décide, pilote, facture), réceptionnistes (planning, arrivées, départs, encaissements), veilleur de nuit (audit, clôture).
- **Contexte d’usage** · un poste au comptoir, souvent une tablette ou un téléphone en complément, des interruptions permanentes, des clients devant soi.

### 1.3 Promesse et différenciateurs

**Promesse** · *Tout le comptoir dans un seul écran : planning, factures, channel manager et chiffres du jour, en français et sans formation.*

1. **Pensé au comptoir** · le vocabulaire du métier (délogement, no-show, taxe de séjour, pick-up), des écrans denses et lisibles, la relève par code à quatre chiffres.
2. **Facturation complète** · devis, factures, avoirs, taxe de séjour et envoi par e-mail depuis la fiche séjour.
3. **Connecté aux OTA via WuBook** · disponibilités envoyées automatiquement, sans surréservation.
4. **Des chiffres utiles** · pilotage, prévisions, pick-up, trésorerie, veille tarifaire.
5. **Données isolées et hébergées en France** · isolation par établissement au niveau de la base, sauvegardes chiffrées. L’instance actuelle tourne sur un VPS OVH.
6. **Ouvert** · API REST documentée pour connecter serrures, comptabilité ou outils maison.

### 1.4 Vocabulaire à employer

Reprendre les termes exacts de l’interface : *Planning*, *Fiche séjour*, *Réservations Internet*, *Devis/Facture*, *Avoir*, *Taxe de séjour*, *Délogement*, *Check-in*, *Check-out*, *Relève*, *Pilotage*, *Prévisions & Pick-up*, *Veille tarifaire*, *Étiquettes*.
Le nom du produit s’écrit toujours **Ma Réceptionniste** (deux mots, accent aigu). `MaReceptionniste` reste réservé au dépôt et aux identifiants techniques.

### 1.5 Affirmations à valider avant publication

> [!WARNING]
> Le site ne doit rien promettre que le produit ne prouve pas. Chaque ligne ci-dessous reste interdite tant qu’elle n’est pas validée.

| Affirmation | Statut | Remarque |
| --- | --- | --- |
| Conformité anti-fraude TVA (art. 286 du CGI, attestation ou certification NF525) | **[À valider]** | Obligatoire dès qu’un logiciel enregistre des encaissements. Ne pas l’écrire sans attestation. |
| Facturation électronique (Factur-X, plateforme agréée) | **[À valider]** | Réforme en cours. Aucun support constaté dans le code. |
| Hébergement en France | Vrai pour l’instance actuelle (OVH) | **[À valider]** pour l’offre commerciale. |
| Paiement en ligne Stripe | En développement | Afficher « Bientôt » uniquement. |
| Connexion à Booking.com, Expedia, etc. | **Via WuBook** uniquement | Toujours écrire « via le channel manager WuBook ». |
| Nombre de clients, avis, logos d’hôtels | Aucune donnée | Pas de chiffres inventés. Emplacements masqués tant qu’il n’y a pas de témoignage signé. |
| Tarifs | Aucune donnée | **[À définir]**. |
| Domaine du site | Aucune donnée | Hypothèse de travail : `mareceptionniste.fr` pour le site et `app.mareceptionniste.fr` pour l’application. **[À définir]** |

---

## 2. Identité visuelle et direction artistique

### 2.1 Concept : « la cloche, en aubergine et or »

Le logo reste une **cloche de comptoir** posée sur un socle. Elle passe en blanc sur un carré **aubergine**, poignée et socle en **or**. La couleur évoque discrètement Grasse (la lavande, le parfum) sans tomber dans la carte postale. Le traitement, lui, est celui d’un logiciel moderne.

- **Moderne et efficace** · sans-serif géométrique, grilles nettes, peu d’ornements, chaque élément sert à quelque chose.
- **Sérieux et fiable** · une couleur dominante profonde, des captures réelles, des chiffres tabulaires, aucun effet gratuit.
- **Simple et accessible** · beaucoup d’air, un message par section, des mots du métier plutôt que du jargon.

**Trois mots-clés** · *net, fiable, accueillant*.
**Ce que le site n’est pas** · un site de parfumerie, un catalogue de palaces, une start-up à dégradés néon, un champ de lavande en photo de stock.

### 2.2 Planche d’ambiance (description)

- Interfaces de logiciels sobres et précis (Linear, Stripe, Notion) pour la rigueur de la mise en page.
- Aubergine profonde et or mat : flacon de parfum fumé, étiquette dorée à chaud, mais traités en aplats.
- Comptoir de réception contemporain : cloche, clés, écran, lumière naturelle.
- Fonds très clairs légèrement teintés de violet, jamais de blanc bleuté froid.

### 2.3 Logo

Fichiers recolorés dans `website/public/brand/`. Les anciens fichiers de `src/ma_receptionniste/assets/` restent ceux de l’application jusqu’à sa migration (§11.4).

| Fichier | Usage |
| --- | --- |
| `logo-clair.svg` | Logo horizontal sur fond clair (en-tête, documents) |
| `logo-sombre.svg` | Logo horizontal sur fond aubergine (bandeau CTA, pied de page) |
| `logo-icone.svg` | Icône seule (avatar, réseaux sociaux, apple-touch-icon) |
| `logo-monochrome.svg` | Une couleur (`#1d1922`), pour impression, partenaires, filigrane |
| `favicon.svg` | Favicon du navigateur (version simplifiée, lisible à 16 px) |

**Couleurs du logo**

| Élément | Fond clair | Fond sombre |
| --- | --- | --- |
| Carré | `aubergine-700` `#4b2e5e` | blanc à 10 % + contour blanc à 22 % |
| Cloche | blanc | blanc |
| Reflet de la cloche | `aubergine-700` | `aubergine-700` |
| Poignée et socle | `or-400` `#d9a55b` | `or-400` |
| « Ma » | `brume-600` `#5c5566`, Plus Jakarta Sans 500 | `aubergine-300` `#cdbfdc` |
| « Réceptionniste » | `aubergine-700`, Plus Jakarta Sans 700 | blanc |
| « GESTION HÔTELIÈRE » | `or-700` `#7a5523`, Inter 600, capitales espacées | `or-400` |

**Règles**

- **Zone de protection** · égale à 1/8 de la hauteur de l’icône, sur les quatre côtés.
- **Tailles minimales** · icône 24 px à l’écran, logo horizontal 140 px de large. En dessous, utiliser l’icône seule.
- **Texte du logo** · les SVG utilisent une balise `<text>`. Avant la mise en ligne, **vectoriser le texte** (conversion en tracés) pour que le rendu ne dépende pas des polices chargées.
- **Interdits** · déformer, recolorer hors palette, ajouter une ombre ou un dégradé, poser le logo clair sur une photo chargée, faire pivoter la cloche, remplacer la cloche par une fleur de lavande.

### 2.4 Iconographie

- **Bibliothèque** · `lucide-react` (fournie avec shadcn/ui). Trait 1,75 px, coins arrondis, tailles 16, 20, 24 et 32 px.
- **Correspondance avec l’app** (Material Icons) :

| Sujet | Icône Lucide |
| --- | --- |
| Marque, accueil | `ConciergeBell` |
| Planning | `CalendarDays` |
| Réservations | `BookOpenCheck` |
| Réservations Internet | `CloudDownload` |
| Clients | `Users` |
| Factures, devis | `ReceiptText` |
| Taxe de séjour | `Landmark` |
| Paiements | `CreditCard` |
| Channel manager | `RefreshCcw` |
| Analyses | `ChartLine` |
| Veille tarifaire | `Radar` |
| Trésorerie | `Wallet` |
| Sécurité | `ShieldCheck` |
| Équipe, relève | `UserRoundCog` |
| API | `Braces` |
| E-mail | `Mail` |

- **Pastille d’icône de fonctionnalité** · carré 40 px, rayon `--radius-lg`, fond `aubergine-100`, icône `aubergine-700` en 20 px. Pas de variante dorée : l’or reste réservé aux détails (§3.1.4).

### 2.5 Imagerie

1. **Captures d’écran réelles d’abord.** Elles sont la meilleure preuve. Les générer depuis la base de démonstration (`scripts/donnees_exemple.py` : Hôtel Panorama, 13 chambres, 16 réservations), jamais depuis des données clients réelles. Elles seront refaites après la migration de l’application vers la nouvelle palette (§11.4), pour que le site et le produit concordent.
2. **Cadre navigateur** · chaque capture est présentée dans un `BrowserFrame` (§3.9.2) avec une ombre `shadow-xl`. Pas d’inclinaison en perspective : la sobriété prime.
3. **Captures recadrées** · pour les sections détaillées, recadrer sur la zone utile (grille du planning, totaux d’une facture) avec un zoom de 125 à 150 %, et ajouter au plus deux annotations.
4. **Photographie** · rare et sobre : détails de réception contemporaine (cloche, clés, comptoir), lumière naturelle, sans visage identifiable sauf autorisation. Pas de banque d’images générique, pas de champ de lavande.
5. **Illustrations** · trait fin 1,5 px `aubergine-700` avec un seul aplat `or-400`, pour les états vides, la 404 et les schémas (flux WuBook, isolation des données).
6. **Formats** · AVIF puis WebP, PNG pour les captures riches en texte si l’AVIF bave. Toujours `width` et `height` explicites.

### 2.6 Ton éditorial

- **Vouvoiement**, phrases courtes, verbes d’action. Une idée par phrase.
- **Concret** · « Envoyez la facture depuis la fiche séjour » plutôt que « Optimisez vos processus de facturation ».
- **Le vocabulaire du métier**, sans anglicismes de marketing (*game changer*, *next-gen*, *révolutionnaire* sont interdits).
- **Chiffres réels seulement** · « 96 opérations d’API » oui, « 10 000 hôteliers satisfaits » non.
- **Typographie française** · espace insécable avant `: ; ? ! »` et après `«`, apostrophe typographique `’`, « guillemets français », `€` après le montant avec espace insécable (`137,64 €`, comme `format_euros` dans l’app).

**Exemples de microcopie**

| Contexte | Texte |
| --- | --- |
| CTA principal | Demander une démo |
| CTA secondaire | Voir le produit |
| Connexion | Se connecter |
| Formulaire envoyé | Merci. Nous vous rappelons sous un jour ouvré. |
| Erreur de champ | Indiquez une adresse e-mail valide, par exemple nom@hotel.fr |
| Fonction à venir | Bientôt |
| 404 | Cette chambre n’existe pas. Revenez à l’accueil. |

---

## 3. Système de design

Le système est écrit pour **Tailwind CSS v4 + shadcn/ui** (variables CSS au format OKLCH, conventions `background` / `foreground`). Les valeurs hexadécimales sont la référence humaine, les valeurs OKLCH en sont la conversion exacte et sont celles du code. Le fichier complet est en [annexe 11.1](#111-globalscss-complet).

### 3.1 Couleurs

#### 3.1.1 Palettes primitives

**Aubergine** (couleur de marque, interface, confiance). `aubergine-700` est la couleur du carré du logo.

| Token | Hex | OKLCH | Usage principal |
| --- | --- | --- | --- |
| `aubergine-50` | `#faf8fb` | `0.981 0.004 314.8` | **Fond de page** |
| `aubergine-100` | `#f3eff7` | `0.958 0.011 308.3` | Section teintée, pastille d’icône, élément actif |
| `aubergine-200` | `#e4dcec` | `0.906 0.023 308.2` | Bordure accentuée, survol du bouton secondaire |
| `aubergine-300` | `#cdbfdc` | `0.825 0.043 307.2` | Texte atténué sur fond sombre |
| `aubergine-400` | `#a58fbd` | `0.686 0.071 306.4` | Graphiques, illustrations (jamais de texte sur clair) |
| `aubergine-500` | `#7f659b` | `0.553 0.087 305.8` | Bordure de champ sur fond sombre, graphiques |
| `aubergine-600` | `#634580` | `0.449 0.099 306.3` | Survol du bouton primaire, liens au survol, anneau de focus |
| `aubergine-700` | `#4b2e5e` | `0.359 0.087 310.6` | **Primaire** : boutons, liens, titres d’accent, logo |
| `aubergine-800` | `#3b2449` | `0.307 0.070 311.5` | Bouton primaire pressé, bordure sur fond sombre |
| `aubergine-900` | `#2f1d3d` | `0.270 0.062 308.8` | Sections sombres (CTA, hero Développeurs), titres très contrastés |
| `aubergine-950` | `#1e1428` | `0.214 0.041 306.3` | Pied de page, fond du mode sombre, blocs de code |

**Or** (détails, mise en avant ponctuelle). `or-400` est la couleur de la poignée et du socle du logo.

| Token | Hex | OKLCH | Usage principal |
| --- | --- | --- | --- |
| `or-50` | `#fcf8f1` | `0.980 0.010 81.8` | Fond de citation |
| `or-100` | `#f8eedc` | `0.952 0.026 82.4` | Badge « Recommandé » |
| `or-200` | `#f0dbb4` | `0.899 0.056 82.9` | Bordure d’encart mis en avant |
| `or-300` | `#e6c286` | `0.832 0.087 79.9` | Survol du bouton or, texte doré sur fond sombre |
| `or-400` | `#d9a55b` | `0.755 0.110 74.5` | **Accent** : logo, filets, puces, bouton or sur fond sombre |
| `or-500` | `#c08a3e` | `0.672 0.113 72.9` | Graphiques (identique à l’`accent` actuel de l’app) |
| `or-600` | `#9a6c2c` | `0.567 0.099 72.1` | Texte doré ≥ 18 px seulement |
| `or-700` | `#7a5523` | `0.479 0.082 71.6` | **Texte doré** sur fond clair (surtitres, tagline du logo) |
| `or-800` | `#5c401b` | `0.395 0.065 71.5` | Texte sur `or-100` |
| `or-900` | `#3f2c13` | `0.309 0.047 72.0` | Réserve |

**Brume** (neutres légèrement teintés de violet, remplacent l’ardoise bleutée)

| Token | Hex | OKLCH | Usage principal |
| --- | --- | --- | --- |
| `brume-50` | `#faf9fb` | `0.983 0.003 308.4` | Fond de tableau alterné |
| `brume-100` | `#f3f2f5` | `0.963 0.004 301.4` | Fond atténué, code inline |
| `brume-200` | `#e7e4ea` | `0.923 0.009 308.4` | **Bordures et séparateurs** |
| `brume-300` | `#d3cfd8` | `0.860 0.013 306.0` | Bordure désactivée |
| `brume-400` | `#a7a1ae` | `0.718 0.020 306.6` | Icônes décoratives, texte désactivé |
| `brume-500` | `#7d7685` | `0.577 0.024 306.6` | **Bordure de champ** (≥ 3:1), jamais de texte |
| `brume-600` | `#5c5566` | `0.462 0.028 304.0` | **Texte secondaire** |
| `brume-700` | `#45404d` | `0.381 0.023 302.8` | Paragraphes longs alternatifs |
| `brume-800` | `#2d2833` | `0.287 0.021 305.7` | Réserve |
| `brume-900` | `#1d1922` | `0.222 0.018 305.1` | **Texte principal** |

**Couleurs fonctionnelles** (reprises de l’app)

| Rôle | Couleur pleine | Texte sur fond doux | Fond doux |
| --- | --- | --- | --- |
| Succès | `#2f855a` | `#276749` | `#e6f2eb` |
| Erreur | `#c53030` | `#9b2c2c` | `#fbe9e9` |
| Avertissement | `#b7791f` (graphiques seulement) | `#8a5a12` | `#f8f0e0` |
| Neutre | `brume-500` | `brume-600` | `brume-100` |
| Pétrole (héritage, statut No-show) | `#3f7487` | `#1f4e5f` | `#e4eef1` |

#### 3.1.2 Tokens sémantiques (shadcn/ui)

| Token shadcn | Clair | Sombre | Commentaire |
| --- | --- | --- | --- |
| `--background` | `aubergine-50` | `aubergine-950` | Fond de page |
| `--foreground` | `brume-900` | `brume-100` | Texte principal |
| `--card` / `--popover` | blanc | `aubergine-900` | Surfaces surélevées |
| `--card-foreground` / `--popover-foreground` | `brume-900` | `brume-100` | |
| `--primary` | `aubergine-700` | `aubergine-200` | Bouton principal, liens |
| `--primary-foreground` | blanc | `aubergine-950` | |
| `--secondary` | `aubergine-100` | `aubergine-800` | Bouton secondaire, onglet actif |
| `--secondary-foreground` | `aubergine-700` | `aubergine-50` | |
| `--muted` | `brume-100` | `aubergine-900` | Fonds atténués |
| `--muted-foreground` | `brume-600` | `aubergine-300` | Texte secondaire |
| `--accent` | `aubergine-100` | `aubergine-800` | Survol d’éléments de menu (convention shadcn) |
| `--accent-foreground` | `aubergine-700` | `aubergine-50` | |
| `--brand` | `or-400` | `or-400` | **Ajout** : bouton or, filets, puces |
| `--brand-foreground` | `aubergine-950` | `aubergine-950` | |
| `--brand-text` | `or-700` | `or-300` | **Ajout** : surtitres dorés |
| `--destructive` | `#c53030` | `#f87171` | |
| `--success` / `--warning` / `--info` | `#2f855a` / `#8a5a12` / `aubergine-600` | `#6fcf97` / `or-300` / `aubergine-300` | **Ajouts** pour alertes et badges |
| `--border` | `brume-200` | `aubergine-800` | Séparateurs décoratifs |
| `--input` | `brume-500` | `aubergine-500` | Bordure de champ (≥ 3:1) |
| `--ring` | `aubergine-600` | `or-400` | Anneau de focus |
| `--chart-1…5` | `aubergine-700`, `or-500`, `aubergine-400`, `#2f855a`, `#3f7487` | `aubergine-300`, `or-400`, `aubergine-500`, `#6fcf97`, `#7fb3c4` | Graphiques d’illustration |

> [!NOTE]
> shadcn/ui nomme `accent` la couleur de survol des menus. Pour éviter la confusion avec l’or, la couleur de marque secondaire s’appelle `brand` dans le code.

#### 3.1.3 Statuts métier

Les illustrations du planning et les badges reprennent les statuts de l’app (`consultations.py`). Un changement s’impose : l’aubergine devient la couleur primaire et porte « En cours ». Le No-show, autrefois lavande (`secondary`), passe au **pétrole**, l’ancienne couleur de marque, pour rester distinct.

| Statut | Libellé | Rôle couleur | Badge (texte / fond) | Contraste |
| --- | --- | --- | --- | --- |
| `option_devis` | Option Devis | warning | `#8a5a12` / `#f8f0e0` | 5,22:1 |
| `confirmee` | Confirmé | positive | `#276749` / `#e6f2eb` | 5,85:1 |
| `en_cours` | En cours | primary | `aubergine-700` / `aubergine-100` | 9,99:1 |
| `parti` | Parti | neutre | `brume-600` / `brume-100` | 6,39:1 |
| `annulee` | Annulée | negative | `#9b2c2c` / `#fbe9e9` | 6,43:1 |
| `no_show` | No-show | pétrole | `#1f4e5f` / `#e4eef1` | 7,69:1 |

Dans le planning illustré, chaque séjour est une barre au fond doux avec un **liseré gauche de 3 px** de la couleur pleine (comme dans la maquette retenue).

#### 3.1.4 Répartition et règles d’usage

- **Proportions** · environ 75 % de fonds clairs (aubergine-50, blanc), 15 % d’aubergine (texte d’accent, boutons, sections sombres), 7 % de brume, **3 % d’or au plus**.
- **L’or est un détail.** Il apparaît dans le logo, les filets sous les surtitres, les puces de listes, les guillemets décoratifs, et **au plus un bouton par section sombre**. Jamais de bouton or sur fond clair.
- **Jamais d’or en texte sur fond clair**, sauf `or-700` pour les surtitres.
- **Alternance des sections** · `aubergine-50` → blanc → `aubergine-50` → `aubergine-100` → `aubergine-900` (CTA). Jamais deux sections sombres consécutives.
- **Pas de dégradé décoratif.** Seules exceptions : halo radial très doux `aubergine-100` → transparent derrière la capture du hero, et `aubergine-900` → `aubergine-950` dans les sections sombres.

#### 3.1.5 Contrastes vérifiés (WCAG 2.2)

Rapports calculés sur les valeurs hexadécimales ci-dessus (luminance relative WCAG).

| Premier plan | Fond | Rapport | Verdict |
| --- | --- | --- | --- |
| `brume-900` | `aubergine-50` | 16,37:1 | AAA |
| `brume-600` | `aubergine-50` | 6,75:1 | AA (texte secondaire) |
| `brume-600` | blanc | 7,13:1 | AAA |
| `brume-500` | blanc | 4,37:1 | **Échec AA texte** : bordures uniquement |
| `aubergine-700` | blanc | 11,34:1 | AAA |
| `aubergine-700` | `aubergine-50` | 10,74:1 | AAA |
| blanc | `aubergine-700` | 11,34:1 | AAA (bouton primaire) |
| blanc | `aubergine-600` | 7,80:1 | AAA (bouton primaire au survol) |
| blanc | `aubergine-900` | 15,40:1 | AAA |
| `aubergine-200` | `aubergine-900` | 11,54:1 | AAA |
| `aubergine-300` | `aubergine-950` | 10,19:1 | AAA |
| `aubergine-300` | `aubergine-900` | 8,86:1 | AAA |
| `or-400` | `aubergine-900` | 6,95:1 | AA (texte doré sur sombre) |
| `or-400` | `aubergine-950` | 8,00:1 | AAA |
| `aubergine-950` | `or-400` | 8,00:1 | AAA (bouton or) |
| `or-700` | blanc | 6,66:1 | AA |
| `or-700` | `aubergine-50` | 6,31:1 | AA |
| `or-600` | blanc | 4,61:1 | AA limite : ≥ 18 px seulement |
| `or-400` | blanc | 2,21:1 | **Décoratif uniquement** |
| `aubergine-400` | blanc | 2,89:1 | **Décoratif uniquement** |
| `brume-500` (bordure de champ) | blanc | 4,37:1 | ≥ 3:1, valide |
| `brume-500` (bordure de champ) | `aubergine-50` | 4,14:1 | ≥ 3:1, valide |
| `aubergine-500` (bordure de champ) | `aubergine-950` | 3,57:1 | ≥ 3:1, valide |
| `aubergine-600` (focus) | blanc | 7,80:1 | Valide |
| `#b7791f` | blanc | 3,64:1 | **Échec** : utiliser `#8a5a12` pour le texte |
| `#f87171` | `aubergine-950` | 6,40:1 | AA (erreur en mode sombre) |
| Badges du §3.1.3 | leur fond | 5,22 à 9,99:1 | AA |

### 3.2 Typographie

#### 3.2.1 Familles

| Rôle | Police | Graisses | Repli |
| --- | --- | --- | --- |
| Titres (H1, H2, H3, logo, prix) | **Plus Jakarta Sans** variable | 600, 700, 800 | `Inter, "Segoe UI", system-ui, sans-serif` |
| Interface et texte | **Inter** variable (police de l’app) | 400, 500, 600 | `"Segoe UI", system-ui, -apple-system, sans-serif` |
| Code (page API) | **JetBrains Mono** | 400, 500 | `ui-monospace, SFMono-Regular, Menlo, monospace` |

- Plus Jakarta Sans donne des titres compacts, géométriques et modernes. Inter garde la continuité avec l’application et une excellente lisibilité en petite taille.
- **Polices auto-hébergées** (aucun appel à Google Fonts, pour le RGPD et la performance), en `woff2`, sous-ensemble latin et latin étendu (`ÀÂÆÇÉÈÊËÎÏÔŒÙÛÜŸ`, `€`, `’`, `« »`, espace fine insécable).
- Inter avec `font-feature-settings: "cv11", "ss01"` et `font-variant-numeric: tabular-nums` dans les tableaux, tarifs et indicateurs.

#### 3.2.2 Échelle typographique (fluide, de 360 à 1280 px)

| Token | Usage | Police | Taille | Interligne | Graisse | Approche |
| --- | --- | --- | --- | --- | --- | --- |
| `display` | H1 du hero | Plus Jakarta Sans | `clamp(2.375rem, 1.6rem + 3.4vw, 4rem)` (38 → 64 px) | 1.05 | 800 | -0.035em |
| `h1` | H1 des pages internes | Plus Jakarta Sans | `clamp(2.125rem, 1.7rem + 2vw, 3.25rem)` (34 → 52 px) | 1.1 | 800 | -0.03em |
| `h2` | Titre de section | Plus Jakarta Sans | `clamp(1.75rem, 1.45rem + 1.4vw, 2.5rem)` (28 → 40 px) | 1.15 | 700 | -0.025em |
| `h3` | Titre de bloc | Plus Jakarta Sans | `clamp(1.25rem, 1.1rem + 0.6vw, 1.5rem)` (20 → 24 px) | 1.3 | 700 | -0.015em |
| `h4` | Titre de carte | Plus Jakarta Sans | 1.0625rem (17 px) | 1.4 | 700 | -0.01em |
| `eyebrow` | Surtitre de section | Inter | 0.8125rem (13 px) | 1.4 | 600 | 0.1em, capitales, `--brand-text` |
| `lead` | Chapeau sous un titre | Inter | `clamp(1.0625rem, 0.97rem + 0.4vw, 1.25rem)` (17 → 20 px) | 1.6 | 400 | 0 |
| `body` | Texte courant | Inter | 1rem (16 px) | 1.65 | 400 | 0 |
| `body-sm` | Texte de carte, légende | Inter | 0.9375rem (15 px) | 1.6 | 400 | 0 |
| `caption` | Mentions, notes | Inter | 0.8125rem (13 px) | 1.5 | 400 | 0 |
| `button` | Libellés de bouton | Inter | 0.9375rem (15 px), 1rem en `lg` | 1 | 600 | 0 |
| `stat` | Grand chiffre, prix | Plus Jakarta Sans | `clamp(2.25rem, 1.8rem + 2vw, 3.25rem)` | 1 | 800 | -0.03em, chiffres tabulaires |
| `code` | Code | JetBrains Mono | 0.875rem | 1.6 | 400 | 0 |

**Règles**

- Longueur de ligne : **60 à 72 caractères** pour le texte courant (`max-w-[68ch]`), 20 à 28 caractères par ligne pour le H1.
- `text-wrap: balance` sur les titres, `text-wrap: pretty` sur les paragraphes.
- Un seul H1 par page, hiérarchie sans saut (H2 → H3, jamais H2 → H4).
- Titres en `aubergine-900` (ou `foreground`), jamais en or.
- Mise en valeur d’un mot clé du H1 : **soulignement or** (`text-decoration: underline; text-decoration-color: var(--brand); text-decoration-thickness: 0.1em; text-underline-offset: 0.14em`). Une seule fois par page.

### 3.3 Espacements et grille

#### 3.3.1 Échelle (base 4 px, alignée sur Tailwind)

| Token | Valeur | Usage type |
| --- | --- | --- |
| `space-1` | 4 px | Icône ↔ texte serré |
| `space-2` | 8 px | Icône ↔ libellé, badges |
| `space-3` | 12 px | Padding de badge, champs liés |
| `space-4` | 16 px | Padding horizontal de bouton, marge de paragraphe |
| `space-5` | 20 px | Gouttière mobile |
| `space-6` | 24 px | Padding de carte (mobile), gouttière tablette |
| `space-8` | 32 px | Padding de carte (desktop), gouttière desktop |
| `space-10` | 40 px | Titre de section ↔ contenu (mobile) |
| `space-12` | 48 px | Entre blocs d’une section |
| `space-16` | 64 px | Titre de section ↔ contenu (desktop) |
| `space-20` | 80 px | Padding vertical de section (tablette) |
| `space-24` | 96 px | Padding vertical de section (desktop) |
| `space-32` | 128 px | Padding du hero (desktop) |

**Rythme vertical des sections** · `padding-block: clamp(4rem, 2.5rem + 6vw, 7rem)` (64 → 112 px). Le hero ajoute 32 px en haut pour compenser l’en-tête.

#### 3.3.2 Conteneurs et grille

| Conteneur | Largeur max | Usage |
| --- | --- | --- |
| `container-prose` | 720 px (45rem) | Articles, mentions légales, FAQ |
| `container-narrow` | 960 px (60rem) | Formulaires, tarifs à 3 colonnes |
| `container-site` | 1200 px (75rem) | Par défaut |
| `container-wide` | 1360 px (85rem) | Hero et captures larges |

- Marges latérales : 20 px (mobile), 32 px (≥ 768 px), 40 px (≥ 1280 px).
- Grille : 4 colonnes (mobile), 8 (tablette), **12 (desktop)**, gouttières 16 / 24 / 32 px.
- Section « texte + capture » : 5 colonnes de texte, 1 vide, 6 de visuel. Alterner gauche et droite d’une section à l’autre.

### 3.4 Rayons

Plus serrés qu’avant pour un rendu plus « logiciel » ; le carré du logo garde ses coins très arrondis.

| Token | Valeur | Usage |
| --- | --- | --- |
| `--radius` | **0.625rem (10 px)** | Base shadcn |
| `--radius-sm` | 6 px (`radius - 4px`) | Badges carrés, code inline, barres du planning |
| `--radius-md` | 8 px (`radius - 2px`) | Boutons, champs de formulaire |
| `--radius-lg` | 10 px (`radius`) | Cartes, pastilles d’icône, menus déroulants |
| `--radius-xl` | 14 px (`radius + 4px`) | Grandes cartes, cadre de capture |
| `--radius-2xl` | 20 px | Bandeau CTA, encart tarif recommandé |
| `--radius-full` | 9999 px | Badges de statut, puces de réassurance, avatars |

### 3.5 Ombres et élévation

Ombres teintées aubergine (jamais noires), très diffuses. Sur fond sombre, remplacer l’ombre par une bordure `aubergine-800` et un fond `aubergine-900`.

| Token | Valeur | Usage |
| --- | --- | --- |
| `--shadow-xs` | `0 1px 2px 0 oklch(0.270 0.062 308.8 / 0.06)` | Boutons secondaires, champs |
| `--shadow-sm` | `0 1px 3px 0 oklch(0.270 0.062 308.8 / 0.08), 0 1px 2px -1px oklch(0.270 0.062 308.8 / 0.08)` | Cartes au repos |
| `--shadow-md` | `0 4px 12px -2px oklch(0.270 0.062 308.8 / 0.10), 0 2px 4px -2px oklch(0.270 0.062 308.8 / 0.06)` | Cartes au survol, menus |
| `--shadow-lg` | `0 12px 32px -8px oklch(0.270 0.062 308.8 / 0.16), 0 4px 8px -4px oklch(0.270 0.062 308.8 / 0.08)` | Popovers, en-tête collant après défilement |
| `--shadow-xl` | `0 32px 64px -16px oklch(0.270 0.062 308.8 / 0.22), 0 12px 24px -8px oklch(0.270 0.062 308.8 / 0.10)` | Captures d’écran mises en scène |

| Niveau | Élément | Ombre | Bordure |
| --- | --- | --- | --- |
| 0 | Section, fond | aucune | aucune |
| 1 | Carte, champ | `shadow-sm` ou `xs` | `1px solid var(--border)` |
| 2 | Carte survolée, en-tête collant | `shadow-md` / `lg` | idem |
| 3 | Popover, menu, dialog | `shadow-lg` | idem |
| 4 | Capture d’écran | `shadow-xl` | `1px solid oklch(0.270 0.062 308.8 / 0.08)` |

### 3.6 Bordures et focus

- Bordure standard : `1px solid var(--border)` (`brume-200`).
- Filet décoratif or : 2 px de haut, 40 px de large, au-dessus du surtitre des sections importantes (au plus un par section).
- **Focus visible obligatoire** : `outline: 2px solid var(--ring); outline-offset: 2px;` sur tous les éléments interactifs (`:focus-visible`). Sur fond sombre, l’anneau passe en or via `.dark` ou `.surface-sombre` (annexe 11.1).

### 3.7 Mouvement

Le mouvement sert à orienter, jamais à décorer.

| Token | Valeur | Usage |
| --- | --- | --- |
| `--duration-fast` | 120 ms | Survol, couleur, focus |
| `--duration-base` | 200 ms | Ouverture de menu, accordéon |
| `--duration-slow` | 320 ms | Apparition de section, changement d’onglet de capture |
| `--ease-out` | `cubic-bezier(0.22, 1, 0.36, 1)` | Entrées |
| `--ease-in-out` | `cubic-bezier(0.65, 0, 0.35, 1)` | Transitions d’état |

- Apparition au défilement : fondu + translation de 8 px, **une seule fois**, à 15 % de visibilité. Jamais sur le texte du hero (LCP).
- Seul clin d’œil de marque : au survol du logo, la cloche oscille de ±6° pendant 400 ms.
- `@media (prefers-reduced-motion: reduce)` : durées à 0,01 ms, pas de lecture automatique de vidéo ni de carrousel.

### 3.8 Iconographie : tailles

| Contexte | Taille | Trait |
| --- | --- | --- |
| Dans un bouton ou un lien | 16 px | 2 |
| Liste de fonctionnalités, puces | 20 px | 1.75 |
| Pastille de fonctionnalité | 20 px dans 40 px | 1.75 |
| Carte de fonctionnalité majeure | 24 px dans 48 px | 1.5 |
| Illustration d’état vide | 48 px | 1.5 |

### 3.9 Composants

#### 3.9.1 Composants shadcn/ui utilisés

Installer uniquement ceux-ci (`npx shadcn@latest add …`) et les personnaliser par les tokens, pas par des classes locales.

| Composant | Usage sur le site | Personnalisation |
| --- | --- | --- |
| `button` | Tous les CTA | Variantes ajoutées `brand` et `onDark`, tailles `sm` (36 px), `default` (44 px), `lg` (52 px). Voir ci-dessous. |
| `badge` | Statuts, « Bientôt », « Recommandé », « Nouveau » | Variantes de statut (§3.1.3), `brand`, `soon`. Forme pilule. |
| `card` | Fonctionnalités, tarifs, témoignages, articles | `rounded-xl`, `shadow-sm`, padding 24 → 32 px |
| `navigation-menu` | Méga-menu « Fonctionnalités » (desktop) | Panneau 2 colonnes, `shadow-lg` |
| `sheet` | Menu mobile (côté droit, pleine hauteur) | Largeur `min(100vw, 400px)` |
| `accordion` | FAQ, détails de tarifs, page Sécurité | Chevron à droite, séparateur `border` |
| `tabs` | Visite guidée (Planning / Fiche / Facture / Pilotage), exemples de code | Liste d’onglets en pilules `secondary` |
| `toggle-group` | Bascule Mensuel / Annuel (Tarifs) | |
| `form`, `input`, `textarea`, `select`, `checkbox`, `label` | Formulaires de démo et de contact | Hauteur 44 px, bordure `--input`, message d’erreur sous le champ |
| `sonner` | Confirmation d’envoi de formulaire | Bas-centre sur mobile, bas-droite sur desktop |
| `tooltip` | Définitions (RevPAR, pick-up…) | Jamais pour une information indispensable |
| `separator` | Pied de page, listes | |
| `breadcrumb` | Pages de fonctionnalité, guides | |
| `table` | Comparatif des offres, permissions API | Chiffres tabulaires, en-tête collant |
| `avatar` | Témoignages, auteurs | Initiales sur `aubergine-100` en repli |
| `alert` | Encarts (Sécurité, Développeurs) | Variantes `info`, `success`, `warning` |
| `dialog` | Agrandissement d’une capture | Fermeture par Échap et clic extérieur |
| `carousel` | Galerie de captures, mobile uniquement | Pas de défilement automatique |
| `aspect-ratio` | Captures et vidéos | 16:10 pour les captures desktop |

**Spécification du bouton**

| Variante | Fond | Texte | Bordure | Survol | Usage |
| --- | --- | --- | --- | --- | --- |
| `default` | `--primary` (`aubergine-700`) | blanc | aucune | `aubergine-600`, `shadow-md` | CTA principal sur fond clair |
| `outline` | blanc | `aubergine-700` | `1px solid aubergine-200` | fond `aubergine-50` | CTA secondaire à côté du principal |
| `secondary` | `aubergine-100` | `aubergine-700` | aucune | `aubergine-200` | Action secondaire, onglets |
| `brand` | `or-400` | `aubergine-950` | aucune | `or-300` | CTA principal **sur fond sombre uniquement** |
| `onDark` | transparent | blanc | `1px solid oklch(1 0 0 / 0.24)` | fond `oklch(1 0 0 / 0.08)` | CTA secondaire sur fond sombre |
| `ghost` | transparent | `brume-900` | aucune | `--accent` | Navigation, icônes |
| `link` | transparent | `--primary` | aucune | soulignement | « En savoir plus → » |

- Hauteur minimale 44 px (cible tactile), padding horizontal 20 px (24 px en `lg`), rayon `--radius-md`, libellé Inter 600, icône 16 px à 8 px du libellé.
- Flèche `ArrowRight` dans les liens « En savoir plus », translatée de 2 px au survol.
- Pressé : `translateY(1px)`. Désactivé : opacité 50 %, `cursor: not-allowed`.
- Un bouton qui envoie un formulaire affiche `Loader2` en rotation et garde sa largeur.

#### 3.9.2 Composants propres au site

À créer dans `src/components/marketing/`. Chaque composant reçoit son contenu par props, jamais en dur.

| Composant | Rôle | Anatomie et règles |
| --- | --- | --- |
| `SiteHeader` | En-tête collant | Hauteur 64 px (72 px ≥ 1024). Logo à gauche, navigation centrée, à droite « Se connecter » (`ghost`) et « Demander une démo » (`default`). Fond `aubergine-50` à 85 % + `backdrop-blur-md` ; bordure basse et `shadow-lg` après 8 px de défilement. Menu `Sheet` sous 1024 px. |
| `SiteFooter` | Pied de page | Fond `aubergine-950`, logo sombre, 4 colonnes de liens (Produit, Ressources, Société, Légal) en `aubergine-300`, titres de colonnes en blanc, ligne « Hébergé en France » **[À valider]**, copyright. |
| `SectionHeader` | En-tête de section | Filet or optionnel, `eyebrow` doré, `h2`, `lead` optionnel. Aligné à gauche par défaut, centré pour les sections de synthèse. Largeur max 720 px. |
| `BrowserFrame` | Cadre de capture | Barre de 36 px `brume-50` avec trois points `brume-300` et une fausse URL `app.mareceptionniste.fr/planning` en `caption`. Rayon `xl`, `shadow-xl`, bordure fine. L’image est un `<picture>` avec `alt` descriptif. |
| `Annotation` | Repère sur capture | Pastille numérotée 22 px `aubergine-700` (chiffre blanc) + bulle blanche `shadow-md` d’une phrase. Au plus 2 par capture. Sur mobile, liste numérotée sous la capture. |
| `FeatureCard` | Carte de fonctionnalité | Pastille d’icône, `h4`, 2 lignes `body-sm` `muted-foreground`, lien `link` optionnel. Carte entièrement cliquable (lien étiré) si elle mène à une page. |
| `BentoGrid` | Grille de fonctionnalités | 6 cellules sur 12 colonnes : 2 grandes (7 + 5) avec mini-visuel, 4 petites (3 chacune). Empilées sur mobile. |
| `FeatureSpotlight` | Section texte + visuel | `SectionHeader`, 3 à 4 points avec `Check` 20 px `aubergine-700` (ou puce or 6 px), lien vers la page, visuel `BrowserFrame` recadré. Prop `reverse` pour alterner. |
| `ProductTour` | Visite guidée | `Tabs` (Planning, Fiche séjour, Facture, Pilotage) + capture en fondu enchaîné 320 ms. Navigable au clavier (flèches). |
| `StatusPill` | Badge de statut métier | Reprend le §3.1.3. Point de 6 px + libellé. |
| `PlanningMock` | Maquette HTML du planning | Barre latérale (entrée active en `aubergine-100`), deux `KpiCard` compactes, grille 7 jours × 4 à 6 chambres, séjours en barres au fond doux avec liseré gauche de 3 px. `aria-hidden` + légende texte. |
| `KpiCard` | Indicateur | Libellé `caption` `brume-600`, valeur `stat` `aubergine-900`, variation en badge succès ou erreur. Données de démonstration signalées. |
| `DayTimeline` | « Une journée au comptoir » | 4 étapes (7 h, 11 h, 15 h, 23 h), ligne `border` avec points or, chaque étape = heure + titre + une phrase + icône. Horizontal ≥ 1024 px. |
| `IntegrationRow` | Intégrations | Logos en niveaux de gris (WuBook, Stripe « Bientôt », API REST, E-mail), couleur au survol, légende sous chaque logo. |
| `TrustStrip` | Bandeau de réassurance | 4 puces en pilule blanche bordée `brume-200` : icône 16 px `aubergine-700` + libellé court. Retour à la ligne, jamais de défilement animé. |
| `Testimonial` | Témoignage | Citation Plus Jakarta Sans 600 en 22 px avec guillemets décoratifs `or-400`, photo ou avatar, nom, fonction, hôtel, ville, nombre de chambres. Affiché **uniquement** avec un témoignage réel signé. |
| `PricingCard` | Offre tarifaire | Nom, prix `stat` + unité, phrase cible, CTA, liste d’inclus. Variante `featured` : bordure 2 px `aubergine-700`, badge « Recommandé » (`or-100` / `or-800`), `shadow-lg`, CTA `default`. |
| `ComparisonTable` | Comparatif des offres | `Table` shadcn, première colonne collante sur mobile, `Check` et `Minus` avec texte masqué pour lecteur d’écran. |
| `FaqList` | FAQ | `Accordion` + balisage `FAQPage` JSON-LD. |
| `CtaBand` | Bandeau d’appel final | Fond `aubergine-900` avec halo radial `aubergine-800`, cloche du logo en filigrane à 6 % d’opacité, `h2` blanc, `lead` `aubergine-200`, boutons `brand` + `onDark`. Rayon `2xl` dans un conteneur. |
| `DemoForm` | Formulaire de démo | Prénom et nom, e-mail, téléphone (optionnel), nom de l’hôtel, ville, nombre de chambres (`select` : 1-10, 11-25, 26-50, 51+), channel manager actuel (`select`), message (optionnel), consentement RGPD. Carte blanche, 2 colonnes ≥ 768 px. |
| `CodeBlock` | Exemples d’API | Fond `aubergine-950`, texte `brume-100`, coloration sobre (`or-300` pour les chaînes, `aubergine-300` pour les clés), bouton « Copier », onglets cURL / Python / JavaScript. |
| `Prose` | Contenus longs | `@tailwindcss/typography` réglé sur les tokens : liens `primary` soulignés, titres en Plus Jakarta Sans. |

#### 3.9.3 États communs

| État | Traitement |
| --- | --- |
| Survol | Changement de fond ou d’ombre en 120 ms, jamais de changement de taille |
| Focus clavier | Anneau `--ring` 2 px, décalage 2 px |
| Désactivé | Opacité 50 %, pas de survol |
| Chargement | Squelette `brume-100` en pulsation douce, ou `Loader2` dans le bouton |
| Erreur de champ | Bordure `--destructive`, message sous le champ avec `CircleAlert` 16 px, `aria-describedby` |
| Succès | Toast `sonner` + message persistant dans la page (le toast seul ne suffit pas) |

---

## 4. Architecture de l’information

### 4.1 Arborescence

```mermaid
flowchart TD
    A["Accueil /"] --> F["Fonctionnalités /fonctionnalites"]
    A --> T["Tarifs /tarifs"]
    A --> S["Sécurité /securite"]
    A --> R["Ressources"]
    A --> P["À propos /a-propos"]
    A --> D["Demander une démo /demo"]
    A --> X["Se connecter (application)"]
    F --> F1["Planning et réservations"]
    F --> F2["Facturation et taxe de séjour"]
    F --> F3["Channel manager WuBook"]
    F --> F4["Pilotage et analyses"]
    F --> F5["Équipe et relève"]
    F --> F6["API et intégrations /developpeurs"]
    R --> R1["Guides /guides"]
    R --> R2["Blog /blog"]
    R --> R3["Nouveautés /nouveautes"]
    R --> R4["FAQ /faq"]
    A --> L["Légal"]
    L --> L1["Mentions légales"]
    L --> L2["Confidentialité"]
    L --> L3["CGU et CGV"]
```

### 4.2 Inventaire des pages

| URL | Titre de page | Objectif | CTA principal | Priorité |
| --- | --- | --- | --- | --- |
| `/` | Logiciel de réception pour hôtels indépendants | Convaincre et convertir | Demander une démo | Lancement |
| `/fonctionnalites` | Fonctionnalités | Vue d’ensemble, aiguillage | Demander une démo | Lancement |
| `/fonctionnalites/planning-reservations` | Planning et réservations | Détail exploitation | Demander une démo | Lancement |
| `/fonctionnalites/facturation` | Facturation, devis et taxe de séjour | Détail facturation | Demander une démo | Lancement |
| `/fonctionnalites/channel-manager` | Synchronisation WuBook | Détail distribution | Demander une démo | Lancement |
| `/fonctionnalites/pilotage` | Pilotage, prévisions et veille tarifaire | Détail analyses | Demander une démo | Lancement |
| `/fonctionnalites/equipe` | Équipe, rôles et relève | Détail organisation | Demander une démo | Lancement |
| `/developpeurs` | API REST | Convaincre profils techniques et intégrateurs | Lire la documentation | Lancement |
| `/tarifs` | Tarifs | Lever le frein prix | Demander une démo | Lancement **[À définir]** |
| `/securite` | Sécurité et hébergement | Rassurer | Nous contacter | Lancement |
| `/demo` | Demander une démo | Conversion | Envoyer | Lancement |
| `/contact` | Contact | Support et questions | Envoyer | Lancement |
| `/a-propos` | À propos | Confiance, histoire | Demander une démo | Lancement |
| `/faq` | Questions fréquentes | Lever les objections | Demander une démo | Lancement |
| `/mentions-legales`, `/confidentialite`, `/cgu`, `/cgv` | Pages légales | Obligation légale | aucun | Lancement |
| `/nouveautes` | Nouveautés | Prouver que le produit avance | aucun | Phase 2 |
| `/guides`, `/guides/[slug]` | Guides pratiques | Référencement, expertise | Demander une démo | Phase 2 |
| `/blog`, `/blog/[slug]` | Blog | Référencement | Demander une démo | Phase 3 |
| `/404` | Page introuvable | Récupérer la visite | Retour à l’accueil | Lancement |

### 4.3 Navigation

**En-tête (desktop)**

```
[Logo]   Fonctionnalités ▾   Tarifs   Sécurité   Ressources ▾        Se connecter   [Demander une démo]
```

- **Fonctionnalités ▾** : méga-menu en 2 colonnes. « Au quotidien » (Planning et réservations, Facturation, Équipe et relève) et « Distribuer et piloter » (Channel manager, Pilotage, API). Chaque entrée = pastille d’icône + titre + une ligne de description. Pied du panneau : « Voir toutes les fonctionnalités → ».
- **Ressources ▾** : Guides, Nouveautés, FAQ, Documentation API.
- **Se connecter** pointe vers l’application **[URL à définir]**, dans le même onglet.
- Page courante : `aria-current="page"`, texte `aubergine-700` et soulignement or de 2 px.

**En-tête (mobile, < 1024 px)** : logo + bouton « Démo » compact + bouton menu (`Menu`, libellé accessible « Ouvrir le menu »). Le `Sheet` contient la navigation en accordéons, puis « Se connecter » et « Demander une démo » en pleine largeur.

**Pied de page**

| Produit | Ressources | Société | Légal |
| --- | --- | --- | --- |
| Fonctionnalités | Guides | À propos | Mentions légales |
| Planning et réservations | Nouveautés | Contact | Confidentialité |
| Facturation | FAQ | Demander une démo | CGU |
| Channel manager | Documentation API | | CGV |
| Pilotage | Statut du service **[optionnel]** | | |
| Tarifs | | | |

### 4.4 Parcours prioritaires

1. **Gérant curieux** (recherche « logiciel hôtel ») : Accueil → Fonctionnalités → Tarifs → Démo.
2. **Gérant qui change de logiciel** : Accueil → Channel manager → Facturation → FAQ (reprise des données) → Démo.
3. **Profil technique ou intégrateur** : Accueil → Développeurs → documentation `/api/v1/docs` → Contact.
4. **Client existant** : n’importe quelle page → Se connecter (toujours visible en une action).

Chaque page de fonctionnalité se termine par un lien vers la suivante et par le `CtaBand`. Aucune page n’est une impasse.

---

## 5. Landing page, section par section

| # | Section | Fond | Hauteur indicative (desktop) |
| --- | --- | --- | --- |
| 0 | En-tête | `aubergine-50` translucide | 72 px |
| 1 | Hero | `aubergine-50` + halo `aubergine-100` | ~ 720 px |
| 2 | Bandeau de réassurance | `aubergine-50` | 96 px |
| 3 | Une journée au comptoir | blanc | ~ 620 px |
| 4 | Fonctionnalités clés (bento) | `aubergine-50` | ~ 880 px |
| 5 | Visite guidée du produit | `aubergine-100` | ~ 800 px |
| 6 | Zoom facturation | blanc | ~ 620 px |
| 7 | Zoom channel manager | `aubergine-50` | ~ 620 px |
| 8 | Zoom pilotage | blanc | ~ 620 px |
| 9 | Équipe et sécurité | `aubergine-50` | ~ 540 px |
| 10 | Intégrations et API | blanc | ~ 480 px |
| 11 | Témoignage | `or-50` | ~ 400 px (masquée sans témoignage réel) |
| 12 | Aperçu des tarifs | `aubergine-50` | ~ 560 px |
| 13 | FAQ | blanc | ~ 620 px |
| 14 | Appel final | `aubergine-900` | ~ 400 px |
| 15 | Pied de page | `aubergine-950` | ~ 360 px |

Les textes proposés sont des premières versions prêtes à l’emploi. Les ajuster sans changer leur longueur de plus de 20 %.

### Section 1 · Hero

**Objectif** · dire en 5 secondes ce qu’est le produit, pour qui, et donner envie de le voir.

**Contenu**

- *Eyebrow* · LOGICIEL DE GESTION HÔTELIÈRE
- *H1* · Toute votre réception dans un seul **écran**. (soulignement or sur « écran »)
- *Lead* · Planning, réservations, factures, taxe de séjour et channel manager : Ma Réceptionniste réunit le travail du comptoir dans une application web simple, pensée pour les hôtels indépendants.
- *CTA* · « Demander une démo » (`default`, `lg`) + « Voir le produit » (`outline`, `lg`, ancre vers la section 5).
- *Micro-réassurance* en `caption` `muted-foreground` avec `Check` : « Démo de 30 minutes · Reprise de vos données accompagnée **[À valider]** · Sans engagement **[À valider]** ».
- *Visuel* · capture du **Planning** (semaine de l’Hôtel Panorama) dans un `BrowserFrame`, avec une petite `KpiCard` flottante en bas à gauche (« Arrivées du jour : 4 ») et une `StatusPill` « Réservation Internet importée » en haut à droite. Tant que l’app n’a pas migré vers la nouvelle palette, utiliser le `PlanningMock` HTML à la place de la capture.

**Mise en page**

- ≥ 1024 px : 2 colonnes (texte 5 colonnes, visuel 7 colonnes débordant jusqu’à `container-wide`). Visuel droit, sans inclinaison.
- < 1024 px : texte aligné à gauche, CTA empilés en pleine largeur sous 480 px, capture sous le texte, cartes flottantes masquées.

**Notes** · la capture du hero est l’élément LCP : `fetchpriority="high"`, pas de chargement différé, AVIF ≤ 140 Ko.

### Section 2 · Bandeau de réassurance

**Contenu** (`TrustStrip`, 4 pilules)

1. `RefreshCcw` · Connecté à WuBook
2. `ReceiptText` · Factures, avoirs et devis en PDF
3. `ShieldCheck` · Données isolées par établissement
4. `MapPin` · Hébergé en France **[À valider]**

Phase 2, avec l’accord des clients : rangée « Ils nous font confiance » de 4 à 6 noms d’hôtels en logo monochrome.

### Section 3 · Une journée au comptoir

**Objectif** · montrer que le produit suit la journée réelle du gérant.

- *Eyebrow* · AU QUOTIDIEN
- *H2* · Du premier café à l’audit de nuit.
- *Lead* · Chaque moment de la journée a son écran, et chaque écran parle votre langue.
- `DayTimeline` :
  1. **7 h · Départs** (`LogOut`) · Le dashboard liste les départs. Encaissez, éditez la facture, envoyez-la par e-mail, puis faites le check-out groupé des séjours soldés.
  2. **11 h · Réservations Internet** (`CloudDownload`) · Les réservations arrivent de WuBook. Validez-les, attribuez une chambre : planning et disponibilités se mettent à jour.
  3. **15 h · Arrivées** (`ConciergeBell`) · Check-in depuis la fiche séjour, délogement en un geste, relève de l’équipe par code à quatre chiffres.
  4. **23 h · Clôture** (`ChartLine`) · Recettes du jour, trésorerie et prévisions : vous savez où vous en êtes avant de fermer.

**Mise en page** · ≥ 1024 px : frise horizontale en 4 colonnes, heures en Plus Jakarta Sans 800 2rem `aubergine-700`. < 1024 px : frise verticale.

### Section 4 · Fonctionnalités clés

- *Eyebrow* · FONCTIONNALITÉS
- *H2* · Tout ce dont un hôtel indépendant a besoin. Rien de superflu.
- `BentoGrid` :

| Cellule | Taille | Titre | Texte | Visuel | Lien |
| --- | --- | --- | --- | --- | --- |
| 1 | 7 col. | Planning des chambres | Vos chambres et vos séjours sur la semaine, avec les statuts en couleur et les événements bloquants. | `PlanningMock` | `/fonctionnalites/planning-reservations` |
| 2 | 5 col. | Facturation complète | Devis, factures et avoirs en PDF, taxe de séjour calculée, envoi direct par e-mail. | Mini-capture d’une facture | `/fonctionnalites/facturation` |
| 3 | 3 col. | Channel manager | Disponibilités envoyées automatiquement à WuBook. | Pastille d’icône | `/fonctionnalites/channel-manager` |
| 4 | 3 col. | Pilotage | Indicateurs, prévisions, pick-up et veille tarifaire. | Pastille d’icône | `/fonctionnalites/pilotage` |
| 5 | 3 col. | Clients et e-mails | Fichier clients et échanges e-mail rattachés à chaque réservation. | Pastille d’icône | `/fonctionnalites/planning-reservations` |
| 6 | 3 col. | Équipe et relève | Rôles, codes à quatre chiffres, historique des actions. | Pastille d’icône | `/fonctionnalites/equipe` |

- Sous la grille, lien centré : « Voir toutes les fonctionnalités → ».

**Mise en page** · ≥ 1024 px comme ci-dessus. 768-1023 px : 2 colonnes, cellules 1 et 2 en pleine largeur. < 768 px : 1 colonne.

### Section 5 · Visite guidée du produit

- *Eyebrow* · VISITE GUIDÉE
- *H2* · Voyez Ma Réceptionniste comme vos équipes la verront.
- `ProductTour`, 4 onglets (capture + 2 annotations + une phrase) :
  - **Planning** · « Glissez un séjour pour le déloger, cliquez pour ouvrir sa fiche. »
  - **Fiche séjour** · « Occupants, consommations, règlements, e-mails : tout le séjour sur une page. »
  - **Facture** · « Une facture à votre modèle, prête à envoyer. »
  - **Pilotage** · « Taux d’occupation, prix moyen et recettes, jour par jour. »
- Sous la visite : CTA `default` « Demander une démo ».

**Mise en page** · onglets centrés au-dessus d’une capture `container-wide`. Mobile : onglets défilants, capture recadrée, annotations en liste.

**Phase 2** · courtes vidéos muettes (MP4/WebM, ≤ 1,5 Mo, 8-12 s, lecture au clic, jamais automatique avec mouvement réduit).

### Section 6 · Zoom facturation

(`FeatureSpotlight`, visuel à droite)

- *Eyebrow* · FACTURATION
- *H2* · Facturez sans ressaisir.
- *Lead* · Les nuits, les consommations et la taxe de séjour sont déjà dans la fiche. Il ne reste qu’à émettre.
- Points :
  - Devis, factures et avoirs générés en PDF depuis vos propres modèles.
  - Taxe de séjour calculée par adulte et par nuit, enfants exonérés.
  - Envoi direct par e-mail depuis la fiche séjour, échanges archivés.
  - Exports des recettes pour votre comptable.
- Lien · « Découvrir la facturation → »
- *Visuel* · facture PDF de l’Hôtel Panorama recadrée, annotation « Taxe de séjour calculée automatiquement ».

### Section 7 · Zoom channel manager

(`FeatureSpotlight`, visuel à gauche)

- *Eyebrow* · DISTRIBUTION
- *H2* · Vos disponibilités à jour partout, sans y penser.
- *Lead* · Ma Réceptionniste se connecte au channel manager WuBook, qui diffuse vos disponibilités sur Booking.com, Expedia et vos autres canaux.
- Points :
  - Import de vos types de chambres WuBook en un clic.
  - Envoi automatique des disponibilités après chaque modification, uniquement des écarts.
  - Disponibilités retenues tant qu’une réservation Internet attend, pour éviter la surréservation.
  - Réservations Internet importées et prêtes à valider.
- *Visuel* · schéma : `Ma Réceptionniste` ⇄ `WuBook` → logos OTA en niveaux de gris, traits `aubergine-400`, flèches animées une seule fois. Mention : « Booking.com et Expedia sont des marques de leurs propriétaires respectifs. »

### Section 8 · Zoom pilotage

(`FeatureSpotlight`, visuel à droite)

- *Eyebrow* · PILOTAGE
- *H2* · Les bons chiffres, au bon moment.
- Points :
  - Dashboard du jour : arrivées, départs, chambres à préparer.
  - Prévisions et pick-up pour anticiper les semaines à venir.
  - Recettes, trésorerie et audit.
  - Veille tarifaire : suivez les prix de vos concurrents et votre positionnement.
- *Visuel* · 3 `KpiCard` (Taux d’occupation, Prix moyen, RevPAR) au-dessus d’une capture de l’écran Pilotage, graphiques en `--chart-1` et `--chart-2`. Mention « Données de démonstration ».

### Section 9 · Équipe et sécurité

- *Eyebrow* · ÉQUIPE ET SÉCURITÉ
- *H2* · Chacun son accès. Vos données restent les vôtres.
- 2 colonnes de 3 `FeatureCard` compactes :
  - **Équipe** · Rôles administrateur et réception · Relève par code à quatre chiffres · Historique de chaque modification.
  - **Sécurité** · Données isolées par établissement au niveau de la base · Connexion chiffrée (HTTPS) · Sauvegardes chiffrées **[fréquence à valider]**.
- Lien · « Tout savoir sur la sécurité → » (`/securite`).

### Section 10 · Intégrations et API

- *Eyebrow* · INTÉGRATIONS
- *H2* · Branché sur vos outils.
- `IntegrationRow` : WuBook (disponible) · Stripe (badge « Bientôt ») · API REST (disponible) · E-mail de l’hôtel (disponible).
- Encart développeur (≥ 1024 px) : `CodeBlock` court (`GET /api/v1/reservations` avec `Authorization: Bearer …`) + « 96 opérations, 22 permissions granulaires, journal d’appels. » + lien « Documentation de l’API → ».

### Section 11 · Témoignage

**Masquée tant qu’aucun témoignage réel et signé n’existe.** Un seul `Testimonial` : citation de 2 à 3 phrases sur un bénéfice mesurable, photo du gérant, « Prénom Nom, gérant de l’Hôtel X (Ville), N chambres ». Fond `or-50`, guillemet décoratif `or-400` de 80 px.

### Section 12 · Aperçu des tarifs

- *Eyebrow* · TARIFS
- *H2* · Un prix clair, adapté à la taille de votre hôtel.
- 3 `PricingCard` résumées, celle du milieu en `featured`. **Contenu [À définir]**.
- Sous les cartes : « Tous les plans incluent les mises à jour, l’hébergement et le support par e-mail. **[À valider]** » + « Comparer les offres → ».

Si les tarifs ne sont pas publics : encart unique « Tarif sur devis, selon le nombre de chambres » + CTA « Recevoir une proposition ».

### Section 13 · FAQ

(`FaqList`, 6 à 8 questions, réponses à finaliser)

1. Faut-il installer quelque chose ? *Non : Ma Réceptionniste fonctionne dans le navigateur, sur ordinateur, tablette et téléphone.*
2. Est-ce compatible avec mon channel manager ? *Ma Réceptionniste est connecté à WuBook. Pour un autre channel manager, contactez-nous.*
3. Peut-on reprendre les données de mon logiciel actuel ? *Des imports existent déjà. Nous étudions votre cas pendant la démo.* **[À valider]**
4. Mes factures sont-elles personnalisables ? *Oui : les modèles de facture, d’avoir et de devis reprennent votre identité.*
5. Comment est calculée la taxe de séjour ? *Par adulte et par nuit selon votre tarif, enfants exonérés, paramétrable.*
6. Où sont hébergées mes données ? *En France* **[À valider]**, *isolées de celles des autres établissements.*
7. Combien de personnes peuvent utiliser le logiciel ? **[À définir selon les tarifs]**
8. Le logiciel est-il conforme à la réglementation sur les logiciels de caisse ? **[À valider, voir §1.5. Ne pas publier sans réponse vérifiée.]**

**Mise en page** · ≥ 1024 px : titre + lien « Toutes les questions » à gauche (4 colonnes), accordéon à droite (8). Mobile : empilé.

### Section 14 · Appel final

(`CtaBand`)

- *H2* (blanc) · Prêt à simplifier votre réception ?
- *Lead* (`aubergine-200`) · Montrez-nous votre hôtel : nous vous montrons Ma Réceptionniste avec vos chambres, en 30 minutes.
- CTA · « Demander une démo » (`brand`, `lg`) + « Nous écrire » (`onDark`, `lg`).

### Section 15 · Pied de page

Voir §4.3. Au-dessus des colonnes : logo sombre + « Le logiciel de réception des hôtels indépendants. » ; à droite, e-mail de contact **[À définir]**.

---

## 6. Pages principales

### 6.1 Fonctionnalités (hub) · `/fonctionnalites`

1. **Hero court** (`aubergine-50`) · *H1* « Tout le travail du comptoir, au même endroit. » + *lead* + CTA démo. Rangée de 6 pastilles d’icônes ancrées vers les blocs.
2. **Blocs par domaine** en `FeatureSpotlight` alterné : *eyebrow*, *h2*, 3 points, « En savoir plus → », capture recadrée.
3. **Récapitulatif** de toutes les fonctionnalités par domaine : `Accordion` sur mobile, grille de 3 colonnes ≥ 1024 px (inventaire du §1.1).
4. **CtaBand**.

### 6.2 Gabarit des pages de fonctionnalité · `/fonctionnalites/[slug]`

| Bloc | Contenu | Composants |
| --- | --- | --- |
| Fil d’Ariane | Accueil › Fonctionnalités › Nom | `Breadcrumb` |
| Hero | *Eyebrow* (domaine), *H1* orienté bénéfice, *lead*, CTA démo, capture principale | `SectionHeader`, `BrowserFrame` |
| Problème | 3 cartes « Sans Ma Réceptionniste », ton neutre, sans dénigrer de concurrent | `Card` |
| Comment ça marche | 3 à 4 étapes numérotées (pastilles `aubergine-700`), capture recadrée chacune | `FeatureSpotlight` |
| Détails | 6 à 9 `FeatureCard` compactes | `FeatureCard` |
| Questions | 3 à 4 questions propres au sujet | `FaqList` |
| Suite | Carte vers la fonctionnalité suivante | `Card` + `link` |
| Appel final | | `CtaBand` |

**Contenu de départ par page**

| Page | H1 proposé | Points clés à détailler |
| --- | --- | --- |
| Planning et réservations | Votre hôtel d’un seul regard. | Grille semaine, statuts, événements et blocages, délogement, check-in et check-out groupé, fiche séjour (occupants, consommations, notes, étiquettes), recherche de réservations, fichier clients, e-mails rattachés |
| Facturation | Des factures justes, du premier coup. | Devis, factures, avoirs, modèles ODT personnalisés, PDF archivés, envoi direct, modes de paiement et règlements, taxe de séjour, produits et consommations récurrentes, exports de recettes |
| Channel manager | Fini la double saisie des disponibilités. | Import des types WuBook, envoi par écarts, synchronisation différée automatique, protection surréservation, réservations Internet à valider, environnement de test sans écriture |
| Pilotage | Pilotez votre hôtel avec vos vrais chiffres. | Dashboard, pilotage (occupation, prix moyen, RevPAR), prévisions et pick-up, statistiques, recettes, trésorerie et audit, veille tarifaire (compset, import CSV, positionnement) |
| Équipe | Chacun son rôle, la relève en quatre chiffres. | Comptes, rôles, codes à quatre chiffres, verrouillage de session, historique des modifications, réinitialisation de mot de passe par e-mail |

### 6.3 Développeurs · `/developpeurs`

1. **Hero** (`aubergine-900`, classe `.surface-sombre`) · *H1* « Une API REST pour connecter votre hôtel. » + *lead* « 96 opérations documentées, 22 permissions granulaires, un journal de chaque appel. » + CTA `brand` « Documentation interactive » (vers `/api/v1/docs` de l’app **[URL à définir]**) + `CodeBlock` à onglets.
2. **Principes** · 4 cartes : authentification par clé (`Authorization: Bearer`), permissions par domaine en lecture/écriture, quota par clé (120 requêtes/min par défaut), traçabilité (chaque écriture apparaît dans l’historique de la réservation sous `API · nom de la clé`).
3. **Domaines couverts** · `Table` des permissions reprise de `docs/api.md`.
4. **Démarrer en 3 étapes** · activer l’API dans Paramètres → API, créer une clé avec ses permissions, faire le premier appel.
5. **Cas d’usage** · serrures connectées, export comptable, tableau de bord maison, site de réservation directe **[exemples à valider]**.
6. **CtaBand** « Parlons de votre intégration ».

### 6.4 Tarifs · `/tarifs`

1. **Hero** centré · *H1* « Des tarifs simples, sans surprise. » + `ToggleGroup` Mensuel / Annuel (badge « −X % » **[À définir]**).
2. **3 `PricingCard`** **[contenu à définir]**. Structure suggérée : *Essentiel* (petits établissements), *Hôtel* (recommandé : channel manager et analyses), *Sur mesure* (plusieurs établissements, API, accompagnement).
3. **ComparisonTable** par domaine (lignes = fonctionnalités du §1.1).
4. **Toujours inclus** · hébergement, mises à jour, sauvegardes, support **[à valider]**.
5. **FAQ tarifaire** · engagement, changement d’offre, reprise des données, facturation.
6. **CtaBand**.

### 6.5 Sécurité et hébergement · `/securite`

Ton factuel ; chaque affirmation vérifiable dans `deploy/VPS.md` et le code.

1. **Hero** · *H1* « Vos données sont protégées. Voici comment. »
2. **Isolation** · chaque établissement est isolé au niveau de la base (PostgreSQL Row-Level Security), l’application tourne avec un rôle sans privilège de contournement. Schéma illustré.
3. **Chiffrement** · HTTPS avec HSTS, secrets d’intégration chiffrés au repos (jetons WuBook), mots de passe hachés.
4. **Documents** · factures et devis stockés dans un espace objet cloisonné par hôtel, conversion PDF dans un service isolé sans accès Internet.
5. **Sauvegardes** · sauvegardes chiffrées automatiques (restic) **[fréquence et rétention à valider]**.
6. **Accès** · rôles, codes de relève, verrouillage de session, historique des actions, journal des appels API.
7. **Hébergement** · France, OVHcloud **[à valider pour l’offre commerciale]**.
8. **RGPD** · lien vers la politique de confidentialité, contact **[À définir]**.
9. **Signalement de vulnérabilité** · adresse **[À définir]** + `/.well-known/security.txt`.

### 6.6 Demander une démo · `/demo`

- 2 colonnes ≥ 1024 px : à gauche (5 col.) *H1* « Voyons votre hôtel ensemble. », déroulé en 3 étapes (vous décrivez votre hôtel, nous montrons le produit avec vos chambres, nous répondons à vos questions), durée 30 min, coordonnées directes. À droite (7 col.) `DemoForm` sur carte blanche.
- Après envoi : formulaire remplacé par une confirmation (+ `sonner`), lien optionnel de prise de rendez-vous **[outil à définir, auto-hébergé de préférence]**.
- En-tête complet, sans le bouton « Demander une démo » sur cette page.

### 6.7 Contact · `/contact`

Formulaire court (nom, e-mail, sujet en `select` : Question commerciale, Support client, Partenariat, Autre ; message ; consentement). Encart : e-mail, téléphone **[À définir]**, horaires du support, « Vous êtes client ? Se connecter ».

### 6.8 À propos · `/a-propos`

1. *H1* « Né derrière un comptoir d’hôtel. » **[à adapter à l’histoire réelle]**.
2. Histoire : un outil construit au contact d’un hôtel en exploitation, à Grasse d’après `deploy/VPS.md` **[à valider avant publication]**. C’est aussi l’origine de la couleur aubergine.
3. Valeurs (3 cartes) : *Le métier d’abord*, *La simplicité*, *La transparence*.
4. Photo de l’équipe ou du fondateur **[optionnelle]**.
5. **CtaBand**.

### 6.9 Ressources

- **Nouveautés** · `/nouveautes` : liste chronologique, badge de catégorie (Nouveau, Amélioré, Corrigé), capture si utile. Source : historique git réécrit pour les hôteliers.
- **Guides** · `/guides` : « Calculer et déclarer la taxe de séjour », « Éviter les surréservations avec un channel manager », « Comprendre le pick-up hôtelier », « Préparer l’audit de nuit ». Gabarit `Prose`, sommaire collant ≥ 1280 px, temps de lecture, date de mise à jour, CTA final.
- **Blog** · même gabarit (phase 3).
- **FAQ** · `/faq` : toutes les questions par thème (Démarrage, Fonctionnalités, Tarifs, Sécurité, Support), recherche côté client.

### 6.10 Pages légales

Gabarit `Prose` sur `container-prose`, sans visuel, date de mise à jour, sommaire ancré. Contenus **[à rédiger avec un professionnel]** : mentions légales, confidentialité, CGU, CGV.

### 6.11 Page 404

Illustration au trait de la cloche (§2.5), *H1* « Cette chambre n’existe pas. », « La page que vous cherchez a peut-être changé d’adresse. », boutons « Retour à l’accueil » et « Voir les fonctionnalités ».

---

## 7. Responsive

### 7.1 Points de rupture (Tailwind par défaut)

| Nom | Min | Cible | Comportements clés |
| --- | --- | --- | --- |
| base | 0 | Téléphones (360-639 px) | 1 colonne, CTA pleine largeur sous 480 px, menu `Sheet`, captures recadrées |
| `sm` | 640 px | Grands téléphones | CTA côte à côte |
| `md` | 768 px | Tablettes portrait | Grilles 2 colonnes, formulaires 2 colonnes |
| `lg` | 1024 px | Tablettes paysage, petits portables | Navigation complète, texte + visuel côte à côte, frise horizontale |
| `xl` | 1280 px | Ordinateurs | Marges 40 px, sommaire collant des guides |
| `2xl` | 1536 px | Grands écrans | Contenu plafonné à 1360 px, seul le fond s’étend |

Concevoir en **mobile d’abord**. Tester à 360, 390, 768, 1024, 1280 et 1440 px, plus un zoom navigateur à 200 %.

### 7.2 Règles par composant

| Composant | Mobile | Desktop |
| --- | --- | --- |
| En-tête | 64 px, logo, bouton « Démo » compact, menu | 72 px, navigation complète |
| Hero | Texte puis capture | 2 colonnes, capture qui déborde à droite |
| `BentoGrid` | 1 colonne | 12 colonnes |
| `FeatureSpotlight` | Texte puis visuel, toujours dans cet ordre | Alternance gauche/droite |
| `ProductTour` | Onglets défilants, annotations en liste | Onglets centrés, annotations sur l’image |
| `DayTimeline` | Verticale | Horizontale |
| `PricingCard` | Empilées, `featured` en premier | 3 colonnes, `featured` au centre surélevée de 16 px |
| `ComparisonTable` | Défilement horizontal, 1re colonne collante | Tableau complet, en-tête collant |
| `CodeBlock` | Défilement horizontal, pas de retour à la ligne | Largeur 50 % |
| Pied de page | Colonnes en accordéon | 4 colonnes |

### 7.3 Règles générales

- Cibles tactiles ≥ 44 × 44 px, espacées d’au moins 8 px.
- Aucun contenu exclusif au survol : tout est accessible au toucher et au clavier.
- Images responsives via `srcset` et `sizes` (640, 960, 1280, 1920 px), captures mobiles dédiées pour le hero si nécessaire.
- Pas de défilement horizontal de page, quel que soit l’écran.
- Polices fluides en `clamp()` (§3.2.2), jamais de taille en `vw` seule.

---

## 8. Accessibilité

Objectif : **WCAG 2.2 niveau AA** et **RGAA 4.1**, vérifiés avant chaque mise en production.

### 8.1 Structure

- `lang="fr"` sur `<html>`, titre de page unique (`Facturation hôtelière · Ma Réceptionniste`).
- Repères : `<header>`, `<nav aria-label="Principale">`, `<main id="contenu">`, `<footer>`. Lien d’évitement « Aller au contenu » visible au focus, premier élément de la page.
- Un seul `h1`, hiérarchie de titres sans saut, listes balisées en `<ul>`.

### 8.2 Couleurs et lisibilité

- Contrastes du §3.1.5 : texte ≥ 4,5:1, grand texte et composants d’interface ≥ 3:1.
- L’information n’est jamais portée par la couleur seule : les statuts ont un libellé, les variations de KPI un signe et une icône.
- Texte agrandissable à 200 % sans perte ; mise en page fonctionnelle à 320 px de large.

### 8.3 Clavier et focus

- Tout est utilisable au clavier, dans l’ordre visuel. Ne pas casser le comportement des composants Radix (menus, onglets, accordéons, dialogues).
- Focus visible partout (§3.6), jamais `outline: none` sans remplacement.
- `Sheet` et `Dialog` piègent le focus et le rendent au déclencheur à la fermeture.
- L’en-tête collant ne masque pas l’élément focalisé (`scroll-padding-top: 88px`).

### 8.4 Médias

- Chaque capture a un `alt` qui décrit ce qu’elle prouve (« Planning de la semaine avec 13 chambres et des séjours colorés selon leur statut »).
- Images décoratives (halo, filigrane) : `alt=""` ou `aria-hidden="true"`.
- Vidéos : sans son, contrôles visibles, pause possible, pas de lecture automatique avec `prefers-reduced-motion`.
- `PlanningMock` et graphiques illustratifs : `aria-hidden="true"` + légende texte équivalente.

### 8.5 Formulaires

- `<label>` visible pour chaque champ (pas de placeholder seul). Obligatoires signalés par « (obligatoire) ».
- `autocomplete` renseigné (`name`, `email`, `tel`, `organization`, `address-level2`).
- Erreurs sous le champ (`aria-describedby`), résumé en tête de formulaire avec liens, focus déplacé sur le résumé à l’envoi.
- Confirmation annoncée par une région `aria-live="polite"`.
- Pas de CAPTCHA visuel : champ piège, délai minimal et limitation de débit côté serveur.

### 8.6 Contrôles

- axe-core automatisé sur chaque page (CI), zéro violation « serious » ou « critical ».
- Test manuel trimestriel au clavier seul, avec NVDA et VoiceOver.
- Déclaration d’accessibilité en pied de page si le site y est soumis **[à vérifier]**.

---

## 9. Recommandations techniques

### 9.1 Stack recommandée

| Besoin | Choix | Pourquoi |
| --- | --- | --- |
| Framework | **Astro 5** (sortie statique) | Site de contenu : HTML statique, zéro JS par défaut, très bon LCP. Collections MDX pour guides, nouveautés et blog. |
| Composants interactifs | **React 19** en îlots + **shadcn/ui** (Radix) | Compatibilité shadcn. Les composants sans interaction sont rendus en HTML statique. |
| Styles | **Tailwind CSS v4** (`@tailwindcss/vite`) + `@tailwindcss/typography` | Format attendu par shadcn/ui, tokens en variables CSS. |
| Icônes | `lucide-react` (îlots) et `@lucide/astro` (statique) | Même jeu d’icônes partout. |
| Polices | `@fontsource-variable/plus-jakarta-sans`, `@fontsource-variable/inter`, `@fontsource/jetbrains-mono` | Auto-hébergées, sous-ensembles latins. |
| Images | `astro:assets` (`<Picture>`) | AVIF/WebP, dimensions explicites, `srcset` automatique. |
| Formulaires | Point d’entrée serveur minimal (`@astrojs/node` en mode hybride, ou petit service dédié) qui envoie un e-mail via le SMTP déjà prévu dans l’app | Pas de dépendance à un service tiers hors UE. |
| Mesure d’audience | **Plausible** ou **Umami** auto-hébergé | Sans cookie, donc sans bannière (exemption à confirmer selon la configuration). |
| Hébergement | Fichiers statiques servis par **Caddy** sur le VPS, bloc de site dédié | Infrastructure déjà en place (`deploy/Caddyfile`), certificats automatiques. |

**Alternative** · Next.js (App Router, `output: "export"`) si l’équipe préfère un seul écosystème React. Astro reste conseillé pour un site éditorial : moins de JavaScript, meilleures performances.

> [!NOTE]
> `website/` est un projet front-end indépendant de l’application Python, avec son propre `package.json`. Il n’importe rien de `src/`.

### 9.2 Structure du dossier

```
website/
├── DESIGN.md                    ← ce document
├── README.md                    ← installation, scripts, déploiement
├── package.json
├── astro.config.mjs
├── components.json              ← configuration shadcn/ui (annexe 11.2)
├── tsconfig.json
├── public/
│   ├── brand/                   ← logos aubergine et or (déjà présents)
│   ├── og/                      ← images Open Graph générées
│   ├── robots.txt
│   └── .well-known/security.txt
├── scripts/
│   └── captures.ts              ← génération des captures (Playwright, §9.6)
└── src/
    ├── styles/globals.css       ← tokens (annexe 11.1)
    ├── layouts/
    │   ├── BaseLayout.astro     ← <head>, SEO, en-tête, pied de page
    │   └── ProseLayout.astro    ← guides, blog, légal
    ├── components/
    │   ├── ui/                  ← composants shadcn générés
    │   └── marketing/           ← composants du §3.9.2
    ├── content/
    │   ├── guides/*.mdx
    │   ├── nouveautes/*.mdx
    │   ├── blog/*.mdx
    │   └── faq.yaml
    ├── data/
    │   ├── navigation.ts        ← en-tête et pied de page
    │   ├── fonctionnalites.ts   ← source unique des fonctionnalités
    │   └── tarifs.ts
    ├── assets/captures/         ← captures AVIF/PNG
    └── pages/
        ├── index.astro
        ├── fonctionnalites/index.astro
        ├── fonctionnalites/[slug].astro
        ├── developpeurs.astro
        ├── tarifs.astro
        ├── securite.astro
        ├── demo.astro
        ├── contact.astro
        ├── a-propos.astro
        ├── faq.astro
        ├── nouveautes/…
        ├── guides/…
        ├── mentions-legales.astro
        ├── confidentialite.astro
        ├── cgu.astro
        ├── cgv.astro
        └── 404.astro
```

**Une source de vérité par donnée** · les fonctionnalités vivent dans `data/fonctionnalites.ts` et alimentent le bento, le hub, le méga-menu et le comparatif.

### 9.3 Performance

| Indicateur | Budget (mobile, 4G simulée) |
| --- | --- |
| LCP | < 2,0 s |
| CLS | < 0,05 |
| INP | < 150 ms |
| JavaScript de la landing (compressé) | < 80 Ko |
| Poids total de la landing | < 900 Ko |
| Image du hero | < 140 Ko (AVIF) |
| Polices | 2 fichiers `woff2` préchargés (Plus Jakarta Sans, Inter) ; JetBrains Mono uniquement sur `/developpeurs` |
| Lighthouse | ≥ 95 dans les 4 catégories |

- Hydratation : `client:visible` pour `ProductTour` et `Carousel` ; `client:idle` pour le menu mobile ; tout le reste sans directive.
- `font-display: swap` + métriques de repli ajustées (`size-adjust`).
- Compression zstd/gzip déjà activée dans Caddy ; `Cache-Control: public, max-age=31536000, immutable` pour les ressources versionnées.

### 9.4 SEO

- Langue unique `fr-FR`.
- Par page : `title` (≤ 60 caractères), `meta description` (≤ 155), `canonical`, Open Graph et Twitter Card avec image 1200 × 630 générée (fond `aubergine-900`, titre Plus Jakarta Sans blanc, filet or, logo sombre).
- JSON-LD : `Organization`, `SoftwareApplication` (`applicationCategory: "BusinessApplication"`, sans `aggregateRating` tant qu’il n’y a pas d’avis réels), `FAQPage`, `BreadcrumbList`, `Article`.
- `sitemap.xml` (`@astrojs/sitemap`), `robots.txt`. L’application reste en `noindex`.
- Mots-clés : *logiciel hôtel indépendant*, *logiciel de réception hôtel*, *PMS hôtel*, *logiciel facturation hôtel*, *taxe de séjour logiciel*, *channel manager WuBook*, *planning chambres hôtel*.
- URLs en français, sans accent, minuscules et tirets.

### 9.5 Mise en œuvre des tokens avec shadcn/ui

1. `npx shadcn@latest init` (style `new-york`, couleur de base `neutral`, variables CSS activées).
2. Remplacer le contenu de `src/styles/globals.css` par l’annexe 11.1.
3. Ajouter les variantes `brand` et `onDark` à `components/ui/button.tsx` et les variantes de statut à `badge.tsx` (annexe 11.3).
4. Jamais de couleur en dur dans un composant : `bg-primary`, `text-muted-foreground`, `bg-brand`, `text-brand-text`, `bg-aubergine-900`, etc.

### 9.6 Captures d’écran automatisées

1. Lancer l’app sur une base de démonstration : `DATABASE_URL=sqlite:////tmp/demo.db uv run python scripts/donnees_exemple.py`, puis `uv run ma-receptionniste`.
2. `website/scripts/captures.ts` (Playwright) se connecte avec le compte de démonstration, visite `/`, `/dashboard`, une fiche séjour, `/devis-factures`, `/analyse/pilotage`, et enregistre chaque écran en 1440 × 900 et 390 × 844, `deviceScaleFactor: 2`.
3. Conversion en AVIF et WebP, dépôt dans `src/assets/captures/`.
4. Relancer à chaque version notable, et **obligatoirement après la migration de l’app vers la palette aubergine**.

### 9.7 Qualité

- `astro check` + TypeScript strict.
- Prettier + `prettier-plugin-tailwindcss`.
- Playwright (navigation, formulaire de démo, menu mobile) + `@axe-core/playwright` + Lighthouse CI avec les budgets du §9.3.
- Vérification des liens morts au build.
- Revue de contenu : chaque affirmation renvoie à une ligne du §1.1 ou du §1.5 validée.

### 9.8 Conformité

- Aucun cookie de mesure ni script tiers par défaut. Tout outil tiers ajouté plus tard passe par un consentement préalable.
- Formulaires : finalité indiquée, durée de conservation, lien vers la politique de confidentialité, case de consentement non pré-cochée pour la prospection.
- En-têtes de sécurité identiques à ceux de l’app dans Caddy (HSTS, `nosniff`, `Referrer-Policy`) + `Content-Security-Policy` stricte.

---

## 10. Plan de livraison et checklist de lancement

### 10.1 Phases

| Phase | Contenu | Condition de fin |
| --- | --- | --- |
| 0. Décisions | Domaine, tarifs, affirmations du §1.5, e-mail de contact, outil de rendez-vous | Toutes les cases **[À définir]** du lancement tranchées |
| 1. Fondations | Projet Astro, tokens, polices, `BaseLayout`, en-tête, pied de page, composants shadcn, variantes | Page de démonstration des composants validée au clavier et en mouvement réduit |
| 2. Migration de l’app | Palette aubergine dans `theme.py`, logos, couleurs en dur (§11.4) | App et site visuellement cohérents |
| 3. Captures | Script Playwright, captures desktop et mobile | Captures AVIF à jour |
| 4. Landing | Sections 1 à 15 | Budgets du §9.3 tenus, zéro violation axe |
| 5. Pages | Fonctionnalités, Développeurs, Tarifs, Sécurité, Démo, Contact, À propos, FAQ, légal, 404 | Parcours du §4.4 testés |
| 6. Mise en ligne | Bloc Caddy, DNS, sitemap, mesure d’audience, formulaire branché | Checklist ci-dessous complète |
| 7. Contenus | Nouveautés, guides, premiers témoignages | Cadence éditoriale définie |

### 10.2 Checklist de lancement

- [ ] Toutes les affirmations correspondent au §1.1 ou à une ligne validée du §1.5.
- [ ] Aucun chiffre, logo client ou témoignage inventé.
- [ ] Contrastes vérifiés (§3.1.5), navigation complète au clavier, lecteur d’écran testé.
- [ ] Lighthouse ≥ 95 sur la landing, Démo, Tarifs (mobile).
- [ ] Formulaire de démo : envoi réel reçu, anti-spam actif, confirmation accessible.
- [ ] Lien « Se connecter » vers l’application en production.
- [ ] Mentions légales, confidentialité, CGU, CGV publiées.
- [ ] `sitemap.xml`, `robots.txt`, `security.txt`, images Open Graph, favicon en place.
- [ ] Texte des logos vectorisé.
- [ ] Captures générées depuis la base de démonstration, après migration de l’app.

---

## 11. Annexes

### 11.1 `globals.css` complet

À placer dans `website/src/styles/globals.css`. Format Tailwind CSS v4 + shadcn/ui.

```css
@import "tailwindcss";
@import "tw-animate-css";
@plugin "@tailwindcss/typography";

@custom-variant dark (&:where(.dark, .dark *));

/* ───────────── Primitives ───────────── */
@theme {
  --font-display: "Plus Jakarta Sans Variable", "Inter Variable", "Segoe UI", system-ui, sans-serif;
  --font-sans: "Inter Variable", "Segoe UI", system-ui, -apple-system, sans-serif;
  --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace;

  /* Aubergine : #4b2e5e = 700 (carré du logo) */
  --color-aubergine-50: oklch(0.981 0.004 314.8);  /* #faf8fb */
  --color-aubergine-100: oklch(0.958 0.011 308.3); /* #f3eff7 */
  --color-aubergine-200: oklch(0.906 0.023 308.2); /* #e4dcec */
  --color-aubergine-300: oklch(0.825 0.043 307.2); /* #cdbfdc */
  --color-aubergine-400: oklch(0.686 0.071 306.4); /* #a58fbd */
  --color-aubergine-500: oklch(0.553 0.087 305.8); /* #7f659b */
  --color-aubergine-600: oklch(0.449 0.099 306.3); /* #634580 */
  --color-aubergine-700: oklch(0.359 0.087 310.6); /* #4b2e5e */
  --color-aubergine-800: oklch(0.307 0.070 311.5); /* #3b2449 */
  --color-aubergine-900: oklch(0.270 0.062 308.8); /* #2f1d3d */
  --color-aubergine-950: oklch(0.214 0.041 306.3); /* #1e1428 */

  /* Or : #d9a55b = 400 (poignée et socle du logo) */
  --color-or-50: oklch(0.980 0.010 81.8);   /* #fcf8f1 */
  --color-or-100: oklch(0.952 0.026 82.4);  /* #f8eedc */
  --color-or-200: oklch(0.899 0.056 82.9);  /* #f0dbb4 */
  --color-or-300: oklch(0.832 0.087 79.9);  /* #e6c286 */
  --color-or-400: oklch(0.755 0.110 74.5);  /* #d9a55b */
  --color-or-500: oklch(0.672 0.113 72.9);  /* #c08a3e */
  --color-or-600: oklch(0.567 0.099 72.1);  /* #9a6c2c */
  --color-or-700: oklch(0.479 0.082 71.6);  /* #7a5523 */
  --color-or-800: oklch(0.395 0.065 71.5);  /* #5c401b */
  --color-or-900: oklch(0.309 0.047 72.0);  /* #3f2c13 */

  /* Brume : neutres teintés de violet */
  --color-brume-50: oklch(0.983 0.003 308.4);  /* #faf9fb */
  --color-brume-100: oklch(0.963 0.004 301.4); /* #f3f2f5 */
  --color-brume-200: oklch(0.923 0.009 308.4); /* #e7e4ea */
  --color-brume-300: oklch(0.860 0.013 306.0); /* #d3cfd8 */
  --color-brume-400: oklch(0.718 0.020 306.6); /* #a7a1ae */
  --color-brume-500: oklch(0.577 0.024 306.6); /* #7d7685 */
  --color-brume-600: oklch(0.462 0.028 304.0); /* #5c5566 */
  --color-brume-700: oklch(0.381 0.023 302.8); /* #45404d */
  --color-brume-800: oklch(0.287 0.021 305.7); /* #2d2833 */
  --color-brume-900: oklch(0.222 0.018 305.1); /* #1d1922 */

  /* Statuts métier (consultations.py) */
  --color-statut-option: oklch(0.509 0.103 70.8);         /* #8a5a12 */
  --color-statut-option-fond: oklch(0.957 0.023 84.6);    /* #f8f0e0 */
  --color-statut-confirme: oklch(0.464 0.082 160.2);      /* #276749 */
  --color-statut-confirme-fond: oklch(0.950 0.016 160.6); /* #e6f2eb */
  --color-statut-encours: oklch(0.359 0.087 310.6);       /* #4b2e5e */
  --color-statut-encours-fond: oklch(0.958 0.011 308.3);  /* #f3eff7 */
  --color-statut-parti: oklch(0.462 0.028 304.0);         /* #5c5566 */
  --color-statut-parti-fond: oklch(0.963 0.004 301.4);    /* #f3f2f5 */
  --color-statut-annule: oklch(0.465 0.147 24.9);         /* #9b2c2c */
  --color-statut-annule-fond: oklch(0.948 0.020 17.5);    /* #fbe9e9 */
  --color-statut-noshow: oklch(0.399 0.058 225.0);        /* #1f4e5f */
  --color-statut-noshow-fond: oklch(0.942 0.011 217.5);   /* #e4eef1 */

  --radius-2xl: 1.25rem;

  --shadow-xs: 0 1px 2px 0 oklch(0.270 0.062 308.8 / 0.06);
  --shadow-sm: 0 1px 3px 0 oklch(0.270 0.062 308.8 / 0.08), 0 1px 2px -1px oklch(0.270 0.062 308.8 / 0.08);
  --shadow-md: 0 4px 12px -2px oklch(0.270 0.062 308.8 / 0.10), 0 2px 4px -2px oklch(0.270 0.062 308.8 / 0.06);
  --shadow-lg: 0 12px 32px -8px oklch(0.270 0.062 308.8 / 0.16), 0 4px 8px -4px oklch(0.270 0.062 308.8 / 0.08);
  --shadow-xl: 0 32px 64px -16px oklch(0.270 0.062 308.8 / 0.22), 0 12px 24px -8px oklch(0.270 0.062 308.8 / 0.10);

  --ease-out: cubic-bezier(0.22, 1, 0.36, 1);
  --ease-in-out: cubic-bezier(0.65, 0, 0.35, 1);

  --container-prose: 45rem;
  --container-narrow: 60rem;
  --container-site: 75rem;
  --container-wide: 85rem;
}

/* ───────────── Tokens sémantiques (shadcn/ui) ───────────── */
:root {
  --radius: 0.625rem;

  --background: var(--color-aubergine-50);
  --foreground: var(--color-brume-900);
  --card: oklch(1 0 0);
  --card-foreground: var(--color-brume-900);
  --popover: oklch(1 0 0);
  --popover-foreground: var(--color-brume-900);
  --primary: var(--color-aubergine-700);
  --primary-foreground: oklch(1 0 0);
  --secondary: var(--color-aubergine-100);
  --secondary-foreground: var(--color-aubergine-700);
  --muted: var(--color-brume-100);
  --muted-foreground: var(--color-brume-600);
  --accent: var(--color-aubergine-100);
  --accent-foreground: var(--color-aubergine-700);
  --brand: var(--color-or-400);
  --brand-foreground: var(--color-aubergine-950);
  --brand-text: var(--color-or-700);
  --destructive: oklch(0.544 0.186 26.0);   /* #c53030 */
  --success: oklch(0.553 0.107 158.0);      /* #2f855a */
  --warning: var(--color-statut-option);    /* #8a5a12 */
  --info: var(--color-aubergine-600);
  --border: var(--color-brume-200);
  --input: var(--color-brume-500);
  --ring: var(--color-aubergine-600);

  --chart-1: var(--color-aubergine-700);
  --chart-2: var(--color-or-500);
  --chart-3: var(--color-aubergine-400);
  --chart-4: oklch(0.553 0.107 158.0);      /* #2f855a */
  --chart-5: oklch(0.530 0.064 223.5);      /* #3f7487 */
}

.dark,
.surface-sombre {
  --background: var(--color-aubergine-950);
  --foreground: var(--color-brume-100);
  --card: var(--color-aubergine-900);
  --card-foreground: var(--color-brume-100);
  --popover: var(--color-aubergine-900);
  --popover-foreground: var(--color-brume-100);
  --primary: var(--color-aubergine-200);
  --primary-foreground: var(--color-aubergine-950);
  --secondary: var(--color-aubergine-800);
  --secondary-foreground: var(--color-aubergine-50);
  --muted: var(--color-aubergine-900);
  --muted-foreground: var(--color-aubergine-300);
  --accent: var(--color-aubergine-800);
  --accent-foreground: var(--color-aubergine-50);
  --brand-text: var(--color-or-300);
  --destructive: oklch(0.711 0.166 22.2);   /* #f87171 */
  --success: oklch(0.781 0.123 156.5);      /* #6fcf97 */
  --warning: var(--color-or-300);
  --info: var(--color-aubergine-300);
  --border: var(--color-aubergine-800);
  --input: var(--color-aubergine-500);
  --ring: var(--color-or-400);

  --chart-1: var(--color-aubergine-300);
  --chart-2: var(--color-or-400);
  --chart-3: var(--color-aubergine-500);
  --chart-4: oklch(0.781 0.123 156.5);
  --chart-5: oklch(0.72 0.06 220);
}

/* Exposition des tokens sémantiques aux utilitaires Tailwind */
@theme inline {
  --color-background: var(--background);
  --color-foreground: var(--foreground);
  --color-card: var(--card);
  --color-card-foreground: var(--card-foreground);
  --color-popover: var(--popover);
  --color-popover-foreground: var(--popover-foreground);
  --color-primary: var(--primary);
  --color-primary-foreground: var(--primary-foreground);
  --color-secondary: var(--secondary);
  --color-secondary-foreground: var(--secondary-foreground);
  --color-muted: var(--muted);
  --color-muted-foreground: var(--muted-foreground);
  --color-accent: var(--accent);
  --color-accent-foreground: var(--accent-foreground);
  --color-brand: var(--brand);
  --color-brand-foreground: var(--brand-foreground);
  --color-brand-text: var(--brand-text);
  --color-destructive: var(--destructive);
  --color-success: var(--success);
  --color-warning: var(--warning);
  --color-info: var(--info);
  --color-border: var(--border);
  --color-input: var(--input);
  --color-ring: var(--ring);
  --color-chart-1: var(--chart-1);
  --color-chart-2: var(--chart-2);
  --color-chart-3: var(--chart-3);
  --color-chart-4: var(--chart-4);
  --color-chart-5: var(--chart-5);

  --radius-sm: calc(var(--radius) - 4px);
  --radius-md: calc(var(--radius) - 2px);
  --radius-lg: var(--radius);
  --radius-xl: calc(var(--radius) + 4px);
}

/* ───────────── Base ───────────── */
@layer base {
  * {
    @apply border-border;
  }
  html {
    scroll-padding-top: 88px;
    -webkit-text-size-adjust: 100%;
  }
  body {
    @apply bg-background text-foreground font-sans antialiased;
    font-feature-settings: "cv11", "ss01";
    line-height: 1.65;
  }
  h1,
  h2,
  h3,
  h4 {
    font-family: var(--font-display);
    font-weight: 700;
    letter-spacing: -0.025em;
    text-wrap: balance;
  }
  h1 {
    font-weight: 800;
    letter-spacing: -0.03em;
  }
  p {
    text-wrap: pretty;
  }
  :focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }
  table,
  .chiffres {
    font-variant-numeric: tabular-nums;
  }
}

@media (prefers-reduced-motion: reduce) {
  *,
  *::before,
  *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
```

### 11.2 `components.json`

```json
{
  "$schema": "https://ui.shadcn.com/schema.json",
  "style": "new-york",
  "rsc": false,
  "tsx": true,
  "tailwind": {
    "config": "",
    "css": "src/styles/globals.css",
    "baseColor": "neutral",
    "cssVariables": true,
    "prefix": ""
  },
  "aliases": {
    "components": "@/components",
    "utils": "@/lib/utils",
    "ui": "@/components/ui",
    "lib": "@/lib",
    "hooks": "@/hooks"
  },
  "iconLibrary": "lucide"
}
```

### 11.3 Variantes du bouton et du badge

```tsx
// src/components/ui/button.tsx (extrait : variantes de buttonVariants)
variant: {
  default: "bg-primary text-primary-foreground font-semibold shadow-xs hover:bg-aubergine-600 hover:shadow-md active:translate-y-px",
  outline: "border border-aubergine-200 bg-card text-primary font-semibold shadow-xs hover:bg-aubergine-50",
  secondary: "bg-secondary text-secondary-foreground font-semibold hover:bg-aubergine-200",
  brand: "bg-brand text-brand-foreground font-semibold shadow-xs hover:bg-or-300 active:translate-y-px",
  onDark: "border border-white/25 bg-transparent text-white font-semibold hover:bg-white/10",
  ghost: "text-foreground hover:bg-accent hover:text-accent-foreground",
  link: "text-primary underline-offset-4 hover:underline",
  destructive: "bg-destructive text-white hover:bg-destructive/90",
},
size: {
  sm: "h-9 px-4 text-sm",
  default: "h-11 px-5 text-[0.9375rem]",
  lg: "h-13 px-6 text-base",
  icon: "size-11",
},
```

```tsx
// src/components/ui/badge.tsx (extrait : variantes de statut, forme pilule)
variant: {
  option: "bg-statut-option-fond text-statut-option",
  confirme: "bg-statut-confirme-fond text-statut-confirme",
  encours: "bg-statut-encours-fond text-statut-encours",
  parti: "bg-statut-parti-fond text-statut-parti",
  annule: "bg-statut-annule-fond text-statut-annule",
  noshow: "bg-statut-noshow-fond text-statut-noshow",
  brand: "bg-or-100 text-or-800",
  soon: "bg-muted text-muted-foreground",
},
```

### 11.4 Migration de l’application vers la palette

La migration de l’app est une étape à part (phase 2 du §10.1). Elle touche `theme.py`, les SVG de `src/ma_receptionniste/assets/` et environ douze fichiers qui contiennent des couleurs en dur (pages d’analyse, planning, e-mails, exports de recettes).

| `theme.py` actuel | Nouvelle valeur | Remarque |
| --- | --- | --- |
| `primary` `#1f4e5f` | `#4b2e5e` (`aubergine-700`) | Couleur de marque |
| `primary_soft` `#e4eef1` | `#f3eff7` (`aubergine-100`) | Menu actif, badge « En cours » |
| `primary_pale` `#f3f8f9` | `#faf8fb` (`aubergine-50`) | |
| `secondary` `#7c6fb0` | `#1f4e5f` (pétrole) | Libère le violet ; No-show passe au pétrole |
| `secondary_soft` `#eeecf7` | `#e4eef1` | |
| `accent` `#c08a3e` | `#c08a3e` (`or-500`), inchangé | Déjà dans la famille or |
| `accent_soft` `#f7efe3` | `#f8eedc` (`or-100`) | |
| `positive`, `negative`, `warning` et leurs fonds | inchangés | |
| `ardoise` `#64748b` | `#7d7685` (`brume-500`) | Teinte neutre accordée au violet |
| `ardoise_soft` `#eef1f5` | `#f3f2f5` (`brume-100`) | |
| `fond` `#f5f7f9` | `#faf9fb` (`brume-50`) | |
| `body` `color: #1e293b` | `#1d1922` (`brume-900`) | |
| Logos `assets/*.svg` | Remplacer par ceux de `website/public/brand/` | Mêmes noms de fichiers |
| Inter, polices système | Inter (inchangé) | L’app reste sans CDN (poste hors ligne) ; Plus Jakarta Sans optionnelle pour les titres, à embarquer localement |
| Rayon 6 px (menu) | 6 px, inchangé | L’app reste dense |
