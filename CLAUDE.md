## Workflow d'implémentation (Architecte / Exécutant)

Pour toute nouvelle fonctionnalité, refonte ou correction complexe, suis strictement cette séparation des rôles :

### 1. Rôle du thread principal (Opus 5.6 — Architecte & Orchestrateur)
- **Analyse & Planification :** Explore le codebase, identifie les fichiers impactés, les contrats d'interface, les cas limites et les tests à écrire.
- **Ne code pas l'implémentation complète toi-même** (sauf micro-correction de moins de 10 lignes).
- Produis un plan d'action précis, fichier par fichier, puis délègue l'exécution via `delegate_task` au sous-agent `@gemini-4-neon`.
- **Fournisseur :** utilise toujours `gemini-4-neon` via `antigravity` (`providerInstanceId: "antigravity"`), pas via `cursor`. S'il est indisponible, signale-le au lieu de changer de fournisseur ou de modèle.

### 2. Rôle du sous-agent (`@gemini-4-neon` — Exécutant)
Dans chaque appel `delegate_task`, transmets impérativement ces consignes au sous-agent :
- Applique strictement le plan fourni sans modifier l'architecture décidée.
- Lance les tests et le linter concernés après tes modifications.
- **Règle d'escalade stricte :** Si tu rencontres une ambiguïté, un effet de bord imprévu, un test qui échoue après 2 tentatives ou un besoin de changer l'architecture, **arrête-toi immédiatement**. N'improvise pas de contournement : renvoie au thread parent le message d'erreur exact, les fichiers concernés et le point de blocage.

### 3. Revue et boucle de résolution (Opus 5.6)
- **En cas de blocage remonté :** Analyse la cause racine, ajuste le plan ou tranche le choix technique, puis relance une délégation ciblée vers `@gemini-4-neon` pour appliquer la correction.
- **En cas de succès :** Vérifie le diff final et la cohérence globale avant de conclure la tâche.
