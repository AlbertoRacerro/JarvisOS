import os
from dataclasses import dataclass
from pathlib import Path

from app.core.config import Settings, get_settings


@dataclass(frozen=True)
class JarvisPaths:
    data_root: Path
    database_file: Path
    workspaces_dir: Path
    artifacts_dir: Path
    logs_dir: Path
    cfd_archive_root: Path | None = None

    @property
    def local_models_file(self) -> Path:
        return self.data_root / "settings" / "local_models.json"

    @property
    def local_model_choice_file(self) -> Path:
        return self.data_root / "settings" / "local_model_choice.json"

    def environment_workspace_dir(self, workspace_id: str) -> Path:
        return self.data_root / "workspaces" / workspace_id / "environment"

    def environment_site_file(self, workspace_id: str) -> Path:
        return self.environment_workspace_dir(workspace_id) / "site.json"

    def environment_profiles_dir(self, workspace_id: str) -> Path:
        return self.environment_workspace_dir(workspace_id) / "profiles"

    def environment_staging_dir(self, workspace_id: str) -> Path:
        return self.environment_workspace_dir(workspace_id) / "staging"

    @property
    def retrieval_index_file(self) -> Path:
        return self.data_root / "retrieval-index.sqlite3"

    @property
    def secrets_dir(self) -> Path:
        return self.data_root / "secrets"

    def bio_models_workspace_dir(self, workspace_id: str) -> Path:
        """Workspace-scoped biological model sets and cards (spec 169)."""
        return self.workspaces_dir / workspace_id / "bio_models"

    def economics_workspace_dir(self, workspace_id: str) -> Path:
        """Workspace-scoped techno-economic model files (spec 393)."""
        return self.workspaces_dir / workspace_id / "economics"

    def economics_model_file(self, workspace_id: str) -> Path:
        return self.economics_workspace_dir(workspace_id) / "model.json"

    def workspace_bluecad_sketches_dir(self, workspace_id: str) -> Path:
        """Workspace-scoped BLUECAD chat sketch directories (spec 466)."""
        return self.workspaces_dir / workspace_id / "bluecad_sketches"

    def bluecad_freecad_source_file(self, workspace_id: str, file_sha256: str) -> Path:
        return self.data_root / "bluecad" / "freecad" / workspace_id / file_sha256 / "source.FCStd"

    def bluecad_freecad_fem_dir(self, workspace_id: str) -> Path:
        """Per-workspace root of static FEM setups and run directories (spec 503); JSON files, no SQLite."""
        return self.data_root / "bluecad" / "freecad_fem" / workspace_id

    def bluecad_freecad_export_dir(self, workspace_id: str, file_sha256: str, object_name_digest: str) -> Path:
        return (
            self.data_root
            / "bluecad"
            / "freecad"
            / workspace_id
            / file_sha256
            / object_name_digest
        )

    @property
    def scaleway_secret_file(self) -> Path:
        return self.secrets_dir / "scaleway-api-key.v1.json"

    @property
    def search_guard_log_file(self) -> Path:
        return self.logs_dir / "search_guard.log"

    @property
    def data_root_exists(self) -> bool:
        return self.data_root.exists()

    def as_strings(self) -> dict[str, str]:
        return {
            "data_root": str(self.data_root),
            "database_file": str(self.database_file),
            "workspaces_dir": str(self.workspaces_dir),
            "artifacts_dir": str(self.artifacts_dir),
            "logs_dir": str(self.logs_dir),
        }


def build_paths(settings: Settings | None = None) -> JarvisPaths:
    resolved = settings or get_settings()
    archive_raw = resolved.cfd_archive_root.strip()
    return JarvisPaths(
        data_root=resolved.data_root,
        database_file=resolved.database_path,
        workspaces_dir=resolved.data_root / "workspaces",
        artifacts_dir=resolved.data_root / "artifacts",
        logs_dir=resolved.data_root / "logs",
        cfd_archive_root=Path(archive_raw) if archive_raw else None,
    )


def ensure_data_directories(paths: JarvisPaths | None = None) -> JarvisPaths:
    resolved = paths or build_paths()
    for directory in [
        resolved.data_root,
        resolved.workspaces_dir,
        resolved.artifacts_dir,
        resolved.logs_dir,
        resolved.secrets_dir,
    ]:
        directory.mkdir(parents=True, exist_ok=True)
    return resolved


def cfd_archive_root(settings: Settings | None = None) -> Path | None:
    """Return the operator-configured external CFD archive root, or None when disabled.

    Never creates directories: callers must verify mount and volume identity first.
    """
    resolved = settings or get_settings()
    raw = resolved.cfd_archive_root.strip()
    return Path(raw) if raw else None


def resolve_paths(settings: Settings | None = None) -> JarvisPaths:
    """Compatibility alias for callers that need the resolved data-root paths."""
    return build_paths(settings)


def relay_root() -> Path:
    """Relay workspaces, agent homes and sandbox manifests (spec 157).

    Kept on the WSL filesystem, apart from the data root: these hold only cloud-safe code
    and context, and the sandbox must never be handed a path inside the data root.
    """
    return Path(os.getenv("JARVISOS_RELAY_ROOT", str(Path.home() / ".local" / "share" / "jarvisos" / "relay")))
