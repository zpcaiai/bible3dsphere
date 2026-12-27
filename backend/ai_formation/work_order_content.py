"""Bind advisory slots to the immutable, versioned BTPS content already in PostgreSQL."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from .content_audit import canonical_json, sha256_text
from .qualification_engine import make_btps_content_id

if TYPE_CHECKING:
    from psycopg2.extensions import cursor

AssetVersion = tuple[str, str, str]

# Used by both writers after ON CONFLICT (slot_id). A concurrent insert can
# have the same payload digest but a different immutable slot binding.
WORK_ORDER_IDENTITY_MATCH = (
    "(w.asset_kind,w.asset_id,w.content_id,w.content_version,w.content_sha256,w.required_role) = "
    "(EXCLUDED.asset_kind,EXCLUDED.asset_id,EXCLUDED.content_id,EXCLUDED.content_version,"
    "EXCLUDED.content_sha256,EXCLUDED.required_role)"
)


class WorkOrderBindingConflict(ValueError):
    """An advisory batch cannot be linked unambiguously without changing its identity."""


def resolve_work_order_content_ids(
    cur: cursor, entries: Iterable[tuple[str, str, str, str]],
) -> dict[AssetVersion, str]:
    """Resolve the whole batch before slot writes, inside the calling transaction.

    The source import preserves case. Older projections and advisory orders for
    assets not yet imported use a lowercase id. Folding is only a lookup key,
    never sufficient evidence that two persisted versions are interchangeable.
    """
    requests: dict[tuple[str, str], tuple[AssetVersion, str]] = {}
    for kind, asset_id, version, digest in entries:
        if not asset_id.strip() or asset_id != asset_id.strip() or not version.strip() or version != version.strip():
            raise WorkOrderBindingConflict("Unnormalized BTPS asset identifier or version")
        key = make_btps_content_id(kind, asset_id), version
        value = (kind, asset_id, version), digest
        if requests.setdefault(key, value) != value:
            raise WorkOrderBindingConflict("Inconsistent BTPS version in the submitted batch")

    # Include the exact id explicitly in case the database collation folds
    # differently from Python. Lock all matches in stable order before slots.
    cur.execute(
        "SELECT q.legacy, c.id, c.version, c.content_sha256, c.content_json "
        "FROM unnest(%s::text[], %s::text[], %s::text[]) AS q(legacy,original,version) "
        "JOIN sunday_school_ai_formation_content c ON c.version=q.version "
        "AND (c.id=q.original OR lower(c.id)=q.legacy) "
        "ORDER BY c.id,c.version FOR SHARE OF c NOWAIT",
        ([key[0] for key in requests],
         [f"btps-kae.{kind}.{asset}" for (kind, asset, _), _digest in requests.values()],
         [key[1] for key in requests]),
    )
    resolved: dict[AssetVersion, str] = {}
    for row in cur.fetchall():
        if isinstance(row, Mapping):
            legacy, content_id, version = row["legacy"], row["id"], row["version"]
            digest, payload = row["content_sha256"], row["content_json"]
        else:
            legacy, content_id, version, digest, payload = row
        asset, expected = requests[legacy, version]
        exact = f"btps-kae.{asset[0]}.{asset[1]}"
        if asset in resolved or content_id not in (exact, legacy):
            raise WorkOrderBindingConflict("Ambiguous BTPS governance identifier")
        if digest != expected or not isinstance(payload, dict) or sha256_text(canonical_json(payload)) != expected:
            raise WorkOrderBindingConflict("BTPS governance content does not match its declared digest")
        resolved[asset] = content_id

    for (legacy, _), (asset, _digest) in requests.items():
        resolved.setdefault(asset, legacy)
    return resolved
