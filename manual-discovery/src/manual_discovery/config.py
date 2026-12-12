"""Load only this module's credentials, without touching the RAG configuration."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

MODULE_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    atria_api_key: str = field(default="", repr=False)
    serper_api_key: str = field(default="", repr=False)
    base_url: str = "https://api.atria-asi.ai/v1"
    model_id: str = "Atria-Dawn-Preview"
    output_dir: Path = MODULE_ROOT / "runs"

    @classmethod
    def load(cls, env_file: Path | None = None) -> "Settings":
        values = {**dotenv_values(env_file or MODULE_ROOT / ".env"), **os.environ}
        return cls(
            atria_api_key=values.get("ATRIA_API_KEY") or "",
            serper_api_key=values.get("SERPER_API_KEY") or "",
            base_url=values.get("ATRIA_BASE_URL") or "https://api.atria-asi.ai/v1",
            model_id=values.get("ATRIA_MODEL") or "Atria-Dawn-Preview",
            output_dir=Path(values.get("DISCOVERY_OUTPUT_DIR") or MODULE_ROOT / "runs"),
        )

    def missing_keys(self) -> list[str]:
        return [
            name
            for name, value in (
                ("ATRIA_API_KEY", self.atria_api_key),
                ("SERPER_API_KEY", self.serper_api_key),
            )
            if not value.strip()
        ]

    def validate_live(self) -> None:
        if missing := self.missing_keys():
            raise ValueError("Configure " + ", ".join(missing) + " in manual-discovery/.env")
        self.validate_model()

    def validate_model(self) -> None:
        if not self.atria_api_key.strip():
            raise ValueError("Configure ATRIA_API_KEY in manual-discovery/.env")
        parsed = urlsplit(self.base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("ATRIA_BASE_URL must be an HTTPS URL without embedded credentials")
