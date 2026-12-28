"""Index public declarations in JavaScript and TypeScript modules."""

import re
import sys
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from ..filters import PathFilter
from .base import BaseParser
from .js_exports import (
    EXTENSIONS,
    Module,
    ReExport,
    candidates,
    module_name,
    resolve_exports,
)

_SKIP_SUFFIXES = (
    ".d.ts",
    ".test.ts", ".test.tsx",
    ".spec.ts", ".spec.tsx",
    ".stories.ts", ".stories.tsx",
)

_TS = Language(tree_sitter_typescript.language_typescript())
_TSX = Language(tree_sitter_typescript.language_tsx())


class TypeScriptParser(BaseParser):
    @property
    def file_extensions(self) -> list[str]:
        return list(EXTENSIONS)

    @property
    def skip_suffixes(self) -> tuple[str, ...]:
        return _SKIP_SUFFIXES

    def parse_file(self, path: Path, base_dir: Path) -> list[dict]:
        return self._parse(base_dir, [path.relative_to(base_dir).as_posix()], None, None)

    def parse_files(
        self, directory: Path, paths: Iterable[Path], *,
        available: set[str] | None = None,
        on_progress: Callable[[Path], None] | None = None,
    ) -> list[dict]:
        files = [p.relative_to(directory).as_posix() for p in paths]
        return self._parse(directory, files, set(files) if available is None else available, on_progress)

    def _parse(self, directory, files, available, on_progress):
        self.dependencies.clear()
        modules = {}
        pending = deque(files)
        ts, tsx = Parser(_TS), Parser(_TSX)
        while pending:
            rel = pending.popleft()
            if rel in modules:
                continue
            path = directory / rel
            try:
                parser = ts if path.suffix == ".ts" else tsx
                root = parser.parse(path.read_bytes()).root_node
                module = _parse_module(root, rel, module_name(rel))
            except (OSError, ValueError, RecursionError) as exc:
                print(f"codesurface: failed to parse {path}: {exc}", file=sys.stderr)
                module = Module()
            finally:
                if on_progress:
                    on_progress(path)
            modules[rel] = module
            if not module.references:
                continue

            # Standalone parse_file calls have no project walk to supply the allowlist.
            if available is None:
                available = {
                    Path(p).relative_to(directory).as_posix()
                    for p in self._walk_files(directory, PathFilter(directory))
                }
            dependencies = self.dependencies[rel] = set()
            linked = []
            for ref in module.references:
                for candidate in candidates(rel, ref.source):
                    # Remember missing candidates too. A new file can change resolution.
                    dependencies.add(candidate)
                    if candidate in available:
                        ref.source = candidate
                        linked.append(ref)
                        if candidate not in modules:
                            pending.append(candidate)
                        break
            module.references = linked
        return resolve_exports(modules, files)


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", "replace") if node else ""


def _field(node: Node, name: str) -> str:
    return _text(node.child_by_field_name(name))


def _child(node: Node, kind: str) -> Node | None:
    return next((c for c in node.children if c.type == kind), None)


def _name(node: Node) -> str:
    return _field(node, "name").strip("'\"")


def _value(node: Node) -> Node:
    while node.type in ("parenthesized_expression", "as_expression", "satisfies_expression"):
        if not node.named_child_count:
            break
        node = node.named_child(0)
    return node


@dataclass
class _Doc:
    summary: str = ""
    params: dict[str, str] = field(default_factory=dict)
    returns: str = ""


def _jsdoc(node: Node) -> _Doc:
    comment = node.prev_named_sibling
    while comment and comment.type == "decorator":
        comment = comment.prev_named_sibling
    if not comment or comment.type != "comment" or node.start_point.row - comment.end_point.row > 2:
        return _Doc()
    raw = _text(comment)
    if not raw.startswith("/**"):
        return _Doc()

    lines = [re.sub(r"^\s*\*?\s?", "", line).strip() for line in raw[3:-2].splitlines()]
    summary, *tags = re.split(r"(?:^|\s)@(?=\w)", " ".join(lines))
    doc = _Doc(summary.strip())
    for tag in tags:
        match = re.match(r"(param|returns?)\s+\{", tag)
        if not match:
            continue
        depth = 1
        for i in range(match.end(), len(tag)):
            if tag[i] == "{":
                depth += 1
            elif tag[i] == "}":
                depth -= 1
                if depth == 0:
                    annotation = tag[match.end():i].strip()
                    if match[1] == "param":
                        param = re.match(r"\s*\[?(?:\.\.\.)?([\w$]+)(?![\w$.])", tag[i + 1:])
                        if param:
                            doc.params[param[1]] = annotation
                    else:
                        doc.returns = annotation
                    break
    return doc


def _annotation(node: Node, field: str = "type") -> str:
    return " ".join(_field(node, field).lstrip(":").split())


