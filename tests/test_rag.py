import json
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desk import rag, rag_eval


def row(key, text, kind="policy", family="returns", effective="2026-07-01"):
    return {"id": key, "text": text, "metadata": {"source": key.split("#")[0], "kind": kind,
            "family": family, "effective_date": effective}}


def test_recall_and_mrr_are_different_metrics():
    result = rag_eval.metrics([{"relevant": ["a", "b"], "retrieved": ["a", "c"]},
                               {"relevant": ["x"], "retrieved": ["z", "x"]}])
    assert result == {"recall_at5": 0.75, "mrr": 0.75}
    assert rag_eval.metrics([{"relevant": ["x"], "retrieved": []}]) == {"recall_at5": 0, "mrr": 0}
    assert rag_eval.metrics([{"relevant": ["x"], "retrieved": ["a", "b", "c", "d", "e", "x"]}])["recall_at5"] == 0


def test_structure_preserves_large_table_and_sections(tmp_path):
    folder = tmp_path / "policies"
    folder.mkdir()
    table = "| Quantity | Discount |\n| --- | --- |\n" + "\n".join(f"| {i} | 12% |" for i in range(300))
    (folder / "01_test.md").write_text("# Main title\n\n**Effective date:** 2026-01-01\n\n## Pricing\n\n" + table)
    chunks = rag.build_chunks(tmp_path, "structure")
    match = next(item for item in chunks if "| Quantity |" in item["text"])
    assert table in match["text"]
    assert match["metadata"]["section"] == "Main title / Pricing"
    assert "Document: Main title" in match["text"]
    assert "Effective date: 2026-01-01" in match["text"]


def test_latest_filter_preserves_history_and_comparison():
    old = row("old#1", "30 days", effective="2025-01-01")
    new = row("new#1", "14 days")
    email = row("mail#1", "customer says 30 days", kind="email", effective="")
    assert rag.current_documents([old, new, email], "current return window") == [new, email]
    assert rag.current_documents([old, new], "return window for 2025 orders") == [old]
    assert rag.current_documents([old, new], "order placed August 1, 2026") == [new]
    assert rag.current_documents([old, new], "Compare both return policies") == [old, new]


def test_bm25_matches_exact_identifier_and_unicode_hyphen():
    rows = [row("a#1", "SKU MS-VAL-0200 Brass valve", kind="catalog"),
            row("b#1", "SKU MS-VAL-0201 Brass valve", kind="catalog")]
    assert rag.bm25(rows, "MS\u2011VAL\u20110200")[0]["id"] == "a#1"


def test_reciprocal_rank_fusion_rewards_agreement():
    a, b, c = row("a#1", "a"), row("b#1", "b"), row("c#1", "c")
    assert rag.fuse([a, b], [c, b])[0]["id"] == "b#1"
    assert len(rag.fuse([a, b], [c, b])) == 3


def test_rewrite_uses_history_and_rejects_lost_ids():
    with patch.object(rag, "model_text", return_value="wrong query"):
        with pytest.raises(ValueError, match="lost an exact identifier"):
            rag.retrieve("What about MS-10422?", features=["rewrite"], history=[{"role": "user", "content": "Order status"}], model="model")


def test_rerank_rejects_unknown_chunk_ids():
    rows = [row(f"p{i}#1", f"Document {i}") for i in range(20)]
    collection = MagicMock()
    collection.query.return_value = {"ids": [[r["id"] for r in rows]], "documents": [[r["text"] for r in rows]],
                                     "metadatas": [[r["metadata"] for r in rows]], "distances": [[0.1] * 20]}
    with patch.object(rag, "corpus", return_value=rows), patch.object(rag, "_collection", return_value=collection), patch.object(rag, "model_text", return_value='{"ids":["invented#1"]}'):
        with pytest.raises(ValueError, match="five unique candidate IDs"):
            rag.retrieve("question", features=["rerank"], model="model")


def test_advanced_rerank_uses_twenty_candidates_and_keeps_five():
    rows = [row(f"p{i}#1", f"Document {i}") for i in range(20)]
    collection = MagicMock()
    collection.query.return_value = {"ids": [[r["id"] for r in rows]], "documents": [[r["text"] for r in rows]],
                                     "metadatas": [[r["metadata"] for r in rows]], "distances": [[0.1] * 20]}
    with patch.object(rag, "corpus", return_value=rows), patch.object(rag, "_collection", return_value=collection), patch.object(rag, "model_text", return_value=json.dumps({"ids": [r["id"] for r in rows[-5:]]})) as rank:
        result = rag.retrieve("question", features=["rerank"], model="model")
    assert len(json.loads(rank.call_args.args[1])["candidates"]) == 20
    assert len(result["chunks"]) == 5
    assert result["chunks"][0]["id"] == "p15#1"


def test_ablation_rejects_steps_that_do_not_improve(tmp_path):
    golden = [{"id": str(i), "question": "question", "relevant": ["p#1"]} for i in range(40)]
    path = tmp_path / "golden.json"
    path.write_text(json.dumps(golden))
    with patch.object(rag, "corpus", return_value=[row("p#1", "evidence")]), patch.object(rag, "retrieve", return_value={"query": "question", "chunks": [row("p#1", "evidence")]}):
        rag_eval.evaluate("model", path, tmp_path)
    report = json.loads((tmp_path / "ablation.json").read_text())
    assert report["selected_features"] == []
    assert all(not item["kept"] for item in report["steps"][1:])


def test_golden_set_has_forty_unique_questions_and_real_chunk_ids():
    golden = json.loads(rag_eval.GOLDEN.read_text())
    assert len(golden) == len({row["id"] for row in golden}) == 40
    if not rag.DATA.exists():
        pytest.skip("Seed folder is required for source-label verification")
    for layout in ("fixed", "structure"):
        ids = {row["id"] for row in rag.build_chunks(rag.DATA, layout)}
        assert all(set(item["relevant"]) <= ids for item in golden)


def test_cancellation_response_is_a_capability_statement_not_an_action():
    safe = "I cannot cancel orders. Please provide the order ID and contact Customer Operations."
    assert rag.cited_answer(safe, set()) == safe
    assert rag.cited_answer("Your order has been cancelled.", set()) == "not in the documents"
