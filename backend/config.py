from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process configuration, read from CALLLLM_* environment variables."""

    model_config = SettingsConfigDict(env_prefix="CALLLLM_")

    data_dir: Path = Path.home() / ".local/share/callllm"
    host: str = "127.0.0.1"
    port: int = 8787
    dev_mode: bool = False
    allowed_roots: list[Path] = Field(default_factory=lambda: [Path.home()])

    max_concurrent_agents: int = Field(2, ge=1, le=8)
    min_free_ram_mb: int = 1500
    min_free_disk_mb: int = 2000
    default_max_runtime_s: int = 2 * 3600
    verification_timeout_s: int = 20 * 60
    approval_ttl_s: int = 24 * 3600

    # The public ingress is a separate process that relays to the private server.
    ingress_port: int = 8788
    ingress_dir: Path | None = None
    worktree_dir: Path | None = None
    internal_url: str = "http://127.0.0.1:8787"

    @property
    def internal_token_path(self) -> Path:
        return self.ingress_files / "internal_token"

    @property
    def ingress_files(self) -> Path:
        """All that the public process may read: the relay token and the Twilio signing token."""
        return self.ingress_dir or self.data_dir / "ingress"

    @property
    def secrets_path(self) -> Path:
        return self.data_dir / "secrets.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "callllm.db"

    @property
    def token_path(self) -> Path:
        return self.data_dir / "api_token"

    @property
    def worktrees_dir(self) -> Path:
        return self.worktree_dir or self.data_dir / "worktrees"
