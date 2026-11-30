/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#0F172A",
        paper: "#F8FAFC",
        line: "#E2E8F0",
        signal: "#1E3A8A",
        "signal-hover": "#1D4ED8",
        risk: {
          low: "#059669",
          "low-bg": "#ECFDF5",
          "low-border": "#A7F3D0",
          moderate: "#B45309",
          "moderate-bg": "#FFFBEB",
          "moderate-border": "#FDE68A",
          elevated: "#B45309",
          "elevated-bg": "#FFFBEB",
          "elevated-border": "#FDE68A",
          high: "#B91C1C",
          "high-bg": "#FEF2F2",
          "high-border": "#FECACA",
        },
      },
      fontFamily: {
        display: ["'Inter'", "system-ui", "sans-serif"],
        body: ["'Inter'", "system-ui", "sans-serif"],
        mono: ["'IBM Plex Mono'", "monospace"],
      },
      boxShadow: {
        card: "0 2px 4px -2px rgb(15 23 42 / 0.04), 0 12px 32px -16px rgb(15 23 42 / 0.14)",
        hero: "0 16px 40px -24px rgb(15 23 42 / 0.4)",
      },
    },
  },
  plugins: [],
};
