/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./konten.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        // 07.12.: helles Design - Weiß mit Magenta-Akzent ("Liquid Glass")
        panel: {
          DEFAULT: "#f7f3f8",
          surface: "#ffffff",
          raised: "#f4eef6",
        },
        line: {
          DEFAULT: "#ece3ef",
          strong: "#dccbe2",
        },
        ink: {
          primary: "#1f1424",
          secondary: "#5f5266",
          muted: "#958a9b",
        },
        accent: {
          DEFAULT: "#d6198a",
          hover: "#b51473",
          muted: "#f5bfe0",
          subtle: "#fdedf6",
        },
        warn: "#c27c0e",
        danger: "#d93a40",
        ok: "#25965a",
      },
      fontFamily: {
        sans: ["Inter", "ui-sans-serif", "system-ui", "-apple-system", "sans-serif"],
        mono: ['"JetBrains Mono"', "ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      boxShadow: {
        card: "0 1px 2px rgb(80 20 60 / 0.05), 0 8px 24px -12px rgb(120 30 90 / 0.18)",
      },
    },
  },
  plugins: [],
};
