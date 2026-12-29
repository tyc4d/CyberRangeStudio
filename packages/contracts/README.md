# packages/contracts — 共用資料契約

**唯一真相**：`schemas/*.json`（JSON Schema draft-07）。Python 與 TS 兩端都遵守這些 schema。
改契約要先在這裡改，並通知 Lead（會影響多個 Worker）。

## Schema

| 檔案 | 用途 | 誰寫 |
|---|---|---|
| `scenario-ir.schema.json` | 中央結構，貫穿模組 1–8 | 各模組增補自己欄位 |
| `environment-plan.schema.json` | 模組 5 輸出，模組 6 輸入 | 模組 5 |
| `validation-report.schema.json` | 模組 8 輸出，三層驗證分開 | 模組 8 |

模組 1 的輸出**就是一份 Scenario IR**（填了 actions / relations / evidence / missing_items / quality），
不另外定義 analysis schema。後續模組往同一份 IR 增補。

## 關鍵不變量

1. `epistemic_status` ∈ supported / inferred / absent / insufficient。
2. relation `kind` ∈ temporal / dependency，**不可把時間先後自動當依賴**。
3. 每個項目有 `source` ∈ llm / user / stix / program；LLM 項目要有 `evidence_refs`。
4. 驗證三層 env_build / behavior_repro / full_chain 分開，不可互相冒充。

## 使用

Python：
```python
from cr_contracts import load_schema, validate
validate("scenario-ir", my_dict)   # raises on invalid
```

TS：`src/types.ts` 有對應 interface（手寫，與 schema 對齊）。

## 2026-11-15 新增的選用欄位（皆為 additive，schema 允許額外欄位，舊資料不受影響）

Schema JSON 本身未改；下列欄位已加進 `src/types.ts`，由模組 1/2/4/5 後端寫入。

| 位置 | 欄位 | 意義 |
|---|---|---|
| action | `source_host_ref` | 原文明寫此步驟從哪台主機發動（`target_host_ref` 是作用的主機） |
| relation | `epistemic_reason` | 程式把狀態降級的原因（例如引句存在但沒有陳述先後／相依） |
| host | `name`、`network_placement` | 原文給的主機名稱；網路位置（可由補件寫入） |
| host／service | `field_sources` | 逐欄位來源：`user`（補件）或 `source_quote`（由已驗證引句讀出）；整筆的 `source`／`epistemic_status` 不因補件改變 |
| service | `host_ref`、`port`、`protocol` | 原文明寫的所在主機與連接埠 |
| service | `no_component`、`matched_text`、`supplement_ref` | catalogue 無對應；觸發比對的原文字眼；由哪則補件產生 |
| missing_item | `target`、`applied_to`、`write_back` | 答案應寫回的欄位；實際已寫回的欄位；未寫回的原因 |
| quality | `dropped_placeholder_hosts`、`excluded_non_attacker_actions` | 被丟棄的「unknown」假主機數；被排除在攻擊流程外的防守方行為 |
| environment_plan.hosts[] | `exposure_basis` | `stated`（原文或使用者指定）／`inferred_entry_point`（推論的入口，需人工確認） |
| environment_plan.hosts[] | `deployable: false`、`runtime` | catalogue 無法部署的元件，不標成 real／substitute |
| service | `version_basis`、`deployed_version` | 實際部署的 catalogue 版本與來源版本的關係：`stated`（原文／使用者有寫且相符）、`assumed`（原文沒寫版本，屬假設）、`substituted`（原文寫的是別的版本）。`version` 欄位仍只放來源／使用者給的值 |
| service | `substitute_basis`、`substitute_supplement_ref` | `user_chosen`：使用者為無對應元件的服務選的替代品，直接套在原服務上 |
| missing_item（`planner_dep_software-*`） | `service_ref` | 這題問的是哪個服務；使用者選的替代品會套回這個服務 |
| environment_plan.hosts[] | `version_basis`、`deployed_version` | 同上，僅在 `assumed`／`substituted` 時出現 |
| environment_plan.hosts[] | `substitute_for`、`substitute_basis` | 這台主機的映像是替代品：被頂替的原服務名稱；`user_chosen` 或 `catalogue_substitute` |
| environment_plan.hosts[].services[] | `stated_port`、`port_basis` | 替代品不支援原埠時：原文的埠；`substitute_default` 表示 `port` 是替代元件的埠 |
| supplements[]、missing_items[] | `origin`、`resolution_origin` | 答案由誰選定：`user`（人，未填視同）或 `machine`（一鍵自動補齊，屬推論）。`source` 仍為 `user`，表示內容不在原文 |
| supplements[] | `superseded` | 自動補齊的答案已被取代或收回；保留為紀錄，規劃不採用 |
| host、service | `field_origins` | 由自動補齊寫入的欄位（值為 `machine`）；人員修改該欄位後移除 |
| service | `origin` | `machine`：此服務由自動補齊的答案產生 |
| environment_plan.hosts[] | `substitute_origin` | `machine`：替代品由自動補齊選定，不是人員選定 |
| missing_items[] | `machine_replaced` | 自動補齊寫入前的原值，供收回時還原 |

## 2026-11-16 Round-2 新增的選用欄位

| 位置 | 欄位 | 意義 |
|---|---|---|
| action | `occurrence` | `capability`：原文只說工具能做，沒說在本事件發生（此時 `source_certainty=capability`，沒有 `outcome`） |
| action | `outcome` | `succeeded`／`failed`／`partial`（原文有說才有） |
| action | `source_certainty` | `hedged`（原文語氣不確定）或 `capability` |
| service | `lab_version` | 使用者指定靶場要跑的版本；`version` 只放原文或針對版本題目的回答 |
| service | `provenance_class` | `USER_SUPPLIED`：由補充建立，`source=user`、`epistemic_status=absent` |
| service | `version_basis` | 另增 `user_supplied` |
| service | `lab_enabled` | `false`：使用者選擇靶場不啟用；拓樸不開埠 |
| service | `configuration` | 使用者對服務設定題的回答文字 |
| service | `placement`、`placement_reason` | `conflict`：所在主機已由另一元件決定映像，這個服務不會部署在那裡 |
| missing_item | `superseded` | 題目已因使用者的回答而不再成立，保留為歷史 |
| supplement | `planned` | 模組 4 已處理過；其產生的服務被移除後不再重建 |
| environment_plan.hosts[] | `deployable: false`、`not_deployed_reason` | 不納入部署的主機與白話原因（無服務、服務無對應元件、外部平台、VM 未備妥） |
| environment_plan.hosts[] | `unplaced_services` | 因元件衝突沒有部署在這台主機的服務 |
| quality | `capability_action_count`、`dropped_non_software_services`、`dropped_misplaced_techniques` | 對應上述規則的統計 |
