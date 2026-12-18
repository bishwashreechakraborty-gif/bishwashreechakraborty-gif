"""Comprehensive test suite for scripts/update_profile_readme.py and workflow YAML."""

from __future__ import annotations

import json
import sys
import urllib.error
from io import BytesIO
from pathlib import Path
from unittest import mock

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import update_profile_readme as updater  # noqa: E402


def make_repo_entry(
    name: str,
    *,
    description: str = "",
    homepage: str | None = None,
    fork: bool = False,
    archived: bool = False,
    private: bool = False,
    size: int = 120,
    language: str | None = "Python",
    languages: dict[str, int] | None = None,
    topics: list[str] | None = None,
    readme: str = "",
    tree_paths: list[str] | None = None,
    manifests: dict[str, str] | None = None,
    pushed_at: str = "2026-12-01T10:00:00Z",
) -> dict:
    return {
        "name": name,
        "full_name": f"bishwashreechakraborty-gif/{name}",
        "html_url": f"https://github.com/bishwashreechakraborty-gif/{name}",
        "homepage": homepage,
        "description": description,
        "fork": fork,
        "archived": archived,
        "private": private,
        "size": size,
        "language": language,
        "topics": topics or [],
        "stargazers_count": 0,
        "forks_count": 0,
        "created_at": "2026-08-01T00:00:00Z",
        "updated_at": pushed_at,
        "pushed_at": pushed_at,
        "default_branch": "main",
        "_languages": languages if languages is not None else ({language: 25000} if language else {}),
        "_readme": readme,
        "_tree": [{"path": p, "type": "blob"} for p in (tree_paths or [])],
        "_manifests": manifests or {},
    }


SAMPLE_README_TEMPLATE = """# Header Preserved

Intro text that must never change.

<!-- FEATURED_PROJECTS_START -->
Placeholder
<!-- FEATURED_PROJECTS_END -->

## Footer Preserved

Footer content that must never change.
"""


def test_discovery_pagination_and_private_filtering():
    page1 = [{"name": f"repo-{i}", "private": False} for i in range(100)]
    page2 = [
        {"name": "repo-100", "private": False},
        {"name": "secret-private-repo", "private": True},
    ]

    client = updater.GitHubClient(token="dummy")
    with mock.patch.object(client, "get_json", side_effect=[page1, page2]) as mocked:
        repos = client.list_public_repos("bishwashreechakraborty-gif")

    assert mocked.call_count == 2
    assert len(repos) == 101
    assert all(not r["private"] for r in repos)
    assert all(r["name"] != "secret-private-repo" for r in repos)


