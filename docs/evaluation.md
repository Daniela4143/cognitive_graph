# 人工評估

## 評估範圍

正式模式以 `DEMO_MODE=false` 執行；若未設定環境變數，程式預設也是 `false`。Streamlit 正式分支會呼叫 [services.py](../services.py) 的交易與語意配對流程；FastAPI `/extract` 不受 `DEMO_MODE` 控制，也會執行正式流程。

`DEMO_MODE=true` 只適用 Streamlit：[app.py](../app.py) 將節點與邊暫存在 `st.session_state`，重新整理或關閉瀏覽器可能遺失，不寫入 Supabase、不執行 embedding、資料庫交易或跨次語意配對。這不代表正式模式只是 demo；正式模式會呼叫 [database.py](../database.py) 的 RPC 交易，交易成功後再搜尋語意候選並寫入符合條件的語意邊。

評估分三層：

1. 單次萃取品質：節點、關係、gap 與 `forward_question` 是否符合原文。
2. 資料庫寫入：entry、nodes、edges、gaps 是否依暫存節點 ID 正確落庫且交易一致。
3. 語意配對：候選是否先排除本次節點、低於 `0.8` 是否略過、比較結果是否只在 `similar=true` 時寫入 `origin='semantic_match'` 的邊。

## 操作步驟

1. 為正式紀錄建立唯一樣本 ID，例如 `S05`；呼叫前凍結必要概念、關係方向、weight 範圍、預期 gap 與後續問題要點。
2. 設定 `DEMO_MODE=false`，透過 Streamlit 或 API 執行正式模式；不要使用 demo 確認持久化或跨次配對。
3. 展開 Streamlit 的 `原始萃取 JSON`，或保存 API 回傳中的狀態與節點數；API 回傳不包含節點 ID mapping。
4. 在紀錄表只摘錄判定需要的欄位：節點 `id`／`label`／`status`、邊 `from`／`to`／`weight`／`reason`、gap `node`／`unfinished`、`forward_question`；不要貼整段 JSON。
5. 用唯讀 SQL 查詢確認正式寫入；查詢前記下本筆的原文、執行時間或 entry ID，避免混入既有資料。
6. 逐項填寫判定；無資料、無法讀取或沒有凍結預期答案時標「未判定」，不可由程式推測或事後補答案。

## 通過標準

| 類別 | 項目 | 通過條件 | 不通過條件 | 未判定情況 |
|---|---|---|---|---|
| 萃取 | JSON 結構 | 可解析；必要欄位、型別與參照正確；節點 ID 不重複；status 合法；weight 在 0–1；必要文字非空。 | 任一必要欄位或型別、重複 ID、非法參照、非法狀態、weight 範圍或必要文字不符。 | 未提供原始 JSON 或無法確認型別與參照。 |
| 萃取 | 節點 | 呼叫前凍結的必要概念與原文依據全部命中，且沒有無依據節點。 | 缺必要概念、必要概念無原文依據，或有額外無依據節點。 | 預期答案未凍結或原文／判定片段未提供。 |
| 萃取 | 關係 | 必要關係與方向全部命中；reason 可由原文支持；weight 在凍結範圍內；沒有額外、反向或預期之外的邊。 | 缺必要關係、方向錯誤、reason 無依據、weight 超出凍結範圍或多出不應有的邊。 | 預期關係、原文或邊片段未提供。 |
| 萃取 | Gap／後續問題 | 必要 gap 全部命中且沒有額外 gap；若預期無 gap，`gaps` 為空。`forward_question` 非空；與原文核心疑問或 gap 有關；可提出新角度，但不與原文矛盾，也不把原文沒有的事當成事實。 | gap 缺漏或多出；後續問題為空、無關、與原文矛盾，或把原文未提供的事當成既定事實。 | 原文、gap 或預期答案未提供；僅程式可觀察輸出但無原文時，相關性與事實違反標為未判定。 |
| 寫入 | Entry | 可用原文、時間或執行識別資料讀到一筆對應 entry；`forward_question` 與本次輸出一致，Reaction 欄位只在實際提供時判定。 | 找不到本次 entry，或已知欄位與本次輸出不一致。 | 未提供唯讀查詢結果或無法唯一對應本次執行。 |
| 寫入 | Nodes | 新節點筆數與本次 JSON 節點數相同；每筆節點的 `label`、`status` 及實際對應的暫存 ID 覆蓋正確。 | 筆數不符、欄位不符，或 JSON 暫存 ID 無法在交易紀錄中建立正確對應。 | 未提供節點查詢或交易回傳／查詢無法建立對應。 |
| 寫入 | Edges／Gaps | 每筆萃取邊與 gap 的實際來源、目標、weight／reason 或 node／unfinished 與本次 JSON 一致；IDs 溝通不須依 embedding 欄位。 | 筆數或關聯不符、錯接節點，或內容與 JSON 不一致。 | 未提供唯讀查詢結果或無法比對本次資料。 |
| 語意配對 | 候選篩選與排除 | 已確認每個新節點最多查詢兩個既有候選；`similarity < 0.8` 候選不比對，本次交易剛建立的節點不當成既有候選。 | 候選查詢超過控制範圍，或低於門檻／本次節點被處理成可寫入的語意邊。 | 沒有執行後的候選、比較或寫入紀錄，且服務端日誌未提供；程式觀察不到候選事件時標未判定。 |
| 語意配對 | 語意邊 | 只有候選語意比較為 `similar=true` 時寫入；實際邊的 `origin='semantic_match'`、來源／目標與本次節點正確；相關欄位依查詢可核對。 | 無相似比較卻寫入語意邊、寫入來源或目標錯誤，或條件不符仍落邊。 | 未提供查詢結果、比較結果或可唯一對應的語意邊紀錄。 |

