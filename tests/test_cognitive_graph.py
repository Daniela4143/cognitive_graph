import json
import os
import sys
import types
import unittest
from unittest.mock import patch

# 先建立假資料庫模組，讓匯入時使用假模組，而不是會連線 Supabase 的 database.py。
# 這個假模組的名稱也是 database，因為程式會用 `import database` 載入它。
database_stub = types.ModuleType("database")
 
# 把 extract.py 和 services.py 可能使用的資料庫函式，都加進假模組。
# 假函式接受任何參數但不做任何事，因此測試過程不會真的寫入 Supabase。
for function_name in (
    "save_entry",
    "save_node",
    "save_edge",
    "save_gap",
    "match_similar_nodes",
    "save_extraction_transaction",
    "save_semantic_edge",
):
    setattr(database_stub, function_name, lambda *args, **kwargs: None)

# 接下來暫時設定假 Gemini key，也把「database」模組指向假模組。
# 匯入 api、extract、services 時不需要 .env 或真實 Supabase；離開這個區塊後，
# patch.dict 會還原原本的環境變數與 sys.modules，不會永久污染測試環境。
with patch.dict(
    os.environ,
    {"GEMINI_API_KEY": "unit-test-key"},
), patch.dict(sys.modules, {"database": database_stub}):
    import api
    import extract
    import services

from fastapi.testclient import TestClient


