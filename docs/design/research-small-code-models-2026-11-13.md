> **Copied 2026-11-27** from the side-session notes (`research-ultron.md`). It was written on 2026-11-13 for ULTRON's retarget. PCA inherits ULTRON's sandbox and its autocomplete idea. The market numbers are as of 2026-11-13.

# ULTRON: market check and product ideas

Researched 2026-11-13. GitHub star counts and Hugging Face 30-day download counts were pulled from the GitHub REST API and the Hugging Face model API on that date. GitHub no longer serves stargazer timelines (the endpoint returned 404 for an authenticated call), so "growth" below is the average stars per month since the repo was created, plus the last push and release dates.

**The main finding.** The real market for 0.5B–3B code models is **local tab autocomplete (fill-in-the-middle, FIM)**, not chat or instruction-style generation. Two years on, its default model is still the **Sep-2024 Qwen2.5-Coder-1.5B base**, with no post-training. The closed products (Cursor, GitHub Copilot, Sweep) all now **RL-train** their completion models. No open, reproducible small-model version of that recipe exists. ULTRON's sandbox and GRPO plan fit that gap almost exactly, but only if the target moves from HumanEval-style generation to FIM.

---

## 1. The market for small code models

**Which models editors default to**
- **Continue:** its autocomplete docs recommend Qwen2.5-Coder 1.5B and 7B as the open models, and Codestral and Mercury Coder as the closed ones. They say "closed models are slightly better than open models" ([Continue model setup](https://docs.continue.dev/ide-extensions/autocomplete/model-setup)). They also say autocomplete models rarely need more than 10B parameters, and that chat models (GPT-5, Claude) "are not trained with this prompt format". The sample config uses `debounceDelay` 250, `maxPromptTokens` 1024 and `modelTimeout` 150 ([Continue deep dive](https://docs.continue.dev/customize/deep-dives/autocomplete)).
- **llama.cpp's own editor plugin (llama.vscode):** it maps <8 GB VRAM to the Qwen2.5-Coder-1.5B FIM preset, <16 GB to 3B and >16 GB to 7B, and CPU-only machines to Qwen2.5-Coder 1.5B or 0.5B at Q8_0 ([llama.vscode](https://github.com/ggml-org/llama.vscode)).
- **JetBrains:**
  - Its local Full Line Code Completion is a 100M-parameter model with a 1,536-token context that runs offline ([JetBrains blog](https://blog.jetbrains.com/blog/2024/04/04/full-line-code-completion-in-jetbrains-ides-all-you-need-to-know/)).
  - Its cloud completion model is Mellum, and the 4B base was open-sourced under Apache-2.0 with an 8k context ([Mellum-4b-base](https://huggingface.co/JetBrains/Mellum-4b-base)).
- **Tabby:** runs any GGUF model through llama.cpp, from a curated registry ([registry-tabby](https://github.com/anoldguy/registry-tabby)). The project is slowing: its last release was 2026-01-25 and its last push 2026-06-30 ([TabbyML/tabby](https://github.com/TabbyML/tabby)).

**What the closed and commercial products do (the bar to beat)**
- **Cursor Tab:** online RL on 400M requests a day. The result is 21% fewer suggestions with a 28% higher accept rate. The example reward is +0.75 for an accepted suggestion, −0.25 for a rejected one and 0 for showing nothing ([Cursor, 2025-09-12](https://cursor.com/blog/tab-rl)).
- **GitHub Copilot's custom completion model:**
  - Training was mid-training, then SFT, then RL. The RL rewarded syntactically valid, compilable code and penalised needless comments.
  - An early version reward-hacked toward long completions.
  - Reported gains: +12% acceptance, 3x throughput and −35% latency ([GitHub blog, 2025-10-23](https://github.blog/ai-and-ml/github-copilot/the-road-to-better-completions-building-a-faster-smarter-github-copilot-with-a-new-custom-model/)).
- **Sweep Next-Edit 1.5B:**
  - Open weights, built on Qwen2.5-Coder, Apache-2.0, 8k context, under 500 ms with speculative decoding ([HF card](https://huggingface.co/sweepai/sweep-next-edit-1.5B)).
  - Training: SFT on about 100k examples (4 h on 8×H100), then **2,000 RL steps with a tree-sitter parse check and a size penalty**. The Show HN reached 534 points ([HN](https://hn.svelte.dev/item/46713106)).
- **Zed Zeta:** a Qwen2.5-Coder-7B model trained with SFT and DPO on an open dataset ([Zed blog](https://zed.dev/blog/edit-prediction)). It had 519,015 downloads in the last 30 days ([HF](https://huggingface.co/zed-industries/zeta)).
- **Copilot Arena:** users accept fewer completions as latency rises, and 65% of its tasks were FIM ([Chi et al., ICML 2025](https://arxiv.org/abs/2502.09328v1)).
- **SynConfRoute:** 46% of a 3B model's wrong completions were not valid code ([SynConfRoute, 2026](https://arxiv.org/abs/2605.04894)). That is a cheap target for a syntax reward.

**Evidence of demand**
- **Hugging Face downloads, last 30 days:**
  - Qwen2.5-Coder-1.5B base: 387,894 ([HF](https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B)), with 72 fine-tunes, 60 quantisations and 55 adapters.
  - 1.5B-Instruct: 400,777 ([HF](https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct)).
  - 0.5B base: 25,916 ([HF](https://huggingface.co/Qwen/Qwen2.5-Coder-0.5B)).
- **Ollama:** the `qwen2.5-coder` page shows 23.7M downloads across all tags, and the tags were last updated about a year ago ([Ollama](https://ollama.com/library/qwen2.5-coder)).
- **Stack Overflow 2025 survey:**
  - 84% of developers use or plan to use AI tools.
  - 81% have security or privacy concerns about AI agents.
  - Among people who build agents, 51.1% have used Ollama ([SO 2025 AI](https://survey.stackoverflow.co/2025/ai)).

**Draft models for speculative decoding.** LM Studio measured a Qwen2.5-0.5B draft speeding up a 32B model by 2.43x on an M3 with MLX and 2.07x on a 3090 Ti ([LM Studio 0.3.10](https://www.lmstudio.ai/blog/lmstudio-v0.3.10)). This role is shrinking, though: Qwen3.5-2B ships built-in multi-token-prediction heads for speculative decoding ([HF](https://huggingface.co/Qwen/Qwen3.5-2B)).

## 2. Current small open code models

**FIM benchmarks, all FIM-trained bases.** EM = exact match, ES = edit similarity.

| Model | HumanEval-FIM avg ([Qwen2.5-Coder report T7](https://arxiv.org/html/2409.12186v3)) | CrossCodeEval EM/ES (T8) | RepoEval EM avg (T10) | SAFIM avg pass@1 ([SRI-Coder T9](https://arxiv.org/html/2601.13384v1)) |
|---|---|---|---|---|
| Qwen2.5-Coder-0.5B | 77.7 | 24.6 / 68.9 | 28.1 | 35.0 |
| DeepSeek-Coder-1.3B | 80.7 | 37.9 / 76.8 | 36.9 | 52.6 (different harness: [SAFIM paper](https://arxiv.org/html/2403.04814v3)) |
| Qwen2.5-Coder-1.5B | 83.5 | 40.2 / 78.2 | 40.5 | 50.3 |
| StarCoder2-3B | 80.4 | 9.9 / 69.8 | 15.3 | — |
| Qwen2.5-Coder-3B | 85.7 | 44.9 / 80.9 | 44.0 | 55.8 |
| Mellum-4B base | — | — | — | 38.11 (own harness; HumanEval-infilling single/multi/random span 66.2 / 38.5 / 29.7) ([card](https://huggingface.co/JetBrains/Mellum-4b-base)) |

SAFIM numbers from different harnesses are not comparable, so re-measure every baseline locally. Qwen2.5-Coder-3B is under a research-only licence ([third-party note](https://localaimaster.com/blog/best-local-autocomplete-models); see UNVERIFIED).

**Post-training without care cuts FIM scores.**
- SFT for editing dropped Qwen2.5-Coder-1.5B on SAFIM from 50.3 to 46.4, and 0.5B from 35.0 to 25.3 ([SRI-Coder](https://arxiv.org/html/2601.13384v1)).
- A June 2026 paper names this the "instruction-tuning tax" on infilling ([arXiv 2606.08676](https://arxiv.org/abs/2606.08676)).
- Hard-negative training improved hallucination exact match by +12.8 at 3B, with a small loss on general FIM ([arXiv 2606.03130](https://arxiv.org/abs/2606.03130)).

**Newer small models are generalists without documented FIM.**
- **Qwen3 base models (EvalPlus):** 0.6B 36.2, 1.7B 52.7, 4B 63.5, against 44.8 for Qwen2.5-1.5B ([Qwen3 report](https://arxiv.org/html/2505.09388)). Nobody answered "Does Qwen3 support FIM?" ([QwenLM #1277](https://github.com/QwenLM/Qwen3/discussions/1277)).
- **Qwen3.5:** the small series (0.8B, 2B, 4B, 9B) came out in March 2026 ([Gigazine](https://gigazine.net/gsc_news/en/20260303-qwen-3-5-small)). Its card has no coding scores and does not mention FIM ([HF](https://huggingface.co/Qwen/Qwen3.5-2B)).
- **Qwen3-Coder:** the smallest size is 30B-A3B ([QwenLM/Qwen3-Coder](https://github.com/QwenLM/Qwen3-Coder)).
- **Qwen3.6 and Qwen3.8:** both are 27B or larger ([HF Qwen org](https://huggingface.co/Qwen)).
- **Phi-4-mini (3.8B):** HumanEval 74.4, HumanEval+ 68.3. On the same table, Llama-3.2-3B-Instruct scores 62.8 / 51.8 and Qwen2.5-3B-Instruct 72.0 / 64.6 ([Phi-4-mini report](https://arxiv.org/html/2503.01743)).
- **Granite 4.0 nano/micro:** the cards claim FIM support ([granite-4.0-h-1b-base](https://huggingface.co/ibm-granite/granite-4.0-h-1b-base)).

**Bottom line:** no open lab has shipped a small FIM coder since Qwen2.5-Coder.

## 3. The open-source post-training landscape (checked 2026-11-13)

| Repo | Stars | Avg stars/mo | Last release | Why it got attention |
|---|---|---|---|---|
| [unsloth](https://github.com/unslothai/unsloth) | 79,461 | 2,240 | 2026-11-11 | Speed and VRAM claims; a 5 GB GRPO recipe ([blog](https://unsloth.ai/blog/grpo)); Studio UI launched Mar 2026 ([alternativeTo](https://alternativeto.net/news/2026/3/unsloth-studio-launches-open-source-no-code-ui-for-local-ai-model-training)) |
| [LlamaFactory](https://github.com/hiyouga/LlamaFactory) | 76,030 | 1,830 | 2026-05-30 | No-code web UI across many models |
| [nanochat](https://github.com/karpathy/nanochat) | 60,551 | 4,654 | (push 2026-09-07) | Karpathy's brand plus a "$100 ChatGPT" speedrun ([discussion #1](https://github.com/karpathy/nanochat/discussions/1)) |
| [open-r1](https://github.com/huggingface/open-r1) | 26,477 | 1,225 | — | R1 timing; now **unmaintained** and pointing users to TRL |
| [verl](https://github.com/verl-project/verl) | 24,224 | 992 | 2026-09-20 | Scale; underlies TinyZero and others |
| [trl](https://github.com/huggingface/trl) | 19,733 | 248 | 2026-11-13 | Hugging Face default |
| [TinyZero](https://github.com/Jiayi-Pan/TinyZero) | 13,258 | 611 | deprecated | "Aha moment for < $30" |
| [axolotl](https://github.com/axolotl-ai-cloud/axolotl) | 12,692 | 295 | 2026-10-27 | YAML recipes |
| [OpenPipe/ART](https://github.com/OpenPipe/ART) | 10,855 | 539 | 2026-11-04 | Agent GRPO |
| [OpenRLHF](https://github.com/OpenRLHF/OpenRLHF) | 10,152 | 257 | 2026-09-14 | Ray/vLLM RLHF |
| [rllm](https://github.com/rllm-org/rllm) | 5,916 | 275 | 2026-04-30 | DeepScaleR-1.5B, DeepCoder-14B results |
| [RLinf](https://github.com/RLinf/RLinf) | 5,649 | 377 | — | Has an online-RL FIM demo with Continue (below) |
| [verifiers](https://github.com/PrimeIntellect-ai/verifiers) | 4,781 | 221 | 2026-11-03 | Environments Hub |
| [tinker-cookbook](https://github.com/thinking-machines-lab/tinker-cookbook) | 4,253 | 266 | — | Tinker brand |
| [SkyRL](https://github.com/NovaSky-AI/SkyRL) / [prime-rl](https://github.com/PrimeIntellect-ai/prime-rl) | 2,525 / 2,243 | 135 / 108 | Oct 2026 | Research infrastructure |
| [GRPO-Zero](https://github.com/policy-gradient/GRPO-Zero) / [simple_GRPO](https://github.com/lsdefine/simple_GRPO) / [tiny-grpo](https://github.com/open-thought/tiny-grpo) / [nanoGRPO](https://github.com/joey00072/nanoGRPO) | 1,916 / 1,720 / 348 / 144 | ≤100 | stale | "From scratch, low memory"; "~200 lines" |

**Apple silicon**
- **[mlx-lm](https://github.com/ml-explore/mlx-lm)** (7,650 stars): supports LoRA, DoRA and full fine-tuning, plus QLoRA through quantised models. It has no DPO or GRPO ([LORA.md](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md)).
- **[mlx-lm-lora](https://github.com/Goekdeniz-Guelmez/mlx-lm-lora)** (470 stars): adds DPO, ORPO, GRPO, GSPO, DAPO and PPO, with custom Python reward functions. Its own benchmark shows **GRPO on Qwen3-0.6B at about 0.02 it/s using 9–20 GB on an M4 Pro**.
- **[mlx-tune](https://github.com/ARahim3/mlx-tune)** (1,470 stars): SFT, DPO and GRPO.

So GRPO on a Mac already exists, but it is slow.

**Sandboxes**
- **[SandboxFusion](https://github.com/bytedance/SandboxFusion)** (1,083 stars, last push July 2026): many languages and datasets, and plugs into verl's reward ([verl docs](https://verl.readthedocs.io/en/latest/examples/sandbox_fusion_example.html)). Its README documents no reward-hack defences.
- **Hosted sandboxes:** [E2B](https://github.com/e2b-dev/E2B) (14,854 stars) uses Firecracker microVMs and Modal uses gVisor ([Northflank](https://northflank.com/blog/e2b-vs-modal)).
- **Local sandboxes:** [microsandbox](https://github.com/superradcompany/microsandbox) (9,058) and [Daytona](https://github.com/daytonaio/daytona) (71,318).
- **MCP sandboxes:** [agent-infra/sandbox](https://github.com/agent-infra/sandbox) (6,338) and [mcp-run-python](https://github.com/pydantic/mcp-run-python) (193).

Infrastructure-level sandboxing is crowded and VC-funded.

**Reward-hack research is busy, but its repos get few stars**
- **ImpossibleBench** ([arXiv 2510.20270](https://arxiv.org/abs/2510.20270); [repo](https://github.com/safety-research/impossiblebench), 81 stars): measures how often agents cheat, not how robust a verifier is.
- **EvilGenie** ([arXiv 2511.21654](https://arxiv.org/abs/2511.21654); 8 stars): found LLM judges detect hacks better than held-out tests.
- **Auditing Reward Hackability** (June 2026): 28.5% of a SWE-bench Verified sample was hackable, and no code was released ([arXiv 2606.16062](https://arxiv.org/abs/2606.16062)).
- **Leaky-suite study** (GRPO on MBPP vs MBPP+): 47.57% of rewarded false positives were genuinely wrong code ([arXiv 2607.11022](https://arxiv.org/abs/2607.11022); [repo](https://github.com/toffee-desuwa/rlvr-leaky-suite), 2 stars).

**What gets stars:**
- a famous name or good timing (nanochat, open-r1);
- a one-command recipe that is cheap or runs on small hardware (Unsloth, TinyZero);
- a no-code UI (LlamaFactory);
- a headline benchmark win (DeepScaleR).

Reproduction repos spike and then get archived (open-r1, TinyZero).

## 4. What is common across the market

**What post-training services ship**
- **Together:** SFT and DPO ([docs](https://docs.together.ai/docs/preference-fine-tuning)).
- **Fireworks:** it **deprecated managed RFT** for a Training API plus its open-source Eval Protocol. Its docs tell users to test evaluators on full-credit, zero and malformed outputs, and to "inspect rollouts for reward hacking" ([docs](https://docs.fireworks.ai/fine-tuning/how-rft-works)).
- **Tinker:** LoRA-only, generally available since 2025-12-12 ([Thinking Machines](https://thinkingmachines.ai/news/tinker-general-availability/)).
- **Consolidation:** OpenPipe went to CoreWeave in Sept 2025 ([CoreWeave IR](https://investors.coreweave.com/news/news-details/2025/CoreWeave-to-Acquire-OpenPipe-Leader-in-Reinforcement-Learning/default.aspx)).
- **Common pattern:** LoRA adapters, a reward or evaluator function the user writes in Python, testing the eval first, and export to GGUF or Ollama.

**What local coding assistants need from a model**
- a FIM-trained base, since chat models do badly at FIM ([Copilot Arena](https://arxiv.org/abs/2502.09328v1));
- end-to-end latency under 500 ms ([Sweep](https://huggingface.co/sweepai/sweep-next-edit-1.5B));
- a context of 1.5k–8k tokens ([JetBrains](https://blog.jetbrains.com/blog/2024/04/04/full-line-code-completion-in-jetbrains-ides-all-you-need-to-know/), [Mellum](https://huggingface.co/JetBrains/Mellum-4b-base));
- Q8_0 or Q4_K_M GGUF quantisation ([llama.vscode](https://github.com/ggml-org/llama.vscode));
- knowing when *not* to suggest ([Cursor](https://cursor.com/blog/tab-rl)).

**Where ULTRON matches market practice**
- an execution sandbox with partial-credit reward (the SandboxFusion and verl pattern);
- an unbiased pass@k estimator;
- QLoRA, then GGUF, then Ollama;
- GRPO with an execution reward (the rllm/DeepCoder pattern).

**Where ULTRON is unusual**
- A **23-check adversarial suite for the reward itself.** No mainstream sandbox documents one.
- Measuring the fp32 logits tensor as the VRAM limit, and targeting a 4 GB GPU.

**Where ULTRON is off-market.** It targets HumanEval+/MBPP+ instruction generation with an instruct model. Editors use small models for FIM on base models, and use 7B+ for chat.

## 5. Ideas, ranked

**#1: an open "Tab-RL" recipe and a 0.5B/1.5B FIM model (recommended)**
- **Motive:** Cursor, Copilot and Sweep show that RL improves completion acceptance, but none of them publishes a reproducible small-model recipe. RLinf's FIM RL run used an LLM judge and acceptance from Continue, and reported no SAFIM score ([RLinf](https://rlinf.readthedocs.io/en/latest/rst_source/resources/blog/build_a_coding_online_rl_case.html)).
- **Users:** people who run Continue, llama.vscode or Ollama, and offline or air-gapped teams.
- **Outputs:**
  - the recipe repo;
  - GGUF files and `ollama run` tags;
  - a Continue config;
  - a model card with the before/after table.
- **Techniques:**
  - Mask AST spans in code that has tests, to make executable FIM tasks.
  - GRPO with these rewards:
    - the ULTRON sandbox's test fraction;
    - a tree-sitter parse of prefix + middle + suffix;
    - a length penalty and a Cursor-style abstention term (+a correct, −b wrong, 0 empty);
    - exact match / edit similarity for code that cannot be executed.
  - Optional DPO on pairs ranked by execution.
  - Model merging to recover CrossCodeEval scores.
- **Stack:** MLX on the M5 Pro for 1.5B (mlx-lm-lora GRPO, or a custom rollout loop because of the 0.02 it/s figure), and TRL with QLoRA on the 3050 for 0.5B.
- **Head-to-head benchmark:**
  - Primary: SAFIM average pass@1, re-measured locally against stock Qwen2.5-Coder (published baselines are 35.0 for 0.5B and 50.3 for 1.5B).
  - Guards: HumanEval-infilling single/multi/random span, and no more than a 1-point drop on CrossCodeEval or RepoEval EM (baselines 40.2 / 40.5).
  - Product metrics: p50/p95 latency in Ollama on both machines, mean tokens per completion, and shown-and-correct precision.
  - Win condition: 1.5B gains at least 3 SAFIM points with no regression, or the stretch goal, **0.5B-RL at or above stock 1.5B**. A same-size fine-tune has the same latency automatically, so the efficiency claim has to be the 0.5B result or fewer wasted tokens.
- **Feasibility:** FIM completions are short (tens of tokens), so rollouts are cheap. From ULTRON's bench (253 ms to first token, 115 tok/s), a 40-token completion takes about 0.6 s on the 3050.
- **Why it could earn stars:**
  - the "Copilot-style Tab, trained on a laptop" story;
  - a one-line Ollama install;
  - an audience that is clearly there (Sweep's HN thread reached 534 points).
- **Risks:**
  - Qwen or JetBrains could ship a new small FIM coder. The recipe is base-agnostic, so it can be re-run on that.
  - Training data could overlap with the eval sets; decontaminate against SAFIM.
- **Lanes:** post-training (core), evals and reliability.
- **Reuse:** about 70% of ULTRON — sandbox, pass@k, extraction code, QLoRA and serving benchmarks.

**#2: a reward-hack audit suite for code-RL verifiers**
- **Outputs:**
  - a pip-installable exploit corpus (`sys.exit`, `os._exit`, `__eq__`, conftest, monkeypatching, reading the tests, hard-coding);
  - natural false-positive probes (MBPP vs MBPP+);
  - a report on SandboxFusion, the human-eval execution guard, open-r1/TRL code rewards, the mlx-lm-lora reward example and verl's reward manager.
- **Metric:** the share of exploits each reward accepts, plus a canary GRPO run where a 0.5B policy finds an exploit under a weak reward but not under the hardened one.
- **Feasibility:** CPU only, so trivial.
- **Stars:** modest; this genre sits at 2 to 81 stars. The exception is if it finds a real bug in a popular framework.
- **Lanes:** evals and reliability, and agent scaffolding (ship it as an MCP tool).
- **Reuse:** about 90%.
- **How it fits #1:** do it as #1's first milestone.

**#3: a local autocomplete leaderboard of quality against latency**
- **What it does:** runs SAFIM and HumanEval-infilling through Ollama, llama.cpp and MLX at real quantisations on consumer machines, using Continue-style prompts. It plots pass@1 against p95 latency.
- **Gap:** I found no open leaderboard that reports both.
- **Lanes:** evals.
- **Reuse:** about 50%.
- **Risks:** upkeep, and a moderate number of stars.
- **How it fits #1:** it is #1's eval harness.

**#4: GRPO in under 4 GB**
- **Techniques:** chunked-vocabulary log-probs to avoid the 1.16 GiB logits tensor, no KL term, LoRA, 8-bit optimiser.
- **Metric:** peak VRAM, and the MBPP+ gain compared with Unsloth's 5 GB recipe.
- **Crowding:** Unsloth (79k stars) improves memory for a living and could close the gap in one release. The minimal-repo genre tops out around 2k stars.
- **Reuse:** about 40%.

**Not recommended: a GRPO trainer for MLX.** mlx-lm-lora and mlx-tune already exist, so contribute speed-ups upstream instead.

**Recommendation: #1, built in the order #2 → #3 → #1.** That order follows ULTRON's own rule of eval before training. It also fixes the off-market target, and it gives the user three things to show: an audit, a leaderboard and a model.

---

## UNVERIFIED

- **Continue's `qwen2.5-coder:1.5b-base` tag:** this recommendation came only from a search summary. The 3B research licence comes from a third-party page.
- **Tabby's recommended models** (StarCoder-1B/3B): from third-party guides.
- **Gemma figures:** Gemma 3 IT HumanEval (1B 41.5, 4B 71.3) and Gemma 4 E2B/E4B LiveCodeBench v6 (44.0 / 52.0) came from search summaries of the model cards.
- **Mellum 2** (12B-A2.5B): from a search snippet.
- **Other company and survey claims:** Predibase going to Rubrik (one M&A page); the Tinker price rise of July 2026 (a Beam blog); the Stack Overflow 2026 pulse figure (agent use at work 59%); Tabnine air-gapped demand (vendor and review sites only).
- **Unsloth Studio on Mac:** its docs are ambiguous about Mac training.
- **Growth figures:** these are lifetime averages, not recent rates.
- **My estimates:** ULTRON's 0.6 s completion figure is my arithmetic, and the 253 ms prompt length is unknown. The ~70/90/50/40% reuse shares are my estimates.
- **GRPO for 1.5B on 4 GB:** unverified (Unsloth gives about 5 GB as the floor).
