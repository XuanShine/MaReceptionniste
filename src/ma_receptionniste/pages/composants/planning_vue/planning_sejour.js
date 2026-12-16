const COULEUR_PRODUIT_ZERO_FOND = "#f1f5f9";
const COULEUR_PRODUIT_ZERO_TEXTE = "#94a3b8";

export default {
  props: {
    sejour: { type: Object, required: true },
    modeDelogement: { type: Boolean, default: false },
    produitRecurrent: { type: String, default: null },
    couleurProduit: { type: Array, default: null },
    afficherReglement: { type: Boolean, default: true },
    afficherPartenaire: { type: Boolean, default: true },
    enDrag: { type: Boolean, default: false },
    cibleDelogement: { type: Boolean, default: false },
  },
  emits: ["ouvrir-reservation", "survol-sejour", "survol-produit", "quitter-survol"],
  template: `
    <div
      v-if="estProduitRecurrent"
      :class="classesCelluleProduit"
      :style="stylePlacement"
      :data-chambre-id="modeDelogement ? String(sejour.chambre_id) : undefined"
    >
      <div
        :data-sejour-id="String(sejour.id)"
        :data-infobulle-chambre-id="String(sejour.chambre_id)"
        :data-deloge="sejour.deloge ? '1' : undefined"
        :data-produit-recurrent="produitRecurrent"
        :draggable="modeDelogement ? 'true' : undefined"
        :class="classesCarteProduit"
        :style="{ gridTemplateColumns: 'repeat(' + sejour.span + ', minmax(0, 1fr))' }"
        @click="onClickCarte"
      >
        <div
          v-for="(c, idx) in sejour.nuits_cases"
          :key="c.jour"
          :class="'h-full border-r border-slate-200 flex items-stretch ' + margeCase(idx, sejour.nuits_cases.length)"
        >
          <div
            class="w-full h-full rounded-md flex items-center justify-center transition-shadow hover:shadow-sm"
            :style="styleCaseProduit(c.qte)"
            :data-sejour-jour="c.jour"
            :data-produit-quantite="String(c.qte)"
            @mouseenter="$emit('survol-produit', { el: $event.currentTarget, sejour, jour: c.jour })"
            @mouseleave="$emit('quitter-survol')"
          >
            <span :class="c.qte > 0 ? 'text-sm font-bold tabular-nums leading-none' : 'text-xs font-medium tabular-nums leading-none'">
              {{ c.qte }}
            </span>
          </div>
        </div>
      </div>
    </div>
    <div
      v-else
      :class="classesCelluleNormale"
      :style="stylePlacement"
      :data-chambre-id="modeDelogement ? String(sejour.chambre_id) : undefined"
    >
      <div
        :data-sejour-id="String(sejour.id)"
        :data-infobulle-chambre-id="String(sejour.chambre_id)"
        :data-deloge="sejour.deloge ? '1' : undefined"
        :data-sejour-fantome="sejour.inactif ? '1' : undefined"
        :data-statut="sejour.inactif ? sejour.statut : undefined"
        :data-etiquettes-count="sejour.etiquettes_count ? String(sejour.etiquettes_count) : undefined"
        :draggable="modeDelogement ? 'true' : undefined"
        :class="classesCarteNormale"
        :style="styleCarteNormale"
        @click="onClickCarte"
        @mouseenter="$emit('survol-sejour', { el: $event.currentTarget, sejour })"
        @mouseleave="$emit('quitter-survol')"
      >
        <div :class="classesBarre" :style="styleBarre"></div>
        <i
          v-if="modeDelogement"
          class="q-icon notranslate material-icons self-center opacity-50 ml-1 shrink-0"
          style="font-size: 14px;"
          aria-hidden="true"
        >drag_indicator</i>
        <div :class="classesColonneTexte" :style="styleColonneTexte">
          <div class="w-full flex items-center gap-1 flex-nowrap">
            <span
              v-if="afficherReglement"
              role="img"
              :aria-label="sejour.reglee ? 'Réservation réglée' : 'Reste à régler'"
              :class="'w-2 h-2 shrink-0 rounded-full ' + (sejour.reglee ? 'bg-positive' : 'bg-negative')"
            ></span>
            <span
              :class="'min-w-0 text-[13px] font-semibold leading-tight truncate ' + (sejour.inactif ? 'carte-sejour-fantome-nom' : '')"
            >{{ sejour.nom }}</span>
            <span
              v-if="sejour.inactif"
              :class="'text-[10px] font-semibold px-1 rounded leading-tight shrink-0 bg-' + sejour.couleur_statut + '-soft text-' + sejour.couleur_statut"
            >{{ sejour.statut_libelle }}</span>
          </div>
          <span
            v-if="afficherPartenaire && sejour.partenaire"
            class="text-[11px] leading-tight opacity-75 truncate"
          >{{ sejour.partenaire }}</span>
        </div>
      </div>
    </div>
  `,
  computed: {
    estProduitRecurrent() {
      return Boolean(this.produitRecurrent && this.couleurProduit && this.couleurProduit.length === 2);
    },
    stylePlacement() {
      return {
        gridRow: String(this.sejour.row),
        gridColumn: `${this.sejour.col} / span ${this.sejour.span}`,
      };
    },
    classesCelluleProduit() {
      return [
        "hauteur-ligne-planning border-b border-slate-200",
        this.sejour.sur_evenement ? "bg-transparent" : "bg-white",
        this.cibleDelogement ? "delogement-cible" : "",
      ];
    },
    classesCarteProduit() {
      return [
        "h-full w-full grid",
        this.modeDelogement ? "cursor-grab active:cursor-grabbing" : "cursor-pointer",
        this.sejour.deloge ? "ring-2 ring-accent" : "",
        this.enDrag ? "opacity-40" : "",
      ];
    },
    classesCelluleNormale() {
      return [
        "hauteur-ligne-planning cellule-sejour-planning border-b border-slate-200",
        this.sejour.sur_evenement ? "bg-transparent" : "bg-white",
        this.sejour.joint_gauche ? "" : "pl-1",
        this.sejour.joint_droite ? "" : "pr-1 border-r",
        this.cibleDelogement ? "delogement-cible" : "",
      ];
    },
    classesCarteNormale() {
      const classes = [
        "h-full rounded-md flex items-stretch overflow-clip transition-shadow hover:shadow-md",
        this.modeDelogement ? "cursor-grab active:cursor-grabbing" : "cursor-pointer",
      ];
      if (!this.sejour.arrondi_gauche) classes.push("rounded-l-none");
      if (!this.sejour.arrondi_droite) classes.push("rounded-r-none");
      if (this.sejour.deloge) classes.push("ring-2 ring-accent");
      if (this.enDrag) classes.push("opacity-40");
      if (this.sejour.inactif) {
        classes.push(
          "carte-sejour-fantome",
          this.sejour.statut === "annulee" ? "carte-sejour-fantome-annulee" : "carte-sejour-fantome-no-show",
        );
      } else if (!this.sejour.fond && !this.sejour.fond_image) {
        classes.push(`bg-${this.sejour.couleur_statut}-soft text-${this.sejour.couleur_statut}`);
      }
      return classes;
    },
    styleCarteNormale() {
      if (this.sejour.inactif) return undefined;
      if (this.sejour.fond_image) {
        return {
          backgroundColor: this.sejour.fond,
          backgroundImage: this.sejour.fond_image,
          color: this.sejour.texte,
        };
      }
      if (this.sejour.fond) {
        return {
          backgroundColor: this.sejour.fond,
          color: this.sejour.texte,
        };
      }
      return undefined;
    },
    classesBarre() {
      const base = `${this.sejour.joint_gauche ? "w-px" : "w-1"} shrink-0`;
      if (this.sejour.inactif) return `${base} bg-${this.sejour.couleur_statut} opacity-60`;
      if (!this.sejour.barre_fond) return `${base} bg-${this.sejour.couleur_statut}`;
      return base;
    },
    styleBarre() {
      if (this.sejour.inactif || !this.sejour.barre_fond) return undefined;
      return { backgroundColor: this.sejour.barre_fond };
    },
    classesColonneTexte() {
      const base = "flex flex-col gap-0 px-1 justify-center min-w-0 max-w-full overflow-hidden sticky planning-sticky-apres-chambre";
      if (this.sejour.fond_texte_mixte && !this.sejour.inactif && !this.modeDelogement) {
        return `${base} rounded px-1.5 my-0.5 self-center`;
      }
      return base;
    },
    styleColonneTexte() {
      if (this.sejour.fond_texte_mixte && !this.sejour.inactif && !this.modeDelogement) {
        return { backgroundColor: "rgba(255, 255, 255, 0.86)", color: "#0f172a" };
      }
      return undefined;
    },
  },
  methods: {
    onClickCarte() {
      if (this.modeDelogement) return;
      this.$emit("ouvrir-reservation", { reservation_uuid: this.sejour.reservation_uuid });
    },
    margeCase(idx, total) {
      if (total === 1) return "p-1";
      if (idx === 0) return "py-1 pl-1 pr-0.5";
      if (idx === total - 1) return "py-1 pl-0.5 pr-1";
      return "py-1 px-0.5";
    },
    styleCaseProduit(quantite) {
      if (quantite > 0 && this.couleurProduit) {
        const [fondActif, texteActif] = this.couleurProduit;
        return {
          backgroundColor: fondActif,
          color: texteActif,
          border: `1px solid ${texteActif}`,
        };
      }
      return {
        backgroundColor: COULEUR_PRODUIT_ZERO_FOND,
        color: COULEUR_PRODUIT_ZERO_TEXTE,
        border: "1px solid #cbd5e1",
      };
    },
  },
};
