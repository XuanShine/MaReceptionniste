"""Fiche détaillée d'un type de chambre ou d'une chambre virtuelle : saisie, lien WuBook et photos."""

import logging
from collections.abc import Awaitable, Callable

from nicegui import events, ui

from ma_receptionniste.auth import autoriser_page, current_user, lire_session
from ma_receptionniste.models import NatureHebergement
from ma_receptionniste.pages.layout import badge
from ma_receptionniste.photos_types import (
    TAILLE_MAX_PHOTO,
    PhotoInvalide,
    ajouter_photo,
    lister_photos,
    ordonner_photos,
    supprimer_photo,
)
from ma_receptionniste.saisie import (
    CatalogueInvalide,
    annuler_suppression_chambre_virtuelle,
    annuler_suppression_type_chambre,
    creer_chambre_virtuelle,
    creer_type_chambre,
    enregistrer_chambre_virtuelle,
    enregistrer_type_chambre,
    supprimer_chambre_virtuelle,
    supprimer_type_chambre,
)
from ma_receptionniste.sejours import INCHANGE
from ma_receptionniste.stockage import ErreurStockage
from ma_receptionniste.tenant import run_io
from ma_receptionniste.types_wubook import (
    LIBELLES_NATURE,
    EcartType,
    NatureEcartType,
    SynchronisationImpossible,
    comparer_types,
    relier,
)

_LOGGER = logging.getLogger(__name__)
_Terminer = Callable[[], Awaitable[None]]

_AVERTISSEMENTS_FICHE = frozenset(
    {
        "Le libellé est obligatoire",
        "Le nom raccourci est obligatoire",
        "Le nom raccourci tient sur 4 caractères",
        "Le prix est obligatoire",
        "Le prix ne peut pas être négatif",
        "Le prix minimum dépasse le prix maximum",
        "La capacité doit être un entier d'au moins 1",
        "Le nombre d'enfants doit être un entier positif ou nul",
        "Le nombre d'enfants doit être inférieur à la capacité",
        "La baisse de disponibilité doit être un entier positif ou nul",
        "Cette nature d'hébergement n'est pas reconnue",
        "Ce type est marqué à supprimer",
        "Annulez d'abord la suppression du type",
    }
)


def _ton(message: str) -> str:
    return "warning" if message in _AVERTISSEMENTS_FICHE else "negative"


def _valeur_optionnelle(valeur: object) -> object:
    if valeur is None or (isinstance(valeur, str) and not valeur.strip()):
        return None
    return valeur


def _prix_saisi(valeur: object, *, obligatoire: bool) -> object:
    propre = _valeur_optionnelle(valeur)
    if propre is None:
        return None if obligatoire else 0.0
    return propre


