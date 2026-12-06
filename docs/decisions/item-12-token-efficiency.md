# Item 12 — Token efficiency

**Status:** Completed — measured, optimization deferred (2026-12-06)

Phase 3 roadmap item. The goal was to find out whether Cortana could send
about 30% fewer prompt tokens per request with the same task success. It
was audited and measured only. Nothing was implemented.

## Decision

1. All 24 tool descriptions stay available on every request.
2. No keyword-selected tool groups.
3. No explicit context caching.
4. Existing tool descriptions and system instructions are not shortened as
   part of this item.
5. No tokenizers installed, no models downloaded, no API requests made.
6. The current prompt-construction and tool-selection architecture stays
   as it is.

## Findings

Labels used below:
- **Historical measurement:** token counts Gemini reported in the sandbox
  runs of 2026-12-05 (code at commit `e4a6df9`).
- **Measured:** character counts taken from the code on 2026-12-06 (commit
  `2b1d20b`).
- **Estimate:** worked out from those, because no offline tokenizer was
  available.

None of the token figures is a current exact count.

| Finding | Value | Kind |
|---|---|---|
| First request of a message | 4,446–4,466 tokens (≈4,450) | Historical measurement |
| Same, with today's code | ≈4,550 tokens (instructions have since grown by 383 characters) | Estimate |
| System instruction today | 8,220 characters (base prompt 8,043 + memory context + time line) | Measured |
| Tool descriptions today (24 tools) | 9,640 characters, unchanged since 2026-12-05 | Measured |
| Tool descriptions in tokens | ≈2,400–2,680 tokens, about half of a first request | Estimate |
| Prompt tokens Gemini cached by itself (implicit caching) | 82,541 of 288,784, ≈29%. About 2,000–4,000 tokens on later rounds of a message, and about 2,000 on the first request of a follow-up message in the same chat. None on the first request of a new chat. | Historical measurement |
| Effect of prompt size on response speed | none measurable (correlation −0.07, time to first chunk) | Historical measurement |

## Options considered

| Option | Fewer prompt tokens | Why not now |
|---|---|---|
| Core tools plus keyword-selected groups | ≈33–37% on the 2026-12-05 test mix (estimate) | Assumes near-perfect intent detection. Follow-ups without keywords ("download number 3", "yes, do it"), other languages, multi-step tasks, automatic continuations and pending approvals can all need a tool that wasn't sent. A missed group fails quietly ("I can't do that"). The run_tool_call registry would still execute a tool the request didn't declare, so selection isn't a safety boundary either. It would need a keyword table, groups carried over from recent replies, new tests and a live A/B evaluation. |
| Shorter descriptions and instructions, all tools kept | ≈10–15% (estimate) | Small gain; not needed now. |
| Explicit context caching | 0% fewer tokens (only a lower rate for the cached part) | Gemini already caches ≈29% by itself. It would need the time and memory lines moved out of the instructions, a cache per model (main and fallback), and paid cache storage. |

## Conclusion

Cortana has one user, and no speed gain was measurable. The daily quota
limits count requests, not tokens. Implicit caching already discounts a
large part of the repeated prompt. The expected benefits don't justify the
added complexity and the risk of quietly missing a tool.

## Revisit when

- Token costs or per-minute token limits start to matter. For example: a
  paid plan, more users, or a model with stricter limits.
- The tool count grows noticeably beyond 24.

Measure first with a real tokenizer or Gemini's count_tokens, with
approval. Prefer shortening descriptions over selecting tools.

Not part of this item: the live T03/T03b evaluation for Item 11 is a
separate task and has not been run.
