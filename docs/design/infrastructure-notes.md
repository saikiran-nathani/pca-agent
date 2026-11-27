# PCA infrastructure notes: the model-independent layer

**Status:** discussion notes, 2026-11-27. **Adopted the same day:** `PLAN.md` was rewritten around these layers and `DECISIONS.md` records S9–S13 as settled and R1–R4, H1 and TR4 as open. Nothing new is built unless it says so; the build order and hours live in `PLAN.md`, not here.

**Numbers marked *illustrative*** come from a made-up example repo and are estimates. Real numbers come from the measurements in section 9.

---

## 0. Where this came from

On 2026-11-27, PCA was recommended as the main project of the three successor projects. That ranking is not yet agreed. SK then set the direction in these words:

1. *"I'm talking about the infrastructure that is not dependent or related to model performance, the infrastructure of everything else."*
2. *"There is limit to how many tasks or how big of task or how long does the task take to complete … even if I breakdown that complex task and divide the work among the models, that leaves out the orchestrator problem. The model need to handle the orchestration also."*
3. *"Making it competitive means the ability to do or comprehend tasks and project flexibility should be better than the open-source with limited resources. I believe the changes should happen from the architecture."*
4. *"If I know that, I'll make the optimization. Later, the model connected to it doesn't matter, our product will always be efficient than the open-source tools. With frontier models, the infrastructure will optimize its usage efficiently."*
5. On intent: *"The identifiers need something that knows the intent like a small model call that can understand what that word mean in that sentence and nothing else."*

---

## 1. The core idea: take orchestration away from the model

**What the open-source agents do.** In Cline, goose and OpenHands, **the model is the orchestrator**:
- it reads the conversation;
- it picks the next tool every turn;
- it decides when the work is done.

The hardest job, choosing what to do next over many turns as the context keeps growing, goes to the model. That is why they need frontier models. It is also why splitting work across small models still leaves the orchestration problem.

**PCA inverts this.** Code is the main program, and the model is one function the code calls. Code decides what happens next from signals it computes itself: test results, type errors, and which code a failing test runs. The model only gets narrow questions whose answers can be checked.

**Precedent.** Agentless (2024) replaced the agent loop with a fixed pipeline: find the bug, write a fix, test the fix. It matched the agent frameworks of its time on SWE-bench Lite at lower cost. *Check the exact figures before quoting them.*

**What the infrastructure can promise**
- **It can promise** less waste of the model's work: tokens, calls, time, failed edits and unsafe actions. That holds for any model.
- **It cannot promise** that a weak model solves a task beyond it.
- **The savings show up differently by model.** With a small model, tasks that were impossible become possible. With a frontier model, the savings show up as lower cost and faster runs.

**The one setting that depends on the model: step size.** A frontier model can take bigger steps than a 1.5B. Always splitting work finely would waste a frontier model's calls. The scheduler should therefore adapt: bigger steps after successes, smaller steps after failures.

**The product rule.** PCA only does tasks it can verify. If no test exists, the first node writes one and SK approves it.

---

## 2. The seven layers

```
request
  │
  ▼
PLAN ───── reads ─────► UNDERSTAND   (project model: symbols, call graph, coverage, how to test)
  │                          ▲
  ▼                          │ updated after every change
RUN ─── one node at a time ─► CONTEXT ──► MODEL GATEWAY ──► answer
  ▲                                                          │
  └───── CHECK  (parse → types → lint → affected tests → full suite) ◄─┘
            │ pass
            ▼
       promote the node
ADAPTERS plug each language into UNDERSTAND and CHECK · a TRACE records every layer
```

| Layer | Its job | What the open-source tools do | The efficient design |
|---|---|---|---|
| **1. Understand** | Know the project | The model explores turn by turn with read, grep and list tools. Aider is the exception: it builds a repo map with tree-sitter, ranked like PageRank. | Code builds an index once: symbols, references, call and import graph, which tests run which lines, how to build and test. Only changed files are re-indexed. |
| **2. Context** | Decide what the model sees | Whole files and tool output pile into the transcript. When it fills, the usual fix is a model-written summary, which costs more calls and can drop details. | For each question, code picks spans by structure (traceback frames, coverage, callers and callees) under a fixed token budget, in a stable order. |
| **3. Plan** | Break the task down | The model writes a plan in prose and keeps it in its head. | A graph of small nodes built from structure, with dependencies such as "change the callee before its callers". |
| **4. Run** | Decide what happens next, and remember progress | One conversation. The model picks every action, and progress lives in the transcript. | A state machine over the graph: a budget per node, independent nodes run in parallel, escalation, and an append-only journal so a killed run resumes. |
| **5. Check** | Decide what is done, and apply it safely | The model runs tests in your terminal and judges the output itself. OpenHands is the exception: it sandboxes in Docker. | Cheapest checks first, running only the tests that cover the changed lines. Results are cached by content hash. A tamper guard runs, and edits are staged and promoted atomically. |
| **6. Model gateway** | The only place the model is touched | A long system prompt plus tool definitions on every turn, with the whole transcript re-sent. | One interface for any backend, a stable prefix so caches hit, only the changes sent on a retry, grammar-forced answers, an answer cache and token accounting. |
| **7. Adapters** | Fit any project | Language-agnostic, because the model does all the understanding. | Per language: a tree-sitter grammar, a language server, a test runner and a coverage tool, with the project type and test command detected automatically. |

