import os
from textwrap import dedent

import pytest

from codesurface import db, server
from codesurface.filters import PathFilter
from codesurface.parsers import detect_languages, get_parser
from codesurface.parsers.rust import RustParser


def write(root, name, source):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(source).strip() + "\n")
    return path


def parse(root, source):
    path = write(root, "src/lib.rs", source)
    records = RustParser().parse_file(path, root)
    return {r["fqn"]: r for r in records}


def test_detection_filters_and_progress(tmp_path):
    write(tmp_path, "src/lib.rs", "pub fn first() {}")
    write(tmp_path, "src/ignored.rs", "pub fn ignored() {}")
    write(tmp_path, "target/debug/build/output.rs", "pub fn generated() {}")
    filters = PathFilter(tmp_path, exclude_globs=["src/ignored.rs"])
    assert detect_languages(tmp_path, filters) == ["rust"]
    visited = []
    records = get_parser("rust").parse_directory(tmp_path, filters, on_progress=visited.append)
    assert visited == [tmp_path / "src/lib.rs"]
    assert [r["fqn"] for r in records] == ["crate::first"]


def test_function_signature_and_rustdoc(tmp_path):
    records = parse(tmp_path, """
        //! Crate overview.
        /// Find the key.
        /// Return its value.
        ///
        /// # Examples
        /// A longer example.
        #[must_use]
        pub async fn find<'a, T>(
            key: &'a str,
            items: &'a [T],
        ) -> Option<&'a T>
        where T: Clone
        {
            todo!()
        }
    """)
    record = records["crate::find"]
    assert record["summary"] == "Find the key. Return its value."
    assert record["member_type"] == "method"
    assert record["signature"] == "pub async fn find<'a, T>(key: &'a str, items: &'a [T]) -> Option<&'a T> where T: Clone"
    assert (record["line_start"], record["line_end"]) == (8, 12)
    assert record["file_path"] == "src/lib.rs"


def test_public_fields_tuple_fields_and_impls(tmp_path):
    records = parse(tmp_path, """
        /** A container. */
        pub struct Boxed<T> {
            /// The value.
            pub value: T,
            pub(crate) internal: u8,
            secret: usize,
        }
        impl<T> Boxed<T> {
            pub const MAX: u8 = 50;
            /// Create a container.
            pub fn new(value: T) -> Self { todo!() }
            fn private() {}
        }
        impl<T: Clone> Boxed<T> { pub fn get(&self) -> T { todo!() } }
        pub struct Pair(pub i32, bool, pub String);
    """)
    assert set(records) == {
        "crate::Boxed", "crate::Boxed::value", "crate::Boxed::MAX", "crate::Boxed::new",
        "crate::Boxed::get", "crate::Pair", "crate::Pair::0", "crate::Pair::2",
    }
    assert records["crate::Boxed"]["signature"] == "pub struct Boxed<T>"
    assert records["crate::Boxed"]["summary"] == "A container."
    assert records["crate::Boxed::value"]["summary"] == "The value."
    assert records["crate::Boxed::new"]["summary"] == "Create a container."
    assert records["crate::Boxed::get"]["signature"] == "pub fn get(&self) -> T"


def test_traits_associated_items_and_impl_collisions(tmp_path):
    records = parse(tmp_path, """
        pub trait Load<T> {
            type Output;
            const LIMIT: u32;
            fn load(&self, key: T) -> Self::Output;
            fn reset(&self) {}
        }
        pub struct Table;
        impl Table { pub fn load(&self) {} }
        impl Load<u8> for Table {
            type Output = String;
            const LIMIT: u32 = 1;
            fn load(&self, key: u8) -> String { todo!() }
        }
        trait Hidden { fn secret(&self); }
        impl Hidden for Table { fn secret(&self) {} }
    """)
    assert records["crate::Load"]["signature"] == "pub trait Load<T>"
    assert records["crate::Load::Output"]["signature"] == "type Output"
    assert records["crate::Load::LIMIT"]["signature"] == "const LIMIT: u32"
    assert records["crate::Load::load"]["signature"] == "fn load(&self, key: T) -> Self::Output"
    assert records["crate::Load::reset"]["member_type"] == "method"
    assert records["crate::Table::load"]["signature"] == "pub fn load(&self)"
    assert records["<crate::Table as Load<u8>>::load"]["class_name"] == "Table"
    assert all("secret" not in fqn for fqn in records)


