# Brand

The mark is the agent grid: a 4×5 grid of cells, where lit cells spell an F and
idle cells show as small dots.

## Files

| File | Use |
|------|-----|
| `symbol-on-dark.svg` | Symbol on dark backgrounds (the default) |
| `symbol.svg` | Symbol on light backgrounds |
| `symbol-small.svg` | Small cut (lit cells only) on light backgrounds, for anything under 32 px. On dark, use the lime cells as in `favicon.svg` |
| `favicon.svg` | Small cut on a dark tile; the page inlines it as its favicon |
| `lockup-horizontal-on-dark.svg` | Symbol and wordmark, dark backgrounds |
| `lockup-horizontal.svg` | Symbol and wordmark, light backgrounds |

## Colours

| Token | Hex | Role |
|-------|-----|------|
| `--lime` | `#e4f222` | Lit cells on dark |
| void | `#08090a` | Background; lit cells on light |
| ash | `#62666d` | Idle dots on dark |
| fog | `#8a8f98` | Idle dots on light |

Lime on white has a contrast ratio of 1.2:1, so on a light background the
lit cells use void instead.

## Rules

- Below 32 px, use the small cut. The idle dots blur at that size.
- Minimum sizes: symbol 32 px, horizontal lockup 120 px wide.
- Clear space: one cell plus one gap on every side (40 units at the 256 viewBox).
- Do not recolour the lit cells, and do not skew, stretch or rotate the mark.