| Layer | How to measure it with no model | PCA today (from `results/`, checked 2026-11-27) |
|---|---|---|
| 1 | Index build time, update time after one edit, query time | Partial. tree-sitter spans exist, but there is no index, graph or coverage map. |
| 2 | **Context recall at budget:** how often the lines the real fix changed are inside the context, and at what token cost | `spans.py` seeds from the node ID and traceback frames, expands to callees, packs to a budget and lists every dropped span with its reason. It was measured at 2.7 bytes per token: 239 spans checked, none over budget (`results/05`). |
| 3 | **Site recall:** how many of the real fix's edit sites become nodes | None yet. There is one repair task only. |
| 4 | Tasks per hour with a fake model of fixed speed; work lost after a random kill (target 0) | On-disk atomic state, with resume tested by killing a run. One node type (`results/06`). |
| 5 | Seconds per check; test runs avoided; tests wrongly skipped, checked against the full suite (target 0); exploits accepted (target 0) | The sandbox reads the score from a report file, never from the exit code. It has 23 inherited adversarial cases, and a 10-case exploit corpus that scores zero 25/25 in both modes, plus one measured residual (`results/01-03`). Promotion checks pre-image hashes, re-verifies, and reverts on failure (`results/07`). |
| 6 | Prompt tokens per call, the share served from cache, format failures | `client.py` checks the fill-in-the-middle format and stop rule for each model and cuts suffix echoes (`results/04`). |
| 7 | The share of new repos that work with zero setup | Python only. |

---

## 3. How SK's three limits are handled

- **How many tasks.**
  - A queue, parallel sandboxes and one shared model server.
  - The scheduler keeps within the Mac's RAM and the TUF's 4 GB.
- **How big a task.**
  - A big task becomes many small, checked nodes.
  - Each node's prompt stays under budget however large the task grows, because the node only gets its own spans.
- **How long a task.**
  - The graph is saved after every node, so a run can go overnight, survive being killed, and apply finished nodes as it goes.
- **Orchestration.**
  - The model never orchestrates.
  - This layer works the same whatever model is behind it.

---

## 4. Layer 1 in depth: model exploration against a code-built project model

**The worked example (illustrative)**
- **The requirement:** *"Lock a user's account for 15 minutes after 5 failed login attempts."*
- **The repo:** a small FastAPI app. It has two routes that check a password (`/auth/login` and `/tokens`), a `User` model, a settings file and a per-IP rate limiter.

**What a model-driven agent produces** (the style of Cline, goose and OpenHands)
```
→ list_files app/
→ search_files "login"            12 matches in 4 files
→ read_file app/routes/auth.py          180 lines
→ read_file app/services/auth.py        240 lines
→ read_file app/models/user.py           95 lines
→ read_file tests/test_auth.py          310 lines
"Login goes through AuthService.authenticate(). I'll add failed_attempts and
 locked_until to User, count InvalidCredentials, and reject while locked."
   ≈ 825 lines ≈ 11k tokens and 6 turns before the first edit
```
It never opened `routes/tokens.py`, which also checks passwords, so the lockout could be bypassed. It didn't see the existing rate limiter either, so it would build a second counter. Nothing in its process guarantees it finds either one. Its whole understanding is one paragraph of prose.

