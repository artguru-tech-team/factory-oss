# Extract a product's design system from its git repo

Goal: social-post designers keep guessing brand colors/fonts. Build a brand kit straight from the product's source code so nobody guesses again. **Every value must come from a file in the repo** (cite path:line). If something isn't in the repo, write UNKNOWN; never invent.

## Input
- Repo: the product repo (`bin/gtm product show P`), cloned shallow to a scratch folder with `gh repo clone <repo> <dir> -- --depth 1`. Read-only: never commit or push.
- Output: OUT = `products/<p>/brand/` (`parked/<p>/brand/` for a parked product). Re-run it when the product redesigns; overwrite the kit.

## Find
1. **Colors**: CSS custom properties, Tailwind theme (`@theme` in CSS for Tailwind 4, or tailwind.config), SCSS vars, theme files, manifest/theme-color, OG image generators. Keep the brand palette (primary, accent, background, surface, text, muted, border, success/warn/danger if defined), light AND dark values when both exist. Convert oklch/hsl to hex too (keep the original). Skip framework defaults nobody uses.
2. **Typography**: font families and where they load (next/font, @font-face, Google Fonts link), weights used, display vs body vs mono roles, letter-spacing / heading styles if distinctive. Give a Google Fonts css2 URL when the family is on Google Fonts; if the repo self-hosts font files, copy them to OUT/fonts/.
3. **Logo**: every logo/wordmark/icon/favicon/app-icon/OG asset (svg, png, ico, webp, also logos defined inline in JSX/TSX components: extract the SVG markup to a .svg file). Copy them into OUT/logos/ with clear names: `logo-full-light-bg.svg`, `logo-full-dark-bg.svg`, `mark.svg`, `wordmark.svg`, `favicon.png`, `og-default.png`… Note which background each works on. Variations matter (light/dark, mark/full).
4. **Shape & feel**: border radius, shadows, gradients, signature patterns (grain, grid, glow…), button style. Short.

## Write
- `OUT/brand.md`: short and scannable: Palette table (name · hex · original value · role · source path:line), Typography table (role · family · weights · how to load · source), Logos table (file · variant · use on), Shape & feel bullets, a "Use in posts" block with a ready CSS `:root{…}` + font `<link>` snippet, and a "Not in repo / UNKNOWN" list.
- `OUT/tokens.json`: {"product","source":{"repo","commit"},"colors":{name:{"hex","value","role","source"}},"dark":{...} (optional),"fonts":{"display"|"body"|"mono":{"family","weights":[],"googleFontsUrl"|null,"files":[]}},"radius":{},"logos":[{"file","variant","background"}]}
- `OUT/sheet.html`: a 1080×1350 brand sheet that uses ONLY the kit (relative paths to logos/ and fonts/): logos on light and dark, color swatches with hex, type specimen. Then render it: from the repo root run `bin/gtm posts render <abs OUT>/sheet.html <abs OUT>/sheet.png --format feed` (Git Bash). Open the PNG and check logos render and fonts load; fix and re-render.

Get the commit with `git -C REPO rev-parse HEAD`. Don't touch anything outside OUT. Reply with: a 6-line summary (primary colors, fonts, logo variants found, gaps).
