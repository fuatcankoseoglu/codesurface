"""Read public Rust declarations and local module paths with Tree-sitter."""

import re
import sys
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_rust
from tree_sitter import Language, Node, Parser

from ..filters import PathFilter
from .base import BaseParser
from .exports import Module, ReExport, resolve_bindings

_RUST = Language(tree_sitter_rust.language())
_TYPES = {"struct_item", "union_item", "enum_item", "trait_item", "type_item", "mod_item"}
_METHODS = {"function_item", "function_signature_item"}
_FIELDS = {"const_item", "static_item", "associated_type", "field_declaration", "enum_variant"}


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", "replace") if node else ""


def _public(node: Node) -> bool:
    first = node.named_child(0) if node.named_child_count else None
    return bool(first and first.type == "visibility_modifier" and first.text == b"pub")


def _summary(node: Node) -> str:
    lines = []
    prev = node.prev_named_sibling
    while prev:
        if prev.type == "attribute_item" and prev.named_child_count:
            attr = prev.named_child(0)
            if attr.named_child_count and _text(attr.named_child(0)) == "doc":
                lines.append(_text(attr.child_by_field_name("value")).strip('"'))
        elif prev.child_by_field_name("outer"):
            doc = _text(prev.child_by_field_name("doc"))
            lines.extend(reversed(re.sub(r"^[ \t]*\* ?", "", doc, flags=re.MULTILINE).splitlines()))
        else:
            break
        prev = prev.prev_named_sibling
    summary = []
    for line in reversed(lines):
        if not line.strip() and not summary:
            continue
        if not line.strip() or line.startswith(("# ", "```")):
            break
        summary.append(line.strip())
    return " ".join(summary)


def _location(node: Node, file: str) -> dict:
    return {"file_path": file, "line_start": node.start_point.row + 1,
            "line_end": node.end_point.row + 1}


def _record(node: Node, file: str, module: str, owner: str = "") -> dict:
    name = _text(node.child_by_field_name("name"))
    is_type = not owner and node.type in _TYPES
    kind = "type" if is_type else "method" if node.type in _METHODS else "field"
    last = node
    if node.type in ("const_item", "static_item"):
        last = node.child_by_field_name("type") or node
    elif node.type != "enum_variant" and (body := node.child_by_field_name("body")):
        last = body.prev_named_sibling or node
    signature = node.text[:last.end_byte - node.start_byte].decode("utf-8", "replace")
    if params := node.child_by_field_name("parameters"):
        raw = _text(params)
        compact = raw[1:-1].strip().removesuffix(",").rstrip()
        signature = signature.replace(raw, f"({compact})", 1)
    signature = " ".join(signature.rstrip(";,").split())
    location = _location(node, file)
    location["line_end"] = last.end_point.row + 1
    return {
        "namespace": module, "class_name": name if is_type else owner,
        "member_name": "" if is_type else name, "member_type": kind,
        "fqn": "::".join(part for part in (module, owner, name) if part),
        "signature": signature, "summary": _summary(node), **location,
    }


def _members(body: Node, file: str, module: str, owner: str, *, implicit=False):
    if body.type == "ordered_field_declaration_list":
        for i, ty in enumerate(body.children_by_field_name("type")):
            vis = ty.prev_named_sibling
            if vis and vis.type == "visibility_modifier" and vis.text == b"pub":
                yield {
                    "namespace": module, "class_name": owner, "member_name": str(i),
                    "member_type": "field", "fqn": f"{module}::{owner}::{i}",
                    "signature": f"pub {i}: {_text(ty)}", "summary": _summary(vis),
                    **_location(ty, file),
                }
        return
    for member in body.named_children:
        if member.type not in _FIELDS | _METHODS | {"type_item"}:
            continue
        if implicit or _public(member):
            yield _record(member, file, module, owner)


def _path(node: Node | None) -> str:
    """Strip type arguments and references from an impl target."""
    while node and node.named_child_count and node.type in ("generic_type", "reference_type", "bounded_type"):
        node = node.child_by_field_name("type") or node.named_child(0)
    return "".join(_text(node).split())


def _absolute(module: str, root: str, path: str) -> str:
    parts = path.split("::")
    if parts[0] == "crate":
        module = root
        parts.pop(0)
    while parts and parts[0] in ("self", "super"):
        if parts.pop(0) == "super":
            module = module.rpartition("::")[0]
    return "::".join([module, *parts])