**What the code-built project model produces**
```
REQUIREMENT  "Lock a user's account for 15 minutes after 5 failed login attempts."

ANCHORS  (words → code, and the rule that found each)
  login           POST /auth/login → routes/auth.py:login()             route decorator
                  login() → services/auth.py:AuthService.authenticate()  call graph
  failed attempt  raise InvalidCredentials, services/auth.py:88          failure branch of the anchor
  account         models/user.py:User                                    type authenticate() returns
  15 minutes      config.py:12 SESSION_TTL_MINUTES                       pattern to copy
                  no lockout setting exists                              searched: lock, lockout, attempt

EVERY PATH INTO authenticate()                  (the call graph lists them all; nothing is sampled)
  routes/auth.py:login()          POST /auth/login
  routes/tokens.py:issue_token()  POST /tokens      ← second login path, must be locked too

DATA    User has no attempt counter or lock time     models/user.py:14-31
        newest migration: 0007_create_users.py → a new migration is needed
REUSE   middleware/ratelimit.py:RateLimiter          counts events in a time window (per IP)
TESTS   these lines are run by: test_auth.py::test_login_ok, ::test_login_wrong_password,
        test_tokens.py::test_issue_token

OPEN QUESTIONS  (drafted by one narrow model call, kept separate from the facts)
  1. Count failures per account, per IP, or both?
  2. Does a successful login reset the count?
  3. Should /tokens share the same lock?  (default: yes)

cost: 0 model tokens · under a second from the index · identical on every run
```

**The difference in interpretability**

| Property | Model explores | Code builds the report |
|---|---|---|
| Every claim has a source | Only what the model chooses to cite | All of them: a file, line and rule for each |
| Shows what isn't there | Rarely | Yes: "no lockout setting exists; searched: lock, lockout, attempt" |
| Covers every call path | Reads the files it happens to think of | Lists every caller. Dynamic calls are the gap, and runtime coverage fills part of it |
| Gives the same answer twice | No, exploration changes from run to run | Yes, byte for byte, so it can be unit-tested |
| Survives the session | Lost, or squeezed into a summary | Stored in the index and reused by every later task |
| Keeps facts apart from decisions | Mixed together in prose | Facts come from code, and open questions go to SK |

**How to measure the difference (no model has to solve anything)**
1. Take 20 merged pull requests from real repos, each with a linked issue. The issue text is the requirement, and the PR's diff is the answer key.
2. Score each approach on three things:
   - Did its understanding include every file the real PR changed?
   - Does it give the same answer on three runs?
   - How many tokens did it spend?

---

## 5. Intent and vocabulary: a narrow call for word meaning

**The problem SK raised.** The same word means different things depending on how the sentence is built. Identifier matching alone can't tell the meanings apart.

**The refinement.** Don't ask the model what a word means in English. Ask it **which of this project's things the word points to, in this sentence**, and give it a short list of candidates. The answer becomes one pick from a few options, which code can check.

| Sentence | What the word means here | What it points to in the repo |
|---|---|---|
| "**Lock** a user's account for 15 minutes after 5 failed logins" | Stop an account logging in, for a while | Nothing yet, so a new field: `User.locked_until` |
| "**Lock** the cache while it rebuilds, so two workers don't both rebuild it" | Let only one worker in at a time | `utils/locks.py:redis_lock()` |
| "**Lock** dependency versions before the release" | Pin exact versions | `uv.lock` (a file, not a code symbol) |
| "Show the **account** balance on the dashboard" | A billing account | `billing/models.py:Account` |
| "Take failed logins into **account** when scoring risk" | Not a thing at all: the phrase means "consider" | Nothing to look up |

**Three kinds of ambiguity, each with a different resolver**

| Kind | Example | Who resolves it |
|---|---|---|
| **Word sense** | lock = disable access, not a mutex | One small model call |
| **Reference** | "account" = `User`, not `billing.Account` | One small call that picks from candidates code supplies |
| **Missing information** | Count failures per account or per IP? | **SK, never a guess.** Code spots the gap |

No model can recover information the sentence never contained. So the system has to notice the gap and ask, instead of letting a model fill it silently.

**The resolver, step by step (illustrative)**
```
STEP 1 · FRAME    one small call; the answer is forced into a fixed schema      ~250 tokens in, ~80 out
  type:     limit-or-lock         (picked from a fixed list of requirement types)
  action:   "lock"                object:   "a user's account"
  trigger:  "failed login attempts"
  count:    "5"                   duration: "15 minutes"
  counted per:  (not stated)      resets on success:  (not stated)     exceptions: (none stated)
  code check: every value is copied word for word from the sentence ✓
  code check: required slots of a limit-or-lock that are empty → 2 questions for SK

STEP 2 · CANDIDATES    code only, from the index
  object "a user's account"  → [1] models/user.py:User          registered user; email, password_hash
                               [2] billing/models.py:Account     customer billing account; balance
                               [3] NEW
  action "lock" on it        → [1] User.is_active                False disables login permanently
                               [2] middleware/ratelimit.py:RateLimiter   per-IP request throttle
                               [3] utils/locks.py:redis_lock()   one worker at a time
                               [4] NEW

STEP 3 · PICK    one tiny call per slot; the answer is forced to one option; asked 5 times   ~350 in, 1 out
  object → [1] User        5 of 5 agree
  action → [4] NEW         4 of 5 agree   (1 vote for is_active, the permanent switch)

STEP 4 · STRUCTURE CHECK    code
  User is what authenticate() returns, and failed logins raise inside authenticate() ✓ connected
  billing.Account can't be reached from any login path ✓ rejecting it fits
  → accepted, and saved to the project glossary: "account (login context) → User"
```