def test_enum_variants_aliases_and_values(tmp_path):
    records = parse(tmp_path, """
        pub enum ResultCode<T> {
            /// No result.
            Empty,
            Value(T),
            Error { message: String },
        }
        pub type Code = ResultCode<u8>;
        pub const LIMIT: usize = 65;
        #[doc = "Current state."]
        pub static STATE: u8 = 1;
    """)
    assert records["crate::ResultCode::Empty"]["summary"] == "No result."
    assert records["crate::ResultCode::Value"]["signature"] == "Value(T)"
    assert records["crate::ResultCode::Error"]["signature"] == "Error { message: String }"
    assert records["crate::Code"]["signature"] == "pub type Code = ResultCode<u8>"
    assert records["crate::LIMIT"]["signature"] == "pub const LIMIT: usize"
    assert records["crate::STATE"]["summary"] == "Current state."


def test_restricted_items_never_escape(tmp_path):
    records = parse(tmp_path, """
        // pub fn commented() {}
        const TEXT: &str = "pub fn fake() {}";
        pub(crate) mod restricted { pub struct Secret; }
        mod private { pub fn hidden() {} }
        pub(self) struct Local;
        impl Local { pub fn hide() {} }
        pub mod visible {
            pub(super) fn internal() {}
            pub(in crate::visible) fn other() {}
            pub fn run() { fn local() {} }
        }
        macro_rules! define { () => { pub fn generated() {} } }
        define!();
    """)
    assert set(records) == {"crate::visible", "crate::visible::run"}


def test_grouped_and_chained_reexports(tmp_path):
    records = parse(tmp_path, """
        mod inner {
            pub struct Hidden;
            impl Hidden { pub fn run(&self) {} }
            pub mod util { pub fn go() {} pub fn skip() {} }
        }
        mod facade { pub use super::inner::{Hidden as Client, util::go}; }
        pub use self::facade::*;
        pub use crate::inner::util::go as start;
        pub use external::dependency;
    """)
    assert set(records) == {"crate::Client", "crate::Client::run", "crate::go", "crate::start"}
    assert records["crate::Client"]["signature"] == "pub struct Client"
    assert records["crate::Client::run"]["class_name"] == "Client"
    assert records["crate::start"]["signature"] == "pub fn start()"


def test_modules_cross_file_impl_and_filters(tmp_path):
    lib = write(tmp_path, "src/lib.rs", """
        pub mod api;
        mod extra;
        pub use api::model::Record as Row;
    """)
    write(tmp_path, "src/api/mod.rs", "pub mod model;")
    write(tmp_path, "src/api/model.rs", "pub struct Record { pub id: usize }")
    write(tmp_path, "src/extra.rs", """
        use crate::api::model::Record as Entry;
        impl Entry { pub fn read(&self) -> usize { self.id } }
    """)
    parser = RustParser()
    records = parser.parse_directory(tmp_path)
    conn = db.create_memory_db(records)
    assert db.get_by_fqn(conn, "crate::api::model::Record::read")["file_path"] == "src/extra.rs"
    assert db.get_by_fqn(conn, "crate::Row::read")["file_path"] == "src/lib.rs"
    assert signatures(parser.parse_file(lib, tmp_path)) == signatures(
        r for r in records if r["file_path"] == "src/lib.rs"
    )
    filters = PathFilter(tmp_path, exclude_globs=["src/api/model.rs"])
    filtered = parser.parse_directory(tmp_path, filters)
    assert all(r["class_name"] not in ("Row", "Record") for r in filtered)


def signatures(records):
    return {r["signature"] for r in records}


@pytest.fixture
def rust_server(tmp_path, monkeypatch):
    for name, value in {
        "_conn": None, "_project_path": tmp_path, "_file_mtimes": {}, "_dependencies": {},
        "_path_filter": PathFilter(tmp_path), "_language": "rust", "_index_fresh": True,
    }.items():
        monkeypatch.setattr(server, name, value)
    return tmp_path


def test_server_tools_and_language_pin(rust_server):
    root = rust_server
    write(root, "src/lib.rs", """
        pub mod store {
            pub struct Entry { pub id: u32 }
            impl Entry { pub fn read(&self) -> u32 { self.id } }
            pub trait Reader { fn load(&self); }
            pub enum Status { Active, Empty }
        }
    """)
    write(root, "tests/integration.rs", "pub fn test_helper() {}")
    write(root, "example.py", "def not_rust(): pass")
    server._index_full(root, language="rust")
    assert set(server._file_mtimes) == {"src/lib.rs", "tests/integration.rs"}
    assert "pub struct Entry" in server.get_class("crate::store::Entry")
    assert "pub fn read(&self) -> u32" in server.get_signature("crate::store::Entry::read")
    assert "fn load(&self)" in server.get_class("Reader")
    assert "Active" in server.get_class("Status")
    assert "src/lib.rs:3" in server.search("read", member_type="method", file_path="src/")
    assert "test_helper" not in server.search("helper")
    assert "test_helper" in server.search("helper", include_tests=True)
    assert "crate::store" in server.get_stats()
    assert "No changes" in server.reindex()


