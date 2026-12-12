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
.tableau-reservations-internet.q-table--dense .q-table td { padding: 6px 8px; }
[dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table th:first-child,
[dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table td:first-child { padding-left: 12px; }
[dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table th:last-child,
[dir="ltr"] .tableau-reservations-internet.q-table--dense .q-table td:last-child { padding-right: 12px; }
.tableau-reservations-internet .res-internet-mobile { display: none; }
.tableau-reservations-internet .q-table tbody tr.res-internet-desktop:nth-last-child(2) > td {
  border-bottom-width: 0;
}
.res-internet-tri {
  display: inline-flex;
  align-items: center;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.res-internet-tri:hover .q-table__sort-icon { opacity: 0.64; }
.res-internet-tri.sorted .q-table__sort-icon { opacity: 0.86; }
.res-internet-tri.sort-desc .q-table__sort-icon { transform: rotate(180deg); }
@media (max-width: 1080px) {
  .page-reservations-internet > .nicegui-column > .nicegui-row:first-child,
  .page-reservations-internet > .nicegui-column > .nicegui-row:first-child > .nicegui-row {
    flex-wrap: wrap;
    row-gap: 0.5rem;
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
  .page-reservations-internet { padding: 0.5rem; }
  .page-reservations-internet > .nicegui-column { padding: 0.5rem 0.25rem; gap: 0.75rem; }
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