**Where the candidates in step 2 come from**
- **Identifiers split into words:** `failed_attempts` becomes "failed attempts".
- **Text written by people:** docstrings, test names (`test_login_wrong_password` is almost English), route paths, error and log messages, config keys, column names and commit messages.
- **Search:** SQLite's built-in BM25 full-text search ranks all of the above.
- **Structure:** candidates connected to slots that are already resolved rank higher.
- **Vocabulary fallback:** if the repo uses different words (`Member` instead of account), one optional tiny call suggests identifier words. Code keeps only the suggestions that match something real.

**Why "only that, and nothing else" works**
- **The call sees almost nothing:** one sentence, one slot, and at most 8 one-line candidates. It never sees the codebase, never plans and never writes code, and its possible answers are a handful of IDs. Small models can pick from a short list; open-ended understanding is beyond them.
- **Every answer is checked three ways.** Values must be copied from the sentence. The 5 answers must mostly agree, or the backend's token probabilities are used when it offers them. The pick must fit the code's structure.
- **A failed check becomes a question.** SK gets a multiple-choice question, for example: *"By 'account', do you mean `User` (models/user.py) or `Account` (billing/models.py)?"*
- **The glossary means each meaning is resolved once.**
  - The next requirement that says "account" in a login context costs no calls.
  - Each entry is invalidated when its identifier changes.
  - SK can read and edit it, and add entries such as "in this repo, 'member' means `User`". It is the project's shared vocabulary, written down.
- **The cost:** about 1,000 tokens for the whole requirement in this example, against the model-driven agent's ~11k of exploration (*illustrative*). All four steps work the same with any model.

**How to measure it**
1. **Candidate recall, with no model:** is the right symbol in the list at all? If it isn't, no model can pick it, so this number belongs to the index.
2. **Pick accuracy and ask rate per model size (1.5B, 7B, 32B)** on a labelled set built from real PRs. The issue text is the requirement, and the symbols the PR touched are the answers.
3. **What the structure check catches:** the share of wrong picks it stops before they reach a plan.

**Limits**
- Negation ("don't lock admins") needs its own `exceptions` slot.
- "It" and "that endpoint" mean the frame call must see the whole requirement, not one sentence.
- Deciding between a new concept and an existing one is the hardest pick. It has to pass the structure check, or go to SK.

---

## 6. Layer 2 in depth: what the model sees

The lockout task is split into six steps:
1. write the acceptance tests;
2. add the fields, the migration and the settings;
3. reject a locked account;
4. count failures;
5. reset the count on success;
6. lock `/tokens`.

This is everything the model gets for **step 3** (*illustrative*):

```
[A · stable prefix, cached across every step and retry]                     ~450 tokens
  PROJECT CARD   Python 3.12 · FastAPI · SQLAlchemy · pytest · alembic
                 house style: services raise domain exceptions; settings live in config.Settings
  ANSWER FORMAT  EDIT <span id> followed by the full new span   (enforced by a grammar)

[B · task card]                                                              ~150 tokens
  Requirement: lock an account for 15 minutes after 5 failed logins.
  This step (3 of 6): in authenticate(), reject a locked account before checking the password.
  Done when: tests/test_lockout.py::test_locked_account_rejected passes
  Already decided: count per account, a success resets it   (SK's answers to Q1 and Q2)

[C · the span to edit, full text]                                            ~520 tokens
  [span 3] services/auth.py:61-104   AuthService.authenticate()

[D · neighbours, signatures only]                                            ~260 tokens
  User: id, email, password_hash, is_active, failed_attempts: int, locked_until: datetime | None
  class AccountLocked(AuthError)                        added in step 2
  Settings.LOCKOUT_MINUTES = 15, Settings.LOCKOUT_THRESHOLD = 5
  def utcnow() -> datetime   app/clock.py:4   ← the project's clock, so tests can freeze time

[E · the acceptance test, full text]                                         ~240 tokens
[F · ledger, one line per earlier step]                                       ~80 tokens
  1 wrote tests/test_lockout.py: 3 tests, failing as expected
  2 added fields, migration 0008, AccountLocked, settings: schema check passed
                                                                     total ≈ 1,700 tokens
A retry adds only the diff that failed plus the new error (~200 tokens).
```