def _uses(node: Node, prefix: str = ""):
    """Expand nested use lists into individual paths and aliases."""
    if node.type == "scoped_use_list":
        prefix += _path(node.child_by_field_name("path")) + "::"
        node = node.child_by_field_name("list")
    if node.type == "use_list":
        for child in node.named_children:
            if child.type not in ("line_comment", "block_comment"):
                yield from _uses(child, prefix)
        return
    alias = _text(node.child_by_field_name("alias"))
    path = _path(node.child_by_field_name("path") if node.type == "use_as_clause" else node)
    full = (prefix + path).removesuffix("::self")
    if alias != "_" and full and not full.startswith("::"):
        yield full, alias or full.split("::")[-1]


@dataclass(kw_only=True)
class _Module(Module):
    file: str
    root: str
    children: set[str] = field(default_factory=set)
    private: set[str] = field(default_factory=set)
    imports: dict[str, str] = field(default_factory=dict)
    impls: list[tuple[str, str, list[dict]]] = field(default_factory=list)

    def imported_path(self, namespace: str, target: str) -> str:
        parent, _, name = target.rpartition("::")
        return self.imports.get(name, target) if parent == namespace else target


def _scan(body: Node, file: str, namespace: str, root: str, modules: dict[str, _Module]):
    module = modules[namespace] = _Module(file=file, root=root)
    for node in body.named_children:
        public = _public(node)
        name = _text(node.child_by_field_name("name"))
        content = node.child_by_field_name("body")
        if node.type == "impl_item" and content:
            target = _path(node.child_by_field_name("type"))
            trait = _text(node.child_by_field_name("trait"))
            owner = target.split("::")[-1]
            members = list(_members(content, file, namespace, owner, implicit=bool(trait)))
            module.impls.append((_absolute(namespace, root, target), trait, members))
        elif node.type == "use_declaration":
            argument = node.child_by_field_name("argument")
            if argument:
                for path, alias in _uses(argument):
                    source = _absolute(namespace, root, path)
                    if alias != "*":
                        module.imports[alias] = source
                    if public:
                        parent, _, item = source.rpartition("::")
                        module.references.append(ReExport(
                            parent, item, alias, node.start_point.row + 1, node.end_point.row + 1
                        ))
        elif name and node.type in _TYPES | _METHODS | _FIELDS:
            if node.type == "mod_item":
                if content:
                    _scan(content, file, f"{namespace}::{name}", root, modules)
                else:
                    module.children.add(f"{namespace}::{name}")
            if not public:
                module.private.add(name)
                continue
            records = [_record(node, file, namespace)]
            if content and node.type in ("struct_item", "union_item", "enum_item", "trait_item"):
                implicit = node.type in ("trait_item", "enum_item")
                records.extend(_members(content, file, namespace, name, implicit=implicit))
            module.exports[name] = records


def _module_path(file: str, available: set[str]) -> tuple[str, str]:
    """Map src/lib.rs, src/main.rs, foo.rs, and foo/mod.rs to Rust paths."""
    parts = file[:-3].split("/")
    root = "crate"
    if "src" in parts[:-1]:
        index = parts.index("src")
        root = "::".join(parts[:index]) or root
        parts = parts[index + 1:]
    if parts[-1] in ("lib", "mod") or (
        parts[-1] == "main" and file[:-7] + "lib.rs" not in available
    ):
        parts.pop()
    return root, "::".join([root, *parts])


def _candidates(file: str, root: str, namespace: str):
    prefix, sep, _ = file.partition("src/")
    base = prefix + sep if sep else ""
    if namespace == root:
        yield base + "lib.rs"
        yield base + "main.rs"
        yield base + "mod.rs"
    elif namespace.startswith(root + "::"):
        path = base + namespace.removeprefix(root + "::").replace("::", "/")
        yield path + ".rs"
        yield path + "/mod.rs"


def _visible(namespace: str, modules: dict[str, _Module]) -> bool:
    while "::" in namespace:
        parent, _, name = namespace.rpartition("::")
        if parent in modules and name in modules[parent].private:
            return False
        namespace = parent
    return True


def _link_impls(modules: dict[str, _Module], names: dict):
    for namespace, module in modules.items():
        for target, trait, members in module.impls:
            target = module.imported_path(namespace, target)
            parent, _, owner = target.rpartition("::")
            group, _ = names.get(parent, {}).get(owner, (None, None))
            if not group or group[0]["member_type"] != "type":
                continue
            if trait:
                path = _absolute(namespace, module.root, trait.split("<", 1)[0])
                source, _, name = module.imported_path(namespace, path).rpartition("::")
                if source in modules and name in modules[source].private:
                    continue
            target = group[0]["fqn"]
            parent, _, owner = target.rpartition("::")
            for member in members:
                member["namespace"] = parent
                member["class_name"] = owner
                prefix = f"<{target} as {trait}>" if trait else target
                member["fqn"] = f"{prefix}::{member['member_name']}"
                group.append(member)


