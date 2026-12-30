from nicegui import ui

from ma_receptionniste.categories_comptables import (
    CategorieComptableInvalide,
    LigneCategorieComptable,
    creer_categorie_comptable,
    lister_categories_comptables,
    modifier_categorie_comptable,
    supprimer_categorie_comptable,
)
from ma_receptionniste.consultations import lister_produits
from ma_receptionniste.facturation import centimes, format_euros
from ma_receptionniste.models import LIBELLES_CATEGORIE_PRODUIT, CategorieProduit, LiaisonWubook, Produit
from ma_receptionniste.pages.layout import badge, etat_vide, page
from ma_receptionniste.saisie import (
    TAUX_TVA_DEFAUT,
    TAUX_TVA_POUR_MILLE,
    ProduitInvalide,
    creer_produit,
    definir_produit_actif,
    modifier_produit,
)
from ma_receptionniste.tenant import run_io
from ma_receptionniste.wubook import ImportWubookImpossible, liaison_wubook_hotel, lister_supplements_wubook

_ESPACE_FINE = "\u202f"


def _euros(montant: int) -> float:
    return montant / 100


def _champ_prix(libelle: str) -> ui.number:
    champ = ui.number(libelle, step=0.01, precision=2, format="%.2f")
    champ.props["suffix"] = "€"
    return champ


def _prix_saisi(valeur: float | None) -> int | None:
    if valeur is None:
        return None
    try:
        return centimes(valeur)
    except (ArithmeticError, ValueError):
        return None


def _libelle_taux(pour_mille: int) -> str:
    entier, dixieme = divmod(pour_mille, 10)
    texte = f"{entier},{dixieme}" if dixieme else str(entier)
    return f"{texte}{_ESPACE_FINE}%"


def _champ_tva(valeur: int = TAUX_TVA_DEFAUT, *, classes: str = "w-full min-w-0") -> ui.select:
    return ui.select(
        {taux: _libelle_taux(taux) for taux in TAUX_TVA_POUR_MILLE},
        label="TVA",
        value=valeur,
    ).classes(classes)


def _taux_saisi(valeur: int | None) -> int | None:
    if isinstance(valeur, bool) or not isinstance(valeur, int):
        return None
    return valeur


def _champ_categorie(valeur: str | None = None, *, classes: str = "w-full min-w-0") -> ui.select:
    options = {"": "Aucune"} | {cat.value: lib for cat, lib in LIBELLES_CATEGORIE_PRODUIT.items()}
    return ui.select(options, label="Catégorie statistique", value=valeur or "").classes(classes)


def _categorie_saisie(valeur: str | None) -> str | None:
    propre = (valeur or "").strip()
    return propre or None


def _options_comptables(categories: list[LigneCategorieComptable]) -> dict[int, str]:
    # 0 vaut « aucune » : NiceGUI affiche une option None comme un champ vide.
    return {0: "Aucune"} | {c.id: f"{c.nom} · TVA {_libelle_taux(c.taux_tva_pour_mille)}" for c in categories}


def _libelle_categorie(categorie: CategorieProduit | str | None) -> str | None:
    if not categorie:
        return None
    try:
        cat = categorie if isinstance(categorie, CategorieProduit) else CategorieProduit(str(categorie))
    except ValueError:
        return None
    return LIBELLES_CATEGORIE_PRODUIT[cat]