**The seven efficiency principles**
1. **Zoom levels.** Full text goes only where the edit happens (C) and to the test that defines done (E). Neighbours get signatures, and earlier steps get one line each. Tokens go where the decision is.
2. **The size stays flat.** Each step's package is rebuilt from the index, so step 30 costs the same as step 3. A rival's transcript grows every turn and is re-sent each time.
3. **The cache gets reused.** The stable prefix comes first. llama.cpp reuses its key-value cache locally, and API providers bill it as cached input; Anthropic bills cached input at a tenth of the normal price.
4. **There is nothing to discover.** The clock helper, the exception and the settings are already in front of the model. It can't spend turns finding them or invent an API that doesn't exist.
5. **Decisions are stated.** SK's answers are written in, so the model can't reopen them.
6. **Failures can be traced.** Every block records why it is there. When a step fails, you can tell whether the context was missing something (an infrastructure bug to fix) or the model got it wrong.
7. **The package fits the model.** For the 1.5B, the same package shrinks to about 1,000 tokens: only the test's asserts, and only the signatures the span calls. For a model with a 32k context, it grows to include the callers' full bodies.

**Rough totals (*illustrative*)**
- The rival passes about 11k tokens before its first edit, then re-sends them and everything added since on every later turn.
- PCA uses about 1,700 tokens a step: around 12k across all six steps including retries, with about 450 of each call cached.
- On local hardware, the wait before the first output token grows with prompt length. A tenfold shorter prompt cuts that wait by roughly the same factor.
- The logging proxy (section 9) turns these estimates into measured numbers.

---

## 7. What kind of system this is

**In one sentence:** in agent tools, the model is the main program and code is its toolbox. PCA reverses that: code is the main program, and the model is one function it calls. PCA is built like a compiler and a build system, not like a chat.

| Part | Kind of system | Well-known example | Python building blocks |
|---|---|---|---|
| Understand | An **incremental code-intelligence index** (static plus runtime analysis) that recomputes only what a change affects | Language servers; rust-analyzer's incremental query engine | tree-sitter, Jedi, coverage.py with per-test contexts (`--cov-context=test`), SQLite with FTS5 full-text search |
| Context | **Retrieval at zoom levels, with a budget packer** | Aider's repo map; search-engine snippets | The index plus a packer (`spans.py` already does the budgeting) |
| Plan and Run | A **build system**: a graph of tasks, results cached by content hash, independent tasks in parallel | Make, Bazel | `graphlib.TopologicalSorter` from the standard library, `hashlib` |
| Durability | An **event-sourced workflow engine**: an append-only journal, where state is the replay of events | Temporal | A SQLite table in WAL mode |
| Check | A **CI pipeline**: cheapest gates first, stop at the first failure, results cached by hash | pre-commit, GitHub Actions | tree-sitter parse, pyright, ruff, pytest running only the affected tests (picked from coverage), the sandbox |
| Model gateway and adapters | **Ports and adapters**: the core never knows which model or language is plugged in | Database drivers; the language server protocol itself | One interface with Ollama, llama.cpp, MLX and API backends |

**What it costs**
- Far more ordinary code to write and test, all of it testable without a model.
- An adapter for each language.
- Static analysis has gaps in dynamic Python, which runtime coverage only partly fills.

---

## 8. Where the infrastructure saves money with a frontier model
- **A stable prefix:** providers bill cached input at a fraction of the normal price. In a long agent run, most input is repeated, so this saving dominates.
- **No "what should I do next" turns,** because code orchestrates.
- **Spans instead of whole files,** and only the changes sent on a retry.
- **A hard stop as soon as the checks pass,** so there are no "let me double-check" turns.
- **The answer cache and the adaptive step size** (section 1).

---

## 9. Measuring the infrastructure without the model

1. **An oracle model (the first code to build).** A fake model answers with the real fix whenever its context contains the lines the real fix changed, and answers wrong otherwise. Anything that still fails is the infrastructure's fault: wrong context, wasted calls, or slow checks. Every layer can be tuned with no GPU and no token cost, and the gains carry over to any model.
2. **Scoring against known fixes.** Layers 1, 2 and 3 are scored directly against real patches, using context recall at budget and site recall. Aider's repo map is the one rival component that can be scored the same way, at the same token budget.
3. **A logging proxy for the rivals.** It sits between Cline or goose and the same real model, and records tokens per call, how much of each prompt repeats, and how many answers fail the format.
4. **The labelled sets** come from real merged PRs with linked issues (sections 4 and 5).

---

## 10. Ideas parked from the earlier "how much better" discussion

These came up before SK moved the discussion to the infrastructure. They are kept here so they are not lost.