class ExtractApiTests(unittest.TestCase):
    def setUp(self):
        # 每個測試開始前建立一次測試用 API 客戶端，不需要另外啟動伺服器。
        # TestClient 會把請求直接送進本地 FastAPI app，方便測試回傳狀態碼和 JSON。
        self.client = TestClient(api.app)

    def test_extract_rejects_empty_or_whitespace_text_without_processing(self):
        with patch.object(api, "extract_cognitive_graph") as extract_graph, patch.object(
            api, "process_extraction"
        ) as process:
            for text in ("", " \t\n"):
                with self.subTest(text=repr(text)):
                    response = self.client.post("/extract", json={"text": text})

                    self.assertEqual(response.status_code, 422)  # 422 表示請求資料驗證失敗。

        extract_graph.assert_not_called()
        process.assert_not_called()

    def test_extract_timeout_returns_504_without_processing(self):
        # 假裝 Gemini 萃取逾時：測試不等待真實 API，而是讓萃取函式立刻拋出逾時例外。
        # mock 是「假版本」；patch 是暫時替換函式的方法。第二個 mock 會記住後續處理是否被呼叫。
        with patch.object(
            api,
            "extract_cognitive_graph",
            side_effect=extract.GeminiExtractionTimeoutError("private timeout detail"),
        ), patch.object(api, "process_extraction") as process, self.assertLogs(
            "api", level="ERROR"
        ) as captured_logs:
            response = self.client.post("/extract", json={"text": "test"})

        # assert 是「如果實際結果不是我期望的，就讓測試失敗」。
        # 這裡檢查：逾時時回傳 504、錯誤 JSON 正確，且不繼續執行資料處理。
        self.assertEqual(response.status_code, 504)
        self.assertEqual(
            response.json(),
            {"detail": "Gemini extraction timed out. Please try again."},
        )
        self.assertNotIn("private timeout detail", response.text)
        self.assertIn("private timeout detail", "\n".join(captured_logs.output))
        process.assert_not_called()

    def test_extract_invalid_result_returns_422_without_processing(self):
        with patch.object(
            api,
            "extract_cognitive_graph",
            side_effect=extract.ExtractionValidationError("private validation detail"),
        ), patch.object(api, "process_extraction") as process, self.assertLogs(
            "api", level="ERROR"
        ) as captured_logs:
            response = self.client.post("/extract", json={"text": "test"})

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json(),
            {"detail": "Gemini returned an invalid extraction result."},
        )
        self.assertNotIn("private validation detail", response.text)
        self.assertIn("private validation detail", "\n".join(captured_logs.output))
        process.assert_not_called()

    def test_extract_gemini_failure_returns_502_without_processing(self):
        with patch.object(
            api,
            "extract_cognitive_graph",
            side_effect=RuntimeError("private upstream detail"),
        ), patch.object(api, "process_extraction") as process, self.assertLogs(
            "api", level="ERROR"
        ) as captured_logs:
            response = self.client.post("/extract", json={"text": "test"})

        self.assertEqual(response.status_code, 502)
        self.assertEqual(
            response.json(),
            {"detail": "Gemini extraction failed. Please try again."},
        )
        self.assertNotIn("private upstream detail", response.text)
        self.assertIn("private upstream detail", "\n".join(captured_logs.output))
        process.assert_not_called()

    def test_extract_success_returns_result_and_processes_it(self):
        # 假裝 Gemini 已經成功萃取：這個字典模擬它回傳的節點、forward_question 等資料。
        result = {
            "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
            "forward_question": "next question",
        }
        # return_value 讓 mock 回傳假萃取結果；第二個 mock 會記住處理函式收到哪些參數。
        with patch.object(
            api, "extract_cognitive_graph", return_value=result
        ), patch.object(
            api,
            "process_extraction",
            return_value={"node_id_map": {"N1": 1}, "matching_status": "complete"},
        ) as process:
            response = self.client.post(
                "/extract",
                json={
                    "text": "test",
                    "reaction_type": "curious",
                    "reaction_note": "note",
                },
            )

        # 檢查成功請求會回傳 200、節點數與問題正確，也確認文字和 reaction 已送進處理函式。
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "success",
                "node_count": 1,
                "forward_question": "next question",
            },
        )
        process.assert_called_once_with(
            "test",
            result,
            reaction_type="curious",
            reaction_note="note",
        )

    def test_extract_saved_matching_incomplete_returns_200(self):
        result = {
            "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
            "forward_question": "next question",
        }
        with patch.object(
            api, "extract_cognitive_graph", return_value=result
        ), patch.object(
            api,
            "process_extraction",
            return_value={
                "node_id_map": {"N1": 1},
                "matching_status": "incomplete",
            },
        ):
            response = self.client.post("/extract", json={"text": "test"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "saved_matching_incomplete",
                "node_count": 1,
                "forward_question": "next question",
            },
        )

    def test_extract_pretransaction_failure_returns_fixed_503(self):
        result = {
            "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
            "forward_question": "next question",
        }
        with patch.object(
            api, "extract_cognitive_graph", return_value=result
        ), patch.object(
            api,
            "process_extraction",
            side_effect=services.ExtractionProcessingError("private processing detail"),
        ), self.assertLogs("api", level="ERROR"):
            response = self.client.post("/extract", json={"text": "test"})

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {
                "detail": "Extraction processing failed. Please try again.",
            },
        )
        self.assertNotIn("private processing detail", response.text)

    def test_extract_transaction_status_unknown_returns_fixed_503(self):
        result = {
            "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
            "forward_question": "next question",
        }
        with patch.object(
            api, "extract_cognitive_graph", return_value=result
        ), patch.object(
            api,
            "process_extraction",
            side_effect=services.TransactionStatusUnknownError("private transaction detail"),
        ), self.assertLogs("api", level="ERROR"):
            response = self.client.post("/extract", json={"text": "test"})

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {
                "detail": (
                    "Data status could not be confirmed. "
                    "Check whether it was saved before retrying."
                ),
            },
        )
        self.assertNotIn("private transaction detail", response.text)

    def test_extract_invalid_transaction_mapping_returns_saved_incomplete(self):
        result = {
            "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
            "edges": [],
            "gaps": [],
            "forward_question": "next question",
        }
        with patch.object(
            api, "extract_cognitive_graph", return_value=result
        ), patch.object(
            services, "get_embedding_batch", return_value=["embedding-N1"]
        ), patch.object(
            services, "save_extraction_transaction", return_value={}
        ), patch.object(
            services, "match_similar_nodes"
        ) as match_nodes, self.assertLogs("services", level="ERROR"):
            response = self.client.post("/extract", json={"text": "test"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "saved_matching_incomplete",
                "node_count": 1,
                "forward_question": "next question",
            },
        )
        match_nodes.assert_not_called()


