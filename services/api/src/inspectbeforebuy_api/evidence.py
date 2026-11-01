"""Active evidence selection shared by legacy/profile/vision assessments."""
from .seller_semantics import current_declaration


def superseded_ids(record):
    return {i for row in record.get('evidence_corrections', []) for i in row.get('superseded_ids', [])} | {
        i for row in record.get('evidence_retractions', []) for i in row.get('evidence_ids', [])}


def active_rows(rows, record):
    excluded = superseded_ids(record)
    return [r for r in rows if (r.get('evidence_id') or r.get('claim_id')) not in excluded
            and current_declaration(r, record)]
