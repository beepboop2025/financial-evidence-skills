# LiquiLens bank reviews in an E2B sandbox

[![Sandboxes by E2B](https://img.shields.io/badge/sandboxes%20by-E2B-ff8800)](https://e2b.dev)

Give an AI agent a code interpreter for Indian bank research without running
its code on your machine. Each call starts a fresh [E2B](https://e2b.dev)
sandbox, fetches public LiquiLens records, recomputes an asset-quality table
(GNPA, NNPA, CRAR, CASA) and shuts the sandbox down.

Every row keeps its source URL, retrieval time and a SHA-256 receipt of the
response, so a reviewer can check the figure against the original record. A
bank that could not be read stays in the table as `unavailable`; missing
metrics stay missing.

## Use it

```sh
pip install e2b-code-interpreter
export E2B_API_KEY=...   # from your E2B dashboard; LiquiLens needs no key
python integrations/e2b/liquilens_e2b.py au-sfb cosmos-ucb federal-bank
```

From Python or an agent framework:

```python
from liquilens_e2b import TOOL_SPEC, handle_tool_call, run_bank_review

table = run_bank_review(["au-sfb", "cosmos-ucb"])
# Register TOOL_SPEC with your agent and route calls to handle_tool_call(arguments).
```

## Limits

- Research screens over public filings, not credit ratings or investment advice.
- At most 25 institutions per run; slugs are validated before any code is sent.
- The sandbox only reads `api.liquilens.in`; it holds no private or customer data.

## Tests

```sh
python3 -I integrations/e2b/tests/test_liquilens_e2b.py
```

The tests use a fake sandbox and need neither an E2B key nor network access.

## More sandbox jobs

This script stays a single-file integration. The `financial_evidence.e2b`
package runs the same bank review and further jobs (double-read checks,
issuer filing reads, review packets, census audits) with one runner, a job
registry and a declared-host allowlist. See [docs/e2b](../../docs/e2b/README.md).
