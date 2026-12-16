const TTL_CACHE_INFOBULLE_MS = 15000;

export default {
  props: {
    delaiMs: { type: Number, default: 400 },
  },
  template: `
    <Teleport to="body">
      <div
        v-show="visible && contenu"
        ref="popover"
        role="tooltip"
        :class="classesPopover"
        :style="stylePopover"
      >
        <div v-if="estHtml" v-html="contenu"></div>
        <template v-else>{{ contenu }}</template>
      </div>
    </Teleport>
  `,
  data() {
    return {
      visible: false,
      estHtml: true,
      contenu: "",
      stylePopover: { left: "-9999px", top: "-9999px" },
      cache: new Map(),
      cleActive: null,
      noeudActif: null,
      session: 0,
      timerPrecharge: null,
      timerAffichage: null,
      requeteCtrl: null,
    };
  },
  computed: {
    classesPopover() {
      const base = this.estHtml
        ? "infobulle-planning-carte planning-infobulle-flottante"
        : "planning-infobulle-texte planning-infobulle-flottante";
      return this.visible ? `${base} planning-infobulle-visible` : base;
    },
  },
  beforeUnmount() {
    this.fermer();
    this.cache.clear();
  },
  methods: {
    fermer() {
      this.session += 1;
      this.cleActive = null;
      this.noeudActif = null;
      this.visible = false;
      clearTimeout(this.timerPrecharge);
      clearTimeout(this.timerAffichage);
      this.timerPrecharge = null;
      this.timerAffichage = null;
      if (this.requeteCtrl) {
        this.requeteCtrl.abort();
        this.requeteCtrl = null;
      }
      this.stylePopover = { left: "-9999px", top: "-9999px" };
    },
    invaliderChambre(chambreId) {
      const cle = `chambre:${chambreId}`;
      this.cache.delete(cle);
      if (this.cleActive === cle) this.fermer();
    },
    viderCache() {
      this.cache.clear();
      this.fermer();
    },
    _placer(noeud, mode) {
      const pop = this.$refs.popover;
      if (!pop || !noeud?.isConnected) return;
      const rect = noeud.getBoundingClientRect();
      const pw = pop.offsetWidth || (this.estHtml ? 260 : 200);
      const ph = pop.offsetHeight || (this.estHtml ? 160 : 36);
      const marge = 8;
      let left;
      let top;
      if (mode === "chambre") {
        left = rect.right + 8;
        if (left + pw > window.innerWidth - marge) {
          left = Math.max(marge, rect.left - pw - 8);
        }
        top = rect.top + (rect.height - ph) / 2;
        top = Math.max(marge, Math.min(window.innerHeight - ph - marge, top));
      } else {
        left = rect.left + (rect.width - pw) / 2;
        left = Math.max(marge, Math.min(window.innerWidth - pw - marge, left));
        top = rect.bottom + 8;
        if (top + ph > window.innerHeight - marge) {
          top = Math.max(marge, rect.top - ph - 8);
        }
      }
      this.stylePopover = { left: `${Math.round(left)}px`, top: `${Math.round(top)}px` };
    },
    _afficher(noeud, contenu, estHtml, mode) {
      if (!noeud?.isConnected || !contenu) return;
      this.estHtml = estHtml;
      this.contenu = contenu;
      this.stylePopover = { left: "-9999px", top: "-9999px" };
      this.visible = true;
      this.$nextTick(() => {
        if (this.visible && noeud.isConnected) {
          this._placer(noeud, mode);
        }
      });
    },
    ouvrirTexte(noeud, texte, mode = "carte") {
      if (!noeud || !texte) {
        this.fermer();
        return;
      }
      if (this.noeudActif === noeud && this.cleActive === `texte:${texte}`) return;
      this.fermer();
      const session = this.session;
      this.noeudActif = noeud;
      this.cleActive = `texte:${texte}`;
      this.timerAffichage = setTimeout(() => {
        if (this.session !== session || !noeud.isConnected) return;
        this._afficher(noeud, texte, false, mode);
      }, 250);
    },
    ouvrirHtml(noeud, cle, url, mode = "carte") {
      if (!noeud || !cle || !url) {
        this.fermer();
        return;
      }
      if (this.noeudActif === noeud && this.cleActive === cle) return;
      this.fermer();
      const session = this.session;
      this.noeudActif = noeud;
      this.cleActive = cle;
      const delai = Number.isFinite(this.delaiMs) && this.delaiMs >= 0 ? this.delaiMs : 400;
      let pretHtml = null;
      let delaiEcoule = delai === 0;

      const afficherSiPret = () => {
        if (this.session !== session || !delaiEcoule || !pretHtml || !noeud.isConnected) return;
        this._afficher(noeud, pretHtml, true, mode);
      };

      const entree = this.cache.get(cle);
      if (entree && entree.expireLe > Date.now()) {
        pretHtml = entree.html;
        if (delai === 0) {
          afficherSiPret();
        } else {
          this.timerAffichage = setTimeout(() => {
            delaiEcoule = true;
            afficherSiPret();
          }, delai);
        }
        return;
      }

      const charger = async () => {
        if (this.session !== session) return;
        this.requeteCtrl = new AbortController();
        try {
          const resp = await fetch(url, {
            credentials: "same-origin",
            headers: { Accept: "application/json" },
            signal: this.requeteCtrl.signal,
          });
          if (this.session !== session || !resp.ok || resp.redirected) return;
          const ctype = resp.headers.get("content-type") || "";
          if (!ctype.includes("application/json")) return;
          const payload = await resp.json();
          if (this.session !== session) return;
          const html = typeof payload?.html === "string" ? payload.html : "";
          this.cache.set(cle, { html, expireLe: Date.now() + TTL_CACHE_INFOBULLE_MS });
          pretHtml = html;
          afficherSiPret();
        } catch {
          // Requête annulée ou réseau indisponible.
        }
      };

      const prechargeMs = Math.min(120, delai);
      if (prechargeMs === 0) {
        charger();
      } else {
        this.timerPrecharge = setTimeout(charger, prechargeMs);
      }
      if (delai > 0) {
        this.timerAffichage = setTimeout(() => {
          delaiEcoule = true;
          afficherSiPret();
        }, delai);
      }
    },
  },
};
