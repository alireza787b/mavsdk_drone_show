"""Bounded project-local immutable revision graphs; no persistence or domain rules."""
from collections import deque

from .contracts import normalize_references, revision_reference

MAX_GRAPH_REVISIONS = 10_000
MAX_GRAPH_REFERENCES = 100_000


def reference_key(reference):
    return reference["domain"], reference["resource_id"], reference["revision"]


def graph_order(records: list[dict], heads: list[dict]) -> tuple[list[dict], list[tuple]]:
    """Validate an exact head closure and return dependencies before dependants.

    Iterative traversal bounds work without relying on Python recursion depth.
    A reference to an older revision of the same resource is an ordinary edge.
    """
    if not isinstance(records, list) or not records or len(records) > MAX_GRAPH_REVISIONS:
        raise ValueError("Revision graph exceeds its record limit or is empty")
    if not isinstance(heads, list) or not heads or len(heads) > MAX_GRAPH_REVISIONS:
        raise ValueError("Revision graph requires bounded nonempty heads")
    normalized_heads = normalize_references(heads)
    if len({(head["domain"], head["resource_id"]) for head in normalized_heads}) != len(heads):
        raise ValueError("A resource may have only one graph head")
    index, dependencies, dependants = {}, {}, {}
    edge_count = 0
    for record in records:
        key = reference_key(revision_reference({field: record[field] for field in
                                               ("domain", "resource_id", "revision")}))
        if key in index:
            raise ValueError("Duplicate graph revision identity")
        index[key] = record
        references = normalize_references(record["references"])
        edge_count += len(references)
        if edge_count > MAX_GRAPH_REFERENCES:
            raise ValueError("Revision graph exceeds its reference limit")
        dependencies[key] = [reference_key(reference) for reference in references]
    for key, references in dependencies.items():
        for target in references:
            if target not in index:
                raise ValueError("Revision graph has a missing dependency")
            dependants.setdefault(target, []).append(key)
    reachable, pending = set(), [reference_key(head) for head in normalized_heads]
    while pending:
        key = pending.pop()
        if key not in index:
            raise ValueError("Revision graph head is missing")
        if key not in reachable:
            reachable.add(key)
            pending.extend(dependencies[key])
    if reachable != set(index):
        raise ValueError("Revision graph contains unreachable records")
    counts = {key: len(references) for key, references in dependencies.items()}
    ready = deque(sorted(key for key, count in counts.items() if count == 0))
    ordered = []
    while ready:
        key = ready.popleft()
        ordered.append(key)
        for dependant in dependants.get(key, ()):
            counts[dependant] -= 1
            if counts[dependant] == 0:
                ready.append(dependant)
    if len(ordered) != len(index):
        raise ValueError("Revision dependency cycles are not permitted")
    return normalized_heads, ordered
