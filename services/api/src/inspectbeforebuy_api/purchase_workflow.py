"""Purchase evidence rules shared by goal admission and investigation commits."""
from contracts.investigation import validate_corrections

from .tracking_store import Conflict


def merge_evidence(existing, entries):
    """Keep ledger order, reject changed identities, and validate supersession."""
    indexed = {entry['evidence_id']: entry for entry in existing}
    for entry in entries:
        identity = entry['evidence_id']
        if identity in indexed and indexed[identity] != entry:
            raise Conflict('evidence_identity_changed')
        indexed[identity] = entry
    merged = list(indexed.values())
    validate_corrections(merged)
    return merged
