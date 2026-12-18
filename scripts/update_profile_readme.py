#!/usr/bin/env python3
"""Intelligent GitHub Profile README & Project Inventory Updater.

Discovers public GitHub repositories via the GitHub REST API (with pagination),
inspects repository metadata, languages, directory trees, manifests, and README
files, scores each project across six engineering and career-relevance axes,
persists full history in ``data/projects.json``, and safely updates only the
``<!-- FEATURED_PROJECTS_START -->`` ... ``<!-- FEATURED_PROJECTS_END -->``
section of ``README.md``.

Designed to run both locally (standalone or via Antigravity workflows) and
automatically inside GitHub Actions using only the Python standard library.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_USERNAME = "bishwashreechakraborty-gif"
MIN_FEATURED_PROJECTS = 6
MAX_FEATURED_PROJECTS = 8
MIN_FEATURED_SCORE = 50.0

MARKER_START = "<!-- FEATURED_PROJECTS_START -->"
MARKER_END = "<!-- FEATURED_PROJECTS_END -->"

NOISE_PATH_SEGMENTS = (
    "node_modules/",
    "__pycache__/",
    ".git/",
    ".venv/",
    "venv/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "dist/",
    "build/",
    ".next/",
    "out/",
)

SOURCE_EXTENSIONS = {
    ".py", ".ipynb", ".js", ".jsx", ".ts", ".tsx", ".java", ".cpp", ".cc",
    ".cxx", ".c", ".h", ".hpp", ".html", ".css", ".sql", ".sh", ".ps1",
}

MANIFEST_BASENAMES = {
    "requirements.txt",
    "pyproject.toml",
    "package.json",
    "Dockerfile",
    "docker-compose.yml",
    "MODEL_CARD.md",
    "DEVELOPMENT_LOG.md",
    "IMPLEMENTATION_CHECKLIST.md",
}

TECH_DISPLAY_MAP = {
    "python": "Python",
    "typescript": "TypeScript",
    "javascript": "JavaScript",
    "java": "Java",
    "c++": "C++",
    "c": "C",
    "html": "HTML5",
    "css": "CSS3",
    "jupyter notebook": "Jupyter",
    "dockerfile": "Docker",
    "fastapi": "FastAPI",
    "flask": "Flask",
    "react": "React",
    "vite": "Vite",
    "tailwindcss": "Tailwind CSS",
    "framer-motion": "Framer Motion",
    "pytorch": "PyTorch",
    "torch": "PyTorch",
    "tensorflow": "TensorFlow",
    "opencv": "OpenCV",
    "opencv-python": "OpenCV",
    "mediapipe": "MediaPipe",
    "albumentations": "Albumentations",
    "transformers": "Hugging Face",
    "scikit-learn": "Scikit-learn",
    "langgraph": "LangGraph",
    "langchain": "LangChain",
    "langchain-google-genai": "Gemini API",
    "chromadb": "ChromaDB",
    "sentence-transformers": "Sentence-Transformers",
    "networkx": "NetworkX",
    "numpy": "NumPy",
    "pandas": "Pandas",
    "sqlalchemy": "SQLAlchemy",
    "alembic": "Alembic",
    "psycopg": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "sqlite": "SQLite",
    "pydantic": "Pydantic",
    "rapidfuzz": "RapidFuzz",
    "customtkinter": "CustomTkinter",
    "pillow": "Pillow",
    "jinja2": "Jinja2",
    "pytest": "Pytest",
    "vitest": "Vitest",
    "swing": "Java Swing",
    "grad-cam": "Grad-CAM (XAI)",
    "unet": "U-Net",
    "u-net": "U-Net",
    "resnet": "ResNet / CNN",
    "efficientnet": "EfficientNet",
    "densenet": "DenseNet",
    "reportlab": "ReportLab",
    "recharts": "Recharts",
    "xgboost": "XGBoost",
    "shap": "SHAP",
    "tailwindcss": "Tailwind CSS",
    "framer-motion": "Framer Motion",
    "fpdf2": "FPDF2",
}

SECONDARY_TECH_LABELS = {"HTML5", "CSS3", "Mako"}

GENERIC_EXERCISE_PATTERNS = (
    "calculator",
    "todo-list",
    "to-do",
    "form-validation",
    "registration-form",
    "tic-tac-toe",
    "snake_game",
    "snake-game",
    "learning-journey",
    "demo-pipeline",
    "devops-lab",
    "student-management-system",
    "library-management-system",
    "bank-management",
)

AI_CV_KEYWORDS = (
    "ai", "ml", "machine learning", "deep learning", "computer vision",
    "neural network", "pytorch", "tensorflow", "opencv", "mediapipe",
    "segmentation", "classification", "grad-cam", "explainable", "rag",
    "langgraph", "langchain", "multi-agent", "transformers", "llm", "mnist",
    "tumor", "mri", "phishing", "food", "cloak", "career",
)

LOGGER = logging.getLogger("profile_updater")


class GitHubAPIError(RuntimeError):
    """Raised when the GitHub API fails or hits an unrecoverable rate limit."""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_github_token(explicit_token: str | None = None, allow_gh_cli: bool = True) -> str | None:
    """Resolve an optional GitHub token from args, environment, or gh CLI."""
    if explicit_token:
        return explicit_token.strip()
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    if allow_gh_cli:
        try:
            proc = subprocess.run(
                ["gh", "auth", "token"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return None


class GitHubClient:
    """Resilient, rate-limit-aware GitHub REST API v3 client."""

    def __init__(self, token: str | None = None, timeout: int = 20, max_retries: int = 2) -> None:
        self.token = token
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_url = "https://api.github.com"

    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": "bishwashree-profile-automation/1.0",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def get_json(self, path_or_url: str, allow_404: bool = False) -> Any:
        url = path_or_url if path_or_url.startswith("http") else f"{self.base_url}{path_or_url}"
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, headers=self._headers())
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    remaining = resp.headers.get("X-RateLimit-Remaining")
                    if remaining is not None and remaining.isdigit() and int(remaining) <= 5:
                        LOGGER.warning("GitHub API rate limit low: %s requests remaining", remaining)
                    raw = resp.read().decode("utf-8", errors="replace")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                if allow_404 and exc.code in (404, 409):
                    return None
                if exc.code in (403, 429):
                    remaining = exc.headers.get("X-RateLimit-Remaining")
                    reset_ts = exc.headers.get("X-RateLimit-Reset")
                    if remaining == "0" or "rate limit" in body.lower():
                        reset_hint = ""
                        if reset_ts and reset_ts.isdigit():
                            reset_dt = datetime.fromtimestamp(int(reset_ts), tz=timezone.utc)
                            reset_hint = f" (resets at {reset_dt.strftime('%Y-%m-%dT%H:%M:%SZ')})"
                        raise GitHubAPIError(
                            f"GitHub API rate limit exceeded on {url}{reset_hint}"
                        ) from exc
                if exc.code >= 500 and attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    last_error = exc
                    continue
                raise GitHubAPIError(f"GitHub API HTTP {exc.code} for {url}: {body[:200]}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise GitHubAPIError(f"GitHub API request failed for {url}: {exc}") from exc

        raise GitHubAPIError(f"GitHub API request failed for {url}: {last_error}")

    def list_public_repos(self, username: str) -> list[dict[str, Any]]:
        """Fetch all public owner repositories using pagination."""
        repos: list[dict[str, Any]] = []
        page = 1
        while True:
            endpoint = f"/users/{urllib.parse.quote(username)}/repos?per_page=100&page={page}&type=owner&sort=updated"
            batch = self.get_json(endpoint)
            if not isinstance(batch, list):
                raise GitHubAPIError(f"Unexpected repository list payload on page {page}")
            if not batch:
                break
            for item in batch:
                # Safety guard: never allow private repositories
                if not item.get("private", False):
                    repos.append(item)
            if len(batch) < 100:
                break
            page += 1
        return repos

    def get_languages(self, username: str, repo_name: str) -> dict[str, int]:
        data = self.get_json(f"/repos/{username}/{repo_name}/languages", allow_404=True)
        return data if isinstance(data, dict) else {}

    def get_readme(self, username: str, repo_name: str) -> str:
        data = self.get_json(f"/repos/{username}/{repo_name}/readme", allow_404=True)
        if not isinstance(data, dict) or not data.get("content"):
            return ""
        try:
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        except Exception:
            return ""

    def get_tree(self, username: str, repo_name: str, branch: str) -> list[dict[str, Any]]:
        encoded_branch = urllib.parse.quote(branch or "main", safe="")
        data = self.get_json(
            f"/repos/{username}/{repo_name}/git/trees/{encoded_branch}?recursive=1",
            allow_404=True,
        )
        if not isinstance(data, dict):
            return []
        return data.get("tree", []) if isinstance(data.get("tree"), list) else []

    def get_file_content(self, username: str, repo_name: str, path: str) -> str:
        encoded_path = "/".join(urllib.parse.quote(seg, safe="") for seg in path.split("/"))
        data = self.get_json(f"/repos/{username}/{repo_name}/contents/{encoded_path}", allow_404=True)
        if not isinstance(data, dict) or not data.get("content"):
            return ""
        try:
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        except Exception:
            return ""


def compute_metadata_signature(repo: dict[str, Any]) -> str:
    """Create a deterministic signature for detecting repo changes."""
    payload = {
        "name": repo.get("name"),
        "description": repo.get("description") or "",
        "homepage": repo.get("homepage") or "",
        "fork": bool(repo.get("fork", False)),
        "archived": bool(repo.get("archived", False)),
        "size": repo.get("size", 0),
        "default_branch": repo.get("default_branch", "main"),
        "pushed_at": repo.get("pushed_at") or "",
        "updated_at": repo.get("updated_at") or "",
        "topics": sorted(repo.get("topics") or []),
        "language": repo.get("language") or "",
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def is_noise_path(path: str) -> bool:
    norm = path.replace("\\", "/")
    if any(seg in norm for seg in NOISE_PATH_SEGMENTS):
        return True
    if norm.endswith((".class", ".pyc", ".pyo")):
        return True
    return False


def normalize_verified_homepage(homepage: str | None, html_url: str) -> str | None:
    """Return a clean live demo URL only when verified as a valid external web link."""
    if not homepage:
        return None
    url = homepage.strip()
    if not url.startswith(("https://", "http://")):
        return None
    parsed = urllib.parse.urlparse(url)
    if not parsed.netloc:
        return None
    # Ignore placeholder or self-referential GitHub repository URLs
    if url.rstrip("/").lower() == html_url.rstrip("/").lower():
        return None
    if parsed.netloc.lower() in ("github.com", "www.github.com") and "#readme" in url.lower():
        return None
    return url


def extract_tech_stack(
    languages: dict[str, int],
    topics: list[str],
    blobs: list[str],
    manifests: dict[str, str],
    readme: str,
    description: str,
) -> list[str]:
    """Extract grounded technology names from actual repository evidence."""
    found: list[str] = []
    seen: set[str] = set()

    def add_tech(label: str) -> None:
        key = label.lower()
        if key not in seen:
            seen.add(key)
            found.append(label)

    # 1. Verified GitHub languages (primary languages first; ignore helper scripts if small share)
    sorted_langs = sorted(languages.items(), key=lambda kv: kv[1], reverse=True)
    total_lang_bytes = sum(languages.values()) or 1
    for lang, byte_count in sorted_langs:
        mapped = TECH_DISPLAY_MAP.get(lang.lower())
        if mapped and mapped not in SECONDARY_TECH_LABELS:
            # Skip minor helper language (e.g., helper Python scripts in a JS portfolio) until after core frameworks
            if byte_count / total_lang_bytes >= 0.25 or len(sorted_langs) == 1:
                add_tech(mapped)

    # 2. Manifests (detect frozen pip exports >= 25 pinned lines so unused freeze deps aren't overstated)
    curated_manifests: list[str] = []
    frozen_manifests: list[str] = []
    for path, content in manifests.items():
        if Path(path).name.lower() == "requirements.txt":
            pinned = sum(1 for ln in content.splitlines() if "==" in ln and not ln.strip().startswith("#"))
            if pinned >= 25:
                frozen_manifests.append(content.lower())
                continue
        curated_manifests.append(content.lower())

    manifest_blob = "\n".join(curated_manifests)
    frozen_blob = "\n".join(frozen_manifests)
    readme_desc_lower = f"{description}\n{readme}\n{' '.join(topics)}".lower()

    manifest_probes = [
        ("fastapi", "FastAPI"),
        ("flask", "Flask"),
        ("torch", "PyTorch"),
        ("tensorflow", "TensorFlow"),
        ("opencv", "OpenCV"),
        ("mediapipe", "MediaPipe"),
        ("langgraph", "LangGraph"),
        ("react", "React"),
        ("psycopg", "PostgreSQL"),
        ("chromadb", "ChromaDB"),
        ("scikit-learn", "Scikit-learn"),
        ("albumentations", "Albumentations"),
        ("transformers", "Hugging Face"),
        ("langchain-google-genai", "Gemini API"),
        ("langchain", "LangChain"),
        ("sentence-transformers", "Sentence-Transformers"),
        ("networkx", "NetworkX"),
        ("sqlalchemy", "SQLAlchemy"),
        ("alembic", "Alembic"),
        ("rapidfuzz", "RapidFuzz"),
        ("customtkinter", "CustomTkinter"),
        ("vite", "Vite"),
        ("tailwindcss", "Tailwind CSS"),
        ("framer-motion", "Framer Motion"),
        ("numpy", "NumPy"),
        ("pandas", "Pandas"),
        ("pytest", "Pytest"),
        ("vitest", "Vitest"),
    ]
    for needle, label in manifest_probes:
        pattern = rf"(?<![a-z0-9_-]){re.escape(needle)}(?![a-z0-9_-])"
        in_curated = bool(re.search(pattern, manifest_blob))
        in_frozen_and_readme = bool(
            frozen_blob
            and re.search(pattern, frozen_blob)
            and re.search(rf"(?<![a-z0-9_-]){re.escape(label.lower().split()[0])}(?![a-z0-9_-])", readme_desc_lower)
        )
        if in_curated or in_frozen_and_readme:
            add_tech(label)

    # 3. Structural & README/Description evidence (strict word/hyphen boundaries + negation guard)
    blobs_lower = [b.lower() for b in blobs]
    if any("dockerfile" in b for b in blobs_lower):
        add_tech("Docker")
    if any(".github/workflows/" in b for b in blobs_lower):
        add_tech("GitHub Actions")
    if any(b.endswith(".ipynb") for b in blobs_lower):
        add_tech("Jupyter")
    if any("swing" in t.lower() for t in topics) or ("swing" in (readme + " " + description).lower() and "Java" in found):
        add_tech("Java Swing")

    for needle, label in (
        ("pytorch", "PyTorch"),
        ("tensorflow", "TensorFlow"),
        ("opencv", "OpenCV"),
        ("mediapipe", "MediaPipe"),
        ("fastapi", "FastAPI"),
        ("flask", "Flask"),
        ("grad-cam", "Grad-CAM (XAI)"),
        ("u-net", "U-Net"),
        ("resnet", "ResNet / CNN"),
        ("efficientnet", "EfficientNet"),
        ("densenet", "DenseNet"),
        ("postgresql", "PostgreSQL"),
        ("sqlite", "SQLite"),
        ("mnist", "MNIST"),
    ):
        match = re.search(rf"(?<![a-z0-9_-]){re.escape(needle)}(?![a-z0-9_-])", readme_desc_lower)
        if match:
            prefix = readme_desc_lower[max(0, match.start() - 20) : match.start()]
            if re.search(r"\b(?:no|not|without|instead of)\s+$", prefix):
                continue
            add_tech(label)

    # 4. Append remaining languages (including secondary markup/scripting)
    for lang, _bytes in sorted_langs:
        mapped = TECH_DISPLAY_MAP.get(lang.lower())
        if mapped:
            add_tech(mapped)

    return found[:10]


def detect_unfinished_signals(
    repo_name: str,
    size_kb: int,
    clean_blobs: list[str],
    source_blobs: list[str],
    readme: str,
    manifests: dict[str, str],
) -> tuple[list[str], float]:
    """Identify explicit unfinished, foundation-only, or stub signals.

    Returns ``(signals, penalty_points)`` where ``penalty_points`` reduces the
    implementation completeness score when a repo is clearly not yet working.
    """
    signals: list[str] = []
    penalty = 0.0

    if size_kb == 0 and len(source_blobs) <= 2:
        signals.append("minimal_zero_kb_repo")
        penalty += 12.0

    if len(clean_blobs) <= 1:
        signals.append("empty_or_readme_only")
        penalty += 18.0

    dev_log = ""
    model_card = ""
    checklist = ""
    for path, content in manifests.items():
        base = Path(path).name.upper()
        if base == "DEVELOPMENT_LOG.MD":
            dev_log = content.lower()
        elif base == "MODEL_CARD.MD":
            model_card = content.lower()
        elif base == "IMPLEMENTATION_CHECKLIST.MD":
            checklist = content
    readme_lower = readme.lower()

    unfinished_phrases = (
        "no ml models have been trained",
        "no local model has been trained",
        "template initialized",
        "not started",
        "work in progress",
        "under construction",
        "coming soon",
    )
    combined_docs = f"{dev_log}\n{model_card}\n{readme_lower}"
    for phrase in unfinished_phrases:
        if phrase in combined_docs:
            signals.append(f"doc_marker:{phrase}")
            penalty += 10.0

    todo_count = len(re.findall(r"\btodo\b", model_card))
    if todo_count >= 4:
        signals.append(f"model_card_todos:{todo_count}")
        penalty += 10.0

    if checklist:
        checked = len(re.findall(r"- \[x\]", checklist, flags=re.IGNORECASE))
        unchecked = len(re.findall(r"- \[ \]", checklist))
        total_items = checked + unchecked
        if total_items >= 5 and (checked / total_items) < 0.35:
            signals.append(f"low_checklist_completion:{checked}/{total_items}")
            penalty += 8.0

    # If repo claims to be an AI/ML project in name/description but has zero ML/DL/CV libs in manifests & notebooks
    is_ml_named = any(k in repo_name.lower() for k in ("ai", "ml", "phish", "brain", "food", "digit"))
    has_ml_artifact = any(
        b.endswith((".ipynb", ".pth", ".pt", ".h5", ".onnx", ".joblib", ".pkl"))
        for b in clean_blobs
    )
    manifest_text = "\n".join(manifests.values()).lower()
    has_ml_dep = any(
        dep in manifest_text
        for dep in ("torch", "tensorflow", "scikit-learn", "opencv", "transformers", "langgraph", "xgboost")
    )
    if is_ml_named and not has_ml_artifact and not has_ml_dep and not readme_lower.strip():
        signals.append("ml_named_without_ml_artifacts")
        penalty += 8.0

    # Cap total penalty at 20 (max implementation completeness points)
    return signals, min(penalty, 20.0)


def classify_and_score_repo(
    repo: dict[str, Any],
    languages: dict[str, int],
    readme: str,
    tree: list[dict[str, Any]],
    manifests: dict[str, str],
    username: str,
) -> dict[str, Any]:
    """Analyze a single public repository and compute deterministic quality scores."""
    name = repo["name"]
    name_lower = name.lower()
    description = (repo.get("description") or "").strip()
    html_url = repo["html_url"]
    homepage = normalize_verified_homepage(repo.get("homepage"), html_url)
    topics = repo.get("topics") or []
    is_fork = bool(repo.get("fork", False))
    is_archived = bool(repo.get("archived", False))
    size_kb = int(repo.get("size", 0))

    all_blobs = [item["path"] for item in tree if item.get("type") == "blob" and item.get("path")]
    clean_blobs = [p for p in all_blobs if not is_noise_path(p)]
    source_blobs = [
        p for p in clean_blobs
        if Path(p).suffix.lower() in SOURCE_EXTENSIONS
    ]
    test_blobs = [
        p for p in clean_blobs
        if "test" in Path(p).name.lower() or "/tests/" in f"/{p.lower()}"
    ]

    is_profile_repo = name_lower == username.lower()
    is_empty = len(clean_blobs) == 0 or (size_kb == 0 and len(source_blobs) == 0)

    tech_stack = extract_tech_stack(
        languages=languages,
        topics=topics,
        blobs=clean_blobs,
        manifests=manifests,
        readme=readme,
        description=description,
    )

    unfinished_signals, unfinished_penalty = detect_unfinished_signals(
        repo_name=name,
        size_kb=size_kb,
        clean_blobs=clean_blobs,
        source_blobs=source_blobs,
        readme=readme,
        manifests=manifests,
    )

    is_exercise_name = any(pat in name_lower for pat in GENERIC_EXERCISE_PATTERNS)
    is_minimal_lab = (
        len(readme.strip()) < 200
        and not description
        and (len(source_blobs) <= 8 or "lab" in name_lower or "demo" in name_lower)
    )

    # Immediate exclusions
    if is_profile_repo or is_fork or is_archived or is_empty:
        maturity_status = "excluded"
        scores = {
            "technical_complexity": 0.0,
            "originality": 0.0,
            "practical_usefulness": 0.0,
            "implementation_completeness": 0.0,
            "documentation_quality": 0.0,
            "career_relevance": 0.0,
            "total_score": 0.0,
        }
    else:
        # 1. Technical Complexity (0 - 25)
        top_dirs = {p.split("/")[0] for p in clean_blobs if "/" in p}
        sub_dirs = {p.rsplit("/", 1)[0] for p in source_blobs if "/" in p}
        code_bytes = sum(languages.values())
        complexity = 0.0
        complexity += min(len(source_blobs) / 2.5, 9.0)
        complexity += min(len(sub_dirs) * 1.4, 6.0)
        complexity += min(len(tech_stack) * 1.0, 6.0)
        if code_bytes >= 50000:
            complexity += 3.0
        elif code_bytes >= 20000:
            complexity += 2.5
        elif code_bytes >= 5000:
            complexity += 1.5
        if any("dockerfile" in b.lower() for b in clean_blobs) or any(
            ".github/workflows/" in b.lower() for b in clean_blobs
        ):
            complexity += 1.5
        complexity = round(min(complexity, 25.0), 2)

        # 2. Originality (0 - 15)
        originality = 12.0
        if is_exercise_name:
            originality = 3.0
        elif len(source_blobs) <= 2 and len(top_dirs) == 0 and not any(
            b.lower().endswith(".ipynb") for b in clean_blobs
        ):
            originality = 5.0
        elif len(tech_stack) >= 5 and (len(source_blobs) >= 8 or code_bytes >= 50000):
            originality = 14.5
        if is_minimal_lab:
            originality = min(originality, 4.0)
        originality = round(min(max(originality, 0.0), 15.0), 2)

        # 3. Practical Usefulness (0 - 15)
        usefulness = 4.0
        if homepage:
            usefulness += 4.5
        if any(b.lower().endswith(("app.py", "main.py", "main.java", "index.html", "package.json")) for b in clean_blobs):
            usefulness += 3.5
        if any(b.lower().endswith(".ipynb") for b in clean_blobs) and any(
            b.lower().endswith((".pth", ".pt", ".h5")) for b in clean_blobs
        ):
            usefulness += 4.5
        if len(source_blobs) >= 8:
            usefulness += 2.5
        if is_exercise_name or is_minimal_lab:
            usefulness = min(usefulness, 5.0)
        usefulness = round(min(usefulness, 15.0), 2)

        # 4. Implementation Completeness (0 - 20)
        completeness = 4.0
        if len(source_blobs) >= 10:
            completeness += 6.0
        elif len(source_blobs) >= 4:
            completeness += 4.0
        elif len(source_blobs) >= 1:
            completeness += 2.0
        if manifests:
            completeness += 4.0
        if any(b.lower().endswith((".pth", ".pt", ".h5")) for b in clean_blobs):
            completeness += 3.0
        if test_blobs:
            completeness += 4.0
        if len(clean_blobs) >= 8:
            completeness += 2.0
        completeness = max(0.0, completeness - unfinished_penalty)
        completeness = round(min(completeness, 20.0), 2)

        # 5. Documentation Quality (0 - 15)
        doc_score = 0.0
        readme_len = len(readme.strip())
        if readme_len >= 2500:
            doc_score += 8.0
        elif readme_len >= 1000:
            doc_score += 6.0
        elif readme_len >= 300:
            doc_score += 3.5
        elif readme_len > 0:
            doc_score += 1.0
        headings = len(re.findall(r"^#{1,3}\s+", readme, flags=re.MULTILINE))
        doc_score += min(headings * 0.8, 4.0)
        if description:
            doc_score += 2.0
        if any(b.endswith(("ARCHITECTURE.md", "GUIDE.md", "report.pdf", "DATABASE_SCHEMA.md")) for b in clean_blobs):
            doc_score += 1.0
        doc_score = round(min(doc_score, 15.0), 2)

        # 6. Career Relevance (0 - 10)
        combined_text = f"{name_lower} {description.lower()} {' '.join(topics).lower()} {' '.join(tech_stack).lower()}"
        ai_hits = sum(1 for kw in AI_CV_KEYWORDS if re.search(rf"\b{re.escape(kw)}\b", combined_text))
        if ai_hits >= 3:
            career = 10.0
        elif ai_hits >= 1:
            career = 7.5
        elif any(t in ("React", "TypeScript", "FastAPI", "Java Swing", "Docker") for t in tech_stack):
            career = 6.5
        else:
            career = 3.0
        if is_exercise_name:
            career = min(career, 3.0)
        career = round(min(career, 10.0), 2)

        total_score = round(
            complexity + originality + usefulness + completeness + doc_score + career,
            2,
        )

        if unfinished_penalty >= 12.0:
            maturity_status = "in_progress"
        elif is_exercise_name or is_minimal_lab:
            maturity_status = "learning_exercise"
        elif total_score >= MIN_FEATURED_SCORE:
            maturity_status = "complete"
        else:
            maturity_status = "in_progress"

        scores = {
            "technical_complexity": complexity,
            "originality": originality,
            "practical_usefulness": usefulness,
            "implementation_completeness": completeness,
            "documentation_quality": doc_score,
            "career_relevance": career,
            "total_score": total_score,
        }

    summary = build_concise_summary(name, description, readme, tech_stack)
    key_features = extract_key_features(readme=readme, clean_blobs=clean_blobs)

    return {
        "name": name,
        "full_name": repo.get("full_name", f"{username}/{name}"),
        "html_url": html_url,
        "homepage": homepage,
        "description": description,
        "summary": summary,
        "key_features": key_features,
        "primary_language": repo.get("language"),
        "languages": languages,
        "topics": topics,
        "tech_stack": tech_stack,
        "is_fork": is_fork,
        "is_archived": is_archived,
        "is_empty": is_empty,
        "is_profile_repo": is_profile_repo,
        "size_kb": size_kb,
        "stargazers_count": int(repo.get("stargazers_count", 0)),
        "forks_count": int(repo.get("forks_count", 0)),
        "source_file_count": len(source_blobs),
        "total_clean_file_count": len(clean_blobs),
        "has_tests": bool(test_blobs),
        "has_readme": bool(readme.strip()),
        "unfinished_signals": unfinished_signals,
        "maturity_status": maturity_status,
        "scores": scores,
        "created_at": repo.get("created_at"),
        "updated_at": repo.get("updated_at"),
        "pushed_at": repo.get("pushed_at"),
        "default_branch": repo.get("default_branch", "main"),
        "metadata_signature": compute_metadata_signature(repo),
        "status": "active",
    }


def build_concise_summary(name: str, description: str, readme: str, tech_stack: list[str]) -> str:
    """Create a factual, concise project description from verified metadata and README."""
    # Extract first clean prose paragraph from README when available
    readme_intro = ""
    for line in readme.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "!", "[", "<", "---", "```", "|", ">", "*", "-")):
            continue
        cleaned = re.sub(r"\*\*|\*|`|\[([^\]]+)\]\([^)]+\)", r"\1", s)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if len(cleaned) >= 40 and "table of contents" not in cleaned.lower():
            readme_intro = cleaned
            break

    # Prefer README overview when description is missing or visibly outdated/misspelled
    use_readme = bool(
        readme_intro
        and (
            not description
            or "recognistion" in description.lower()
            or ("html and css" in description.lower() and "React" in tech_stack)
        )
    )
    chosen = readme_intro if use_readme else (description or readme_intro)
    if chosen:
        cleaned = re.sub(r"\s+", " ", chosen).strip()
        if len(cleaned) <= 185:
            return cleaned if cleaned.endswith(".") else f"{cleaned}."
        cut = cleaned[:182].rsplit(" ", 1)[0].rstrip(" ,;:")
        return f"{cut}..."

    stack_hint = ", ".join(tech_stack[:3]) if tech_stack else "software engineering"
    return f"{name} built with {stack_hint}."


def _clean_feature_text(raw: str) -> str:
    """Strip markdown formatting and trim cleanly at phrase boundaries without mid-sentence truncation."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw)
    text = re.sub(r"[*_`]", "", text)
    text = re.sub(r"[^\x20-\x7E→—–·/|+.,:;()\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" :-–—•*")
    if len(text) > 96:
        # Prefer cutting cleanly at first sentence or semicolon/dash boundary
        for sep in (". ", "; ", " — "):
            pos = text.find(sep)
            if 24 <= pos <= 94:
                return text[:pos].strip(" ,;:-")
        # Check for trailing opening parenthesis only if enough meaningful text precedes it
        paren_pos = text.find(" (", 55)
        if 55 <= paren_pos <= 94:
            return text[:paren_pos].strip(" ,;:-")
        if "," in text[:94]:
            cut = text[:94].rsplit(",", 1)[0].strip(" ,;:-")
            if len(cut) >= 35:
                return cut
        text = text[:92].rsplit(" ", 1)[0].rstrip(" ,;:-")
        if text.count("(") > text.count(")"):
            text = text.rsplit("(", 1)[0].strip(" ,;:-")
    return text.rstrip(".")


def extract_key_features(readme: str, clean_blobs: list[str]) -> list[str]:
    """Extract 2-3 concise, verified key features from repository README and structure."""
    features: list[str] = []
    seen: set[str] = set()

    def add_feature(candidate: str) -> None:
        cleaned = _clean_feature_text(candidate)
        if len(cleaned) < 12:
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            features.append(cleaned)

    lines = readme.splitlines()
    in_feature_section = False
    section_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        h2 = re.match(r"^##\s+(.+)$", stripped)
        if h2:
            heading = h2.group(1).lower()
            if any(k in heading for k in ("feature", "architecture", "highlight", "capability", "capabilities")):
                in_feature_section = True
                continue
            elif in_feature_section:
                break
        if in_feature_section:
            section_lines.append(stripped)

    # Parse bullets, numbered lists, ### subheadings, and markdown table rows
    skip_h3_block = False
    for idx_line, line in enumerate(section_lines):
        if len(features) >= 3:
            break
        if not line or line.startswith(("```", "---", "<!--")):
            continue
        # Subheading like "### 2. Classification Ensemble (Soft Voting)"
        h3 = re.match(r"^###\s+(?:\d+\.\s*)?(.+)$", line)
        if h3:
            title = h3.group(1)
            if "dataset" in title.lower():
                skip_h3_block = True
                continue
            skip_h3_block = False
            # Peek ahead: if next non-empty line is a markdown table, skip section label and extract table rows
            next_nonempty = next((s for s in section_lines[idx_line + 1 :] if s), "")
            if next_nonempty.startswith("|") or "request" in title.lower():
                continue
            if next_nonempty and not next_nonempty.startswith(("#", "-", "*", "|", "```")):
                add_feature(f"{title}: {next_nonempty}")
            else:
                add_feature(title)
            continue
        if skip_h3_block:
            continue
        # Markdown table row: "| **Title** | Description |"
        if line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) >= 2 and not all(set(c) <= set("-: ") for c in cells):
                header_words = {"feature", "module", "step", "service", "component", "hyperparameter"}
                if cells[0].lower().strip("* ") not in header_words:
                    col0 = _clean_feature_text(cells[0])
                    col1 = _clean_feature_text(cells[1])
                    if col0 and col1:
                        add_feature(f"{col0}: {col1}")
            continue
        # Bullet or numbered item (only when not already using numbered ### architecture headings)
        if not any(re.match(r"^###\s+\d+\.", s) for s in section_lines):
            bullet = re.match(r"^(?:[-*]|\d+\.)\s+(.+)$", line)
            if bullet:
                add_feature(bullet.group(1))

    # Fallback grounded strictly in verified README/artifact evidence (for notebooks/pipelines)
    if len(features) < 2:
        blobs_lower = [b.lower() for b in clean_blobs]
        if any(b.endswith(".ipynb") for b in blobs_lower):
            add_feature("End-to-end documented notebook pipeline with reproducible steps")
        if any(b.endswith((".pth", ".pt", ".h5")) for b in blobs_lower):
            add_feature("Saved trained model checkpoints for reproducible inference")
        if any("confusion_matrix" in b or "training_curves" in b for b in blobs_lower):
            add_feature("Visual evaluation plots including training curves and confusion matrix")
        if any("test_" in b or "/tests/" in f"/{b}" for b in blobs_lower):
            add_feature("Automated test suite verifying core application logic")
        if any("dockerfile" in b for b in blobs_lower):
            add_feature("Containerized deployment configuration with Dockerfile")

    return features[:3]