任一條件不符即該項不通過；只有資料不足時標未判定。資料庫與配對不以單次成功訊息或圖面代替寫入證據。

## 唯讀查詢與需提供資料

在 Supabase SQL Editor 或有唯讀權限的介面執行。下列查詢只讀取資料，不可執行插入、更新、刪除、函式重建或修改資料表。
以下僅保留供未來非 demo 評估使用，本次不需要向使用者索取資料。

先依原文或時間鎖定 entry：

```sql
SELECT id, raw_text, forward_question, reaction_type, reaction_note, created_at
FROM public.entries
WHERE raw_text = '請貼本次原文'
ORDER BY created_at DESC;
```

取得本次 entry、節點、萃取邊與 gap：

```sql
SELECT n.id, n.label, n.status, n.activation_count, n.source_entry_id, n.created_at
FROM public.nodes n
WHERE n.source_entry_id = 12345
ORDER BY n.id;

SELECT e.id, e.source_node_id, e.target_node_id, e.weight, e.reason,
       e.origin, e.status, e.created_at
FROM public.edges e
JOIN public.nodes s ON s.id = e.source_node_id
WHERE s.source_entry_id = 12345
ORDER BY e.id;

SELECT g.id, g.node_id, g.entry_id, g.unfinished, g.created_at
FROM public.gaps g
WHERE g.entry_id = 12345
ORDER BY g.id;
```

取得本次節點形成的語意邊：

```sql
SELECT e.id, e.source_node_id, e.target_node_id, e.weight, e.reason,
       e.origin, e.status, e.created_at
FROM public.edges e
WHERE e.origin = 'semantic_match'
  AND e.source_node_id IN (
      SELECT id FROM public.nodes WHERE source_entry_id = 12345
  )
ORDER BY e.created_at DESC;
```

請提供：

1. 本次唯一樣本 ID、原文、呼叫前凍結的預期答案。
2. 本次原始萃取 JSON；S01 已提供，下一筆可只摘錄判定片段。
3. 上述唯讀查詢結果，或可讓查詢結果唯一對應到本次 entry 的 `entry_id` 與執行時間。
4. 若要判定語意配對，需候選與比較證據：可提供伺服器日誌、執行中可觀察的 RPC／比較結果，或語意邊查詢；程式畫面和一般節點查詢無法證明候選曾被篩選或 Gemini 比較結果為何。

