# Champs Connu
reservation_code  # créer un champ pour la réservation : "rcode"

status  # Ignorer le status == 2, 3
# status == 1, 4 : réservation normale
# status == 5: réservation annulée.

# status_reason  # Pas fiable comme champ structuré : la doc WuBook indique juste "Eventually, this field contains a reason for the current reservation status", et en pratique c'est un fourre-tout (message passerelle, "Unknown reason", recopie XML Booking/Expedia, ou texte libre).
was_modified  # Si status == 5 et was_modified == 1: réservation modifiée (ancienne réservation)
modified_reservations # Si was_modified == 0 et bool(modified_reservations) : modified_reservation[0] est la réservation à remplacer.

deleted_at_time  # Dans les notes_informatiques
deleted_advance  # Nombre de jours annulés avant arrivé: dans les notes_informatiques
deleted_from  # Origine de l'annulation : 1 client (site), 2 back-office (vous), 3 canal OTA, 4 staff WuBook, 5 Alien, 6 Wired (API), 7 passerelle de paiement, 8 annulée suite à une modification. Mettre dans notes_informatiques


date_received_time  # notes_informatiques + logs

date_arrival # notes_informatiques
date_departure # notes_informatiques

arrival_hour # notes

id_channel  # 0: hors OTA, 1: Expedia, 2: Booking.com // get_channels_info(token) dans notes
# id_woodoo  # à ignorer
channel_reservation_code  # Code de réservation OTA -> notes
# fount  # à ignorer
# device # à ignorer


customer_name
customer_surname
# name + surname -> name
customer_mail
customer_phone
customer_address
customer_city
customer_zip
# address + city + zip -> address
customer_country
# customer_language  # à ignorer
# customer_language_iso # à ignorer
customer_notes  # dans notes
# men  # à ignorer
# children # à ignorer

rooms_occupancies
rooms_occupancies[].id
rooms_occupancies[].occupancy
# Pour créer des séjours dans la réservation

amount # prix total sans taxe de séjour  -> notes informatiques
# orig_amount
# currency
# city_tax
# rooms	Liste des identifiants de types de chambre réservés, séparés par des virgules (un id répété = plusieurs chambres du même type).

# boards # à ignorer
# boards.<room_id> # à ignorer
# tboard # à ignorer


