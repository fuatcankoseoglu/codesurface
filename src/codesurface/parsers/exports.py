"""Resolve named and wildcard exports across local modules."""

from collections import defaultdict, deque
from dataclasses import dataclass, field


@dataclass
class ReExport:
    source: str
    name: str
    alias: str
    start: int
    end: int


@dataclass
class Module:
    exports: dict[str, list[dict]] = field(default_factory=dict)
    references: list[ReExport] = field(default_factory=list)


def resolve_bindings(modules: dict[str, Module], *, skip_default: bool = False):
    """Map each public name to its original records and its local re-export."""
    dependents = defaultdict(list)
    names = {}
    explicit = {}
    for path, module in modules.items():
        names[path] = {name: (records, None) for name, records in module.exports.items()}
        explicit[path] = set(module.exports)
        for ref in module.references:
            if ref.source in modules:
                dependents[ref.source].append((path, ref))
            if ref.name != "*":
                explicit[path].add(ref.alias)

    # Each name can appear once, then become ambiguous once. Cycles terminate.
    pending = deque((path, name) for path in dependents for name in names[path])
    while pending:
        source, name = pending.popleft()
        origin, _ = names[source][name]
        for path, ref in dependents.get(source, ()):
            if ref.name == "*":
                if (skip_default and name == "default") or name in explicit[path]:
                    continue
                alias = name
            elif ref.name == name:
                alias = ref.alias
            else:
                continue
            records = origin
            if alias in names[path]:
                previous, _ = names[path][alias]
                if previous is None or previous is records:
                    continue
                # Two different star exports provide the same name.
                records = None
            names[path][alias] = (records, ref)
            pending.append((path, alias))
    return names
