"""Synthetic contracts for collaboration annotation and batch text tools.

No Figma host, credential or native document is involved. These tests exercise
the shipping Python validation and receipt boundaries only.
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from dcc_mcp_figma.binding import BindingError
from dcc_mcp_figma.receipts import write_receipt
from dcc_mcp_figma.tools import FigmaTools

CONNECTION = "synthetic_connection"
DOCUMENT = {"name": "Synthetic document", "page_id": "1:0", "page_name": "Fixture", "marker": "m"}


def write_receipt_data(operation_id="op1", node_ids=("1:2",), stage="complete", **changes):
    data = {
        "schema_version": 1,
        "operation_id": operation_id,
        "stage": stage,
        "mutation_attempted": True,
        "completed_steps": 2,
        "applied_node_ids": list(node_ids),
        "failed_node_ids": [],
        "skipped_node_ids": [],
    }
    data.update(changes)
    return data


class SyntheticBinding:
    def __init__(self, result=None, error=None):
        self.calls = []
        self.result = result
        self.error = error

    def call(self, connection_id, method, arguments):
        self.calls.append((connection_id, method, deepcopy(arguments)))
        if self.error is not None:
            raise self.error
        return deepcopy(self.result)


def annotation_data(node_ids=("1:2",), operation_id="op1", keys=None, **changes):
    keys = keys or {node_id: "review" for node_id in node_ids}
    data = {
        "receipt": write_receipt_data(operation_id, node_ids),
        "annotations": [{"node_id": node_id, "key": keys[node_id], "created": True} for node_id in node_ids],
        "applied_count": len(node_ids),
        "skipped_count": 0,
    }
    data.update(changes)
    return data


def text_data(node_ids=("1:2",), operation_id="op2", characters=None, **changes):
    characters = characters or {node_id: "Bonjour" for node_id in node_ids}
    data = {
        "receipt": write_receipt_data(operation_id, node_ids),
        "changes": [{"node_id": node_id, "characters": characters[node_id]} for node_id in node_ids],
        "applied_count": len(node_ids),
    }
    data.update(changes)
    return data


def ok(data):
    return {"ok": True, "document": DOCUMENT, "data": data}


def test_write_receipt_accepts_valid_and_rejects_malformed():
    receipt = write_receipt_data()
    assert write_receipt(receipt, "op1") == receipt
    assert write_receipt(receipt, "other") is None
    for change in (
        {"schema_version": 2},
        {"stage": "unknown"},
        {"applied_node_ids": ["1:2", "1:2"]},
        {"applied_node_ids": ["../secret"]},
        {"extra": "private"},
        {"mutation_attempted": "yes"},
        {"completed_steps": -1},
    ):
        broken = dict(receipt)
        broken.update(change)
        assert write_receipt(broken, "op1") is None


@pytest.mark.parametrize(
    "tool,arguments,method,expected",
    [
        (
            "figma_annotation__set",
            {"operation_id": "op1", "node_id": "1:2", "key": "review", "markdown": "**Fix**"},
            "annotation.set",
            {"operation_id": "op1", "node_id": "1:2", "key": "review", "markdown": "**Fix**"},
        ),
        (
            "figma_text__set",
            {"operation_id": "op2", "node_id": "1:2", "characters": "Bonjour"},
            "text.set",
            {"operation_id": "op2", "node_id": "1:2", "characters": "Bonjour"},
        ),
        (
            "figma_annotation__read",
            {"node_ids": ["1:2"]},
            "annotation.read",
            {"node_ids": ["1:2"]},
        ),
        (
            "figma_text__scan",
            {},
            "text.scan",
            {"limit": 100},
        ),
    ],
)
def test_tools_invoke_binding_once_with_typed_arguments(tool, arguments, method, expected):
    data = (
        annotation_data()
        if method == "annotation.set"
        else text_data()
        if method == "text.set"
        else {"annotations": [], "count": 0}
        if method == "annotation.read"
        else {"nodes": [], "scanned": 0, "next_cursor": None, "truncated": False}
    )
    binding = SyntheticBinding(result=ok(data))
    result = FigmaTools(binding).invoke(tool, {"connection_id": CONNECTION, **arguments})
    assert result["success"] is True
    assert result["context"]["data"] == data
    assert result["context"]["persistence"] == "unverified"
    assert result["postcondition"]["verified"] is False
    assert binding.calls == [(CONNECTION, method, expected)]


def test_batch_annotation_and_text_are_accepted():
    ann = {
        "annotations": [
            {"node_id": "1:2", "key": "a", "markdown": "one"},
            {"node_id": "1:3", "key": "b", "markdown": "two"},
        ]
    }
    binding = SyntheticBinding(result=ok(annotation_data(("1:2", "1:3"), keys={"1:2": "a", "1:3": "b"})))
    result = FigmaTools(binding).invoke(
        "figma_annotation__set_multiple",
        {"connection_id": CONNECTION, "operation_id": "op1", **ann},
    )
    assert result["success"] is True
    assert binding.calls[0][2]["annotations"] == ann["annotations"]

    changes = {
        "changes": [
            {"node_id": "1:2", "characters": "A"},
            {"node_id": "1:3", "characters": "B"},
        ]
    }
    binding = SyntheticBinding(result=ok(text_data(("1:2", "1:3"), characters={"1:2": "A", "1:3": "B"})))
    result = FigmaTools(binding).invoke(
        "figma_text__set_multiple",
        {"connection_id": CONNECTION, "operation_id": "op2", **changes},
    )
    assert result["success"] is True
    assert binding.calls[0][2]["changes"] == changes["changes"]


@pytest.mark.parametrize(
    "tool,arguments",
    [
        (
            "figma_annotation__set",
            {"connection_id": CONNECTION, "operation_id": "op1", "node_id": "1:2", "key": "review"},
        ),
        (
            "figma_annotation__set",
            {
                "connection_id": CONNECTION,
                "operation_id": "op1",
                "node_id": "1:2",
                "key": "__proto__",
                "markdown": "x",
            },
        ),
        (
            "figma_annotation__set",
            {
                "connection_id": CONNECTION,
                "operation_id": "op1",
                "node_id": "../secret",
                "key": "review",
                "markdown": "x",
            },
        ),
        (
            "figma_annotation__set",
            {
                "connection_id": CONNECTION,
                "operation_id": "op1",
                "node_id": "1:2",
                "key": "review",
                "markdown": 7,
            },
        ),
        (
            "figma_annotation__set",
            {
                "connection_id": CONNECTION,
                "operation_id": "../op",
                "node_id": "1:2",
                "key": "review",
                "markdown": "x",
            },
        ),
        (
            "figma_annotation__set_multiple",
            {"connection_id": CONNECTION, "operation_id": "op1", "annotations": []},
        ),
        (
            "figma_annotation__set_multiple",
            {
                "connection_id": CONNECTION,
                "operation_id": "op1",
                "annotations": [
                    {"node_id": "1:2", "key": "a", "markdown": "x"},
                    {"node_id": "1:2", "key": "b", "markdown": "y"},
                ],
            },
        ),
        ("figma_annotation__read", {"connection_id": CONNECTION, "node_ids": []}),
        ("figma_annotation__read", {"connection_id": CONNECTION, "node_ids": ["1:2", "1:2"]}),
        ("figma_text__scan", {"connection_id": CONNECTION, "limit": 0}),
        ("figma_text__scan", {"connection_id": CONNECTION, "limit": 201}),
        ("figma_text__scan", {"connection_id": CONNECTION, "cursor": "../secret"}),
        ("figma_text__scan", {"connection_id": CONNECTION, "cursor": "99999"}),
        (
            "figma_text__set",
            {"connection_id": CONNECTION, "operation_id": "op2", "node_id": "1:2", "characters": 7},
        ),
        (
            "figma_text__set",
            {"connection_id": CONNECTION, "operation_id": "op2", "node_id": "1:2", "characters": "x" * 8193},
        ),
        (
            "figma_text__set_multiple",
            {
                "connection_id": CONNECTION,
                "operation_id": "op2",
                "changes": [
                    {"node_id": "1:2", "characters": "A"},
                    {"node_id": "1:2", "characters": "B"},
                ],
            },
        ),
    ],
)
def test_invalid_input_is_rejected_before_binding(tool, arguments):
    binding = SyntheticBinding()
    result = FigmaTools(binding).invoke(tool, arguments)
    assert result["success"] is False
    assert result["error"] == "invalid_arguments"
    assert result["context"]["dispatched"] is False
    assert binding.calls == []


@pytest.mark.parametrize(
    "tool,arguments,data",
    [
        (
            "figma_annotation__set",
            {
                "connection_id": CONNECTION,
                "operation_id": "op1",
                "node_id": "1:2",
                "key": "review",
                "markdown": "x",
            },
            annotation_data(),
        ),
        (
            "figma_text__set",
            {"connection_id": CONNECTION, "operation_id": "op2", "node_id": "1:2", "characters": "x"},
            text_data(),
        ),
        (
            "figma_annotation__read",
            {"connection_id": CONNECTION, "node_ids": ["1:2"]},
            {"annotations": [{"node_id": "1:2", "annotations": []}], "count": 1},
        ),
        (
            "figma_text__scan",
            {"connection_id": CONNECTION},
            {"nodes": [], "scanned": 0, "next_cursor": None, "truncated": False},
        ),
    ],
)
def test_malformed_responses_are_indeterminate_without_echo(tool, arguments, data):
    data["synthetic-secret"] = "must-not-leak"
    binding = SyntheticBinding(result=ok(data))
    result = FigmaTools(binding).invoke(tool, arguments)
    assert result["success"] is False
    assert result["error"] == "invalid_response"
    assert result["context"]["outcome"] == "indeterminate"
    assert "synthetic-secret" not in json.dumps(result)


def test_write_binding_error_preserves_validated_receipt():
    receipt = write_receipt_data()
    error = BindingError("plugin_error", dispatched=True, receipt=receipt)
    binding = SyntheticBinding(error=error)
    result = FigmaTools(binding).invoke(
        "figma_annotation__set",
        {
            "connection_id": CONNECTION,
            "operation_id": "op1",
            "node_id": "1:2",
            "key": "review",
            "markdown": "x",
        },
    )
    assert result["error"] == "plugin_error"
    assert result["context"]["outcome"] == "indeterminate"
    assert result["context"]["partial_receipt"] == receipt


def test_text_scan_result_validates_cursor_and_truncation():
    scan = {
        "nodes": [
            {
                "id": "1:2",
                "name": "Label",
                "characters": "Hi",
                "characters_length": 2,
                "characters_truncated": False,
            }
        ],
        "scanned": 5,
        "next_cursor": "1",
        "truncated": True,
    }
    binding = SyntheticBinding(result=ok(scan))
    result = FigmaTools(binding).invoke("figma_text__scan", {"connection_id": CONNECTION})
    assert result["success"] is True
    assert result["context"]["data"]["next_cursor"] == "1"


# --- NACK regression coverage ---


def test_write_receipt_rejects_non_string_stage_without_typeerror():
    """A non-string stage must produce a rejected receipt, not a TypeError."""
    for stage in (None, 7, [], {}, True):
        broken = write_receipt_data(stage=stage)
        assert write_receipt(broken, "op1") is None
    binding = SyntheticBinding(result=ok(annotation_data(stage=7)))
    result = FigmaTools(binding).invoke(
        "figma_annotation__set",
        {
            "connection_id": CONNECTION,
            "operation_id": "op1",
            "node_id": "1:2",
            "key": "review",
            "markdown": "x",
        },
    )
    assert result["success"] is False
    assert result["error"] == "invalid_response"
    assert json.dumps(result)  # remains a stable, serializable failure


def test_emoji_length_uses_utf16_units_in_both_directions():
    """Emoji counts as two units; Python and plugin must agree on the bound."""
    emoji = "\U0001f600"
    # 8192 UTF-16 units = 4096 emoji; one more is rejected on input.
    args = {
        "connection_id": CONNECTION,
        "operation_id": "op2",
        "node_id": "1:2",
        "characters": emoji * 4096,
    }
    binding = SyntheticBinding(result=ok(text_data(characters={"1:2": emoji * 4096})))
    assert FigmaTools(binding).invoke("figma_text__set", args)["success"] is True
    binding = SyntheticBinding(result=ok(text_data(characters={"1:2": emoji * 4096})))
    too_long = dict(args, characters=emoji * 4097)
    result = FigmaTools(binding).invoke("figma_text__set", too_long)
    assert result["error"] == "invalid_arguments"
    assert binding.calls == []

    # A scan whose characters_length matches the UTF-16 length is accepted.
    scan = {
        "nodes": [
            {
                "id": "1:2",
                "name": "Emoji",
                "characters": emoji,
                "characters_length": 2,
                "characters_truncated": False,
            }
        ],
        "scanned": 1,
        "next_cursor": None,
        "truncated": False,
    }
    binding = SyntheticBinding(result=ok(scan))
    assert FigmaTools(binding).invoke("figma_text__scan", {"connection_id": CONNECTION})["success"] is True
    scan["nodes"][0]["characters_truncated"] = True  # claims truncation of a full string
    binding = SyntheticBinding(result=ok(scan))
    assert FigmaTools(binding).invoke("figma_text__scan", {"connection_id": CONNECTION})["success"] is False


def test_write_result_cross_checks_request_nodes_and_content():
    args = {
        "connection_id": CONNECTION,
        "operation_id": "op2",
        "node_id": "1:2",
        "characters": "Hello",
    }
    # Receipt names a node that was never requested.
    binding = SyntheticBinding(result=ok(text_data(node_ids=("9:9",), characters={"9:9": "Hello"})))
    assert FigmaTools(binding).invoke("figma_text__set", args)["success"] is False
    # Receipt content differs from the requested text.
    binding = SyntheticBinding(result=ok(text_data(characters={"1:2": "Different"})))
    assert FigmaTools(binding).invoke("figma_text__set", args)["success"] is False
    # Batch result omits one requested node.
    batch = {
        "connection_id": CONNECTION,
        "operation_id": "op2",
        "changes": [{"node_id": "1:2", "characters": "A"}, {"node_id": "1:3", "characters": "B"}],
    }
    data = text_data(("1:2", "1:3"), characters={"1:2": "A", "1:3": "B"})
    data["receipt"]["applied_node_ids"] = ["1:2"]
    data["changes"] = [{"node_id": "1:2", "characters": "A"}]
    data["applied_count"] = 1
    binding = SyntheticBinding(result=ok(data))
    assert FigmaTools(binding).invoke("figma_text__set_multiple", batch)["success"] is False


def test_single_annotation_skip_is_accepted_not_invalid_response():
    """A valid skip (annotation limit reached) is a successful no-op result."""
    data = annotation_data(node_ids=(), operation_id="op1")
    data["receipt"]["skipped_node_ids"] = ["1:2"]
    data["skipped_count"] = 1
    binding = SyntheticBinding(result=ok(data))
    result = FigmaTools(binding).invoke(
        "figma_annotation__set",
        {
            "connection_id": CONNECTION,
            "operation_id": "op1",
            "node_id": "1:2",
            "key": "review",
            "markdown": "x",
        },
    )
    assert result["success"] is True
    assert result["context"]["data"]["applied_count"] == 0
    assert result["context"]["data"]["skipped_count"] == 1


def test_read_result_over_transport_budget_is_rejected():
    """A readback larger than the 2 MiB bridge body is an invalid response."""
    # 128 nodes x 8192-code-point annotations exceeds the bridge body limit.
    note = {"key": "review", "markdown": "m" * 8192, "created_at": None, "updated_at": None}
    ids = [f"1:{index}" for index in range(128)]
    data = {
        "annotations": [
            {"node_id": node_id, "annotations": [dict(note, key=f"note{i}") for i in range(4)]}
            for node_id in ids
        ],
        "count": 128,
    }
    binding = SyntheticBinding(result=ok(data))
    result = FigmaTools(binding).invoke(
        "figma_annotation__read", {"connection_id": CONNECTION, "node_ids": ids}
    )
    assert result["success"] is False
    assert result["error"] == "invalid_response"


def test_text_scan_at_node_cap_never_returns_unusable_cursor():
    """A scan at the 4096-node cap must not emit a cursor that cannot advance."""
    scan = {
        "nodes": [],
        "scanned": 4096,
        "next_cursor": "4096",
        "truncated": True,
    }
    binding = SyntheticBinding(result=ok(scan))
    result = FigmaTools(binding).invoke("figma_text__scan", {"connection_id": CONNECTION})
    assert result["success"] is False  # next_cursor == max cap cannot be consumed


def test_response_budget_uses_compact_separators_matching_plugin():
    """Budget counting must match JSON.stringify, not json.dumps defaults.

    A response just under 2 MiB compact can exceed the limit only when counted
    with default separators; the adapter must accept the transportable body.
    """
    from dcc_mcp_figma.tools import _MAX_RESPONSE_BYTES, _within_budget

    # Build a payload whose compact encoding is under budget but whose default
    # (spaced) encoding is over it: many small list items maximize the gap.
    items = ["x" for _ in range((_MAX_RESPONSE_BYTES // 5) + 10)]
    payload = {"items": items}
    compact = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    spaced = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    assert compact <= _MAX_RESPONSE_BYTES < spaced
    assert _within_budget(payload) is True
