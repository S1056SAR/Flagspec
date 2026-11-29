from __future__ import annotations

import os
from pathlib import Path
from pydantic import BaseModel


class Settings(BaseModel):
    api_url: str = "http://localhost:8000/api/v1"
    sdk_api_url: str = "http://localhost:8000/api/v1/"
    admin_token: str = ""
    env_key: str = ""
    project_id: int = 0
    organisation_id: int = 0

    @classmethod
    def load(cls, env_file: Path = Path(".flagspec.env")) -> "Settings":
        file_vars: dict[str, str] = {}
        if env_file.exists():
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                file_vars[k.strip()] = v.strip().strip('"').strip("'")

        def get(key: str, default: str = "") -> str:
            return os.environ.get(key, file_vars.get(key, default))

        api_url = get("FLAGSMITH_API_URL", "http://localhost:8000/api/v1").rstrip("/")
        sdk_api_url = get("FLAGSMITH_SDK_API_URL", f"{api_url}/")
        if not sdk_api_url.endswith("/"):
            sdk_api_url += "/"

        return cls(
            api_url=api_url,
            sdk_api_url=sdk_api_url,
            admin_token=get("FLAGSMITH_ADMIN_TOKEN", ""),
            env_key=get("FLAGSMITH_ENV_KEY", ""),
            project_id=int(get("FLAGSMITH_PROJECT_ID", "0") or 0),
            organisation_id=int(get("FLAGSMITH_ORG_ID", "0") or 0),
        )

    def save(self, env_file: Path = Path(".flagspec.env")) -> None:
        lines = [
            f"FLAGSMITH_API_URL={self.api_url}",
            f"FLAGSMITH_SDK_API_URL={self.sdk_api_url}",
            f"FLAGSMITH_ADMIN_TOKEN={self.admin_token}",
            f"FLAGSMITH_ENV_KEY={self.env_key}",
            f"FLAGSMITH_PROJECT_ID={self.project_id}",
            f"FLAGSMITH_ORG_ID={self.organisation_id}",
        ]
        env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")