# ARTEX 第一輪審查

**結論　fix first（先修正，再進第二輪）**　2026-12-30，`agent/artex-ux`，`e452e6a..9d31648`，共 17 個檔案。依據為 [需求簡報](artex-reference-brief.md) 與 [實作說明](artex-gap-analysis.md)。

系統能啟動、建置，也能開啟追溯。**目前不宜把追溯結果當成實測紀錄。** 未獲指派的學員能讀證據，修改計畫能改寫舊測試的靶標說明，第二批的輸出能出現在第一批的視窗。報告頁還能在沒有狀態交接時顯示整鏈通過。建議先修正權限、紀錄綁定與判定呈現，再讓圖形頁使用這些資料。

## 1　系統是否仍能運作

| 核對項目 | 本輪結果 |
|---|---|
| `git diff --check e452e6a..9d31648` | 通過。審查前工作區乾淨，HEAD 為 `9d316484a7f6f4b79b8081af87bb281d4c76566f`。 |
| 根目錄完整 pytest | **1,424 passed，0 failed，8 skipped，2 deselected，160 subtests passed**，124.43 秒。2 個警告均為 `jsonschema.RefResolver` 棄用。僅排除本機 Compose 與主機隔離兩項實機測試。同時把收集階段的 Docker 查詢改回離線結果，7 項 Docker、1 項 Proxmox E2E 自動跳過。 |
| `npm run typecheck`（`tsc --noEmit`）、`npm run i18n:check`、Vite 5.4.6 build | **3/3 結束碼 0**。1,756 鍵、45 個來源檔、0 個檢出的硬編碼字串，兩語鍵與參數相符。3 個未見字面引用的 `ia.scope.*.hint`。轉換 2,183 模組，耗時 2.15 秒。暫存輸出目錄提示，主 JS 880.03 kB 超過 500 kB 警告值。 |
| 真實 FastAPI 路由、暫存 SQLite、合成紀錄 | 只監聽 `127.0.0.1` 的隨機連接埠，無外部憑證。**16 次 GET，12 次 200、3 次 404、1 次 409**。其中含預期應拒絕卻成功的讀取，詳見下文。已確認伺服器執行緒停止並清除暫存資料。 |
| 後端補測 | 4 組假驗證器案例、3 組規劃器對照和 1 組 VM 描述案例，均只處理合成資料。 |
| Chromium，所有請求攔截回放 | zh-TW 與 en，各測 360、390、430、1280 px。PoC 與 Report 共 **16 次頁面檢查、40 次開啟與 Escape 關閉**。含計畫、結果、鏈列、報告主機列與動作列，檢查語言切換和減少動態效果模式。0 個頁面例外，0 次偵測到頁面或視窗水平溢出。**8/8 組都顯示了刻意錯配的證據**。瀏覽器用現有 `dist`，主 JS、CSS 檔名含雜湊，與本次暫存建置相同。 |
| 未測範圍 | 沒有連線 Docker 或 Proxmox、部署、執行真實 payload 或執行實機 E2E。瀏覽器與本機 API 分開驗證。沒有修改原始碼、建立分支、提交或啟動其他 Agent。 |

以下位置均對應 `9d31648`。後端簡寫相對於 `apps/api/app/`，前端相對於 `apps/web/src/`。P0 為權限阻斷，P1 會誤導測試結論或證據歸屬，P2 為其餘可重現的正確性與文案問題，P3 為刪併建議。文末附實際執行指令。

## 2　矛盾與缺口

### P0　講師資料可由學員及未登入者讀取

**01　兩條新 GET 都缺少角色檢查。** `routers/poc.py:20,88–109`、`main.py:24–54`、`App.tsx:26–38,169–175`。前端只讓講師進工作流程。後端僅檢查來源位址與過濾特定旗標欄位。在允許的來源位址，**無指派的有效 student session** 取得 `s1` 的引文及日誌輸出，匿名請求也取得追溯與效果檔，四次均為 200。`poc/trace.py:149–152,175` 還直接送出包含驗證報告相對路徑和觀測內容的整筆 check。這次只確認合成資料可讀，未發現實際旗標或密碼外洩。兩條路由都應在查詢前套用既有 `require_user("instructor")`，只輸出必要欄位，對敏感回應停用快取。回歸須確認匿名 401、學員 403（含已指派）、講師可讀。

### P1　實測對象、證據及整鏈結果

**02　相同執行紀錄會隨目前計畫改變產品與引文。** `poc/trace.py:121–125,134–146,161–175`、`poc/runner/runner.py:69–95`、`poc/chain/evidence.py:200–216,242–252`。日誌提供主機代號，產品卻由現在的 `plan_targets` 補上。保留同一批、同一筆 web 紀錄，只把計畫從原產品改成 demo-api 替代品並更新引文。GET 的 `ran_against.target` 由 original 變成 substitute，引文 QA-A 變 QA-B。驗證狀態正確降為 PARTIAL，舊測試仍被冠上新產品。反向變更也會讓過去的替代測試看起來測到了原產品。應從該次綁定的 IR 和部署快照取得服務、版本、替代關係及引文。找不到快照就明示歷史資料未知，另列當前計畫。

**03　開啟視窗與讀檔可選到不同批次。** `poc/trace.py:135–139,185–188,201–228`、`lib/api.ts:418–421`、`pages/PocPage.tsx:204–211,271–277,452–461,750`。視窗持有 A 批摘要，讀檔只送動作與序號，又選一次最新批次。新增 B 批後，相同 URL 回 200 和 B 的不同 SHA-256。瀏覽器刻意回傳不相符的類別、序號或雜湊，8 組都在舊標籤下顯示 `QA-OTHER-JOB`。本頁的執行計數器管不到另一分頁。請用不可混用的 job、run、action、index 與摘要綁定兩次請求，前端同步檢查回應，切批時清除內容並提示重讀。結果卡也須核對批次。

