# Prompt: rewrite product social tips (X)

Use this when drafting or rewriting tip-style posts for a portfolio product (default: **Bigas** / `@bigasmyaiteam`). For another product, swap the product name and only claim features that product actually ships.

For **product-update** posts (e.g. VFA / `@vcfieldassistan`), use the **Product updates** section below — not the tip-style problem→product hook.

## Goal

Short, clear posts a developer or investor understands on first read — and that make it obvious the named product supports the claim.

## Shared rules

1. **Plain language first.** Prefer everyday words over jargon. If you keep a term (MCP, OKR, DD), the surrounding sentence must still make sense alone.
2. **One idea per post.**
3. **Name the product** when the tip is a capability claim.
4. **Stay true.** Only claim what the product supports today. Do not oversell.
5. **≤280 characters** including hashtags, URL, and newlines.
6. **No ticket keys, SHAs, PR numbers, or personal names.**
7. **No em-dashes (—) or en-dashes (–).** Prefer a comma, period, colon, or a short new sentence.
8. **Voice:** direct, concrete, no hype adjectives, no emoji, light hashtag use (usually 0–2).

---

## Tip series (Bigas / industry tips)

Structure: sharp opening → how the product does it → short closer. Optional 1–2 hashtags at the end.

Respect gates for Bigas shipping tips: agents may research → implement → review → autofix → **merge** when auto-merge is on; **deploy stays human**. Do not say “human on merge” if merge is automated.

### Bad → good (tips)

- Bad: “Brittle if/else agent chains… reasoning-first tool selection… clean signatures…”
- Good: “Hardcoding ‘if they say deploy, call deploy’ breaks… Bigas gives clear MCP tools and live state…”

- Bad: abstract tip with no product.
- Good: same tip + “In Bigas…” naming the real surface (board, specialists, MCP gateway, cockpit spend, OKRs).

---

## Product updates (VFA / shipped features)

Use when announcing something that shipped. Goal: **describe the feature, simply and straight.**

**One post per feature.** Do not write variants of the same ship. A short series = one post for each distinct new capability.

Structure (always this shape):

1. **Lead:** `New on/under/in … in VC Field Assistant: <feature>.` — or `… now includes <Feature> by default.` Name the surface and the feature in the first line.
2. **Body:** one or two plain sentences — what it is / what sits next to what. No metaphor openers.
3. **Close:** `vcfieldassistant.com` plus optional 1–2 hashtags.

### Canonical examples

```
New on the deal memo in VC Field Assistant: AI deal thoughts.

A lean take and ranked reasons beside your team's call. Separate from the recommendation. Not advice.

vcfieldassistant.com #InvestmentCommittee #VentureCapital
```

```
Living analysis in VC Field Assistant now includes Positioning by default.

Category, differentiation, and why the company wins, next to thesis, market, and competition.

vcfieldassistant.com #Positioning #VC
```

### Do

- Name the surface: living analysis, deal memo, DD checklist, investment thesis.
- Say what changed in ordinary words.
- Keep the product name once, in the lead line.

### Don’t

- Clever openers that delay the feature (“Your thesis ages…”, “Most diligence notes bury…”, “Before IC, stress-test…”).
- Three angles on the same feature.
- Vague benefit lines without saying what shipped.
- Hype (“game-changing”, “finally”, “unlock”).

### Bad → good (product updates)

- Bad: “Your thesis ages. The open questions shouldn't vanish into Slack…”
- Good: “New under the investment thesis in VC Field Assistant: key questions. Open diligence questions sit beside the thesis, with answers when you have them. Sync open ones into the DD checklist. vcfieldassistant.com”

---

## Output

Return the full post text ready to paste into the catalog (`text` field), and the character count.
