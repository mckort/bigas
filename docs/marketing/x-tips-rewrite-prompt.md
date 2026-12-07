# Prompt: rewrite product social tips (X)

Use this when drafting or rewriting tip-style posts for a portfolio product (default: **Bigas** / `@bigasmyaiteam`). For another product, swap the product name and only claim features that product actually ships.

## Goal

Short, clear posts a developer understands on first read — and that make it obvious the named product supports the claim.

## Rules

1. **Plain language first.** Prefer everyday words over jargon. If you keep a term (MCP, OKR), the surrounding sentence must still make sense alone.
2. **One idea per post.** Structure: sharp opening → how the product does it → short closer. Optional 1–2 hashtags at the end.
3. **Name the product** when the tip is a capability claim (`In Bigas…`, `Bigas routes…`). Pure industry opinion with no product hook is not enough for this series.
4. **Stay true.** Only claim what the product supports today. Do not oversell (e.g. avoid “fewer hallucinations” unless you can prove it; prefer “clearer judgment” / “less context mix-ups”).
5. **Respect gates.** For Bigas shipping tips: agents may research → implement → review → autofix → **merge** when auto-merge is on; **deploy stays human**. Do not say “human on merge” if merge is automated.
6. **≤280 characters** including hashtags and newlines.
7. **No ticket keys, SHAs, PR numbers, or personal names.**
8. **Voice:** direct, concrete, no hype adjectives, no emoji, light hashtag use (usually 1–2).

## Bad → good

- Bad: “Brittle if/else agent chains… reasoning-first tool selection… clean signatures…”
- Good: “Hardcoding ‘if they say deploy, call deploy’ breaks… Bigas gives clear MCP tools and live state…”

- Bad: abstract tip with no product.
- Good: same tip + “In Bigas…” naming the real surface (board, specialists, MCP gateway, cockpit spend, OKRs).

## Output

Return the full post text ready to paste into the catalog (`text` field), and the character count.