**04　異常儲存紀錄會通過部分綁定檢查。** `poc/chain/validation.py:65–97`、`poc/chain/evidence.py:120–148,173–195`、`poc/trace.py:78–90,201–228`。以下是直接放入暫存資料庫的不一致資料，沒有證據顯示一般使用者可透過 HTTP 寫入這些紀錄。

- 無持久 job 時，選取邏輯只用日誌的 job 分組。在無動作的 s2 放入錯置的 s1 紀錄，從 s2 仍拿到 s1 效果檔（200）。必須核對 URL 情境、動作與日誌 context。缺少可靠的歸屬時拒絕。
- 額外的 `kind=log` 可跳過一般附件綁定。加入上一批 log 後，序號 2 回 200，大小與雜湊來自額外檔，文字取自本批主日誌。僅允許唯一對應 `logs_path` 的日誌。正常日誌回應是輸出節錄，雜湊屬於完整檔案，兩者應明確區分。
- 已封存的附件標示 `redacted=false`，結果列單獨改為 true 時仍回 200。綁定只比 kind、path、sha256。兩邊都要確認遮蔽。對照組兩邊均為 false 時回 409。
- **直接改動檔案未讀到內容。** `poc/chain/evidence.py:64–86` 仍限制路徑、大小並驗 SHA-256。實測有持久 job 的唯一一筆效果檔被改動，讀取回 404，`trace` 卻給 `poc=null`，畫面宣稱尚未測試。`poc/chain/validation.py:40–53,77–80` 會先濾掉損壞紀錄。`poc/test_trace.py:133–142,181–196` 的無 job 分支無法涵蓋此差異。應區分沒有執行、無法驗證及多筆歧義。

**05　可讀檔案被當成效果已證明。** `poc/trace.py:84–86`、`poc/chain/evidence.py:234–252`、`pages/PocPage.tsx:273–277`。用內容 QA-B 取代效果標記後重新封存，檔案雜湊正確，檢查結果 PARTIAL，`proves_effect=true`，畫面仍給綠色效果標記。`state_change` 交接收據也只看種類。應依該附件實際通過的 verifier 與標記判定，將可讀、單項效果與整鏈通過分開。未驗證時只留中性的檔案種類。

**06　已核對所有權、計畫可用和已送達混在一起。** `poc/runner/runner.py:298–309,331–346,382–385`、`poc/trace.py:105–113,121–125`、`pages/PocPage.tsx:177–187,229–249`、`components/Trace.tsx:24–32`。合成 BLOCKED 紀錄有 ownership，`tested=false`，仍有 `ran_against`。卡片寫「實測於」，視窗同時寫「未送達」。未執行的規劃列也沿用「靶場部署的是」。`traceability.py:33–43,60–71` 對 vm 無條件給 original，`iac/generator.py:567–578,590–609,848` 會給 deployable=false 並漏掉 VM 的 substitute_for。實測被拒的 guest 變成「原產品 vm-guest」。規劃、所有權核對、已送達分別標明，未部署或無法證實的產品不得宣稱已實測。`pages/ReportPage.tsx:92–99` 對未探測的 NOT_TESTED 也應依執行紀錄區別預定與實測目標。

**07　Report 能用單一假探測顯示完整攻擊鏈通過。** `validator/runner.py:931–946,968–970,993–1011`、`pages/ReportPage.tsx:14–17,165–175,220–239,246–253`。這是既有模組 8 彙總邏輯，新追溯沿用了同一套標籤。假探測一次 PASS，單動作無關係，以及兩個同技術動作有依賴但沒有任何交接收據，兩例都得到 `levels.full_chain=PASS`。後者同一個探測使兩動作都列為 reproduced。兩例模組 9 都回 `passes=false`。報告不應把路徑或動作彙總稱作已驗證的完整攻擊鏈。完整判定應引用同一批次既有的鏈結果，缺少就標未驗證。另見 `poc/chain/report.py:65–80`。

**08　探測 PASS 指到錯誤動作與引文。** `validator/runner.py:225–237,692–693,813–831,931–946,985–988`、`poc/trace.py:149–152`、`pages/ReportPage.tsx:101–104`。同主機先列 a1（T1046），再列 a2（T1190），假探測只匹配 a2。`attack-1` 和 `chain-1` 仍掛在 a1，a1 自身 NOT_TESTED，a2 PASS 卻只有彙總列。追溯會給 a1 的引文與通過次數。單一候選的 fallback 也未排除明確技術衝突。應用實際歸因決定探測連結，對共享路徑保留多方關係，無法確定就不代選第一筆。`validator/runner.py:852–864` 選用攻擊探測時仍把預期寫成無害服務，應依實際輸入產生。

**09　鏈列的 PASS、主機和產品可能與視窗相反。** `pages/PocPage.tsx:182–185,294–325,507–509,621–646,750,763–774,820–823`。使用既有 a2 單獨執行 fixture，a1 缺席。按鏈驗證前，結果卡與鏈步驟都顯示通過，追溯已是 BLOCKED。按後整鏈失敗、a2 封鎖，卡片仍綠。鏈列拿 IR 的 db 與計畫「原產品」，同一結果卡拿日誌的 web 與「替代靶標」。未取得鏈結果時不要把 raw PASS 當成鏈列判定。用相同批次的核驗狀態和實測目標，另標執行器原始回報。按時間排序每兩列都畫連線也容易暗示依賴，只有明示的關係才畫邊。兩種技術欄同時存在時，`pages/PocPage.tsx:318` 與 `poc/trace.py:177` 的優先順序相反，也應統一。

