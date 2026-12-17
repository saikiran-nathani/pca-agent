# PCA · Spending fewer tokens on the same verified change

**Decision memo for PCA and AI Workspace · December 16, 2026**

**Recommendation. Make same-model efficiency the first product test.** A developer should be able to choose a strong model, keep its reasoning effort and quality requirements, and get more accepted changes out of the same budget. PCA earns its place when code can remove enough reading, copying, coordination and repeat work to justify its own overhead. A smaller model completing previously inaccessible work is a second valuable outcome. Run a separate experiment for it.

This changes the order proposed in the earlier local memo, `PCA and AI Workspace strategy 2026-12-16.md`. I would measure one model completing a task more efficiently before demonstrating a switch between models. I would also move PCA **in front of the expensive decision**. If PCA only certifies a patch after the agent has finished, it has missed most of the opportunities to save that agent's tokens. Keep the independent final check.

That is consistent with the [original design](design/infrastructure-notes.md#L11), [adaptive step size](design/infrastructure-notes.md#L39), [project plan](../PLAN.md#L14) and [S9–S13](../DECISIONS.md#L23). Connecting the two projects now would revisit S11. This memo proposes that change and leaves the decision record intact.

I inspected PCA at `27fd5f2` and Workspace `auto/dev` at `f519d4f`. The latter now includes R19. I reanalysed saved results and replayed archived text offline. This analysis required no new model inference, benchmark scoring, provider calls, installation, access to held-out tasks or integration changes. The [replay script](../results/token_efficiency.py) is independent of the product.

## 1. What PCA has already demonstrated

### Change the infrastructure and keep the model and successful tasks fixed

This is the strongest internal result for the thesis. Two historical runs shared the model `qwen3-coder:30b`, code fingerprint `7e8a90db92be`, development items and initial repair procedure. If the initial repair exhausted its attempts, the second policy allowed a smaller plan. The script checks task equality, exact equality of the successful task IDs and the different fallback call limits. [Experiment design](../results/16-phase5-begins.md#L28) · [Stored records](../results/store/records.jsonl#L3300)

| Fallback plan | Fixed | Calls | All recorded tokens | Tokens on wins | Tokens on misses |
|---|---:|---:|---:|---:|---:|
| Six nodes | 10 | 179 | 446,089 | 75,344 | 370,745 |
| Three nodes | 10 | 131 | 328,319 | 66,370 | 261,949 |

**26.4% fewer tokens** on the same workload. Of the 117,770 tokens saved, 108,796 came from tasks that remained unsolved. Looking only at completed tasks would find an 11.9% improvement and miss most of the value. Cutting harder also had a cost. The separate plain-loop baseline solved only eight items. The smaller fallback was chosen using development results, so this is evidence for the mechanism on familiar tasks, with no guarantee of transfer.

This suggests two policies. On relatively easy tasks where a frontier model usually succeeds immediately, save the cost of arriving at and expressing the answer. On longer or less reliable tasks, make the next call conditional on useful new evidence. A model upgrade can change which policy matters most.

### Hold the actual bugs fixed across agents

A tokens-per-fix leaderboard combines success rate and consumption. To check whether PCA also spent less on work the other agents successfully completed, I intersected all four sets of passing items. Only `humanize-0a06a3d` and `humanize-ffdf407` qualified. Here are **sums over the same two tasks**, using the same Qwen 30B model and proxy, fingerprint `e5f607991632`. No reported counts were missing in this intersection. [Board procedure](../results/17-the-board.md) · [Rows](../results/store/records.jsonl#L3677)

| Agent | Model calls | Prompt tokens | Output tokens | Total tokens |
|---|---:|---:|---:|---:|
| PCA | 3 | 2,809 | 358 | 3,167 |
| goose | 23 | 133,788 | 2,965 | 136,753 |
| OpenCode | 12 | 83,339 | 1,630 | 84,969 |
| Cline | 17 | 142,213 | 3,175 | 145,388 |

The difference survives removing failures and timeouts in this small, selected comparison. Fewer turns and smaller inputs both contributed. This is a useful debugging comparison, too small and selected on success to use as a sales multiplier. These runs also used different tool interfaces and sampling policies. Identical passing tests leave open differences in maintainability and generality.

**A caution hidden by totals.** Over all 22 items, PCA recorded 61,243 output tokens versus OpenCode's 43,032. OpenCode had three calls missing token counts and fewer successes. PCA's advantage was overwhelmingly on the input side. A model that already uses few turns, pays very little for cached reads or emits a lot of reasoning can change the economics. Use [the full board](../results/leaderboard.md) for the failures and missing data. The fallback experiment and the proxy board were separate runs.

### Hold PCA fixed and inspect the frontier workload

For the [frontier row](../results/leaderboard.md#L73) I used fingerprint `0426252b2205`, procedure `loop+plan-3`, and the newest record per item in the historical slice. The repeated measurement at [row 3833](../results/store/records.jsonl#L3833) is superseded by row 3835. This reproduces the leaderboard cohort. The extra experimental run would still count toward a research budget.

| PCA with | Fixed | Calls | Reported prompt | Reported output | Total | Output of top three tasks |
|---|---:|---:|---:|---:|---:|---:|
| Opus 5.5 | 22 | 24 | 203,922 | 34,849 | 238,771 | 19,236 |

Twenty fixes took one call each and two took two. The average was **10,853 reported tokens per fix**. This was a historical subscription run through the Claude CLI with its own tools disabled. The tests were from one familiar Python repository. No same-model native control ran. These records predate the latest receipt changes.

The important implication is that a better stopping policy alone has little room on this cohort. The remaining opportunities are to avoid a call outright, improve the first packet, remove unnecessary generated code, or reduce the cost of setup. Three tasks consumed 55.2% of reported output, so inspect those traces individually. Do not mistake reported output for visible code or assume all of it can be removed.

## 2. A concrete place the model is doing the computer's work

In the saved `humanize-392aef7` response, the model added one line to `naturaldelta`, `years += round(days / 365)`. It reproduced 3,999 unchanged bytes in a 4,030-byte replacement to deliver the change. That is what [the prompt requests](../src/pca/agent/loop.py#L84). The [edit builder](../src/pca/agent/edits.py#L1) explains why. Earlier small models struggled with diff headers. Whole spans gave PCA a reliable interface and allowed it to build the real patch itself.

I compared each replacement with the exact folded span shown to the model using ordered, identical lines, including whitespace, via Python's `SequenceMatcher` with `autojunk=False`. I then re-encoded the saved answers and reconstructed their replacement texts from the original prompts.

| Responses | Span edits | Changed ranges | Replacement bytes | Unchanged bytes |
|---:|---:|---:|---:|---:|
| 24 | 27 | 56 | 39,795 | 33,182 |

**83.4% of the bytes inside the generated code blocks repeated unchanged lines.** This figure excludes prose and fences. It says nothing directly about hidden reasoning, the provider tokenizer, or the bill.

### Charging for both directions changes the answer

I compared representations of the same edits. The proxy tokenizer was a locally cached Qwen2.5-Coder-0.5B tokenizer. It measures visible text consistently across variants. It cannot reproduce Claude's tokenization or CLI overhead. Each row includes the visible prompt, including its edit instructions, and visible answer. The output byte column includes the representation's framing.

| Format | Answer bytes | Proxy input tokens | Proxy output tokens | Total proxy tokens |
|---|---:|---:|---:|---:|
| recorded | 47,077 | 42,929 | 12,174 | 55,103 |
| whole | 42,174 | 40,721 | 11,877 | 52,598 |
| anchor | 21,203 | 41,153 | 6,189 | 47,342 |
| range | 7,623 | 45,690 | 2,554 | 48,244 |
| sparse | 7,623 | 42,619 | 2,554 | 45,173 |

- **recorded** uses the archived prompt and response. The other variants ask for JSON, omit the old example and encode edits without commentary. **whole** is the fairer control for comparing those variants. It retains complete spans.
- **anchor** sends one exact old and new substring per changed span. For insertion or ambiguity the encoder includes surrounding source to locate the change uniquely. Distant edits can force the intervening code back into the answer.
- **range** sends the span ID, original start line, exclusive end and replacement for each changed region. Each editable line receives a label in the prompt. Read-only tests and windowed code receive none.
- **sparse** sends the same edits with a label on every fifth editable line. All positions refer to the original displayed span. The decoder applies them backwards to keep offsets stable.

Compared with whole-span JSON, the sparse representation cut proxy output by **78.5%**, increased proxy input by **4.7%** and reduced their sum by **14.1%**. The anchor representation beat dense labels in total proxy tokens despite a larger answer. If output is priced more heavily than input, that ordering can reverse.

**What this test did.** Given the correct answer, code could encode and decode every edited span exactly. The script checks the reconstruction. It does not regenerate the answer with a model, test a new parser in the product, exercise a different patch, or rerun the repository tests. Never apply these percentages to the 238,771 provider tokens above. A sparse scheme adds counting work. Four extra average whole-format exchanges across the sample would erase its 7,425-token proxy advantage. One serious regression would matter more.

**What I would implement experimentally.** Keep full-span edits as a control and fallback. First test exact substitutions and sparse ranges on longer functions. Preserve PCA's ownership of the diff. Bind the span ID to the exact displayed text, file preimage and task revision in host state. Reject ambiguous matches, overlapping ranges, stale text, protected paths and broken folded markers. Check end-of-file insertions, newline conventions, repeated source and Unicode. Validate syntax before the existing independent checks. Allow an explicit request for more context or a full-span replacement. Record every retry. A model returning a short, wrong coordinate is a product failure even if its output was cheap.

## 3. What “cheaper” means for this product

Keep four measures visible. They answer different buying decisions.

| Question | How to measure |
|---|---|
| Did the infrastructure remove model work? | Record input, output, calls, retries and tool output per attempt. Separate cache reads, cache creation and fresh input using that provider's definition. Keep reasoning as a breakdown when included in output. |
| Will the invoice fall? | Use attributable, metered provider charges for the entire task family, including attempts that failed, divided by independently accepted changes. Otherwise label it a price simulation. |
| Will a subscription get further? | Measure accepted work per comparable quota window and interruption rate. Track resets and eligibility. Hidden quota rules can make a token improvement invisible to the user. |
| Will engineering operations improve? | Include infrastructure time, CPU, test compute, review minutes, regressions, reopenings and rollbacks. Track accepted changes still retained after a defined period. Report latency separately, including p95. |

For example, at published Opus 5.5 API rates a million fresh input tokens cost $4, a million cache reads $0.20 and a million output tokens $20. Five-minute and one-hour writes cost $5 and $8 respectively. One output token costs as much as five fresh input tokens or a hundred reads. An extra 500 fresh input tokens that reliably eliminate more than 100 output tokens can save money while increasing token count. [Anthropic pricing](https://platform.claude.com/docs/en/models/opus-5-5/whats-new-opus-5-5) · [Cache mechanics](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)

Here is a **sensitivity calculation**, using the recorded Opus buckets and those reference prices. To isolate reads, each scenario assumes no write premiums, no extra services or discounts and the same output. These are hypothetical mixes, neither bounds nor historical charges.

| Assumed input mix | Illustrative cost per fix |
|---|---:|
| 0% read, rest fresh | 6.88¢ |
| 50% read, rest fresh | 5.11¢ |
| 80% read, rest fresh | 4.06¢ |

At the first mix output accounts for about 46% of simulated cost. At the last it accounts for 78%. A system optimized only to reduce prompt size can easily choose the wrong intervention. Equally, even discounted reads can accumulate over a long session. Measure the actual mix.

**Commercial consequence.** Saving 25% on a six-cent repair is worth $15 per thousand completed repairs. A team paying $100 per month solely for that saving needs more than 6,666 such repairs per month to break even, before integration costs. If a repeated workflow costs $3 and an intervention saves 25%, the same $100 takes 134 completed workflows to recover. These are illustrative unit economics. Start with teams whose multi-step runs, failed retries or usage caps represent measured pain. A tiny green benchmark is an engineering test, a weak basis for pricing.

### First engineering dependency, compatible accounting

A direct comparison of the current counters would systematically mislead.

- **PCA.** [Claude CLI](../src/pca/model/claude_cli.py#L100) sums fresh, creation and read input into the prompt count. It accumulates a reported dollar value on the client. Its completion omits the per-call cost consumed by [the runtime logger](../src/pca/cli.py#L109). Missing usage may already have become zero. The [API adapters](../src/pca/model/api.py#L65) expose still different subsets. The [lifetime log](../src/pca/agent/usage.py#L69) has useful handling for unknowns and resumes. The [eval call sites](../src/pca/eval/commands.py#L319) currently call the proposer without that log.
- **Workspace.** At `f519d4f`, `src/adapters/claude/adapter.ts:582–590` adds only fresh input and output fields. `src/adapters/codex/adapter.ts:617–622` forwards a last-total notification. `src/adapters/acp/client.ts:409–414` can describe a whole conversation. The UI's latest number cannot be summed safely. Session replay also evicts old events in `src/host/session/manager.ts:826–864`. A task can look more expensive in PCA simply because PCA included cached input that Workspace omitted.
- **One charge per actual request.** Capture typed events at the adapter boundary, before flattening or eviction. Join them to task, attempt, invocation, session, turn, provider request ID, model and harness versions, effort, component, parent call, wall time, outcome and price version. Record whether counters are cumulative, per-call or estimates. For cumulative streams, use validated differences within the same reset boundary. De-duplicate replays and parent/child rollups. Preserve unknowns through timeouts, resumes and paid failures. Retain counts and content digests by default. Keep private code, credentials and hidden reasoning out of the metrics.
- **Completeness gate.** Reconcile calls started, completed, interrupted and accounted for against the independent provider statement when available. Test fixtures with duplicate notifications, counter resets, partially known cache fields, missing output, zero usage and interrupted subagents. Missing usage is a visible gap. With incomparable coverage withhold the dollar comparison. Workspace's route guard at `src/host/providers/capabilities.ts:441–463` requires plan billing on that path. Keep it intact. A subscription pilot can establish throughput even when invoice attribution is unavailable.

Where inputs include reads, subtract that subset before pricing fresh input. Where fields are disjoint, sum separately. Never add a reasoning subset twice. Also distinguish local answer reuse from prefix caching. PCA disables its own answer cache for measured fixes via [model_propose](../src/pca/cli.py#L109). A provider may still reuse a common prefix.

## 4. How much room will the market leave?

There is external evidence for both the opportunity and the difficulty.

**An unusually relevant experiment.** A December 2026 preprint by the developers of puq code reports that changing their harness with the model, effort, prompts and tests controlled reduced a twelve-turn session's cost by 51% on Opus 5.5 and 28% on Sonnet 5.5. The intervention combined test output grouping, cache behavior and fewer calls. In comparisons against clean Claude Code profiles at matched settings, all four cost intervals in Table 7 included zero. These were small repeated scenarios with list-price costing. The result supports the mechanism and sets a serious competitive bar. [Torun and Yılmaz, Tables 5 and 7](https://arxiv.org/pdf/2612.11850)

**A broader signal.** Vats and Golev report up to a fortyfold difference in tokens per solved task across harnesses on a 50-task subset with Qwen and MiniMax. A different study found planning can reduce costs for stronger models while increasing accuracy for weaker ones. These studies motivate testing which components help each workload. Neither supplies a forecast for PCA. [The Scaffold Effect](https://arxiv.org/abs/2607.22585) · [An Empirical Study of Harness Design for Coding Agents](https://arxiv.org/abs/2609.20804)

**The next generation may need less forced structure.** Cursor describes replacing some rigid scaffolding with context fetched on demand. CTXAgent reports that capable models can often choose when to compact long mixed sessions, with benefits varying by model. Let code own verifiable facts, permissions and consequences. Let the model request broader evidence or solve several related changes together when doing so is efficient. [Cursor's engineering account](https://cursor.com/blog/continually-improving-agent-harness) · [CTXAgent](https://arxiv.org/abs/2610.34425)

**Existing alternatives matter.** Aider already selects edit representations. RTK already filters command output and distinguishes estimated compression from cost savings. Claude Code documents reducing tool overhead and using language intelligence. GitHub measures metered Copilot usage in AI credits, including token types, and exposes usage reporting. A purchaser could reasonably ask why adjusting their existing tools is insufficient. [Aider](https://aider.chat/docs/more/edit-formats.html) · [RTK](https://github.com/rtk-ai/rtk) · [Claude Code](https://code.claude.com/docs/en/costs) · [GitHub billing](https://docs.github.com/en/copilot/concepts/billing-and-usage/organizations-and-enterprises/billing) · [Reporting](https://docs.github.com/en/billing/tutorials/automate-usage-reporting)

The opportunity I would pursue is **measuring and cutting the total work needed for a change to survive review in a particular repository**. A general compressor can count removed characters. A coding runtime with the project graph, history, tests and accepted revisions can learn which reads, edits, retries and handoffs actually helped. Its competitor is the team's best configured native agent with appropriate inexpensive tools. The market evidence establishes a measurable cost centre. Willingness to pay for PCA remains open.

## 5. What to integrate while Workspace is still being built

**Integrate at the point where Workspace decides what to send next. Keep independent releases.** Workspace owns the goal, authority, account choice, isolation, worktree, budget, checkpoints and final integrated acceptance. PCA answers concrete repository questions and, where explicitly selected, owns a bounded repair attempt. Avoid two systems independently planning and executing the same task.

There are two distinct ways to use PCA. They have different ceilings.

1. **Inside an existing agent workflow.** Workspace can choose the evidence it sends to an approved native agent. It can capture usage and reuse established results. Native tools, hidden prompts, internal compression and exact edit syntax may remain outside Workspace's control. Budget savings must survive the possibility that the agent simply repeats every investigation. This is the fastest integration test.
2. **Inside PCA's own repair loop.** PCA owns what the model receives, the response contract, retries and verification. This is where the compact edit test belongs. A tool-disabled provider call driven by PCA and an autonomous CLI with tools are different systems. Compare them as end-to-end products, then isolate individual effects inside one system. The [current rival runner](../src/pca/board/rivals.py#L503) uses the local Ollama route. It does not already provide a matched frontier board.

### The first workflow I would ship to a pilot

Take a failing CI job in a repository the team changes every day. Fixing it involves interpreting a lot of repeated evidence, but the outcome can be checked independently. Start with a supported Python test runner. Add TypeScript and Rust slices as separate strata when their checks and instrumentation are validated. Keep task type and language coverage visible.

| Stage | Work the infrastructure can do | Decision left to the model | Failure mode to measure |
|---|---|---|---|
| Establish the task | Bind explicit requirements, tests, baseline tree, environment, covered paths and policy once | Clarify a real ambiguity | Silent loss of a requirement, including after switching |
| Diagnose | Collapse duplicate failures, identify first useful frames, map to editable code, relevant tests, callers, types and configuration | Decide causal mechanism or request a specific missing fact | Agent reopens the same files, unseeded faults, inaccurate ranking |
| Choose an action | Use a validated deterministic transformation for known operations. Otherwise send the smallest adequate coherent unit | Choose semantics, trade-offs and linked edits | Over-splitting, unsupported dynamic behavior, invalid anchors |
| Check locally | Rebuild patch, validate preimages, parse, run focused checks, compare with baseline, group new evidence | Address a genuinely new error | Syntax retries, unchanged patch loops, repeat tests and stale results |
| Finish or continue | Run required integration checks, bind evidence to exact tree and environment, persist decisions and unresolved facts | Explain judgment and unresolved risk | Misreported success, stale evidence or duplicate side effects |

**A concrete starting point in Workspace.** `src/host/checks/runner.ts:14,60–73,162–175` retains output tails. `src/host/tasks/context.ts:44–46,514–543` offers up to 4,000 characters per failing check and 12,000 overall. A long test run may have already lost the first meaningful failure. Use the existing output stream hook in `src/host/executor/sandbox.ts:43,265–278` **before** tail truncation, only for ordinary visible checks. Extract a compact failure record, counts, first relevant frames and a bounded redacted excerpt. Keep original evidence available locally within retention and access rules. Fall back when parsing is unreliable or the output is already short.

For example, if a suite has many downstream assertions from one parser error, the first packet should show the expected and actual behavior, test ID, first project frame, implicated function, nearby contract, and a count of related failures. A request can expand the group. Do not claim a unique root cause just because stack traces look alike. Track whether the agent has to rerun or reread everything.

**Keep owner controls separate.** Keep acceptance text and status in `src/host/tasks/manager/checks.ts:252–268`. The check runner is shared with `src/host/checks/held-out.ts`. Never feed hidden failures, test bodies or locations to the extractor or the model. A benchmark must require the independent gate to be configured and executed. Preserve the switch checks in `src/host/tasks/manager/run.ts:633–691`. Retain freshness labels, the approved contract and current tree. Treat logs and source snippets as untrusted data.

**The first interface.** A new, read-only JSON operation behind the existing [CLI transport](../src/pca/cli.py#L740) could take a schema version, authorized workspace snapshot, revision, visible failure frames, applicable checks and context budget. It would return ordered spans with identifiers, source hashes, locations, evidence for selection, uncertainty, what was omitted, and an expansion handle bound to that snapshot. No model call, arbitrary shell, new credentials, hidden-test access or write permission needed. Workspace validates scope and stale handles and can bypass the operation. Keep a bounded response and a timeout. Do not expose the Docker socket to the model. This operation is a proposal.

### Where to remove more work, in order

1. **Avoid rediscovery between turns.** Put stable rules and genuinely shared source before volatile evidence where the adapter permits. The [repair prompt](../src/pca/agent/loop.py#L440) already follows this principle. Earlier [prefix experiments](../results/13-phase4-layers.md#L65) improved local processing time. They do not establish billed savings. In Workspace, Codex can receive the composed context on subsequent turns of an existing thread (`src/adapters/codex/adapter.ts:727–750`). Use references only for material known to be present. Restore required context after compaction, a cold start, a model switch or an uncertain acknowledgement.
2. **Reduce retyping.** Test compact edits inside PCA. The [plan step](../src/pca/plan/loopstep.py#L205) even requests unchanged text when no change is needed. Test a short explicit no-change outcome that still leads to independent checks. Never treat it as a successful repair.
3. **Eliminate calls where the operation is already known.** If a developer has selected a symbol and approved an unambiguous transformation, pass the typed operation and preconditions through. The [current do path](../src/pca/engine_cli.py#L274) resolves natural language again on a fresh run, with [model-assisted framing](../src/pca/intent/resolve.py#L243). A pure execution step alone does not make the entire interaction free. Prioritize repeated API migrations, mechanical reference updates and generated-file refreshes with independent checks.
4. **Scale the decision to the model.** A strong model can safely propose several related edits in one turn when the dependencies and checks are known. Keep smaller independent questions available to models that benefit from them. Use repository evidence to widen context selectively. A missing call edge cannot be repaired by shrinking the prompt. [Phase 9](../results/21-phase9-context.md) documents both missing edges and budget losses. Preserve a route to ordinary exploration when the structured path stalls.
5. **Control retries with evidence.** Distinguish an invalid edit, a changed failure, no change in outcomes, an unavailable environment and an unlocated source. Each needs a different response. Use structured diagnostics before asking for another generation. Avoid a blind smaller-to-larger ladder. [The existing ladder](../results/leaderboard.md#L62) increased mean time substantially without increasing the number of fixes. Preserve an escape to the native route and count its cost.
6. **Carry decisions across providers.** Persist requirements, accepted constraints, exact revision, changes applied, failed approaches with evidence, pending effects and next unresolved question. Let code derive file lists and check outcomes. Ask the model for rationale only where it adds information. On a switch, revalidate the tree and invalidate stale evidence. Provider-specific cache state cannot be assumed to move. Test continuity separately from the same-model saving.
7. **Learn from resolved tasks before training anything.** Keep a privacy-scoped history of task class, graph coverage, edit size, selected policy, attempts, costs, outcomes and later reversions. Use simple per-repository policies first. A new model or harness version gets a fresh, small qualification run against the current best policy. Disable a layer that stopped helping. A small classifier or learned ranking policy earns its place only if its own cost and failures are included.

## 6. The next experiment and the commercial decision

I would run these experiments in order, using the existing approved provider routes. The criteria below are proposals.

| Experiment | Control | Intervention | What it isolates |
|---|---|---|---|
| Accounting | Known synthetic usage and provider summaries | Both projects' normalized events | Whether a saving can be measured at all |
| A · Existing workflow | Workspace plus its normal frontier agent | Identical route with PCA's visible failure packet | Whether PCA saves a team work without requiring a change of agent |
| B · Output | Current PCA edits and a whole-span JSON control | Same PCA procedure with exact substitutions or sparse ranges | Whether the model can produce compact edits reliably, after added instructions and retries |
| C · Product | Best clean native setup and the team's real profile, reported separately | Best measured PCA configuration with the same model | Whether the combined product beats what a customer could run instead |
| D · Continuity | Native resume or native switch | Matched interruption with Workspace state and PCA evidence | Incremental savings after interruption, lost constraints and duplicated work |

**Pilot design.** Start with 12 fresh tasks across at least three repositories, repeated three times per arm in paired, randomized order as a variance and instrumentation pilot. This would mean 72 attempts for experiment A alone. Include both a short repair and a longer sequence with repeated checks in each repository. Also include deliberately unhelpful contexts, an already concise error and a task requiring broader search. For the first commercial test, use new issues from the team's own history, reconstruct the pre-fix state, exclude the answer from available history and use independent tests. Do not spend PCA's reserved one-shot splits. Declare task eligibility before seeing any result. Include every eligible task, including refusals and timeouts.

**Fairness.** Keep model version, effort, tools and permissions fixed within each component comparison. Match time limits, environment, visible evidence sources and final checks. Fingerprint the CLI, tool schemas, plugins, instructions and actual model where exposed. If a provider hides an important control, narrow the claim. Run cold starts and warm repeated work separately. Prevent warmth from one arm contaminating another. A control should receive the same raw task information. The intervention pays for extracting, retrieving and rendering it. For the end-to-end comparison where tools differ, disclose the difference.

**Decision rule.** Primary economic metric is all metered cost divided by independently accepted changes. Also report total and per-task tokens, success rate, the exact lost and gained tasks, human review time, wall time, missing usage, infrastructure spend and any reverts. If nothing is accepted the ratio is undefined. Use paired comparisons, report tail cases, and group repeated runs by task. A small pilot cannot certify quality equivalence. Size a fresh confirmation set from the observed variance, with a predefined acceptable quality margin and task-level uncertainty intervals. Report per-repository results and avoid generalizing from a few repositories.

As an initial business target I would pursue **at least 20% lower measured cost per accepted change**, with no critical regressions or extra review burden and no material success-rate loss. On a subscription route use accepted work per quota window as the business measure and token counts as diagnostics. Require the confirmation data to support both a saving and the chosen quality margin. Stop or narrow the feature if the apparent saving disappears against the clean native baseline, is due to skipped work, or depends on a single repository. If only the normal, plugin-heavy profile improves, sell or use that specific optimization.

**Who pays first.** An engineering productivity team with recurring test failures, migrations or automated remediation, a measurable agent budget and authority to pilot on its own repositories. Offer a local report showing the cost of the current process, then a reversible opt-in for one workflow. A purchasing decision should use observed monthly savings after integration, compute and review costs. Keep the product useful if a model gets cheaper tomorrow by tracking completion time, avoided repeated work and retained changes as well.

**Pilot pitch**

“Keep your coding model. Give us one recurring workflow and its acceptance checks. We'll show where the agent repeats work, remove what software can do reliably, and measure the difference on your own changes.”

## Reproduce the offline analysis

From the PCA root, the tracked store alone supports the fallback, shared-task and Opus totals, with the hypothetical cost calculation.

```sh
python3 results/token_efficiency.py
```

On the machine holding the original run folders, add `--runs "$HOME/.local/state/pca/runs"` to reproduce byte counts and round trips. The following additionally uses the already cached tokenizer and checks the report tables. It ran with Python 3.14.3 and `tokenizers` 0.22.2. No model weights are loaded.

```sh
python3 results/token_efficiency.py \
  --runs "$HOME/.local/state/pca/runs" \
  --tokenizer "$HOME/.cache/huggingface/hub/models--Qwen--Qwen2.5-Coder-0.5B-Instruct/snapshots/ea3f2471cf1b1f0db85067f1ef93848e38e88c25/tokenizer.json" \
  --check-doc "docs/PCA token efficiency and frontier models.md"
```

The script pins the historical store prefix, archived prompt/answer content and optional tokenizer by digest. It reads the specified evidence, emits aggregate JSON and never runs recorded code. Missing requested inputs, parse mismatches, incorrect reconstruction and missing or duplicate expected report rows fail the check. A fresh clone has the public arithmetic only. Keep the raw local prompts out of version control. This analysis has no service deployment, production permission change or live release.
