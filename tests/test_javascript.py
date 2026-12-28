import os
from textwrap import dedent

import pytest

from codesurface import db, server
from codesurface.filters import PathFilter
from codesurface.parsers import detect_languages
from codesurface.parsers.typescript import TypeScriptParser


def parse(tmp_path, source, name="api.js"):
    path = tmp_path / name
    path.write_text(dedent(source).strip())
    return TypeScriptParser().parse_file(path, tmp_path)


def signatures(records):
    return {r["signature"] for r in records}


@pytest.mark.parametrize("extension", [".js", ".jsx", ".cjs", ".mjs"])
def test_auto_detection(tmp_path, extension):
    (tmp_path / ("index" + extension)).write_text("export const double = x => x * 2;")
    assert detect_languages(tmp_path) == ["typescript"]
    records = TypeScriptParser().parse_directory(tmp_path)
    assert [(r["member_type"], r["signature"]) for r in records] == [("method", "const double(x)")]


def test_indirect_exports_and_private_bindings(tmp_path):
    records = parse(tmp_path, """
        export {
            compute as double,
            compute as twice,
            count,
        };
        function compute(value) { return value * 2; }
        const count = 4, hidden = 7;
        const Button = ({title}) => <button>{title}</button>;
        export default Button;
        function internal() {}
    """, "view.jsx")
    assert signatures(records) == {
        "function double(value)", "function twice(value)", "const count", "const Button({title})",
    }
    assert records[0]["line_start"] == 6
    assert records[0]["fqn"] == "view.jsx.double(value)"


def test_local_class_alias_and_default(tmp_path):
    records = parse(tmp_path, """
        class Internal {
            #secret() {}
            read(id) {}
        }
        export { Internal as Store };
        export default Internal;
    """)
    assert {r["fqn"] for r in records} == {
        "api.js.Store", "api.js.Store.read(id)", "api.js.Internal", "api.js.Internal.read(id)",
    }


def test_static_commonjs_properties(tmp_path):
    records = parse(tmp_path, """
        function local(a, b) { return a + b; }
        exports.sum = local;
        module.exports.fetch = async id => get(id);
        exports['print'] = function log(message) {};
        module.exports.version = 1;
        exports[name] = hidden;
        function nested() { exports.private = 42; }
        // exports.comment = 1;
        const text = "module.exports.nope = 1;";
    """, "api.cjs")
    assert signatures(records) == {
        "function sum(a, b)", "const async fetch(id)", "function print(message)", "const version",
    }


def test_commonjs_object_exports(tmp_path):
    records = parse(tmp_path, """
        const square = x => x * x;
        class Local { run() {} }
        const hidden = 1;
        module.exports = {
            square, Worker: Local,
            /** Read a user. @param {string} id @returns {User} */
            read(id) { return users[id]; },
            double: x => x * 2,
            value: 4,
        };
    """, "math.cjs")
    assert signatures(records) == {
        "const square(x)", "class Worker", "run()", "function read(id: string): User",
        "const double(x)", "const value",
    }
    read = next(r for r in records if r["member_name"] == "read")
    assert read["summary"] == "Read a user."
    assert read["line_start"] == 7


@pytest.mark.parametrize(("source", "expected"), [
    ("const plus = x => x + 1; module.exports = plus;", "const plus(x)"),
    ("module.exports = function add(a, b) {};", "function add(a, b)"),
    ("module.exports = function (x) {};", "function default(x)"),
    ("module.exports = class Client {};", "class Client"),
    ("export default x => x + 1;", "const default(x)"),
])
def test_default_export(tmp_path, source, expected):
    assert signatures(parse(tmp_path, source)) == {expected}


def test_jsdoc_types_and_arrow_parameters(tmp_path):
    records = parse(tmp_path, """
        /**
         * Load a user.
         * @param {string} id - The user ID.
         * @returns {Promise<User>}
         */
        export const load = async id => fetch(id);
        /** @param {number} x @param {number} [n=2] @return {number} */
        export function scale(
            x,
            n = 2
        ) { return x * n; }
        export const value = (1 + 2);
        export const filtered = items.filter(x => x);
        export class Store {
            /** @param {{id: number}} user @returns {boolean} */
            save(user) { return true; }
        }
    """)
    assert signatures(records) == {
        "const async load(id: string): Promise<User>", "function scale(x: number, n: number = 2): number",
        "const value", "const filtered", "class Store", "save(user: {id: number}): boolean",
    }
    assert records[0]["summary"] == "Load a user."
    assert records[0]["fqn"] == "api.js.load(string)"
    assert (records[1]["line_start"], records[1]["line_end"]) == (8, 11)


def test_typescript_declarations_and_explicit_annotations(tmp_path):
    records = parse(tmp_path, """
        /** @param {string} id @returns {boolean} */
        export const load = (id: number): User => users[id];
        export interface Storage { size: number; get(key: string): string; }
        export abstract class Client extends Base implements Storage {
            protected hidden() {}
            private token: string;
            static readonly size: number;
            get name(): string { return ""; }
            set name(value: string) {}
            async get(key: string): Promise<string> { return ""; }
        }
        export type ID = string | number;
        export const enum Mode { A, B = 'b' }
        export namespace Cache {
            export function clear() {}
        }
    """, "lib.ts")
    assert signatures(records) == {
        "const load(id: number): User", "interface Storage", "size: number", "get(key: string): string",
        "abstract class Client extends Base implements Storage", "static readonly size: number",
        "name: string", "async get(key: string): Promise<string>", "type ID = string | number",
        "const enum Mode", "Mode.A", "Mode.B", "namespace Cache", "function clear()",
    }
    assert len(records) == len(signatures(records))
    assert any(r["fqn"] == "lib.Cache.clear" for r in records)


