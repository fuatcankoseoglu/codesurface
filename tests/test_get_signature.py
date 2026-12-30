"""Tests for the match order of get_signature and the tool metadata."""

import asyncio

import pytest

from codesurface import db, server


def _record(fqn, member_type="method", file_path="src/app.ts"):
    name = fqn.split("(")[0].replace("::", ".").split(".")[-1]
    return {
        "fqn": fqn,
        "namespace": "",
        "class_name": name if member_type == "type" else "",
        "member_name": "" if member_type == "type" else name,
        "member_type": member_type,
        "file_path": file_path,
    }


@pytest.fixture
def index(monkeypatch):
    def load(*records):
        monkeypatch.setattr(server, "_conn", db.create_memory_db(list(records)))
    return load


def _labels(output):
    return [line.split("] ")[1] for line in output.splitlines() if line.startswith("[")]


def test_declaration_precedes_parameter_matches(index):
    index(
        *(_record(f"app.run{i:02}(GameState)") for i in range(12)),
        _record("sim.GameStateView", "type"),
        _record("sim.state.GameState", "type"),
    )
    output = server.get_signature("GameState")
    assert "Found 14 match(es)" in output
    assert _labels(output)[:3] == [
        "sim.state.GameState", "sim.GameStateView", "app.run00(GameState)",
    ]


def test_type_precedes_its_constructor(index):
    index(_record("a.Store.Store(int)"), _record("b.Store", "type"))
    assert _labels(server.get_signature("Store")) == ["b.Store", "a.Store.Store(int)"]


def test_partial_path_prefers_the_exact_member(index):
    index(
        _record("crate::store::Entry::read_all(u32)"),
        _record("crate::store::Entry::read(u32)"),
    )
    assert _labels(server.get_signature("Entry::read"))[0] == "crate::store::Entry::read(u32)"


def test_lookup_tools_load_upfront():
    tools = asyncio.run(server.mcp.list_tools())
    upfront = {t.name for t in tools if (t.meta or {}).get("anthropic/alwaysLoad")}
    assert upfront == {"search", "get_signature", "get_class"}
