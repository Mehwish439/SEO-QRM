/** @type {import('tailwindcss').Config} */
// Design system. Every colour, radius and shadow is a CSS variable defined in src/index.css (light values on :root, dark values on
// .dark), so the whole application is restyled from one place and every page follows the selected theme.
//   Scales   slate (neutral), brand (primary, indigo), accent (teal), emerald / amber / red (status): utility names unchanged.
//   Accents  tint (the current feature's hue: indigo, blue, cyan, teal, violet or green), nav (the navy navigation rail).
//   Semantic canvas (app background), surface / surface-2 / surface-3 (panels), fg / fg-muted / fg-subtle (text),
//            line / line-strong (borders), inverse (tooltips): these switch automatically between light and dark.
const scale = (name, steps = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950]) =>
  Object.fromEntries(steps.map((s) => [s, `rgb(var(--${name}-${s}) / <alpha-value>)`]));
const token = (name) => `rgb(var(--${name}) / <alpha-value>)`;

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      fontFamily: {
        sans: ["Inter Variable", "Inter", "ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "Roboto", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
      },
      fontSize: {
        "2xs": ["0.6875rem", { lineHeight: "1rem" }], // 11px: table headers, meta
      },
      colors: {
        slate: scale("slate"),
        brand: scale("brand"),
        accent: scale("accent", [50, 100, 200, 300, 400, 500, 600, 700, 800, 900]),
        emerald: scale("emerald"),
        amber: scale("amber"),
        red: scale("red"),
        navy: { 700: token("navy-700"), 800: token("navy-800"), 900: token("navy-900"), 950: token("navy-950") },
        ink: { DEFAULT: token("fg"), muted: token("fg-muted") },
        canvas: token("canvas"),
        surface: { DEFAULT: token("surface"), 2: token("surface-2"), 3: token("surface-3") },
        fg: { DEFAULT: token("fg"), muted: token("fg-muted"), subtle: token("fg-subtle") },
        line: { DEFAULT: token("line"), strong: token("line-strong") },
        inverse: { DEFAULT: token("inverse"), fg: token("inverse-fg") },
        focus: token("ring"),
        // The current feature's accent (set by data-accent on the page or nav item): page icon, markers, active tabs, hairlines.
        tint: scale("tint", [50, 100, 200, 300, 400, 500, 600, 700]),
        nav: { DEFAULT: token("nav-bg"), line: token("nav-line"), fg: token("nav-fg"), muted: token("nav-fg-muted"), subtle: token("nav-fg-subtle") },
      },
      borderRadius: {
        md: "var(--radius-sm)",
        lg: "var(--radius-md)",
        xl: "var(--radius-lg)",
        "2xl": "var(--radius-xl)",
      },
      boxShadow: {
        card: "var(--shadow-card)",
        raised: "var(--shadow-raised)",
        overlay: "var(--shadow-overlay)",
      },
      ringColor: { DEFAULT: token("ring") },
      keyframes: {
        "fade-in": { from: { opacity: "0", transform: "translateY(2px)" }, to: { opacity: "1", transform: "none" } },
        "slide-in-right": { from: { transform: "translateX(16px)", opacity: "0" }, to: { transform: "none", opacity: "1" } },
        "scale-in": { from: { opacity: "0", transform: "scale(0.98)" }, to: { opacity: "1", transform: "none" } },
        shimmer: { "100%": { transform: "translateX(100%)" } },
      },
      animation: {
        "fade-in": "fade-in 160ms ease-out",
        "slide-in-right": "slide-in-right 180ms ease-out",
        "scale-in": "scale-in 140ms ease-out",
      },
    },
  },
  plugins: [],
};