class ExtractionValidationTests(unittest.TestCase):
    # 先準備一份「看起來完整」的萃取結果；每個測試再複製一份，故意只破壞一個地方。
    valid_result = {
        "nodes": [
            {"id": "N1", "label": "idea", "status": "active"},
            {"id": "N2", "label": "follow-up idea", "status": "pending"},
        ],
        "edges": [
            {"from": "N1", "to": "N2", "weight": 0.8, "reason": "related ideas"}
        ],
        "gaps": [{"node": "N2", "unfinished": "an unfinished thought"}],
        "forward_question": "What would you explore next?",
    }

    def run_extraction_with_output(self, output_text):
        # SimpleNamespace 建立一個很小的假物件；它有 output_text 屬性，正好模擬 Gemini 回應。
        interaction = types.SimpleNamespace(output_text=output_text)
        # 假 client 保留 extract 所需的介面；解析與驗證照常執行，但不會發出 Gemini 請求。
        fake_client = types.SimpleNamespace(
            interactions=types.SimpleNamespace(
                create=lambda *args, **kwargs: interaction
            )
        )
        # patch 暫時把 Gemini client 換成假物件，不會真的呼叫 Gemini。
        # patch log_usage 也不做任何事，因為假回應沒有真實的 token 用量；程式中的 JSON
        # 解析與欄位驗證仍會照常執行。
        with patch.object(
            extract, "client", fake_client
        ), patch.object(extract, "log_usage"):
            return extract.extract_cognitive_graph("test input")

    def test_complete_result_with_edges_and_gaps_is_accepted(self):
        # 完整有效結果包含節點、彼此引用的 edge 和 gap，以及後續問題，確認不會被驗證器誤拒。
        result = self.run_extraction_with_output(json.dumps(self.valid_result))

        self.assertEqual(result, self.valid_result)

    def test_empty_nodes_are_rejected(self):
        # 假裝 Gemini 回傳了一份沒有任何節點的 JSON：檢查驗證器會拒絕它，
        # 並回傳「沒有萃取出任何節點，請補充內容後再試。」這個訊息。
        result = dict(self.valid_result, nodes=[])
        with self.assertRaisesRegex(
            extract.ExtractionValidationError,
            "沒有萃取出任何節點，請補充內容後再試。",
        ):
            self.run_extraction_with_output(json.dumps(result))

    def test_duplicate_node_ids_are_rejected(self):
        # 假裝兩個節點用了相同的暫存 ID：檢查驗證器會拒絕重複 ID。
        result = dict(
            self.valid_result,
            nodes=[
                {"id": "N1", "label": "first", "status": "active"},
                {"id": "N1", "label": "second", "status": "pending"},
            ],
        )
        with self.assertRaisesRegex(
            extract.ExtractionValidationError, "duplicates node ID"
        ):
            self.run_extraction_with_output(json.dumps(result))

    def test_missing_required_field_is_rejected(self):
        # 假裝 Gemini 少回傳了 edges 欄位：檢查驗證器會要求這個欄位存在且是陣列。
        result = dict(self.valid_result)
        del result["edges"]
        with self.assertRaisesRegex(
            extract.ExtractionValidationError, "field 'edges' must be an array"
        ):
            self.run_extraction_with_output(json.dumps(result))

    def test_invalid_json_is_reported_as_validation_error(self):
        # 假裝 Gemini 不是回傳 JSON，而是亂碼：檢查程式會轉成清楚的萃取驗證錯誤。
        with self.assertRaisesRegex(
            extract.ExtractionValidationError, "returned invalid JSON"
        ):
            self.run_extraction_with_output("{not valid json")

    def test_invalid_fields_and_references_are_rejected(self):
        # 每個案例都從有效結果複製，只改一項欄位，避免錯誤互相遮蔽。
        invalid_cases = (
            (
                "unsupported node status",
                lambda result: result["nodes"][0].update(status="unknown"),
                "status must be active, pending, or recurring",
            ),
            (
                "blank node ID",
                lambda result: result["nodes"][0].update(id=" "),
                "nodes\\[0\\]\\.id must be a non-empty string",
            ),
            (
                "blank node label",
                lambda result: result["nodes"][0].update(label=" "),
                "nodes\\[0\\]\\.label must be a non-empty string",
            ),
            (
                "unknown edge source",
                lambda result: result["edges"][0].update(**{"from": "N404"}),
                "edges\\[0\\]\\.from must reference an existing node ID",
            ),
            (
                "unknown edge target",
                lambda result: result["edges"][0].update(to="N404"),
                "edges\\[0\\]\\.to must reference an existing node ID",
            ),
            (
                "boolean edge weight",
                lambda result: result["edges"][0].update(weight=True),
                "weight must be a finite number between 0 and 1",
            ),
            (
                "edge weight below range",
                lambda result: result["edges"][0].update(weight=-0.01),
                "weight must be a finite number between 0 and 1",
            ),
            (
                "edge weight above range",
                lambda result: result["edges"][0].update(weight=1.01),
                "weight must be a finite number between 0 and 1",
            ),
            (
                "non-finite edge weight",
                lambda result: result["edges"][0].update(weight=float("nan")),
                "weight must be a finite number between 0 and 1",
            ),
            (
                "blank edge reason",
                lambda result: result["edges"][0].update(reason=" "),
                "reason must be a non-empty string",
            ),
            (
                "unknown gap node",
                lambda result: result["gaps"][0].update(node="N404"),
                "gaps\\[0\\]\\.node must reference an existing node ID",
            ),
            (
                "blank unfinished text",
                lambda result: result["gaps"][0].update(unfinished=" "),
                "unfinished must be a non-empty string",
            ),
            (
                "non-string forward question",
                lambda result: result.update(forward_question=None),
                "forward_question' must be a string",
            ),
        )

        for case_name, mutate, message in invalid_cases:
            with self.subTest(case=case_name):
                result = json.loads(json.dumps(self.valid_result))
                mutate(result)
                # 子測試名稱指出哪種格式或引用錯誤應被拒絕。
                with self.assertRaisesRegex(
                    extract.ExtractionValidationError, message
                ):
                    self.run_extraction_with_output(json.dumps(result))