- **A model ladder:** try the small model first, and escalate to 7B or 32B only when the tests still fail. The tests make this safe, because you always know when the small model failed. This is the step-size idea applied to model choice. The headline metric would be "median time to a verified fix".
- **`pca verify` as an MCP tool:** goose is built around MCP and Cline supports it. Frontier-model agents also cheat tests (Anthropic documented `sys.exit(0)` and conftest patching), so any agent could call PCA's checker before it claims a fix is done.
- **A test-tampering guard:** flag any fix that deletes an assertion, adds a skip, or changes an expected value.
- **The head-to-head table** for M1 compares the rivals' loop with PCA's, using the same model at 1.5B, 7B and 32B. It reports tasks solved, tokens per solved task, the largest task completed (edit sites), and whether each survives a kill. The headline to aim for: *"PCA's architecture lets a 7B model finish what a standard agent loop needs 32B for."*

---

## 11. Next step and open items

**Next step:** requirement types and their slots. This is the fixed list that the frame call (section 5, step 1) picks from, with the slots each type requires. It decides which gaps code can catch and which questions SK gets asked. Each type also carries a task-graph template for the planner (layer 3).

**First draft, not yet reviewed by SK**

| Type | Example request | Required slots (an empty one means code asks SK) |
|---|---|---|
| **fix-bug** | "Login returns 500 when the email has a plus sign" | where it shows · what happens now · what should happen |
| **change-behaviour** | "Sort search results newest first" | current behaviour · new behaviour · when it applies |
| **add-field** | "Store each user's timezone" | entity · field · type · value for existing rows |
| **add-entry-point** | "Add GET /orders/{id}/invoice" | kind (route, command or job) · name · inputs · outputs · who may call it |
| **limit-or-lock** | the lockout example | what is counted · counted per · threshold · window · what happens · how it resets · exceptions |
| **permission-rule** | "Only admins can delete projects" | who · action · resource · what happens when denied |
| **validation-rule** | "Reject passwords under 12 characters" | input · rule · where it is checked · error shown |
| **rename-or-move** | "Rename `UserService` to `AccountService`" | what · new name or place · keep an alias? |
| **config-flag** | "Make the lockout time configurable" | name · default · where it is read |
| **general** (fallback) | anything else | the spec, written as tests first and approved by SK |

Each type also carries three things:
1. **A check for each slot.** An entity must resolve in the index or be marked new, a number must parse, and a duration needs a unit.
2. **A task-graph template.** For limit-or-lock: tests, then data, then the check, then counting, then the reset, then every entry point.
3. **The types it includes.** For example, limit-or-lock includes add-field and config-flag.

Section 13, item 5 adds that each type should also declare which of its steps are pure code.

**How to validate the list:** sort about 100 real issues that have merged PRs into these types. The share that fits a core type is the number to watch.

**Open items**
- How these layers reshape the phases in `PLAN.md`, and decisions B1 and B2 in `DECISIONS.md`.
- The glossary's storage format, and how SK edits it.
- Which language comes after Python.

**To verify before quoting anywhere public**
- Agentless's exact results and costs.
- How each rival actually manages context when the transcript fills.
- Every *illustrative* number in this file.

---

## 12. Efficiency audit: is every choice cheaper than letting the model do it?

Added 2026-11-27, at SK's request.

**Short answer: most choices are cheaper at run time, but none is free.** Each one moves some cost somewhere else: into setup time, CPU time, wall-clock time or engineering time. Four choices can cost more than the model approach unless they adapt. They are marked **Depends** below.

| # | Choice | Cheaper than the model? | Hidden cost | Fix |
|---|---|---|---|---|
| 1 | Code builds the index (layer 1) | **Yes, per query** (0 tokens) | The first build. A full test run with coverage can take minutes to hours on a big suite, and Jedi is slow on big repos. Static analysis misses dynamic Python. | Build lazily, starting from the anchors. Index in the background, cached by content hash. Collect coverage first for the tests near the anchors only. |
| 2 | Zoom-level context packing | **Yes, in tokens** | If the packer drops something needed, the failed attempt costs more than reading the file would have. | On a failure, widen the context before escalating the model. Track context recall. |
| 3 | Task compiler built from types | **Yes, when the request fits a type** | Novel tasks still need a model, or SK, to plan. The templates have to be designed and maintained. | The general fallback type: write the spec as tests first. |
| 4 | Scheduler and journal | **Yes** (no tokens, little CPU) | Nodes running in parallel can edit the same file. | Run nodes that touch the same file one after another (section 13). |
| 5 | The check chain | **Yes, compared with a model judging** | Wall time for tests and container starts. Flaky tests cause false failures and wasted retries. | Run only the affected tests, run the full suite once at the end, and detect flakes (section 13). |
| 6 | Stable prefix, changes only on retry | **Yes** | None found | — |
| 7 | Grammar-forced answers | **Yes, against format failures** | A little decoding overhead. A 2024 study found strict output formats can lower quality on reasoning-heavy answers. | Force the format only for short structured answers (IDs, frames, EDIT headers), never for the reasoning or the code body. |
| 8 | Asking 5 times and voting | **Depends** | Five times the output. Cheap with a cached prefix and 1-token answers, but it multiplies calls on an API. | Use token probabilities when the backend offers them. One sample for strong models. Vote only when an answer is close. |
| 9 | Narrow steps | **Depends** | Efficient for small models. Over-splitting wastes a frontier model's calls. | Adaptive step size (section 1). |
| 10 | Frame plus resolver calls | **Yes in tokens** (~1k against ~11k), **slower in round trips** (2-4 calls in sequence) | Latency. The main gain is checkability, not speed. | The glossary removes repeat calls. Resolve independent slots in parallel. |
| 11 | Writing tests first | **Depends** | Model calls plus SK's review time up front. | Skip it when a failing test already exists. Check the new tests (section 13). |
| 12 | Model ladder (section 10) | **Depends** | When the small model rarely succeeds on some type, its failed attempts are pure waste. | Route by requirement type, using the trace: skip the small model for types where it keeps failing. |
| 13 | Adapters per language | Not a run-time cost | Engineering time for each language | One language at a time |

