"""Versioned description of the evidence a reader can recover."""


def evidence_reference(source, identifier, retention, retained_sha256, *, original_sha256=None,
                       published_at=None, captured_at=None):
    return {'schema': 'sunlight.evidence-reference.v1', 'source': source, 'identifier': identifier,
            'retention': retention, 'retained_sha256': retained_sha256, 'original_sha256': original_sha256,
            'published_at': published_at, 'captured_at': captured_at}
