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


def annotation_data(node_ids=("1:2",), operation_id="op1", **changes):
    data = {
        "receipt": write_receipt_data(operation_id, node_ids),
        "annotations": [{"node_id": node_id, "key": "review", "created": True} for node_id in node_ids],
        "applied_count": len(node_ids),
        "skipped_count": 0,
    }
    data.update(changes)
    return data


def text_data(node_ids=("1:2",), operation_id="op2", **changes):
    data = {
        "receipt": write_receipt_data(operation_id, node_ids),
        "changes": [{"node_id": node_id, "characters": "Bonjour"} for node_id in node_ids],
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
    binding = SyntheticBinding(result=ok(annotation_data(("1:2", "1:3"))))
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
    binding = SyntheticBinding(result=ok(text_data(("1:2", "1:3"))))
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