@ui.page("/produits")
async def produits() -> None:
    catalogue = await run_io(lister_produits)
    categories = await run_io(lister_categories_comptables)
    liaison = await run_io(liaison_wubook_hotel)
    wubook_actif = liaison is not None and liaison != LiaisonWubook.aucune
    texte = ""
    ecriture = False
    produit_edite: int | None = None
    bouton_lister_wubook: ui.button | None = None

    def correspondants() -> list[Produit]:
        requete = " ".join(texte.casefold().split())
        if not requete:
            return list(catalogue)
        return [produit for produit in catalogue if requete in produit.nom.casefold()]

    def phrase(nombre: int) -> str:
        if nombre == 0:
            return "Aucun produit"
        if nombre == 1:
            return "1 produit"
        return f"{nombre} produits"

    def appliquer_taux_categorie(champ_categorie: ui.select, champ_tva: ui.select) -> None:
        """Le taux vient de la catégorie choisie ; il ne se saisit que pour un produit sans catégorie."""
        choisie = next((c for c in categories if c.id == champ_categorie.value), None)
        if choisie is not None:
            champ_tva.set_value(choisie.taux_tva_pour_mille)
        champ_tva.set_enabled(choisie is None)

    @ui.refreshable
    def tableau() -> None:
        lignes = correspondants()
        compteur.set_text(phrase(len(lignes)))
        if not lignes:
            message = (
                "Aucun produit. Ajoutez-en un avec le formulaire ci-dessus."
                if not catalogue
                else "Aucun produit ne correspond."
            )
            etat_vide("inventory_2" if not catalogue else "search_off", message)
            return
        with ui.element("div").classes("w-full border-b border-slate-200 produits-entete"):
            for titre, classes in (
                ("Nom", ""),
                ("Prix TTC", " text-right"),
                ("TVA", " text-right"),
                ("Récurrent", ""),
                ("ID Channel Manager", ""),
                ("Qté/jour Channel Manager", ""),
                ("État", ""),
                ("", ""),
            ):
                ui.label(titre).classes("text-xs font-semibold text-ardoise" + classes)
        noms_categories = {c.id: c.nom for c in categories}
        for produit in lignes:
            _ligne(produit, noms_categories.get(produit.categorie_comptable_id))

    def _ligne(produit: Produit, categorie_comptable: str | None) -> None:
        def modifier_celui_ci(produit: Produit = produit) -> None:
            ouvrir_edition(produit)

        async def basculer_celui_ci(produit: Produit = produit) -> None:
            await basculer(produit.id, not produit.actif)

        with (
            ui.element("div")
            .classes("w-full border-b border-slate-100 text-sm produits-ligne")
            .mark(f"ligne-produit-{produit.id}")
        ):
            with ui.element("div").classes("prod-cell-nom flex items-center gap-2 flex-wrap"):
                ui.label(produit.nom).mark(f"nom-produit-{produit.id}")
                if categorie_comptable:
                    badge(categorie_comptable, "primary")
                lib_cat = _libelle_categorie(produit.categorie)
                if lib_cat:
                    badge(lib_cat, "ardoise")
            ui.label(format_euros(produit.prix_unitaire_centimes)).classes("prod-cell-prix")
            ui.label(_libelle_taux(produit.taux_tva_pour_mille)).classes("prod-cell-tva").mark(
                f"tva-produit-{produit.id}"
            )
            ui.label("Oui" if produit.recurrent else "—").classes("prod-cell-recurrent").mark(
                f"recurrent-etat-{produit.id}"
            )
            ui.label(str(produit.wubook_addon_id or "—")).classes("prod-cell-wubook").mark(
                f"wubook-addon-id-{produit.id}"
            )
            ui.label("Oui" if produit.wubook_quantite_par_jour else "—").classes("prod-cell-parjour").mark(
                f"wubook-par-jour-{produit.id}"
            )
            with ui.element("div").classes("prod-cell-etat"):
                if produit.actif:
                    badge("Actif", "positive")
                else:
                    badge("Inactif", "ardoise")
            with ui.element("div").classes("prod-cell-actions"):
                ui.button("Modifier", on_click=modifier_celui_ci).props("flat dense color=primary").mark(
                    f"modifier-produit-{produit.id}"
                )
                ui.button(
                    "Réactiver" if not produit.actif else "Désactiver",
                    on_click=basculer_celui_ci,
                ).props("flat dense color=ardoise").mark(f"actif-produit-{produit.id}")

    async def recharger_catalogue() -> None:
        nonlocal catalogue
        produits_lus = await run_io(lister_produits)
        if produits_lus is None:
            return
        catalogue = produits_lus
        await tableau.refresh()

    async def recharger_categories() -> None:
        nonlocal categories
        lues = await run_io(lister_categories_comptables)
        if lues is None:
            return
        categories = lues
        options = _options_comptables(categories)
        for champ, champ_tva in ((comptable, tva), (comptable_edition, tva_edition)):
            champ.set_options(options, value=champ.value if champ.value in options else 0)
            appliquer_taux_categorie(champ, champ_tva)
        await liste_categories.refresh()
        # Un nouveau taux de catégorie change aussi celui de ses produits.
        await recharger_catalogue()

    async def ecrire_categorie(message: str, fonction, *arguments) -> bool:
        nonlocal ecriture
        if ecriture:
            return False
        ecriture = True
        try:
            resultat = await run_io(fonction, *arguments)
        except CategorieComptableInvalide as erreur:
            ui.notify(str(erreur), type="warning")
            return False
        finally:
            ecriture = False
        await recharger_categories()
        if resultat is not False:
            ui.notify(message, type="positive")
        return True

    async def ajouter_categorie() -> None:
        if await ecrire_categorie(
            "Catégorie ajoutée", creer_categorie_comptable, nom_categorie.value, _taux_saisi(tva_categorie.value)
        ):
            nom_categorie.set_value("")

    @ui.refreshable
    def liste_categories() -> None:
        if not categories:
            etat_vide("category", "Aucune catégorie comptable. Ajoutez-en une ci-dessus.")
            return
        for categorie in categories:
            _ligne_categorie(categorie)

    def _ligne_categorie(categorie: LigneCategorieComptable) -> None:
        async def enregistrer_celle_ci() -> None:
            await ecrire_categorie(
                "Catégorie modifiée",
                modifier_categorie_comptable,
                categorie.id,
                champ_nom.value,
                _taux_saisi(champ_taux.value),
            )

        async def supprimer_celle_ci() -> None:
            await ecrire_categorie("Catégorie supprimée", supprimer_categorie_comptable, categorie.id)

        with ui.row().classes("w-full items-center gap-2 flex-wrap border-b border-slate-100 pb-2"):
            champ_nom = (
                ui.input("Nom", value=categorie.nom)
                .classes("grow min-w-[10rem]")
                .mark(f"nom-categorie-{categorie.id}")
            )
            champ_taux = _champ_tva(categorie.taux_tva_pour_mille, classes="w-24").mark(
                f"tva-categorie-{categorie.id}"
            )
            ui.label(phrase(categorie.nb_produits)).classes("text-xs text-ardoise w-24")
            ui.button("Enregistrer", on_click=enregistrer_celle_ci).props("flat dense color=primary").mark(
                f"enregistrer-categorie-{categorie.id}"
            )
            suppression = (
                ui.button("Supprimer", on_click=supprimer_celle_ci)
                .props("flat dense color=ardoise")
                .mark(f"supprimer-categorie-{categorie.id}")
            )
            if categorie.nb_produits:
                suppression.disable()
                suppression.tooltip("Retirez d'abord ses produits")

    async def filtrer(evenement) -> None:
        nonlocal texte
        texte = evenement.value or ""
        await tableau.refresh()

    def ouvrir_edition(produit: Produit) -> None:
        nonlocal produit_edite
        produit_edite = produit.id
        nom_edition.set_value(produit.nom)
        prix_edition.set_value(_euros(produit.prix_unitaire_centimes))
        tva_edition.set_value(produit.taux_tva_pour_mille)
        recurrent_edition.set_value(bool(produit.recurrent))
        wubook_edition.set_value(str(produit.wubook_addon_id or ""))
        wubook_par_jour_edition.set_value(produit.wubook_quantite_par_jour)
        cat_val = (
            produit.categorie.value if isinstance(produit.categorie, CategorieProduit) else (produit.categorie or "")
        )
        categorie_edition.set_value(str(cat_val))
        comptable_edition.set_value(produit.categorie_comptable_id or 0)
        appliquer_taux_categorie(comptable_edition, tva_edition)
        dialogue.open()

    async def ajouter() -> None:
        nonlocal ecriture
        if ecriture:
            return
        if not (nom.value or "").strip():
            ui.notify("Le nom est obligatoire", type="warning")
            return
        montant = _prix_saisi(prix.value)
        if montant is None:
            ui.notify("Le prix est obligatoire", type="warning")
            return
        taux = _taux_saisi(tva.value)
        if taux is None:
            ui.notify("Le taux de TVA est obligatoire", type="warning")
            return
        ecriture = True
        bouton_creer.disable()
        try:
            await run_io(
                creer_produit,
                nom.value,
                montant,
                taux_tva_pour_mille=taux,
                recurrent=bool(recurrent.value),
                wubook_addon_id=wubook.value,
                wubook_quantite_par_jour=bool(wubook_par_jour.value),
                categorie=_categorie_saisie(categorie.value),
                categorie_comptable_id=comptable.value or None,
            )
        except ProduitInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            nom.set_value("")
            prix.set_value(None)
            comptable.set_value(0)
            tva.set_value(TAUX_TVA_DEFAUT)
            recurrent.set_value(False)
            wubook.set_value("")
            wubook_par_jour.set_value(False)
            categorie.set_value("")
            await recharger_catalogue()
            ui.notify("Produit ajouté", type="positive")
        finally:
            ecriture = False
            bouton_creer.enable()

    async def enregistrer() -> None:
        nonlocal ecriture
        if ecriture or produit_edite is None:
            return
        if not (nom_edition.value or "").strip():
            ui.notify("Le nom est obligatoire", type="warning")
            return
        montant = _prix_saisi(prix_edition.value)
        if montant is None:
            ui.notify("Le prix est obligatoire", type="warning")
            return
        taux = _taux_saisi(tva_edition.value)
        if taux is None:
            ui.notify("Le taux de TVA est obligatoire", type="warning")
            return
        ecriture = True
        bouton_enregistrer.disable()
        try:
            modifie = await run_io(
                modifier_produit,
                produit_edite,
                nom_edition.value,
                montant,
                taux_tva_pour_mille=taux,
                recurrent=bool(recurrent_edition.value),
                wubook_addon_id=wubook_edition.value,
                wubook_quantite_par_jour=bool(wubook_par_jour_edition.value),
                categorie=_categorie_saisie(categorie_edition.value),
                categorie_comptable_id=comptable_edition.value or None,
            )
        except ProduitInvalide as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            dialogue.close()
            await recharger_catalogue()
            if modifie:
                ui.notify("Produit modifié", type="positive")
        finally:
            ecriture = False
            bouton_enregistrer.enable()

    async def basculer(produit_id: int, actif: bool) -> None:
        nonlocal ecriture
        if ecriture:
            return
        ecriture = True
        try:
            modifie = await run_io(definir_produit_actif, produit_id, actif)
        except ProduitInvalide as erreur:
            await recharger_catalogue()
            ui.notify(str(erreur), type="warning")
        else:
            await recharger_catalogue()
            if modifie:
                ui.notify("Produit réactivé" if actif else "Produit désactivé", type="positive")
        finally:
            ecriture = False

    async def lister_ids_wubook() -> None:
        bouton_lister_wubook.props("loading")
        try:
            supplements = await run_io(lister_supplements_wubook)
        except ImportWubookImpossible as erreur:
            ui.notify(str(erreur), type="warning")
        else:
            if supplements is not None:
                tableau_wubook.rows = [{"id": identifiant, "nom": nom} for identifiant, nom in supplements]
                dialogue_wubook.open()
        finally:
            bouton_lister_wubook.props(remove="loading")

    with page("/produits", "Produits", responsive=True):
        with (
            ui.dialog().mark("dialogue-supplements-wubook") as dialogue_wubook,
            ui.card().classes("w-[36rem] max-w-full gap-3 p-4 sm:p-5"),
        ):
            ui.label("Suppléments Channel Manager").classes("text-base font-semibold")
            tableau_wubook = (
                ui.table(
                    columns=[
                        {"name": "nom", "label": "Produit", "field": "nom", "align": "left"},
                        {"name": "id", "label": "ID Channel Manager", "field": "id", "align": "right"},
                    ],
                    rows=[],
                    row_key="id",
                    pagination=0,
                )
                .props("wrap-cells")
                .classes("w-full max-w-full max-h-[60vh] select-text")
                .mark("supplements-wubook")
            )
            tableau_wubook.props["no-data-label"] = "Aucun supplément Channel Manager"
            ui.button("Fermer", on_click=dialogue_wubook.close).props("flat").classes("self-end")
        with (
            ui.dialog().mark("dialogue-categories") as dialogue_categories,
            ui.card().classes("w-[40rem] max-w-full gap-3 p-4 sm:p-5"),
        ):
            ui.label("Catégories comptables").classes("text-base font-semibold")
            ui.label(
                "Les recettes sont regroupées par catégorie. Tous les produits d'une catégorie ont son taux de TVA : "
                "le modifier change aussi celui de ses produits, sans toucher aux ventes déjà notées."
            ).classes("text-xs text-ardoise")
            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                nom_categorie = ui.input("Nouvelle catégorie").classes("grow min-w-[10rem]").mark("nom-categorie")
                tva_categorie = _champ_tva(classes="w-24").mark("tva-categorie")
                ui.button("Ajouter", icon="add", on_click=ajouter_categorie).mark("creer-categorie")
            with ui.column().classes("w-full gap-2 max-h-[50vh] overflow-y-auto flex-nowrap"):
                liste_categories()
            ui.button("Fermer", on_click=dialogue_categories.close).props("flat").classes("self-end")
        with ui.dialog() as dialogue, ui.card().classes("w-[28rem] max-w-full gap-3 p-4 sm:p-5"):
            ui.label("Modifier le produit").classes("text-base font-semibold")
            nom_edition = ui.input("Nom").classes("w-full").mark("nom-edition")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
                prix_edition = _champ_prix("Prix TTC").classes("w-full min-w-0").mark("prix-edition")
                tva_edition = _champ_tva().mark("tva-edition")
            comptable_edition = (
                ui.select(_options_comptables(categories), label="Catégorie comptable", value=0)
                .classes("w-full")
                .on_value_change(lambda: appliquer_taux_categorie(comptable_edition, tva_edition))
                .mark("comptable-edition")
            )
            wubook_edition = (
                ui.input("ID du supplément Channel Manager")
                .props("inputmode=numeric")
                .classes("w-full")
                .mark("wubook-edition")
            )
            categorie_edition = _champ_categorie(classes="w-full").mark("categorie-edition")
            wubook_par_jour_edition = ui.checkbox("Quantité par jour (Channel Manager)").mark("wubook-par-jour-edition")
            recurrent_edition = ui.checkbox("Récurrent").mark("recurrent-edition")
            with ui.row().classes("w-full justify-end gap-2 pt-2 flex-wrap"):
                ui.button("Annuler", on_click=dialogue.close).props("flat color=ardoise")
                bouton_enregistrer = ui.button("Enregistrer", on_click=enregistrer).mark("enregistrer-produit")
        with ui.column().classes("w-full gap-4 min-w-0 produits-conteneur"):
            with (
                ui.card()
                .props("flat bordered")
                .classes("w-full max-w-full min-w-0 rounded-lg px-3 sm:px-4 py-3 gap-3 overflow-hidden")
            ):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    ui.label("Nouveau produit").classes("text-sm font-semibold")
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.button("Catégories comptables", icon="category", on_click=dialogue_categories.open).props(
                            "outline"
                        ).mark("ouvrir-categories")
                        if wubook_actif:
                            bouton_lister_wubook = (
                                ui.button("Lister ID produit Channel Manager", icon="list", on_click=lister_ids_wubook)
                                .props("outline")
                                .mark("lister-produits-wubook")
                            )
                with ui.element("div").classes("w-full produits-form-champs"):
                    nom = ui.input("Nom").classes("w-full min-w-0").mark("nom-produit")
                    prix = _champ_prix("Prix TTC").classes("w-full min-w-0").mark("prix-produit")
                    tva = _champ_tva().mark("tva-produit")
                    wubook = (
                        ui.input("ID du supplément Channel Manager")
                        .props("inputmode=numeric")
                        .classes("w-full min-w-0")
                        .mark("wubook-produit")
                    )
                with ui.element("div").classes("w-full produits-form-action"):
                    with ui.row().classes("items-center gap-x-4 gap-y-1 flex-wrap"):
                        comptable = (
                            ui.select(_options_comptables(categories), label="Catégorie comptable", value=0)
                            .classes("w-full sm:w-56 min-w-0")
                            .on_value_change(lambda: appliquer_taux_categorie(comptable, tva))
                            .mark("comptable-produit")
                        )
                        categorie = _champ_categorie(classes="w-full sm:w-48 min-w-0").mark("categorie-produit")
                        recurrent = ui.checkbox("Récurrent").mark("recurrent-produit")
                        wubook_par_jour = ui.checkbox("Quantité par jour (Channel Manager)").mark(
                            "wubook-par-jour-produit"
                        )
                    bouton_creer = (
                        ui.button("Ajouter le produit", icon="add", on_click=ajouter)
                        .classes("produits-bouton-creer shrink-0")
                        .mark("creer-produit")
                    )
            with (
                ui.card()
                .props("flat bordered")
                .classes("w-full max-w-full min-w-0 rounded-lg p-0 gap-0 overflow-hidden")
            ):
                with ui.row().classes(
                    "w-full items-center justify-between gap-3 px-3 sm:px-4 py-3 border-b border-slate-200 flex-wrap"
                ):
                    compteur = ui.label().classes("text-sm text-ardoise")
                    recherche = (
                        ui.input(placeholder="Rechercher un produit…")
                        .props("clearable")
                        .classes("w-full sm:w-80 md:w-96 max-w-full")
                        .on_value_change(filtrer)
                        .mark("recherche-produit")
                    )
                    with recherche.add_slot("prepend"):
                        ui.icon("search", size="1.1rem")
                tableau()
