export default {
  props: {
    chambre: { type: Object, required: true },
    colonneReduite: { type: Boolean, default: false },
    modeDelogement: { type: Boolean, default: false },
    cibleDelogement: { type: Boolean, default: false },
    infobulleChambreActive: { type: Boolean, default: false },
  },
  emits: ["basculer-etat", "survol-chambre", "survol-pastille", "quitter-survol"],
  template: `
    <div
      :class="classesEntete"
      :style="styleEntete"
      :data-chambre-id="String(chambre.id)"
      :data-chambre-entete-id="String(chambre.id)"
      @mouseenter="onEntreeEntete"
      @mouseleave="$emit('quitter-survol')"
    >
      <button
        v-show="!colonneReduite"
        type="button"
        class="w-5 h-5 flex items-center justify-center rounded-full hover:bg-slate-100 cursor-pointer shrink-0"
        :aria-label="textePastille"
        @click.stop="$emit('basculer-etat', chambre.id)"
        @mouseenter.stop="$emit('survol-pastille', { el: $event.currentTarget, texte: textePastille })"
        @mouseleave.stop="onSortiePastille"
      >
        <div :class="classesPastille"></div>
      </button>
      <span :class="classesNom">{{ chambre.nom }}</span>
      <span v-if="chambre.type_chambre && !colonneReduite" class="text-xs text-ardoise truncate">
        {{ chambre.type_chambre }}
      </span>
    </div>
  `,
  computed: {
    textePastille() {
      return `${this.chambre.etat_label} · cliquer pour basculer`;
    },
    classesEntete() {
      return [
        "sticky left-0 z-10 border-b border-r border-slate-200 flex items-center flex-nowrap overflow-hidden",
        this.chambre.fond ? "" : "bg-white",
        this.colonneReduite ? "px-1 gap-0 justify-center" : "px-3 gap-2",
        this.cibleDelogement ? "delogement-cible" : "",
      ];
    },
    styleEntete() {
      const style = {
        gridColumn: "1",
        gridRow: `${this.chambre.row_start} / span ${this.chambre.row_span}`,
      };
      if (this.chambre.fond) {
        style.backgroundColor = this.chambre.fond;
        style.color = this.chambre.texte;
      }
      return style;
    },
    classesPastille() {
      const couleur = this.chambre.etat === "pret" ? "bg-positive" : "bg-warning";
      return `w-2.5 h-2.5 rounded-full ${couleur}`;
    },
    classesNom() {
      return this.colonneReduite
        ? "font-semibold tabular-nums w-full text-center truncate"
        : "font-semibold tabular-nums";
    },
  },
  methods: {
    onEntreeEntete(e) {
      if (!this.infobulleChambreActive) return;
      if (e.target instanceof Element && e.target.closest("button")) return;
      this.$emit("survol-chambre", { el: e.currentTarget, chambreId: this.chambre.id });
    },
    onSortiePastille(e) {
      const entete = e.currentTarget?.parentElement;
      if (
        this.infobulleChambreActive
        && entete
        && e.relatedTarget instanceof Element
        && entete.contains(e.relatedTarget)
      ) {
        this.$emit("survol-chambre", { el: entete, chambreId: this.chambre.id });
        return;
      }
      this.$emit("quitter-survol");
    },
  },
};
