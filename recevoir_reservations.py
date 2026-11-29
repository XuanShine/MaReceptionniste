
Pour chaque réservation reçue:
    
    Si status == 1, 4 et not bool(modified_reservations):
        -> Création de réservation
        rcode = reservation_code
        statut = "confirmee"
        partenaire = Direct / Expedia / Booking.com # id_channel  # 0: hors OTA, 1: Expedia, 2: Booking.com // get_channels_info(token)
        nom_occupant = customer_name + customer_surname
        notes =
        notes_informatiques =

        Création des séjours


        Création des consommations (Direct, OTA non-concerné)

    Si status == 1 et bool(modified_reservations):
        -> Réservation modifiée