def test_barrel_chain_and_scoped_lookup(tmp_path):
    sub = tmp_path / "lib"
    sub.mkdir()
    (sub / "source.mjs").write_text(dedent("""\
        /** Scale a value. @param {number} x @returns {number} */
        export function double(x) { return x * 2; }
        export default class Internal { read(id) {} }
        function hidden() {}
    """))
    (sub / "index.js").write_text("""
        export * from './source.mjs';
        export { default as Store } from './source.mjs';
    """)
    barrel = tmp_path / "api.js"
    barrel.write_text("export {\n  double as twice, Store as Client\n} from './lib';\n")
    parser = TypeScriptParser()
    visited = []
    records = parser.parse_directory(tmp_path, on_progress=visited.append)
    assert len(visited) == 3
    assert len(set(visited)) == 3
    assert signatures(r for r in records if r["file_path"] == "lib/index.js") == {
        "function double(x: number): number", "class Store", "read(id)",
    }
    assert parser.parse_file(barrel, tmp_path) == [r for r in records if r["file_path"] == "api.js"]
    conn = db.create_memory_db(records)
    results = db.search(conn, "twice", file_path="api.js", member_type="method")
    assert len(results) == 1
    assert results[0]["signature"] == "function twice(x: number): number"
    assert results[0]["summary"] == "Scale a value."
    assert (results[0]["line_start"], results[0]["line_end"]) == (1, 3)
    members = db.get_class_members(conn, "Client", file_path="api.js")
    assert {m["fqn"] for m in members} == {"api.js.Client", "api.js.Client.read(id)"}


def test_star_cycles_conflicts_and_explicit_precedence(tmp_path):
    (tmp_path / "a.js").write_text("export * from './b'; export const a = 1;")
    (tmp_path / "b.js").write_text("export * from './a'; export const b = 1;")
    (tmp_path / "c.js").write_text("export const b = 2; export default function hidden() {}")
    (tmp_path / "index.js").write_text("export * from './a'; export * from './c';")
    (tmp_path / "named.js").write_text("export { b } from './c'; export * from './a';")
    records = TypeScriptParser().parse_directory(tmp_path)
    for path in ("a.js", "b.js", "named.js"):
        assert signatures(r for r in records if r["file_path"] == path) == {"const a", "const b"}
    assert signatures(r for r in records if r["file_path"] == "index.js") == {"const a"}


def test_reexports_respect_filters_and_resolve_imports(tmp_path):
    (tmp_path / "hidden.js").write_text("export const hidden = 1;")
    (tmp_path / "dep.ts").write_text("export default function example(id: string) {}")
    (tmp_path / "barrel.js").write_text("""
        export * from './hidden';
        export * from 'dep';
        export * from '../outside';
        export * from './missing';
        import fn from './dep.js';
        export { fn as visible };
    """)
    records = TypeScriptParser().parse_directory(tmp_path, PathFilter(tmp_path, exclude_globs=["hidden.js"]))
    assert signatures(r for r in records if r["file_path"] == "barrel.js") == {"function visible(id: string)"}


def test_incremental_reexports(tmp_path, monkeypatch):
    for name, value in {
        "_conn": None, "_project_path": tmp_path, "_file_mtimes": {}, "_dependencies": {},
        "_path_filter": PathFilter(tmp_path), "_language": None, "_index_fresh": True,
    }.items():
        monkeypatch.setattr(server, name, value)
    (tmp_path / "api.js").write_text("export { twice as scale } from './middle';")
    (tmp_path / "middle.js").write_text("export * from './math';")
    (tmp_path / "unrelated.js").write_text("export const unrelated = 1;")
    server._index_full(tmp_path)
    source = tmp_path / "math.mjs"
    source.write_text("export const twice = x => x * 2;")
    assert "from 3 file(s)" in server.reindex()
    assert "const scale(x)" in server.get_signature("scale", file_path="api.js")
    source.write_text("export function twice(value) { return value * 2; }")
    new_time = source.stat().st_mtime + 5
    os.utime(source, (new_time, new_time))
    server.reindex()
    assert "function scale(value)" in server.search("scale", file_path="api.js")
    assert db.get_by_fqn(server._conn, "api.js.scale(x)") is None
    source.unlink()
    server.reindex()
    assert not db.search(server._conn, "scale")
    assert not db.search(server._conn, "twice")
    assert "No changes" in server.reindex()


def test_commonjs_replacement_and_writes_to_detached_exports(tmp_path):
    records = parse(tmp_path, """
        exports.old = 1;
        const methods = { read: id => users[id] };
        module.exports = methods;
        exports.detached = 2;
        module.exports.version = 3;
    """)
    assert signatures(records) == {"const read(id)", "const version"}
    records = parse(tmp_path, """
        exports = module.exports = function Client() {};
        exports.start = () => {};
    """)
    assert signatures(records) == {"function Client()", "const start()"}


def test_typescript_merged_interface_and_overloads(tmp_path):
    records = parse(tmp_path, """
        export interface Api { get(): string; }
        export interface Api { set(x: number): void; }
        export function read(x: number): number;
        export function read(x: string): string;
        export function read(x: unknown) { return x; }
    """, "lib.ts")
    assert signatures(records) == {
        "interface Api", "get(): string", "set(x: number): void", "function read(x: unknown)",
    }


def test_commonjs_require_reexports(tmp_path):
    (tmp_path / "math.cjs").write_text("""
        module.exports = function add(x, y) { return x + y; }
        module.exports.double = value => value * 2;
    """)
    records = parse(tmp_path, """
        module.exports = require('./math.cjs');
        module.exports.twice = require('./math.cjs').double;
    """, "index.cjs")
    assert signatures(records) == {"function add(x, y)", "const double(value)", "const twice(value)"}
