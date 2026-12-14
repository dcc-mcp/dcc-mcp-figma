"""Bounded, request-correlated partial receipts without foreign error details."""

from __future__ import annotations

import re
from copy import deepcopy

_IDENTIFIER = re.compile(r"[A-Za-z0-9:;_-]{1,128}\Z")
_OPERATION = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_LISTS = {
    "created_node_ids",
    "collection_ids",
    "variable_ids",
    "component_set_ids",
    "root_ids",
}
_FIELDS = _LISTS | {
    "schema_version",
    "operation_id",
    "stage",
    "mutation_attempted",
    "completed_steps",
}
_STAGES = {"preflight", "fonts", "marker", "variables", "nodes", "variants", "complete", "read"}

# Method families whose write results carry a bounded, request-correlated receipt.
# Operation IDs only correlate a response; they never authorize a document write.
BLUEPRINT_APPLY_METHOD = "design.blueprint.apply"
WRITE_METHODS = frozenset(
    {
        "annotation.set",
        "annotation.set_multiple",
        "text.set",
        "text.set_multiple",
    }
)
RECEIPT_METHODS = WRITE_METHODS | {BLUEPRINT_APPLY_METHOD}

_WRITE_FIELDS = {
    "schema_version",
    "operation_id",
    "stage",
    "mutation_attempted",
    "completed_steps",
    "applied_node_ids",
    "failed_node_ids",
    "skipped_node_ids",
}
_WRITE_STAGES = {"preflight", "applying", "complete"}
_WRITE_LIST_FIELDS = ("applied_node_ids", "failed_node_ids", "skipped_node_ids")
_MAX_WRITE_IDS = 512


def write_receipt(value, operation_id):
    """Validate a bounded annotation/text write receipt or discard it.

    Mirrors ``partial_receipt`` for collaboration writes: exact fields, bounded
    identifier lists, no duplicates and no echo of foreign error details. The
    three lists partition the touched nodes; a duplicate ID invalidates the
    whole receipt rather than being silently dropped.
    """
    if not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id):
        return None
    if not isinstance(value, dict) or set(value) != _WRITE_FIELDS:
        return None
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        return None
    if (
        value["operation_id"] != operation_id
        or not isinstance(value["stage"], str)
        or value["stage"] not in _WRITE_STAGES
    ):
        return None
    if type(value["mutation_attempted"]) is not bool:
        return None
    if type(value["completed_steps"]) is not int or not 0 <= value["completed_steps"] <= 100000:
        return None
    identifiers = []
    for key in _WRITE_LIST_FIELDS:
        items = value[key]
        if not isinstance(items, list) or len(items) > _MAX_WRITE_IDS:
            return None
        if any(not isinstance(item, str) or not _IDENTIFIER.fullmatch(item) for item in items):
            return None
        identifiers.extend(items)
    if len(identifiers) != len(set(identifiers)):
        return None
    return deepcopy(value)


def partial_receipt(value, operation_id):
    """Validate the complete receipt or discard it; never echo unknown fields.

    IDs are observations from this response, not permission to edit or replay.
    A transport failure without a response has no knowable partial receipt.
    """
    if not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id):
        return None
    if not isinstance(value, dict) or set(value) != _FIELDS:
        return None
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        return None
    if (
        value["operation_id"] != operation_id
        or not isinstance(value["stage"], str)
        or value["stage"] not in _STAGES
    ):
        return None
    if type(value["mutation_attempted"]) is not bool:
        return None
    if type(value["completed_steps"]) is not int or not 0 <= value["completed_steps"] <= 100000:
        return None
    count = 0
    for key in _LISTS:
        items = value[key]
        if not isinstance(items, list) or len(items) > 2048:
            return None
        if any(not isinstance(item, str) or not _IDENTIFIER.fullmatch(item) for item in items):
            return None
        if len(set(items)) != len(items):
            return None
        count += len(items)
    if count > 4256:
        return None
    return deepcopy(value)
