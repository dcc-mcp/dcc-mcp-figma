"""Typed adapter operations; transport and document binding live elsewhere."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
from copy import deepcopy
from xml.etree import ElementTree

from dcc_mcp_core.result_envelope import ToolResultEnvelope

from .binding import BindingError
from .blueprint import BLUEPRINT_SCHEMA, validate_blueprint
from .receipts import (
    BLUEPRINT_APPLY_METHOD,
    RECEIPT_METHODS,
    WRITE_METHODS,
    partial_receipt,
    write_receipt,
)

MAX_EXPORT_BYTES = 1024 * 1024
_MAX_BASE64_CHARS = 4 * ((MAX_EXPORT_BYTES + 2) // 3)
_NODE_ID = re.compile(r"[A-Za-z0-9:;_-]{1,128}\Z")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}\Z")
_MIME_TYPES = {"PNG": "image/png", "SVG": "image/svg+xml"}
_FRAME_FIELDS = {"name", "x", "y", "width", "height", "fill"}
_OPERATION_ID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_LOGICAL_KEY = re.compile(r"[A-Za-z0-9/_:.-]{1,200}\Z")
_BLUEPRINT_METHOD = BLUEPRINT_APPLY_METHOD
_ANNOTATION_KEY = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_FORBIDDEN_KEYS = {"__proto__", "constructor", "prototype"}
_MAX_ANNOTATION_LEN = 8192
_MAX_TEXT_LEN = 8192
_MAX_WRITE_ITEMS = 512
_MAX_SCAN_LIMIT = 200
_MAX_SCAN_CURSOR = 4096
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _within_budget(data):
    """Reject any response whose full serialized form exceeds the transport budget.

    The loopback bridge drops bodies over 2 MiB; a write whose readback is larger
    than that would leave a completed native mutation without a usable receipt.
    """
    try:
        # Match the plugin's JSON.stringify (compact separators, no spaces);
        # counting with default separators would overestimate the body and
        # falsely reject responses that the transport can actually carry.
        return (
            len(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
            <= _MAX_RESPONSE_BYTES
        )
    except (TypeError, ValueError, OverflowError):
        return False


def _schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


_CONNECTION = {"type": "string", "minLength": 1, "maxLength": 128}
_NODE = {"type": "string", "pattern": r"^[A-Za-z0-9:;_-]{1,128}$", "maxLength": 128}
_OPERATION = {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,80}$", "maxLength": 80}
_FRAME_PROPERTIES = {
    "name": {"type": "string", "minLength": 1, "maxLength": 120},
    "width": {"type": "number", "minimum": 1, "maximum": 8192},
    "height": {"type": "number", "minimum": 1, "maximum": 8192},
    "x": {"type": "number", "minimum": -1000000, "maximum": 1000000},
    "y": {"type": "number", "minimum": -1000000, "maximum": 1000000},
    "fill": {"type": "string", "pattern": r"^#[0-9A-Fa-f]{6}$"},
}


_ANNOTATION_ITEM = _schema(
    {
        "node_id": _NODE,
        "key": {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,80}$", "maxLength": 80},
        "markdown": {"type": "string", "minLength": 0, "maxLength": _MAX_ANNOTATION_LEN},
    },
    ("node_id", "key", "markdown"),
)
_TEXT_CHANGE = _schema(
    {"node_id": _NODE, "characters": {"type": "string", "minLength": 0, "maxLength": _MAX_TEXT_LEN}},
    ("node_id", "characters"),
)


def _blueprint_schema():
    wire = deepcopy(BLUEPRINT_SCHEMA)
    definitions = wire.pop("$defs", None)
    schema = _schema(
        {"connection_id": _CONNECTION, "operation_id": _OPERATION, "blueprint": wire},
        ("connection_id", "operation_id", "blueprint"),
    )
    if definitions:
        # Fragment references resolve from the MCP input schema, not a nested property.
        schema["$defs"] = definitions
    return schema


TOOL_DEFINITIONS = (
    {
        "name": "figma_session__status",
        "description": "Read adapter binding status without invoking Figma; native acceptance remains unverified.",
        "schema": _schema({}),
        "method": None,
    },
    {
        "name": "figma_document__read",
        "description": "Read a bounded snapshot from the explicitly paired current Figma page.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 100},
            },
            ("connection_id",),
        ),
        "method": "document.read",
    },
    {
        "name": "figma_nodes__read",
        "description": "Read one node in the paired Figma page using an observed node ID.",
        "schema": _schema({"connection_id": _CONNECTION, "node_id": _NODE}, ("connection_id", "node_id")),
        "method": "node.read",
    },
    {
        "name": "figma_nodes__create_frame",
        "description": "Create one frame in the paired page. This changes the document; persistence needs reopen readback.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                **_FRAME_PROPERTIES,
                "x": {**_FRAME_PROPERTIES["x"], "default": 0},
                "y": {**_FRAME_PROPERTIES["y"], "default": 0},
                "fill": {**_FRAME_PROPERTIES["fill"], "default": "#3366FF"},
            },
            ("connection_id", "name", "width", "height"),
        ),
        "method": "frame.create",
    },
    {
        "name": "figma_nodes__update_frame",
        "description": "Modify at least one declared property of an observed frame in the paired page.",
        "schema": _schema(
            {"connection_id": _CONNECTION, "node_id": _NODE, **_FRAME_PROPERTIES},
            ("connection_id", "node_id"),
        ),
        "method": "frame.update",
    },
    {
        "name": "figma_design__apply_blueprint",
        "description": "Create a bounded editable design from typed data in the paired page. Never replay an indeterminate apply; partial receipts are observations, not rollback or persistence proof.",
        "schema": _blueprint_schema(),
        "method": _BLUEPRINT_METHOD,
    },
    {
        "name": "figma_design__read_blueprint",
        "description": "Read a bounded subtree of an observed blueprint run root and its owned local variable resources. Operation IDs are correlation, not authorization.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "operation_id": _OPERATION,
                "root_node_id": _NODE,
                "limit": {"type": "integer", "minimum": 1, "maximum": 2048, "default": 2048},
            },
            ("connection_id", "operation_id", "root_node_id"),
        ),
        "method": "design.blueprint.read",
    },
    {
        "name": "figma_nodes__export",
        "description": "Export one paired-page node as PNG or SVG, at most 1 MiB; return bytes and SHA-256 without writing files.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "node_id": _NODE,
                "format": {"type": "string", "enum": ["PNG", "SVG"]},
            },
            ("connection_id", "node_id", "format"),
        ),
        "method": "node.export",
    },
    {
        "name": "figma_annotation__set",
        "description": "Create or update one Markdown review annotation on an observed node in the paired page. The operation ID correlates the response and grants no authority.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "operation_id": _OPERATION,
                "node_id": _NODE,
                "key": {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,80}$", "maxLength": 80},
                "markdown": {"type": "string", "minLength": 0, "maxLength": _MAX_ANNOTATION_LEN},
            },
            ("connection_id", "operation_id", "node_id", "key", "markdown"),
        ),
        "method": "annotation.set",
    },
    {
        "name": "figma_annotation__set_multiple",
        "description": "Create or update bounded Markdown annotations on several observed nodes in one operation; returns a bounded, request-correlated receipt.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "operation_id": _OPERATION,
                "annotations": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": _MAX_WRITE_ITEMS,
                    "items": _ANNOTATION_ITEM,
                },
            },
            ("connection_id", "operation_id", "annotations"),
        ),
        "method": "annotation.set_multiple",
    },
    {
        "name": "figma_annotation__read",
        "description": "Read bounded Markdown annotations stored on observed nodes; annotation IDs are observations, not authorization.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "node_ids": {"type": "array", "minItems": 1, "maxItems": 128, "items": _NODE},
            },
            ("connection_id", "node_ids"),
        ),
        "method": "annotation.read",
    },
    {
        "name": "figma_text__scan",
        "description": "Scan TEXT nodes in the paired page with cursor pagination for large designs; never writes the document.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_SCAN_LIMIT, "default": 100},
                "cursor": {"type": "string", "pattern": r"^[0-9]{1,5}$", "maxLength": 5},
            },
            ("connection_id",),
        ),
        "method": "text.scan",
    },
    {
        "name": "figma_text__set",
        "description": "Replace the characters of one observed TEXT node; the operation ID correlates the response and grants no authority.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "operation_id": _OPERATION,
                "node_id": _NODE,
                "characters": {"type": "string", "minLength": 0, "maxLength": _MAX_TEXT_LEN},
            },
            ("connection_id", "operation_id", "node_id", "characters"),
        ),
        "method": "text.set",
    },
    {
        "name": "figma_text__set_multiple",
        "description": "Batch-replace characters on bounded observed TEXT nodes in one operation; returns a bounded, request-correlated receipt.",
        "schema": _schema(
            {
                "connection_id": _CONNECTION,
                "operation_id": _OPERATION,
                "changes": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": _MAX_WRITE_ITEMS,
                    "items": _TEXT_CHANGE,
                },
            },
            ("connection_id", "operation_id", "changes"),
        ),
        "method": "text.set_multiple",
    },
)
_DEFINITIONS = {definition["name"]: definition for definition in TOOL_DEFINITIONS}


def _number(value, minimum, maximum):
    return type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum


def _utf16_length(value):
    """Count UTF-16 code units, matching the Figma plugin's string length.

    JavaScript strings (and Figma's `characters`) are UTF-16, so a Python
    code-point count would disagree with the plugin for astral characters such
    as emoji. Both validation and response checks must use the same unit.
    """
    return len(value.encode("utf-16-le", "surrogatepass")) // 2


def _valid_operation(value):
    return isinstance(value, str) and bool(_OPERATION_ID.fullmatch(value)) and value not in _FORBIDDEN_KEYS


def _annotation_item(value):
    if not isinstance(value, dict) or set(value) != {"node_id", "key", "markdown"}:
        raise ValueError("invalid_arguments")
    if not isinstance(value["node_id"], str) or not _NODE_ID.fullmatch(value["node_id"]):
        raise ValueError("invalid_arguments")
    if (
        not isinstance(value["key"], str)
        or not _ANNOTATION_KEY.fullmatch(value["key"])
        or value["key"] in _FORBIDDEN_KEYS
    ):
        raise ValueError("invalid_arguments")
    if not isinstance(value["markdown"], str) or _utf16_length(value["markdown"]) > _MAX_ANNOTATION_LEN:
        raise ValueError("invalid_arguments")


def _text_change(value):
    if not isinstance(value, dict) or set(value) != {"node_id", "characters"}:
        raise ValueError("invalid_arguments")
    if not isinstance(value["node_id"], str) or not _NODE_ID.fullmatch(value["node_id"]):
        raise ValueError("invalid_arguments")
    if not isinstance(value["characters"], str) or _utf16_length(value["characters"]) > _MAX_TEXT_LEN:
        raise ValueError("invalid_arguments")


def _arguments(definition, value):
    if not isinstance(value, dict):
        raise TypeError("invalid_arguments")
    schema = definition["schema"]
    if set(value) - set(schema["properties"]) or set(schema["required"]) - set(value):
        raise ValueError("invalid_arguments")
    arguments = deepcopy(value)
    method = definition["method"]
    if method is None:
        return None, arguments
    connection = arguments.pop("connection_id")
    if not isinstance(connection, str) or not 1 <= len(connection) <= 128 or connection != connection.strip():
        raise ValueError("invalid_arguments")
    if "node_id" in arguments and (
        not isinstance(arguments["node_id"], str) or not _NODE_ID.fullmatch(arguments["node_id"])
    ):
        raise ValueError("invalid_arguments")
    if method.startswith("design.blueprint."):
        operation = arguments["operation_id"]
        if (
            not isinstance(operation, str)
            or not _OPERATION_ID.fullmatch(operation)
            or operation in {"__proto__", "constructor", "prototype"}
        ):
            raise ValueError("invalid_arguments")
        if method == _BLUEPRINT_METHOD:
            arguments["blueprint"] = validate_blueprint(arguments["blueprint"])
        else:
            root_id = arguments["root_node_id"]
            if not isinstance(root_id, str) or not _NODE_ID.fullmatch(root_id):
                raise ValueError("invalid_arguments")
            arguments.setdefault("limit", 2048)
            if type(arguments["limit"]) is not int or not 1 <= arguments["limit"] <= 2048:
                raise ValueError("invalid_arguments")
    if method == "document.read":
        arguments.setdefault("limit", 100)
        if type(arguments["limit"]) is not int or not 1 <= arguments["limit"] <= 200:
            raise ValueError("invalid_arguments")
    if method == "frame.create":
        arguments.setdefault("x", 0)
        arguments.setdefault("y", 0)
        arguments.setdefault("fill", "#3366FF")
    if method == "frame.update" and not _FRAME_FIELDS.intersection(arguments):
        raise ValueError("invalid_arguments")
    for key in _FRAME_FIELDS.intersection(arguments):
        item = arguments[key]
        if key == "name":
            valid = isinstance(item, str) and 1 <= len(item) <= 120 and bool(item.strip())
        elif key == "fill":
            valid = isinstance(item, str) and bool(_COLOR.fullmatch(item))
        elif key in {"width", "height"}:
            valid = _number(item, 1, 8192)
        else:
            valid = _number(item, -1000000, 1000000)
        if not valid:
            raise ValueError("invalid_arguments")
    if method == "node.export" and arguments["format"] not in _MIME_TYPES:
        raise ValueError("invalid_arguments")
    if method in WRITE_METHODS and not _valid_operation(arguments["operation_id"]):
        raise ValueError("invalid_arguments")
    if method == "annotation.set":
        _annotation_item(
            {
                "node_id": arguments["node_id"],
                "key": arguments["key"],
                "markdown": arguments["markdown"],
            }
        )
    elif method == "annotation.set_multiple":
        items = arguments["annotations"]
        if not isinstance(items, list) or not 1 <= len(items) <= _MAX_WRITE_ITEMS:
            raise ValueError("invalid_arguments")
        for item in items:
            _annotation_item(item)
        if len({item["node_id"] for item in items}) != len(items):
            raise ValueError("invalid_arguments")
        if len({(item["node_id"], item["key"]) for item in items}) != len(items):
            raise ValueError("invalid_arguments")
    elif method == "annotation.read":
        ids = arguments["node_ids"]
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 128
            or any(not isinstance(item, str) or not _NODE_ID.fullmatch(item) for item in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("invalid_arguments")
    elif method == "text.scan":
        arguments.setdefault("limit", 100)
        if type(arguments["limit"]) is not int or not 1 <= arguments["limit"] <= _MAX_SCAN_LIMIT:
            raise ValueError("invalid_arguments")
        if "cursor" in arguments and (
            not isinstance(arguments["cursor"], str)
            or not re.fullmatch(r"[0-9]{1,5}", arguments["cursor"])
            or int(arguments["cursor"]) > _MAX_SCAN_CURSOR
        ):
            raise ValueError("invalid_arguments")
    elif method == "text.set":
        _text_change({"node_id": arguments["node_id"], "characters": arguments["characters"]})
    elif method == "text.set_multiple":
        items = arguments["changes"]
        if not isinstance(items, list) or not 1 <= len(items) <= _MAX_WRITE_ITEMS:
            raise ValueError("invalid_arguments")
        for item in items:
            _text_change(item)
        if len({item["node_id"] for item in items}) != len(items):
            raise ValueError("invalid_arguments")
    return connection, arguments


def _export(data, arguments):
    required = {"node_id", "format", "mime_type", "data_base64", "byte_length"}
    if not isinstance(data, dict) or set(data) != required:
        raise ValueError("invalid_response")
    if data["node_id"] != arguments["node_id"] or data["format"] != arguments["format"]:
        raise ValueError("invalid_response")
    if data["mime_type"] != _MIME_TYPES[arguments["format"]]:
        raise ValueError("invalid_response")
    length = data["byte_length"]
    encoded = data["data_base64"]
    if type(length) is not int or not 1 <= length <= MAX_EXPORT_BYTES:
        raise ValueError("invalid_response")
    if not isinstance(encoded, str) or len(encoded) > _MAX_BASE64_CHARS:
        raise ValueError("invalid_response")
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("invalid_response") from None
    if len(decoded) != length or base64.b64encode(decoded).decode("ascii") != encoded:
        raise ValueError("invalid_response")
    if arguments["format"] == "PNG":
        if not decoded.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("invalid_response")
    else:
        if b"<!DOCTYPE" in decoded.upper() or b"<!ENTITY" in decoded.upper():
            raise ValueError("invalid_response")
        try:
            root = ElementTree.fromstring(decoded)
        except (ElementTree.ParseError, ValueError):
            raise ValueError("invalid_response") from None
        if root.tag not in {"svg", "{http://www.w3.org/2000/svg}svg"}:
            raise ValueError("invalid_response")
    output = deepcopy(data)
    output["sha256"] = hashlib.sha256(decoded).hexdigest()
    return output


def _blueprint_result(data, arguments):
    fields = {
        "receipt",
        "nodes",
        "collections",
        "variables",
        "component_sets",
        "roots",
        "expanded_node_count",
        "run_root_id",
    }
    if not isinstance(data, dict) or set(data) != fields:
        raise ValueError("invalid_response")
    receipt = partial_receipt(data["receipt"], arguments["operation_id"])
    if receipt is None or receipt["stage"] != "complete" or not receipt["mutation_attempted"]:
        raise ValueError("invalid_response")
    count = data["expanded_node_count"]
    created = set(receipt["created_node_ids"])
    if type(count) is not int or not 1 <= count <= 2048 or count != len(created):
        raise ValueError("invalid_response")
    root_id = data["run_root_id"]
    if not isinstance(root_id, str) or root_id not in created:
        raise ValueError("invalid_response")
    if data["roots"] != [root_id] or receipt["root_ids"] != [root_id]:
        raise ValueError("invalid_response")
    domains = {
        "nodes": (2048, created),
        "collections": (1, set(receipt["collection_ids"])),
        "variables": (64, set(receipt["variable_ids"])),
        "component_sets": (32, set(receipt["component_set_ids"])),
    }
    blueprint = arguments["blueprint"]
    expected_nodes = {}

    def collect(node):
        expected_nodes[node["key"]] = node
        for child in node.get("children", []):
            collect(child)

    for node in blueprint["node_trees"]:
        collect(node)
    expected_keys = {
        "nodes": set(expected_nodes),
        "collections": {blueprint["variables"]["collection"]["key"]},
        "variables": {item["key"] for item in blueprint["variables"]["items"]},
        "component_sets": {item["key"] for item in blueprint["component_sets"]},
    }
    for name, (limit, known_ids) in domains.items():
        mapping = data[name]
        if not isinstance(mapping, dict) or len(mapping) > limit or set(mapping) != expected_keys[name]:
            raise ValueError("invalid_response")
        if any(
            not isinstance(key, str)
            or not _LOGICAL_KEY.fullmatch(key)
            or key in {"__proto__", "constructor", "prototype"}
            or not isinstance(value, str)
            or not _NODE_ID.fullmatch(value)
            or value not in known_ids
            for key, value in mapping.items()
        ):
            raise ValueError("invalid_response")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("invalid_response")
        if name != "nodes" and set(mapping.values()) != known_ids:
            raise ValueError("invalid_response")
    if not set(receipt["component_set_ids"]).issubset(created):
        raise ValueError("invalid_response")
    counts = {}

    def expanded(node):
        key = node["key"]
        if key not in counts:
            counts[key] = (
                expanded(expected_nodes[node["component_ref"]])
                if node["type"] == "INSTANCE"
                else 1 + sum(expanded(child) for child in node.get("children", []))
            )
        return counts[key]

    expected_count = (
        1 + len(blueprint["component_sets"]) + sum(expanded(node) for node in blueprint["node_trees"])
    )
    if count != expected_count:
        raise ValueError("invalid_response")
    return deepcopy(data)


def _blueprint_read_result(data, arguments):
    fields = {
        "receipt",
        "run_root_id",
        "nodes",
        "collections",
        "variables",
        "component_sets",
        "truncated",
        "expanded_node_count",
    }
    if not isinstance(data, dict) or set(data) != fields or data["run_root_id"] != arguments["root_node_id"]:
        raise ValueError("invalid_response")
    receipt = partial_receipt(data["receipt"], arguments["operation_id"])
    if receipt is None or receipt["stage"] != "read" or receipt["mutation_attempted"]:
        raise ValueError("invalid_response")
    if any(
        receipt[key]
        for key in ("created_node_ids", "collection_ids", "variable_ids", "component_set_ids", "root_ids")
    ):
        raise ValueError("invalid_response")
    nodes = data["nodes"]
    count = data["expanded_node_count"]
    if (
        not isinstance(nodes, list)
        or type(count) is not int
        or count != len(nodes)
        or not 1 <= count <= arguments["limit"]
        or type(data["truncated"]) is not bool
    ):
        raise ValueError("invalid_response")
    ids = []
    for node in nodes:
        if (
            not isinstance(node, dict)
            or not isinstance(node.get("id"), str)
            or not _NODE_ID.fullmatch(node["id"])
        ):
            raise ValueError("invalid_response")
        ids.append(node["id"])
    if len(set(ids)) != count or ids[0] != data["run_root_id"]:
        raise ValueError("invalid_response")
    for key, limit in (("collections", 1), ("variables", 64), ("component_sets", 32)):
        if not isinstance(data[key], list) or len(data[key]) > limit:
            raise ValueError("invalid_response")
        identifiers = []
        for resource in data[key]:
            identifier = (
                resource
                if key == "component_sets"
                else resource.get("id")
                if isinstance(resource, dict)
                else None
            )
            if not isinstance(identifier, str) or not _NODE_ID.fullmatch(identifier):
                raise ValueError("invalid_response")
            identifiers.append(identifier)
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("invalid_response")
    collection_ids = {item["id"] for item in data["collections"]}
    if any(item.get("collection_id") not in collection_ids for item in data["variables"]):
        raise ValueError("invalid_response")
    if not _within_budget(data):
        raise ValueError("invalid_response")
    return deepcopy(data)


def _requested_writes(arguments, method):
    """Rebuild the exact request as a node_id -> expected-content mapping.

    A completed write result is cross-checked against this mapping so a receipt
    or `annotations`/`changes` entry for a node or value that was never requested
    cannot be accepted as a successful response.
    """
    if method == "annotation.set":
        return {arguments["node_id"]: {"key": arguments["key"], "markdown": arguments["markdown"]}}
    if method == "annotation.set_multiple":
        return {
            item["node_id"]: {"key": item["key"], "markdown": item["markdown"]}
            for item in arguments["annotations"]
        }
    if method == "text.set":
        return {arguments["node_id"]: {"characters": arguments["characters"]}}
    return {item["node_id"]: {"characters": item["characters"]} for item in arguments["changes"]}


def _write_result(data, arguments, method):
    """Validate a bounded, request-correlated write result and its receipt."""
    required = {"receipt", "applied_count"}
    if not isinstance(data, dict) or not required <= set(data):
        raise ValueError("invalid_response")
    receipt = write_receipt(data["receipt"], arguments["operation_id"])
    if receipt is None or receipt["stage"] != "complete" or not receipt["mutation_attempted"]:
        raise ValueError("invalid_response")
    applied = receipt["applied_node_ids"]
    failed = receipt["failed_node_ids"]
    skipped = receipt["skipped_node_ids"]
    count = data["applied_count"]
    if type(count) is not int or count != len(applied) or not 0 <= count <= _MAX_WRITE_ITEMS:
        raise ValueError("invalid_response")

    requested = _requested_writes(arguments, method)
    # The three receipt lists partition the requested nodes exactly: no foreign
    # node, no omission and no duplicate. A completed write leaves no node failed.
    touched = applied + failed + skipped
    if len(touched) != len(set(touched)) or set(touched) != set(requested) or failed:
        raise ValueError("invalid_response")

    # Single-item writes either apply the one node, or (annotations only) skip
    # it legitimately when the per-node annotation limit is reached. A valid
    # skip has applied_count 0 and must not be treated as an invalid response.
    if method == "text.set" and count != 1:
        raise ValueError("invalid_response")
    if method == "annotation.set":
        if count == 1 and skipped:
            raise ValueError("invalid_response")
        if count == 0 and (len(skipped) != 1 or applied):
            raise ValueError("invalid_response")
        if count not in (0, 1):
            raise ValueError("invalid_response")

    if method.startswith("annotation."):
        if "annotations" not in data or not isinstance(data["annotations"], list):
            raise ValueError("invalid_response")
        if len(data["annotations"]) != count:
            raise ValueError("invalid_response")
        for item in data["annotations"]:
            if not isinstance(item, dict) or set(item) != {"node_id", "key", "created"}:
                raise ValueError("invalid_response")
            if (
                not isinstance(item["node_id"], str)
                or item["node_id"] not in requested
                or not isinstance(item["key"], str)
                or item["key"] != requested[item["node_id"]]["key"]
                or type(item["created"]) is not bool
            ):
                raise ValueError("invalid_response")
        if {item["node_id"] for item in data["annotations"]} != set(applied):
            raise ValueError("invalid_response")
        if set(data) != {"receipt", "applied_count", "annotations", "skipped_count"}:
            raise ValueError("invalid_response")
        if type(data["skipped_count"]) is not int or not 0 <= data["skipped_count"] <= _MAX_WRITE_ITEMS:
            raise ValueError("invalid_response")
        if data["skipped_count"] != len(skipped):
            raise ValueError("invalid_response")
    else:
        if "changes" not in data or not isinstance(data["changes"], list):
            raise ValueError("invalid_response")
        if len(data["changes"]) != count:
            raise ValueError("invalid_response")
        for item in data["changes"]:
            if not isinstance(item, dict) or set(item) != {"node_id", "characters"}:
                raise ValueError("invalid_response")
            if (
                not isinstance(item["node_id"], str)
                or item["node_id"] not in requested
                or not isinstance(item["characters"], str)
                or _utf16_length(item["characters"]) > _MAX_TEXT_LEN
                or item["characters"] != requested[item["node_id"]]["characters"]
            ):
                raise ValueError("invalid_response")
        if {item["node_id"] for item in data["changes"]} != set(applied):
            raise ValueError("invalid_response")
        if set(data) != {"receipt", "applied_count", "changes"}:
            raise ValueError("invalid_response")
    if not _within_budget(data):
        raise ValueError("invalid_response")
    return deepcopy(data)


def _annotation_read_result(data, arguments):
    if not isinstance(data, dict) or set(data) != {"annotations", "count"}:
        raise ValueError("invalid_response")
    items = data["annotations"]
    count = data["count"]
    if not isinstance(items, list) or type(count) is not int or count != len(items) or count > 128:
        raise ValueError("invalid_response")
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"node_id", "annotations"}:
            raise ValueError("invalid_response")
        if (
            not isinstance(item["node_id"], str)
            or not _NODE_ID.fullmatch(item["node_id"])
            or item["node_id"] not in arguments["node_ids"]
            or item["node_id"] in seen
        ):
            raise ValueError("invalid_response")
        seen.add(item["node_id"])
        notes = item["annotations"]
        if not isinstance(notes, list) or len(notes) > 64:
            raise ValueError("invalid_response")
        for note in notes:
            if not isinstance(note, dict) or set(note) != {"key", "markdown", "created_at", "updated_at"}:
                raise ValueError("invalid_response")
            if (
                not isinstance(note["key"], str)
                or not _ANNOTATION_KEY.fullmatch(note["key"])
                or not isinstance(note["markdown"], str)
                or _utf16_length(note["markdown"]) > _MAX_ANNOTATION_LEN
            ):
                raise ValueError("invalid_response")
            if any(
                note[field] is not None
                and (not isinstance(note[field], (int, float)) or isinstance(note[field], bool))
                for field in ("created_at", "updated_at")
            ):
                raise ValueError("invalid_response")
    if not _within_budget(data):
        raise ValueError("invalid_response")
    return deepcopy(data)


def _text_scan_result(data, arguments):
    if not isinstance(data, dict) or set(data) != {"nodes", "scanned", "next_cursor", "truncated"}:
        raise ValueError("invalid_response")
    nodes = data["nodes"]
    scanned = data["scanned"]
    if (
        not isinstance(nodes, list)
        or len(nodes) > arguments["limit"]
        or type(scanned) is not int
        or not 0 <= scanned <= _MAX_SCAN_CURSOR
        or type(data["truncated"]) is not bool
    ):
        raise ValueError("invalid_response")
    cursor = 0 if "cursor" not in arguments else int(arguments["cursor"])
    if cursor > scanned and cursor != 0:
        raise ValueError("invalid_response")
    if not data["truncated"] and data["next_cursor"] is not None:
        raise ValueError("invalid_response")
    if data["next_cursor"] is not None and (
        not isinstance(data["next_cursor"], str)
        or not re.fullmatch(r"[0-9]{1,5}", data["next_cursor"])
        or int(data["next_cursor"]) <= cursor
        # A cursor at the node cap cannot yield further nodes; emitting it
        # strands pagination in an endless empty-page loop.
        or int(data["next_cursor"]) >= _MAX_SCAN_CURSOR
    ):
        raise ValueError("invalid_response")
    seen = set()
    for item in nodes:
        if not isinstance(item, dict) or set(item) != {
            "id",
            "name",
            "characters",
            "characters_length",
            "characters_truncated",
        }:
            raise ValueError("invalid_response")
        if (
            not isinstance(item["id"], str)
            or not _NODE_ID.fullmatch(item["id"])
            or item["id"] in seen
            or not isinstance(item["name"], str)
            or len(item["name"]) > 512
            or not isinstance(item["characters"], str)
            or _utf16_length(item["characters"]) > _MAX_TEXT_LEN
            or type(item["characters_length"]) is not int
            or not 0 <= item["characters_length"] <= 1000000
            or type(item["characters_truncated"]) is not bool
        ):
            raise ValueError("invalid_response")
        expected_truncated = item["characters_length"] != _utf16_length(item["characters"])
        if item["characters_truncated"] != expected_truncated:
            raise ValueError("invalid_response")
        seen.add(item["id"])
    if not _within_budget(data):
        raise ValueError("invalid_response")
    return deepcopy(data)


def _failure(code, dispatched=False, receipt=None):
    context = {"partial_receipt": receipt} if receipt is not None else {}
    return ToolResultEnvelope.fail(
        "The Figma operation could not complete.",
        error=code,
        dispatched=dispatched,
        outcome="indeterminate" if dispatched else "not_dispatched",
        persistence="unverified",
        native_acceptance="unverified",
        **context,
    ).to_dict()


class FigmaTools:
    """Validate one typed operation and invoke the binding exactly once."""

    def __init__(self, binding):
        self.binding = binding

    def invoke(self, name, parameters):
        definition = _DEFINITIONS.get(name)
        if definition is None:
            return _failure("invalid_arguments")
        try:
            connection, arguments = _arguments(definition, parameters)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return _failure("invalid_arguments")
        if definition["method"] is None:
            try:
                status = deepcopy(self.binding.status())
                if not isinstance(status, dict) or status.get("state") not in {
                    "disconnected",
                    "paired",
                    "unavailable",
                }:
                    raise ValueError("invalid_response")
                status["persistence"] = status["native_acceptance"] = "unverified"
                return ToolResultEnvelope.ok("Observed adapter binding status.", **status).to_dict()
            except Exception:  # noqa: BLE001 - Never expose binding or pairing details across this boundary.
                return _failure("internal_error")
        try:
            result = self.binding.call(connection, definition["method"], arguments)
        except BindingError as error:
            receipt = None
            if definition["method"] in RECEIPT_METHODS:
                validator = partial_receipt if definition["method"] == _BLUEPRINT_METHOD else write_receipt
                receipt = validator(error.receipt, arguments.get("operation_id"))
            return _failure(error.code, error.dispatched is True, receipt)
        except Exception:  # noqa: BLE001 - An unexpected binding failure has an indeterminate native outcome.
            return _failure("internal_error", dispatched=True)
        try:
            if (
                not isinstance(result, dict)
                or result.get("ok") is not True
                or not isinstance(result.get("document"), dict)
                or not isinstance(result.get("data"), dict)
            ):
                raise ValueError("invalid_response")
            document = deepcopy(result["document"])
            data = deepcopy(result["data"])
            method = definition["method"]
            if method == "node.export":
                data = _export(data, arguments)
            elif method == _BLUEPRINT_METHOD:
                data = _blueprint_result(data, arguments)
            elif method == "design.blueprint.read":
                data = _blueprint_read_result(data, arguments)
            elif method in WRITE_METHODS:
                data = _write_result(data, arguments, method)
            elif method == "annotation.read":
                data = _annotation_read_result(data, arguments)
            elif method == "text.scan":
                data = _text_scan_result(data, arguments)
            json.dumps({"document": document, "data": data}, allow_nan=False)
            return ToolResultEnvelope.ok(
                "Figma response received; native persistence requires reopen readback.",
                document=document,
                data=data,
                persistence="unverified",
                native_acceptance="unverified",
                verified=False,
            ).to_dict()
        except (TypeError, ValueError, OverflowError, RecursionError):
            receipt = None
            if definition["method"] in RECEIPT_METHODS and isinstance(result, dict):
                payload = result.get("data")
                if isinstance(payload, dict):
                    validator = (
                        partial_receipt if definition["method"] == _BLUEPRINT_METHOD else write_receipt
                    )
                    receipt = validator(payload.get("receipt"), arguments.get("operation_id"))
            invalidate = getattr(self.binding, "invalidate_response", None)
            if callable(invalidate):
                try:
                    invalidate(connection)
                except Exception:  # noqa: BLE001, S110 - Never log a foreign callback's private details.
                    pass
            return _failure("invalid_response", dispatched=True, receipt=receipt)