**10　歷史報告失去當次替代清單，且可能配上新情境。** `pages/ReportPage.tsx:81–84,101–103,172–177,243–244,262–272`、`components/VersionBasis.tsx:25–36,86–97`、`validator/runner.py:38–45,453–481,1055–1061`。被刪的 `fidelity.substitutes_used` 來自驗證當時。目前的 SubstituteCard 只列有 substitute_for 或特定改埠的主機。`validator/test_runner.py:22–32` 的普通 demo-api 就會列入前者、漏於後者。舊報告又沒有逐列 target。主機角色、服務版本、動作與引文都從今天的 IR 查，PoC 也以 action ID 直接接最新報告，未檢查快照，`validation_run_at` 沒顯示。保留一張以當次報告為準的清單，必要時標明目前計畫差異。缺快照時切勿把新引文當歷史來源。

### 已守住的判定界線

`poc/service.py:51–65,301–315`、`poc/chain/validation.py:128–164,209–255`、`poc/chain/evidence.py:219–252` 的規則沒有改動。時間先後不產生必要前置。完整鏈仍需連通、引用、正確順序、逐步核驗，以及同批次、可對上的產出與消耗收據。`poc/trace.py:138–140,173–174` 取逐動作核驗狀態，沒有回傳新整鏈判定。`pages/PocPage.tsx:646,670` 整鏈指標也仍檢查兩個布林值。上述 07、09 是報告來源和呈現問題，沒有觀察到模組 9 放寬通過條件。

### P2　對應關係、資料完整性和雙語呈現

| 編號與位置 | 觀察及建議 |
|---|---|
| 11　`poc/trace.py:134–136`、`poc/service.py:161–180`、`poc/store.py:142–155` | **GET 寫入資料**。第一次追溯前 `get_plan` 為空，追溯後已有計畫。之後每次重建並覆寫時間。兩次載入 IR 之間若有編輯，計畫與引文還會來自不同版本。把純計算與保存分開，從同一份 IR 讀取。回歸應確認讀前讀後資料列與時間完全相同。 |
| 12　`planner/topology.py:33–34,410–428`、`poc/service.py:68–83,227–243`、`poc/trace.py:161–169`、`validator/runner.py:187–195,987–988` | **主機、服務與目標各自解析**。實測 Web-01 被規劃為 web_01，PoC 回 unknown，驗證器也無法對應。第二例讀 nginx 卻因 CVE 優先選到停用的 svc-off，旁邊掛 nginx 原產品。第三例沒指定主機卻挑到第一個服務與原產品。沿用規劃器的唯一對應，排除停用及衝突項，無法唯一歸屬就留未知。不要以服務 id 或唯一主機猜成已測對象。 |
| 13　`validator/runner.py:771–784,805–807,839–847`、`pages/ReportPage.tsx:92–99,132` | **來源主機與替代標籤互斥**。測試中 `pg_isready` 在 db 內查 127.0.0.1，`service-liveness-2` 卻寫從 web 探測。`attack-2` 同時寫「教學替代」及 `target.kind=original`。改記實際探測位置。缺少適用探測不能推論為替代品。表格只標替代與未部署，使原產品與舊報告的未知無法分辨。英文、中文表格都測得 0 個 original 標記，點入 db 才可見。 |
| 14　`validator/runner.py:68–86,126–140,968–988`、`pages/ReportPage.tsx:88–113`、`packages/contracts/src/types.ts:275–293` | **報告追溯缺服務與直接證據**。只有主機及可選 port，沒有服務識別。動作彙總只回結論，未指出支撐哪一列的實際觀測。`observed` 在儲存前已被翻譯、改寫與遮蔽，標題卻叫「原始輸出」。顯示當次服務、協定、埠與實際支撐檢查。將已處理文字標為「已保存的觀測結果」，保留遮蔽。不要用報告自身的路徑充當佐證。 |
| 15　`pages/PocPage.tsx:78–85,221–243,259–264`、`components/Trace.tsx:24–33`、`poc/trace.py:43–58,118–125` | **預期和實測沒有分清**。測試內容來自當前策略與 expected_evidence。未測試時也會寫「執行 PoC」。實測服務、實際版本、替代來源和已回傳的 PoC 來源均未呈現，只有 IR 版本。結果區把含攻擊、路徑及動作彙總的全部 checks 稱為環境檢查，連結只到報告首頁。分開顯示預期、已知實測版本與選用依據，未知就標示。只對應該次紀錄，連至匹配檢查。 |
| 16　`poc/runner/runner.py:511–542`、`pages/PocPage.tsx:182–197,602–619,734–740` | 既有輪詢只提供動作和階段，前端把缺值轉成「未測、所有權未通過（封鎖）、信心 0%」。與已送達階段衝突。前置未滿足也會被讀成所有權失敗（`poc/runner/runner.py:396–412`）。等待完整紀錄再顯示結論，區分尚未核對與核對失敗。 |
| 17　`pages/PocPage.tsx:637–646,659–672,783–788`、`pages/ReportPage.tsx:15–20,222–232`、`validator/runner.py:884–914,993–1004` | **指標與計算範圍不同**。僅建計畫就把可做設定檢查的步驟列為部署「已重現」，漏洞數用原始 PASS。報告的環境卡統計連線、依賴和存活，判定卻只彙總 service_checks。隔離檢查在 other，不影響此彙總。假資料第一例存活 FAIL、環境 PASS。註明各指標的實際判準，明示任何隔離失敗，保留五項及三層各自的意義。 |
| 18　`pages/ReportPage.tsx:241`、`components/AttackReplay.tsx:40–45,63–70,81–96,140–145` | **既有，未在本輪修改**。任一行為 PASS 都能把驗證徽章貼到第一個目標。無動作的部署主機預設「已觸及」，連線由位置推定，正常動態模式會自動重播。減少動態模式有分支。第二輪前避免用這個徽章或線條當證據，依已核對的 host_ref 與實際路徑呈現，移除自動重播。 |