class _FicheType:
    """Dialogue commun aux types réels et aux chambres virtuelles."""

    def __init__(
        self,
        *,
        virtuelle: bool,
        objet: dict | None,
        type_parent: dict | None,
        nouveaux_wubook: list[EcartType],
        terminer: _Terminer,
    ) -> None:
        self.page = ui.context.client
        self.virtuelle = virtuelle
        self.objet = objet
        self.type_parent = type_parent
        self.nouveaux_wubook = nouveaux_wubook
        self.terminer = terminer
        self.a_supprimer = bool(objet and objet.get("a_supprimer"))
        self.channel_modifie = False
        self.en_cours = False
        self.photos: list[dict] = list(objet.get("photos", [])) if (objet and not virtuelle) else []
        self.zone_photos: ui.column | None = None
        self.depot_photos: ui.upload | None = None
        self.champ_relier: ui.select | None = None
        self.champ_nature: ui.select | None = None
        self.champ_enfants: ui.number | None = None
        self.champ_baisse: ui.number | None = None

        titre = self._titre()
        with (
            self.page,
            ui.dialog().props("persistent").mark("fiche-type") as self.dialogue,
            ui.card().classes("w-[42rem] max-w-[95vw] max-h-[90vh] flex-nowrap p-4 sm:p-5 gap-3"),
        ):
            ui.label(titre).classes("text-lg font-semibold [overflow-wrap:anywhere]")
            with ui.column().classes("w-full gap-3 overflow-y-auto flex-nowrap min-h-0 pr-1"):
                self._construire_contenu()
            self._construire_pied()
        self.dialogue.open()

    def _titre(self) -> str:
        if self.virtuelle:
            if self.objet is None:
                return "Nouvelle chambre virtuelle"
            return self.objet["nom"] or self.objet["nom_raccourci"]
        if self.objet is None:
            return "Nouveau type de chambre"
        return self.objet["libelle"]

    def _construire_contenu(self) -> None:
        objet = self.objet
        if self.a_supprimer:
            ui.label("Sera supprimé ici et sur le Channel Manager à la prochaine synchronisation").classes(
                "w-full text-sm rounded bg-negative-soft text-negative px-3 py-2"
            )

        # Informations en lecture seule
        infos_ro: list[str] = []
        if self.virtuelle and self.type_parent is not None:
            infos_ro.append(f"Type : {self.type_parent['libelle']}")
        if objet is not None and objet.get("wubook_id") is not None:
            infos_ro.append(f"Identifiant Channel Manager : {objet['wubook_id']}")
        if not self.virtuelle and objet is not None and (objet.get("enfants") or 0) > 0:
            nb_enfants = int(objet["enfants"])
            infos_ro.append(f"dont {nb_enfants} enfant{'s' if nb_enfants > 1 else ''}, réglé sur le Channel Manager")
        if infos_ro:
            with ui.column().classes("w-full gap-0.5"):
                for texte in infos_ro:
                    ui.label(texte).classes("text-xs text-ardoise tabular-nums")

        champs_desactivables: list[ui.element] = []

        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
            nom_initial = "" if objet is None else ((objet.get("nom") or "") if self.virtuelle else objet["libelle"])
            self.champ_nom = (
                ui.input("Nom complet" if self.virtuelle else "Nom", value=nom_initial)
                .classes("w-full min-w-0")
                .mark("fiche-nom")
            )
            raccourci_initial = "" if objet is None else (objet.get("nom_raccourci") or "")
            self.champ_raccourci = (
                ui.input("Nom raccourci", value=raccourci_initial)
                .props("maxlength=4")
                .classes("w-full min-w-0")
                .mark("fiche-raccourci")
            )
            champs_desactivables.extend([self.champ_nom, self.champ_raccourci])

            capacite_initiale = 2 if objet is None else objet.get("capacite")
            self.champ_capacite = (
                ui.number(
                    "Personnes, enfants compris" if self.virtuelle else "Personnes",
                    value=capacite_initiale,
                    min=1,
                    precision=0,
                    step=1,
                )
                .classes("w-full min-w-0")
                .mark("fiche-capacite")
            )
            champs_desactivables.append(self.champ_capacite)

            if self.virtuelle:
                enfants_initial = 0 if objet is None else objet.get("enfants")
                self.champ_enfants = (
                    ui.number("dont enfants", value=enfants_initial, min=0, precision=0, step=1)
                    .classes("w-full min-w-0")
                    .mark("fiche-enfants")
                )
                champs_desactivables.append(self.champ_enfants)
            else:
                nature_initiale = (
                    NatureHebergement.chambre.value
                    if objet is None
                    else (str(objet["nature"]) if objet.get("nature") is not None else None)
                )
                self.champ_nature = (
                    ui.select(
                        {nature.value: libelle for nature, libelle in LIBELLES_NATURE.items()},
                        label="Nature",
                        value=nature_initiale,
                    )
                    .classes("w-full min-w-0")
                    .mark("fiche-nature")
                )
                champs_desactivables.append(self.champ_nature)

        with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-3 gap-3"):
            prix_initial = None if objet is None else objet.get("prix_defaut")
            self.champ_prix = (
                ui.number("Prix par défaut", value=prix_initial, min=0, precision=2, step=0.01, suffix="€")
                .classes("w-full min-w-0")
                .mark("fiche-prix")
            )
            mini_initial = 0 if objet is None else objet.get("prix_mini")
            self.champ_prix_mini = (
                ui.number("Prix minimum", value=mini_initial, min=0, precision=2, step=0.01, suffix="€")
                .props('hint="0 = aucun"')
                .classes("w-full min-w-0")
                .mark("fiche-prix-mini")
            )
            maxi_initial = 0 if objet is None else objet.get("prix_maxi")
            self.champ_prix_maxi = (
                ui.number("Prix maximum", value=maxi_initial, min=0, precision=2, step=0.01, suffix="€")
                .props('hint="0 = aucun"')
                .classes("w-full min-w-0")
                .mark("fiche-prix-maxi")
            )
            champs_desactivables.extend([self.champ_prix, self.champ_prix_mini, self.champ_prix_maxi])

        if objet is not None and objet.get("ancrage"):
            ui.label(f"Prix calculé par le Channel Manager à partir de « {objet['ancrage']} ».").classes(
                "text-xs text-ardoise"
            )
            self.champ_prix.disable()

        if self.virtuelle:
            baisse_initiale = 0 if objet is None else objet.get("baisse_disponibilite")
            self.champ_baisse = (
                ui.number("Baisse de disponibilité", value=baisse_initiale, min=0, precision=0, step=1)
                .props(
                    'hint="Chambres retirées de la disponibilité du type. '
                    'Exemple : 5 chambres et une baisse de 3, le Channel Manager en vend 2."'
                )
                .classes("w-full min-w-0")
                .mark("fiche-baisse")
            )
            champs_desactivables.append(self.champ_baisse)

        with ui.column().classes("w-full gap-0.5"):
            channel_initial = False if objet is None else bool(objet.get("channel_manager_uniquement"))

            def marquer_channel() -> None:
                self.channel_modifie = True

            self.champ_channel = (
                ui.checkbox("Channel Manager uniquement", value=channel_initial, on_change=marquer_channel)
                .props("dense")
                .mark("fiche-channel")
            )
            ui.label("Le type n'est pas vendu par le moteur de réservation du Channel Manager.").classes(
                "text-xs text-ardoise"
            )
            champs_desactivables.append(self.champ_channel)

        description_initiale = "" if objet is None else (objet.get("description") or "")
        self.champ_description = (
            ui.textarea("Description", value=description_initiale)
            .props('rows=2 hint="Reste dans Ma Réceptionniste, n\'est pas envoyée au Channel Manager."')
            .classes("w-full min-w-0")
            .mark("fiche-description")
        )
        champs_desactivables.append(self.champ_description)

        if self.a_supprimer:
            for champ in champs_desactivables:
                champ.disable()

        # Section Relier à WuBook
        if objet is not None and objet.get("wubook_id") is None and not self.a_supprimer and self.nouveaux_wubook:
            ui.separator()
            with ui.column().classes("w-full gap-2"):
                ui.label("Relier au Channel Manager").classes("text-sm font-semibold")
                ui.label("Pour un type déjà créé sur le Channel Manager.").classes("text-xs text-ardoise")
                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    options_wb = {
                        ecart.wubook_id: f"{ecart.nom} (ID {ecart.wubook_id})"
                        for ecart in self.nouveaux_wubook
                        if ecart.wubook_id is not None
                    }
                    self.champ_relier = (
                        ui.select(options_wb, value=next(iter(options_wb)), label="Chambre Channel Manager")
                        .classes("flex-1 min-w-[14rem]")
                        .mark("fiche-relier-cible")
                    )
                    self.bouton_relier = (
                        ui.button("Relier au Channel Manager", icon="link", on_click=self._relier)
                        .props("outline")
                        .mark("fiche-relier")
                    )

        # Section Photos (types réels uniquement)
        if not self.virtuelle:
            ui.separator()
            with ui.column().classes("w-full gap-2"):
                ui.label("Photos").classes("text-sm font-semibold")
                if objet is None:
                    ui.label("Enregistrez le type pour ajouter ses photos.").classes("text-sm text-ardoise")
                else:
                    self.zone_photos = ui.column().classes("w-full gap-2")
                    self._afficher_photos()
                    if not self.a_supprimer:
                        self.depot_photos = (
                            ui.upload(
                                label="Ajouter des photos (JPEG, PNG ou WebP, 10 Mo maximum)",
                                multiple=True,
                                auto_upload=True,
                                max_file_size=TAILLE_MAX_PHOTO,
                                on_upload=self._deposer_photo,
                                on_rejected=self._rejeter_photo,
                            )
                            .props("accept=.jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp flat bordered")
                            .classes("w-full max-w-full min-w-0")
                            .on("finish", self._vider_depot)
                            .mark("photo-depot")
                        )

    def _construire_pied(self) -> None:
        with ui.row().classes("w-full items-center justify-between gap-2 pt-2 flex-wrap"):
            with ui.row().classes("items-center gap-2"):
                if self.a_supprimer:
                    self.bouton_annuler_suppression = ui.button(
                        "Annuler la suppression",
                        color="primary",
                        on_click=self._annuler_suppression,
                    ).mark("fiche-annuler-suppression")
                elif self.objet is not None:
                    self.bouton_supprimer = (
                        ui.button("Supprimer", on_click=self._supprimer)
                        .props("flat color=negative")
                        .mark("fiche-supprimer")
                    )
            with ui.row().classes("items-center gap-2"):
                ui.button(
                    "Fermer" if self.a_supprimer else "Annuler",
                    on_click=self.dialogue.delete,
                ).props("flat color=ardoise").mark("fiche-annuler")
                if not self.a_supprimer:
                    self.bouton_enregistrer = ui.button(
                        "Enregistrer",
                        color="primary",
                        on_click=self._enregistrer,
                    ).mark("fiche-enregistrer")

    def _afficher_photos(self) -> None:
        if self.zone_photos is None:
            return
        self.zone_photos.clear()
        with self.zone_photos:
            if not self.photos:
                ui.label("Aucune photo.").classes("text-xs text-ardoise")
                return
            with ui.row().classes("w-full gap-3 flex-wrap"):
                nb = len(self.photos)
                for index, photo in enumerate(self.photos):
                    photo_id = photo["id"]
                    with ui.card().props("flat bordered").classes("w-40 p-2 gap-1.5"):
                        ui.image(f"/types-chambre/photos/{photo['uuid']}").classes("w-full h-24 object-cover rounded")
                        with ui.row().classes("w-full items-center justify-between gap-1 no-wrap"):
                            ui.label(photo["nom_fichier"]).classes("text-xs truncate min-w-0")
                            if index == 0:
                                badge("Principale", "primary")
                        with ui.row().classes("w-full items-center justify-between gap-1"):
                            reculer = (
                                ui.button(
                                    icon="arrow_back",
                                    on_click=lambda pid=photo_id: self._deplacer_photo(pid, -1),
                                )
                                .props('flat round dense size=xs aria-label="Reculer la photo"')
                                .mark(f"photo-reculer-{photo_id}")
                            )
                            avancer = (
                                ui.button(
                                    icon="arrow_forward",
                                    on_click=lambda pid=photo_id: self._deplacer_photo(pid, 1),
                                )
                                .props('flat round dense size=xs aria-label="Avancer la photo"')
                                .mark(f"photo-avancer-{photo_id}")
                            )
                            supprimer = (
                                ui.button(
                                    icon="delete",
                                    on_click=lambda pid=photo_id: self._supprimer_photo(pid),
                                )
                                .props('flat round dense size=xs color=negative aria-label="Supprimer la photo"')
                                .mark(f"photo-supprimer-{photo_id}")
                            )
                            if self.a_supprimer or index == 0:
                                reculer.disable()
                            if self.a_supprimer or index == nb - 1:
                                avancer.disable()
                            if self.a_supprimer:
                                supprimer.disable()

    async def _recharger_photos(self) -> None:
        if self.objet is None or self.virtuelle:
            return
        photos = await run_io(lister_photos, self.objet["id"])
        if self.page.is_deleted:
            return
        with self.page:
            if not self.dialogue.is_deleted and photos is not None:
                self.photos = photos
                self._afficher_photos()
            await self.terminer()

    def _rejeter_photo(self) -> None:
        if self.page.is_deleted:
            return
        with self.page:
            ui.notify("Choisissez une image JPEG, PNG ou WebP de 10 Mo maximum.", type="warning")

    def _vider_depot(self) -> None:
        if not self.dialogue.is_deleted and self.depot_photos is not None:
            self.depot_photos.reset()

    async def _deposer_photo(self, e: events.UploadEventArguments) -> None:
        if self.a_supprimer or self.objet is None or self.depot_photos is None:
            return
        if e.file.size() > TAILLE_MAX_PHOTO:
            self._rejeter_photo()
            return
        try:
            contenu = await e.file.read()
            session = lire_session()
            if session is None or not autoriser_page(e.client.request, session) or current_user() is None:
                if not self.page.is_deleted:
                    with self.page:
                        ui.notify("Reconnectez-vous pour ajouter une photo.", type="warning")
                return
            await run_io(ajouter_photo, self.objet["id"], e.file.name, contenu)
        except PhotoInvalide as erreur:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify(str(erreur), type="warning")
        except ErreurStockage:
            _LOGGER.exception("Échec de l'enregistrement de la photo")
            if not self.page.is_deleted:
                with self.page:
                    ui.notify("La photo n'a pas pu être enregistrée.", type="negative")
        else:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify("Photo ajoutée", type="positive")
                await self._recharger_photos()

    async def _deplacer_photo(self, photo_id: int, decalage: int) -> None:
        if self.a_supprimer or self.objet is None:
            return
        ids = [photo["id"] for photo in self.photos]
        if photo_id not in ids:
            return
        pos = ids.index(photo_id)
        cible = pos + decalage
        if not 0 <= cible < len(ids):
            return
        ids[pos], ids[cible] = ids[cible], ids[pos]
        try:
            await run_io(ordonner_photos, self.objet["id"], ids)
        except PhotoInvalide as erreur:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify(str(erreur), type="warning")
            await self._recharger_photos()
            return
        await self._recharger_photos()

    async def _supprimer_photo(self, photo_id: int) -> None:
        if self.a_supprimer or self.objet is None:
            return
        try:
            await run_io(supprimer_photo, photo_id)
        except PhotoInvalide as erreur:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify(str(erreur), type="warning")
        else:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify("Photo supprimée", type="positive")
        await self._recharger_photos()

    async def _enregistrer(self) -> None:
        if self.en_cours or self.a_supprimer:
            return
        self.en_cours = True
        self.bouton_enregistrer.disable()
        try:
            if self.virtuelle:
                message = await self._enregistrer_virtuelle()
            else:
                message = await self._enregistrer_type()
        except CatalogueInvalide as erreur:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify(str(erreur), type=_ton(str(erreur)))
            return
        finally:
            self.en_cours = False
            if not self.dialogue.is_deleted:
                self.bouton_enregistrer.enable()

        self.dialogue.delete()
        if self.page.is_deleted:
            return
        with self.page:
            ui.notify(message, type="positive")
            await self.terminer()

    async def _enregistrer_type(self) -> str:
        libelle = self.champ_nom.value or ""
        raccourci = self.champ_raccourci.value or ""
        prix_defaut = _prix_saisi(self.champ_prix.value, obligatoire=False)
        prix_mini = _prix_saisi(self.champ_prix_mini.value, obligatoire=False)
        prix_maxi = _valeur_optionnelle(self.champ_prix_maxi.value)
        capacite = _valeur_optionnelle(self.champ_capacite.value)
        nature = self.champ_nature.value if self.champ_nature is not None else None
        channel = bool(self.champ_channel.value)
        description = self.champ_description.value or ""

        if self.objet is None:
            await run_io(
                creer_type_chambre,
                libelle,
                nom_raccourci=raccourci,
                prix_defaut=prix_defaut,
                prix_mini=prix_mini,
                channel_manager_uniquement=channel,
                description=description,
                capacite=capacite,
                prix_maxi=prix_maxi,
                nature=nature,
            )
            return "Type ajouté"

        await run_io(
            enregistrer_type_chambre,
            self.objet["id"],
            libelle,
            raccourci,
            prix_defaut,
            prix_mini,
            channel,
            description=description,
            capacite=capacite,
            prix_maxi=prix_maxi,
            nature=nature,
        )
        return "Type enregistré"

    async def _enregistrer_virtuelle(self) -> str:
        assert self.type_parent is not None
        nom = self.champ_nom.value or ""
        raccourci = self.champ_raccourci.value or ""
        prix_defaut = _prix_saisi(self.champ_prix.value, obligatoire=True)
        prix_mini = _prix_saisi(self.champ_prix_mini.value, obligatoire=True)
        prix_maxi = _valeur_optionnelle(self.champ_prix_maxi.value)
        capacite = _valeur_optionnelle(self.champ_capacite.value)
        enfants = _valeur_optionnelle(self.champ_enfants.value if self.champ_enfants is not None else None)
        baisse = _valeur_optionnelle(self.champ_baisse.value if self.champ_baisse is not None else None)
        description = self.champ_description.value or ""

        if self.objet is None:
            await run_io(
                creer_chambre_virtuelle,
                self.type_parent["id"],
                raccourci,
                prix_defaut,
                prix_mini,
                description=description,
                nom=nom,
                capacite=capacite,
                enfants=enfants,
                baisse_disponibilite=baisse,
                prix_maxi=prix_maxi,
                channel_manager_uniquement=bool(self.champ_channel.value),
            )
            return "Chambre virtuelle ajoutée"

        channel_param = (
            INCHANGE
            if self.objet.get("channel_manager_uniquement") is None and not self.channel_modifie
            else bool(self.champ_channel.value)
        )
        await run_io(
            enregistrer_chambre_virtuelle,
            self.objet["id"],
            raccourci,
            prix_defaut,
            prix_mini,
            description=description,
            nom=nom,
            capacite=capacite,
            enfants=enfants,
            baisse_disponibilite=baisse,
            prix_maxi=prix_maxi,
            channel_manager_uniquement=channel_param,
        )
        return "Chambre virtuelle enregistrée"

    async def _supprimer(self) -> None:
        if self.en_cours or self.objet is None:
            return
        self.en_cours = True
        self.bouton_supprimer.disable()
        try:
            action = supprimer_chambre_virtuelle if self.virtuelle else supprimer_type_chambre
            immediat = await run_io(action, self.objet["id"])
        except CatalogueInvalide as erreur:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify(str(erreur), type=_ton(str(erreur)))
            return
        finally:
            self.en_cours = False
            if not self.dialogue.is_deleted:
                self.bouton_supprimer.enable()

        self.dialogue.delete()
        if self.page.is_deleted:
            return
        if immediat:
            message = "Chambre virtuelle supprimée" if self.virtuelle else "Type supprimé"
        else:
            message = (
                "Marqué à supprimer : la suppression sera faite sur le Channel Manager à la prochaine synchronisation"
            )
        with self.page:
            ui.notify(message, type="positive")
            await self.terminer()

    async def _annuler_suppression(self) -> None:
        if self.en_cours or self.objet is None:
            return
        self.en_cours = True
        self.bouton_annuler_suppression.disable()
        try:
            action = annuler_suppression_chambre_virtuelle if self.virtuelle else annuler_suppression_type_chambre
            await run_io(action, self.objet["id"])
        except CatalogueInvalide as erreur:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify(str(erreur), type=_ton(str(erreur)))
            return
        finally:
            self.en_cours = False
            if not self.dialogue.is_deleted:
                self.bouton_annuler_suppression.enable()

        self.dialogue.delete()
        if self.page.is_deleted:
            return
        with self.page:
            ui.notify("Suppression annulée", type="positive")
            await self.terminer()

    async def _relier(self) -> None:
        if self.en_cours or self.objet is None or self.champ_relier is None or self.champ_relier.value is None:
            return
        self.en_cours = True
        self.bouton_relier.disable()
        try:
            await run_io(relier, self.virtuelle, self.objet["id"], int(self.champ_relier.value))
        except SynchronisationImpossible as erreur:
            if not self.page.is_deleted:
                with self.page:
                    ui.notify(str(erreur), type="warning")
            return
        finally:
            self.en_cours = False
            if not self.dialogue.is_deleted:
                self.bouton_relier.enable()

        self.dialogue.delete()
        if self.page.is_deleted:
            return
        with self.page:
            ui.notify("Relié au Channel Manager", type="positive")
            await self.terminer()


