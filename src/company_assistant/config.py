"""Central settings read from the environment, with safe local defaults.

Paths are resolved from the repository root so the app works no matter which
folder Streamlit, uvicorn or the tests are started from.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def _path(env_name: str, default: Path) -> Path:
    value = os.getenv(env_name, "").strip()
    path = Path(value) if value else default
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    """Runtime configuration. Secrets are read here and nowhere else."""

    data_root: Path = field(default_factory=lambda: _path("DATA_ROOT", Path("data/raw")))
    database_path: Path = field(
        default_factory=lambda: _path("DATABASE_PATH", Path("data/database/company.db"))
    )
    index_dir: Path = field(default_factory=lambda: _path("INDEX_DIR", Path("data/index")))
    generated_dir: Path = field(
        default_factory=lambda: _path("GENERATED_DIR", Path("data/generated"))
    )
    feedback_dir: Path = field(
        default_factory=lambda: _path("FEEDBACK_DIR", Path("data/feedback"))
    )
    embedding_model: str = field(
        default_factory=lambda: os.getenv(
            "EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"
        )
    )
    default_mode: str = field(
        default_factory=lambda: os.getenv("DEFAULT_RETRIEVAL_MODE", "hybrid")
    )
    github_repository: str = field(
        default_factory=lambda: os.getenv("GITHUB_REPOSITORY", "").strip()
    )
    github_token: str = field(
        default_factory=lambda: os.getenv("GITHUB_TOKEN", "").strip(), repr=False
    )
    github_max_issues: int = field(
        default_factory=lambda: int(os.getenv("GITHUB_MAX_ISSUES", "40"))
    )
    github_cache_minutes: int = field(
        default_factory=lambda: int(os.getenv("GITHUB_CACHE_MINUTES", "15"))
    )
    action_destination: str = field(
        default_factory=lambda: os.getenv(
            "ACTION_DESTINATION", "simulated-github://northstar-labs/atlas/issues"
        )
    )


def get_settings() -> Settings:
    """Return fresh settings (cheap; lets tests patch the environment)."""

    return Settings()