**雙語核對**

- `i18n/zh-TW.ts:1656–1702` 與 `i18n/en.ts:1657–1703` 的追溯鍵、變數及主要靶標警語對齊。缺鍵檢查無法發現 API 產生的系統句。英文視窗實見「db 服務執行狀態」「容器狀態為執行中」。`validator/runner.py:68–72,89–140,592–595,1061–1066` 先寫中文，`pages/ReportPage.tsx:25–26,58–74,80,266` 遇中文就跳過轉換。繁中視窗則直接顯示 `poc/service.py:109–155` 的英文預期、`poc/runner/runner.py:405` 的英文失敗原因。使用語系鍵及參數呈現系統句。原始引文、使用者文字及真正的輸出保留原文。
- `pages/ReportPage.tsx:19–20,106,134` 漏了 segmentation，繁中也原樣顯示英文字。`validator/runner.py:616–630` 還會產生 os_identity，`packages/contracts/schemas/validation-report.schema.json:38–45` 和 `packages/contracts/src/types.ts:275–293` 都未收錄。這是既有合約差異，未跑 VM。`poc/trace.py:218–223` 把英文 reason、cleanup 當展示標籤拼入文字。分開欄位後用 locale 命名。
- `i18n/zh-TW.ts:1548,1584,1599–1601`、`i18n/en.ts:1549,1585,1600–1602` 把缺效果證據一概寫成 FAIL，實際還有 PARTIAL、BLOCKED 和 NOT_TESTED。中文鏈說明將 session 寫成「連線」，同頁欄位用「工作階段」。`i18n/zh-TW.ts:1316,1605` 的「擬真度／保真度」對應同一英文 Fidelity。統一術語並保留狀態條件。
- `components/Trace.tsx:71–86,96–103`、`poc/trace.py:61–75`、`components/ui.tsx:46–51`。實測原引文及段落兩語一致，缺參照有提示。舊資料若僅有 `match_level`，兩種追溯轉換都漏掉原本共用元件支援的等級，可能退回布林值或未檢查。保留原等級，缺多筆時指出各自缺哪個引用。

## 3　P3　可刪除或合併的介面元素

行號均為本次提交。保留每個入口、一鍵追溯、各層獨立判定、五項指標、替代品限制、授權與停止確認。刪併前先區分不同時間或不同來源的事實。

