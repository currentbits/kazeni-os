"""Derive display dependencies from the current project's task records."""
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class TaskGraph:
    anchor: str
    layers: tuple[tuple[str, ...], ...]
    edges: tuple[tuple[str, str], ...]


def task_graphs(tasks):
    """Return one graph per connected group, including standalone sessions."""
    incoming = {key: {} for key in tasks}
    outgoing = {key: {} for key in tasks}

    def connect(source, target):
        if source in tasks and target in tasks and source != target:
            incoming[target][source] = None
            outgoing[source][target] = None

    leads = set()
    for key, task in tasks.items():
        children = task.get("children")
        if isinstance(children, list) and children:
            leads.add(key)
            children = list(dict.fromkeys(child for child in children if isinstance(child, str)))
            if task.get("strategy") == "workflow":
                from .fleet import final_steps, validate_needs
                try:
                    needs = validate_needs(task.get("needs"), len(children))
                except ValueError:
                    continue
                for index, sources in enumerate(needs):
                    for source in sources:
                        connect(children[source], children[index])
                for index in final_steps(needs):
                    connect(children[index], key)
            elif task.get("strategy") == "sequence":
                for source, target in zip(children, children[1:] + [key]):
                    connect(source, target)
            else:
                for child in children:
                    connect(child, key)
        source = task.get("delegated_from")
        if isinstance(source, str):
            connect(source, key)

    seen = set()
    for key in tasks:
        if key in seen:
            continue
        component = [key]
        seen.add(key)
        for node in component:
            for other in (*incoming[node], *outgoing[node]):
                if other not in seen:
                    component.append(other)
                    seen.add(other)
        yield _layered(component, incoming, outgoing, leads)


def _layered(component, incoming, outgoing, leads):
    degrees = {node: len(incoming[node]) for node in component}
    roots = sorted(node for node in component if not degrees[node])
    # For owner-planned parallel tasks, preserve the lead's assignment order.
    lead = min((node for node in component if node in leads), default=None)
    if lead is not None:
        positions = {node: index for index, node in enumerate(incoming[lead])}
        roots.sort(key=lambda node: positions.get(node, len(positions)))
    queue = deque(roots)
    rows = []
    ranks = {node: 0 for node in roots}
    while queue:
        node = queue.popleft()
        rank = ranks[node]
        if rank >= len(rows):
            rows.extend([] for _ in range(rank + 1 - len(rows)))
        rows[rank].append(node)
        for successor in outgoing[node]:
            ranks[successor] = max(ranks.get(successor, 0), rank + 1)
            degrees[successor] -= 1
            if not degrees[successor]:
                queue.append(successor)
    # Incomplete records can leave a cycle. Keep its tasks inspectable.
    remaining = sorted(node for node in component if degrees[node])
    if remaining:
        rows.append(remaining)
    edges = tuple((source, target) for row in rows for source in row
                  for target in outgoing[source] if not degrees[source] and not degrees[target])
    anchor = lead or (roots or remaining)[0]
    return TaskGraph(anchor, tuple(tuple(row) for row in rows), edges)