def test_incremental_reexports_add_edit_delete(rust_server):
    root = rust_server
    write(root, "src/lib.rs", "mod model; pub use model::Item as Product;")
    server._index_full(root, language="rust")
    src = write(root, "src/model.rs", "pub struct Item; impl Item { pub fn get() {} }")
    server.reindex()
    assert "pub fn get()" in server.get_class("Product")
    assert not db.get_by_fqn(server._conn, "crate::model::Item")
    src.write_text("pub struct Item; impl Item { pub fn run() {} }")
    timestamp = src.stat().st_mtime + 5
    os.utime(src, (timestamp, timestamp))
    server.reindex()
    assert "pub fn run()" in server.get_class("Product")
    assert not db.get_by_fqn(server._conn, "crate::Product::get")
    src.unlink()
    server.reindex()
    assert not db.get_by_fqn(server._conn, "crate::Product")
    assert not db.get_by_fqn(server._conn, "crate::Product::run")


def test_module_alias_exposes_child_paths_and_avoids_cycles(tmp_path):
    records = parse(tmp_path, """
        mod details {
            pub mod nested {
                pub struct Item;
                impl Item { pub fn read(&self) {} }
                pub use crate::other::*;
            }
        }
        pub mod other { pub use crate::details::nested::*; }
        pub use details::nested as api;
    """)
    assert records["crate::api::Item"]["signature"] == "pub struct Item"
    assert records["crate::api::Item::read"]["class_name"] == "Item"
    assert "crate::other::Item::read" in records
    assert not any(k.startswith("crate::details") for k in records)


def test_distinct_crates_and_restricted_paths(tmp_path):
    for package in ("a", "b"):
        write(tmp_path, f"crates/{package}/src/lib.rs", """
            mod util;
            pub use crate::util::lookup;
        """)
        write(tmp_path, f"crates/{package}/src/util.rs", f"pub fn lookup() -> {package.upper()} {{ todo!() }}")
    records = RustParser().parse_directory(tmp_path)
    names = {r["fqn"]: r["signature"] for r in records}
    assert names == {"crates::a::lookup": "pub fn lookup() -> A", "crates::b::lookup": "pub fn lookup() -> B"}


def test_server_respects_file_path_on_exact_signature(rust_server):
    write(rust_server, "lib.rs", "pub fn check() {}")
    server._index_full(rust_server, language="rust")
    assert "No results" in server.get_signature("crate::check", file_path="missing.rs")


def test_reexport_of_enum_variants(tmp_path):
    records = parse(tmp_path, """
        pub enum Status<T> { Ready, Error(T) }
        pub use Status::{Ready, Error as Failed};
    """)
    assert records["crate::Ready"]["member_name"] == "Ready"
    assert records["crate::Failed"]["signature"] == "Failed(T)"
    assert records["crate::Status::Error"]["signature"] == "Error(T)"


def test_cross_module_traits_and_private_impl(tmp_path):
    records = parse(tmp_path, """
        pub struct Item;
        trait Private { fn hidden(&self); }
        pub trait Known { fn read(&self); }
        mod inner {
            use super::{Item, Private};
            impl Private for Item { fn hidden(&self) {} }
            impl super::Known for Item { fn read(&self) {} }
        }
    """)
    assert not any(r["member_name"] == "hidden" for r in records.values())
    assert any(r["class_name"] == "Item" and r["member_name"] == "read" for r in records.values())


def test_reexported_file_inside_inline_module(rust_server):
    root = rust_server
    lib = write(root, "src/lib.rs", """
        mod generated_api { pub mod visit; }
        pub use crate::generated_api::visit;
    """)
    source = write(root, "src/generated_api/visit.rs", "pub trait Visit { fn enter(&self); }")
    assert "fn enter(&self)" in signatures(RustParser().parse_file(lib, root))
    server._index_full(root, language="rust")
    assert "fn enter(&self)" in server.get_class("crate::visit::Visit")
    source.write_text("pub trait Visit { fn exit(&self); }")
    timestamp = source.stat().st_mtime + 5
    os.utime(source, (timestamp, timestamp))
    server.reindex()
    assert "fn exit(&self)" in server.get_class("crate::visit::Visit")
    assert "fn enter(&self)" not in server.get_class("crate::visit::Visit")


def test_private_submodule_adds_impl_to_reexport(tmp_path):
    lib = write(tmp_path, "src/lib.rs", """
        mod detail { pub struct Token; }
        mod extensions { mod display; }
        pub use detail::Token;
    """)
    write(tmp_path, "src/extensions/display.rs", """
        impl Display for crate::Token {
            fn fmt(&self) -> String { todo!() }
        }
    """)
    parser = RustParser()
    records = parser.parse_file(lib, tmp_path)
    assert "fn fmt(&self) -> String" in signatures(records)
    assert "src/extensions/display.rs" in parser.dependencies["src/lib.rs"]
