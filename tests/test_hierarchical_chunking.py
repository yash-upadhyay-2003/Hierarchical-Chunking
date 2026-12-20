import re

from hierarchical_chunking import (
    HierarchicalNodeParser,
    chunk_text,
    get_child_nodes,
    get_deeper_nodes,
    get_leaf_nodes,
    get_root_nodes,
)
from hierarchical_chunking._vendor.sentence import SentenceSplitter
from hierarchical_chunking._vendor.schema import Document, NodeRelationship


def token_counter(text):
    return text.split()


def boundary_fn(text):
    # Deterministic function injected through SentenceSplitter's public seam.
    return re.findall(r"\S+\s*", text)


def make_parser(sizes, overlap=0):
    ids = [f"test_{size}" for size in sizes]
    splitters = {
        parser_id: SentenceSplitter(
            chunk_size=size,
            chunk_overlap=overlap,
            tokenizer=token_counter,
            chunking_tokenizer_fn=boundary_fn,
        )
        for parser_id, size in zip(ids, sizes)
    }
    return HierarchicalNodeParser.from_defaults(
        node_parser_ids=ids,
        node_parser_map=splitters,
        chunk_overlap=overlap,
    )


def test_multiple_levels_and_parent_child_relationships():
    parser = make_parser([10, 4])
    nodes = parser.get_nodes_from_documents(
        [Document(id_="input", text="one two three four five six seven eight nine ten eleven twelve")]
    )
    roots = get_root_nodes(nodes)
    leaves = get_leaf_nodes(nodes)
    assert len(roots) == 2
    assert len(leaves) == 4
    assert len(get_deeper_nodes(nodes, depth=1)) == 4
    by_id = {node.node_id: node for node in nodes}
    for node in nodes:
        if node.parent_node:
            assert node.node_id in {c.node_id for c in by_id[node.parent_node.node_id].child_nodes}
        for child in node.child_nodes or []:
            assert by_id[child.node_id].parent_node.node_id == node.node_id


def test_child_lookup_and_reading_order():
    nodes = make_parser([3, 2]).get_nodes_from_documents(
        [Document(id_="doc", text="a b c d e f")]
    )
    roots = get_root_nodes(nodes)
    assert [node.text for node in roots] == ["a b c", "d e f"]
    assert get_child_nodes(roots, nodes) == get_deeper_nodes(nodes, depth=1)


def test_recursive_split_and_chunk_size_with_overlap():
    splitter = SentenceSplitter(
        chunk_size=4,
        chunk_overlap=1,
        tokenizer=token_counter,
        chunking_tokenizer_fn=boundary_fn,
    )
    chunks = splitter.split_text("a b c d e f g h")
    assert [len(token_counter(chunk)) for chunk in chunks] == [4, 4, 2]
    assert chunks[0].split()[-1] == chunks[1].split()[0]


def test_zero_overlap():
    splitter = SentenceSplitter(
        chunk_size=2,
        chunk_overlap=0,
        tokenizer=token_counter,
        chunking_tokenizer_fn=boundary_fn,
    )
    assert splitter.split_text("a b c d") == ["a b", "c d"]


def test_empty_short_and_single_token_inputs():
    parser = make_parser([10, 4])
    empty = parser.get_nodes_from_documents([Document(id_="empty", text="")])
    short = parser.get_nodes_from_documents([Document(id_="short", text="tiny text")])
    assert empty[0].text == ""
    assert short[0].text == "tiny text"

    splitter = SentenceSplitter(
        chunk_size=1,
        chunk_overlap=0,
        tokenizer=lambda text: list(text),
        chunking_tokenizer_fn=boundary_fn,
    )
    assert splitter.split_text("x") == ["x"]


def test_upstream_root_leaf_empty_and_negative_depth_behavior():
    assert get_root_nodes([]) == []
    assert get_leaf_nodes([]) == []
    try:
        get_deeper_nodes([], depth=-1)
    except ValueError as exc:
        assert "negative" in str(exc).lower()
    else:
        raise AssertionError("negative depth should raise")


def test_generated_child_relationships_use_upstream_relation_keys():
    nodes = make_parser([2, 1]).get_nodes_from_documents(
        [Document(id_="source", text="a b")]
    )
    assert any(NodeRelationship.CHILD in node.relationships for node in nodes)
    assert any(NodeRelationship.PARENT in node.relationships for node in nodes)


def test_public_text_function_uses_configured_actual_splitter():
    nodes = chunk_text(
        "a b c d",
        chunk_sizes=[2],
        chunk_overlap=0,
        tokenizer=token_counter,
        chunking_tokenizer_fn=boundary_fn,
    )
    assert [node.text for node in nodes] == ["a b", "c d"]