class EmbeddingCountTests(unittest.TestCase):
    def test_embedding_count_mismatch_does_not_write_to_database(self):
        # 假裝萃取結果只有一個節點，但 embedding 模組故意只回傳零個向量，
        # 用來模擬「節點數量和 embedding 數量不一致」的錯誤情況。
        result = {
            "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
            "edges": [],
            "gaps": [],
            "forward_question": "",
        }
        # patch 暫時把 embedding 函式改成回傳空列表；同時把資料庫交易函式
        # 改成可觀察的 mock，藉此檢查測試期間是否有人嘗試寫入資料庫。
        with patch.object(services, "get_embedding_batch", return_value=[]), patch.object(
            services, "save_extraction_transaction"
        ) as save_transaction:
            with self.assertRaisesRegex(
                services.ExtractionProcessingError, "expected 1, received 0"
            ):
                services.process_extraction("test input", result)

        # assert_not_called 是保險檢查：數量不一致時，資料庫交易函式必須完全沒有被呼叫。
        save_transaction.assert_not_called()


class SemanticMatchingTests(unittest.TestCase):
    # 這組測試只檢查服務層的配對控制流程，不評定兩個概念在語意上是否真的相似。
    result = {
        "nodes": [{"id": "N1", "label": "new idea", "status": "active"}],
        "edges": [],
        "gaps": [],
        "forward_question": "next question",
    }

    def run_process_with_candidates(self, candidates, comparison=None):
        # embedding、資料庫交易、候選查詢、LLM 比較和寫邊都以 mock 取代，僅觀察服務層呼叫。
        with patch.object(
            services, "get_embedding_batch", return_value=["embedding-N1"]
        ), patch.object(
            services,
            "save_extraction_transaction",
            return_value={"node_id_map": {"N1": 100}},
        ), patch.object(
            services, "match_similar_nodes", return_value=candidates
        ) as match_nodes, patch.object(
            services,
            "compare_cognitive_nodes",
            return_value=comparison or {"similar": False},
        ) as compare_nodes, patch.object(
            services, "save_semantic_edge"
        ) as save_edge:
            processing_result = services.process_extraction("test input", self.result)

        return processing_result, match_nodes, compare_nodes, save_edge

    def test_candidate_at_threshold_is_compared_and_true_result_saves_edge(self):
        # 0.8 是包含在門檻內；similar=true 時要以比較結果寫入新節點到既有候選的邊。
        comparison = {
            "similar": True,
            "similarity": 0.87,
            "reason": "same underlying pattern",
        }
        processing_result, match_nodes, compare_nodes, save_edge = (
            self.run_process_with_candidates(
                [{"id": 200, "label": "existing idea", "similarity": 0.8}],
                comparison,
            )
        )

        self.assertEqual(
            processing_result,
            {
                "node_id_map": {"N1": 100},
                "matching_status": "complete",
            },
        )
        match_nodes.assert_called_once_with("embedding-N1", match_count=2)
        compare_nodes.assert_called_once_with("new idea", "existing idea")
        save_edge.assert_called_once_with(
            source_id=100,
            target_id=200,
            similarity=0.87,
            reason="same underlying pattern",
        )

    def test_candidate_below_threshold_is_not_compared(self):
        # 低於 0.8 的候選應在呼叫語意比較前被略過。
        _, _, compare_nodes, save_edge = self.run_process_with_candidates(
            [{"id": 200, "label": "existing idea", "similarity": 0.799}]
        )

        compare_nodes.assert_not_called()
        save_edge.assert_not_called()

    def test_node_created_in_same_transaction_is_not_compared(self):
        # 本次交易剛建立的節點不應再被當成既有節點配對。
        _, _, compare_nodes, save_edge = self.run_process_with_candidates(
            [{"id": 100, "label": "new idea", "similarity": 1.0}]
        )

        compare_nodes.assert_not_called()
        save_edge.assert_not_called()

    def test_false_comparison_does_not_save_semantic_edge(self):
        # 即使候選通過向量門檻，LLM 比較結果為 false 時也不應寫 semantic edge。
        _, _, compare_nodes, save_edge = self.run_process_with_candidates(
            [{"id": 200, "label": "different idea", "similarity": 0.8}],
            {"similar": False, "similarity": 0.85, "reason": "not the same"},
        )

        compare_nodes.assert_called_once_with("new idea", "different idea")
        save_edge.assert_not_called()

    def test_matching_failure_after_transaction_returns_incomplete_status(self):
        with patch.object(
            services, "get_embedding_batch", return_value=["embedding-N1"]
        ), patch.object(
            services,
            "save_extraction_transaction",
            return_value={"node_id_map": {"N1": 100}},
        ), patch.object(
            services,
            "match_similar_nodes",
            side_effect=RuntimeError("private matching detail"),
        ), self.assertLogs("services", level="ERROR"):
            processing_result = services.process_extraction("test input", self.result)

        self.assertEqual(
            processing_result,
            {
                "node_id_map": {"N1": 100},
                "matching_status": "incomplete",
            },
        )

    def test_invalid_candidate_after_transaction_returns_incomplete_status(self):
        with patch.object(
            services, "get_embedding_batch", return_value=["embedding-N1"]
        ), patch.object(
            services,
            "save_extraction_transaction",
            return_value={"node_id_map": {"N1": 100}},
        ), patch.object(
            services,
            "match_similar_nodes",
            return_value=[{"id": 200}],
        ), self.assertLogs("services", level="ERROR"):
            processing_result = services.process_extraction("test input", self.result)

        self.assertEqual(
            processing_result,
            {
                "node_id_map": {"N1": 100},
                "matching_status": "incomplete",
            },
        )


if __name__ == "__main__":
    # 在專案根目錄執行以下指令，可自動尋找並執行測試：
    # .\venv\Scripts\python.exe -m unittest discover -v
    # 也可以直接執行本檔，只會執行此檔案中的測試：
    # .\venv\Scripts\python.exe .\tests\test_cognitive_graph.py
    # 若只把本檔匯入其他程式，則不會自動執行測試。
    unittest.main()
