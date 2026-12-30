"""Wait until the seeded leave policy can be found by emma, as the README's quick start says.

Usage: python infra/ci/quickstart.py <workspace id>
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))
from scripts_seed_demo import call, token  # noqa: E402

QUESTION = "How many days of annual leave do I get?"


def main() -> None:
    workspace = sys.argv[1]
    deadline = time.time() + 600  # the first upload downloads the embedding model
    while time.time() < deadline:
        found = call(token("emma"), "POST", "/search", workspace, {"query": QUESTION})["hits"]
        if found and found[0]["document_title"] == "hr-leave-policy":
            print(f"emma found the leave policy among {len(found)} passages")
            return
        time.sleep(10)
    raise SystemExit("the leave policy never became searchable")


main()
