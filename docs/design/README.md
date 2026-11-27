# PCA design: start here

**Status, 2026-11-27.** These files came out of a design discussion held in a side session of SK's résumé work. **Adopted the same day:** `PLAN.md` now builds these layers (phases 3–7 rewritten), and `DECISIONS.md` records the decisions below as S9–S13, with the open ones as R1–R4, H1 and TR4. Nothing here is built unless a file says so.

## What is in this folder

| File | What it holds |
|---|---|
| [infrastructure-notes.md](infrastructure-notes.md) | **The main design notes:** the infrastructure that doesn't depend on the model, in sections 0-14 |
| [market-ranking-2026-11-27.md](market-ranking-2026-11-27.md) | Why PCA was ranked first of the three successor projects, with sources |
| [research-small-code-models-2026-11-13.md](research-small-code-models-2026-11-13.md) | Market research on small code models, autocomplete and post-training tools, with sources. Written for ULTRON's retarget |
| `commit-message.txt` | A ready commit message for these files. **Not part of the commit itself** |

## Decisions so far (SK's)

1. **The model-independent infrastructure comes first.** Code orchestrates, and the model only answers narrow questions that code can check. The goal is that PCA beats the open-source tools with any model plugged in. (Notes, sections 0-1.)
2. **Word meaning gets one small model call.** It picks which of the project's things a word refers to in this sentence, from candidates the index supplies, and does nothing else. (Section 5.)
3. **Local models join AI Workspace's model list.** That is a change to AI Workspace, recorded here for context. (Section 14.)
4. **PCA and AI Workspace are developed separately,** and integration is deferred. To keep a later integration cheap, every engine function stays callable through a CLI that takes JSON in and gives JSON out. (Section 14.)

## Open decisions, in the order they come up

1. **Requirement types, the next step** (section 11) — `DECISIONS.md` **R1**.
   - First answer: does the draft list match the requests SK would actually give PCA? Is there a type to add or drop?
   - Then, for each type, define its required slots, the check for each slot, its task-graph template, and which of its steps are pure code.
2. **When PCA changes the repo** (section 13, item 2) — **R2**. Once per task is recommended: nodes are applied inside PCA's scratch copy, and the repo changes only when the whole task passes. The alternative is after every node.
3. ~~How the notes reshape the phases in `PLAN.md`, and decisions B1 and B2.~~ **Done 2026-11-27:** `PLAN.md` phases 3–7, and B1/B2 updated in `DECISIONS.md`.
4. The glossary's storage format, and which language comes after Python — **R3** and **R4**.
5. **Facts to verify before quoting anything publicly** (section 11).

## How SK wants a project framed

Lead with these, in this order:
1. the market product it is based on;
2. the open-source rivals, with star counts and a date;
3. what it outputs, shown as a concrete example;
4. where it wins, and how that is measured;
5. the résumé line each milestone earns, with numbers left blank until measured.

## How to pick up

1. Open a session in this repo, and have it read this file and `infrastructure-notes.md` first.
2. Answer open decision 1 (requirement types).

## Git

Superseded 2026-11-27: these notes are committed together with the plan changes that adopt them
(`PLAN.md`, `DECISIONS.md`, `README.md`), as one commit separate from the phase 2.4 code. The
handover in the session that adopted them lists the exact files. `commit-message.txt` is kept only
as the original draft.

## Material for the other two projects (not PCA)

The research for Fraud Engine and DS Agent stays in the side-session notes folder: `~/Library/Application Support/Claude/side-session-notes/local_2698c543-7e15-4fc0-a75e-18a86445d734/`. It holds `research-fraud.md`, `research-automl.md` and `project-descriptions.md`.
