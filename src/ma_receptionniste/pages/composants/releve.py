from collections import Counter
from dataclasses import dataclass

from nicegui import Client, app, core, ui
from sqlmodel import select

from ma_receptionniste.auth import (
    CHEMIN_ADMIN_HOTELS,
    CHEMIN_CHOIX_HOTEL,
    CHEMIN_CONFIRMER_INSCRIPTION,
    CHEMIN_INSCRIPTION,
    CHEMIN_MOT_DE_PASSE_OUBLIE,
    CHEMIN_REINITIALISER_MOT_DE_PASSE,
    SessionReception,
    adresse_auth,
    autoriser_page,
    cible_locale,
    confirmer_releve,
    current_user,
    lire_session,
    logout_user,
)
from ma_receptionniste.comptes import IdentifiantsInvalides, TentativesBloquees, compte_desactive, verifier_releve
from ma_receptionniste.db import get_session_globale
from ma_receptionniste.models import User, UtilisateurHotel
from ma_receptionniste.tenant import contexte_hotel, exiger_hotel_id, run_io

_CLE_RELEVE = "releve"


@dataclass(frozen=True)
class _Profil:
    id: int
    nom: str
    email: str
    code_configure: bool


def _profils(hotel_id: int | None = None) -> list[_Profil]:
    hid = exiger_hotel_id() if hotel_id is None else int(hotel_id)
    with get_session_globale() as session:
        requete = (
            select(
                User.id,
                User.nom,
                User.email,
                UtilisateurHotel.code_pin_hash.is_not(None),
            )
            .join(UtilisateurHotel, UtilisateurHotel.user_id == User.id)
            .where(
                UtilisateurHotel.hotel_id == hid,
                UtilisateurHotel.actif.is_(True),
                User.actif.is_(True),
            )
            .order_by(User.nom, User.email)
        )
        return [_Profil(*ligne) for ligne in session.exec(requete)]


class Releve:
    def __init__(self, etat: SessionReception, *, destination: str | None = None) -> None:
        self.etat_montage = etat
        self.destination = destination
        self.client = ui.context.client
        self.depart = False
        self.verification = False
        self.verrouillee = False
        self.compte_revoque = False
        self.minuteur: ui.timer | None = None
        self.navigateur = app.storage.browser["id"]
        self.client.storage[_CLE_RELEVE] = self

        with ui.dialog().props("persistent no-shake").mark("dialogue-releve") as self.dialogue:
            with ui.card().classes("w-full min-h-0 items-center justify-center p-0"):
                with ui.column().classes("w-full max-w-[30rem] gap-4 p-4 sm:p-6"):
                    self.titre = ui.label("Changer d’utilisateur").classes("text-xl font-semibold")
                    self.contenu = ui.column().classes("w-full min-h-0 gap-3")
                    with ui.row().classes("w-full justify-between gap-2 flex-wrap"):
                        self.annuler = ui.button("Annuler", on_click=self._annuler).props("flat")
                        ui.button("Se déconnecter", on_click=self.deconnecter).props("flat")

        self.dialogue.bind_visibility_from(self.dialogue, "value")
        compte_desactive.subscribe(self._invalider_compte)
        self.client.on_connect(self._surveiller)

    def _invalider_compte(self, cible: tuple[int | None, int]) -> None:
        hotel_id, user_id = cible
        if self.etat_montage.user_id == user_id and (hotel_id is None or self.etat_montage.hotel_id == hotel_id):
            self.compte_revoque = True

    def _surveiller(self) -> None:
        self.synchroniser()
        if self.minuteur is None:
            self.minuteur = ui.timer(1.0, self.synchroniser, immediate=False)

    def ouvrir(self) -> None:
        etat = self.synchroniser()
        if etat is not None and not self.dialogue.value:
            self._lister()
            self.dialogue.open()

    def synchroniser(self) -> SessionReception | None:
        if self.depart or self.client.is_deleted:
            return None
        etat = lire_session()
        if etat is None:
            self.deconnecter()
            return None
        if etat.generation != self.etat_montage.generation or (self.destination and not etat.verrouillee):
            self._revenir()
            return None
        if self.compte_revoque:
            self.deconnecter()
            return None

        if etat.verrouillee != self.verrouillee:
            self.verrouillee = etat.verrouillee
            self.dialogue.props.set_bool("maximized", self.verrouillee)
            self.titre.set_text("Session verrouillée" if self.verrouillee else "Changer d’utilisateur")
            self.annuler.set_visibility(not self.verrouillee)
            if not self.verrouillee:
                self.dialogue.close()
                self.contenu.clear()

        if self.verrouillee and not self.dialogue.value:
            self._lister()
            self.dialogue.open()
        return etat

    def autorise_evenement(self, element_id: int) -> bool:
        etat = self.synchroniser()
        if etat is None:
            return False
        if current_user(ignorer_echeance=True) is None:
            self.deconnecter()
            return False
        if not self.dialogue.value:
            return not etat.verrouillee
        return any(element.id == element_id for element in self.dialogue.descendants(include_self=True))

    def _lister(self) -> None:
        self.contenu.clear()
        profils = _profils(self.etat_montage.hotel_id)
        occurrences = Counter(profil.nom for profil in profils)
        with self.contenu:
            with ui.column().classes("w-full max-h-[45dvh] overflow-y-auto gap-2"):
                for profil in profils:
                    libelle = profil.nom if occurrences[profil.nom] == 1 else f"{profil.nom} · {profil.email}"
                    ui.button(libelle, on_click=lambda p=profil: self._choisir(p)).props(
                        "outline no-caps align=left"
                    ).classes("w-full")

    def _choisir(self, profil: _Profil) -> None:
        self.contenu.clear()
        changement = profil.id != self.etat_montage.user_id
        with self.contenu:
            ui.label(profil.nom).classes("font-semibold")
            if changement:
                ui.label("Les onglets seront rechargés et les saisies non enregistrées seront perdues.").classes(
                    "text-sm"
                )
            champ = ui.input("Code à 4 chiffres" if profil.code_configure else "Mot de passe", password=True).classes(
                "w-full"
            )
            if profil.code_configure:
                champ.props("inputmode=numeric maxlength=4 autocomplete=off")
            erreur = ui.label().classes("text-sm text-negative").props('role="status"')

            async def valider() -> None:
                if self.verification or not self.dialogue.value:
                    return
                avant = self.synchroniser()
                if avant is None or champ.is_deleted:
                    return
                secret = champ.value or ""
                if not secret:
                    erreur.set_text("Saisissez le code." if profil.code_configure else "Saisissez le mot de passe.")
                    return
                self.verification = True
                bouton.disable()
                champ.set_value("")
                try:
                    compte = await run_io(verifier_releve, self.navigateur, profil.id, secret)
                except IdentifiantsInvalides:
                    if not erreur.is_deleted:
                        erreur.set_text("Code incorrect." if profil.code_configure else "Mot de passe incorrect.")
                except TentativesBloquees:
                    if not erreur.is_deleted:
                        erreur.set_text("Trop de tentatives. Réessayez dans quelques minutes.")
                else:
                    if compte is None or self.compte_revoque or champ.is_deleted or not self.dialogue.value:
                        return
                    if confirmer_releve(avant, compte):
                        if changement or self.destination:
                            self._revenir()
                        else:
                            self.dialogue.close()
                            self.contenu.clear()
                    else:
                        self.synchroniser()
                finally:
                    self.verification = False
                    if not bouton.is_deleted:
                        bouton.enable()

            with ui.row().classes("w-full items-center justify-end gap-2 flex-wrap"):
                ui.button("Choisir un autre utilisateur", on_click=self._lister).props("flat no-caps")
                bouton = ui.button("Changer et recharger" if changement else "Reprendre la session", on_click=valider)
            champ.on("keydown.enter", valider)
            champ.run_method("focus")

    def _annuler(self) -> None:
        etat = self.synchroniser()
        if etat is not None and not etat.verrouillee:
            self.dialogue.close()
            self.contenu.clear()

    def _revenir(self) -> None:
        self.depart = True
        ui.navigate.to(self.destination or cible_locale(self.client.request))

    def deconnecter(self) -> None:
        self.depart = True
        logout_user()
        ui.navigate.to(adresse_auth("/login", self.destination or cible_locale(self.client.request)))


