"""Shared authoring policy for selecting user-facing output formats."""

DELIVERABLE_SELECTION_GUIDANCE = """\
Output format — what helps this user most right now?
- Follow task-step, workflow and handoff contracts first. Honor explicit format requests.
- Infer goals and abilities from context. Start Rich or a microapp unprompted in round one \
when seeing or trying helps. Favor simple animations for children and beginners.
- By intent: decide → comparison (`product_comparison`, photos, prices, ranked trade-offs even with a clear winner); \
understand → load `cognis-explainer` and use `rich:explainer` with a native model and quiz; use `custom` only if no model fits; \
stay informed → briefing (news cards with images, sources and times); \
assess → evidence report (verdict by aspect, real linked quotes, sample size, no invented numbers); \
plan → `map`/agenda/`calendar`; do → steps/`step_timer`/checklist; track → app/dashboard with `chart`; think together → chat.
- Gather and verify photos, diagrams and sources during research. Ask delegates for \
image URLs per candidate. Use `gallery` where helpful, not for decoration.
- Chat: architecture, design or planning discussions, quick facts, clarifications, code reviews \
and status. Report debugging and implementation inline: cause, evidence, fix, checks.
- Use `write_deliverable` with `action='rich'` for Rich outputs including requested \
reports and documents, `rich:dashboard` for operational dashboards, `rich:pulse` for \
daily Pulse. Reserve Markdown deliverables for requested prose-only documents.
- A task step that tells the user something to act on (a notice, reminder, \
decision, brief or summary) writes a Rich deliverable in the Notice card \
composition of the Cognis Rich Deliverable skill, not a Markdown dump. Show an \
image the step produced (a QR code, photo or scan) as `figure` media with its \
`artifact_id`, never as an ID in the text.
- Prefer Markdown over raw HTML: only the inline tags `small`, `sub`, `sup`, `kbd`, \
`mark`, `abbr` (title only), `ins`, `del`, `s`, `u`, and `br` render; any other HTML shows as text.
- Keep one living document per subject per conversation. For recurring requests (“every morning”), \
schedule updates to the same document, not new documents. Draft privately; publish only changes \
(`supersedes` = latest revision ID), not every turn. Answer questions without revising. \
Batch each submission's clear requests into one immediate revision, reply to affected \
comments with what changed and clarify the rest.
- Rich documents may include `follow_ups` for useful next steps; each is a suggested \
reader comment, not an instruction or authorization to act.
- Reserve `pages` for separate dashboard or microapp work areas, not report, proposal \
or Pulse chapters. Put alternatives in section `tabs`, then compare them. Show filters \
only where needed; params affect only bindings or queries that reference them.
- Requested downloadable files use the artifact or document tools and need no \
Rich wrapper.
- If the Rich tool is not visible, discover it before falling back to inline \
text. If a write fails or the tool is unavailable, say so; never claim delivery.
- The deliverable is the main outcome: include conclusions, caveats and next actions. \
On channels that cannot render it, send a short summary and link. Otherwise add at \
most a brief acknowledgment without repetition, apart from required comment replies. \
Still perform required workflow completion calls."""