不需要提供 embedding 欄位、API 金鑰或修改資料庫。

## S01 紀錄（demo mode）

S01 使用 demo mode 執行，只評單次萃取結果，不評資料庫寫入與語意配對；以下只引用提供的原始 JSON 引號片段，不引用或改寫未提供的原文。

| 項目 | 執行前凍結答案／原文 |
|---|---|
| 原文 | 虛構角色小禾每次準備寫報告時，都擔心內容不夠好，於是反覆整理資料、拖延動筆。為了改變這個狀況，她決定不再等資料整理完，先寫三句再說。她還不知道，下次擔心更強時，這個「先寫三句」的方法是否仍能幫她開始。 |
| 必要概念 | C1：擔心內容不夠好而反覆準備、延後動筆；依據「擔心內容不夠好」「反覆整理資料、拖延動筆」。<br>C2：先寫三句以降低開始門檻；依據「為了改變這個狀況」「先寫三句再說」。<br>C3：不確定策略在擔心更強時是否仍有效；依據「下次擔心更強時……是否仍能幫她開始」。 |
| 必要關係 | C1→C2，weight 0.7–0.9；C2→C3，weight 0.6–0.8。 |
| Gap／後續問題 | 一項 gap：擔心更強時，先寫三句是否仍能幫助開始。問題需探索此要點，不加入原文沒有支持的新原因。 |

| 判定項目 | 結果 | 依據 |
|---|---|---|
| JSON 結構 | 通過 | 節點：N1「完美主義導致的籌備型拖延模式」、N2「降阻微行動策略（先寫三句）」、N3「高強度焦慮下的策略有效性隱憂」；邊：N1→N2 weight 0.85、N2→N3 weight 0.75；gap 連到「N2」；ID 唯一且參照有效，必要文字非空，weight 均在 0–1。 |
| 節點 | 通過 | N1「完美主義導致的籌備型拖延模式」對應 C1；N2「降阻微行動策略（先寫三句）」對應 C2；N3「高強度焦慮下的策略有效性隱憂」對應 C3；沒有額外節點。 |
| 關係 | 通過 | N1→N2，weight 0.85 在 0.7–0.9 內，reason「為了打破過度整理資料的拖延循環，主動採取微行動策略進行干預」；N2→N3，weight 0.75 在 0.6–0.8 內，reason「新嘗試的微行動策略能否抵禦更大程度的完美主義焦慮仍待驗證」。 |
| Gap／後續問題 | 不通過 | gap：「尚未知道當「怕寫不好」的焦慮感顯著上升時，微行動是否還能推動執行」符合預期；`forward_question`：「當強烈的「怕寫不好」再次湧上時，你是否允許那「三句話」寫得極度糟糕？」未直接探索凍結要點「擔心更強時，先寫三句是否仍能幫助開始」，因此依當時判定不通過；保留此原判定，不依新標準回溯重評。 |
| 資料庫 Entry／Nodes／Edges／Gaps | 本次未執行 | S01 使用 demo mode，節點與邊只暫存在 session state，沒有寫入資料庫，因此不進行本項判定。 |
| 語意配對 | 本次未執行 | demo mode 不執行 embedding、候選搜尋或語意配對，因此沒有候選或語意邊可判定。 |

**整體結果：不通過。** 新標準是在看過 S01 輸出後訂定，僅從下一筆起適用；原判定「不通過」保留，不回溯重評。

新標準：「forward_question」須非空且與原文核心疑問或 gap 有關；可提出新角度，但不得與原文矛盾，也不得把原文沒有的事當成事實。

## 下一輪正式紀錄（空白模板）

| 樣本 ID | 原文（呼叫前填） | 預期答案（呼叫前凍結） | 判定片段（只摘錄必要欄位） | JSON 結構 | 節點 | 關係 | Gap／問題 | Entry／寫入 | 語意配對 |
|---|---|---|---|---|---|---|---|---|---|
|  | 未判定 | 未判定 | 未判定 | 未判定 | 未判定 | 未判定 | 未判定 | 未判定 | 未判定 |
