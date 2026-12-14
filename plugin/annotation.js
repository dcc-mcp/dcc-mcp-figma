/* Bounded collaboration annotation and batch text operations for the plugin. */
"use strict";

/*
 * Annotations are review notes stored in the official per-node plugin data
 * string key/value store under one fixed tag. They are data, never executable
 * instructions. Text edits use the official TEXT `characters` property.
 *
 * This engine only creates or updates observed nodes in the bound page. It
 * never creates or removes nodes and it never follows arbitrary code. Every
 * write is request-correlated by an operation id that grants no authority.
 */
function createAnnotationEngine(figmaApi, dependencies) {
  const {
    scope, guardedAwait, ensureMarker, boundNode, lookup, fail,
  } = dependencies;

  const MAX_ITEMS = 512;
  const MAX_SCAN_NODES = 4096;
  const MAX_TEXT_LEN = 8192;
  const MAX_ANNOTATION_LEN = 8192;
  const MAX_VALUE_BYTES = 2 * 1024 * 1024;
  const RESPONSE_OVERHEAD_BYTES = 16 * 1024;
  const MAX_ANNOTATIONS_PER_NODE = 64;
  const ANNOTATION_TAG = "dcc_mcp_annotations";
  const TEXT_TAG = "dcc_mcp_text_edits";
  const nativeIdPattern = /^[A-Za-z0-9_:;.-]{1,128}$/;
  const logicalPattern = /^[A-Za-z0-9_-]{1,80}$/;
  const forbidden = new Set(["__proto__", "constructor", "prototype"]);
  const WRITE_METHODS = new Set(["annotation.set", "annotation.set_multiple", "text.set", "text.set_multiple"]);

  function invalid() { fail("invalid_arguments"); }
  function own(value, key) { return Object.prototype.hasOwnProperty.call(value, key); }
  function isObject(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }
  function fields(value, required, optional) {
    if (!isObject(value)) invalid();
    const allowed = new Set(required.concat(optional || []));
    if (required.some(key => !own(value, key)) || Object.keys(value).some(key => !allowed.has(key) || forbidden.has(key))) invalid();
  }
  function operation(value) { return typeof value === "string" && logicalPattern.test(value) && !forbidden.has(value); }
  function nodeId(value) { return typeof value === "string" && nativeIdPattern.test(value) && !forbidden.has(value); }
  function annotationText(value) { return typeof value === "string" && value.length <= MAX_ANNOTATION_LEN; }
  function textValue(value) { return typeof value === "string" && value.length <= MAX_TEXT_LEN; }
  function utf8Length(value) {
    let size = 0;
    for (const character of value) {
      const code = character.codePointAt(0);
      size += code < 128 ? 1 : code < 2048 ? 2 : code < 65536 ? 3 : 4;
    }
    return size;
  }
  function utf8Bytes(value) { return utf8Length(JSON.stringify(value)); }
  function withinBudget(value) { return utf8Bytes(value) <= MAX_VALUE_BYTES - RESPONSE_OVERHEAD_BYTES; }
  function copy(value) { return JSON.parse(JSON.stringify(value)); }

  // Slice to a UTF-16 code-unit length without leaving a dangling surrogate.
  // A high surrogate at the cut boundary is dropped so the emitted string is
  // always well-formed and characters_truncated reflects a real loss.
  function truncateUnits(value, limit) {
    if (value.length <= limit) return value;
    let end = limit;
    const boundary = value.charCodeAt(limit - 1);
    if (boundary >= 0xD800 && boundary <= 0xDBFF) end = limit - 1;
    return value.slice(0, end);
  }

  function receipt(operationId, stage) {
    return { schema_version: 1, operation_id: operationId, stage, mutation_attempted: false,
      completed_steps: 0, applied_node_ids: [], failed_node_ids: [], skipped_node_ids: [] };
  }

  // Build the largest successful response this request can produce, before any
  // native mutation. The text characters (and node IDs) are echoed back in the
  // result, so a request whose projected response exceeds the bridge budget
  // must be rejected up front; a post-write rejection would drop the receipt.
  function projectedResponse(method, params) {
    const items = method === "annotation.set" ? [params]
      : method === "annotation.set_multiple" ? params.annotations
        : method === "text.set" ? [params] : params.changes;
    const nodeIds = items.map(item => item.node_id);
    const projectedReceipt = {
      schema_version: 1, operation_id: params.operation_id, stage: "complete",
      mutation_attempted: true, completed_steps: items.length * 2 + 2,
      applied_node_ids: nodeIds.slice(), failed_node_ids: [], skipped_node_ids: [],
    };
    if (method === "annotation.set" || method === "annotation.set_multiple") {
      return { receipt: projectedReceipt,
        annotations: items.map(item => ({ node_id: item.node_id, key: item.key, created: false })),
        applied_count: items.length, skipped_count: 0 };
    }
    return { receipt: projectedReceipt,
      changes: items.map(item => ({ node_id: item.node_id, characters: item.characters })),
      applied_count: items.length };
  }

  function attach(error, value) {
    if (error && typeof error === "object") { error.receipt = copy(value); return error; }
    const wrapped = new Error("host_error"); wrapped.receipt = copy(value); return wrapped;
  }

  function mutate(context, progress, action) {
    scope(context);
    progress.mutation_attempted = true;
    action();
    scope(context);
    progress.completed_steps += 1;
  }

  function validateCommon(params) {
    return typeof params.expected_plugin_instance === "string" && params.expected_plugin_instance.length > 0 &&
      params.expected_plugin_instance.length <= 128 && typeof params.page_id === "string" &&
      params.page_id.length > 0 && params.page_id.length <= 200 &&
      (params.document_marker === null ||
        (typeof params.document_marker === "string" && params.document_marker.length > 0 &&
          params.document_marker.length <= 128)) &&
      Number.isSafeInteger(params.deadline_ms) && params.deadline_ms > 0;
  }

  function annotationItem(value) {
    fields(value, ["node_id", "key", "markdown"], []);
    if (!nodeId(value.node_id) || !operation(value.key) || !annotationText(value.markdown)) invalid();
  }

  function textItem(value) {
    fields(value, ["node_id", "characters"], []);
    if (!nodeId(value.node_id) || !textValue(value.characters)) invalid();
  }

  function validate(method, params) {
    const common = ["expected_plugin_instance", "page_id", "document_marker", "deadline_ms"];
    if (method === "annotation.set") {
      fields(params, common.concat(["operation_id", "node_id", "key", "markdown"]), []);
      if (!operation(params.operation_id)) invalid();
      annotationItem({ node_id: params.node_id, key: params.key, markdown: params.markdown });
    } else if (method === "annotation.set_multiple") {
      fields(params, common.concat(["operation_id", "annotations"]), []);
      if (!operation(params.operation_id)) invalid();
      if (!Array.isArray(params.annotations) || params.annotations.length === 0 ||
          params.annotations.length > MAX_ITEMS) invalid();
      const keys = new Set();
      let seen = new Set();
      let bytes = 0;
      for (const item of params.annotations) {
        annotationItem(item);
        if (seen.has(item.node_id)) invalid();
        seen.add(item.node_id);
        const composite = item.node_id + "/" + item.key;
        if (keys.has(composite)) invalid();
        keys.add(composite);
        bytes += utf8Length(item.markdown);
      }
      if (bytes > MAX_VALUE_BYTES / 2) invalid();
    } else if (method === "annotation.read") {
      fields(params, common.concat(["node_ids"]), []);
      if (!Array.isArray(params.node_ids) || params.node_ids.length === 0 ||
          params.node_ids.length > 128 || !params.node_ids.every(nodeId) ||
          new Set(params.node_ids).size !== params.node_ids.length) invalid();
    } else if (method === "text.set") {
      fields(params, common.concat(["operation_id", "node_id", "characters"]), []);
      if (!operation(params.operation_id)) invalid();
      textItem({ node_id: params.node_id, characters: params.characters });
    } else if (method === "text.set_multiple") {
      fields(params, common.concat(["operation_id", "changes"]), []);
      if (!operation(params.operation_id)) invalid();
      if (!Array.isArray(params.changes) || params.changes.length === 0 ||
          params.changes.length > MAX_ITEMS) invalid();
      const seen = new Set();
      let bytes = 0;
      for (const item of params.changes) {
        textItem(item);
        if (seen.has(item.node_id)) invalid();
        seen.add(item.node_id);
        bytes += utf8Length(item.characters);
      }
      if (bytes > MAX_VALUE_BYTES / 2) invalid();
    } else if (method === "text.scan") {
      fields(params, common, ["limit", "cursor"]);
      if (own(params, "limit") && (!Number.isInteger(params.limit) || params.limit < 1 || params.limit > 200)) invalid();
      if (own(params, "cursor") && (typeof params.cursor !== "string" || !/^[0-9]{1,5}$/.test(params.cursor) ||
          Number(params.cursor) > MAX_SCAN_NODES)) invalid();
    } else {
      fail("unsupported_method");
    }
    if (!validateCommon(params)) invalid();
    if (utf8Length(JSON.stringify(params)) > MAX_VALUE_BYTES) invalid();
    return null;
  }

  function currentAnnotations(node) {
    if (typeof node.getPluginData !== "function" || typeof node.setPluginData !== "function") fail("host_error");
    const raw = node.getPluginData(ANNOTATION_TAG);
    if (raw === "") return {};
    if (typeof raw !== "string" || raw.length > MAX_VALUE_BYTES) fail("host_error");
    let value;
    try { value = JSON.parse(raw); } catch (_) { fail("host_error"); }
    if (!isObject(value)) fail("host_error");
    for (const key of Object.keys(value)) {
      if (!operation(key) || !isObject(value[key]) || !annotationText(value[key].markdown)) fail("host_error");
    }
    return value;
  }

  function persist(context, progress, node, key, encoded) {
    if (utf8Length(encoded) > MAX_VALUE_BYTES) fail("host_error");
    mutate(context, progress, () => {
      boundNode(context, node);
      node.setPluginData(key, encoded);
    });
  }

  function validFont(font) {
    return font && typeof font === "object" && typeof font.family === "string" &&
      typeof font.style === "string" && !forbidden.has(font.family) && !forbidden.has(font.style);
  }

  // Collect every font a TEXT node uses. node.fontName is figma.mixed when a
  // node spans multiple fonts; getRangeAllFontNames enumerates them. Unknown
  // host capabilities fail closed rather than writing with a font unloaded.
  function textFonts(node) {
    const fonts = [];
    function add(font) {
      if (!validFont(font)) fail("host_error");
      fonts.push({ family: font.family, style: font.style });
    }
    if (node.fontName === figmaApi.mixed) {
      if (typeof node.getRangeAllFontNames !== "function") fail("host_error");
      const found = node.getRangeAllFontNames(0, node.characters.length);
      if (!Array.isArray(found) || found.length === 0) fail("host_error");
      found.forEach(add);
    } else {
      add(node.fontName);
    }
    return fonts;
  }

  async function setAnnotations(context, progress, items) {
    const entries = [];
    for (const item of items) {
      const node = await lookup(context, item.node_id);
      boundNode(context, node);
      entries.push({ node, store: currentAnnotations(node) });
    }
    const result = [];
    for (let index = 0; index < items.length; index += 1) {
      const item = items[index];
      const entry = entries[index];
      const creating = !own(entry.store, item.key);
      if (creating && Object.keys(entry.store).length >= MAX_ANNOTATIONS_PER_NODE) {
        progress.skipped_node_ids.push(item.node_id);
        continue;
      }
      mutate(context, progress, () => {
        boundNode(context, entry.node);
        const prior = own(entry.store, item.key) ? entry.store[item.key].created_at : null;
        entry.store[item.key] = {
          markdown: item.markdown,
          created_at: prior === null || prior === undefined ? figmaApi.now ? figmaApi.now() : null : prior,
          updated_at: figmaApi.now ? figmaApi.now() : null,
        };
      });
      persist(context, progress, entry.node, ANNOTATION_TAG, JSON.stringify(entry.store));
      // persist has returned: the native store change already happened, so the
      // node belongs in the receipt even if a later check fails.
      progress.applied_node_ids.push(item.node_id);
      result.push({ node_id: item.node_id, key: item.key, created: creating });
    }
    return { annotations: result, applied_count: result.length,
      skipped_count: progress.skipped_node_ids.length };
  }

  async function setText(context, progress, items) {
    if (typeof figmaApi.loadFontAsync !== "function") fail("host_error");
    const nodes = [];
    for (const item of items) {
      const node = await lookup(context, item.node_id);
      boundNode(context, node);
      if (node.type !== "TEXT" || typeof node.characters !== "string") invalid();
      nodes.push(node);
    }
    // A TEXT node's font must be loaded before its characters can be changed;
    // otherwise Figma throws and the edit (and its receipt) is lost. A node may
    // use multiple fonts (node.fontName === figma.mixed) or have mixed ranges;
    // load every font the node uses before any write begins.
    const fonts = new Map();
    for (const node of nodes) {
      for (const font of textFonts(node)) {
        const key = font.family + "|" + font.style;
        if (!fonts.has(key)) fonts.set(key, font);
      }
    }
    for (const font of fonts.values()) {
      await guardedAwait(context, () => figmaApi.loadFontAsync(copy(font)));
    }
    const result = [];
    for (let index = 0; index < items.length; index += 1) {
      const item = items[index];
      const node = nodes[index];
      mutate(context, progress, () => {
        boundNode(context, node);
        if (typeof node.characters !== "string") fail("host_error");
        node.characters = item.characters;
      });
      // The native change has happened. Record the applied ID immediately so a
      // later scope check or metadata write failure keeps a truthful receipt.
      progress.applied_node_ids.push(item.node_id);
      if (typeof node.setPluginData === "function") {
        persist(context, progress, node, TEXT_TAG,
          JSON.stringify({ operation_id: progress.operation_id, length: utf8Length(item.characters) }));
      }
      result.push({ node_id: item.node_id, characters: item.characters });
    }
    return { changes: result, applied_count: result.length };
  }

  function flattenTextNodes(context) {
    const collected = [];
    const stack = Array.from(figmaApi.currentPage.children || []);
    let visited = 0;
    while (stack.length && visited < MAX_SCAN_NODES) {
      const node = stack.pop();
      visited += 1;
      boundNode(context, node);
      if (node.type === "TEXT") collected.push(node);
      if (node.children) for (let index = node.children.length - 1; index >= 0; index -= 1) stack.push(node.children[index]);
    }
    return { collected, visited, exhausted: stack.length === 0 };
  }

  function scanText(context, params) {
    const limit = own(params, "limit") ? params.limit : 100;
    const cursor = own(params, "cursor") ? Number(params.cursor) : 0;
    const { collected, visited, exhausted } = flattenTextNodes(context);
    const bounded = !exhausted && visited >= MAX_SCAN_NODES;
    function build(count) {
      const slice = collected.slice(cursor, cursor + count);
      const nodes = slice.map((node) => {
        boundNode(context, node);
        if (typeof node.characters !== "string") fail("host_error");
        const full = node.characters;
        const characters = truncateUnits(full, MAX_TEXT_LEN);
        return {
          id: node.id,
          name: node.name,
          characters,
          characters_length: full.length,
          characters_truncated: full.length !== characters.length,
        };
      });
      const next = cursor + nodes.length;
      const more = next < collected.length;
      return {
        nodes,
        scanned: collected.length,
        // A cursor is only emitted when it strictly advances and stays within
        // the reachable range; otherwise pagination could never progress and
        // the next request would be rejected as an invalid response.
        next_cursor: more && next > cursor && next < MAX_SCAN_NODES ? String(next) : null,
        truncated: more || bounded,
      };
    }
    let result = build(Math.min(limit, collected.length - cursor));
    // Keep the full serialized page under the transport budget. Shrinking the
    // page is safe because next_cursor always points at the first unreached node.
    let count = Math.min(limit, collected.length - cursor);
    while (!withinBudget(result) && count > 0) {
      count = Math.floor(count / 2);
      result = build(count);
      if (count === 0) break;
    }
    return result;
  }

  async function readAnnotations(context, params) {
    const result = [];
    for (const id of params.node_ids) {
      const node = await lookup(context, id);
      boundNode(context, node);
      const store = currentAnnotations(node);
      result.push({ node_id: node.id, annotations: Object.keys(store).map((key) => ({
        key, markdown: store[key].markdown,
        created_at: store[key].created_at, updated_at: store[key].updated_at,
      })) });
      // Keep the whole response below the transport budget. A node whose notes
      // would overflow the budget makes the read indeterminate rather than
      // returning a response the bridge would silently drop.
      if (!withinBudget({ annotations: result, count: result.length })) fail("host_error");
    }
    return { annotations: result, count: result.length };
  }

  async function execute(context, method, params) {
    if (WRITE_METHODS.has(method)) {
      const progress = receipt(params.operation_id, "preflight");
      try {
        scope(context);
        // Validate the projected complete response against the bridge budget
        // before any native mutation. Text and node IDs are echoed back, so a
        // too-large response would be dropped after the write, losing the
        // receipt of a change that already happened.
        if (!withinBudget(projectedResponse(method, params))) fail("invalid_arguments");
        // The marker write (when needed) is itself a mutation. Mark the attempt
        // before it so a scope change during that write keeps a truthful receipt.
        progress.mutation_attempted = true;
        progress.stage = "applying";
        ensureMarker(context);
        scope(context);
        let data;
        if (method === "annotation.set") data = await setAnnotations(context, progress, [params]);
        else if (method === "annotation.set_multiple") data = await setAnnotations(context, progress, params.annotations);
        else if (method === "text.set") data = await setText(context, progress, [params]);
        else data = await setText(context, progress, params.changes);
        scope(context);
        progress.stage = "complete";
        const response = { receipt: copy(progress), ...data };
        // Preflight the full response size. The writes have already happened;
        // if the receipt would be dropped by the bridge, fail with a small
        // receipt-bearing error so the caller never loses the mutation receipt.
        if (!withinBudget(response)) fail("host_error");
        return response;
      } catch (error) { throw attach(error, progress); }
    }
    if (method === "annotation.read") return await readAnnotations(context, params);
    if (method === "text.scan") return scanText(context, params);
    fail("unsupported_method");
  }

  return { validate, execute };
}

if (typeof module !== "undefined" && module.exports) module.exports = { createAnnotationEngine };