def select_featured_projects(projects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Select the top 6-8 unique, completed, non-fork, non-empty projects."""
    seen_names: set[str] = set()
    seen_urls: set[str] = set()
    eligible: list[dict[str, Any]] = []

    for proj in projects:
        if proj.get("status") != "active":
            continue
        if proj.get("is_profile_repo") or proj.get("is_fork") or proj.get("is_archived") or proj.get("is_empty"):
            continue
        if proj.get("maturity_status") != "complete":
            continue
        total = float(proj.get("scores", {}).get("total_score", 0.0))
        if total < MIN_FEATURED_SCORE:
            continue

        norm_name = proj["name"].strip().lower()
        norm_url = proj["html_url"].strip().rstrip("/").lower()
        if norm_name in seen_names or norm_url in seen_urls:
            continue
        seen_names.add(norm_name)
        seen_urls.add(norm_url)
        eligible.append(proj)

    # Sort primarily by total score, then recency (pushed_at), then name
    eligible.sort(
        key=lambda p: (
            float(p.get("scores", {}).get("total_score", 0.0)),
            p.get("pushed_at") or "",
            p["name"].lower(),
        ),
        reverse=True,
    )

    selected = eligible[:MAX_FEATURED_PROJECTS]
    return selected


def format_display_title(repo_name: str) -> str:
    """Format repository slug into a clean, readable title without altering identity."""
    overrides = {
        "PathPilot-AI": "PathPilot AI",
        "MRI-Brain-Tumor-Detection": "MRI Brain Tumor Detection & XAI",
        "AI-Invisible-Cloak": "AI Invisible Cloak",
        "Food-Detection": "FoodScan — AI Food & Nutrition Analyzer",
        "Digit_recognition_from_scratch": "Digit Recognition (PyTorch MLP)",
        "portfolio-website": "Developer Portfolio Platform",
        "StudentAdmissionPortal-JAVA": "Student Admission Portal",
        "PhishGuard-AI": "PhishGuard AI",
    }
    if repo_name in overrides:
        return overrides[repo_name]
    return repo_name.replace("-", " ").replace("_", " ").strip()


def infer_domain_label(proj: dict[str, Any]) -> str:
    """Infer a concise domain label from verified project tech and summary."""
    text = f"{proj['name']} {proj.get('summary', '')} {' '.join(proj.get('tech_stack', []))}".lower()
    if any(k in text for k in ("mri", "tumor", "glioma", "grad-cam", "u-net")):
        return "Medical AI · Computer Vision"
    if any(k in text for k in ("opencv", "mediapipe", "cloak")):
        return "Real-Time Computer Vision"
    if any(k in text for k in ("langgraph", "rag", "chromadb", "career")):
        return "Multi-Agent AI · Full-Stack"
    if any(k in text for k in ("food", "nutrition", "allergy", "hugging face")):
        return "Applied AI · FastAPI"
    if any(k in text for k in ("mnist", "pytorch", "mlp", "digit")):
        return "Deep Learning · Neural Networks"
    if any(k in text for k in ("phish", "threat")):
        return "AI Security · Threat Intel"
    if "portfolio" in text:
        return "Frontend · UI Engineering"
    if "java swing" in text:
        return "Desktop Application · Java"
    return "Software Engineering"


def render_featured_projects_markdown(featured: list[dict[str, Any]]) -> str:
    """Render featured projects as a clean, light-themed 2-column GitHub card grid."""
    if not featured:
        return (
            "> _No qualifying featured projects discovered yet. "
            "Run `python scripts/update_profile_readme.py` after publishing a project._"
        )

    lines: list[str] = ["<table>"]
    for idx in range(0, len(featured), 2):
        pair = featured[idx : idx + 2]
        lines.append("  <tr>")
        td_attr = 'colspan="2" valign="top"' if len(pair) == 1 else 'width="50%" valign="top"'
        for proj in pair:
            title = format_display_title(proj["name"])
            domain = infer_domain_label(proj)
            url = proj["html_url"]
            summary = proj["summary"]
            key_features = proj.get("key_features") or []
            tech_items = proj.get("tech_stack") or ([proj["primary_language"]] if proj.get("primary_language") else [])
            tech_pills = " ".join(f"<code>{t}</code>" for t in tech_items[:5])
            demo_link = (
                f' &nbsp;·&nbsp; <a href="{proj["homepage"]}">Live Demo ↗</a>'
                if proj.get("homepage")
                else ""
            )

            card_lines = [
                f"    <td {td_attr}>",
                f'      <strong><a href="{url}">{title}</a></strong><br/>',
                f"      <sub>{domain}</sub><br/><br/>",
                f"      {summary}<br/><br/>",
            ]
            if key_features:
                card_lines.append("      <strong>Key Features:</strong><br/>")
                for feat in key_features[:3]:
                    card_lines.append(f"      • {feat}<br/>")
                card_lines.append("      <br/>")
            card_lines.extend(
                [
                    f"      {tech_pills}<br/><br/>",
                    f'      <a href="{url}">View Repository ↗</a>{demo_link}',
                    "    </td>",
                ]
            )
            lines.extend(card_lines)
        lines.append("  </tr>")
    lines.append("</table>")
    return "\n".join(lines)


def update_readme_markers(readme_content: str, generated_block: str) -> str:
    """Replace only the content between FEATURED_PROJECTS markers."""
    start_idx = readme_content.find(MARKER_START)
    end_idx = readme_content.find(MARKER_END)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        raise ValueError(
            f"README.md must contain valid {MARKER_START} and {MARKER_END} markers."
        )

    before = readme_content[: start_idx + len(MARKER_START)]
    after = readme_content[end_idx:]
    return f"{before}\n{generated_block.strip()}\n{after}"


def load_existing_inventory(inventory_path: Path) -> dict[str, Any]:
    """Load existing projects.json safely, returning a fresh structure if missing."""
    if not inventory_path.exists():
        return {
            "schema_version": 1,
            "username": DEFAULT_USERNAME,
            "last_synced_at": None,
            "featured_repositories": [],
            "repositories": {},
        }
    try:
        data = json.loads(inventory_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("repositories"), dict):
            return data
    except (OSError, json.JSONDecodeError) as exc:
        LOGGER.warning("Could not parse existing %s (%s); starting fresh inventory.", inventory_path, exc)
    return {
        "schema_version": 1,
        "username": DEFAULT_USERNAME,
        "last_synced_at": None,
        "featured_repositories": [],
        "repositories": {},
    }


def inspect_repositories(
    username: str,
    existing_inventory: dict[str, Any],
    client: GitHubClient | None = None,
    raw_repos_bundle: list[dict[str, Any]] | None = None,
    force: bool = False,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Discover and analyze all public repositories, preserving history."""
    now = utc_now_iso()
    existing_repos: dict[str, dict[str, Any]] = existing_inventory.get("repositories", {})
    updated_repos: dict[str, dict[str, Any]] = {}
    change_log: list[str] = []

    if raw_repos_bundle is not None:
        discovered = [r for r in raw_repos_bundle if not r.get("private", False)]
    else:
        assert client is not None
        discovered = client.list_public_repos(username)

    seen_names: set[str] = set()

    for repo in discovered:
        name = repo["name"]
        seen_names.add(name)
        prev = existing_repos.get(name)
        sig = compute_metadata_signature(repo)

        # Reuse cached deep analysis if repo hasn't changed and bundle isn't forced
        if (
            not force
            and raw_repos_bundle is None
            and prev
            and prev.get("metadata_signature") == sig
            and "scores" in prev
            and prev.get("status") == "active"
        ):
            reused = dict(prev)
            reused["stargazers_count"] = int(repo.get("stargazers_count", 0))
            reused["forks_count"] = int(repo.get("forks_count", 0))
            reused["last_seen_at"] = now
            updated_repos[name] = reused
            continue

        if raw_repos_bundle is not None:
            languages = repo.get("_languages", {})
            readme = repo.get("_readme", "")
            tree = repo.get("_tree", [])
            manifests = repo.get("_manifests", {})
        else:
            assert client is not None
            branch = repo.get("default_branch", "main")
            languages = client.get_languages(username, name)
            if repo.get("fork") or repo.get("archived") or name.lower() == username.lower():
                readme = ""
                tree = []
                manifests = {}
            else:
                readme = client.get_readme(username, name)
                tree = client.get_tree(username, name, branch)
                manifests = {}
                candidate_paths = [
                    item["path"]
                    for item in tree
                    if item.get("type") == "blob"
                    and not is_noise_path(item["path"])
                    and Path(item["path"]).name in MANIFEST_BASENAMES
                    and item["path"].count("/") <= 2
                ]
                for mf in candidate_paths[:8]:
                    content = client.get_file_content(username, name, mf)
                    if content:
                        manifests[mf] = content

        analyzed = classify_and_score_repo(
            repo=repo,
            languages=languages,
            readme=readme,
            tree=tree,
            manifests=manifests,
            username=username,
        )
        analyzed["first_seen_at"] = prev.get("first_seen_at", now) if prev else now
        analyzed["last_seen_at"] = now
        analyzed["featured"] = False
        updated_repos[name] = analyzed

        if prev is None:
            change_log.append(
                f"Discovered new repo '{name}' (status={analyzed['maturity_status']}, score={analyzed['scores']['total_score']})"
            )
        elif prev.get("metadata_signature") != sig:
            change_log.append(
                f"Updated repo '{name}' (status={analyzed['maturity_status']}, score={analyzed['scores']['total_score']})"
            )

    # Preserve history for repositories that were deleted, renamed, or made private
    for old_name, old_entry in existing_repos.items():
        if old_name not in seen_names:
            preserved = dict(old_entry)
            if preserved.get("status") != "removed":
                change_log.append(f"Marked repo '{old_name}' as removed/unavailable (history preserved)")
            preserved["status"] = "removed"
            preserved["featured"] = False
            updated_repos[old_name] = preserved

    return updated_repos, change_log


def strip_volatile_fields(inventory: dict[str, Any]) -> dict[str, Any]:
    """Strip sync-timestamp fields when checking whether anything materially changed."""
    cleaned = {
        "schema_version": inventory.get("schema_version"),
        "username": inventory.get("username"),
        "featured_repositories": inventory.get("featured_repositories", []),
        "repositories": {},
    }
    for name, repo in sorted(inventory.get("repositories", {}).items()):
        entry = {k: v for k, v in repo.items() if k != "last_seen_at"}
        cleaned["repositories"][name] = entry
    return cleaned


def run_update(
    username: str,
    readme_path: Path,
    inventory_path: Path,
    token: str | None = None,
    raw_repos_bundle: list[dict[str, Any]] | None = None,
    force: bool = False,
    dry_run: bool = False,
    allow_gh_cli: bool = True,
) -> dict[str, Any]:
    """Execute full profile discovery, curation, inventory update, and README sync."""
    existing_inventory = load_existing_inventory(inventory_path)
    client = None if raw_repos_bundle is not None else GitHubClient(
        token=resolve_github_token(token, allow_gh_cli=allow_gh_cli)
    )

    updated_repos, change_log = inspect_repositories(
        username=username,
        existing_inventory=existing_inventory,
        client=client,
        raw_repos_bundle=raw_repos_bundle,
        force=force,
    )

    featured = select_featured_projects(list(updated_repos.values()))
    featured_names = [p["name"] for p in featured]
    for name, entry in updated_repos.items():
        entry["featured"] = name in featured_names

    prev_featured = existing_inventory.get("featured_repositories", [])
    if featured_names != prev_featured:
        change_log.append(f"Featured selection updated: {prev_featured} -> {featured_names}")

    new_inventory = {
        "schema_version": 1,
        "username": username,
        "last_synced_at": utc_now_iso(),
        "featured_repositories": featured_names,
        "repositories": dict(sorted(updated_repos.items(), key=lambda kv: kv[0].lower())),
    }

    old_readme = readme_path.read_text(encoding="utf-8")
    generated_block = render_featured_projects_markdown(featured)
    new_readme = update_readme_markers(old_readme, generated_block)

    readme_changed = new_readme != old_readme
    inventory_changed = strip_volatile_fields(new_inventory) != strip_volatile_fields(existing_inventory)

    if not dry_run:
        if inventory_changed or not inventory_path.exists():
            inventory_path.parent.mkdir(parents=True, exist_ok=True)
            inventory_path.write_text(
                json.dumps(new_inventory, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            LOGGER.info("Updated %s", inventory_path)
        else:
            LOGGER.info("No material inventory changes; %s left untouched.", inventory_path)

        if readme_changed:
            readme_path.write_text(new_readme, encoding="utf-8")
            LOGGER.info("Updated %s", readme_path)
        else:
            LOGGER.info("No Featured Projects changes; %s left untouched.", readme_path)

    return {
        "readme_changed": readme_changed,
        "inventory_changed": inventory_changed,
        "featured": featured_names,
        "total_repos": len(updated_repos),
        "change_log": change_log,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Discover public GitHub repositories, score projects, and update README.md."
    )
    parser.add_argument("--username", default=DEFAULT_USERNAME, help="GitHub username")
    parser.add_argument("--readme", type=Path, default=repo_root / "README.md", help="Path to README.md")
    parser.add_argument(
        "--inventory",
        type=Path,
        default=repo_root / "data" / "projects.json",
        help="Path to data/projects.json",
    )
    parser.add_argument("--force", action="store_true", help="Re-inspect all repos ignoring cached signatures")
    parser.add_argument("--dry-run", action="store_true", help="Compute changes without writing files")
    parser.add_argument("--no-gh-cli", action="store_true", help="Disable gh CLI token fallback")
    parser.add_argument("--input-json", type=Path, default=None, help="Optional offline JSON snapshot for testing")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    bundle = None
    if args.input_json is not None:
        bundle = json.loads(args.input_json.read_text(encoding="utf-8"))

    try:
        result = run_update(
            username=args.username,
            readme_path=args.readme,
            inventory_path=args.inventory,
            raw_repos_bundle=bundle,
            force=args.force,
            dry_run=args.dry_run,
            allow_gh_cli=not args.no_gh_cli,
        )
    except (GitHubAPIError, ValueError, OSError) as exc:
        LOGGER.error("Profile update aborted safely: %s", exc)
        return 1

    LOGGER.info(
        "Sync complete | total_repos=%d | featured=%s | readme_changed=%s | inventory_changed=%s",
        result["total_repos"],
        result["featured"],
        result["readme_changed"],
        result["inventory_changed"],
    )
    for item in result["change_log"]:
        LOGGER.info("Change: %s", item)
    return 0


if __name__ == "__main__":
    sys.exit(main())