| 頁面與位置 | 重複內容及處理 |
|---|---|
| PoC　`pages/PocPage.tsx:41–46,681,704,757,779,795`、`i18n/zh-TW.ts:1521,1547,1583,1605,1623`、`i18n/en.ts:1522,1548,1584,1606,1624` | 五個標題都有兩次序號，實測讀成 11、22 至 55。保留 Section 的序號，刪除兩語標題中的數字及分隔符。 |
| PoC　`pages/PocPage.tsx:678–681,704,725–727`、`i18n/zh-TW.ts:1512,1548,1557`、`i18n/en.ts:1513,1549,1558` | 頁首重述五區流程，隔離及自有目標限制又在同段重述。頁首留一句範圍，執行區只說證據與封鎖條件。保留執行前完整安全確認。 |
| PoC　`pages/PocPage.tsx:695,705,773–781,817` | 起始畫面兩次顯示無計畫，下方再列未驗鏈、無指標、無套件。保留第一區產生計畫的下一步及可用操作，省去其他不提供新資訊的空卡。 |
| PoC　`pages/PocPage.tsx:106–112,243`、`poc/service.py:109–114,131–135` | 無法執行的原因已在方式欄，預期證據又完整抄一次。方式欄留狀態，原因顯示一次，無適用證據時用空值。 |
| PoC　`pages/PocPage.tsx:101–113,707–722` | 複選卡重新列一次動作與 CVE。將勾選、全選合併到計畫表，執行區保留選取數、確認與停止。沒有可選項時明示沒有可執行的 PoC，避免把 config_check 全說成不可執行。 |
| PoC　`pages/PocPage.tsx:175–197,306–325,747–751,773–775` | 沒有鏈資料時，整組結果被重畫成有連線的第二份卡片。刪除 raw results 觸發的鏈列表，等鏈回應後顯示前置、交接與核驗差異，保留逐列入口。 |
| PoC　`pages/PocPage.tsx:765–767`、`poc/chain/validation.py:251–254` | objective_reached 與 passes 來自同一布林值。合併成整鏈判定一項，保留獨立的順序及交接證據。 |
| PoC　`pages/PocPage.tsx:366–373,779–788` | 五張指標下重複「通過／已重現／待驗證」，部分還會誤稱已重現。將分子意義放在各標題，移除固定 caption。五項保持分列。 |
| PoC　`pages/PocPage.tsx:795–812`、`i18n/zh-TW.ts:1624–1626`、`i18n/en.ts:1625–1627` | 匯出格式標籤與選單已說明可選內容。刪掉格式提示開頭的操作複述，保留可能改為完整套件的提醒。 |
| Report　`pages/ReportPage.tsx:193–202,210–214` | 未部署且沒報告時，警示、按鈕提示和空卡都要求先部署。留一次部署連結與原因，已有舊報告時留明確時效警語。 |
| Report　`pages/ReportPage.tsx:220–239,246–253` | 三張摘要和三張明細重複序號、標題、判定與空狀態。每層共用一個標題、判定及計數，下接可展開明細。警告只留尚缺哪項證據。 |
| Report　`pages/ReportPage.tsx:14–20,123–137,246–258` | 單一類別的行為層、鏈層每列重複相同類別。這兩區拿掉固定類別欄，保留多類別區的欄位。表格只留短觀測及狀態，完整內容由追溯提供。 |
| Report　`pages/ReportPage.tsx:130–131,102,280`、`validator/runner.py:985–986` | action 列標題已有動作名稱，下方及對話框又顯示同名「對應步驟」。同一動作只保留一處名稱。路徑與探測列仍需獨立的歸因。 |
| Report　`pages/ReportPage.tsx:148–155,193,262–271`、`validator/runner.py:1061–1066` | 保真度摘要重講三層規則，四組清單又列動作判定。留主機部署數及各組計數，讓計數篩選動作明細。零項時刪除「0」下的「無」。 |
| Report　`components/VersionBasis.tsx:19–21,57,75–79,109–110` | 版本依據的提示和常駐說明內容相同，替代選用說明也逐列重複。每列保留依據與重要差異，共通解釋移到一處。依第 10 項保留當時的替代資訊。 |
| Trace　`components/Trace.tsx:48–53,61–67`、`pages/PocPage.tsx:221,241` | 通用眉題「實際測了什麼」與「測試內容」重複。留動作名、判定與清楚的預期或實測標題，刪除眉題。 |
| Trace　`components/Trace.tsx:24–33,65–67`、`pages/PocPage.tsx:229–235` | 標籤和整句都在說原產品或替代品。計畫與實測一致時還重複整句。保留一次標籤、產品、版本及限制，僅在有證據證明兩者相同時合併成一行。 |
| Trace　`pages/PocPage.tsx:231–235,246–258,268–281` | 未測或歧義原因顯示兩次，再補一個「沒有佐證」。實測兩語均重複。只在結果區說一次原因，無可選紀錄時隱藏空白實測與證據區。 |
| Trace　`pages/PocPage.tsx:249–255,273–277`、`poc/trace.py:218–223` | 「已送達」與階段點重複，「漏洞效果」旁又有「攻擊效果佐證」，失敗原因也可能再拼入日誌。保留可讀的送達狀態及唯一原因，階段提供無障礙狀態。移除按種類重複的綠色標籤，保留原始紀錄可查。 |
| Trace　`pages/ReportPage.tsx:89,105–113,135–137` | 同一觀測可能出現在表格、翻譯結果、提示和完整輸出。保留表格短摘要。視窗內相同內容只顯示一次，翻譯確有差異時再提供可展開的已保存文字。 |

## 4　ARTEX 來源核對與複驗條件

檢查 `git diff e452e6a..9d31648` 的新增檔、匯入、清單及相依性，沒有引入 ARTEX 套件、子模組、供應商目錄或修改鎖檔。另從 [ARTEX 指定版本](https://github.com/BaaRai/ARTEX/tree/5f949de9b40e45f94ffe18f9e902c74b89614d58) 串流讀取封存檔，在記憶體比對，未展開或存入專案。3,044 個一般檔案中掃描 2,862 個程式與配置檔。`apps`、`packages` 新增區塊共 15,221 個相異的連續 32 token 片段，每段至少六種識別字，**0 個重合**。靜態檢閱也未見移植跡象。短片段、改名或改寫不一定能被此方法檢出，這是相似度檢查，無法證明所有程式的來源。

建議 Lead 先以第 01–10 項作為複驗案例，尤其是未指派學員、切換批次、編輯 IR、舊報告、單次探測對多個動作、前置缺失及檔案損壞。兩個頁面的同一筆狀態、引文、產品與證據都能互相核對後，再接圖形頁。

## 附錄　可重現的指令

每段由工作樹根目錄獨立執行。測試、SQLite、建置和瀏覽器只使用暫存資料與假回應。假探測的 PASS 專門用來檢查彙總邏輯，不代表實測成功。下列為產出上方數字的完整指令。

<details>
<summary>完整 pytest 與兩個排除項目</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
import os, subprocess, tempfile, pytest
tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, TMPDIR=tmp.name, CR_DATA_DIR=tmp.name+'/data')
real = subprocess.run
def offline(argv, *a, **kw):
    if isinstance(argv, (list,tuple)) and os.path.basename(argv[0]) == 'docker':
        return subprocess.CompletedProcess(argv, 127, '', 'Docker disabled for review')
    return real(argv, *a, **kw)
subprocess.run = offline
f = 'apps/api/app/deploy/test_local_compose_integration.py::'
raise SystemExit(pytest.main(['-q','-rs','-p','no:cacheprovider',
    '--deselect='+f+'LocalComposeIntegrationTests::test_two_container_up_status_validate_down',
    '--deselect='+f+'HostIsolationIntegrationTests::test_container_on_generated_lab_network_cannot_reach_a_host_service']))
PY
```

</details>

<details>
<summary>TypeScript、i18n 與暫存 Vite 建置</summary>

```bash
cd apps/web
export PATH="$HOME/.nvm/versions/node/v22.23.3/bin:$PATH"
python3 - <<'PY'
import os, subprocess, tempfile
with tempfile.TemporaryDirectory() as d:
    os.environ.update(npm_config_cache=d+'/npm',CR_VITE_CACHE_DIR=d+'/cache')
    for cmd in ['npm run typecheck','npm run i18n:check','node_modules/.bin/vite build --outDir '+d+'/dist']:
        print(cmd, flush=True)
        print('exit',subprocess.call(cmd.split()), flush=True)