addons_list	Suppléments. Pour les OTA : {name, req, price}. Pour le site/manuel : {id, name, number, perday, price}.	(structure)	liste · présent 100.0 % · rempli 73.1 % · 0 val.	documenté
addons_list[].name	Nom du supplément : « taxe de séjour » (Booking), « Petit-Déjeuner Continental (total) », « Parking », « Voiture », « Animal », « Plateau D'accueil », « Mini-Frigo », « Lit Bébé », « PASS_THROUGH_CLEANING_FEE »/« PASS_THROUGH_PET_FEE » (canal 43).	"taxe de séjour" (3125), "Petit-Déjeuner Continental (total)" (667), "Parking" (379), "Petit-déjeuner (total)" (72), "Animal" (48), "Voiture" (42), "Plateau D’accueil" (36), "Mini-Frigo" (26), "PASS_THROUGH_CLEANING_FEE" (18), "Lit Bébé" (8), "PASS_THROUGH_PET_FEE" (1)	texte · présent 73.1 % · rempli 73.1 % · 11 val.	documenté
addons_list[].price	OTA : prix UNITAIRE. Site/manuel : prix TOTAL de la ligne.	3.0, 2.0, 10.0	décimal · présent 73.1 % · rempli 73.1 % · 39 val.	documenté
addons_list[].req	OTA : quantité. Pour la taxe de séjour Booking = personnes × nuits (prix 3 € etc.).	2, 1, 4	entier · présent 54.9 % · rempli 54.9 % · 29 val.	documenté + précisé par les données
addons_list[].id	Site/manuel : id de l'« opportunité » (extra) WuBook. 25344 = petit-déjeuner, 31344 = parking (ancien nom « Voiture »), 25635 = animal, 31373 = plateau d'accueil, 31371 = mini-frigo, 31370 = lit bébé.	25344 (739), 31344 (421), 25635 (48), 31373 (36), 31371 (26), 31370 (8)	entier · présent 18.2 % · rempli 18.2 % · 6 val.	documenté + précisé par les données
addons_list[].number	Site/manuel : quantité demandée.	1, 2, 3	entier · présent 18.2 % · rempli 18.2 % · 24 val.	documenté
addons_list[].perday	Site/manuel : 1 = prix par jour, 0 = prix global.	0 (774), 1 (504)	entier · présent 18.2 % · rempli 9.5 % · 2 val.	documenté
opportunities	Nombre d'extras « génériques » dans addons_list (moteur WuBook).	0 (4165), 1 (600), 2 (306), 3 (20), 6 (1)	entier · présent 100.0 % · rempli 18.2 % · 5 val.	documenté
special_offer	Offre spéciale du moteur WuBook appliquée (objet) ; texte vide sinon.	"" (4692)	texte/objet · présent 100.0 % · rempli 7.9 % · 1 val.	documenté
special_offer.id	Id de l'offre (65034).	65034 (400)	entier · présent 7.9 % · rempli 7.9 % · 1 val.	documenté
special_offer.name	Nom de l'offre (« Prix Spécial Site Web », ancien nom « Site Web »).	"Prix Spécial Site Web" (322), "Site Web" (78)	texte · présent 7.9 % · rempli 7.9 % · 2 val.	documenté + précisé par les données
special_offer.type	Type : 1 pourcentage, 2 fixe, -1 liée à un plan tarifaire (toujours -1 ici).	-1 (400)	entier · présent 7.9 % · rempli 7.9 % · 1 val.	documenté
special_offer.value	Valeur de remise si type 1 ou 2, sinon -1.	-1 (400)	entier · présent 7.9 % · rempli 7.9 % · 1 val.	documenté
special_offer.pricing_plan	Plan tarifaire lié si type -1 (231177), sinon -1.	231177 (400)	entier · présent 7.9 % · rempli 7.9 % · 1 val.	documenté
special_offer.discount	Montant remisé en € par l'offre.	1.3500000000000014, 2.700000000000003, 1.5300000000000011	décimal · présent 7.9 % · rempli 7.9 % · 323 val.	documenté
discount	Remise appliquée (code promo / remise manuelle). Présent sur 49 résas (manuel et Alien), dont 22 objets vides.	(structure)	objet · présent 1.0 % · rempli 0.5 % · 0 val.	documenté + précisé par les données
discount.type	1 %, 2 montant/jour, 3 montant fixe, 4 aucune, 5 plan, 6 montant fixe caché, 7 montant fixe affiché en %, 8 package. Ici toujours 7.	7 (27)	entier · présent 0.5 % · rempli 0.5 % · 1 val.	documenté
discount.value	Valeur de la remise (ici un % calculé : (prix nuits − amount) / prix nuits × 100).	15.083798882681565, 9.615384615384615, 9.836065573770492	décimal · présent 0.5 % · rempli 0.5 % · 27 val.	documenté + précisé par les données
discount.code	Code utilisé (« YB: Custom Discount » = remise saisie à la main dans YouBook).	"YB: Custom Discount" (27)	texte · présent 0.5 % · rempli 0.5 % · 1 val.	documenté + précisé par les données
discount.name	Nom de la remise.	"YB: Custom Discount" (27)	texte · présent 0.5 % · rempli 0.5 % · 1 val.	documenté
discount.pricing_plan






forced_price # 1 = prix forcé : ignorer dayprices (saisies manuelles et Alien). Absent sinon
booked_rooms
booked_rooms[].room_id  # → Sejour.chambre_id
booked_rooms[].roomdays
booked_rooms[].roomdays[].day
booked_rooms[].roomdays[].price
booked_rooms[].roomdays[].rate_id  (change selon booking et expedia)
booked_rooms[].roomdays[].board_code
booked_rooms[].roomdays[].ancillary
booked_rooms[].roomdays[].ancillary.channel_rate_id	Id du tarif côté OTA (102016 = Standard Rate, 44238293 = Double PDJ inclus…).	"102016" (4119), "44238293" (1693), "44238345" (67), "44238409" (11)	texte · présent 54.9 % · rempli 54.9 % · 4 val.	déduit, non documenté
booked_rooms[].roomdays[].ancillary.channel_rate_name	Nom du tarif côté OTA (Booking et Expedia).	"Standard Rate" (4119), "Double Petit-déjeuner inclus" (1693), "Standard7j (Standalone)" (750), "StandardBB7j (Standalone)" (225), "Standard (Standalone)" (220), "Breakfast include Standard (Standalone)" (146), "Triple Petit-déjeuner inclus" (67), "Breakfast included (Standalone)" (59), "Breakfast included. (Standalone)" (38), "Standard7jBB (Standalone)" (18), "NR (7 nuits)" (11)	texte · présent 65.2 % · rempli 65.2 % · 11 val.	déduit, non documenté
booked_rooms[].roomdays[].ancillary.booked_derived_rate	Tarif dérivé/promo Booking appliqué (« Standard Rate Flex 7j », « Last Minute Deal », « Mobile(App) Rate », « Black Friday Deal »…).	"Standard Rate Flex 7j", "Double BB Flex 7j", "Last Minute Deal"
booked_rooms[].roomdays[].ancillary.promoName  # Nom Promo Expedia



