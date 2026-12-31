# Journal des modifications

Les changements notables de Ma Réceptionniste sont consignés ici, du plus récent au plus ancien.
Le format suit [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) et les numéros suivent
le [versionnage sémantique](https://semver.org/lang/fr/). La marche à suivre est dans le
[README](README.md#versions-et-changelog).

## [Non publié]

### Ajouté

- Page `/abonnement` pour les administrateurs d'hôtel : présentation de l'offre (1 mois d'essai gratuit puis 4 € HT /
  chambre / mois), estimation mensuelle, formulaire de souscription prérempli, option d'installation remboursable, suivi
  de l'essai, du Channel Manager et des paiements (factures et avoirs PDF téléchargeables), régularisation d'un impayé,
  résiliation et reprise ; consultation en lecture seule et badges d'état par hôtel dans `/admin/hotels` ; orientation
  depuis la page « Prendre abonnement » de Réservations Internet.
- Abonnement des hôtels : service de souscription par carte (Stancer), période d'essai d'un mois avec rappel par e-mail,
  prélèvements mensuels selon le nombre de chambres vendables, gestion des impayés, remboursement automatique des frais
  d'installation après deux mensualités payées, résiliation/reprise, factures et avoirs PDF archivés et activation
  automatique du compte Channel Manager en production ; la souscription reste fermée sur un serveur tant que l'envoi
  d'e-mails n'est pas configuré.
- Administration : configuration du compte Stancer et de l'identité du vendeur sur `/admin/hotels`, et publication des
  conditions générales de vente de l'abonnement sur `/cgv`.
- Inscription publique sur `/inscription` : création autonome d'un hôtel et de son compte administrateur après
  confirmation par e-mail (le mot de passe est choisi après l'ouverture du lien reçu par e-mail), ou orientation des
  employés vers leur manager.
- Page « Plans tarifaires » dans les Paramètres : liste les plans tarifaires (journaliers, virtuels et intensifs),
  permet de les créer, modifier, supprimer ou restaurer et de synchroniser uniquement les plans avec le Channel
  Manager.
- Page « Restrictions » dans les Paramètres : gestion du plan standard, des plans au jour le jour (calendrier
  chambre × jour, saisie sur une case ou plusieurs jours avec « Ne pas changer ») et des plans fixes, avec lecture,
  comparaison et synchronisation dans les deux sens avec le Channel Manager.
- API : `GET /reservations` donne le détail des séjours (chambre, dates, montant), sans nom de client, pour compter les
  chambres occupées nuit par nuit même après un changement de chambre.
- Vérification automatique des réservations Internet toutes les heures : l'entrée « Réservations Internet » du menu
  s'allume, avec le nombre concerné, tant que des réservations ou modifications ne sont pas dans le planning.
- Carte « À faire » du dashboard : tâches régulières, certains jours de la semaine, et tâches ponctuelles, reportées
  tant qu'elles ne sont pas faites. Chaque tâche cochée indique qui l'a faite et quand.
- Page « Tarifs » : prix par jour et par chambre, avec un onglet par plan tarifaire. Les plans virtuels montrent leurs
  prix calculés et leur écart, et une chambre peut suivre le prix d'une autre à une variation près. Un bouton télécharge
  les chambres, les plans et les prix de WuBook ; un autre explique les différences et demande dans quel sens les régler.
- Gestion des chambres : fiche détaillée pour les types de chambres et les chambres virtuelles, galerie de photos
  réordonnable par type, suppression en deux temps et synchronisation dans les deux sens avec WuBook (avec confirmation
  avant toute suppression).
- API : nouvelles options des types de chambres et chambres virtuelles (`capacite`, `enfants`, `baisse_disponibilite`,
  `prix_maxi`, `nature`, `nom`, `channel_manager_uniquement`), lecture des photos et relecture des types depuis WuBook.
- Administration : le super-administrateur choisit pour chaque hôtel sa liaison avec WuBook (aucune par défaut, clé
  API ou compte adhérent). Sans liaison, les fonctions WuBook sont masquées.
- Administration : le super-administrateur peut enregistrer (chiffrée), remplacer et tester la clé API du compte
  administrateur WuBook de la plateforme depuis `/admin/hotels`, puis créer un compte adhérent WuBook (avec
  préremplissage, détection de doublon par e-mail et conservation chiffrée du mot de passe) ou relier un compte
  existant sous ce compte administrateur. Les hôtels en compte adhérent utilisent la clé administrateur sans la voir
  et ne voient pas leur code établissement dans leurs paramètres.
- Disponibilités : le bouton « Envoi complet » compare toutes les nuits de l'horizon réglé avec WuBook et envoie les
  différences, utile après une interruption de la liaison.

### Modifié

- « Nouvelle réservation » crée de nouveau un brouillon de réservation vide et ouvre sa fiche, même quand WuBook est
  configuré.
- Gestion des chambres : le téléchargement des types depuis WuBook ne remplace plus le catalogue local ; les différences
  sont affichées pour choisir quoi télécharger ou envoyer.
- Liaison WuBook : à la mise à jour, les hôtels qui ont déjà un code ou une clé WuBook passent en « Clé API » ; les
  autres n'ont pas de liaison.
- Liaison WuBook : un hôtel en compte adhérent dont la liaison est indisponible n'est plus invité à configurer lui-même
  les identifiants ; dans les produits, le champ « ID du supplément WuBook » devient « ID du supplément Channel Manager ».
- Les écrans, messages et notes parlent maintenant du « Channel Manager » au lieu de WuBook.

### Corrigé

- Réservations Internet : le PMS ne dépasse plus la limite de téléchargements de WuBook. Il fait moins d'appels par
  vérification, garde une réserve pour le bouton de téléchargement et, si la limite est atteinte, indique l'heure du
  prochain essai.
- Après la création d'un lien de paiement, la fiche affiche tout de suite le lien et la fenêtre de partage, sans
  recharger la page ; même correction pour l'envoi par e-mail, l'annulation, les cautions et les remboursements.
- Menu réduit d'un administrateur sur un écran peu haut : les entrées du haut ne sont plus masquées par celles du bas,
  tout le menu défile ensemble. Une entrée « Réservations Internet » allumée reste toujours visible.

## [1.3.0] - 2026-12-22

### Ajouté

- Catégories comptables des produits, avec un taux de TVA commun à toute la catégorie, gérées depuis la page Produits
  et lisibles dans l'API.

### Modifié

- Les recettes et leurs exports PDF et Excel listent les catégories comptables au lieu de chaque produit.

### Corrigé

- La catégorie statistique d'un produit s'affiche de nouveau et n'est plus effacée quand on modifie le produit.

## [1.2.0] - 2026-12-22

### Modifié

- Un accès refusé, une adresse inconnue ou un document PDF introuvable affiche une page avec le message d'erreur,
  une explication, un bouton de retour et une redirection automatique vers l'accueil.

## [1.1.0] - 2026-12-22

### Ajouté

- Option « Non vendable » par chambre : elle l'exclut des statistiques, des disponibilités, des envois WuBook et de
  l'attribution automatique, tout en gardant les réservations possibles. Lisible et modifiable dans l'API.

## [1.0.0] - 2026-12-22

Première version suivie. Elle regroupe tout ce qui a été développé depuis octobre 2026.

### Ajouté

- Planning des chambres avec événements, étiquettes de couleur, délogement et réglages d'affichage.
- Fiche réservation : séjours, occupants, consommations ponctuelles et récurrentes, règlements, no-shows,
  duplication, séparation des séjours et aide au check-in.
- Devis, factures et avoirs en PDF, avec modèles personnalisables et envoi par e-mail.
- WuBook : import, modification, annulation et création de réservations, envoi des disponibilités.
- Paiements en ligne : liens de paiement, cautions, QR codes et notifications.
- Messagerie e-mail par hôtel et conversations WhatsApp avec réponses rapides.
- Dashboard, recettes et leurs exports, analyses de pilotage, prévisions, statistiques, trésorerie
  et veille tarifaire.
- API REST v1 avec clés à permissions, clés anonymisées, journal d'appels et métriques marketing.
- Gestion multi-hôtels, comptes et rôles, relève par code à quatre chiffres et réinitialisation du mot de passe.
- Déploiement Docker en production et en pré-production, avec sauvegardes chiffrées.
- Numéro de version affiché dans le menu et journal des modifications.
