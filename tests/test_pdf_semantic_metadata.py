"""Regression checks for TOC-derived PDF semantics and element associations."""

from pathlib import Path
import re
import unittest

from hierarchical_chunking.pdf_ingestion import (
    _assign_toc_hierarchy,
    extract_pdf,
    normalize_pdf,
)
from hierarchical_chunking._vendor.hierarchical import HierarchicalNodeParser
from hierarchical_chunking._vendor.sentence import SentenceSplitter
from hierarchical_chunking._vendor.schema import Document


class SemanticTocUnitTests(unittest.TestCase):
    def test_multiple_toc_depths_and_wrapped_title_are_retained(self):
        rows = _assign_toc_hierarchy([
            {"title": "Chapter 2: Example", "printed_page": 1, "page_number": 2, "x0": 60, "bbox": [60, 1, 100, 2]},
            {"title": "2.2 Parent section", "printed_page": 2, "page_number": 2, "x0": 80, "bbox": [80, 3, 100, 4]},
            {"title": "2.2.3 Nested section with its complete wrapped title", "printed_page": 3, "page_number": 2, "x0": 100, "bbox": [100, 5, 120, 6]},
            {"title": "2.2.3.1 Deep heading", "printed_page": 4, "page_number": 2, "x0": 120, "bbox": [120, 7, 140, 8]},
        ])
        self.assertEqual([row["heading_level"] for row in rows], [1, 2, 3, 4])
        self.assertEqual(rows[2]["section_path"][-1], "2.2.3 Nested section with its complete wrapped title")
        self.assertEqual(rows[3]["section_path"], [
            "Chapter 2: Example", "2.2 Parent section",
            "2.2.3 Nested section with its complete wrapped title", "2.2.3.1 Deep heading",
        ])


class ReportPDFSemanticRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = Path(__file__).resolve().parents[1] / "Inputs" / "reporttt.pdf"
        if not cls.path.exists():
            raise unittest.SkipTest("Inputs/reporttt.pdf is not available")
        cls.extracted = extract_pdf(cls.path)

    def _heading(self, page, text):
        return next(s for s in self.extracted.text_segments
                    if s.page_number == page and s.text == text)

    def test_toc_entries_have_exact_paths_depth_and_printed_page_refs(self):
        toc = [s for s in self.extracted.text_segments if s.content_type == "toc_entry"]
        self.assertGreaterEqual(len(toc), 50)
        nested = next(s for s in toc if s.text.startswith("2.2.3.1 "))
        self.assertEqual(nested.heading_level, 4)
        self.assertEqual(nested.printed_page_number, 30)
        self.assertEqual(nested.section_path[-2:], [
            "2.2.3 Repercussions of the contemporary “polycrisis” on women",
            "2.2.3.1 The effect of international economic sanctions on women’s employment",
        ])
        wrapped = next(s for s in toc if s.text.startswith("4.4.3 "))
        self.assertIn("Opportunities and challenges", wrapped.text)

    def test_body_headings_and_references_receive_expected_semantics(self):
        self.assertEqual(self._heading(5, "X 1").section_path, ["Chapter 1: Introduction"])
        self.assertEqual(self._heading(10, "1.3.1 Universal human rights and capabilities").section_path[-1],
                         "1.3.1 Universal human rights and capabilities")
        self.assertEqual(self._heading(21, "X References").section_path,
                         ["Chapter 1: Introduction", "References"])
        self.assertEqual(self._heading(23, "X 2").section_path,
                         ["Chapter 2: Global trends, productivity and social justice"])
        self.assertEqual(self._heading(105, "5.2.1 Development of skills and human capital").heading_level, 3)
        self.assertEqual(self._heading(105, "5.2.1 Development of skills and human capital").section_path[-2:],
                         ["5.2 Avenues for future research", "5.2.1 Development of skills and human capital"])

    def test_verified_printed_page_mapping_and_table_captions(self):
        self.assertEqual(self._heading(10, "1.3.1 Universal human rights and capabilities").printed_page_number, 11)
        tables = {table.table_index: table for table in self.extracted.table_segments}
        expected = {
            0: "Table 4.1 Human resource management practices for older workers, by category",
            1: "Table 4.2 Employment in the Australian construction industry, 1995–2019",
            2: "Table 4.3 Employment in the Australian construction industry, by firm size, 2018–19",
            5: "Table 5.1 Research questions on how new technologies can bring added value to the construction industry",
        }
        for index, caption in expected.items():
            self.assertEqual(tables[index].caption, caption)
            self.assertEqual(tables[index].association_status, f"associated:{caption.split()[1]}")
            self.assertTrue(tables[index].section_path)
            self.assertIsNotNone(tables[index].caption_element_id)
        self.assertEqual(tables[0].section_path[-1],
                         "4.4.2 How human resource management practices can support older workers")
        self.assertEqual(tables[1].section_path[-1],
                         "4.4.3 Creating age-friendly workplaces through assistive technologies: Opportunities and challenges")
        self.assertEqual(tables[5].section_path[-1], "5.2.1 Development of skills and human capital")

    def test_table_5_1_fragments_are_linked_without_merging_rows(self):
        tables = {table.table_index: table for table in self.extracted.table_segments}
        for index in (6, 7, 8):
            self.assertEqual(tables[index].continuation_of_table_index, 5)
            self.assertEqual(tables[index].association_status, "continuation_of:5")
            self.assertEqual(tables[index].section_path, tables[5].section_path)
            self.assertIsNone(tables[index].caption)
        self.assertGreater(sum(len(table.rows) for table in tables.values()), 0)

    def test_normalization_preserves_semantic_and_caption_references(self):
        normalized = normalize_pdf(self.extracted)
        by_id = {doc.metadata["element_id"]: doc.metadata for doc in normalized}
        text = next(doc for doc in normalized if doc.metadata.get("page_number") == 10
                    and doc.text.startswith("1.3.1 Universal"))
        self.assertEqual(text.metadata["heading_level"], 3)
        self.assertEqual(text.metadata["printed_page_number"], 11)
        table = next(doc for doc in normalized if doc.metadata.get("element_id") == "table-0")
        self.assertEqual(table.metadata["section_path"][-1],
                         "4.4.2 How human resource management practices can support older workers")
        self.assertIn(table.metadata["caption_element_id"], by_id)
        self.assertEqual(by_id[table.metadata["caption_element_id"]]["related_element_id"], "table-0")

    def test_semantic_metadata_survives_existing_chunk_graph(self):
        source = next(doc for doc in normalize_pdf(self.extracted)
                      if doc.metadata.get("element_type") == "paragraph"
                      and doc.metadata.get("page_number") == 10
                      and doc.metadata.get("section_path", [])[-1:] == [
                          "1.3.1 Universal human rights and capabilities"])
        sizes = [2048, 512, 128]
        parser_ids = [f"semantic_test_{size}" for size in sizes]
        splitters = {
            parser_id: SentenceSplitter(
                chunk_size=size,
                chunk_overlap=20,
                tokenizer=lambda text: text.split(),
                chunking_tokenizer_fn=lambda text: re.findall(r"\S+\s*", text),
            )
            for parser_id, size in zip(parser_ids, sizes)
        }
        parser = HierarchicalNodeParser.from_defaults(
            node_parser_ids=parser_ids, node_parser_map=splitters, chunk_overlap=20,
        )
        nodes = parser.get_nodes_from_documents([Document(text=source.text, metadata=source.metadata)])
        by_id = {node.node_id: node for node in nodes}
        self.assertEqual(len(by_id), len(nodes))
        self.assertTrue(any(node.parent_node for node in nodes))
        for node in nodes:
            self.assertEqual(node.metadata["section_path"], source.metadata["section_path"])
            if node.parent_node:
                parent = by_id[node.parent_node.node_id]
                self.assertIn(node.node_id, {child.node_id for child in parent.child_nodes or []})
            for child in node.child_nodes or []:
                self.assertEqual(by_id[child.node_id].parent_node.node_id, node.node_id)


if __name__ == "__main__":
    unittest.main()