**The rule that keeps this honest: measure total cost, not just tokens.** Every comparison records tokens, wall-clock time and CPU time, infrastructure included. Otherwise the savings could just be GPU cost moved somewhere less visible.

---

## 13. Gaps found on review (not yet discussed)

1. **The offline sandbox needs the project's dependencies installed.**
   - With the network off, tests can't `pip install` anything.
   - **Option:** one separate, visible step with the network allowed builds the environment from the lockfile (`uv sync`), then freezes it into the container image. At task time the network stays off, and `uv sync --offline` works from the cache.
   - Without this, nothing verifies, and "zero-config" fails on most repos.
2. **When to change the user's repo: per task or per node.**
   - Section 3 says "apply finished nodes as it goes". If node 5 fails after nodes 1-4 were applied, the repo is left with half a feature.
   - **Proposed:** nodes are promoted inside PCA's scratch copy, and the user's repo changes once, when the whole task passes. SK can choose to take partial work.
   - *Decision open.*
3. **Tests written by the model must be checked.**
   - Every new test must fail on the old code and pass on the new.
   - Critical paths can also get a mutation check (for example `mutmut`), which confirms the tests catch small deliberate bugs.
4. **Flaky tests.** Before counting a failure, re-run the failing test once on unchanged code. Quarantine tests that flip, and report them.
5. **Some steps need no model at all.**
   - Renames and moves can be done by the language server or `rope`.
   - Mechanical edits such as adding a setting or a field can be codemods (for example `libcst`).
   - Each requirement type should declare which of its steps are pure code. Those steps cost zero tokens with any model.
6. **Git history is a source the notes left out.**
   - **Past similar changes:** "the last time someone added a setting, which files did they touch?" gives a template for the plan.
   - **Co-change:** files that usually change together are a completeness check on the plan. This is an old, well-tested idea from mining software repositories.
7. **Ask everything up front.**
   - Resolve all open questions, and show the task graph for approval, **before** the run starts. A long run can then go unattended overnight. That is SK's "how long" limit.
8. **Security beyond the sandbox.**
   - **Prompt injection:** code comments or READMEs can carry instructions. PCA's narrow questions with forced formats limit what an injected instruction can make the model do, because it can only return an ID, a frame or a span edit. That is an advantage worth measuring.
   - **Secrets:** the gateway must redact secrets (`.env` files, keys) before any API backend sees them.
9. **Keeping the index fresh while SK edits.** A file watcher invalidates what changed. Promotion already refuses when a file no longer matches its pre-image hash.
10. **Scale and non-code files.**
    - Respect `.gitignore`.
    - Skip generated and vendored code.
    - Set a target repo size.
    - Index migrations, config, Dockerfiles and CI YAML as first-class files. The lockout example needed a migration and a setting.
11. **Polyglot repos.** A Python backend with a JavaScript frontend needs links across languages, such as an API route and the frontend call to it. This is a later adapter problem.
12. **The link to the trained model (M3, later).** PCA's narrow question types (frame filling, picking a candidate, rewriting a span) are exactly what M3's model could be trained on, with the checks as its reward.

---

## 14. The combined product with AI Workspace (discussion, 2026-11-27)

**AI Workspace** (`~/MacBook Pro/Projects/ai-workspace`, Electron and TypeScript, 559 commits on 2026-11-27) is SK's local macOS app. It runs coding tasks across subscriptions (Claude Code on the Northeastern seat, Codex, Gemini, Cursor, Kiro). It provides:
- a worktree per task;
- routes and profiles that carry a task to another model at a limit;
- approvals and `policy.json`;
- app-run checks after every turn, and review by another provider;
- a durable runtime with journals and leases;
- a supervisor with delegation.

