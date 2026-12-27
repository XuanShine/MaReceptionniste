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
.menu-entree.menu-entree-allumee,
.menu-entree.menu-entree-allumee:hover {
  background: #fdecc8 !important;
  color: #7c4a08;
  font-weight: 600;
  box-shadow: inset 0 0 0 1px #e9b949, 0 0 10px rgba(233, 185, 73, 0.45);
  position: sticky;
  top: 0;
  bottom: 0;
  z-index: 1;
}
.menu-entree-allumee .q-badge { background: #7c4a08; color: #fff; }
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
@media (max-width: 1080px) {
  .page-reservations-internet > .nicegui-column > .nicegui-row:first-child,
  .page-reservations-internet > .nicegui-column > .nicegui-row:first-child > .nicegui-row,
  .page-dashboard > .nicegui-column > .nicegui-row:first-child,
  .page-dashboard > .nicegui-column > .nicegui-row:first-child > .nicegui-row,
  .page-evenements > .nicegui-column > .nicegui-row:first-child,
  .page-evenements > .nicegui-column > .nicegui-row:first-child > .nicegui-row,
  .page-responsive > .nicegui-column > .nicegui-row:first-child,
  .page-responsive > .nicegui-column > .nicegui-row:first-child > .nicegui-row {
    flex-wrap: wrap;
    row-gap: 0.5rem;
  }
  .page-dashboard > .nicegui-column,
  .page-evenements > .nicegui-column,
  .page-responsive > .nicegui-column {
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
  .page-responsive,
  .page-admin-hotels { padding: 0.5rem; }
  .page-reservations-internet > .nicegui-column,
  .page-dashboard > .nicegui-column,
  .page-evenements > .nicegui-column,
  .page-responsive > .nicegui-column { padding: 0.5rem 0.25rem; gap: 0.75rem; }
}
.tableau-responsive.q-table--dense .q-table th,
.tableau-responsive.q-table--dense .q-table td { padding: 6px 8px; }
[dir="ltr"] .tableau-responsive.q-table--dense .q-table th:first-child,
[dir="ltr"] .tableau-responsive.q-table--dense .q-table td:first-child { padding-left: 12px; }
[dir="ltr"] .tableau-responsive.q-table--dense .q-table th:last-child,
[dir="ltr"] .tableau-responsive.q-table--dense .q-table td:last-child { padding-right: 12px; }
.tableau-responsive .table-resp-mobile { display: none; }
.tableau-responsive .q-table tbody tr.table-resp-desktop:nth-last-child(2) > td {
  border-bottom-width: 0;
}
.table-tri {
  display: inline-flex;
  align-items: center;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.table-tri:hover .q-table__sort-icon { opacity: 0.64; }
.table-tri.sorted .q-table__sort-icon { opacity: 0.86; }
.table-tri.sort-desc .q-table__sort-icon { transform: rotate(180deg); }
.tableau-responsive.q-table--dense .q-table tr.table-resp-mobile-entete { height: auto; }
[dir="ltr"] .tableau-responsive.q-table--dense .q-table th.table-resp-th-sous,
[dir="ltr"] .tableau-responsive.q-table--dense .q-table th.table-resp-th-fin {
  height: auto;
  padding: 4px 10px;
  background: #f8fafc;
}
.tableau-responsive.q-table--dense .q-table th.table-resp-th-sous {
  border-bottom: 1px dashed #e2e8f0;
}
.tableau-responsive.q-table--dense .q-table th.table-resp-th-fin,
.tableau-responsive.q-table--dense .q-table th.table-resp-th-action {
  border-bottom: 1px solid rgba(0, 0, 0, 0.12);
}
[dir="ltr"] .tableau-responsive.q-table--dense .q-table th.table-resp-th-action {
  height: auto;
  padding: 4px 10px 4px 8px;
  background: #f8fafc;
  border-left: 1px solid #e2e8f0;
}
[dir="ltr"] .tableau-responsive.q-table--dense .q-table td.table-resp-td-infos {
  padding: 8px 10px;
}
[dir="ltr"] .tableau-responsive.q-table--dense .q-table td.table-resp-td-action {
  padding: 8px 10px 8px 8px;
  border-left: 1px solid #e2e8f0;
}
.devis-factures-carte { container-type: inline-size; container-name: devis-factures-table; }
.reservations-carte { container-type: inline-size; container-name: reservations-table; }
.clients-carte-table { container-type: inline-size; container-name: clients-table; }
.apercu-wubook-carte { container-type: inline-size; container-name: apercu-wubook; }
@container devis-factures-table (max-width: 780px) {
  .tableau-devis-factures .table-resp-desktop { display: none; }
  .tableau-devis-factures .table-resp-mobile { display: table-row; }
  .tableau-devis-factures .q-table__bottom {
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 4px;
    padding: 6px 10px;
  }
}
@container reservations-table (max-width: 780px) {
  .tableau-reservations .table-resp-desktop { display: none; }
  .tableau-reservations .table-resp-mobile { display: table-row; }
  .tableau-reservations .q-table__bottom {
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 4px;
    padding: 6px 10px;
  }
}
@container clients-table (max-width: 780px) {
  .tableau-clients .table-resp-desktop { display: none; }
  .tableau-clients .table-resp-mobile { display: table-row; }
  .tableau-clients .q-table__bottom {
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 4px;
    padding: 6px 10px;
  }
}
@container apercu-wubook (max-width: 560px) {
  .tableau-apercu-wubook .table-resp-desktop { display: none; }
  .tableau-apercu-wubook .table-resp-mobile { display: table-row; }
}
.disponibilites-conteneur { container-type: inline-size; container-name: disponibilites; }
.disponibilites-barre {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 0.75rem;
}
.disponibilites-dates {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
.disponibilites-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.75rem;
}
@container disponibilites (min-width: 420px) {
  .disponibilites-dates { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container disponibilites (min-width: 920px) {
  .disponibilites-barre { flex-direction: row; align-items: flex-end; }
  .disponibilites-dates { grid-template-columns: 11rem 11rem; flex-shrink: 0; }
  .disponibilites-actions { flex: 1 1 0%; min-width: 0; }
  .disponibilites-bouton-wubook { margin-left: auto; }
}
.tableau-disponibilites { max-width: 100%; }
.tableau-disponibilites .q-table__middle { -webkit-overflow-scrolling: touch; }
.tableau-disponibilites thead tr th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: #f8fafc;
  white-space: nowrap;
}
.tableau-disponibilites th:first-child,
.tableau-disponibilites td:first-child {
  position: sticky;
  left: 0;
  white-space: nowrap;
}
.tableau-disponibilites td:first-child {
  z-index: 1;
  background: #ffffff;
  box-shadow: inset -1px 0 0 #e2e8f0;
}
.tableau-disponibilites thead th:first-child {
  z-index: 3;
  background: #f8fafc;
  box-shadow: inset -1px 0 0 #e2e8f0;
}
.grille-tarifs { width: 100%; height: max(24rem, calc(100vh - 25rem)); }
.grille-tarifs .ag-root-wrapper { border-radius: 8px; border-color: #e2e8f0; }
.grille-tarifs .ag-header { background: #f8fafc; }
.onglet-tarif .q-tab__content { gap: 6px; }
.onglet-tarif .q-tab__icon { font-size: 18px; }
.onglet-tarif .q-badge--floating { top: 3px; right: auto; left: calc(100% + 1px); }
.grille-tarifs .ag-header-cell { padding: 0 8px; }
.grille-tarifs .ag-cell { padding: 0 8px; font-variant-numeric: tabular-nums; }
.grille-tarifs .ag-row { font-size: 14px; }
.grille-tarifs .ag-row.tarif-week-end { background: #f8fafc; }
.grille-tarifs .ag-row.tarif-debut-mois { border-top: 2px solid #cbd5e1; }
.tarif-entete { line-height: 1.3; padding: 6px 0; white-space: normal; }
.tarif-entete-nom { font-size: 13px; font-weight: 600; color: #1e293b; }
.tarif-entete-id { font-size: 11px; font-weight: 400; color: #64748b; }
.tarif-entete-suit { font-size: 11px; font-weight: 500; color: #7c6fb0; }
.tarif-ecart { margin-left: 8px; font-size: 11px; color: #64748b; }
.tarif-ici { background: #f8f0e0; }
.tarif-wubook { background: #eeecf7; }
.tarif-deux { background: #fbe9e9; }
.tarif-exception .tarif-ecart { color: #b7791f; font-weight: 600; }
.tarif-calcule { color: #475569; }
.tarif-estime { font-style: italic; }
.tarif-hors-limites .tarif-prix { color: #c53030; font-weight: 600; }
.tarif-pastille { display: inline-block; width: 12px; height: 12px; border-radius: 3px; border: 1px solid #cbd5e1; }
.clients-conteneur { container-type: inline-size; container-name: clients; }
.clients-form-grille {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
@container clients (min-width: 480px) {
  .clients-form-grille { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .clients-champ-adresse,
  .clients-champ-notes { grid-column: span 2 / span 2; }
}
@container clients (min-width: 860px) {
  .clients-form-grille { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .clients-champ-adresse,
  .clients-champ-notes { grid-column: span 2 / span 2; }
}
.produits-conteneur { container-type: inline-size; container-name: produits; }
.produits-form-champs { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.75rem; }
.produits-form-action { display: flex; flex-direction: column; align-items: stretch; gap: 0.75rem; }
.produits-bouton-creer { width: 100%; }
.produits-entete { display: none; }
.produits-ligne {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  grid-template-areas:
    "nom etat"
    "prix tva"
    "recurrent wubook"
    "parjour parjour"
    "actions actions";
  column-gap: 0.5rem;
  row-gap: 0.375rem;
  padding: 0.75rem;
  align-items: center;
}
.prod-cell-nom { grid-area: nom; font-weight: 600; color: #1e293b; overflow-wrap: anywhere; }
.prod-cell-etat { grid-area: etat; display: flex; align-items: center; justify-content: flex-end; }
.prod-cell-prix {
  grid-area: prix;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.25rem;
  font-variant-numeric: tabular-nums;
}
.prod-cell-tva {
  grid-area: tva;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: flex-end;
  gap: 0.25rem;
  font-variant-numeric: tabular-nums;
}
.prod-cell-recurrent { grid-area: recurrent; display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.25rem; }
.prod-cell-wubook {
  grid-area: wubook;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: flex-end;
  gap: 0.25rem;
  font-variant-numeric: tabular-nums;
}
.prod-cell-parjour { grid-area: parjour; display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.25rem; }
.prod-cell-prix::before { content: "Prix :"; font-size: 0.75rem; font-weight: 600; color: #64748b; }
.prod-cell-tva::before { content: "TVA :"; font-size: 0.75rem; font-weight: 600; color: #64748b; }
.prod-cell-recurrent::before { content: "Récurrent :"; font-size: 0.75rem; font-weight: 600; color: #64748b; }
.prod-cell-wubook::before { content: "ID WuBook :"; font-size: 0.75rem; font-weight: 600; color: #64748b; }
.prod-cell-parjour::before { content: "Qté/jour WuBook :"; font-size: 0.75rem; font-weight: 600; color: #64748b; }
.prod-cell-actions {
  grid-area: actions;
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 0.25rem;
  padding-top: 0.375rem;
  border-top: 1px dashed #e2e8f0;
}
@container produits (min-width: 480px) {
  .produits-form-champs { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container produits (min-width: 520px) {
  .produits-form-action {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
  }
  .produits-bouton-creer { width: auto; }
}
@container produits (min-width: 560px) {
  .produits-ligne {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto;
    grid-template-areas:
      "nom etat actions"
      "prix tva actions"
      "recurrent wubook actions"
      "parjour parjour actions";
    column-gap: 0.75rem;
    padding: 0.75rem 1rem;
  }
  .prod-cell-tva,
  .prod-cell-wubook { justify-content: flex-start; }
  .prod-cell-actions {
    flex-direction: column;
    align-items: flex-end;
    justify-content: center;
    padding-top: 0;
    border-top: 0;
    padding-left: 0.75rem;
    border-left: 1px solid #e2e8f0;
  }
}
@container produits (min-width: 860px) {
  .produits-form-champs {
    grid-template-columns: minmax(12rem, 1.5fr) 8.5rem 6.5rem minmax(10rem, 1fr);
    align-items: end;
  }
}
@container produits (min-width: 960px) {
  .produits-entete {
    display: grid;
    grid-template-columns: minmax(10rem, 1.4fr) 6.5rem 5rem 5.5rem 6.5rem 7.5rem 5.5rem 11.5rem;
  }
  .produits-entete > div { padding: 0.5rem 0.75rem; }
  .produits-entete > div:first-child { padding-left: 1rem; }
  .produits-entete > div:last-child { padding-right: 1rem; }
  .produits-ligne {
    grid-template-columns: minmax(10rem, 1.4fr) 6.5rem 5rem 5.5rem 6.5rem 7.5rem 5.5rem 11.5rem;
    grid-template-areas: none;
    column-gap: 0;
    row-gap: 0;
    padding: 0;
    align-items: center;
  }
  .prod-cell-nom,
  .prod-cell-prix,
  .prod-cell-tva,
  .prod-cell-recurrent,
  .prod-cell-wubook,
  .prod-cell-parjour,
  .prod-cell-etat,
  .prod-cell-actions {
    grid-area: auto;
    padding: 0.625rem 0.75rem;
    min-height: 2.75rem;
    display: flex;
    align-items: center;
  }
  .prod-cell-nom { padding-left: 1rem; font-weight: inherit; color: inherit; }
  .prod-cell-prix,
  .prod-cell-tva { justify-content: flex-end; }
  .prod-cell-etat { justify-content: flex-start; }
  .prod-cell-prix::before,
  .prod-cell-tva::before,
  .prod-cell-recurrent::before,
  .prod-cell-wubook::before,
  .prod-cell-parjour::before { content: none; }
  .prod-cell-actions {
    padding-right: 1rem;
    flex-direction: row;
    flex-wrap: nowrap;
    justify-content: flex-end;
    gap: 0.25rem;
    border-left: 0;
    border-top: 0;
  }
}
.facturation-conteneur { container-type: inline-size; container-name: facturation; }
.facturation-grille-cartes { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1rem; }
.facturation-conteneur .q-uploader { width: 100% !important; max-width: 100%; min-width: 0; }
.facturation-conteneur .q-uploader__title { white-space: normal; overflow-wrap: anywhere; }
@container facturation (min-width: 640px) {
  .facturation-grille-cartes { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container facturation (min-width: 960px) {
  .facturation-grille-cartes { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
.taxes-sejour-conteneur { container-type: inline-size; container-name: taxes-sejour; }
.taxes-form-champs { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.75rem; }
.taxes-form-action { display: flex; flex-direction: column; align-items: stretch; gap: 0.75rem; }
.taxes-bouton-creer { width: 100%; }
@container taxes-sejour (min-width: 480px) {
  .taxes-form-champs { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container taxes-sejour (min-width: 520px) {
  .taxes-form-action {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
  }
  .taxes-bouton-creer { width: auto; }
}
@container taxes-sejour (min-width: 920px) {
  .taxes-form-champs {
    grid-template-columns: minmax(11rem, 1.5fr) 7.5rem minmax(11rem, 1.2fr) 9.5rem 9.5rem 7.5rem;
    align-items: end;
  }
}
.etiquettes-conteneur { container-type: inline-size; container-name: etiquettes; }
.etiquettes-form { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.75rem; align-items: end; }
.etiquettes-bouton-creer { width: 100%; }
@container etiquettes (min-width: 640px) {
  .etiquettes-form { grid-template-columns: minmax(12rem, 1fr) 10.5rem auto auto; }
  .etiquettes-bouton-creer { width: auto; }
}
.chambres-conteneur { container-type: inline-size; container-name: chambres; }
.chambres-virtuelles-conteneur {
  container-type: inline-size;
  container-name: virtuelles;
  width: min(56rem, 92vw);
  max-width: 92vw;
}
.chambres-champ-cell { display: flex; flex-direction: column; gap: 0.25rem; min-width: 0; }
.chambres-champ-cell[data-label]::before {
  content: attr(data-label);
  font-size: 0.72rem;
  font-weight: 600;
  color: #64748b;
  line-height: 1.2;
}
.chambres-champ-cell .q-field--borderless {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 0.375rem;
}
.chambres-type-channel { align-items: flex-start; }
.chambres-types-entete,
.chambres-occupations-entete,
.chambres-liste-entete,
.virtuelles-entete { display: none; }
.chambres-type-ligne,
.chambres-occupation-ligne,
.chambres-liste-ligne {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.625rem;
  padding: 0.75rem;
  align-items: center;
}
.chambres-type-actions,
.chambres-occ-actions,
.chambres-liste-actions,
.virtuelles-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 0.25rem;
  padding-top: 0.375rem;
  border-top: 1px dashed #e2e8f0;
}
.chambres-form-occupation { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.75rem; align-items: end; }
.chambres-form-ajout { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.75rem; align-items: end; }
.virtuelles-ligne {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.5rem;
  padding: 0.625rem;
  border: 1px solid #e2e8f0;
  border-radius: 0.5rem;
  align-items: center;
}
.virtuelles-description,
.virtuelles-actions { grid-column: 1 / -1; }
.virtuelles-spacer { display: none; }
@container virtuelles (min-width: 740px) {
  .virtuelles-spacer { display: block; }
  .virtuelles-entete {
    display: grid;
    grid-template-columns: 4.5rem 5rem minmax(8.5rem, 1fr) 6rem 6rem 13.5rem;
    gap: 0.5rem;
    padding: 0 0.25rem;
  }
  .virtuelles-ligne {
    grid-template-columns: 4.5rem 5rem minmax(8.5rem, 1fr) 6rem 6rem 13.5rem;
    gap: 0.5rem;
    padding: 0;
    border: 0;
    border-radius: 0;
  }
  .virtuelles-description,
  .virtuelles-actions { grid-column: auto; }
  .virtuelles-ligne .chambres-champ-cell::before { content: none; }
  .virtuelles-ligne .chambres-champ-cell { flex-direction: row; align-items: center; }
  .virtuelles-actions { padding-top: 0; border-top: 0; flex-wrap: nowrap; justify-content: flex-end; }
}
@container chambres (min-width: 480px) {
  .chambres-form-occupation { grid-template-columns: 8rem minmax(12rem, 1fr) auto; }
  .chambres-form-ajout { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container chambres (min-width: 520px) {
  .chambres-type-ligne { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.75rem; padding: 0.75rem 1rem; }
  .chambres-type-actions { grid-column: 1 / -1; }
  .chambres-occupations-entete {
    display: grid;
    grid-template-columns: 6.5rem minmax(0, 1fr) 7rem;
  }
  .chambres-occupations-entete > div { padding: 0.5rem 0.75rem; }
  .chambres-occupations-entete > div:first-child { padding-left: 1rem; }
  .chambres-occupations-entete > div:last-child { padding-right: 1rem; }
  .chambres-occupation-ligne {
    grid-template-columns: 6.5rem minmax(0, 1fr) 7rem;
    gap: 0;
    padding: 0;
  }
  .chambres-occupation-ligne .chambres-champ-cell::before { content: none; }
  .chambres-occupation-ligne .chambres-champ-cell {
    flex-direction: row;
    align-items: center;
    padding: 0.25rem 0.625rem;
    min-height: 2.75rem;
  }
  .chambres-occupation-ligne .chambres-champ-cell:first-child { padding-left: 1rem; }
  .chambres-occupation-ligne .chambres-occ-actions {
    padding: 0.25rem 1rem 0.25rem 0.625rem;
    border-top: 0;
    flex-wrap: nowrap;
  }
  .chambres-occupation-ligne .chambres-champ-cell .q-field--borderless {
    background: transparent;
    border-color: transparent;
  }
  .chambres-liste-ligne { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.75rem; padding: 0.75rem 1rem; }
  .chambres-liste-virtuelles,
  .chambres-liste-actions { grid-column: 1 / -1; }
}
@container chambres (min-width: 820px) {
  .chambres-type-ligne { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@container chambres (min-width: 1020px) {
  .chambres-form-ajout {
    grid-template-columns:
      minmax(8rem, 1fr) minmax(8.5rem, 1fr) minmax(10rem, 1.2fr) minmax(8.5rem, 1fr) 5.5rem auto auto;
  }
}
@container chambres (min-width: 1120px) {
  .chambres-liste-entete {
    display: grid;
    grid-template-columns:
      4.5rem 5.5rem 4.5rem minmax(0, 1fr) minmax(0, 1.35fr) minmax(0, 1fr) 6.5rem 6.5rem 9.5rem;
  }
  .chambres-liste-entete > div { padding: 0.5rem 0.625rem; }
  .chambres-liste-entete > div:first-child { padding-left: 1rem; }
  .chambres-liste-entete > div:last-child { padding-right: 1rem; }
  .chambres-liste-ligne {
    grid-template-columns:
      4.5rem 5.5rem 4.5rem minmax(0, 1fr) minmax(0, 1.35fr) minmax(0, 1fr) 6.5rem 6.5rem 9.5rem;
    gap: 0;
    padding: 0;
  }
  .chambres-liste-virtuelles,
  .chambres-liste-actions { grid-column: auto; }
  .chambres-liste-ligne .chambres-champ-cell::before { content: none; }
  .chambres-liste-ligne .chambres-champ-cell {
    flex-direction: row;
    align-items: center;
    padding: 0.25rem 0.625rem;
    min-height: 2.75rem;
  }
  .chambres-liste-ligne .chambres-champ-cell:first-child { padding-left: 1rem; }
  .chambres-liste-ligne .chambres-liste-actions {
    padding: 0.25rem 1rem 0.25rem 0.625rem;
    border-top: 0;
    flex-wrap: nowrap;
  }
  .chambres-liste-ligne .chambres-champ-cell .q-field--borderless {
    background: transparent;
    border-color: transparent;
  }
}
@container chambres (min-width: 1120px) {
  .chambres-types-entete {
    display: grid;
    grid-template-columns:
      minmax(8.5rem, 1.15fr) minmax(9.5rem, 1.3fr) 5.5rem 5rem 5.5rem 6rem 6rem 5.5rem 9rem;
  }
  .chambres-types-entete > div { padding: 0.5rem 0.625rem; }
  .chambres-types-entete > div:first-child { padding-left: 1rem; }
  .chambres-types-entete > div:last-child { padding-right: 1rem; }
  .chambres-type-ligne {
    grid-template-columns:
      minmax(8.5rem, 1.15fr) minmax(9.5rem, 1.3fr) 5.5rem 5rem 5.5rem 6rem 6rem 5.5rem 9rem;
    gap: 0;
    padding: 0;
  }
  .chambres-type-actions { grid-column: auto; }
  .chambres-type-ligne .chambres-champ-cell::before { content: none; }
  .chambres-type-ligne .chambres-champ-cell {
    flex-direction: row;
    align-items: center;
    padding: 0.25rem 0.625rem;
    min-height: 2.75rem;
  }
  .chambres-type-ligne .chambres-champ-cell:first-child { padding-left: 1rem; }
  .chambres-type-ligne .chambres-type-channel { align-items: center; justify-content: center; }
  .chambres-type-ligne .chambres-type-actions {
    padding: 0.25rem 1rem 0.25rem 0.625rem;
    border-top: 0;
    flex-wrap: nowrap;
  }
  .chambres-type-ligne .chambres-champ-cell .q-field--borderless {
    background: transparent;
    border-color: transparent;
  }
}
.fiche-conteneur { container-type: inline-size; container-name: fiche; }
.fiche-entete {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 0.75rem;
  padding: 1rem;
}
.fiche-entete-espace { display: none; }
.fiche-entete-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.fiche-grille-haute {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 1rem;
  padding: 1rem;
}
.fiche-col-client,
.fiche-col-onglets { min-width: 0; width: 100%; }
.fiche-grille-duo {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
.fiche-grille-info {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.375rem;
  align-items: center;
}
.fiche-libelle-info { line-height: 1.4; }
.fiche-grille-notes {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 1rem;
  align-items: start;
}
.fiche-totaux {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.75rem 1rem;
  padding: 0.75rem 1rem;
  align-items: center;
}
.fiche-totaux-item { align-items: flex-start; min-width: 0; }
.fiche-totaux-sep { display: none; }
.fiche-totaux-solde {
  grid-column: 1 / -1;
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  padding: 0.5rem 0.75rem;
}
.fiche-barre-saisie {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 0.625rem;
  padding: 0.75rem 1rem;
}
@media (min-width: 640px) {
  .fiche-barre-saisie {
    flex-direction: row;
    flex-wrap: wrap;
    align-items: flex-start;
    gap: 0.5rem;
  }
}
.fiche-pied-actions {
  padding: 0.75rem 1rem;
  flex-wrap: wrap;
}
.fiche-pied-espace { display: none; }
.fiche-dialogue-grille {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
@media (min-width: 480px) {
  .fiche-dialogue-grille { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container fiche (min-width: 420px) {
  .fiche-grille-duo { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container fiche (min-width: 480px) {
  .fiche-grille-info {
    grid-template-columns: 9.5rem minmax(0, 1fr);
    gap: 0.75rem 1rem;
  }
  .fiche-libelle-info { line-height: 2.5rem; }
}
@container fiche (min-width: 520px) {
  .fiche-totaux { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@container fiche (min-width: 600px) {
  .fiche-grille-notes { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container fiche (min-width: 640px) {
  .fiche-pied-actions {
    padding: 0.75rem 1.5rem;
    position: sticky;
    bottom: 0;
    z-index: 10;
  }
  .fiche-pied-espace { display: block; }
}
@container fiche (min-width: 820px) {
  .fiche-entete {
    flex-direction: row;
    align-items: center;
    gap: 1rem;
    padding: 1rem 1.5rem;
  }
  .fiche-entete-espace { display: block; }
  .fiche-entete-actions { flex-shrink: 0; }
}
@container fiche (min-width: 860px) {
  .fiche-totaux {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    align-items: center;
    gap: 2rem;
    padding: 0.75rem 1.5rem;
  }
  .fiche-totaux-item { align-items: flex-end; }
  .fiche-totaux-sep { display: block; }
  .fiche-totaux-solde {
    grid-column: auto;
    flex-direction: column;
    align-items: flex-end;
    padding: 0.25rem 0.75rem;
  }
}
@container fiche (min-width: 960px) {
  .fiche-grille-haute {
    grid-template-columns: repeat(12, minmax(0, 1fr));
    gap: 1.5rem;
    padding: 1.25rem 1.5rem;
  }
  .fiche-col-client { grid-column: span 5 / span 5; }
  .fiche-col-onglets { grid-column: span 7 / span 7; }
}
.fiche-table-responsive > tbody > tr > td[data-label]::before {
  content: none;
}
@container fiche (max-width: 1059px) {
  .fiche-table-sejours,
  .fiche-table-sejours > tbody { display: block; width: 100%; }
  .fiche-table-sejours > thead { display: none; }
  .fiche-table-sejours > tbody {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
    padding: 0.75rem;
  }
  .fiche-table-sejours > tbody:empty { display: none; }
  .fiche-table-sejours > tbody > tr.fiche-rangee-vide,
  .fiche-table-sejours > tbody > tr.fiche-ligne-ajout { display: block; }
  .fiche-table-sejours > tbody > tr.fiche-rangee-vide > td,
  .fiche-table-sejours > tbody > tr.fiche-ligne-ajout > td {
    display: block;
    width: 100%;
    height: auto;
    padding: 0.5rem 0.25rem;
    border-bottom: 0;
    white-space: normal;
  }
  .fiche-table-sejours > tbody > tr.fiche-sejour-ligne {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    grid-template-areas:
      "chambre arrive"
      "type type"
      "debut fin"
      "nuits prix"
      "adultes enfants"
      "montant taxe"
      "actions actions";
    gap: 0.625rem 0.75rem;
    padding: 0.75rem;
    border: 1px solid #e2e8f0;
    border-radius: 0.5rem;
    background: #ffffff;
    align-items: start;
  }
  .fiche-table-sejours > tbody > tr.fiche-sejour-ligne.bg-warning-soft {
    background: #f8f0e0;
    border-color: #f59e0b;
  }
  .fiche-table-sejours > tbody > tr.fiche-sejour-brouillon {
    grid-template-areas:
      "arrive type"
      "chambre chambre"
      "debut fin"
      "nuits prix"
      "adultes enfants"
      "montant taxe"
      "actions actions";
    border-color: #93c5fd;
    background: #f8fafc;
  }
  .fiche-table-sejours > tbody > tr.fiche-sejour-ligne > td {
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
    height: auto;
    padding: 0;
    border-bottom: 0;
    white-space: normal;
    text-align: left;
    min-width: 0;
  }
  .fiche-table-sejours > tbody > tr.fiche-sejour-ligne > td[data-label]::before {
    content: attr(data-label);
    font-size: 0.7rem;
    font-weight: 600;
    color: #64748b;
    line-height: 1.2;
    text-transform: uppercase;
    letter-spacing: 0.02em;
  }
  .fiche-sej-arrive {
    grid-area: arrive;
    flex-direction: row-reverse !important;
    align-items: center;
    gap: 0.375rem !important;
    justify-self: end;
  }
  .fiche-sej-type { grid-area: type; }
  .fiche-sej-chambre { grid-area: chambre; }
  .fiche-sej-nuits { grid-area: nuits; }
  .fiche-sej-debut { grid-area: debut; }
  .fiche-sej-fin { grid-area: fin; }
  .fiche-sej-prix { grid-area: prix; }
  .fiche-sej-montant { grid-area: montant; }
  .fiche-sej-adultes { grid-area: adultes; }
  .fiche-sej-enfants { grid-area: enfants; }
  .fiche-sej-taxe { grid-area: taxe; }
  .fiche-sej-taxe > .nicegui-row { justify-content: flex-start; flex-wrap: wrap; }
  .fiche-sej-actions {
    grid-area: actions;
    flex-direction: row !important;
    flex-wrap: wrap;
    align-items: center;
    justify-content: flex-end;
    gap: 0.25rem !important;
    padding-top: 0.5rem !important;
    border-top: 1px dashed #e2e8f0 !important;
  }
  .fiche-sej-chambre-ligne {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 0.5rem;
    width: 100%;
  }
  .fiche-sej-actions-ligne {
    flex-wrap: wrap !important;
    justify-content: flex-end;
    width: 100%;
  }
  .fiche-table-sejours .fiche-champ-card .q-field {
    width: 100% !important;
    min-width: 0;
    max-width: 100%;
  }
  .fiche-table-sejours .fiche-champ-card .q-field--borderless {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 0.375rem;
    padding: 0 0.5rem;
  }
  .fiche-table-sejours .fiche-champ-card .q-field__native { text-align: left !important; }
}
@container fiche (min-width: 420px) and (max-width: 1059px) {
  .fiche-sej-chambre-ligne { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container fiche (min-width: 600px) and (max-width: 1059px) {
  .fiche-table-sejours > tbody > tr.fiche-sejour-ligne {
    grid-template-columns: repeat(4, minmax(0, 1fr));
    grid-template-areas:
      "chambre chambre type arrive"
      "debut fin nuits prix"
      "adultes enfants taxe montant"
      "actions actions actions actions";
  }
  .fiche-table-sejours > tbody > tr.fiche-sejour-brouillon {
    grid-template-areas:
      "type chambre chambre arrive"
      "debut fin nuits prix"
      "adultes enfants taxe montant"
      "actions actions actions actions";
  }
}
@container fiche (max-width: 899px) {
  .fiche-table-consommations,
  .fiche-table-consommations > tbody { display: block; width: 100%; }
  .fiche-table-consommations > thead { display: none; }
  .fiche-table-consommations > tbody {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
    padding: 0.75rem;
  }
  .fiche-table-consommations > tbody > tr.fiche-rangee-vide { display: block; }
  .fiche-table-consommations > tbody > tr.fiche-rangee-vide > td {
    display: block;
    width: 100%;
    height: auto;
    padding: 0.5rem 0.25rem;
    border-bottom: 0;
    white-space: normal;
  }
  .fiche-table-consommations > tbody > tr.fiche-conso-ligne {
    display: grid;
    grid-template-columns: repeat(6, minmax(0, 1fr));
    grid-template-areas:
      "libelle libelle libelle libelle libelle actions"
      "date date date chambre chambre chambre"
      "qtejour qtejour qtejour qtetotale qtetotale qtetotale"
      "pu pu pu montant montant montant";
    gap: 0.625rem 0.75rem;
    padding: 0.75rem;
    border: 1px solid #e2e8f0;
    border-radius: 0.5rem;
    background: #ffffff;
    align-items: center;
  }
  .fiche-table-consommations > tbody > tr.fiche-conso-ligne > td {
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
    height: auto;
    padding: 0;
    border-bottom: 0;
    white-space: normal;
    text-align: left;
    min-width: 0;
  }
  .fiche-table-consommations > tbody > tr.fiche-conso-ligne > td[data-label]::before {
    content: attr(data-label);
    font-size: 0.7rem;
    font-weight: 600;
    color: #64748b;
    line-height: 1.2;
    text-transform: uppercase;
    letter-spacing: 0.02em;
  }
  .fiche-conso-date { grid-area: date; }
  .fiche-conso-libelle {
    grid-area: libelle;
    font-weight: 600;
    color: #1e293b;
  }
  .fiche-conso-libelle > .nicegui-row { flex-wrap: wrap; }
  .fiche-conso-chambre { grid-area: chambre; }
  .fiche-conso-qte-jour { grid-area: qtejour; }
  .fiche-conso-qte-totale { grid-area: qtetotale; }
  .fiche-conso-pu { grid-area: pu; }
  .fiche-conso-montant { grid-area: montant; }
  .fiche-conso-actions {
    grid-area: actions;
    align-items: flex-end !important;
    justify-self: end;
  }
  .fiche-table-consommations > tbody > tr.fiche-conso-suivi.hidden { display: none; }
  .fiche-table-consommations > tbody > tr.fiche-conso-suivi:not(.hidden) {
    display: block;
    margin-top: -0.375rem;
  }
  .fiche-table-consommations > tbody > tr.fiche-conso-suivi > td {
    display: block;
    width: 100%;
    height: auto;
    padding: 0.625rem 0.75rem;
    border: 1px solid #e2e8f0;
    border-radius: 0.5rem;
    background: #f8fafc;
  }
  .fiche-table-consommations .fiche-champ-card .q-field {
    width: 100% !important;
    min-width: 0;
    max-width: 100%;
  }
  .fiche-table-consommations .fiche-champ-card .q-field--borderless {
    background: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 0.375rem;
    padding: 0 0.5rem;
  }
  .fiche-table-consommations .fiche-champ-card .q-field__native { text-align: left !important; }
}
@container fiche (min-width: 600px) and (max-width: 899px) {
  .fiche-table-consommations > tbody > tr.fiche-conso-ligne {
    grid-template-areas:
      "libelle libelle libelle libelle libelle actions"
      "date chambre qtejour qtetotale pu montant";
  }
}
@container fiche (max-width: 679px) {
  .fiche-table-reglements,
  .fiche-table-reglements > tbody,
  .fiche-table-reglements-ro,
  .fiche-table-reglements-ro > tbody,
  .fiche-table-factures,
  .fiche-table-factures > tbody,
  .fiche-table-reservations-client,
  .fiche-table-reservations-client > tbody { display: block; width: 100%; }
  .fiche-table-reglements > thead,
  .fiche-table-reglements-ro > thead,
  .fiche-table-factures > thead,
  .fiche-table-reservations-client > thead { display: none; }
  .fiche-table-reglements > tbody,
  .fiche-table-reglements-ro > tbody,
  .fiche-table-reservations-client > tbody {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
    padding: 0.75rem;
  }
  .fiche-table-factures > tbody {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
  }
  .fiche-table-reglements > tbody > tr.fiche-rangee-vide,
  .fiche-table-reglements-ro > tbody > tr.fiche-rangee-vide { display: block; }
  .fiche-table-reglements > tbody > tr.fiche-rangee-vide > td,
  .fiche-table-reglements-ro > tbody > tr.fiche-rangee-vide > td {
    display: block;
    width: 100%;
    height: auto;
    padding: 0.5rem 0.25rem;
    border-bottom: 0;
    white-space: normal;
  }
  .fiche-table-reglements > tbody > tr.fiche-regl-ligne {
    display: grid;
    grid-template-columns: repeat(6, minmax(0, 1fr));
    grid-template-areas:
      "mode mode mode mode mode actions"
      "date date date montant montant montant";
    gap: 0.625rem 0.75rem;
    padding: 0.75rem;
    border: 1px solid #e2e8f0;
    border-radius: 0.5rem;
    background: #ffffff;
    align-items: center;
  }
  .fiche-table-reglements-ro > tbody > tr.fiche-regl-ligne-ro {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    grid-template-areas:
      "mode mode"
      "date montant";
    gap: 0.5rem 0.75rem;
    padding: 0.75rem;
    border: 1px solid #e2e8f0;
    border-radius: 0.5rem;
    background: #ffffff;
  }
  .fiche-table-factures > tbody > tr.fiche-fact-ligne {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-areas:
      "numero total"
      "date actions";
    gap: 0.5rem 0.75rem;
    padding: 0.75rem;
    border: 1px solid #e2e8f0;
    border-radius: 0.5rem;
    background: #ffffff;
    align-items: center;
  }
  .fiche-table-reservations-client > tbody > tr.fiche-hist-ligne {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    grid-template-areas:
      "statut actions"
      "arrivee depart"
      "chambres canal"
      "total total";
    gap: 0.5rem 0.75rem;
    padding: 0.75rem;
    border: 1px solid #e2e8f0;
    border-radius: 0.5rem;
    align-items: center;
  }
  .fiche-table-reglements > tbody > tr.fiche-regl-ligne > td,
  .fiche-table-reglements-ro > tbody > tr.fiche-regl-ligne-ro > td,
  .fiche-table-factures > tbody > tr.fiche-fact-ligne > td,
  .fiche-table-reservations-client > tbody > tr.fiche-hist-ligne > td {
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
    height: auto;
    padding: 0;
    border-bottom: 0;
    white-space: normal;
    text-align: left;
    min-width: 0;
  }
  .fiche-table-reglements > tbody > tr.fiche-regl-ligne > td[data-label]::before,
  .fiche-table-reglements-ro > tbody > tr.fiche-regl-ligne-ro > td[data-label]::before,
  .fiche-table-factures > tbody > tr.fiche-fact-ligne > td[data-label]::before,
  .fiche-table-reservations-client > tbody > tr.fiche-hist-ligne > td[data-label]::before {
    content: attr(data-label);
    font-size: 0.7rem;
    font-weight: 600;
    color: #64748b;
    line-height: 1.2;
    text-transform: uppercase;
    letter-spacing: 0.02em;
  }
  .fiche-regl-date { grid-area: date; }
  .fiche-regl-mode { grid-area: mode; }
  .fiche-regl-montant { grid-area: montant; }
  .fiche-regl-actions {
    grid-area: actions;
    align-items: flex-end !important;
    justify-self: end;
  }
  .fiche-fact-date { grid-area: date; }
  .fiche-fact-numero { grid-area: numero; font-weight: 600; }
  .fiche-fact-numero > .nicegui-row { flex-wrap: wrap; }
  .fiche-fact-total {
    grid-area: total;
    align-items: flex-end !important;
    text-align: right !important;
  }
  .fiche-fact-actions {
    grid-area: actions;
    flex-direction: row !important;
    justify-content: flex-end;
    justify-self: end;
  }
  .fiche-hist-arrivee { grid-area: arrivee; }
  .fiche-hist-depart { grid-area: depart; }
  .fiche-hist-chambres { grid-area: chambres; }
  .fiche-hist-canal { grid-area: canal; }
  .fiche-hist-statut { grid-area: statut; }
  .fiche-hist-statut > .nicegui-row { flex-wrap: wrap; }
  .fiche-hist-total { grid-area: total; }
  .fiche-hist-actions {
    grid-area: actions;
    align-items: flex-end !important;
    justify-self: end;
  }
  .fiche-table-reglements .fiche-champ-card .q-field {
    width: 100% !important;
    min-width: 0;
    max-width: 100%;
  }
  .fiche-table-reglements .fiche-champ-card .q-field--borderless {
    background: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 0.375rem;
    padding: 0 0.5rem;
  }
  .fiche-table-reglements .fiche-champ-card .q-field__native { text-align: left !important; }
}
.carte-sejour-fantome {
  opacity: 0.78;
  transition: opacity 0.15s ease, box-shadow 0.15s ease;
}
.carte-sejour-fantome:hover {
  opacity: 0.96;
}
.carte-sejour-fantome-annulee {
  background-color: #fdf2f2;
  background-image: repeating-linear-gradient(
    -45deg,
    rgba(197, 48, 48, 0.06) 0 5px,
    transparent 5px 11px
  );
  border: 1px dashed rgba(197, 48, 48, 0.55);
  color: #9b2c2c;
}
.carte-sejour-fantome-no-show {
  background-color: #f5f3fa;
  background-image: repeating-linear-gradient(
    -45deg,
    rgba(124, 111, 176, 0.08) 0 5px,
    transparent 5px 11px
  );
  border: 1px dashed rgba(124, 111, 176, 0.6);
  color: #5b4e8d;
}
.carte-sejour-fantome-nom {
  text-decoration: line-through;
}
.recettes-conteneur { container-type: inline-size; container-name: recettes; }
.recettes-kpi-grille,
.recettes-grille-duo {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
@container recettes (min-width: 360px) {
  .recettes-kpi-grille { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container recettes (min-width: 820px) {
  .recettes-kpi-grille { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
@container recettes (min-width: 860px) {
  .recettes-grille-duo { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
.recettes-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.875rem;
  font-variant-numeric: tabular-nums;
}
.recettes-table th {
  text-align: left;
  font-size: 0.75rem;
  font-weight: 600;
  color: #64748b;
  padding: 0.5rem 0.75rem;
  border-bottom: 1px solid #e2e8f0;
  white-space: nowrap;
}
.recettes-table th.recettes-droite,
.recettes-table td.recettes-droite {
  text-align: right;
  white-space: nowrap;
}
.recettes-table td {
  padding: 0.5rem 0.75rem;
  border-bottom: 1px solid #f1f5f9;
  vertical-align: middle;
}
.recettes-table tr.recettes-total td {
  font-weight: 600;
  background-color: #f3f8f9;
  border-top: 1px solid #cbd5e1;
  border-bottom: 0;
  color: #1f4e5f;
}
.recettes-ligne-cliquable {
  cursor: pointer;
  transition: background-color 0.12s ease;
}
.recettes-ligne-cliquable:hover {
  background-color: #f3f8f9;
}
.recettes-cell-cliquable {
  cursor: pointer;
  transition: background-color 0.12s ease;
}
.recettes-cell-cliquable:hover {
  background-color: #e4eef1;
}
.analyse-conteneur { container-type: inline-size; container-name: analyse; }
.analyse-kpi-grille,
.analyse-grille-duo {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
@container analyse (min-width: 360px) {
  .analyse-kpi-grille { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container analyse (min-width: 820px) {
  .analyse-kpi-grille { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
@container analyse (min-width: 860px) {
  .analyse-grille-duo { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
.nouvelle-resa-conteneur {
  container-type: inline-size;
  container-name: nouvelle-resa;
}
.nouvelle-resa-dates-barre,
.nouvelle-resa-chambre-controles,
.nouvelle-resa-form-grille {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
@container nouvelle-resa (min-width: 640px) {
  .nouvelle-resa-dates-barre {
    grid-template-columns: minmax(0, 11rem) minmax(0, 11rem) auto;
    align-items: center;
  }
  .nouvelle-resa-chambre-controles {
    grid-template-columns: minmax(0, 1fr) 8rem;
  }
  .nouvelle-resa-form-grille {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.nouvelle-resa-table {
  display: flex;
  flex-direction: column;
  width: 100%;
  min-width: 34rem;
  border: 1px solid #e2e8f0;
  border-radius: 0.5rem;
  overflow: hidden;
  background: #ffffff;
}
.nouvelle-resa-table-entete,
.nouvelle-resa-table-ligne {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 8.5rem 6.5rem 9rem;
  align-items: center;
  gap: 0.75rem;
  padding: 0.55rem 0.75rem;
}
.nouvelle-resa-table-entete {
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
  color: #64748b;
  font-size: 0.75rem;
  font-weight: 600;
}
.nouvelle-resa-table-groupe {
  padding: 0.45rem 0.75rem;
  background: #eef1f5;
  border-top: 1px solid #e2e8f0;
  border-bottom: 1px solid #e2e8f0;
  color: #334155;
  font-size: 0.75rem;
  font-weight: 700;
}
.nouvelle-resa-table-ligne {
  border-bottom: 1px solid #f1f5f9;
}
.nouvelle-resa-table-ligne:last-child {
  border-bottom: 0;
}
.nouvelle-resa-table-ligne-selectionnee {
  background: #f3f8f9;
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