PY
```

</details>

<details>
<summary>16 次本機 GET，真實路由、合成紀錄、假部署歷程</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts python -B - <<'PY'
import os, tempfile, socket, threading, time, httpx, uvicorn, collections
from unittest.mock import patch
d=tempfile.TemporaryDirectory()
os.environ.update(CR_DATA_DIR=d.name, HOME=d.name, CR_ALLOWED_CIDRS='127.0.0.1/32')
from app import config, store, store_auth as auth
from app.main import app
from app.poc import store as ps
from app.poc.chain.test_chain import ArtifactFixture
from app.poc.runner.payloads import STRUTS_S2045_PROOF_ID as proof
f=ArtifactFixture()
f.root,f.logs=config.DATA_DIR,{}
component='vuln-struts2-s2-045'
f.ir=store.create(dict(id='s1',actions=[dict(id='a1',name='QA Struts',attack_technique='T1190',
    target_host_ref='web',evidence_refs=['q'])],relations=[],evidence=[dict(id='q',quote='QA-A')],
    hosts=[dict(id='web')],services=[dict(id='svc',host_ref='web',name='Struts',catalogue_component=component)],
    environment_plan=dict(hosts=[dict(id='web',role='web',image_hint=component,component_mode='real',
        networks=['n'],services=[dict(name='http',port=8080,protocol='tcp')])],networks=[dict(id='n',internal=True)])))
sid=auth.create_user('qa','temporary-only','student')['id']
student={'Authorization':'Bearer '+auth.create_session(sid)['token']}
assert not auth.list_assignments(sid)
def seed(n,kind='ok'):
    job=str(n)*32
    ps.create_job(job,'s1','execute')
    r=f.run_result('a1',job=job,proof_id=proof,status='BLOCKED' if kind=='early' else 'PASS')
    e=r['evidence']
    if kind=='marker': e[0]=f.artifact((f.root/r['logs_path']).parent.relative_to(f.root),'effect.txt',b'QA-B')
    if kind=='early': r['stages']=dict.fromkeys(r['stages'],False)
    if kind in ('redaction','flag'): e[0]['redacted']=False
    f.seal(r)
    if kind=='flag': r['evidence'][0]['redacted']=True
    if kind=='extra': r['evidence'].append(old['evidence'][1])
    ps.save_run('s1',r)
    ps.set_job_state(job,'done')
    return r
old=seed(1)
sock=socket.socket()
sock.bind(('127.0.0.1',0))
srv=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',log_level='error'))
th=threading.Thread(target=srv.run,kwargs={'sockets':[sock]},daemon=True)
th.start()
t='/api/poc/s1/trace'
e=t+'/evidence?action_id=a1&index='
counts=collections.Counter()
def get(url=t,headers=None):
    r=c.get(url,headers=headers)
    counts[r.status_code]+=1
    print(url, 'student' if headers else 'anon',r.status_code)
    return r.json()
def step():
    s=get()['steps'][0]
    p=s['poc'] or {}
    print(s['quotes'][0]['quote'],s['target']['kind'],p.get('status'),p.get('ran_against'),p.get('tested'),[x['proves_effect'] for x in p.get('evidence',[])])
    return p
try:
    while not srv.started and th.is_alive(): time.sleep(.02)
    with patch('app.deploy.manager._lifecycle_records',return_value=[dict(action='up',state='running',id=7,details={})]), httpx.Client(base_url='http://127.0.0.1:'+str(sock.getsockname()[1])) as c:
        assert ps.get_plan('s1') is None
        a=step()
        print('GET saved plan',bool(ps.get_plan('s1')))
        print('anonymous hash',get(e+'0')['sha256']==a['evidence'][0]['sha256'])
        print('student quote',get(t,student)['steps'][0]['quotes'][0]['quote'])
        print('student output',bool(get(e+'1',student)['text']))
        get(e+'9')
        get('/api/poc/missing/trace')
        store.create(dict(id='s2',actions=[],relations=[]))
        ps.save_run('s2',old)
        print('foreign row, no job',get(e.replace('/s1/','/s2/')+'0').get('sha256')==a['evidence'][0]['sha256'])
        f.ir['environment_plan']['hosts'][0].update(image_hint='demo-api',component_mode='substitute',substitute_for='Struts')
        f.ir['evidence'][0]['quote']='QA-B'
        f.ir=store.update('s1',f.ir,bump_version=True)
        step()
        seed(2,'marker')
        print('new hash differs',get(e+'0')['sha256']!=a['evidence'][0]['sha256'])
        step()
        seed(3,'redaction')
        get(e+'0')
        seed(4,'flag')
        get(e+'0')
        seed(5,'early')
        step()
        seed(6,'extra')
        extra=get(e+'2')
        print('foreign digest and local output',extra.get('sha256')==old['evidence'][1]['sha256'],bool(extra.get('text')))
        r=seed(7)
        (f.root/r['evidence'][0]['path']).write_bytes(b'changed')
        print('tampered',step(),get(e+'0'))
finally:
    srv.should_exit=True
    th.join(5)
    print('stopped',not th.is_alive(),counts)
    d.cleanup()
PY
```

</details>