**How the two fit: a control plane and an engine**
```
AI WORKSPACE  (Electron, TypeScript)  ─ the control plane
  goals · tasks on worktrees · routes and limits · approvals · review · merge
          │  every task, on any route
          ▼
PCA ENGINE  (Python, local service + MCP tools)  ─ the layer under every task
  project index · intent + glossary · context packer · check chain + sandbox · step loop
          │                                        │
          ▼                                        ▼
  subscription agents call PCA's             local models (Ollama, llama.cpp, MLX):
  tools over MCP                             driven by PCA's own step loop
```

**What PCA gives AI Workspace**
- **Fewer tokens per task,** so more tasks fit in each subscription window.
- **Handoffs as exact step states,** not prose. The workspace's own plan names "the model that takes over has lost the thread" as its first risk.
- **The app-owned executor** that `docs/specification.md` asks for: PCA's sandbox.
- **Faster, harder-to-game checks:** test selection, flake detection and the tamper guard.
- **Local routes** (below).

**What AI Workspace gives PCA:** parallel tasks, durable runtime, approvals, routing, review, merge, redaction, packaging and UI. PCA drops its plans for those and stays an engine.

**How it is distributed:** the engine also ships as an open MCP server, for Claude Code, Codex, OpenCode, Cline and goose. That is the GitHub-attention piece. AI Workspace is the flagship app that uses it.

**Rivals checked 2026-11-27 (GitHub API)**
- **Agents:** OpenCode 229,598 stars, Cline 71,948, goose 57,060.
- **Orchestrators:** Vibe Kanban 28,841 (Claude Code, Codex and others on worktrees), Claude Squad 8,876.
- **Neither kind** has the code-built layer underneath. Vibe Kanban's features still have to be compared point by point before AI Workspace's edge over it is claimed.

### Decided by SK, 2026-11-27: local models join AI Workspace's model list

This reverses the rule in `ai-workspace/docs/limitations.md` ("No API keys and no local models"). The repo is unchanged so far. The API-key rule stays.

**Proposed design for local routes**
- **Route shape:** model · runtime · machine. For example, "Qwen2.5-Coder-32B · Ollama · this Mac", or "Qwen2.5-Coder-1.5B · llama.cpp · TUF". The billing source is "local, no bill".
- **PCA's engine drives local routes.** Small models can't run a model-driven agent loop, which is this project's whole premise. Plain chat can talk to the runtime directly.
- **Limits are about hardware, not quotas:** memory, speed and parallel slots. The 48 GB Mac fits one 30B-class model plus small ones, and the TUF's 4 GB fits about 1.5B. A local route goes **last in every profile**, so a task never waits for a reset. It can go **first in cheap profiles** for mechanical work.
- **The catalog is detected,** not maintained. It is read from what each runtime has installed (`ollama list`, llama.cpp's `/v1/models`, the MLX models folder), with the memory each model needs and whether it fits right now.
- **Model files are pinned by hash,** the same way the workspace pins executables. Only GGUF and safetensors formats are accepted.
- **Accounts:** a local route keeps project code on SK's own machines, so it can serve both university and personal projects. **Open:** whether the TUF counts as local for university projects. The proposed default is Mac only.
- **What changes in AI Workspace,** through its own lanes and owner approval:
  - the `limitations.md` row and `providers.md`;
  - the route catalog and profiles in `multi-model-plan.md`;
  - the provider mapping in `adapter-contract.md`;
  - the provider registry and the limits tracker (R02);
  - `threat-model.md`, for the local runtime and model files.
- **What to measure:**
  - tasks per 5-hour window, with and without local fallback;
  - the share of tasks finished on local routes;
  - time to a verified result for each route.

**Decided by SK, 2026-11-27: PCA and AI Workspace are developed separately.** Integration is deferred:
- contract v0 is not drafted;
- there is no R20 work item, and no MCP registration from the workspace.

The design above stays here for later. Two habits keep a later integration cheap:
- **PCA:** every engine function stays callable without a UI, through a CLI with JSON in and JSON out.
- **AI Workspace:** local models can start in chat, talking to the runtime directly with no PCA needed. Coding on local routes waits for an engine.

**Still open**
- PCA as the engine under AI Workspace and as an open MCP server. Parked by the decision above.
- Whether adding MCP tools to Claude Code on the Northeastern seat is allowed.
- How each connector registers MCP tools.
- The work item for AI Workspace's plan. Its last item is R19, so this would be R20, probably in lane A1.