booked_rooms[].ancillary
booked_rooms[].ancillary.channel_room_id	Id de la chambre côté Booking.	5531912 (1925), 5531910 (539), 5531904 (231), 5531916 (189), 5531915 (79), 5531919 (58), 5531917 (58), 5531920 (31), 5531918 (26), 5531921 (19)	entier · présent 54.9 % · rempli 54.9 % · 10 val.	déduit, non documenté
booked_rooms[].ancillary.channel_room_name	Nom de la chambre côté Booking (ex. « Chambre Double ou Lits Jumeaux Économique - Single Use »).	"Chambre Double ou Lits Jumeaux Économique" (1621), "Chambre Double ou Lits Jumeaux avec Balcon" (398), "Chambre Double ou Lits Jumeaux Économique - Single Use" (304), "Chambre Triple Standard" (231), "Chambre Lits Jumeaux" (189), "Chambre Double ou Lits Jumeaux avec Balcon - Single Use" (141), "Chambre Lits Jumeaux avec Balcon" (79), "Chambre Familiale avec Balcon" (58), "Chambre Triple avec Balcon" (58), "Chambre Triple Classique" (31), "Chambre Familiale Standard" (26), "Chambre Triple Confort" (19)	texte · présent 54.9 % · rempli 54.9 % · 12 val.	déduit, non documenté
booked_rooms[].ancillary.channel_roomreservation_id	N° de la chambre-réservation chez Booking (une par chambre).	"6144851065"	texte · présent 54.9 % · rempli 54.9 % · 3013 val.	déduit, non documenté
booked_rooms[].ancillary.guest_name	Nom de l'occupant de la chambre.	texte (nom de l'occupant)	texte · présent 54.9 % · rempli 54.9 % · 2626 val.	déduit, non documenté
booked_rooms[].ancillary.guests	Nombre de personnes dans la chambre.	2 (1591), 1 (1187), 3 (302), 4 (75)	entier · présent 54.9 % · rempli 54.9 % · 4 val.	déduit, non documenté
booked_rooms[].ancillary.guests_adults	Adultes dans la chambre.	2 (1661), 1 (1303), 3 (171), 4 (20)	entier · présent 54.9 % · rempli 54.9 % · 4 val.	déduit, non documenté
booked_rooms[].ancillary.guests_children	Enfants dans la chambre.	0 (2866), 1 (221), 2 (68)	entier · présent 54.9 % · rempli 4.9 % · 3 val.	déduit, non documenté
booked_rooms[].ancillary.occupancy_children	Liste des âges des enfants.	(structure)	liste · présent 54.9 % · rempli 4.9 % · 0 val.	déduit, non documenté
booked_rooms[].ancillary.occupancy_children[].age	Âge de l'enfant.	11, 15, 12	entier · présent 4.9 % · rempli 4.6 % · 18 val.	déduit, non documenté
booked_rooms[].ancillary.occupancy_children[].count	Nombre d'enfants de cet âge.	1 (345), 2 (6)	entier · présent 4.9 % · rempli 4.9 % · 2 val.	déduit, non documenté
booked_rooms[].ancillary.extracomponents	Taxes détaillées par Booking : une ligne « TVA » et une ligne « taxe de séjour ».	(structure)	liste · présent 54.9 % · rempli 54.9 % · 0 val.	déduit, non documenté
booked_rooms[].ancillary.extracomponents[].description	« TVA » ou « taxe de séjour ».	"TVA" (3155), "taxe de séjour" (3155)	texte · présent 54.9 % · rempli 54.9 % · 2 val.	déduit, non documenté
booked_rooms[].ancillary.extracomponents[].amount	Montant total de la taxe pour la chambre (ex. TVA 11.15 sur 122.64 = 10 %).	6.0, 4.0, 3.0	décimal · présent 54.9 % · rempli 54.9 % · 1465 val.	déduit, non documenté
booked_rooms[].ancillary.extracomponents[].amount_included	true = déjà inclus dans le prix (TVA) ; false = à ajouter (taxe de séjour).	true (3171), false (3125)	booléen · présent 54.8 % · rempli 54.8 % · 2 val.	déduit, non documenté
booked_rooms[].ancillary.extracomponents[].per_night	true = calculé par nuit.	false (3171), true (3125)	booléen · présent 54.8 % · rempli 54.5 % · 2 val.	déduit, non documenté
booked_rooms[].ancillary.extracomponents[].per_person	true = calculé par personne.	false (3171), true (3125)	booléen · présent 54.8 % · rempli 54.5 % · 2 val.	déduit, non documenté
booked_rooms[].ancillary.extracomponents[].currency	Devise.	"EUR" (6310)	texte · présent 54.9 % · rempli 54.9 % · 1 val.	déduit, non documenté



