"""Gestion des erreurs et traduction des exceptions métier pour l'API REST."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ma_receptionniste.email_hotel import (
    CompteEmailIndisponible,
    ConnexionEmailHotelImpossible,
    ErreurEmailHotel,
)
from ma_receptionniste.etiquettes import EtiquetteInvalide
from ma_receptionniste.evenements import EvenementInvalide
from ma_receptionniste.facturation import (
    ApercuPerime,
    EmissionImpossible,
    MentionsManquantes,
    PdfIndisponible,
    RemplacementInterdit,
)
from ma_receptionniste.modes_paiement import ModePaiementInvalide
from ma_receptionniste.paiements import (
    AccesPaiementAdminRefuse,
    ConfigurationPaiementInvalide,
    ConnexionPSPImpossible,
    ErreurPaiement,
    OperationPSPImpossible,
)
from ma_receptionniste.saisie import (
    CatalogueInvalide,
    FacturationImpossible,
    FicheInvalide,
    ProduitInvalide,
    ReglementInvalide,
)
from ma_receptionniste.sejours import SejourInvalide
from ma_receptionniste.tarifs import TarifInvalide
from ma_receptionniste.tarifs_wubook import DifferencesPerimees, SynchronisationImpossible
from ma_receptionniste.taxes_sejour import TaxeSejourInvalide

_LOGGER = logging.getLogger(__name__)

_MOTS_CONFLIT = (
    "existe déjà",
    "déjà facturé",
    "déjà facturée",
    "occupée",
    "bloqué",
    "utilisé",
    "utilisée",
    "chevauche",
)


class ErreurApi(Exception):
    """Erreur HTTP structurée de l'API REST."""

    def __init__(
        self,
        status_code: int,
        code: str,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = int(status_code)
        self.code = code
        self.detail = detail
        self.headers = headers


def _reponse_erreur(
    request: Request,
    status_code: int,
    code: str,
    detail: str,
    *,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    request.state.api_error_code = code
    contenu: dict[str, Any] = {"detail": detail, "code": code}
    if extra:
        contenu.update(extra)
    return JSONResponse(contenu, status_code=status_code, headers=headers)


def _statut_metier(message: str, *, defaut: int = 400) -> int:
    texte = message.casefold()
    if "introuvable" in texte:
        return 404
    if any(mot in texte for mot in _MOTS_CONFLIT):
        return 409
    return defaut


def enregistrer_gestionnaires_erreurs(api_app: FastAPI) -> None:
    """Enregistre les gestionnaires d'exceptions sur l'application FastAPI de l'API."""

    @api_app.exception_handler(ErreurApi)
    async def _gerer_erreur_api(request: Request, exc: ErreurApi) -> JSONResponse:
        return _reponse_erreur(request, exc.status_code, exc.code, exc.detail, headers=exc.headers)

    @api_app.exception_handler(HTTPException)
    async def _gerer_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else "Requête invalide."
        return _reponse_erreur(
            request,
            exc.status_code,
            "erreur_http",
            detail,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @api_app.exception_handler(RequestValidationError)
    async def _gerer_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _reponse_erreur(
            request,
            422,
            "validation_invalide",
            "Paramètres ou corps de requête invalides.",
            extra={"erreurs": jsonable_encoder(exc.errors(), custom_encoder={Exception: str})},
        )

    @api_app.exception_handler(SejourInvalide)
    async def _gerer_sejour_invalide(request: Request, exc: SejourInvalide) -> JSONResponse:
        message = str(exc)
        statut = _statut_metier(message, defaut=400)
        code = "introuvable" if statut == 404 else ("conflit_sejour" if statut == 409 else "sejour_invalide")
        return _reponse_erreur(request, statut, code, message)

    @api_app.exception_handler(EmissionImpossible)
    async def _gerer_emission_impossible(request: Request, exc: EmissionImpossible) -> JSONResponse:
        message = str(exc)
        if isinstance(exc, PdfIndisponible):
            return _reponse_erreur(request, 503, "pdf_indisponible", message)
        if isinstance(exc, MentionsManquantes):
            return _reponse_erreur(request, 422, "mentions_manquantes", message)
        if isinstance(exc, ApercuPerime):
            return _reponse_erreur(request, 409, "apercu_perime", message)
        if isinstance(exc, RemplacementInterdit):
            return _reponse_erreur(request, 409, "remplacement_interdit", message)
        statut = 404 if "introuvable" in message.casefold() else 409
        return _reponse_erreur(request, statut, "facturation_impossible", message)

    @api_app.exception_handler(FacturationImpossible)
    async def _gerer_facturation_impossible(request: Request, exc: FacturationImpossible) -> JSONResponse:
        message = str(exc)
        statut = 404 if "introuvable" in message.casefold() else 409
        return _reponse_erreur(request, statut, "facturation_impossible", message)

    @api_app.exception_handler(AccesPaiementAdminRefuse)
    async def _gerer_acces_paiement_refuse(request: Request, exc: AccesPaiementAdminRefuse) -> JSONResponse:
        return _reponse_erreur(request, 403, "acces_refuse", str(exc))

    @api_app.exception_handler(ErreurPaiement)
    async def _gerer_erreur_paiement(request: Request, exc: ErreurPaiement) -> JSONResponse:
        message = str(exc)
        texte = message.casefold()
        if isinstance(exc, ConnexionPSPImpossible):
            return _reponse_erreur(request, 502, "connexion_psp_impossible", message)
        if isinstance(exc, OperationPSPImpossible):
            code_psp = exc.code or ""
            if code_psp in {"reseau", "timeout"} or code_psp.startswith("http_5"):
                statut = 502
            elif "introuvable" in texte:
                statut = 404
            else:
                statut = 409
            return _reponse_erreur(request, statut, "operation_psp_impossible", message)
        if isinstance(exc, ConfigurationPaiementInvalide):
            statut = _statut_metier(message, defaut=400)
            return _reponse_erreur(request, statut, "configuration_paiement_invalide", message)
        if "introuvable" in texte:
            return _reponse_erreur(request, 404, "introuvable", message)
        mots_conflit_paiement = (
            "seul",
            "seule",
            "déjà",
            "n’est plus",
            "n'est plus",
            "n’est pas",
            "n'est pas",
            "supérieur au solde",
        )
        if any(mot in texte for mot in mots_conflit_paiement):
            return _reponse_erreur(request, 409, "paiement_invalide", message)
        return _reponse_erreur(request, 400, "paiement_invalide", message)

    @api_app.exception_handler(ErreurEmailHotel)
    async def _gerer_erreur_email_hotel(request: Request, exc: ErreurEmailHotel) -> JSONResponse:
        message = str(exc)
        if isinstance(exc, CompteEmailIndisponible):
            return _reponse_erreur(request, 503, "messagerie_indisponible", message)
        if isinstance(exc, ConnexionEmailHotelImpossible):
            return _reponse_erreur(request, 502, "envoi_email_impossible", message)
        statut = _statut_metier(message, defaut=400)
        return _reponse_erreur(request, statut, "email_invalide", message)

    @api_app.exception_handler(TarifInvalide)
    async def _gerer_tarif_invalide(request: Request, exc: TarifInvalide) -> JSONResponse:
        message = str(exc)
        texte = message.casefold()
        if "introuvable" in texte or "n'existe plus" in texte:
            statut = 404
        else:
            statut = _statut_metier(message, defaut=400)
        return _reponse_erreur(request, statut, "tarif_invalide", message)

    @api_app.exception_handler(DifferencesPerimees)
    async def _gerer_differences_perimees(request: Request, exc: DifferencesPerimees) -> JSONResponse:
        return _reponse_erreur(request, 409, "differences_perimees", str(exc))

    @api_app.exception_handler(SynchronisationImpossible)
    async def _gerer_synchro_tarifs_impossible(request: Request, exc: SynchronisationImpossible) -> JSONResponse:
        message = str(exc)
        texte = message.casefold()
        if "déjà en cours" in texte or "désactivé" in texte:
            statut = 409
        elif "renseignez" in texte or "configurez" in texte or "invalide" in texte:
            statut = 400
        else:
            statut = 502
        return _reponse_erreur(request, statut, "synchronisation_tarifs_impossible", message)

    for exc_classe, code in (
        (FicheInvalide, "fiche_invalide"),
        (CatalogueInvalide, "catalogue_invalide"),
        (ProduitInvalide, "produit_invalide"),
        (ReglementInvalide, "reglement_invalide"),
        (EvenementInvalide, "evenement_invalide"),
        (EtiquetteInvalide, "etiquette_invalide"),
        (TaxeSejourInvalide, "taxe_sejour_invalide"),
        (ModePaiementInvalide, "mode_paiement_invalide"),
    ):

        @api_app.exception_handler(exc_classe)
        async def _gerer_metier(request: Request, exc: Exception, *, code_err: str = code) -> JSONResponse:
            message = str(exc)
            statut = _statut_metier(message, defaut=400)
            return _reponse_erreur(request, statut, code_err, message)

    @api_app.exception_handler(Exception)
    async def _gerer_exception_imprevue(request: Request, exc: Exception) -> JSONResponse:
        _LOGGER.warning("Erreur interne inattendue sur l'API %s %s: %s", request.method, request.url.path, exc)
        return _reponse_erreur(request, 500, "erreur_interne", "Erreur interne du serveur.")
