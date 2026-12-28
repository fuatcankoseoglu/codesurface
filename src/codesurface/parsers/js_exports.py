"""Resolve static JavaScript and TypeScript re-exports within the index."""

import posixpath
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")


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


def module_name(path: str) -> str:
    # Keep existing FQNs, including the extension for JavaScript.
    if path.endswith((".ts", ".tsx")):
        path = posixpath.splitext(path)[0]
        if posixpath.basename(path) == "index":
            path = posixpath.dirname(path)
    return path.replace("/", ".")


def candidates(path: str, source: str):
    if not source.startswith(("./", "../")) and source not in (".", ".."):
        return
    base = posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
    if base == ".." or base.startswith("../"):
        return
    if base.endswith(EXTENSIONS):
        yield base
        # TypeScript projects can use the runtime extension in source imports.
        if base.endswith(".js"):
            yield base[:-3] + ".ts"
            yield base[:-3] + ".tsx"
        return
    for prefix in (base, posixpath.normpath(posixpath.join(base, "index"))):
        for ext in EXTENSIONS:
            yield prefix + ext


def _project(records: list[dict], path: str, name: str, ref: ReExport) -> list[dict]:
    """Expose the original signatures under the name and location in the barrel."""
    first = records[0]
    original = first["class_name"] or first["member_name"]
    public = original if name == "default" else name
    namespace = module_name(path)
    old = f"{first['namespace']}.{original}" if first["namespace"] else original
    new = f"{namespace}.{public}" if namespace else public
    result = []
    for record in records:
        item = dict(record, namespace=namespace, file_path=path,
                    line_start=ref.start, line_end=ref.end,
                    fqn=new + record["fqn"].removeprefix(old))
        if original != public:
            if item["class_name"] == original:
                item["class_name"] = public
            if record is first or (not item["class_name"] and item["member_name"] == original):
                if not item["class_name"]:
                    item["member_name"] = public
                item["signature"] = re.sub(
                    rf"(?<![\w$]){re.escape(original)}(?![\w$])",
                    lambda _: public, item["signature"], count=1,
                )
            elif item["signature"].startswith(original + "."):
                item["signature"] = public + item["signature"][len(original):]
        result.append(item)
    return result


def resolve_exports(modules: dict[str, Module], paths: list[str]) -> list[dict]:
    """Resolve each public name to its declaration before we copy any records."""
    dependents = defaultdict(list)
    names = {}
    explicit = {}
    for path, module in modules.items():
        names[path] = {name: (records, None) for name, records in module.exports.items()}
        explicit[path] = set(module.exports)
        for ref in module.references:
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
                if name == "default" or name in explicit[path]:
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

    result = {}
    for path in paths:
        for name, (records, ref) in names[path].items():
            if records is None:
                continue
            if ref:
                records = _project(records, path, name, ref)
            for record in records:
                result.setdefault(record["fqn"], record)
    return list(result.values())
