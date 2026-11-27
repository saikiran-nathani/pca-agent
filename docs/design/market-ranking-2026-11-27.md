# Market ranking of the three successor projects (2026-11-27)

**What this is:** Claude's ranking of the three projects that replace FORGE, SENTINEL and ULTRON, made on 2026-11-27 from the repos and from market checks run that day. SK then went on to design PCA first. The ranking itself was a recommendation and was not formally agreed.

| | **PCA** (replaces ULTRON) | **Fraud Engine** (replaces SENTINEL) | **DS Agent** (replaces FORGE) |
|---|---|---|---|
| **Market product** | Cursor agent mode, Claude Code | Stripe Radar, Sift, Feedzai | Databricks' and Colab's Data Science Agents |
| **Demand** | Highest and fastest-growing: coding agents are the hottest developer-tool category | Large and steady: every business taking payments pays for this | Real, but bundled free into notebooks. Colab Enterprise made its agent generally available in April 2026 |
| **Open-source gap** | Narrowest. Cline (71,948 stars) and goose (57,060) push daily, and open models already run agents well on a 32 GB Mac | Widest. The only open ML-scoring rival is Ojuri (12 stars). Marble (629) has no ML scoring | Middle. DeepAnalyze has 4,850 stars and AutoGluon Assistant 314. Nobody offers the tie and cost checks |
| **GitHub ceiling** | Highest | Lowest. Open fraud repos stay in the hundreds | Medium |
| **Fit to SK's lanes** | Best: agents, GRPO training, evals, sandbox security | Weakest: classic ML systems engineering | Good: agents and evals |
| **Risk** | Highest: a 1.5B model may not be able to drive a useful agent | Lowest: known methods, runs on a CPU | Medium: a one-week spike decides whether an 8-9B model can drive the tools |
| **State on 2026-11-27** | Sandbox, exploit corpus, model client, repo context, loop and promotion built | Skeleton and CI | FORGE code ported with the M0 fixes, some changes uncommitted |

## Ranked by market use case
1. **PCA.** The most demand and the most attention, and people are asking for private, offline coding.
2. **Fraud Engine.** Durable paid demand and almost no open competition, but fraud teams rarely adopt open-source tools.
3. **DS Agent.** The demand is real, but the platforms where data scientists already work now include an agent for free.

## Ranked by what's worth developing
1. **PCA, without locking in 1.5B yet.**
   - The people actually running local coding agents use 24-80B open models now.
     - Devstral Small 2 (24B) runs on a 32 GB Mac. Mistral reports 68% on SWE-bench Verified, and an independent harness measured 56.4%.
     - Qwen3-Coder-Next (80B total, 3B active) reports 70.6%, but it needs far more memory than a laptop.
   - In M1, measure 1.5B, 7-8B and Devstral Small 2, and pick the target size from the data.
   - Training limits: the TUF fits only 0.5-1.5B with QLoRA. The Mac can run LoRA up to about 8B with MLX.
   - Ship the agent before autocomplete.
2. **DS Agent, but only Tiebreak (M1) for now.** It runs on a CPU, takes about 3 focused weeks and gives a quotable headline that nobody has claimed. Hold the full agent: it trains the same agent-loop skill as PCA, in a market Google and Databricks give away.
3. **Fraud Engine: park after M0.** It has the best open gap and the lowest risk, and it is the most likely to become a finished product. But it has the lowest GitHub ceiling and the weakest fit to SK's lanes. Resume it for fintech or ML-engineer roles.

## Hours conflict to settle
PCA's `PLAN.md` assumes all 20 h/week. DS Agent's `DECISIONS.md` splits the same 20 hours three ways, about 7 each. Under this ranking, roughly 14 h go to PCA and 6 to Tiebreak.

## Sources
- [Devstral Small 2 review (68% SWE-bench Verified)](https://dev.to/jovan_chan_9500711396d4e6/devstral-small-2-review-2026-68-swe-bench-on-rtx-4090-5abh)
- [arXiv 2604.00362 (published scores against harness scores)](https://arxiv.org/pdf/2604.00362)
- [Mistral Devstral 2](https://mistral.ai/news/devstral-2-vibe-cli/)
- [Open-source models on SWE-bench (Modal)](https://modal.com/resources/best-open-source-models-swe-bench-coding-agents)
- [Colab Enterprise release notes](https://docs.cloud.google.com/colab/docs/release-notes?hl=fr)
- [Data Science Agent in Colab](https://developers.googleblog.com/es/data-science-agent-in-colab-with-gemini/)
- [Databricks Data Science Agent](https://www.databricks.com/blog/introducing-databricks-assistant-data-science-agent)
- [Ojuri review](https://www.techbloat.com/software/ojuri/)
- Star counts: GitHub API, 2026-11-27.
