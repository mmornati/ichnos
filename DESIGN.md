# Design

The visual record of Ichnos: the landing page (`website/`), the documentation theme
(`docs/stylesheets/extra.css`) and the video (`website/videos/`). How the tool itself works is in
[docs/design.md](docs/design.md).

## The world: a tracker's survey plate

Ichnos means footprint. The site looks like the plate a tracker draws of a trail: tracks, measured
and annotated, on a flat sheet. Nothing is decorated; what is drawn is evidence.

- **Ground:** plaster-cast grey `#d8d9d2`, the colour a track is kept in. Sheets `#f2f2ec` lie on it.
- **Ink:** sepia `#1d1a16`, with `#453e35` and `#62594c` for secondary text.
- **Red `#b3391f`:** what has to run, and the one action on a page. Text in red uses `#8f2a14`.
- **Slate `#2c5f63`:** what stayed still, what is in service.
- **Code:** dark sepia `#262019` with paper-coloured text.

Light only. The reader is a maintainer at a desk, reading measurements.

## Type

- **Cardo**, a face drawn for classical scholarship, for headings and the rule. It carries the
  Greek of ἴχνος.
- **IBM Plex Sans** for running text, **IBM Plex Mono** for code, paths and measured values only.
- No kicker above a heading. Numbers in a list only where the order is the information.

## The mark

A three-toed track: a heel stroke and three toes, drawn in one stroke weight, with a red point at
the heel. The same drawing serves as the logo, the bullets of the footprint plate and the trackway
under the hero. It is drawn solid for a file that was read, dashed for a path only looked at.

## Rules

- Every figure sits next to how it was obtained. Bars are drawn to scale, on a shared scale.
- What is not measured is listed as plainly as what is.
- One authored motion: the trackway appearing step by step under the hero. Nothing else moves on
  load, and it is still under `prefers-reduced-motion`.
- Rules (1px lines) separate; boxes are for sheets and code only. No cards in a grid.
