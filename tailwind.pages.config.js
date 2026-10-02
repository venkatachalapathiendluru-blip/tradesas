/**
 * Tailwind build for Django server-rendered pages that extend
 * marketdata/base_trading.html and were previously pulling
 * `https://cdn.tailwindcss.com` (the retired Tailwind Play CDN — the hostname no
 * longer resolves, so those pages rendered completely unstyled).
 *
 * Currently covers: /autotrade/broker-setup/
 *
 * Rebuild after editing any scanned template:
 *   frontend/node_modules/.bin/tailwindcss -c tailwind.pages.config.js \
 *     -o marketdata/static/marketdata/css/pages.css --minify
 *
 * Preflight stays OFF on purpose: these pages inherit the base element/reset
 * styling from marketdata/static/marketdata/css/design-system.css. Preflight
 * would clobber it — the same reason the old CDN was configured with
 * `corePlugins: { preflight: false }`.
 *
 * NOT covered here: option_reversal/templates/option_reversal/{reversal_list,
 * signals_listing}.html also used the dead CDN, but they are standalone HTML
 * documents (no base_trading.html) with their own inline `tailwind.config`
 * theme extensions and preflight ON. They need a separate build that ports
 * those theme extensions — see the script comment in that file.
 */
module.exports = {
  content: [
    "./autotrade/templates/autotrade/settings.html",
    // The base shell shares utility-shaped class names (header/sidebar); the
    // old runtime CDN scanned the whole DOM, so include it to match coverage.
    "./marketdata/templates/marketdata/base_trading.html",
  ],
  corePlugins: {
    preflight: false,
  },
  theme: {
    extend: {},
  },
  plugins: [],
};