def test_scoring_ranking_and_exclusions(tmp_path: Path):
    readme_path = tmp_path / "README.md"
    inv_path = tmp_path / "projects.json"
    readme_path.write_text(SAMPLE_README_TEMPLATE, encoding="utf-8")

    bundle = [
        # Profile repo (must be excluded)
        make_repo_entry("bishwashreechakraborty-gif", tree_paths=["README.md"], readme="# Profile"),
        # Forked repo (must be excluded)
        make_repo_entry(
            "github-readme-stats",
            fork=True,
            description="Forked stats",
            tree_paths=["src/index.js", "package.json"],
            readme="# Stats\n" * 50,
        ),
        # Empty repo (must be excluded)
        make_repo_entry("empty-sandbox", size=0, language=None, languages={}, tree_paths=[], readme=""),
        # Unfinished AI repo with ModelCard TODOs & untrained note (must be in_progress, not featured)
        make_repo_entry(
            "PhishGuard-AI",
            description="AI-Powered Phishing Website Detection System",
            tree_paths=["app/__init__.py", "app/routes/api.py", "MODEL_CARD.md", "DEVELOPMENT_LOG.md", "requirements.txt", "tests/test_app.py"],
            manifests={
                "requirements.txt": "Flask>=3.0\npytest>=8.0\n",
                "MODEL_CARD.md": "Status: Template initialized. No local model has been trained yet.\nTODO\nTODO\nTODO\nTODO\n",
                "DEVELOPMENT_LOG.md": "No ML models have been trained, no datasets have been downloaded.",
            },
            readme="# PhishGuard AI\n\n## Objectives\nOffline phishing detection.",
        ),
        # Minimal lab / exercise repos (must not be featured)
        make_repo_entry(
            "devops-lab",
            description="",
            tree_paths=["app.py", "calculator.py", "hello.py", "Dockerfile", "node_modules/pkg/index.js"],
            readme="# DevOps Lab Project",
        ),
        make_repo_entry(
            "simple-calculator-js",
            description="A basic calculator",
            language="JavaScript",
            languages={"JavaScript": 800, "HTML": 500},
            tree_paths=["index.html", "script.js", "style.css", "README.md"],
            readme="# Simple Calculator\nBasic JS calculator.",
        ),
    ]

    # Add 7 complete, high-quality projects
    for idx in range(1, 8):
        bundle.append(
            make_repo_entry(
                f"AI-Project-{idx}",
                description=f"End-to-end AI system number {idx} using PyTorch and FastAPI",
                homepage="https://example-demo.vercel.app" if idx == 1 else None,
                languages={"Python": 40000, "TypeScript": 15000},
                tree_paths=[
                    "src/main.py", "src/model.py", "src/pipeline.py", "src/api.py",
                    "src/utils.py", "frontend/App.tsx", "tests/test_pipeline.py",
                    "requirements.txt", "Dockerfile", "README.md",
                ],
                manifests={"requirements.txt": "fastapi\ntorch\nopencv-python\npytest\n"},
                readme=f"# AI Project {idx}\n\n## Overview\nComprehensive AI pipeline.\n\n## Architecture\nModular design.\n\n## Setup\nRun uvicorn.\n" + ("Details. " * 140),
                pushed_at=f"2026-12-0{idx}T10:00:00Z",
            )
        )

    result = updater.run_update(
        username="bishwashreechakraborty-gif",
        readme_path=readme_path,
        inventory_path=inv_path,
        raw_repos_bundle=bundle,
    )

    assert len(result["featured"]) == 7
    assert "PhishGuard-AI" not in result["featured"]
    assert "devops-lab" not in result["featured"]
    assert "simple-calculator-js" not in result["featured"]
    assert "empty-sandbox" not in result["featured"]
    assert "github-readme-stats" not in result["featured"]
    assert "bishwashreechakraborty-gif" not in result["featured"]

    readme_out = readme_path.read_text(encoding="utf-8")
    assert "# Header Preserved\n\nIntro text that must never change." in readme_out
    assert "## Footer Preserved\n\nFooter content that must never change." in readme_out
    assert "https://example-demo.vercel.app" in readme_out
    assert "Live Demo ↗" in readme_out
    assert 'colspan="2"' in readme_out
    assert '<td width="50%" valign="top"></td>' not in readme_out


def test_negated_tech_not_extracted():
    tech = updater.extract_tech_stack(
        languages={"Jupyter Notebook": 10000},
        topics=["pytorch", "mnist"],
        blobs=["digit.ipynb", "README.md"],
        manifests={},
        readme="Trains an MLP using PyTorch — no TensorFlow involved.",
        description="Digit recognition with PyTorch",
    )
    assert "PyTorch" in tech
    assert "TensorFlow" not in tech


def test_extract_key_features_from_bullets_tables_and_artifacts():
    bullet_readme = """
## Features
- **Image Recognition**: Classifies food items from uploaded images
- **Fuzzy Text Matching**: Handles typos and variations in manual entries
- **Allergen Detection**: Identifies common allergens based on ingredients
"""
    feats = updater.extract_key_features(bullet_readme, ["app.py"])
    assert len(feats) == 3
    assert any("Image Recognition" in f for f in feats)

    table_readme = """
## Implemented Features
| Feature | Description |
| :--- | :--- |
| **Register Student** | Form with full validation for student data |
| **Search** | Find students by ID or partial name match |
"""
    tfeats = updater.extract_key_features(table_readme, ["Main.java"])
    assert len(tfeats) == 2
    assert any("Register Student" in f for f in tfeats)

    fallback_feats = updater.extract_key_features("# Notebook", ["digit.ipynb", "best_digit_model.pth"])
    assert len(fallback_feats) == 2


def test_duplicate_prevention_and_max_cap():
    projects = [
        {
            "name": f"Project-{i}",
            "html_url": f"https://github.com/bishwashreechakraborty-gif/Project-{i}",
            "status": "active",
            "is_profile_repo": False,
            "is_fork": False,
            "is_archived": False,
            "is_empty": False,
            "maturity_status": "complete",
            "scores": {"total_score": 80.0 - i},
            "pushed_at": "2026-12-01T00:00:00Z",
        }
        for i in range(12)
    ]
    # Inject a duplicate name/URL entry
    projects.append(dict(projects[0]))

    selected = updater.select_featured_projects(projects)
    assert len(selected) == updater.MAX_FEATURED_PROJECTS
    names = [p["name"] for p in selected]
    assert len(names) == len(set(names))


