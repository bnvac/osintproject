"""Tie strength and path finding over the connection graph. Pure functions."""

from __future__ import annotations

import heapq
from typing import Hashable, Iterable

Node = Hashable
Evidence = tuple[Node, Node, str, float]  # (a, b, "explicit" | "co_mention", age_days)


def decay(weight: float, age_days: float, half_life_days: float) -> float:
    if half_life_days <= 0:
        return weight
    return weight * 0.5 ** (max(age_days, 0) / half_life_days)


def _edge(a: Node, b: Node) -> tuple[Node, Node]:
    return (a, b) if repr(a) <= repr(b) else (b, a)


def tie_strengths(
    evidence: Iterable[Evidence],
    explicit_weight: float,
    co_mention_weight: float,
    half_life_days: float,
) -> dict[tuple[Node, Node], float]:
    """Sum decayed evidence per undirected pair. Recent, explicit links count most."""
    out: dict[tuple[Node, Node], float] = {}
    for a, b, kind, age in evidence:
        if a == b:
            continue
        w = explicit_weight if kind == "explicit" else co_mention_weight
        key = _edge(a, b)
        out[key] = out.get(key, 0.0) + decay(w, age, half_life_days)
    return out


def strongest_path(strengths: dict[tuple[Node, Node], float], src: Node, dst: Node) -> list[Node] | None:
    """Dijkstra with cost 1/strength: the chain of strongest ties (a warm-intro route)."""
    if src == dst:
        return [src]
    adj: dict[Node, list[tuple[Node, float]]] = {}
    for (a, b), s in strengths.items():
        if s <= 0:
            continue
        adj.setdefault(a, []).append((b, 1.0 / s))
        adj.setdefault(b, []).append((a, 1.0 / s))
    dist = {src: 0.0}
    prev: dict[Node, Node] = {}
    heap = [(0.0, 0, src)]
    counter = 1
    while heap:
        d, _, node = heapq.heappop(heap)
        if node == dst:
            path = [dst]
            while path[-1] != src:
                path.append(prev[path[-1]])
            return path[::-1]
        if d > dist.get(node, float("inf")):
            continue
        for nxt, cost in adj.get(node, ()):
            nd = d + cost
            if nd < dist.get(nxt, float("inf")):
                dist[nxt] = nd
                prev[nxt] = node
                heapq.heappush(heap, (nd, counter, nxt))
                counter += 1
    return None
