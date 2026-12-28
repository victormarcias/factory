# Review models

Models for the PR Agent review, by the API key that each one needs. The costs
are estimates per million tokens, as of December 2026.

| API key             | Recommended model            | Profile in code review                                                                                                                                    | Estimated cost              |
| ------------------- | ---------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------- |
| `ANTHROPIC_API_KEY` | Claude Sonnet 5.6 / Opus 5.6 | **The best balance.** High precision and an excellent grasp of the context and rules of the repo, with very few false positives.                          | Medium ($2–$4, input)       |
| `OPENAI_API_KEY`    | GPT-6.3 Astra / GPT-6.2 Sol  | **Maximum detection or maximum precision.** Astra leads in finding the most critical bugs. Sol is the most conservative, with almost no noise.            | High (Astra) / Medium (Sol) |
| `ZAI_API_KEY`       | GLM 5.3 / 5.4                | **A surprise in quality for the price.** In PR review benchmarks it beats several closed models at detecting real errors, at a fraction of the cost.      | Low (~$2.1)                 |
| `DEEPSEEK_API_KEY`  | DeepSeek V4 Pro / V4.1 Flash | **Ideal for high volume.** It catches a great many bugs (very high recall), but tends to leave more suggested comments to filter.                         | Very low ($0.10–$1.30)      |
| `MOONSHOT_API_KEY`  | Kimi K3.1 Pro                | **Huge contexts.** Very good for enormous pull requests or monoliths, where many files are analyzed at once.                                              | Low (~$2.2)                 |
| `GEMINI_API_KEY`    | Gemini 4 Neon / Carbon       | **Strong in logic and multimodality.** Very fast and precise, especially useful with an ecosystem on Google Cloud or UI screenshots in the pull requests. | Medium ($3–$4)              |

The model is set in `config.model` of
[pr_agent.yml](../.github/workflows/pr_agent.yml), and its key is a secret of
the GitHub repo.
