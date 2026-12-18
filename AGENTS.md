# Persistent Agent Instructions — GitHub Profile Automation

This repository (`bishwashreechakraborty-gif`) powers the dynamic GitHub Profile README for `bishwashreechakraborty-gif`.

## Mandatory Profile Sync Rule for Antigravity & Coding Agents

Whenever you finish **creating, completing, or materially updating** a public project repository for `bishwashreechakraborty-gif` (including new features, completed ML/CV pipelines, new live deployments, or updated `README.md` documentation):

1. Refresh this profile repository by running:
   ```powershell
   python scripts/update_profile_readme.py
   ```
   (Use `--force` if you need to re-inspect every repository ignoring cached metadata signatures, or `--dry-run` to preview without writing files.)
2. Verify the generated diff in `README.md` and `data/projects.json`.
3. **Never push directly to GitHub** without first showing the user the changes and obtaining explicit approval.

## Architecture & Marker Safety

- **`scripts/update_profile_readme.py`**: Discovers all public repositories via paginated GitHub REST API calls, inspects languages, directory trees, manifests, and READMEs, scores each repository on complexity, originality, usefulness, completeness, documentation, and career relevance, and curates the top **6–8** completed projects.
- **`data/projects.json`**: Persistent project inventory preserving discovery history, score breakdowns, maturity status (`complete`, `in_progress`, `learning_exercise`, `excluded`), and removed-repo records.
- **`README.md` Markers**:
  - Only content between `<!-- FEATURED_PROJECTS_START -->` and `<!-- FEATURED_PROJECTS_END -->` is machine-managed.
  - Never manually hardcode projects inside the marker block, and never overwrite unrelated README sections (`About Me`, `Technical Arsenal`, `GitHub Analytics`, `Currently Exploring`, `Certifications & Achievements`, `Connect With Me`).

## Quality & Security Guardrails

- **No Private Data**: Never include private repositories, API keys, tokens, passwords, or secrets in `README.md`, `data/projects.json`, logs, or commits.
- **No Fabricated Claims**: Never invent project features, tech stack items, metrics, screenshots, or live demo URLs. Live demo links are included only when verified in repository metadata.
- **No Unfinished Stubs as Completed Work**: Repositories with explicit unimplemented/untrained-model markers (e.g., `TODO` model cards, `ModelNotTrainedError`, empty repos) are classified as `in_progress` or `excluded` until real implementation is completed.
- **Testing**: Run `pytest tests/` after any edit to `scripts/update_profile_readme.py` or `.github/workflows/update-profile-readme.yml`.

## Scheduled vs. Immediate Updates

- **Scheduled Sync**: `.github/workflows/update-profile-readme.yml` runs daily at `02:00 UTC` via GitHub Actions and supports manual `workflow_dispatch`.
- **Cross-Repository Events**: Cross-repository instant triggering is **not** automatically installed on other repositories; project repositories only trigger immediate updates if you run `scripts/update_profile_readme.py` locally/via Antigravity or explicitly add a `repository_dispatch` workflow in those repositories.
