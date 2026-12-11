"""Customer-side overlay for LiquiLens public evidence.

Everything in this package runs inside the customer's own environment. It joins
the customer's own rows to public LiquiLens evidence on canonical ontology ids,
checks clocks and gaps, evaluates deterministic watchlist rules, issues signed
receipts and delivers signed webhooks to an endpoint the customer configures.

Nothing here sends customer rows to LiquiLens. The only outbound reads are the
public institution monitor and, when asked, the customer's own webhook. Outputs
are research and review material: no score, credit decision or order authority.
"""

SCHEMAS = {
    "snapshot": "liquilens.ontology-snapshot.v1",
    "mapping": "liquilens.attachment-mapping.v1",
    "attachment_row": "liquilens.attachment-row.v1",
    "watchlist": "liquilens.watchlist.v1",
    "receipt": "liquilens.fused-receipt.v1",
    "run": "liquilens.overlay-run.v1",
    "webhook": "liquilens.overlay-alert.v1",
}

AUTHORITY = {
    "score_authority": False,
    "can_authorize_credit": False,
    "execution_authority": False,
    "human_review_required": True,
}

__all__ = ["AUTHORITY", "SCHEMAS"]