def _parameters(node: Node, doc: _Doc) -> tuple[str, str]:
    params = node.child_by_field_name("parameters")
    single = node.child_by_field_name("parameter")
    items = params.named_children if params else [single] if single else []
    parts = []
    types = []
    for item in items:
        if item.type == "comment":
            continue
        pattern = item.child_by_field_name("pattern") or item
        name = _text(pattern)
        text = " ".join(_text(item).split())
        annotation = _annotation(item)
        if not annotation and (hint := doc.params.get(name.lstrip("."))):
            annotation = hint
            text = text.replace(name, f"{name}: {hint}", 1)
        parts.append(text)
        types.append(annotation or name.lstrip("."))
    suffix = f"({','.join(types)})" if types else ""
    return ", ".join(parts), suffix


def _qualify(prefix: str, name: str) -> str:
    return f"{prefix}.{name}" if prefix else name


_FUNCTIONS = {
    "function_declaration", "function_expression", "generator_function_declaration",
    "generator_function", "arrow_function", "method_definition", "method_signature",
    "abstract_method_signature", "function_signature",
}
_TYPES = {
    "class_declaration": "class",
    "abstract_class_declaration": "abstract class",
    "class": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "internal_module": "namespace",
    "type_alias_declaration": "type",
}


def _records(name: str, node: Node, declaration: Node, path: str, namespace: str,
             prefix: str, owner: str = "") -> list[dict]:
    """Build the API for one public binding, with its public class members."""
    doc = _jsdoc(declaration)
    value = node
    if node.type in ("variable_declarator", "public_field_definition"):
        value = _value(node.child_by_field_name("value") or node)
    fqn = _qualify(prefix, name)
    line = declaration.start_point.row + 1
    record = {
        "fqn": fqn, "namespace": namespace, "file_path": path,
        "member_name": name, "class_name": owner, "summary": doc.summary,
        "line_start": line, "line_end": line,
    }
    if value.type in _TYPES:
        kind = _TYPES[value.type]
        if kind == "enum" and _child(value, "const"):
            kind = "const enum"
        signature = f"{kind} {name}"
        heritage = _child(value, "class_heritage") or _child(value, "extends_type_clause")
        if heritage:
            signature += " " + " ".join(_text(heritage).split())
        if kind == "type":
            signature += " = " + " ".join(_field(value, "value").split())
            if len(signature) > 120:
                signature = signature[:117] + "..."
        record.update(member_type="type", member_name="", class_name=name, signature=signature)
        body = value.child_by_field_name("body")
        records = [record]
        if not body:
            return records
        if kind == "namespace":
            nested = _parse_module(body, path, namespace, fqn)
            for group in nested.exports.values():
                records.extend(group)
            return records
        for member in body.named_children:
            if member.type == "comment":
                continue
            if kind.endswith("enum"):
                key = _name(member) or _text(member).strip("'\"")
                line = member.start_point.row + 1
                records.append(dict(record, member_type="field", member_name=key,
                                    fqn=f"{fqn}.{key}", signature=f"{name}.{key}",
                                    summary=_jsdoc(member).summary, line_start=line, line_end=line))
                continue
            key = _name(member)
            if not key or key.startswith("#"):
                continue
            if _text(_child(member, "accessibility_modifier")) in ("private", "protected"):
                continue
            if member.type == "method_signature" and kind != "interface":
                continue  # Class overloads have a separate implementation.
            records.extend(_records(key, member, member, path, namespace, fqn, name))
        return records

    modifiers = ""
    if owner:
        for modifier in ("static", "abstract", "readonly"):
            if _child(node, modifier):
                modifiers += modifier + " "
    if value.type in _FUNCTIONS:
        params, suffix = _parameters(value, doc)
        returns = _annotation(value, "return_type") or doc.returns
        last = (value.child_by_field_name("return_type") or value.child_by_field_name("parameters")
                or value.child_by_field_name("parameter"))
        if last:
            record["line_end"] = last.end_point.row + 1
        result = f": {returns}" if returns else ""
        if _child(value, "get") or _child(value, "set"):
            record.update(member_type="property", signature=f"{modifiers}{name}{result}")
        else:
            if not owner and value.type == "arrow_function":
                modifiers += "const "
            if _child(value, "async"):
                modifiers += "async "
            if not owner and value.type != "arrow_function":
                modifiers += "function "
            record.update(member_type="method", fqn=fqn + suffix,
                          signature=f"{modifiers}{name}({params}){result}")
    else:
        if not owner:
            modifiers = "const "
        annotation = _annotation(node)
        type_part = f": {annotation}" if annotation else ""
        record.update(member_type="property" if node.type == "property_signature" else "field",
                      signature=f"{modifiers}{name}{type_part}")
    return [record]


def _declarations(node: Node):
    if node.type == "ambient_declaration" and node.named_child_count:
        node = node.named_child(0)
    if node.type in ("lexical_declaration", "variable_declaration"):
        for item in node.named_children:
            name = item.child_by_field_name("name")
            if item.type == "variable_declarator" and name and name.type == "identifier":
                yield item
    elif node.type in _TYPES or node.type in _FUNCTIONS:
        yield node


def _imports(statement: Node):
    source = _field(statement, "source").strip("'\"")
    clause = _child(statement, "import_clause")
    if clause:
        for part in clause.named_children:
            if part.type == "identifier":
                yield _text(part), (source, "default")
            elif part.type == "named_imports":
                for spec in part.named_children:
                    if spec.type == "import_specifier":
                        yield _field(spec, "alias") or _name(spec), (source, _name(spec))


