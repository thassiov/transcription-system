#!/usr/bin/env python3
"""Export OpenAPI schema from broker."""

import json
import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from broker.main import app


def main() -> None:
    """Export OpenAPI schema to docs/openapi-broker.json."""
    output_path = project_root / "docs" / "openapi-broker.json"
    
    openapi = app.openapi()
    
    with open(output_path, "w") as f:
        json.dump(openapi, f, indent=2)
    
    print(f"Exported OpenAPI schema to {output_path}")
    print(f"  Paths: {len(openapi['paths'])}")
    print(f"  Schemas: {len(openapi['components']['schemas'])}")


if __name__ == "__main__":
    main()
