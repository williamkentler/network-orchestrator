"""Export FastAPI OpenAPI 3.1 JSON schema deterministically for frontend TypeScript codegen."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from netorch.api import create_app
from netorch.config import AppSettings


def main() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    out_path = repo_root / "ui" / "openapi.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="netorch-openapi-") as tmp:
        settings = AppSettings(
            site_dir=repo_root / "examples" / "campus-site",
            data_dir=Path(tmp),
            read_only=True,
        )
        app = create_app(settings, start_background_loops=False)
        try:
            schema = app.openapi()
        finally:
            app.state.coordinator.recorder.close()

    out_path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote OpenAPI schema to {out_path} ({len(schema.get('paths', {}))} paths)")


if __name__ == "__main__":
    main()
