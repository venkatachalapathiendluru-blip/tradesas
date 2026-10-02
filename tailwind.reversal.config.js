/**
 * Tailwind build for the standalone option_reversal pages, which previously
 * pulled `https://cdn.tailwindcss.com` (retired Play CDN — hostname no longer
 * resolves, so the pages rendered unstyled):
 *
 *   option_reversal/templates/option_reversal/reversal_list.html
 *   option_reversal/templates/option_reversal/signals_listing.html
 *
 * Rebuild after editing either template:
 *   frontend/node_modules/.bin/tailwindcss -c tailwind.reversal.config.js \
 *     -o option_reversal/static/option_reversal/css/reversal.css --minify
 *
 * These two are standalone <!DOCTYPE html> documents (they do NOT extend
 * base_trading.html), so this is deliberately a separate build from
 * tailwind.pages.config.js:
 *
 *   - preflight is ON. They rely on the Tailwind reset; there is no
 *     design-system.css underneath them to protect.
 *   - darkMode is 'class', not the default 'media'. Both pages carry 80+ `dark:`
 *     utilities and a theme-toggle that adds/removes a `dark` class on <html>
 *     backed by localStorage. Under 'media' that toggle was inert — the `dark:`
 *     utilities only ever tracked the OS preference.
 *   - The colors/fontFamily/animation/keyframes below are lifted verbatim from
 *     the inline `tailwind.config` that used to live in reversal_list.html.
 */
module.exports = {
  content: [
    "./option_reversal/templates/option_reversal/reversal_list.html",
    "./option_reversal/templates/option_reversal/signals_listing.html",
  ],
  darkMode: "class",
  // signals_listing.html builds some classes inside JS template literals, e.g.
  //   class="text-5xl font-black text-${trendColor}-600"
  // where trendColor is 'green' | 'red'. A static content scan cannot see those,
  // so pin them here. (They currently also appear literally elsewhere in the
  // template, but that is incidental — do not rely on it.)
  safelist: ["text-green-600", "text-red-600"],
  theme: {
    extend: {
      colors: {
        primary: {
          50: "#f0f4ff",
          100: "#e0e9ff",
          500: "#667eea",
          600: "#5568d3",
          700: "#4c5fc7",
        },
        success: {
          50: "#f0fdf4",
          500: "#10b981",
          600: "#059669",
        },
        danger: {
          50: "#fef2f2",
          500: "#ef4444",
          600: "#dc2626",
        },
      },
      fontFamily: {
        sans: ["Inter", "sans-serif"],
      },
      animation: {
        "fade-in": "fadeIn 0.5s ease-in",
        "slide-up": "slideUp 0.5s ease-out",
        "pulse-slow": "pulse 3s cubic-bezier(0.4, 0, 0.6, 1) infinite",
      },
      keyframes: {
        fadeIn: {
          "0%": { opacity: "0" },
          "100%": { opacity: "1" },
        },
        slideUp: {
          "0%": { transform: "translateY(20px)", opacity: "0" },
          "100%": { transform: "translateY(0)", opacity: "1" },
        },
      },
    },
  },
  plugins: [],
};
