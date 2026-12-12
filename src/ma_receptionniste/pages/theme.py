from datetime import UTC, date, datetime

from nicegui import app, ui

COULEURS = {
    "primary": "#1f4e5f",
    "secondary": "#7c6fb0",
    "accent": "#c08a3e",
    "positive": "#2f855a",
    "negative": "#c53030",
    "warning": "#b7791f",
    "ardoise": "#64748b",
    "fond": "#f5f7f9",
    "primary_soft": "#e4eef1",
    "primary_pale": "#f3f8f9",
    "secondary_soft": "#eeecf7",
    "accent_soft": "#f7efe3",
    "positive_soft": "#e6f2eb",
    "negative_soft": "#fbe9e9",
    "warning_soft": "#f8f0e0",
    "ardoise_soft": "#eef1f5",
}

# Pas de CDN : le poste de réception peut être hors ligne, on s'en tient aux polices du système.
CSS = """
body { font-family: "Inter", "Segoe UI", system-ui, sans-serif; font-size: 14px; color: #1e293b; }
.q-table--dense .q-table th, .q-table--dense .q-table td { height: 34px; padding: 4px 10px; }
.q-table th { font-weight: 600; color: #64748b; font-size: 12px; }
.q-table td { font-variant-numeric: tabular-nums; }
.sans-fleches input[type="number"]::-webkit-inner-spin-button,
.sans-fleches input[type="number"]::-webkit-outer-spin-button { -webkit-appearance: none; appearance: none; margin: 0; }
.sans-fleches input[type="number"] { -moz-appearance: textfield; appearance: textfield; }
.menu-groupe .q-expansion-item__container > .q-item {
  min-height: 36px;
  padding: 6px 12px;
  border-radius: 6px;
  color: #475569;
  font-size: 0.875rem;
  font-weight: 500;
}
.menu-groupe .q-item__section--avatar { min-width: 0; padding-right: 12px; color: inherit; }
.menu-groupe .q-item__section--main { color: inherit; }
.menu-groupe .q-item__section--side { padding-right: 0; color: #94a3b8; }
.menu-groupe .q-expansion-item__content { padding: 0; }
.menu-groupe .q-focus-helper { border-radius: 6px; }
.menu-groupe-actif > .q-expansion-item__container > .q-item {
  background: #e4eef1;
  color: #1f4e5f;
  font-weight: 600;
}
.q-drawer.menu-reduit .q-drawer__content { overflow-x: hidden; }
.tableau-reservations-internet.q-table--dense .q-table th,
.tableau-reservations-internet.q-table--dense .q-table td,
.tableau-dashboard.q-table--dense .q-table th,
.tableau-dashboard.q-table--dense .q-table td { padding: 6px 8px; }
[dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table th:first-child,
[dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table td:first-child,
[dir="ltr"] .tableau-dashboard.q-table--dense .q-table th:first-child,
[dir="ltr"] .tableau-dashboard.q-table--dense .q-table td:first-child { padding-left: 12px; }
[dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table th:last-child,
[dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table td:last-child,
[dir="ltr"] .tableau-dashboard.q-table--dense .q-table th:last-child,
[dir="ltr"] .tableau-dashboard.q-table--dense .q-table td:last-child { padding-right: 12px; }
.tableau-reservations-internet .res-internet-mobile,
.tableau-dashboard .dashboard-table-mobile { display: none; }
.tableau-reservations-internet .q-table tbody tr.res-internet-desktop:nth-last-child(2) > td,
.tableau-dashboard .q-table tbody tr.dashboard-table-desktop:nth-last-child(2) > td {
  border-bottom-width: 0;
}
.res-internet-tri,
.dashboard-tri {
  display: inline-flex;
  align-items: center;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.res-internet-tri:hover .q-table__sort-icon,
.dashboard-tri:hover .q-table__sort-icon { opacity: 0.64; }
.res-internet-tri.sorted .q-table__sort-icon,
.dashboard-tri.sorted .q-table__sort-icon { opacity: 0.86; }
.res-internet-tri.sort-desc .q-table__sort-icon,
.dashboard-tri.sort-desc .q-table__sort-icon { transform: rotate(180deg); }
.dashboard-conteneur { container-type: inline-size; container-name: dashboard; }
.dashboard-carte-reservations { container-type: inline-size; container-name: dashboard-table; }
.dashboard-carte-menage { container-type: inline-size; container-name: dashboard-menage; }
.dashboard-kpi-exploitation,
.dashboard-kpi-pilotage,
.dashboard-grille-principale,
.dashboard-colonne-laterale,
.dashboard-grille-duo,
.dashboard-grille-menage { grid-template-columns: minmax(0, 1fr); }
@container dashboard (min-width: 320px) {
  .dashboard-kpi-exploitation { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container dashboard (min-width: 360px) {
  .dashboard-kpi-pilotage { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container dashboard (min-width: 640px) {
  .dashboard-kpi-exploitation { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .dashboard-colonne-laterale { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container dashboard (min-width: 680px) {
  .dashboard-kpi-pilotage { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@container dashboard (min-width: 820px) {
  .dashboard-grille-duo { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container dashboard (min-width: 1040px) {
  .dashboard-grille-principale { grid-template-columns: repeat(12, minmax(0, 1fr)); }
  .dashboard-colonne-principale { grid-column: span 8 / span 8; }
  .dashboard-colonne-laterale { grid-column: span 4 / span 4; grid-template-columns: minmax(0, 1fr); }
}
@container dashboard (min-width: 1080px) {
  .dashboard-kpi-pilotage { grid-template-columns: repeat(5, minmax(0, 1fr)); }
}
@container dashboard (min-width: 1120px) {
  .dashboard-kpi-exploitation { grid-template-columns: repeat(6, minmax(0, 1fr)); }
}
@container dashboard-menage (min-width: 310px) {
  .dashboard-grille-menage { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container dashboard-menage (min-width: 520px) {
  .dashboard-grille-menage { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@container dashboard-menage (min-width: 700px) {
  .dashboard-grille-menage { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
@container dashboard-table (max-width: 780px) {
  .tableau-dashboard .dashboard-table-desktop { display: none; }
  .tableau-dashboard .dashboard-table-mobile { display: table-row; }
  .tableau-dashboard.q-table--dense .q-table tr.dashboard-mobile-entete { height: auto; }
  [dir="ltr"] .tableau-dashboard.q-table--dense .q-table th.dashboard-th-sous,
  [dir="ltr"] .tableau-dashboard.q-table--dense .q-table th.dashboard-th-fin {
    height: auto;
    padding: 4px 10px;
    background: #f8fafc;
  }
  .tableau-dashboard.q-table--dense .q-table th.dashboard-th-sous {
    border-bottom: 1px dashed #e2e8f0;
  }
  .tableau-dashboard.q-table--dense .q-table th.dashboard-th-fin,
  .tableau-dashboard.q-table--dense .q-table th.dashboard-th-action {
    border-bottom: 1px solid rgba(0, 0, 0, 0.12);
  }
  [dir="ltr"] .tableau-dashboard.q-table--dense .q-table th.dashboard-th-action {
    height: auto;
    padding: 4px 10px 4px 8px;
    background: #f8fafc;
    border-left: 1px solid #e2e8f0;
  }
  [dir="ltr"] .tableau-dashboard.q-table--dense .q-table td.dashboard-td-infos {
    padding: 8px 10px;
  }
  [dir="ltr"] .tableau-dashboard.q-table--dense .q-table td.dashboard-td-action {
    padding: 8px 10px 8px 8px;
    border-left: 1px solid #e2e8f0;
  }
  .tableau-dashboard .q-table__bottom {
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 4px;
    padding: 6px 10px;
  }
}
.evenements-conteneur { container-type: inline-size; container-name: evenements; }
.evenements-form-champs { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.75rem; }
.evenements-form-action { display: flex; flex-direction: column; align-items: stretch; gap: 0.75rem; }
.evenements-bouton-creer { width: 100%; }
.evenements-entete { display: none; }
.evenements-ligne {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  grid-template-areas:
    "importance occupation"
    "periode periode"
    "chambres chambres"
    "note note"
    "actions actions";
  column-gap: 0.5rem;
  row-gap: 0.375rem;
  padding: 0.75rem;
  align-items: center;
}
.ev-cell-periode { grid-area: periode; font-weight: 500; color: #1e293b; }
.ev-cell-chambres { grid-area: chambres; display: block; color: #334155; }
.ev-cell-chambres::before { content: "Chambres : "; font-size: 0.75rem; font-weight: 600; color: #64748b; }
.ev-cell-importance { grid-area: importance; display: flex; align-items: center; }
.ev-cell-occupation { grid-area: occupation; display: flex; align-items: center; }
.ev-cell-note { grid-area: note; display: block; color: #334155; }
.ev-cell-note::before { content: "Note : "; font-size: 0.75rem; font-weight: 600; color: #64748b; }
.ev-cell-actions {
  grid-area: actions;
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 0.25rem;
  padding-top: 0.375rem;
  border-top: 1px dashed #e2e8f0;
}
.evenements-ligne-importance {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 0.625rem;
  padding: 0.75rem;
}
.evenements-importance-identite,
.evenements-importance-controles { width: 100%; }
.evenements-importance-controles { flex-wrap: wrap; }
.evenements-importance-nom { flex: 1 1 0%; min-width: 0; }
.evenements-importance-couleur { flex: 1 1 9.5rem; min-width: 0; }
@container evenements (min-width: 480px) {
  .evenements-form-champs { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container evenements (min-width: 520px) {
  .evenements-form-action { flex-direction: row; align-items: flex-end; }
  .evenements-bouton-creer { width: auto; }
  .evenements-ligne {
    grid-template-columns: auto auto minmax(0, 1fr) auto;
    grid-template-areas:
      "importance occupation periode actions"
      "chambres chambres chambres actions"
      "note note note actions";
    column-gap: 0.75rem;
    row-gap: 0.375rem;
    padding: 0.75rem 1rem;
  }
  .ev-cell-actions {
    flex-direction: column;
    align-items: flex-end;
    justify-content: center;
    padding-top: 0;
    border-top: 0;
    padding-left: 0.75rem;
    border-left: 1px solid #e2e8f0;
  }
}
@container evenements (min-width: 720px) {
  .evenements-ligne-importance {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
    padding: 0.75rem 1rem;
  }
  .evenements-importance-identite,
  .evenements-importance-controles { width: auto; }
  .evenements-importance-controles { flex-wrap: nowrap; }
  .evenements-importance-nom { flex: 0 0 12rem; width: 12rem; }
  .evenements-importance-couleur { flex: 0 0 10rem; width: 10rem; }
}
@container evenements (min-width: 900px) {
  .evenements-form-champs { grid-template-columns: 10.5rem 11.5rem 10.5rem minmax(14rem, 1fr); align-items: end; }
  .evenements-entete {
    display: grid;
    grid-template-columns:
      minmax(10.5rem, 1.25fr) minmax(8rem, 1.1fr) minmax(7rem, 0.85fr) 6.5rem minmax(10rem, 1.5fr) auto;
  }
  .evenements-entete > div { padding: 0.5rem 0.75rem; }
  .evenements-entete > div:first-child { padding-left: 1rem; }
  .evenements-entete > div:last-child { padding-right: 1rem; }
  .evenements-ligne {
    grid-template-columns:
      minmax(10.5rem, 1.25fr) minmax(8rem, 1.1fr) minmax(7rem, 0.85fr) 6.5rem minmax(10rem, 1.5fr) auto;
    grid-template-areas: none;
    column-gap: 0;
    row-gap: 0;
    padding: 0;
    align-items: center;
  }
  .ev-cell-periode,
  .ev-cell-chambres,
  .ev-cell-importance,
  .ev-cell-occupation,
  .ev-cell-note,
  .ev-cell-actions {
    grid-area: auto;
    padding: 0.625rem 0.75rem;
    min-height: 2.75rem;
    display: flex;
    align-items: center;
  }
  .ev-cell-periode { padding-left: 1rem; font-weight: inherit; color: inherit; }
  .ev-cell-chambres::before,
  .ev-cell-note::before { content: none; }
  .ev-cell-actions {
    padding-right: 1rem;
    flex-direction: row;
    flex-wrap: nowrap;
    justify-content: flex-end;
    gap: 0.25rem;
    border-left: 0;
    border-top: 0;
  }
}
.fiche2-conteneur { container-type: inline-size; container-name: fiche2; }
.fiche2-grille-principale {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 1rem;
}
.fiche2-colonne-principale,
.fiche2-colonne-laterale {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  min-width: 0;
}
.fiche2-grille-logistique {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
  align-items: end;
}
.fiche2-grille-contacts-duo {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
.fiche2-sejour-ligne-haute,
.fiche2-sejour-ligne-basse {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
}
@container fiche2 (min-width: 480px) {
  .fiche2-grille-logistique { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .fiche2-grille-contacts-duo { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container fiche2 (min-width: 740px) {
  .fiche2-grille-logistique { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@container fiche2 (min-width: 1020px) {
  .fiche2-grille-principale {
    grid-template-columns: repeat(12, minmax(0, 1fr));
    align-items: start;
  }
  .fiche2-colonne-principale { grid-column: span 8 / span 8; }
  .fiche2-colonne-laterale { grid-column: span 4 / span 4; }
  .fiche2-grille-logistique {
    grid-template-columns: 7.5rem 7.5rem minmax(9rem, 1.2fr) minmax(8rem, 1fr) 6.5rem;
  }
}
@media (max-width: 1080px) {
  .page-reservations-internet > .nicegui-column > .nicegui-row:first-child,
  .page-reservations-internet > .nicegui-column > .nicegui-row:first-child > .nicegui-row,
  .page-dashboard > .nicegui-column > .nicegui-row:first-child,
  .page-dashboard > .nicegui-column > .nicegui-row:first-child > .nicegui-row,
  .page-evenements > .nicegui-column > .nicegui-row:first-child,
  .page-evenements > .nicegui-column > .nicegui-row:first-child > .nicegui-row,
  .page-fiche2 > .nicegui-column > .nicegui-row:first-child,
  .page-fiche2 > .nicegui-column > .nicegui-row:first-child > .nicegui-row {
    flex-wrap: wrap;
    row-gap: 0.5rem;
  }
  .page-dashboard > .nicegui-column,
  .page-evenements > .nicegui-column,
  .page-fiche2 > .nicegui-column {
    padding: 0.75rem;
  }
  .tableau-reservations-internet .res-internet-desktop { display: none; }
  .tableau-reservations-internet .res-internet-mobile { display: table-row; }
  .tableau-reservations-internet.q-table--dense .q-table tr.res-internet-mobile-entete { height: auto; }
  [dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table th.res-internet-th-sous,
  [dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table th.res-internet-th-fin {
    height: auto;
    padding: 4px 10px;
    background: #f8fafc;
  }
  .tableau-reservations-internet.q-table--dense .q-table th.res-internet-th-sous {
    border-bottom: 1px dashed #e2e8f0;
  }
  .tableau-reservations-internet.q-table--dense .q-table th.res-internet-th-fin,
  .tableau-reservations-internet.q-table--dense .q-table th.res-internet-th-action {
    border-bottom: 1px solid rgba(0, 0, 0, 0.12);
  }
  [dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table th.res-internet-th-action {
    height: auto;
    padding: 4px 10px 4px 8px;
    background: #f8fafc;
    border-left: 1px solid #e2e8f0;
  }
  [dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table td.res-internet-td-infos {
    padding: 8px 10px;
  }
  [dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table td.res-internet-td-action {
    padding: 8px 10px 8px 8px;
    border-left: 1px solid #e2e8f0;
  }
  .tableau-reservations-internet .q-table__bottom {
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 4px;
    padding: 6px 10px;
  }
}
@media (max-width: 639px) {
  .page-reservations-internet,
  .page-dashboard,
  .page-evenements,
  .page-fiche2 { padding: 0.5rem; }
  .page-reservations-internet > .nicegui-column,
  .page-dashboard > .nicegui-column,
  .page-evenements > .nicegui-column,
  .page-fiche2 > .nicegui-column { padding: 0.5rem 0.25rem; gap: 0.75rem; }
}
"""

JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MOIS = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)


def appliquer_theme() -> None:
    """À appeler une fois avant ui.run : default_props modifie la classe, donc toutes les pages."""
    app.colors(**COULEURS)
    ui.add_css(CSS, shared=True)
    for champ in (ui.input, ui.number, ui.textarea, ui.date_input, ui.time_input):
        champ.default_props("dense outlined")
    ui.select.default_props("dense outlined options-dense")
    ui.button.default_props("unelevated no-caps")


def date_courte(jour: date | None) -> str:
    return jour.strftime("%d/%m/%Y") if jour else ""


def heure_locale(moment: datetime) -> datetime:
    """SQLite rend les horodatages sans fuseau, et l'application les écrit en UTC."""
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone()


def date_heure(moment: datetime) -> str:
    return f"{heure_locale(moment):%d/%m/%Y %H:%M}"


def date_longue(jour: date) -> str:
    return f"{JOURS[jour.weekday()]} {jour.day} {MOIS[jour.month - 1]} {jour.year}"


def couleur_texte_lisible(hex_couleur: str) -> str:
    propre = hex_couleur.lstrip("#")
    if len(propre) != 6:
        return "#0f172a"
    try:
        r, g, b = int(propre[0:2], 16), int(propre[2:4], 16), int(propre[4:6], 16)
    except ValueError:
        return "#0f172a"
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255
    return "#0f172a" if luminance > 0.58 else "#ffffff"
