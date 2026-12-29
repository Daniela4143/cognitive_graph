# Cognitive Graph 專案說明

## 專案用途

專案將使用者輸入的自然對話交給 Gemini，萃取認知節點、節點間的有向關係、未完成的想法，以及一個後續探索問題；之後將結果寫入 Supabase，並提供圖形檢視。（[extract.py](../extract.py)：`EXTRACTION_PROMPT`、`extract_cognitive_graph()`；[services.py](../services.py)：`process_extraction()`；[database.py](../database.py)：`save_extraction_transaction()`；[graph.py](../graph.py)：`build_graph()`、`render_graph()`）

專案有 Streamlit 介面、FastAPI 端點，以及 Chrome 擴充功能三種使用入口。（[app.py](../app.py)：`save_extraction_result()`、`display_graph()`；[api.py](../api.py)：`extract()`；[extension/popup.js](../extension/popup.js)：抽取按鈕的 click handler）

## 主要檔案

- `extract.py`：定義萃取與語意比較提示詞；呼叫 Gemini 產生萃取 JSON、文字 embedding，並比較兩個節點；萃取結果會驗證 JSON 結構，Gemini 呼叫逾時會轉成 `GeminiExtractionTimeoutError`。（[extract.py](../extract.py)：`EXTRACTION_PROMPT`、`COMPARISON_PROMPT`、`extract_cognitive_graph()`、`_validate_extraction_result()`、`GeminiExtractionTimeoutError`、`get_embedding()`、`get_embedding_batch()`、`compare_cognitive_nodes()`）
- `services.py`：將萃取結果轉成含 embedding 的資料，呼叫資料庫交易寫入，再搜尋相似節點並建立語意連結。（[services.py](../services.py)：`process_extraction()`）
- `database.py`：封裝 Supabase 的資料表操作與 RPC 呼叫，包括儲存條目、讀取圖資料、執行萃取交易和相似節點搜尋。（[database.py](../database.py)：`save_entry()`、`save_extraction_transaction()`、`match_similar_nodes()`、`get_all_nodes()`、`get_all_edges()`）
- `schema.sql`：定義 `entries`、`nodes`、`edges`、`gaps` 資料表，以及 `match_nodes`、`save_extraction_result` 等 PostgreSQL 函式。（[schema.sql](../schema.sql)：`CREATE TABLE` 區塊、`match_nodes`、`save_extraction_result`）
- `api.py`：FastAPI 根路由與 `/extract` POST 路由；請求欄位由 `ExtractRequest` 定義，Gemini 萃取逾時時 `/extract` 回傳 HTTP 504。（[api.py](../api.py)：`ExtractRequest`、`root()`、`extract()`）
- `app.py`：Streamlit 輸入介面、抽取流程與圖形呈現；Gemini 萃取逾時會顯示錯誤，成功後可展開本次圖譜細節查看關係與未完成的想法。程式先讀取 `DEMO_MODE` 環境變數，隨後又將它寫死為 `True`，因此環境變數設定不會生效；節點和邊暫存在 Streamlit session state。（[app.py](../app.py)：`DEMO_MODE`、`save_extraction_result()`、`display_graph()`）
- `graph.py`：將節點和邊轉成 NetworkX 有向圖，設定外觀並輸出 PyVis HTML。（[graph.py](../graph.py)：`get_node_style()`、`get_edge_style()`、`build_graph()`、`render_graph()`）
- `graph_focus.js`：圖形節點點擊時聚焦節點及其連接節點；點擊空白處則重設顯示。（[graph_focus.js](../graph_focus.js)：`network.on("click", ...)`）
- `extension/content.js`：記錄頁面上最近一次選取的文字，並回應 popup 的文字請求。（[extension/content.js](../extension/content.js)：`mouseup` listener、`chrome.runtime.onMessage` listener）
- `extension/popup.html`、`extension/popup.js`、`extension/manifest.json`：定義 popup 表單、將選取文字帶入輸入框、收集反應欄位並送出抽取請求。（[extension/popup.html](../extension/popup.html)：表單元素；[extension/popup.js](../extension/popup.js)：`DOMContentLoaded` listener、extract button click handler；[extension/manifest.json](../extension/manifest.json)：`content_scripts`、`permissions`）
- `cognitive_graph.html`：`render_graph()` 寫出的圖形 HTML 路徑；函式會覆寫此檔案並插入 `graph_focus.js` 內容。（[graph.py](../graph.py)：`render_graph()`）
- `tests/`：包含以 `unittest` 撰寫的測試，涵蓋 API 逾時與成功回應、萃取結果驗證及 embedding 數量不一致。（[tests/test_cognitive_graph.py](../tests/test_cognitive_graph.py)：`ExtractApiTests`、`ExtractionValidationTests`、`EmbeddingCountTests`）
- `test_api.py`：直接執行時載入環境變數、呼叫 Gemini 並印出回應；呼叫位於 `if __name__ == "__main__":` 區塊，沒有測試函式或 assertion。（[test_api.py](../test_api.py)：`__main__` 區塊）

## 主要資料流程

