import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def default_data_root() -> Path:
    """Return the OS-appropriate default data root outside any repository."""
    if os.name == "nt":
        return Path(r"C:\JarvisOS")
    xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data_home) if xdg_data_home else (Path.home() / ".local" / "share")
    if not base.is_absolute():
        base = Path.home() / ".local" / "share"
    return base / "jarvisos"


DEFAULT_DATA_ROOT = default_data_root()


@dataclass(frozen=True)
class Settings:
    app_name: str
    app_version: str
    environment: str
    data_root: Path
    database_filename: str
    ai_provider: str
    cors_origins: list[str]
    coding_repositories: tuple[str, ...]
    studio_user_code_enabled: bool
    print_handoff_enabled: bool = False
    print_handoff_dir: str = ""
    theme_dir: str = ""
    cfd_archive_root: str = ""

    @property
    def database_path(self) -> Path:
        return self.data_root / self.database_filename


def _split_origins(value: str) -> list[str]:
    return [origin.strip() for origin in value.split(",") if origin.strip()]


def _split_repositories(value: str) -> tuple[str, ...]:
    return tuple(repository.strip() for repository in value.split(",") if repository.strip())


@lru_cache
def get_settings() -> Settings:
    env_data_root = os.getenv("JARVISOS_DATA_ROOT")
    data_root = Path(env_data_root) if env_data_root else default_data_root()
    cors_origins = _split_origins(
        os.getenv("JARVISOS_CORS_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173")
    )
    coding_repositories = _split_repositories(
        os.getenv("JARVISOS_CODING_REPOSITORIES", "AlbertoRacerro/JarvisOS")
    )

    return Settings(
        app_name=os.getenv("JARVISOS_APP_NAME", "JarvisOS"),
        app_version=os.getenv("JARVISOS_APP_VERSION", "0.1.0"),
        environment=os.getenv("JARVISOS_ENV", "local"),
        data_root=data_root,
        database_filename=os.getenv("JARVISOS_DATABASE_FILENAME", "jarvisos.db"),
        ai_provider=os.getenv("JARVISOS_AI_PROVIDER", "none"),
        cors_origins=cors_origins,
        coding_repositories=coding_repositories,
        studio_user_code_enabled=os.getenv("JARVISOS_STUDIO_USER_CODE_ENABLED") == "1",
        print_handoff_enabled=os.getenv("JARVISOS_PRINT_HANDOFF_ENABLED") == "1",
        print_handoff_dir=os.getenv("JARVISOS_PRINT_HANDOFF_DIR", "").strip(),
        theme_dir=os.getenv("JARVISOS_THEME_DIR", "").strip(),
        cfd_archive_root=os.getenv("JARVISOS_CFD_ARCHIVE_ROOT", "").strip(),
    )
