# Collaboration annotations and batch text editing

These tools bring design-review annotations and bounded batch text editing to
the paired Figma page. They are typed data operations only: there is no eval,
arbitrary script execution, remote asset URL or new document authority. Every
operation ID correlates a response; it never authorizes a write and is never a
permission token.

## Tools

| Tool | Purpose |
| --- | --- |
| `figma_annotation__set` | Create or update one Markdown review annotation on an observed node |
| `figma_annotation__set_multiple` | Create or update bounded annotations across several observed nodes |
| `figma_annotation__read` | Read bounded annotations stored on observed nodes |
| `figma_text__scan` | Scan TEXT nodes in the paired page with cursor pagination |
| `figma_text__set` | Replace the `characters` of one observed TEXT node |
| `figma_text__set_multiple` | Batch-replace characters on bounded observed TEXT nodes |

Annotations are stored in the official per-node plugin data string key/value
store under a fixed tag. They are review notes, not executable instructions,
and stay scoped to the bound document marker. Text edits use the official TEXT
`characters` property. Neither tool creates or removes nodes.

## Bounds and validation

- Annotation keys match `[A-Za-z0-9_-]{1,80}`; Markdown is at most 8192 UTF-16
  code units. Python and the plugin count length in the same unit, so astral
  characters such as emoji are bounded consistently on both sides.
- Batch operations accept 1 to 512 items with unique node IDs. Before changing
  `characters`, a text write loads the exact font of every target node.
- Text scan pages through at most 4096 nodes with a bounded decimal cursor and
  a page size up to 200; each `next_cursor` strictly advances and stays inside
  the reachable range, so pagination can always make progress. A scan page is
  halved as needed to keep its serialized response under the transport budget.
- Both Python and JavaScript validate the full argument shape before any
  document write. Unknown fields and forbidden keys are rejected. Completed
  write results are cross-checked against the request: every touched node and
  returned value must match what was requested.

## Receipts and safety

Write tools return a bounded, request-correlated receipt with `applied_node_ids`,
`failed_node_ids` and `skipped_node_ids`. It follows the same pattern as the
blueprint apply receipt: a mutation attempt in a failed or indeterminate result
still carries a truthful partial receipt, and the response never echoes foreign
error text or local paths. The full serialized response is preflighted against
the transport budget; an oversized success body degrades to a small,
receipt-bearing error so a completed mutation never loses its receipt. Results
remain `persistence: unverified` until a real Figma host confirms same-file
reopen readback.

All write tools are asynchronous Core jobs; poll only the Core-owned job route
and never replay an indeterminate operation.