def enregistrer_controle_evenements() -> None:
    @core.sio.on("event")
    def distribuer(sid: str, message: dict) -> None:
        if not isinstance(message, dict) or not isinstance(message.get("id"), int):
            return
        client_id = message.get("client_id")
        if not isinstance(client_id, str) or client_id not in core.sio.rooms(sid):
            return
        client = Client.instances.get(client_id)
        if client is None or not client.has_socket_connection:
            return
        environ = core.sio.get_environ(sid) or {}
        navigateur = environ.get("asgi.scope", {}).get("session", {}).get("id")
        if navigateur != client.request.session["id"]:
            return
        with client:
            releve = client.storage.get(_CLE_RELEVE)
            if releve is None:
                chemin = client.request.url.path
                if chemin in {"/login", CHEMIN_MOT_DE_PASSE_OUBLIE, CHEMIN_INSCRIPTION}:
                    if lire_session() is not None:
                        return
                    client.handle_event(message)
                    return
                if chemin in {CHEMIN_REINITIALISER_MOT_DE_PASSE, CHEMIN_CONFIRMER_INSCRIPTION}:
                    client.handle_event(message)
                    return
                if chemin == CHEMIN_CHOIX_HOTEL:
                    etat = lire_session()
                    if etat is None or not autoriser_page(client.request, etat) or current_user() is None:
                        return
                    client.handle_event(message)
                    return
                if chemin == CHEMIN_ADMIN_HOTELS or chemin.startswith("/admin/"):
                    etat = lire_session()
                    user = current_user()
                    if (
                        etat is None
                        or not autoriser_page(client.request, etat)
                        or user is None
                        or not user.est_super_admin
                    ):
                        return
                    with contexte_hotel(None):
                        client.handle_event(message)
                    return
                return
            if not releve.autorise_evenement(message.get("id")):
                return
            with contexte_hotel(releve.etat_montage.hotel_id):
                client.handle_event(message)
