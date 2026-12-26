// Visual-only dashboard themes (see .dash-theme-* in index.css). Same ids as backend/ui_prefs.py.
export const DASHBOARD_THEMES = [
  { id: "default", label: "AfriMarket (défaut)", swatch: ["#E85D04", "#FFFFFF", "#171717"] },
  { id: "violet", label: "Violet doux", swatch: ["#6B66A8", "#F4F3FA", "#F5B82E"] },
  { id: "securite", label: "Sombre sécurité", swatch: ["#3B5BFF", "#0B0B10", "#8B5CF6"] },
  { id: "verre", label: "Verre clair", swatch: ["#F4743B", "#F6F4F0", "#9BD33B"] },
  { id: "corail", label: "Corail analytique", swatch: ["#F0645A", "#12142B", "#F6F1EC"] },
  { id: "applify", label: "Applify", swatch: ["#6D28D9", "#F1F0FB", "#FF7A45"] },
  { id: "cognify", label: "Projet vert / bleu / rose", swatch: ["#16A34A", "#F4F5F7", "#EC4899"] },
  { id: "lavande", label: "Lavande verre", swatch: ["#4C3FBF", "#E8E4FA", "#F3D9F2"] },
];

export const themeClass = (id) => `dash-theme-${DASHBOARD_THEMES.some((t) => t.id === id) ? id : "default"}`;
