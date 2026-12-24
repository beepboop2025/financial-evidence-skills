#!/usr/bin/env python3
"""Read how many banks and lenders LiquiLens holds reviewed filings for, for its listing text.

The listing states these counts with the day they were read, so they are never typed. Run

    python3 scripts/snapshot_listing_counts.py
    python3 scripts/build_product_plugins.py

The first command writes the reading into integrations/openai/product-review.json and the
second fills it into every package. A record marked historical belongs to an institution
that failed, merged or stopped filing, and stays out of both counts.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / "integrations/openai/product-review.json"
ENDPOINT = "https://api.liquilens.in/mcp"
TOOL = "institution_research_coverage"
NON_BANK = {"nbfc", "hfc", "mfi"}
BANK = {"psb", "bank", "sfb", "ucb", "pb", "lab", "rrb", "stcb", "dccb"}


def ask(offset: int) -> dict:
    """One page of the coverage list, from the same tool a reader's assistant would call."""
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": TOOL, "arguments": {"scope": "dossiers", "limit": 50, "offset": offset}}}
    request = Request(ENDPOINT, data=json.dumps(call).encode(), headers={
        "Accept": "application/json, text/event-stream", "Content-Type": "application/json",
        "User-Agent": "financial-evidence-skills listing counts"})
    with urlopen(request, timeout=30) as response:
        text = response.read().decode()
    if text.lstrip().startswith(("event:", "data:")):
        text = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
    result = json.loads(text)["result"]
    if result.get("isError"):
        raise SystemExit("The coverage tool answered with an error.")
    return json.loads(result["content"][0]["text"])


def read_rows(page=ask) -> list[dict]:
    rows, offset = {}, 0
    while offset is not None:
        answer = page(offset)
        rows.update({row["id"]: row for row in answer["rows"]})
        offset = answer["next_offset"]
    if len(rows) != answer["total_matching"]:
        raise SystemExit(f"Read {len(rows)} records of {answer['total_matching']}.")
    return list(rows.values())


def count(rows: list[dict]) -> dict:
    """Each institution once: by its public record id, or by its own row where it has none."""
    unknown = {row["institution_type"] for row in rows} - NON_BANK - BANK
    if unknown:
        raise SystemExit("Unknown kinds of institution: " + ", ".join(sorted(unknown)))
    held = [row for row in rows if row["evidence_status"] != "historical"]

    def distinct(kinds):
        return len({row.get("ontology_id") or row["id"] for row in held if row["institution_type"] in kinds})

    return {"banks": distinct(BANK), "non_bank_lenders": distinct(NON_BANK)}


def main() -> None:
    counts = count(read_rows())
    document = json.loads(REVIEW.read_text())
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    document["products"]["liquilens"]["coverage"] = {"read_on": today, "source": f"{ENDPOINT} {TOOL}", **counts}
    REVIEW.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    print(f"{counts['banks']} banks and {counts['non_bank_lenders']} non-bank lenders, read {today}.")


if __name__ == "__main__":
    main()
