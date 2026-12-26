# BioNexus — Research in motion

> Last verified against the live site (bio-nexus-ebon.vercel.app) and code: 16 December 2026. The live landing page leads with “Sequence. Structure. Understanding.” and “Biology, in perspective.”, then question-led method discovery; the catalog at `/analyze` offers 26 methods across Genomics, Sequence Biology, Structural Biology, Drug Discovery, and Systems Biology & Utilities.

BioNexus is a scientific workspace for moving from a biological question to inspectable evidence. Its visual language is calm, tactile and precise. The landing page invites exploration; the app shell, method catalog and dashboard help researchers resume work, choose a method and read its status.

## Direction

The curated awesome-design-md examples informed the use of editorial hierarchy and modular information, adapted to BioNexus. The system borrows no logos, exact layouts or brand palette. The Taste Skill guides the public page, while the Web Design Guidelines guide labels, focus, keyboard access, contrast and responsive behavior.

## Palette

Muted sea-glass greens keep large surfaces quiet. Deeper values carry text and controls. These choices are design judgments, not claims that a hue is biologically or medically optimal. Contrast follows WCAG 2.2 guidance.

| Role | Value | Use |
|---|---|---|
| Canvas | `#F7F8F5` | Workspace background |
| Sheet | `#FFFFFD` | Reading and data surfaces |
| Wash | `#F1F6F2` | Secondary surfaces |
| Sidebar | `#EAF2ED` | Persistent navigation |
| Ink | `#203C38` | Headings and primary data |
| Secondary ink | `#4C6761` | Explanatory copy |
| Annotation | `#526B64` | Labels and metadata |
| Rule | `#D6E1D9` | Layout separation |
| Sea glass | `#2C6F65` | Actions and active navigation |
| Information | `#426F84` | Neutral scientific information |
| Caution | `#865C35` | Warning and moderate confidence |
| Error | `#A54D45` | Actual failure only |

Text colors meet 4.5:1 on the canvas and sheet; the action color exceeds 4.5:1 with white text. Scientific channels retain their distinct semantic hues. Labels and shapes accompany color so confidence, status and evidence class never depend on hue alone.

## Voice and typography

Use a humanist sans stack (`Trebuchet MS`, `Segoe UI`, Arial) for reading and controls, Palatino/Georgia for short editorial headlines, and monospace for accessions, values and provenance. This is the interpretation of the request for “phonetics for writing”: natural, speakable phrasing and a readable cadence rather than dense jargon or invented scientific claims. Questions lead method discovery; specific inputs, outputs and limits follow.

Examples: “What does this sequencing run actually support?” and “Similarity alone does not establish function.” Keep measured zero, missing data, pending work, failure and an unavailable service distinct.

## Layout and behavior

- The landing opens with an editorial, question-led hero and a conceptual molecular illustration (labelled as illustration, not analysis data), followed by “Begin with a better question”, “Follow the molecular story”, “See how the answer was made”, and a research-methods section. Direct links open the workspace, the guided wizard, the NGS analysis, and the full method catalog.
- The workspace shell provides a recognizable page title, persistent navigation and a clear new-analysis action. The mobile drawer closes on Escape, backdrop activation or navigation.
- The catalog supports field filters and text search with a real empty state. The dashboard prioritizes starting points and real recent jobs; usage and counts come from the backend.
- Responsive columns stack without hiding the route to a method. Cards are selected by content and behavior, not a uniform three-column template.

## Motion

Scroll-linked molecular motion on the landing page is explicitly opt-in/accessible rather than forced. Entrance motion establishes hierarchy. Method switching and filtered results crossfade over 200–300ms; navigation and hover respond in 120–420ms. Page transitions use a short fade and vertical offset. Motion does not imply scientific progress or create fake live status. No persistent decorative loop is required. `prefers-reduced-motion` removes spatial movement and keeps states legible.

## Scientific integrity

Do not invent hits, affinities, variant counts, job records or confidence. Exploratory NGS preview, production planning and external execution are separate. The hosted MD workflow is implicit-solvent OpenMM. AI grounding checks compare explanations to recorded evidence; they do not independently validate biology. The frontend renders backend-emitted values and states with provenance where available.

## Implementation and review

Design tokens: `bioai-platform/frontend/src/app/globals.css`; experience layout and interaction: `src/app/experience.css`; Tailwind aliases: `tailwind.config.ts`. Legacy token names remain for existing workflows while mapping to the new palette. Review keyboard access, focus, semantic labels, responsive overflow, status language, contrast and reduced motion. Playwright CLI is the browser check when Chrome is available.