<details>
<summary>模組 8 歸因、來源與整鏈彙總，所有傳輸和探測均為假回應</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts python -B - <<'PY'
from copy import deepcopy
import os,tempfile
from unittest.mock import patch
d=tempfile.TemporaryDirectory()
os.environ.update(CR_DATA_DIR=d.name,HOME=d.name)
from app.validator.test_runner import IR, runner as v, _compose_ps_result
from app.poc.chain.validation import validate_chain
from app.poc import trace
def fake(ir):
    with patch.object(v.store,'get',return_value=ir), patch.object(v,'get_generated',return_value={}), \
         patch.object(v.manager,'compose_ps_result',return_value=_compose_ps_result()), \
         patch.object(v.manager,'vulnerable_hosts',return_value=[]), \
         patch.object(v.manager,'probe_in_service',return_value=dict(returncode=0,stdout='CONNECTED')), \
         patch.object(v.manager,'exec_in_service',return_value=dict(returncode=0,stdout='python-runtime-ok accepting connections 16.16')) as ex, \
         patch.object(v,'_attack_isolation_ok',return_value=(True,'QA fake')), \
         patch.object(v,'_ATTACK_PROBES',{'vuln-struts2-s2-045':lambda *a:('PASS','QA','fake observation',True)}):
        r=v.run(ir['id'])
        print('levels',r['levels'],'reproduced',r['fidelity']['reproduced'])
        for c in r['checks']:
            if c['category'] in ['behavior','chain'] or c['id'].startswith('service-liveness'):
                print(c['id'],c.get('action_ref'),c.get('source_host_ref'),c.get('host_ref'),c.get('target',{}).get('kind'),c['status'],c['name'])
        print('local check',[(a.args[1],a.args[2][:3]) for a in ex.call_args_list if 'pg_isready' in a.args[2]])
        tr=trace.build_trace(ir['id'])
        print('trace',[(s['action_id'],[c['id'] for c in s['checks']]) for s in tr['steps']])
        print('m9 chain',validate_chain(ir['id'],ir,{'items':[]},[])['passes'])
ir=deepcopy(IR)
p=ir['environment_plan']
p.pop('verify_blocked')
p['connections'].append(dict(from_host='web',to_host='db',port=5432,protocol='tcp',reason='a2'))
fake(ir)
p['connections'].pop()
p['hosts'][1].update(image_hint='vuln-struts2-s2-045',component_mode='real')
ir['actions']=[dict(id='a1',name='QA-one',target_host_ref='web',attack_technique='T1190')]
fake(ir)
p['connections'][0]['reason']='a1 a2'
ir['actions'].append(dict(id='a2',name='QA-two',target_host_ref='web',attack_technique='T1190'))
ir['relations']=[dict(kind='dependency',from_action='a1',to_action='a2')]
fake(ir)
ir['actions'][0]['attack_technique']='T1046'
fake(ir)
PY
```

</details>

<details>
<summary>主機正規化、停用服務、未指派主機和 VM 狀態</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts python -B - <<'PY'
import tempfile,os
tmp=tempfile.TemporaryDirectory()
os.environ.update(CR_DATA_DIR=tmp.name,HOME=tmp.name)
from app import store
from app.planner.topology import build_environment_plan
from app.poc import trace
from app.traceability import plan_targets
from app.validator.runner import _host_ref_eq
for key,hid in enumerate(['Web-01','web','web']):
    ir=dict(id='qa'+str(key),hosts=[dict(id=hid,role='server')],relations=[],
            services=[dict(id='svc-web',name='nginx',host_ref=hid,catalogue_component='oss-nginx',port=80)],
            actions=[dict(id='a1',name='Read nginx',target_host_ref=hid)])
    if key==1:
        ir['services'].append(dict(id='svc-off',name='disabled',host_ref=hid,cve=['QA'],lab_enabled=False))
    if key==2: ir['actions'][0].pop('target_host_ref')
    p=ir['environment_plan']=build_environment_plan(ir)
    store.create(ir)
    s=trace.build_trace(ir['id'])['steps'][0]
    print(hid, [(h['id'],h.get('image_hint'),_host_ref_eq(hid,h['id'])) for h in p['hosts']],s['host'],s['service'],s['target'])
from app.iac.generator import inspect_plan
p=dict(hosts=[dict(id='guest',role='server',runtime='vm',networks=['int'],substitute_for='QA')],networks=[dict(id='int',internal=True)])
print(inspect_plan(p,'qa')[1]['components'],plan_targets({'environment_plan':p},'qa'))
PY
```

</details>

<details>
<summary>Playwright Chromium，攔截全部請求，讀取現有 dist</summary>

