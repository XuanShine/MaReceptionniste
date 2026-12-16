import PlanningEnteteChambre from "planning_entete_chambre";
import PlanningInfobulle from "planning_infobulle";
import PlanningSejour from "planning_sejour";

const LARGEUR_CHAMBRE_DEFAUT = 208;
const SEUIL_BORD_JOURS = 4;
const CLE_POSITION = "ma-receptionniste.planning.position";

function ajouterJours(isoDebut, delta) {
  const [a, m, j] = isoDebut.split("-").map(Number);
  return new Date(Date.UTC(a, m - 1, j + delta));
}

function diffJours(isoCible, isoBase) {
  return Math.round((ajouterJours(isoCible, 0) - ajouterJours(isoBase, 0)) / 86400000);
}

export default {
  components: {
    PlanningEnteteChambre,
    PlanningSejour,
    PlanningInfobulle,
  },
  props: {
    debut: { type: String, required: true },
    debut_weekday: { type: Number, required: true },
    nb_jours: { type: Number, required: true },
    aujourdhui: { type: String, required: true },
    jours: { type: Array, required: true },
    groupes_mois: { type: Array, required: true },
    chambres: { type: Array, required: true },
    sejours: { type: Array, required: true },
    col_px: { type: Number, default: 88 },
    largeur_chambre: { type: Number, default: 208 },
    colonne_reduite: { type: Boolean, default: false },
    ancre_index: { type: Number, default: 0 },
    ancre_offset: { type: Number, default: 0 },
    scroll_top: { type: Number, default: 0 },
    ancre_seq: { type: Number, default: 0 },
    mode_delogement: { type: Boolean, default: false },
    produit_recurrent: { type: String, default: null },
    couleur_produit: { type: Array, default: null },
    reglages: { type: Object, required: true },
  },
  emits: ["planningposition", "drop", "basculer_etat", "basculer_colonne", "ouvrir_reservation"],
  template: `
    <div
      ref="scrollEl"
      :class="classesScroll"
      data-planning-scroll="1"
      :data-debut="debut"
      :data-nb-jours="String(nb_jours)"
      :data-col-px="String(col_px)"
      :data-largeur-chambre="String(largeur_chambre)"
      :data-chambre-reduite="colonne_reduite ? '1' : '0'"
      :data-ancre-index="String(ancre_index)"
      :data-ancre-offset="String(ancre_offset)"
      :data-scroll-top="String(scroll_top)"
      :data-delogement="mode_delogement ? '1' : '0'"
      :data-infobulles-actives="reglages.infobulles_actives ? '1' : '0'"
      :data-infobulle-delai-ms="String(reglages.infobulle_delai_ms)"
      :data-infobulle-chambre="infobulleChambreActive ? '1' : '0'"
      @scroll.passive="onScroll"
      @wheel="onWheel"
      @touchstart.passive="onTouchStart"
      @mousedown="onMouseDown"
      @click.capture="onCaptureClick"
      @dragstart="onRootDragStart"
    >
      <div
        ref="gridEl"
        class="planning-grille-interne grid text-sm"
        :style="styleGrille"
        @dragstart="onDragStart"
        @dragover="onDragOver"
        @dragleave="onDragLeave"
        @dragend="onDragEnd"
        @drop.stop="onDrop"
      >
        <div
          :class="classesEnteteColonne"
          style="grid-column: 1; grid-row: 1 / span 2;"
        >
          <span v-show="!colonne_reduite" class="text-xs font-semibold text-ardoise truncate">Chambre</span>
          <button
            type="button"
            class="w-7 h-7 flex items-center justify-center rounded-full hover:bg-slate-100 text-ardoise cursor-pointer shrink-0"
            :aria-label="texteBoutonReduction"
            @click="$emit('basculer_colonne', { reduite: !colonne_reduite })"
            @mouseenter="$refs.infobulle?.ouvrirTexte($event.currentTarget, texteBoutonReduction, 'carte')"
            @mouseleave="$refs.infobulle?.fermer()"
          >
            <i class="q-icon notranslate material-icons" style="font-size: 20px;" aria-hidden="true">
              {{ colonne_reduite ? 'keyboard_double_arrow_right' : 'keyboard_double_arrow_left' }}
            </i>
          </button>
        </div>

        <div
          v-for="(m, idx) in groupes_mois"
          :key="'m-' + idx + '-' + m.libelle"
          class="sticky top-0 z-20 bg-white border-b border-r border-slate-200 h-6 flex items-center"
          :style="{ gridColumn: 'span ' + m.nb_jours + ' / span ' + m.nb_jours, gridRow: '1' }"
        >
          <span class="sticky planning-sticky-apres-chambre px-2 text-xs font-semibold text-ardoise whitespace-nowrap">
            {{ m.libelle }}
          </span>
        </div>

        <div
          v-for="j in jours"
          :key="j.iso"
          :class="classesEnteteJour(j)"
          style="grid-row: 2;"
        >
          <span :class="'text-[10px] uppercase tracking-wide leading-none' + (j.auj ? ' font-semibold text-white' : ' text-ardoise')">
            {{ j.jour_court }}
          </span>
          <span :class="'text-xs font-semibold tabular-nums leading-none ' + (j.auj ? 'text-white' : 'text-ardoise')">
            {{ j.numero }}
          </span>
        </div>

        <template v-for="ch in chambres" :key="'ch-' + ch.id">
          <PlanningEnteteChambre
            :chambre="ch"
            :colonne-reduite="colonne_reduite"
            :mode-delogement="mode_delogement"
            :cible-delogement="dragChambreId === ch.id"
            :infobulle-chambre-active="infobulleChambreActive"
            @basculer-etat="$emit('basculer_etat', { chambre_id: $event })"
            @survol-chambre="onSurvolChambre"
            @survol-pastille="onSurvolTexte($event.el, $event.texte, 'chambre')"
            @quitter-survol="onQuitterSurvol"
          />
          <div
            v-for="rang in ch.sous_lignes"
            :key="'fond-' + ch.id + '-' + rang"
            :class="'fond-ligne-planning hauteur-ligne-planning border-b border-slate-200' + (dragChambreId === ch.id ? ' delogement-cible' : '')"
            :style="{ gridRow: String(rang), gridColumn: '2 / span ' + nb_jours }"
            :data-chambre-id="mode_delogement ? String(ch.id) : undefined"
          ></div>
          <template v-for="rang in ch.sous_lignes" :key="'evrow-' + ch.id + '-' + rang">
            <div
              v-for="(ev, eidx) in ch.evenements"
              :key="'ev-' + ch.id + '-' + rang + '-' + eidx"
              :class="'case-evenement-planning hauteur-ligne-planning border-b border-slate-200' + (ev.bloque ? ' case-evenement-bloquee' : '') + (dragChambreId === ch.id ? ' delogement-cible' : '')"
              :style="{ gridRow: String(rang), gridColumn: ev.colonne + ' / span ' + ev.nb_jours, backgroundColor: ev.couleur }"
              :data-evenement-chambre="String(ch.id)"
              :data-evenement-bloque="ev.bloque ? '1' : '0'"
              :data-chambre-id="mode_delogement ? String(ch.id) : undefined"
              @mouseenter="onSurvolTexte($event.currentTarget, ev.infobulle, 'carte')"
              @mouseleave="onQuitterSurvol"
            ></div>
          </template>
        </template>

        <PlanningSejour
          v-for="s in sejours"
          :key="'s-' + s.id"
          :sejour="s"
          :mode-delogement="mode_delogement"
          :produit-recurrent="produit_recurrent"
          :couleur-produit="couleur_produit"
          :afficher-reglement="reglages.afficher_reglement"
          :afficher-partenaire="reglages.afficher_partenaire"
          :en-drag="dragSejourId === s.id"
          :cible-delogement="dragChambreId === s.chambre_id"
          @ouvrir-reservation="$emit('ouvrir_reservation', $event)"
          @survol-sejour="onSurvolSejour"
          @survol-produit="onSurvolProduit"
          @quitter-survol="onQuitterSurvol"
        />
      </div>

      <PlanningInfobulle
        ref="infobulle"
        :delai-ms="reglages.infobulle_delai_ms"
      />
    </div>
  `,
  data() {
    return {
      panActif: false,
      panDeplace: false,
      departX: 0,
      departScroll: 0,
      dragSejourId: null,
      dragChambreId: null,
      timerEmission: null,
      timerResetPan: null,
      positionCourante: null,
      positionReloadRestauree: false,
      dernierAncreSeq: this.ancre_seq,
      ancreEnAttente: null,
      rafAncre: null,
      timerAncre: null,
    };
  },
  computed: {
    infobulleChambreActive() {
      return Boolean(this.reglages?.infobulles_actives && this.reglages?.infobulle_chambre_en_tete);
    },
    texteBoutonReduction() {
      return this.colonne_reduite ? "Agrandir la colonne Chambre" : "Réduire la colonne Chambre";
    },
    classesScroll() {
      return [
        "w-full overflow-x-auto overflow-y-auto max-h-[calc(100vh-5.5rem)]",
        this.panActif && this.panDeplace ? "planning-pan-actif" : "",
      ];
    },
    classesEnteteColonne() {
      const layout = this.colonne_reduite ? "px-1 justify-center gap-0" : "px-3 justify-between gap-1";
      return `sticky top-0 left-0 z-30 bg-white border-b border-r border-slate-200 flex items-center overflow-hidden ${layout}`;
    },
    styleGrille() {
      const largeur = Number(this.largeur_chambre) || LARGEUR_CHAMBRE_DEFAUT;
      const colPx = Number(this.col_px) || 88;
      const aujPx = `${diffJours(this.aujourdhui, this.debut) * colPx}px`;
      const samPx = `${(5 - Number(this.debut_weekday)) * colPx}px`;
      const style = {
        gridTemplateColumns: `${largeur}px repeat(${this.nb_jours}, ${colPx}px)`,
        width: `${largeur + this.nb_jours * colPx}px`,
        "--planning-largeur-jour": `${colPx}px`,
        "--planning-largeur-chambre": `${largeur}px`,
        "--planning-aujourdhui": aujPx,
        "--planning-samedi": samPx,
        "--planning-hauteur-ligne": `${this.reglages?.hauteur_px || 40}px`,
      };
      if (this.reglages?.hauteur === "compacte") {
        style["--planning-marge-sejour"] = "1px";
      }
      if (!this.reglages?.surligner_week_ends) {
        style["--planning-fond-week-end"] = "transparent";
      }
      return style;
    },
  },
  watch: {
    debut(nouveauDebut, ancienDebut) {
      const el = this.$refs.scrollEl;
      if (!el || !nouveauDebut || !ancienDebut || nouveauDebut === ancienDebut) return;
      if (this.ancre_seq !== this.dernierAncreSeq) return;
      const seqAvant = this.ancre_seq;
      if (this.ancreEnAttente) {
        this.$nextTick(() => {
          if (!el.isConnected || this.ancre_seq !== seqAvant) return;
          this._appliquerAncreEnAttente();
        });
        return;
      }
      const prevLeft = el.scrollLeft;
      const prevTop = el.scrollTop;
      this.$nextTick(() => {
        if (!el.isConnected || this.ancre_seq !== seqAvant) return;
        const deltaJours = diffJours(ancienDebut, nouveauDebut);
        const colPx = Number(this.col_px) || 88;
        el.dataset.ignoreScrollUntil = String(Date.now() + 120);
        el.scrollLeft = Math.max(0, prevLeft + deltaJours * colPx);
        el.scrollTop = prevTop;
        this.positionCourante = this.positionVisible();
      });
    },
    nb_jours(nouveauNb, ancienNb) {
      if (this.ancreEnAttente && nouveauNb !== ancienNb) {
        this.$nextTick(() => this._appliquerAncreEnAttente());
      }
    },
    ancre_seq(nouvelleSeq) {
      const el = this.$refs.scrollEl;
      if (!el) return;
      this.$nextTick(() => {
        this.dernierAncreSeq = nouvelleSeq;
        if (!el.isConnected || !this.debut) return;
        const nbJours = Math.max(1, Number(this.nb_jours) || 1);
        const index = Math.max(0, Math.min(nbJours - 1, Number(this.ancre_index) || 0));
        const jourCible = ajouterJours(this.debut, index).toISOString().slice(0, 10);
        this._planifierAncre(jourCible, Number(this.ancre_offset) || 0, Number(this.scroll_top) || 0);
      });
    },
    col_px(nouveauColPx) {
      const el = this.$refs.scrollEl;
      if (!el) return;
      this._annulerAncreEnAttente();
      this.$nextTick(() => {
        if (!el.isConnected) return;
        const colPx = Number(nouveauColPx) || 88;
        el.dataset.ignoreScrollUntil = String(Date.now() + 120);
        el.scrollLeft = Math.max(0, (Number(this.ancre_index) || 0) * colPx + (Number(this.ancre_offset) || 0));
        this.positionCourante = this.positionVisible();
      });
    },
    mode_delogement(actif) {
      if (!actif) {
        this.dragSejourId = null;
        this.dragChambreId = null;
      }
      this.$refs.infobulle?.fermer();
    },
  },
  mounted() {
    this._onMouseMove = (e) => {
      if (!this.panActif) return;
      const el = this.$refs.scrollEl;
      if (!el) return;
      const dx = e.clientX - this.departX;
      if (Math.abs(dx) > 4) {
        this.panDeplace = true;
        this._annulerAncreEnAttente();
      }
      if (this.panDeplace) {
        el.scrollLeft = Math.max(0, this.departScroll - dx);
      }
    };
    this._onMouseUp = () => {
      if (!this.panActif) return;
      this.panActif = false;
      if (this.panDeplace) {
        clearTimeout(this.timerResetPan);
        this.timerResetPan = setTimeout(() => {
          this.panDeplace = false;
        }, 50);
      }
    };
    this._onPageHide = () => {
      this.$refs.infobulle?.fermer();
      const el = this.$refs.scrollEl;
      const position = el?.isConnected ? this.positionVisible() : this.positionCourante;
      if (!position) return;
      try {
        sessionStorage.setItem(CLE_POSITION, JSON.stringify(position));
      } catch {
        // Le stockage peut être bloqué par le navigateur.
      }
    };
    this._onBlur = () => {
      this.panActif = false;
      this.panDeplace = false;
      this.$refs.infobulle?.fermer();
    };
    window.addEventListener("mousemove", this._onMouseMove);
    window.addEventListener("mouseup", this._onMouseUp);
    window.addEventListener("pagehide", this._onPageHide);
    window.addEventListener("blur", this._onBlur);

    window.__planning = {
      lirePosition: () => this.lirePosition(),
      scrollToDayIndex: (index, offsetPx, smooth, colPxOverride) =>
        this.scrollToDayIndex(index, offsetPx, smooth, colPxOverride),
      invaliderInfobulleChambre: (chambreId) => this.invaliderInfobulleChambre(chambreId),
    };

    this._resizeObserver = null;
    this._synchroniserScrollInitial();
  },
  beforeUnmount() {
    this._annulerAncreEnAttente();
    this._resizeObserver = null;
    clearTimeout(this.timerEmission);
    clearTimeout(this.timerResetPan);
    this.$refs.infobulle?.fermer();
    window.removeEventListener("mousemove", this._onMouseMove);
    window.removeEventListener("mouseup", this._onMouseUp);
    window.removeEventListener("pagehide", this._onPageHide);
    window.removeEventListener("blur", this._onBlur);
    if (window.__planning) {
      delete window.__planning;
    }
  },
  methods: {
    classesEnteteJour(j) {
      const fond = j.auj
        ? "entete-jour-aujourdhui"
        : this.reglages?.surligner_week_ends && j.we
          ? "bg-slate-50"
          : "bg-white";
      return `sticky top-6 z-20 ${fond} border-b border-r border-slate-200 flex items-center justify-center gap-1 flex-nowrap h-7`;
    },
    positionVisible() {
      const el = this.$refs.scrollEl;
      if (!el || !this.debut) return null;
      const colPx = Number(this.col_px) || 88;
      const gauche = Math.max(0, el.scrollLeft);
      const index = Math.floor(gauche / colPx);
      return {
        jour: ajouterJours(this.debut, index).toISOString().slice(0, 10),
        fraction: (gauche - index * colPx) / colPx,
        haut: Math.max(0, el.scrollTop),
      };
    },
    lirePosition() {
      try {
        if (performance.getEntriesByType("navigation")[0]?.type !== "reload") {
          sessionStorage.removeItem(CLE_POSITION);
          return null;
        }
        return JSON.parse(sessionStorage.getItem(CLE_POSITION));
      } catch {
        return null;
      }
    },
    _annulerAncreEnAttente() {
      this.ancreEnAttente = null;
      if (this.rafAncre !== null && typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(this.rafAncre);
      }
      this.rafAncre = null;
      clearTimeout(this.timerAncre);
      this.timerAncre = null;
      if (this._resizeObserver) {
        this._resizeObserver.disconnect();
      }
    },
    _appliquerAncreEnAttente() {
      const cible = this.ancreEnAttente;
      const el = this.$refs.scrollEl;
      if (!cible || !el || !el.isConnected || !this.debut) return false;
      const nbJours = Number(this.nb_jours) || 0;
      const diff = diffJours(cible.jour, this.debut);
      if (!Number.isFinite(diff) || diff < 0 || diff >= nbJours) return false;
      const colPx = Number(this.col_px) || 88;
      const cibleX = Math.max(0, diff * colPx + (Number(cible.offsetPx) || 0));
      const cibleY = Math.max(0, Number(cible.haut) || 0);
      const maxScrollX = Math.max(0, el.scrollWidth - el.clientWidth);
      const maxScrollY = Math.max(0, el.scrollHeight - el.clientHeight);
      const style = typeof window !== "undefined" && typeof window.getComputedStyle === "function"
        ? window.getComputedStyle(el)
        : null;
      const scrollableX = !style || style.overflowX !== "visible";
      el.dataset.ignoreScrollUntil = String(Date.now() + 120);
      el.scrollLeft = cibleX;
      if (cibleY > 0) {
        el.scrollTop = cibleY;
      }
      const xAtteint = cibleX === 0
        ? el.scrollLeft <= 2
        : (scrollableX && el.clientWidth > 0 && maxScrollX >= cibleX - 2 && Math.abs(el.scrollLeft - cibleX) <= 2);
      const yAtteint = cibleY === 0 || maxScrollY === 0 || Math.abs(el.scrollTop - Math.min(cibleY, maxScrollY)) <= 2;
      if (xAtteint || cibleX === 0 || el.scrollLeft > 0) {
        this.positionCourante = this.positionVisible();
      }
      if (xAtteint && yAtteint) {
        this._annulerAncreEnAttente();
        return true;
      }
      return false;
    },
    _observerLayoutPourAncre() {
      const el = this.$refs.scrollEl;
      const grilleEl = this.$refs.gridEl;
      if (!el) return;
      if (typeof ResizeObserver === "function") {
        if (!this._resizeObserver) {
          this._resizeObserver = new ResizeObserver(() => {
            this._appliquerAncreEnAttente();
          });
        } else {
          this._resizeObserver.disconnect();
        }
        this._resizeObserver.observe(el);
        if (grilleEl) {
          this._resizeObserver.observe(grilleEl);
        }
      }
      if (typeof requestAnimationFrame === "function") {
        let restants = 2;
        const tenterRaf = () => {
          this.rafAncre = null;
          if (!this.ancreEnAttente || this._appliquerAncreEnAttente()) return;
          restants -= 1;
          if (restants > 0) {
            this.rafAncre = requestAnimationFrame(tenterRaf);
          }
        };
        this.rafAncre = requestAnimationFrame(tenterRaf);
      }
      this.timerAncre = setTimeout(() => {
        this.timerAncre = null;
        if (!this.ancreEnAttente) return;
        this._appliquerAncreEnAttente();
        this._annulerAncreEnAttente();
      }, 2500);
    },
    _planifierAncre(jour, offsetPx = 0, haut = 0) {
      this._annulerAncreEnAttente();
      if (!jour) return;
      this.ancreEnAttente = {
        jour,
        offsetPx: Number(offsetPx) || 0,
        haut: Number(haut) || 0,
      };
      if (!this._appliquerAncreEnAttente()) {
        this._observerLayoutPourAncre();
      }
    },
    _synchroniserScrollInitial() {
      const el = this.$refs.scrollEl;
      if (!el || !this.debut) return;
      const colPx = Number(this.col_px) || 88;
      let index = Number(this.ancre_index) || 0;
      let offsetPx = Number(this.ancre_offset) || 0;
      let haut = Number(this.scroll_top) || 0;
      if (!this.positionReloadRestauree) {
        this.positionReloadRestauree = true;
        const mem = this.lirePosition();
        if (mem && typeof mem.jour === "string" && this.debut) {
          const diff = diffJours(mem.jour, this.debut);
          if (
            Number.isFinite(diff) && diff >= 0 && diff < this.nb_jours
            && typeof mem.fraction === "number" && mem.fraction >= 0 && mem.fraction < 1
          ) {
            index = diff;
            offsetPx = Math.min(colPx - 1, Math.round(mem.fraction * colPx));
            if (typeof mem.haut === "number" && Number.isFinite(mem.haut) && mem.haut >= 0) {
              haut = mem.haut;
            }
          }
        }
      }
      const nbJours = Math.max(1, Number(this.nb_jours) || 1);
      const indexBorne = Math.max(0, Math.min(nbJours - 1, index));
      const jourCible = ajouterJours(this.debut, indexBorne).toISOString().slice(0, 10);
      this._planifierAncre(jourCible, offsetPx, haut);
    },
    scrollToDayIndex(index, offsetPx = 0, smooth = false, colPxOverride = null) {
      this._annulerAncreEnAttente();
      const el = this.$refs.scrollEl;
      if (!el) return;
      const colPx = Number(colPxOverride) || Number(this.col_px) || 88;
      const cible = Math.max(0, index * colPx + (offsetPx || 0));
      el.dataset.ignoreScrollUntil = String(Date.now() + (smooth ? 450 : 120));
      el.scrollTo({ left: cible, behavior: smooth ? "smooth" : "auto" });
    },
    invaliderInfobulleChambre(chambreId) {
      this.$refs.infobulle?.invaliderChambre(chambreId);
    },
    _emettrePosition() {
      const el = this.$refs.scrollEl;
      if (!el) return;
      const colPx = Number(this.col_px) || 88;
      const largeur = Number(this.largeur_chambre) || LARGEUR_CHAMBRE_DEFAUT;
      const nbJours = Number(this.nb_jours) || 1;
      const gauche = Math.max(0, el.scrollLeft);
      const index = Math.max(0, Math.min(nbJours - 1, Math.floor(gauche / colPx)));
      const nbVisibles = Math.max(1, Math.round(Math.max(colPx, el.clientWidth - largeur) / colPx));
      this.$emit("planningposition", {
        ancre_index: index,
        offset_px: Math.max(0, Math.round(gauche - index * colPx)),
        nb_visibles: nbVisibles,
      });
    },
    onScroll() {
      const el = this.$refs.scrollEl;
      if (!el || !el.isConnected) return;
      this.$refs.infobulle?.fermer();
      this.positionCourante = this.positionVisible();
      if (Number(el.dataset.ignoreScrollUntil || 0) > Date.now()) return;
      this._annulerAncreEnAttente();
      const colPx = Number(this.col_px) || 88;
      const largeur = Number(this.largeur_chambre) || LARGEUR_CHAMBRE_DEFAUT;
      const nbVisibles = Math.max(1, Math.round(Math.max(colPx, el.clientWidth - largeur) / colPx));
      const index = Math.floor(Math.max(0, el.scrollLeft) / colPx);
      const presDuBord = index < SEUIL_BORD_JOURS || (index + nbVisibles) > (this.nb_jours - SEUIL_BORD_JOURS);
      clearTimeout(this.timerEmission);
      this.timerEmission = setTimeout(() => {
        if (el.isConnected) this._emettrePosition();
      }, presDuBord ? 40 : 120);
    },
    onWheel(e) {
      const el = this.$refs.scrollEl;
      if (!el || e.ctrlKey) return;
      const defilerHorizontalement = e.deltaY !== 0 && e.deltaX === 0
        && (e.shiftKey || el.scrollHeight <= el.clientHeight + 2);
      const delta = defilerHorizontalement ? e.deltaY : e.deltaX;
      if (!delta) return;
      this._annulerAncreEnAttente();
      if ((delta < 0 && el.scrollLeft <= 0)
        || (delta > 0 && el.scrollLeft + el.clientWidth >= el.scrollWidth - 1)) {
        e.preventDefault();
        clearTimeout(this.timerEmission);
        this.timerEmission = setTimeout(() => {
          if (el.isConnected) this._emettrePosition();
        }, 40);
      } else if (defilerHorizontalement) {
        e.preventDefault();
        el.scrollLeft += delta;
      }
    },
    onTouchStart() {
      this._annulerAncreEnAttente();
    },
    onMouseDown(e) {
      this.$refs.infobulle?.fermer();
      if (e.button !== 0 || this.mode_delogement) return;
      if (e.target instanceof Element && e.target.closest('[data-sejour-id], button, a, input, [role="button"], .cursor-pointer')) {
        return;
      }
      const el = this.$refs.scrollEl;
      if (!el) return;
      this.panActif = true;
      this.panDeplace = false;
      this.departX = e.clientX;
      this.departScroll = el.scrollLeft;
    },
    onCaptureClick(e) {
      if (this.panDeplace) {
        e.preventDefault();
        e.stopPropagation();
        this.panDeplace = false;
      }
    },
    onRootDragStart() {
      this.$refs.infobulle?.fermer();
    },
    onDragStart(e) {
      if (!this.mode_delogement || !(e.target instanceof Element)) return;
      const carte = e.target.closest("[data-sejour-id]");
      if (!carte) return;
      const id = Number(carte.dataset.sejourId);
      if (!Number.isInteger(id) || id <= 0) return;
      this.dragSejourId = id;
      if (e.dataTransfer) {
        e.dataTransfer.setData("text/plain", String(id));
        e.dataTransfer.effectAllowed = "move";
      }
    },
    onDragOver(e) {
      if (!this.mode_delogement || !this.dragSejourId || !(e.target instanceof Element)) return;
      const cellule = e.target.closest("[data-chambre-id]");
      if (!cellule) return;
      const cible = Number(cellule.dataset.chambreId);
      if (!Number.isInteger(cible) || cible <= 0) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
      this.dragChambreId = cible;
    },
    onDragLeave(e) {
      const grille = e.currentTarget;
      if (e.relatedTarget instanceof Node && grille?.contains(e.relatedTarget)) return;
      this.dragChambreId = null;
    },
    onDragEnd() {
      this.dragSejourId = null;
      this.dragChambreId = null;
    },
    onDrop(e) {
      if (!this.mode_delogement) return;
      const brut = (e.dataTransfer?.getData("text/plain") || (this.dragSejourId ? String(this.dragSejourId) : "")).trim();
      const cellule = e.target instanceof Element ? e.target.closest("[data-chambre-id]") : null;
      this.dragSejourId = null;
      this.dragChambreId = null;
      if (!cellule || !brut) return;
      e.preventDefault();
      const sejourId = Number(brut);
      const chambreId = Number(cellule.dataset.chambreId);
      if (Number.isInteger(sejourId) && sejourId > 0 && Number.isInteger(chambreId) && chambreId > 0) {
        this.$emit("drop", { sejour_id: sejourId, chambre_id: chambreId });
      }
    },
    onSurvolTexte(el, texte, mode = "carte") {
      if (this.panActif) return;
      this.$refs.infobulle?.ouvrirTexte(el, texte, mode);
    },
    onSurvolChambre({ el, chambreId }) {
      if (this.panActif || !this.infobulleChambreActive) return;
      this.$refs.infobulle?.ouvrirHtml(
        el,
        `chambre:${chambreId}`,
        `/_planning/infobulle/chambre/${encodeURIComponent(chambreId)}`,
        "chambre",
      );
    },
    onSurvolSejour({ el, sejour }) {
      if (this.panActif || !this.reglages?.infobulles_actives) return;
      const params = new URLSearchParams();
      params.set("chambre_id", String(sejour.chambre_id));
      if (sejour.deloge) params.set("deloge", "1");
      const qs = params.toString();
      const cle = `sejour:${sejour.id}:${sejour.chambre_id}:${sejour.deloge ? 1 : 0}`;
      const url = `/_planning/infobulle/sejour/${encodeURIComponent(sejour.id)}?${qs}`;
      this.$refs.infobulle?.ouvrirHtml(el, cle, url, "carte");
    },
    onSurvolProduit({ el, sejour, jour }) {
      if (this.panActif || !this.reglages?.infobulles_actives || !this.produit_recurrent) return;
      const params = new URLSearchParams({
        produit: this.produit_recurrent,
        jour,
        chambre_id: String(sejour.chambre_id),
      });
      if (sejour.deloge) params.set("deloge", "1");
      const cle = `produit:${sejour.id}:${sejour.chambre_id}:${sejour.deloge ? 1 : 0}:${this.produit_recurrent}:${jour}`;
      const url = `/_planning/infobulle/sejour/${encodeURIComponent(sejour.id)}?${params.toString()}`;
      this.$refs.infobulle?.ouvrirHtml(el, cle, url, "carte");
    },
    onQuitterSurvol() {
      this.$refs.infobulle?.fermer();
    },
  },
};