## Design-polish pass (26 December 2026)

A 17-item design-polish checklist was audited against the code and the live
site; genuinely missing applicable items were implemented, the rest were
already done or not applicable. Sea-glass identity, scientific labelling and
the flat-card style are unchanged.

| # | Item | Audit result |
|---|---|---|
| 1 | Fewer alignment lines, consistent edges | Implemented: one `--page-gutter` token (20px / 32px ≥640px) now drives landing nav/sections/footer and the dashboard header/main, which previously repeated `px-5 sm:px-8` per surface. Content max-widths still vary by page type (reading vs data) by design. |
| 2 | Meta tags + social preview image | Implemented: `opengraph-image.tsx` / `twitter-image.tsx` generate a 1200×630 sea-glass preview card (previously `og:image` was absent and `/opengraph-image` 404'd live); viewport export adds `theme-color #f7f8f5` and light colour scheme. Per-page titles/descriptions/OG already existed. |
| 3 | Motion ≥24fps, smooth | Improved, not fps-measured: padding/gap-animated hovers removed (layout thrash), job/sequencing progress fills animate `scaleX` instead of width. Sidebar collapse still animates width (content must reflow). Reduced-motion handling already existed. |
| 4 | All neutral shades, same hue | Implemented: Tailwind `gray-*` scale remapped to sea-glass-tinted neutrals (~160°) so legacy components cannot introduce blue/neutral-cast surfaces. Scientific data-channel colours keep their semantic hues. |
| 5 | Buttons on one line, no wrap-break | Implemented: `white-space: nowrap` on all button classes (`.btn-*`, `.bn-button`, shell action, segments, result tabs, scientific chips); button icons `flex: none`. |
| 6 | Eased gradients, no hard fade line | Implemented: multi-stop eased fade mask on the scrollable results tab strip, eased mid-stops on data bars, multi-stop sea-glass spotlight falloff in TiltCard. The slider fill keeps a hard edge — it is a value fill, not a fade. |
| 7 | Slashed/dotted zero in code/mono | Implemented: `tabular-nums slashed-zero` + `"zero" 1` on `code/pre/kbd/samp/.font-mono` (previously only one scientific surface had it), so 0/O in accessions cannot be confused. |
| 8 | Overlapping avatars fade as a group | Not applicable: no avatar stack exists (single account avatar in Settings). No unused CSS added. |
| 9 | Highlights/active states stick out, no layout shift | Implemented: active nav/method/job rows use inset accent bars; selected method and hovered job row no longer change padding; result-tab active state defined (was missing); active segment gains an inset underline. |
| 10 | Use design-system tokens | Improved: exact-value hex literals in the CSS layers replaced with the existing tokens (`--glass-bg`, `--data-card-border`, accent vars, …); `--page-gutter`, `--fade-eased-x`, `--shadow-tint` added. Chart/data hex colours in components remain (data channels, not surfaces). |
| 11 | Keep visible focus ring | Strengthened: global `:focus-visible` ring already existed but `outline-none` inputs relied on border change only; `:root :focus-visible` now guarantees the ring wins everywhere. |
| 12 | Nothing scrolls sideways | Already done (`overflow-x: clip` on html/body, mobile-overflow hardening 2026-12-22); added internal scroll for `pre`, `table` max-width and break-word on cards. |
| 13 | No thin small text | Implemented floor: `text-[10px]` renders 11.5px and `text-[11px]` renders 12px (379 usages), badge 0.68rem→0.75rem, decorative mono labels raised to ≥0.72rem. No thin font weights were in use. |
| 14 | Urgency/status in words, not colour alone | Already done: job states render Done/Failed/Running words, dashboard status dot sits beside its label, confidence/status carry text labels (see Palette). No colour-only status found. |
| 15 | Full screens in `svh`, not `dvh`/`vh` | Implemented: all `100dvh`/`min-h-screen`/`h-screen` and remaining `vh` heights converted to `svh` (app shell, auth, landing, shared, report, viewers) so mobile browser chrome cannot resize full screens mid-scroll. |
| 16 | Tint shadows on coloured surfaces | Implemented for floating surfaces: Tailwind `shadow-sm…2xl` (menus/modals/dialogs) now cast sea-glass-ink-tinted shadows. Cards remain flat (`--shadow-*` = none) by identity. |
| 17 | Hanging quote marks | Base style added (`hanging-punctuation` + fallback indent on `blockquote`); no testimonial/pull-quote surface exists yet, so nothing visibly changes today. |