def _commonjs(statements, bindings):
    """Collect static assignments to the final CommonJS export object."""
    exports = {}
    attached = True
    for stmt in statements:
        if stmt.type != "expression_statement":
            continue
        value = stmt.named_child(0)
        targets = []
        while value and value.type == "assignment_expression":
            targets.append(value.child_by_field_name("left"))
            value = value.child_by_field_name("right")
        if not targets or not value:
            continue
        value = _value(value)
        for left in reversed(targets):
            target = "".join(_text(left).split())
            if target == "exports":
                attached = "".join(_text(value).split()) == "module.exports"
            elif target == "module.exports":
                if _text(value) == "exports":
                    continue
                attached = False
                exports.clear()
                obj = value
                if value.type == "identifier" and _text(value) in bindings:
                    local, _ = bindings[_text(value)][0]
                    obj = local.child_by_field_name("value") or value
                if obj.type == "object":
                    for key, item, declaration in _properties(obj):
                        exports[key] = item, declaration
                else:
                    exports["default"] = value, stmt
            elif left:
                owner = "".join(_field(left, "object").split())
                if owner == "module.exports" or (attached and owner == "exports"):
                    key = left.child_by_field_name("property") or left.child_by_field_name("index")
                    if key and key.type in ("property_identifier", "string"):
                        exports[_text(key).strip("'\"")] = value, stmt
        if len(targets) > 1 and {"exports", "module.exports"} <= {_text(t) for t in targets}:
            attached = True
    return exports


def _properties(obj: Node):
    for item in obj.named_children:
        if item.type == "shorthand_property_identifier":
            yield _text(item), item, item
        elif item.type == "method_definition" and not _child(item, "computed_property_name"):
            yield _name(item), item, item
        elif item.type == "pair":
            key = item.child_by_field_name("key")
            value = item.child_by_field_name("value")
            if key and value and key.type in ("property_identifier", "string", "number"):
                yield _text(key).strip("'\""), _value(value), item


def _require(value: Node) -> tuple[str, str] | None:
    """Read require('./path') and require('./path').name without execution."""
    call = value.child_by_field_name("object") if value.type == "member_expression" else value
    if not call or call.type != "call_expression" or _field(call, "function") != "require":
        return None
    args = call.child_by_field_name("arguments")
    if not args or args.named_child_count != 1 or args.named_child(0).type != "string":
        return None
    return _text(args.named_child(0))[1:-1], _field(value, "property")


def _parse_module(root: Node, path: str, namespace: str, prefix: str | None = None) -> Module:
    module = Module()
    bindings = defaultdict(list)
    imports = {}
    statements = root.named_children

    # An export list can appear before the declarations it names.
    for stmt in statements:
        if stmt.type == "import_statement":
            imports.update(_imports(stmt))
            continue
        decl = stmt.child_by_field_name("declaration") if stmt.type == "export_statement" else stmt
        if decl:
            for node in _declarations(decl):
                if name := _name(node):
                    bindings[name].append((node, stmt))

    def reference(source, name, alias, stmt):
        module.references.append(ReExport(source, name, alias, stmt.start_point.row + 1,
                                          stmt.end_point.row + 1))

    def expose(alias, node, stmt):
        declarations = [(node, stmt)]
        if node.type in ("identifier", "shorthand_property_identifier"):
            local = _text(node)
            if local in imports:
                source, name = imports[local]
                reference(source, name, alias, stmt)
                return
            if local in bindings:
                declarations = bindings[local]
            elif stmt.type == "export_statement":
                return
        else:
            local = _name(node)
        name = local if alias == "default" and local else alias
        for decl, statement in declarations:
            if decl.type == "function_signature" and len(bindings.get(local, ())) > 1:
                continue
            records = _records(name, decl, statement, path, namespace, prefix or namespace)
            module.exports.setdefault(alias, []).extend(records)

    for alias, (value, stmt) in _commonjs(statements, bindings).items():
        required = _require(value)
        if required:
            source, name = required
            if not name and alias == "default":
                reference(source, "*", "*", stmt)
            reference(source, name or "default", alias, stmt)
        else:
            expose(alias, value, stmt)

    for stmt in statements:
        if stmt.type != "export_statement":
            continue
        decl = stmt.child_by_field_name("declaration")
        value = stmt.child_by_field_name("value")
        if decl:
            for node in _declarations(decl):
                name = _name(node)
                if name:
                    expose("default" if _child(stmt, "default") else name, node, stmt)
        elif value:
            expose("default", _value(value), stmt)
        else:
            source = _field(stmt, "source").strip("'\"")
            clause = _child(stmt, "export_clause")
            if clause:
                for spec in clause.named_children:
                    if spec.type != "export_specifier":
                        continue
                    name = _name(spec)
                    alias = _field(spec, "alias").strip("'\"") or name
                    if source:
                        reference(source, name, alias, stmt)
                    else:
                        expose(alias, spec.child_by_field_name("name"), stmt)
            elif source and _child(stmt, "*"):
                reference(source, "*", "*", stmt)
    return module
