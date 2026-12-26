"""Apply only v1 additive tables. The ordinary startup owns the parent tables."""

import json

from backend.database import engine
from backend.models.integration import migrate

if __name__ == "__main__":
    print(json.dumps(migrate(engine)))
