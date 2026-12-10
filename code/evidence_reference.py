"""Versioned description of the evidence a reader can recover."""

from collections import defaultdict

from watch_identity import digest
from watch_journal import utc


WATCH_PROVENANCE_SCHEMA = "sunlight.watch-provenance.v1"
WATCH_PROVENANCE_FILENAME = "watch_provenance.json"


class DuplicateEvidenceField(ValueError):
    """A JSON document supplies more than one value for the same property."""


def unique_evidence_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateEvidenceField("Evidence has a duplicate JSON key")
        result[key] = value
    return result


def evidence_reference(source, identifier, retention, retained_sha256, *, original_sha256=None,
                       published_at=None, captured_at=None):
    return {'schema': 'sunlight.evidence-reference.v1', 'source': source, 'identifier': identifier,
            'retention': retention, 'retained_sha256': retained_sha256, 'original_sha256': original_sha256,
            'published_at': published_at, 'captured_at': captured_at}


def observation(source, record, captured_at, *, retention='canonical_record', original_sha256=None):
    ref = evidence_reference(source, record.get('id'), retention, digest(record),
                             published_at=record.get('date'), captured_at=captured_at,
                             original_sha256=original_sha256)
    return {'reference': ref, 'record': record}


def select_evidence(observations, *, published_by=None, known_by=None, select_recaptures=True):
    """Select a publisher-scoped evidence window and its retained release captures."""
    cutoffs = tuple(utc(limit) if limit is not None else None for limit in (published_by, known_by))
    scope = None
    timeline = {}
    releases = defaultdict(list)
    for item in observations:
        record, ref = item['record'], item['reference']
        if ref['schema'] != 'sunlight.evidence-reference.v1' or ref['retained_sha256'] != digest(record):
            raise ValueError('Retained evidence mismatch')
        if ref['published_at'] != record.get('date') or ref['identifier'] != record.get('id'):
            raise ValueError('Release metadata mismatch')
        release_id = ref['identifier']
        if not isinstance(release_id, str) or not release_id.strip():
            raise ValueError('A nonblank release identifier is required')
        identity = ref['source'], record['ocid']
        if not all(isinstance(value, str) and value.strip() for value in identity) or (
            scope is not None and scope != identity
        ):
            raise ValueError('Expected one publisher namespace and contracting process')
        scope = identity
        clocks = ref['published_at'], ref['captured_at']
        if any(limit is not None and (not value or utc(value) > limit)
               for value, limit in zip(clocks, cutoffs)):
            continue
        if select_recaptures:
            releases[release_id].append(item)
        else:
            timeline[digest(item)] = item

    def capture_time(item):
        captured_at = item['reference']['captured_at']
        return utc(captured_at) if captured_at else ''

    for release_id, captures in releases.items():
        latest = max(map(capture_time, captures))
        winners = [item for item in captures if capture_time(item) == latest]
        if len({item['reference']['retained_sha256'] for item in winners}) != 1:
            raise ValueError(f'Conflicting captures for release {release_id}')
        selected = min(winners, key=digest)
        timeline[digest(selected)] = selected
    return scope, timeline


def evidence_order(item, evidence):
    ref = item['reference']
    published, captured = ref['published_at'], ref['captured_at']
    return utc(published) if published else '', utc(captured) if captured else '', evidence
