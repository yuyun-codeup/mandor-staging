"""Read-only review binding used by the local fixture review boundary."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

_DIGEST = re.compile(r"[0-9a-f]{64}")


class ReviewBindingError(ValueError):
    """The scoped synthetic review evidence is missing or inconsistent."""


@dataclass(frozen=True)
class FixtureReviewScope:
    project_id: str
    operation_id: str
    approval_id: str
    gate_id: str
    artifact_id: str
    attempt_id: str


@dataclass(frozen=True)
class FixtureReviewBinding:
    approval_id: str
    reviewer_actor_id: str
    decision: str
    reviewed_head: str
    target_ref: str
    digest: str
    uri: str
    size_bytes: int
    media_type: str
    backend: str
    policy_revision: str
    config_revision_id: str


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReviewBindingError("Review evidence has duplicate fields")
        result[key] = value
    return result


def read_review_binding(connection, scope: FixtureReviewScope) -> FixtureReviewBinding:
    """Read a same-project, same-step approved review and its attested artifact."""
    row = connection.execute(
        """
        SELECT r.review_id, r.reviewer_actor_id, r.decision, r.payload_json, p.reviewed_head,
               p.target_ref, a.digest, a.uri, a.size_bytes, a.media_type,
               a.backend, p.policy_revision, n.config_revision_id
        FROM publish_operations AS p
        JOIN runs AS n ON n.project_id = p.project_id AND n.task_id = p.task_id
        JOIN steps AS s ON s.project_id = n.project_id AND s.run_id = n.run_id
        JOIN reviews AS r ON r.project_id = s.project_id AND r.run_id = s.run_id
                         AND r.step_id = s.step_id
        JOIN gates AS g ON g.project_id = r.project_id AND g.run_id = r.run_id
                       AND g.step_id = r.step_id
        JOIN attempts AS t ON t.project_id = r.project_id AND t.run_id = r.run_id
                          AND t.step_id = r.step_id
        JOIN artifacts AS a ON a.project_id = r.project_id
        WHERE p.project_id = ? AND p.publish_operation_id = ? AND p.state = 'queued'
          AND r.review_id = ? AND r.decision = 'approved'
          AND g.gate_id = ? AND g.state = 'approved' AND g.kind = 'review'
          AND g.required_role = 'reviewer' AND g.reviewer_actor_id = r.reviewer_actor_id
          AND a.artifact_id = ? AND t.attempt_id = ? AND t.state = 'succeeded'
        """,
        (scope.project_id, scope.operation_id, scope.approval_id, scope.gate_id,
         scope.artifact_id, scope.attempt_id),
    ).fetchone()
    if row is None or not row["reviewer_actor_id"]:
        raise ReviewBindingError("Required fixture review is missing")
    try:
        approved = json.loads(row["payload_json"], object_pairs_hook=_unique_object)
    except (TypeError, ValueError):
        raise ReviewBindingError("Invalid fixture review evidence") from None
    digest, head = row["digest"], row["reviewed_head"]
    if (
        type(digest) is not str or _DIGEST.fullmatch(digest) is None
        or row["uri"] != f"artifact://sha256/{digest}"
        or type(head) is not str or not head.strip() or head.strip() != head
        or approved != {"artifact_digest": digest, "reviewed_head": head}
    ):
        raise ReviewBindingError("Fixture review evidence does not match")
    return FixtureReviewBinding(
        row["review_id"], row["reviewer_actor_id"], row["decision"], head, row["target_ref"], digest,
        row["uri"], row["size_bytes"], row["media_type"], row["backend"],
        row["policy_revision"], row["config_revision_id"],
    )
