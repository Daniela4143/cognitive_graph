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

    def test_extract_timeout_returns_504_without_processing(self):
        # 假裝 Gemini 萃取逾時：測試不等待真實 API，而是讓萃取函式立刻拋出逾時例外。
        # mock 是「假版本」；patch 是暫時替換函式的方法。第二個 mock 會記住後續處理是否被呼叫。
        with patch.object(
            api,
            "extract_cognitive_graph",
            side_effect=extract.GeminiExtractionTimeoutError("simulated timeout"),
        ), patch.object(api, "process_extraction") as process:
            response = self.client.post("/extract", json={"text": "test"})

        # assert 是「如果實際結果不是我期望的，就讓測試失敗」。
        # 這裡檢查：逾時時回傳 504、錯誤 JSON 正確，且不繼續執行資料處理。
        self.assertEqual(response.status_code, 504)
        self.assertEqual(
            response.json(),
            {"detail": "Gemini extraction timed out. Please try again."},
        )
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
        ), patch.object(api, "process_extraction", return_value={"N1": 1}) as process:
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


class ExtractionValidationTests(unittest.TestCase):
    # 先準備一份「看起來完整」的萃取結果；每個測試再複製一份，故意只破壞一個地方。
    valid_result = {
        "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
        "edges": [],
        "gaps": [],
        "forward_question": "",
    }

    def run_extraction_with_output(self, output_text):
        # SimpleNamespace 建立一個很小的假物件；它有 output_text 屬性，正好模擬 Gemini 回應。
        interaction = types.SimpleNamespace(output_text=output_text)
        # patch 暫時把 Gemini create 方法改成「直接回傳假物件」，不會真的呼叫 Gemini。
        # patch log_usage 也不做任何事，因為假回應沒有真實的 token 用量；程式中的 JSON
        # 解析與欄位驗證仍會照常執行。
        with patch.object(
            extract.client.interactions, "create", return_value=interaction
        ), patch.object(extract, "log_usage"):
            return extract.extract_cognitive_graph("test input")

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
                ValueError, "expected 1, received 0"
            ):
                services.process_extraction("test input", result)

        # assert_not_called 是保險檢查：數量不一致時，資料庫交易函式必須完全沒有被呼叫。
        save_transaction.assert_not_called()


if __name__ == "__main__":
    # 在專案根目錄執行以下指令，可自動尋找並執行測試：
    # .\venv\Scripts\python.exe -m unittest discover -v
    # 也可以直接執行本檔，只會執行此檔案中的測試：
    # .\venv\Scripts\python.exe .\tests\test_cognitive_graph.py
    # 若只把本檔匯入其他程式，則不會自動執行測試。
    unittest.main()