async def _nouveaux_wubook(virtuelle: bool, objet: dict | None) -> list[EcartType]:
    if objet is None or objet.get("wubook_id") is not None or objet.get("a_supprimer"):
        return []
    comparaison = await run_io(comparer_types)
    if comparaison is None:
        return []
    return [
        ecart
        for ecart in comparaison.ecarts
        if ecart.nature == NatureEcartType.nouveau and ecart.virtuelle == virtuelle
    ]


async def ouvrir_fiche_type(ligne: dict | None, terminer: _Terminer) -> ui.dialog | None:
    page = ui.context.client
    nouveaux = await _nouveaux_wubook(False, ligne)
    if page.is_deleted:
        return None
    with page:
        return _FicheType(
            virtuelle=False,
            objet=ligne,
            type_parent=None,
            nouveaux_wubook=nouveaux,
            terminer=terminer,
        ).dialogue


async def ouvrir_fiche_virtuelle(type_: dict, virtuelle: dict | None, terminer: _Terminer) -> ui.dialog | None:
    page = ui.context.client
    nouveaux = await _nouveaux_wubook(True, virtuelle)
    if page.is_deleted:
        return None
    with page:
        return _FicheType(
            virtuelle=True,
            objet=virtuelle,
            type_parent=type_,
            nouveaux_wubook=nouveaux,
            terminer=terminer,
        ).dialogue