```bash
cd apps/web
export PATH="$HOME/.nvm/versions/node/v22.23.3/bin:$PATH"
node <<'JS'
const {chromium}=require('playwright'),{execFileSync}=require('node:child_process')
const user={username:'QA',role:'instructor',id:1}
const {ir,plan,trace,runs,report,chain}=JSON.parse(execFileSync(process.env.HOME+'/cr-project/.venv/bin/python',['-B','-c',`
import os,tempfile,json
tmp=tempfile.TemporaryDirectory()
os.environ['CR_DATA_DIR']=tmp.name
from app.validator.test_runner import ValidationRunnerTests
from app.poc.test_trace import TraceTests, trace
v=ValidationRunnerTests()
r=v._run_report()
f=TraceTests()
f.setUp()
f.ir.update(id='s1',name='QA')
r['scenario_id']='s1'
f.report=r
f.runs=[f.run_result('a2')]
print(json.dumps(dict(ir=f.ir,plan=f.plan,trace=trace.build_trace('s1'),runs=f.runs,report=r,chain=f.validate(f.runs))))
f.doCleanups()
v.doCleanups()
`],{env:{PATH:'/usr/bin:/bin',PYTHONPATH:'../api:../../packages/contracts'}}))
;(async()=>{
const browser=await chromium.launch({headless:true})
try {
let views=0,dialogs=0,errors=0,overflow=0,wrong=0
for (const lang of ['zh-TW','en']) for(const width of [360,390,430,1280]){
 const p=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'})
 p.setDefaultTimeout(4000)
 p.on('pageerror',err=>{console.log(err.message);errors++})
 p.on('dialog',d=>d.accept())
 await p.addInitScript(({lang,user})=>Object.assign(localStorage,{'cr.locale':lang,'cr.auth.user':JSON.stringify(user),'cr.auth.token':'qa','cr.scenario':'s1'}),{lang,user})
 await p.route('**/*',route=>{
  const path=new URL(route.request().url()).pathname
  if(path.startsWith('/api/')){
   const data={'/api/auth/me':user,'/api/scenario/s1':ir,'/api/deploy/s1/status':{state:'running'},'/api/validate/s1/report':report,'/api/poc/s1/plan':plan,'/api/poc/s1/execute':runs,'/api/poc/s1/chain':chain,'/api/poc/s1/trace':trace,'/api/poc/s1/trace/evidence':{action_id:'a2',index:0,kind:'log',sha256:'b'.repeat(64),text:'QA-OTHER-JOB'}}
   return route.fulfill({json:data[path]||{}})
  }
  return route.fulfill({path:path.startsWith('/assets/')?'dist'+path:'dist/index.html'})
 })
 const open=p.getByTestId('trace-open'),dlg=p.getByTestId('trace-dialog')
 async function inspect(n,label){
  await open.nth(n).click()
  await dlg.waitFor()
  if(label==='result'){
   await dlg.getByText('QA-OTHER-JOB').first().waitFor()
   if((await dlg.innerText()).includes('QA-OTHER-JOB')) wrong++
  }
  dialogs++
  const ov=await p.evaluate(()=>[...document.querySelectorAll('html, main, .page,dialog')].filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>e.tagName+':'+(e.scrollWidth-e.clientWidth)))
  if(ov.length) {overflow++;console.log(lang,width,label,ov)}
  if(width===360 && (label==='result'||label==='plan'||label==='report'))console.log(lang,label,(await dlg.innerText()).replace(/\s+/g,' '))
  await p.keyboard.press('Escape')
  await dlg.waitFor({state:'detached'})
 }
 await p.goto('http://127.0.0.1/poc')
 await p.locator('.page button.primary').first().click()
 await inspect(0,'plan')
 if(width===360) console.log(lang,'titles',await p.locator('.page .card-head').allTextContents())
 await p.locator('.page button.primary:not(:disabled)').first().click()
 await open.nth(4).waitFor()
 await inspect(2,'result')
 if(width===360) console.log('prechain pills',await p.locator('.page .pill').allTextContents())
 await p.locator('.page > .card.flush').nth(2).locator('button.primary').click()
 await p.waitForFunction(()=>document.querySelectorAll('.page .pill').length>=4)
 await inspect(4,'chain')
 if(width===360) console.log('postchain pills',await p.locator('.page .pill').allTextContents())
 views++
 await p.goto('http://127.0.0.1/report')
 await open.first().waitFor()
 if(width===360) console.log(lang,'table tags original/sub',await p.getByTestId('trace-target-original').count(),await p.getByTestId('trace-target-substitute').count(), 'sub cards',await p.getByTestId('substitute-card').count())
 await inspect(2,'report')
 await inspect(-3,'action')
 await p.locator('button.lang-switch:visible').first().click()
 await p.waitForFunction(l=>document.documentElement.lang!==l,lang)
 views++
 await p.close()
}
console.log({views,dialogs,overflow,errors,wrong})
}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
JS
```

</details>

<details>
<summary>GitHub 指定版本的唯讀片段比對</summary>

```bash
python3 -B - <<'PY'
import collections, re, subprocess, tarfile, urllib.request, pathlib
rev='5f949de9b40e45f94ffe18f9e902c74b89614d58'
url=f'https://codeload.github.com/BaaRai/ARTEX/tar.gz/{rev}'
diff=subprocess.check_output(['git','diff','-U0','e452e6a..9d31648','--','apps','packages']).decode()
pattern=re.compile(r'\w+|[^\w\s]')
N=32
def windows(s):
    tokens=pattern.findall(s)
    for i in range(len(tokens)-N+1):
        yield tuple(tokens[i:i+N])
added={}
for hunk in diff.split('diff --git ')[1:]:
    file=hunk.splitlines()[0].split()[-1][2:]
    for block in hunk.split('\n@@ ')[1:]:
        lines='\n'.join(l[1:] for l in block.splitlines() if l.startswith('+'))
        for w in windows(lines):
            if len({t for t in w if t.isidentifier()})>=6: added[w]=file
print('diff windows:',len(added))
hits=collections.Counter()
count=files=0
with urllib.request.urlopen(url,timeout=30) as r,tarfile.open(fileobj=r,mode='r|gz') as tar:
    for f in tar:
        if not f.isfile():continue
        files+=1
        if pathlib.PurePath(f.name).suffix.lower() not in '.go .tsx .ts .js .jsx .py .css .json .mjs .html .sql .rs .scss .cjs .yaml .yml .sh'.split():continue
        count+=1
        for w in windows(tar.extractfile(f).read().decode('utf8','ignore')):
            if w in added:hits[(added[w],f.name)]+=1
print('regular files',files,'selected files',count,'hits',sum(hits.values()),hits.most_common(10))
PY
```

</details>