def test_idempotency_and_removed_repo_history(tmp_path: Path):
    readme_path = tmp_path / "README.md"
    inv_path = tmp_path / "projects.json"
    readme_path.write_text(SAMPLE_README_TEMPLATE, encoding="utf-8")

    proj_a = make_repo_entry(
        "Alpha-Vision",
        description="Computer vision system with OpenCV",
        tree_paths=["src/app.py", "src/vision.py", "src/utils.py", "src/config.py", "tests/test_app.py", "requirements.txt", "README.md"],
        manifests={"requirements.txt": "opencv-python\nnumpy\npytest\n"},
        readme="# Alpha Vision\n\n## Features\nReal-time detection.\n\n## Setup\nRun python.\n" + ("Detail " * 120),
    )
    proj_b = make_repo_entry(
        "Beta-RAG",
        description="RAG assistant with FastAPI and LangChain",
        tree_paths=["app/main.py", "app/rag.py", "app/db.py", "app/schema.py", "tests/test_rag.py", "requirements.txt", "README.md"],
        manifests={"requirements.txt": "fastapi\nlangchain\nchromadb\npytest\n"},
        readme="# Beta RAG\n\n## Architecture\nVector search.\n\n## Usage\nRun API.\n" + ("Detail " * 120),
    )

    first = updater.run_update(
        username="bishwashreechakraborty-gif",
        readme_path=readme_path,
        inventory_path=inv_path,
        raw_repos_bundle=[proj_a, proj_b],
    )
    assert first["readme_changed"] is True
    assert first["inventory_changed"] is True

    # Second identical run must make zero changes
    second = updater.run_update(
        username="bishwashreechakraborty-gif",
        readme_path=readme_path,
        inventory_path=inv_path,
        raw_repos_bundle=[proj_a, proj_b],
    )
    assert second["readme_changed"] is False
    assert second["inventory_changed"] is False

    # Third run where Beta-RAG was deleted/renamed on GitHub: history preserved, marked removed
    third = updater.run_update(
        username="bishwashreechakraborty-gif",
        readme_path=readme_path,
        inventory_path=inv_path,
        raw_repos_bundle=[proj_a],
    )
    assert third["readme_changed"] is True
    inv_data = json.loads(inv_path.read_text(encoding="utf-8"))
    assert "Beta-RAG" in inv_data["repositories"]
    assert inv_data["repositories"]["Beta-RAG"]["status"] == "removed"
    assert inv_data["repositories"]["Beta-RAG"]["featured"] is False


def test_github_api_rate_limit_aborts_safely(tmp_path: Path):
    readme_path = tmp_path / "README.md"
    inv_path = tmp_path / "projects.json"
    readme_path.write_text(SAMPLE_README_TEMPLATE, encoding="utf-8")

    err = urllib.error.HTTPError(
        url="https://api.github.com/users/test/repos",
        code=403,
        msg="Forbidden",
        hdrs={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1797600000"},
        fp=BytesIO(b'{"message": "API rate limit exceeded"}'),
    )
    with mock.patch("urllib.request.urlopen", side_effect=err):
        with pytest.raises(updater.GitHubAPIError, match="rate limit exceeded"):
            updater.run_update(
                username="bishwashreechakraborty-gif",
                readme_path=readme_path,
                inventory_path=inv_path,
                allow_gh_cli=False,
            )

    # README must remain completely untouched
    assert readme_path.read_text(encoding="utf-8") == SAMPLE_README_TEMPLATE
    assert not inv_path.exists()


def test_github_actions_workflow_yaml_valid():
    workflow_path = REPO_ROOT / ".github" / "workflows" / "update-profile-readme.yml"
    assert workflow_path.exists()

    parsed = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert parsed["name"] == "Update GitHub Profile README"
    on_block = parsed.get("on") or parsed.get(True)
    assert "schedule" in on_block
    assert "workflow_dispatch" in on_block
    assert parsed["permissions"]["contents"] == "write"

    steps = parsed["jobs"]["sync-profile"]["steps"]
    commands = "\n".join(str(s.get("run", "")) for s in steps)
    assert "scripts/update_profile_readme.py" in commands
    assert "git diff --quiet" in commands
