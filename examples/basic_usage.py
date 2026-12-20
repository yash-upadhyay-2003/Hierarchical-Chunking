from hierarchical_chunking import chunk_text, get_leaf_nodes, get_root_nodes

chunks = chunk_text("Example text for hierarchical chunking.", [64, 16], chunk_overlap=0)
print("roots:", [node.text for node in get_root_nodes(chunks)])
print("leaves:", [node.text for node in get_leaf_nodes(chunks)])
