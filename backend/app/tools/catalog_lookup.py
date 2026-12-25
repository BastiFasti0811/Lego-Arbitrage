"""Ein Set im Katalog nachschlagen (Ticket #53, docs/rebrickable.md).

Prueft nach dem Setzen von REBRICKABLE_API_KEY, ob der echte Abruf klappt:

    docker exec lego-api-prod python -m app.tools.catalog_lookup 75192

Liest nur, schreibt nichts in die Datenbank. Ohne Key antwortet der Mock.
"""

import argparse
import asyncio
import json
from dataclasses import asdict

from app.services.catalog import CatalogError, get_catalog


def main() -> None:
    parser = argparse.ArgumentParser(description="Lego-Set im Katalog nachschlagen")
    parser.add_argument("set_number", help="z. B. 75192 oder 75192-1")
    args = parser.parse_args()
    catalog = get_catalog()
    print("Quelle: " + ("Mock (REBRICKABLE_API_KEY fehlt)" if catalog.is_mock else "Rebrickable API v3"))
    try:
        result = asyncio.run(catalog.get_set(args.set_number))
    except CatalogError as exc:
        parser.exit(1, f"Fehler: {exc.detail}\n")
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