def _project(group: list[dict], namespace: str, name: str, location: dict):
    original = group[0]["fqn"]
    old_name = original.split("::")[-1]
    target = f"{namespace}::{name}"
    for record in group:
        item = dict(record, **location, namespace=namespace,
                    fqn=record["fqn"].replace(original, target, 1))
        if item["class_name"]:
            item["class_name"] = name
        if record is group[0]:
            if not item["class_name"]:
                item["member_name"] = name
            item["signature"] = re.sub(
                rf"(?<!\w){re.escape(old_name)}(?!\w)", name, item["signature"], count=1
            )
        yield item


def _resolve(modules: dict[str, _Module], requested: set[str]):
    # Rust allows imports from an enum as well as a module.
    scopes = dict(modules)
    for module in modules.values():
        for group in module.exports.values():
            if group[0]["signature"].startswith("pub enum "):
                scopes[group[0]["fqn"]] = Module(exports={
                    r["member_name"]: [dict(r, class_name="")] for r in group[1:]
                })
    names = resolve_bindings(scopes)
    _link_impls(modules, names)
    records = {}

    def emit(source, ns, active, via=None):
        for name, (group, ref) in names[source].items():
            if not group:
                continue
            location = via
            if ref and not location:
                location = {"file_path": modules[source].file, "line_start": ref.start, "line_end": ref.end}
            if location:
                child = group[0]["fqn"]
                if child in modules and child not in active:
                    emit(child, f"{ns}::{name}", active | {child}, location)
                group = _project(group, ns, name, location)
            for record in group:
                if record["file_path"] in requested:
                    records.setdefault(record["fqn"], record)

    for ns in modules:
        if _visible(ns, modules):
            emit(ns, ns, {ns})
    return list(records.values())


class RustParser(BaseParser):
    @property
    def file_extensions(self) -> list[str]:
        return [".rs"]

    def parse_file(self, path: Path, base_dir: Path) -> list[dict]:
        available = {
            Path(p).relative_to(base_dir).as_posix()
            for p in self._walk_files(base_dir, PathFilter(base_dir))
        }
        return self.parse_files(base_dir, [path], available=available)

    def parse_files(
        self, directory: Path, paths: Iterable[Path], *,
        available: set[str] | None = None,
        on_progress: Callable[[Path], None] | None = None,
    ) -> list[dict]:
        files = [p.relative_to(directory).as_posix() for p in paths]
        available = set(files) if available is None else available
        layout = {f: _module_path(f, available) for f in available if f.endswith(".rs")}
        sources = {ns: path for path, (_, ns) in layout.items()}
        parser = Parser(_RUST)
        pending = deque(files)
        modules = {}
        self.dependencies.clear()
        while pending:
            file = pending.popleft()
            if file in self.dependencies:
                continue
            path = directory / file
            root, ns = layout.get(file) or _module_path(file, available)
            dependencies = self.dependencies[file] = set()
            try:
                parsed = {}
                _scan(parser.parse(path.read_bytes()).root_node, file, ns, root, parsed)
            except (OSError, ValueError, RecursionError) as exc:
                print(f"codesurface: failed to parse {path}: {exc}", file=sys.stderr)
                continue
            finally:
                if on_progress:
                    on_progress(path)
            modules.update(parsed)
            # Parents determine visibility. Imports and impls can refer to other files.
            required = {ns.rpartition("::")[0]}
            has_exports = any(module.references for module in parsed.values())
            for namespace, module in parsed.items():
                for ref in module.references:
                    required.add(ref.source)
                    # Named exports can point to a module in a separate file.
                    child = f"{ref.source}::{ref.name}"
                    if child in sources:
                        required.add(child)
                if has_exports:
                    # Even a private child module can add impls to a re-exported type.
                    required.update(module.children)
                for target, trait, _ in module.impls:
                    required.add(module.imported_path(namespace, target).rpartition("::")[0])
                    if trait:
                        trait_path = _absolute(namespace, root, trait.split("<", 1)[0])
                        required.add(module.imported_path(namespace, trait_path).rpartition("::")[0])
            for source in required:
                while source and source not in parsed:
                    # Track both Rust file layouts before a module exists.
                    dependencies.update(_candidates(file, root, source))
                    dep = sources.get(source)
                    if dep:
                        dependencies.add(dep)
                        pending.append(dep)
                        break
                    source = source.rpartition("::")[0]
            dependencies.discard(file)
        return _resolve(modules, set(files))
