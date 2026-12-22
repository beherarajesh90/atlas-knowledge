"""Write the OpenAPI schema to docs/api/openapi.json. CI fails if the committed copy is stale."""

import json
import sys
from pathlib import Path

from atlas.main import create_app

out = Path(sys.argv[1] if len(sys.argv) > 1 else "../../docs/api/openapi.json")
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(
    json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
)