1. Streamlit 入口呼叫萃取，再依 `DEMO_MODE` 決定使用 session state 或正式資料處理流程；API 入口也先萃取，再呼叫共用處理流程。（[app.py](../app.py)：`save_extraction_result()`；[api.py](../api.py)：`extract()`；[extract.py](../extract.py)：`extract_cognitive_graph()`）
2. `process_extraction()` 對節點標籤批次取得 embedding，將節點、邊、缺口交給 `save_extraction_transaction()`；該交易回傳暫存節點 ID 對應到資料庫 ID 的 mapping。（[services.py](../services.py)：`process_extraction()`；[database.py](../database.py)：`save_extraction_transaction()`；[schema.sql](../schema.sql)：`save_extraction_result`）
3. 交易完成後，`process_extraction()` 使用節點 embedding 搜尋候選節點，先以相似度 `0.8` 篩選，再呼叫語意比較；比較結果為相似時，另存 `semantic_match` 邊。（[services.py](../services.py)：`process_extraction()`；[database.py](../database.py)：`match_similar_nodes()`、`save_semantic_edge()`；[extract.py](../extract.py)：`COMPARISON_PROMPT`、`compare_cognitive_nodes()`）
4. 圖形顯示讀取節點與邊，依節點狀態、邊來源與狀態設定樣式，再輸出 HTML。（[graph.py](../graph.py)：`get_node_style()`、`get_edge_style()`、`build_graph()`、`render_graph()`）

## 修改時需維持的對應關係

- 萃取結果使用暫存節點 ID（例如 `N1`）連結邊與缺口；服務層和 SQL 交易會依此建立資料庫 ID mapping。若調整萃取 JSON 欄位或 ID 格式，需同步更新 payload 與 SQL 讀取欄位。（[extract.py](../extract.py)：`EXTRACTION_PROMPT`；[services.py](../services.py)：`process_extraction()`；[schema.sql](../schema.sql)：`save_extraction_result`）
- Embedding 輸出維度設定為 `768`，資料表欄位也定義為 `vector(768)`；變更維度時需同步調整兩處。（[extract.py](../extract.py)：`get_embedding()`、`get_embedding_batch()`；[schema.sql](../schema.sql)：`nodes.embedding`）
- 語意邊是在主要萃取交易完成後才另行寫入，不屬於 `save_extraction_result` 的交易內容；修改寫入邊界或失敗處理時需檢查這兩階段。（[services.py](../services.py)：`process_extraction()`；[schema.sql](../schema.sql)：`save_extraction_result`；[database.py](../database.py)：`save_semantic_edge()`）
- 圖形樣式依賴資料欄位 `status`、`activation_count`、`origin`、`source_node_id`、`target_node_id` 和 `weight`；調整 schema 或查詢結果時需同步檢查圖形建構。（[graph.py](../graph.py)：`get_node_style()`、`get_edge_style()`、`build_graph()`；[schema.sql](../schema.sql)：`nodes`、`edges`）
- API 與 Chrome 擴充功能以 `text`、`reaction_type`、`reaction_note` 傳遞請求；若更動 API 請求欄位，需同步調整擴充功能。（[api.py](../api.py)：`ExtractRequest`、`extract()`；[extension/popup.js](../extension/popup.js)：extract button click handler）
- 語意配對對每個新節點最多查詢 2 個候選節點（`match_count=2`）；調整候選數時需同步確認比對流程。（[services.py](../services.py)：`process_extraction()`；[database.py](../database.py)：`match_similar_nodes()`）
- 目前 `schema.sql` 沒有為 `nodes.embedding` 建立向量索引。（[schema.sql](../schema.sql)：`nodes.embedding`、索引定義）

## 從目前程式碼可見的缺口

- API 路由回傳 `status`、節點數與 `forward_question`，但未回傳服務層產生的節點 ID mapping。（[api.py](../api.py)：`extract()`）
- API CORS 設定允許所有來源、方法與標頭；目前程式碼中未看到路由的認證檢查。（[api.py](../api.py)：`app.add_middleware()`、`root()`、`extract()`）
- Supabase 連線與 Gemini API 金鑰取自環境變數；程式碼中未看到載入後的缺值檢查。（[database.py](../database.py)：模組層級 `create_client()`；[extract.py](../extract.py)：模組層級 `genai.Client()`）
- `DEMO_MODE` 目前在讀取環境變數後又被寫死為 `True`，因此環境變數設定不會生效；demo 資料只存於 Streamlit session state，程式碼註記指出重新整理或關閉瀏覽器會失去該資料。（[app.py](../app.py)：`DEMO_MODE`、`save_extraction_result()`）

## 查證紀錄

- 2026-12-29 人工查證線上資料庫：5 個函式、4 張表的欄位、型別、預設值、主鍵、外鍵與索引均與 `schema.sql` 一致；`service_role` 具備程式所需權限。
- 4 張表皆啟用 RLS 且沒有任何 policy；`anon` 與 `authenticated` 沒有資料表的讀取、新增、修改、刪除權限。
- schema.sql 已補上啟用 RLS 與收回 anon、authenticated 資料表權限的指令（尚未用全新資料庫重建驗證）。
- Render：`main` 分支、自動部署；啟動指令 `uvicorn api:app --host 0.0.0.0 --port $PORT`；`PYTHON_VERSION=3.12.10`。
- Streamlit Cloud：`main` 分支、`app.py`、Python 3.12。
- repo 沒有 CI workflow，測試手動執行：`.\venv\Scripts\python.exe -m unittest discover -v`

## 工作規則

- 只依程式碼回答，看不到的標 [待確認]，不要編造功能、效能或數字
- 一次只做我指定的任務，只改我指定的檔案；改動前先列出打算改哪些檔案與函式
- 修改 schema.sql、資料庫函式簽名或 prompt 之前，必須先問我；線上資料庫由我手動同步，同名函式不可留下多個版本
- 不要刪除既有註解與測試，不要順手重構未要求的部分
- 修改後列出 diff 摘要，並告訴我如何驗證
- 不要輸出或寫入金鑰，環境變數只放 .env
- 回覆用繁體中文，程式碼與 commit message 用英文
