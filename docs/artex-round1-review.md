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

## 複審 8525f8d

**結論　fix first（先修正，再進第二輪）**　審查 `agent/artex-ux` 的 `9d31648..8525f8d`，共 23 檔。對照 [需求簡報](artex-reference-brief.md)、[差距分析](artex-gap-analysis.md) 與 [逐項修正表](artex-round1-fixes.md)。以下行號對應 `8525f8d28b9598b04ff5ed1361e0c2d51640cfde`。後端位置以 `apps/api/app/` 為根，前端以 `apps/web/src/` 為根。括號內的編號對應修正表。

| 複驗重點 | 判定 |
|---|---|
| 講師限定與唯讀（01、11） | 兩條新路由的角色檢查通過，GET 不再儲存計畫。**同一份引文及輸出仍可從其他路由讀到**。首次讀取仍會初始化 SQLite。 |
| 執行、靶標、引文、佐證（02–06、08–10、12–16、18） | 正常換批、變更計畫、錯誤雜湊和舊日誌已改善。結果卡仍能連到另一批，歧義紀錄仍能取檔。報告有歸錯步驟、主機及原產品的反例。 |
| 整鏈判定（07、17） | **新產生的模組 8 報告通過核心規則複驗**。既有模組 9 的前置、順序、交接及證據規則都生效。舊版 PASS、跨頁時點和說明文字仍有誤導風險。 |
| 刪併 | 20 項都有改動。下表逐項核對，手機選取、歷史階段與動作證據需補回或澄清。 |

### 系統是否仍能運作

**可啟動、可建置，離線測試全數通過。** 這些測試未涵蓋下列所有跨頁及權限反例。每組計數取最後一輪完整指令的結果，不累計開發檢查案例時的試跑。

| 實際檢查 | 結果 |
|---|---|
| `git diff --check 9d31648..8525f8d`、`git rev-parse HEAD`、`git status --short --branch` | 差異檢查通過，審查前工作樹乾淨，分支、提交正確。 |
| 完整 pytest，使用假回應，僅排除兩項真實 Docker 整合測試 | **1,444 passed，0 failed，8 skipped，2 deselected，160 subtests passed**，126.03 秒。7 項 Docker、1 項 Proxmox 自動跳過。2 個 `jsonschema.RefResolver` 棄用警告。 |
| `npm run typecheck`（`tsc --noEmit`）、`npm run i18n:check`、Vite 5.4.6 暫存建置 | **3/3 成功**。1,794 鍵、45 來源檔、0 筆檢出的硬編碼，鍵和參數對齊，3 個 `ia.scope.*.hint` 無字面引用。2,183 模組，2.21 秒，主 JS 887.32 kB 超過 500 kB 警告值。 |
| FastAPI 與 SQLite，`127.0.0.1` 隨機連接埠，暫存 `CR_DATA_DIR` | **35 次 GET**，200 × 23、401 × 2、403 × 4、404 × 1、409 × 5。兩次本機測試均確認執行緒已停止，暫存目錄已清除。以下區分預期和非預期的 200。 |
| 離線交叉比對 | 模組 8 實際彙總與模組 9 實際驗鏈共 **12 例**，另比對其中 7 例的 PoC 報告。3 組主機／服務映射及 1 組 VM。另檢查封存紀錄矛盾、結果列變動及預設替代品。探測、執行紀錄、交接收據與部署歷程均為合成資料。 |
| Chromium 攔截全部請求，zh-TW、en 各測 360、390、430、1280 px | **16 次頁面檢查、40 次開啟與 Escape 關閉**，含 PoC 計畫、結果、鏈列與 Report 探針、動作。使用減少動態效果模式，每組驗證切換語言。0 頁面例外，0 次偵測到頁面或對話框水平溢出。錯雜湊回應內容顯示 0/2。現有 `dist` 的 JS、CSS 檔名雜湊和暫存建置相符。 |
| 邊界 | 瀏覽器回放與本機 API 分開測試。未連線 Docker 或 Proxmox，未使用外部憑證，未部署或執行真實 payload，未跑實機 E2E。未派工、改原始碼或提交。 |

### P0　其他回應仍可讀取講師限定資料（01）

`routers/poc.py:88–122` 的兩條 Trace GET 已各自通過四種身分測試，成功回應均為 `Cache-Control: no-store`。但 `App.tsx:26–38,169–175,207–215` 的講師工作流程限制沒有涵蓋所有回傳相同資料的 API。下表是同一份暫存資料，學生有無指派分開實測。

| GET 路由 | 匿名 | 未指派學生 | 已指派學生 | 講師 | 200 回應實際內容 |
|---|---:|---:|---:|---:|---|
| `/api/poc/s1/trace` | 401 | 403 | 403 | 200 | 引文 QA-A、紀錄 |
| `/api/poc/s1/trace/evidence`，有效識別與雜湊 | 401 | 403 | 403 | 200 | 日誌輸出 QA-OUTPUT |
| `/api/poc/s1/execute/status` | **200** | **200** | **200** | 200 | QA-A、QA-OUTPUT、佐證相對路徑 |
| `/api/validate/s1/report` | **200** | **200** | **200** | 200 | QA-A、保存的觀測 |
| `/api/poc/s1/report` | **200** | **200** | **200** | 200 | 保存的觀測、佐證相對路徑 |

- `routers/poc.py:59–62`、`poc/runner/runner.py:97–107,533–556`。狀態路由把整份日誌序列化後取末 4,000 字元作 `logs_tail`。新增的快照也進了這段。前端輪詢只用工作狀態和階段（`pages/PocPage.tsx:575–591,686–687`）。刪掉輪詢回應中不需要的日誌欄位。
- `routers/validate.py:18–44`、`validator/runner.py:1109–1113,1148–1155` 直接回報告，現在包含每個動作的原文。`routers/poc.py:79–85`、`poc/chain/report.py:82–117` 還會帶出檢查、路徑和批次資訊。這些路由原有的權限缺口擴大了新增資料的可見範圍。三個相鄰 GET 均未送 `no-store`。應在伺服器共用講師限制，若學生流程需要摘要就明列可回傳欄位，同步核對回完整報告的驗證 POST。回歸測試應涵蓋表中全部身分和回應內容。本輪只讀合成紀錄，未對本機伺服器送出 POST，也沒有證據顯示真實使用者資料已外洩。

### P1　執行與證據仍有錯配

**A　結果卡會開到另一批的 PASS（03、09）。** `pages/PocPage.tsx:194–196,209–231,495–503,515–522,747,810–814` 的 `pocOf` 只比開始及結束時間，追溯按鈕甚至只要有相同動作就顯示。兩語 Chromium 回放都重現下列情形。

- 390 px，A 批結果為 BLOCKED，B 批同動作時間不同。卡片有標「執行器回報」，按進去卻直接顯示 B 批 PASS、QA-B 和 B 的佐證。**即使時間不同也會發生**。讀檔核對的是 B，因此檔案檢查本身能通過。
- 360 px，刻意令兩批起訖時間相同，A 批退出碼 1、漏洞效果未達，卡片卻直接採用 B 的 PASS。這是合成碰撞，實際時間含微秒。`pages/PocPage.tsx:348–371` 的鏈列也把一份鏈判定和另一次抓到的最新主機合併。頁面內計數無法辨識別的分頁啟動的工作。
- 先用結果中已有的日誌雜湊對應追溯的唯一日誌，再允許顯示其判定與入口。鏈列也要能核對同批身分。缺少對應時提示重讀，禁止把「最新」當成該筆結果。保留原始執行器狀態及標籤。

**B　未選定執行仍能讀到檔案（03、04）。** `poc/chain/validation.py:40–53,77–80` 的索引保留末筆並另標歧義。`poc/trace.py:54–65,122–131,218–228` 在摘要拒用歧義列，讀檔只查 `sel.runs`。同一工作兩次 a1，摘要為 `ambiguous/BLOCKED`，講師帶第一筆身分得到 409，帶末筆正確身分和雜湊卻取得 **200**。檔案雜湊有效，但沒有唯一獲選的紀錄。讓兩個 GET 共用同一選取結果，兩筆都拒絕讀取。`poc/test_trace.py:312–317` 目前只斷言摘要。

**C　日誌內的靶標可互相矛盾，服務也可能被換掉（02、04、06、12、15）。**

- `poc/runner/runner.py:69–88,97–107,309–321`、`poc/chain/evidence.py:143–179,240–251`、`poc/trace.py:131–159`。刻意封存一筆內部矛盾的測試日誌，所有權記錄為 web，快照卻是 db／原產品 PostgreSQL，服務仍是 web 的 Struts。追溯照樣給出已測、PASS 及已核驗效果。只改結果列的 delivered 也可讓同一日誌顯示未送達，判定降為 PARTIAL。雜湊能檢查檔案，無法保證欄位彼此一致。這是儲存層反例，未證明能由一般 HTTP 操作產生。封存時保留階段與實際服務，讀取時比對已核對的部署主機和快照，矛盾時顯示無法核對。
- `poc/service.py:68–104,228–244,291–300`、`traceability.py:93–134,154–169`。規劃器產生 `web_01`，Trace 正確找到它，但 `_compose_service_ref` 對 `Web-01` 回傳 `svc-web`。另一例計畫先挑有 CVE 且停用的 `svc-off`，Trace 卻補成另一個啟用的 nginx。未指派主機時，計畫仍挑服務且對應 web，Trace 正確留空。這是計畫與送出前解析的差異，未實際送出請求。應在計畫、執行與追溯共用主機與服務解析，指定服務失效時保留衝突，不得改指另一項。

**D　模組 8 把別的步驟引文掛在 PASS 探針上（08、14）。** `validator/runner.py:105–109,255–267,722–725,886,974–996,1043–1046`、`pages/ReportPage.tsx:90–98,114–120,134–141,159–168`。同主機 a1 是 T1046 並引用 QA-A，a2 是 T1190 且無引用。探針只重現 a2，卻同時回 `action_ref=a2`、`action_refs=[a1,a2]`。前端優先取複數，兩語都說「不屬於其中任何一個」並列出 a1 的 QA-A。這也違反 `packages/contracts/schemas/validation-report.schema.json:50–52` 對互斥欄位的說明。唯一命中時清掉複數，區分共用連線與個別探針，`supported_by` 也要標明間接支援。加入互斥與實際顯示引文的斷言。

**E　替代品 PASS 被寫成原產品實測（06、10、13、15）。** `validator/runner.py:483–508,849–864,1018–1020,1078–1089,1093–1096`、`pages/ReportPage.tsx:108–112,129–132,297–319`。在可執行假探針的映像上設定 `substitute_for`，報告的靶標正確為 `substitute`，差異欄也說無法重現原軟體，動作卻列入「已重現」且寫出 `against the real target`。整鏈仍為 PARTIAL。另在未記錄原產品的 demo 案例，舊回退邏輯使原產品、替代品兩欄都顯示 demo-api。探針觀測應保留並限定於該替代品，原產品未知時留空或明示未知，避免替代品計入原產品重現數。

**F　圖和版本仍取今日情境（10、18）。** `pages/ReportPage.tsx:223–225,257–259,303–321`、`components/AttackReplay.tsx:28–46,64–80,92–100,137–143`、`components/VersionBasis.tsx:25–44`。舊報告 a2 在 web 重現，現在 a2 改指 db，回放在兩語都把 database 標成已重現、web 標成未測試。版本卡也讀今日服務。替代變更警語只比主機清單，舊清單空白或相同主機更換產品都能漏掉。移除徽章、只畫宣告路徑和停止自動循環已生效，但固定的「送出 exploit」「橫向移動」字幕仍不看觀測（`i18n/zh-TW.ts:1289–1293`、`i18n/en.ts:1290–1294`）。請用報告快照呈現狀態，缺歷史拓樸或版本時清楚標示今日計畫，避免疊加舊結果。

### P1　新整鏈判定正確，舊 PASS 仍會被當成新結論（07、17）

**保留這項行為變更。** `validator/runner.py:84–95,1051–1076,1126–1131` 先彙總環境、行為、宣告路徑及每個動作。只有原本會得到 PASS 時，才呼叫既有 `validate_chain`，要求 `passes` 和 `objective_reached` 均為真，異常也不放行。`poc/chain/validation.py:128–166,201–254` 仍核對必要前置、引用、順序、同批交接與證據。既有規則仍區分時間先後與必要依賴。`pages/PocPage.tsx:645–681,759–768` 也沒有把單步比率升格為整鏈通過。

額外驗證使用真的模組 8 彙總、真的模組 9 驗鏈與測試專用驗證器，未替換 `_module9_chain_passes`。12 例中 1 例 PASS、11 例 PARTIAL，其中 9 例觸發上限。

| 情形 | 模組 9 驗鏈 | 模組 8 `full_chain` | 重點 |
|---|---|---|---|
| 單步、替代靶標、另有隔離失敗，各 1 例 | 否 | PARTIAL × 3 | 探針 PASS 無法單獨通過。 |
| 同一探針匹配兩步、兩步僅一項技術匹配 | 否 | PARTIAL × 2 | 已重現清單分別為空及只含 a2，彙總先降級。 |
| 缺 a1、缺交接收據、順序反轉、效果檔被改、同時間有損壞舊列、最新工作空白 | 否 | PARTIAL × 6 | 缺前置時 a2 為 BLOCKED。缺交接和逆序時兩步各自 PASS，整鏈均未通過。相同時間的損壞列依既有歧義規則保守封鎖。 |
| 兩步各有探針、明示依賴、正確順序、可核對的產生與消耗收據、同批有效效果檔 | 是 | PASS × 1 | 正向對照。只代表判定程式能接受完整合成證據。 |

**G　舊報告仍宣稱整鏈通過。** `validator/runner.py:38–45` 直接回既存 JSON。`pages/ReportPage.tsx:193–208,262–279`、`lib/scenario.tsx:35–43`、`lib/stages.ts:30–36` 直接讀 `levels`。依初審實際觀測的單探針 PASS 建立無 `steps`、無 `full_chain_capped` 的舊格式回放，兩語均在新的「路徑與整鏈」標題下顯示「通過」，旁邊又說必須通過 PoC 驗鏈。導覽也會把三個 PASS 顯示成三層全過。保留歷史原值，另標舊判準、整鏈未核驗，要求重跑後再使用新標示。新報告應記錄判準版本及採信的工作與核驗時點，讓讀者能找到當次證據。

**跨頁和論文用語。** 依委託提供的海報主張「探針觀測到技術」，`behavior_repro` 或逐探針結果仍能支持這種限定說法。整鏈多一層要求不會否定這項觀測。此樹未找到可直接核對的論文或海報原稿，未查證論文數字。`README.md:24` 的三層分列、`apps/web/e2e/full-flow.spec.ts:319–329` 的無重現情境預期相容。`docs/demo-scenario.md:23–26` 仍說無害步驟依序完成就能整鏈 PASS，應更新。`docs/overnight-report.md:30` 是歷史結果，`docs/round2-report.md:40` 和 `apps/web/e2e/RESULTS.md:18–25` 已記錄過時判準，勿沿用為現況。

### P2　唯讀邊界、判定說明與語系

- **唯讀（11）**　`poc/service.py:161–179,335–346` 的計畫計算已與持久化分開。有資料時，比對 GET 前後所有暫存檔雜湊與預存計畫皆相同，空計畫也未被補寫。冷啟動第一次 Trace 建立 `poc.db`，首次 PoC Report 又建立 `validation.db`。`poc/store.py:22–31,110–139` 甚至可能在讀取時補欄位，`validator/runner.py:22–43` 會建表及索引。若要求檔案系統嚴格唯讀，應在啟動時初始化和遷移，查詢遇缺庫回空。原來 GET 覆寫業務紀錄的問題已修正。
- **不同判定口徑（07、17）**　`poc/chain/report.py:33–44,65–80` 的即時報告從模組 8 取環境和行為，再合併當前模組 9 結果。缺前置、效果檔損壞或最新批空白時，本次實測 Report 層為 PARTIAL，PoC API 同名欄位為 NOT_TESTED，`pages/PocPage.tsx:759–763` 將未通過統一畫成 FAIL。應註明「報告當時」和「目前批次」，布林否定顯示「未通過」，保留未測與封鎖的理由。新報告不會在後續 PoC 成功時自動更新，須重新驗證。
- **計數與結論（17）**　`pages/ReportPage.tsx:15–18,255,262–279` 的環境計數已限於啟動檢查，隔離失敗也有顯著提醒。但第三層只數 chain，實際還取決於前兩層及 PoC。`validator/runner.py:909–923,950–955,1051–1076` 的資料庫存活可為 NOT_TESTED，隔離也可為 FAIL，仍會觸發上限。此時 `i18n/zh-TW.ts:1733`、`i18n/en.ts:1734` 卻說各項檢查都通過。只說「缺少通過的 PoC 攻擊鏈驗證」，計數標明只涵蓋路徑與動作。`i18n/zh-TW.ts:1597–1598`、`i18n/en.ts:1598–1599` 的「尚未核對」也會在完成驗鏈後常駐，改為說明此指標採用執行器原始回報。
- **服務與實測（06、14、15）**　`pages/ReportPage.tsx:101–120,134–141` 只呈現 `check.service`，`validator/runner.py:1084–1091,1112–1113` 只為埠號唯一匹配的檢查填此欄。動作明明能從當時 `steps` 得知服務卻看不到。應顯示快照中的情境服務，另列實際支援檢查的服務。PARTIAL 可能只有連線成功（`validator/runner.py:1032–1038`），不可一律標成已測該動作。`pages/PocPage.tsx:269–303` 的「與計畫相同」也應先比對服務、選用來源和版本。`components/Trace.tsx:53–54` 沒有比較服務和選用來源。已有舊執行而當前換成替代品時，當前計畫的替代限制及選用人也會被省略。
- **語系與原因（04、13、16）**　檢查名稱、前置封鎖、工作階段、保真度、缺引文 ID、舊 `match_level`、segmentation 與 os_identity 已有對應。`validator/runner.py:69–72,118–141,1021–1035` 仍寫入中英文系統句，`pages/ReportPage.tsx:59–75,124–141` 跳過含中文的轉譯。英語仍會見到「容器狀態為執行中」，繁中仍會見到英文的探針與未執行原因（`poc/service.py:125–135`、`pages/PocPage.tsx:115–120,202–205`）。保留引文與實際輸出原文，系統判斷用鍵和參數。英文 `i18n/en.ts:1644` 的 Tested on 比 `i18n/zh-TW.ts:1643`「測試對象」更像已經執行，和未測列的 Planned target 衝突。`pages/PocPage.tsx:245–248` 把兩種 409 都說成別批，應區分 `unavailable` 與 `stale`。
- **已確認的改善（02–06、13、16）**　計畫改成 substitute／QA-B，已封存的 original／QA-A 保持不變，`scenario_changed=true`。無快照時 `recorded=null`。有效效果檔重新計算 SHA-256 相符。舊批及錯雜湊回 409 stale，遮蔽狀態不一致或額外日誌回 409 unavailable，竄改效果檔後摘要為 unverifiable、取檔 404。未見伺服器交付雜湊不符的內容。日誌回傳節錄，雜湊針對全檔。`poc/trace.py:82–119` 區分可讀與已核驗。VM 無部署依據時為 unknown，`validator/runner.py:802–810,838–840` 的本機存活檢查來源已修正，`pages/PocPage.tsx:184–205,731–739` 的進行中卡片也只顯示階段。

### P3　20 項刪併逐項核對

沿用初審清單的順序。**12 項已落實，8 項部分完成**。「已」只指該項去重，不代表上述資料正確性已過關。第 5、17、19 項涉及操作或資訊損失，請連同 P1、P2 處理。

| 項 | 位置 | 核對及剩餘處理 |
|---:|---|---|
| 1 | `pages/PocPage.tsx:40–45,694,720,753,771,785` | 已。標題只保留 Section 的序號。 |
| 2 | `pages/PocPage.tsx:691–694,720–728`、`i18n/zh-TW.ts:1507,1542,1549` | 已。拿掉五段導覽複述，保留隔離、自有目標、確認和停止。 |
| 3 | `pages/PocPage.tsx:708–720,781–785` | 已。無計畫時只留建計畫指引與可用匯出，沒有其餘三張空卡。 |
| 4 | `pages/PocPage.tsx:88–90,114–120,281–284`、`poc/service.py:115–123,136–158` | 部分。不可執行原因在列內只說一次，但所有可執行項都改用同策略的固定句，設定檢查的個別原因消失。共通判準移至表頭或區段，逐列只留該服務的預期與限制。 |
| 5 | `pages/PocPage.tsx:100–113,570–573,720–729`、`styles/theme.css:673–674` | 部分。選取、計數、無可執行 PoC 的說明都有。唯一全選框藏在表頭，360／390／430 px 實測都被 `inset(50%)` 裁掉，1280 px 正常。把唯一全選控制移至表格外的可見列，保留逐項勾選及確認。 |
| 6 | `pages/PocPage.tsx:342–377,744–768` | 已。沒有驗鏈結果就沒有第二份結果卡，前置、交接及逐列入口仍在。 |
| 7 | `pages/PocPage.tsx:759–764,376–395` | 已。整鏈布林合併，順序與交接另列。 |
| 8 | `pages/PocPage.tsx:407–415,771–779` | 已。五項分列，舊的固定 caption 已移除。保留計算意義，刪去區段「五項分列」的自我介紹（`i18n/zh-TW.ts:1594`、`i18n/en.ts:1595`）。 |
| 9 | `pages/PocPage.tsx:785–802`、`i18n/en.ts:1609–1614` | 已。格式提示只留可能回完整套件的提醒。 |
| 10 | `pages/ReportPage.tsx:229–249` | 已。未部署且無報告時僅一個部署入口。有舊報告時仍提醒時效。 |
| 11 | `pages/ReportPage.tsx:261–282` | 已。各層只留一組標題、判定與展開明細。上限警告只需補缺少的條件。 |
| 12 | `pages/ReportPage.tsx:150–173,277–279` | 部分。單類別欄已消失，完整預期和完整觀測仍與視窗重複。表格留短觀測，完整文字留在追溯。 |
| 13 | `pages/ReportPage.tsx:83–90,114–120,164–167` | 已。新格式動作列不重複名稱，路徑和探針仍有歸因。歸因正確性見 D。 |
| 14 | `pages/ReportPage.tsx:291–301,277–279` | 部分。四份動作清單變成計數，主機數仍在。計數尚不能篩選動作列。直接跳到同一份明細，勿恢復四份清單。 |
| 15 | `components/VersionBasis.tsx:18–20,57–68,106–120`、`pages/ReportPage.tsx:259,303–321` | 部分。逐列長說明改 tooltip，報告當時替代清單已回來。但差異欄仍會逐列重述兩個產品名及同一限制。表尾集中共通限制，列內保留個別版本、變更的埠與選用依據，觸控也應能讀到。 |
| 16 | `components/Trace.tsx:61–79`、`pages/PocPage.tsx:274–291`、`pages/ReportPage.tsx:101–113,124–129` | 已。通用眉題已刪。保留動作名、判定和計畫／執行分區。 |
| 17 | `components/Trace.tsx:27–54`、`pages/PocPage.tsx:269–304` | 部分。相同靶標可縮成一行，但相同主機與版本不足以合併服務。只有完整記錄一致才能共用一列。當前計畫從原產品改成替代品時，保留各自限制及來源。 |
| 18 | `pages/PocPage.tsx:289–291,314–320` | 已。未跑或歧義原因一次，無可採用紀錄時不再列空證據。 |
| 19 | `pages/PocPage.tsx:169–181,225–231,254–255,269–271,295–309,322–331`、`i18n/zh-TW.ts:1693–1695`、`i18n/en.ts:1694–1696` | 部分。效果類別和核驗結果已有不同意義，保留。所有權標籤的「未送達」和下方送達句重複，刪標籤括號。六階段只在本頁剛執行後的卡片可見，重新進頁由計畫開歷史追溯便看不到。缺卡片時讓視窗展開一次可讀的階段。 |
| 20 | `pages/ReportPage.tsx:65–75,95,128–141,171–172` | 部分。命中翻譯規則就同時有原文提示和展開原文，沒有判斷譯文是否真的不同。刪提示，僅在不同時保留一份可展開紀錄。支援檢查若同文，改連到該檢查。 |

**另見三處可刪併。** `pages/PocPage.tsx:245–248,319–331` 在兩個附件異常時重複同一重讀通知和按鈕，430 px 兩語實見。按檔案保留失敗原因，整批只留一個重讀操作。`pages/ReportPage.tsx:83–86,103–106` 的主機列和服務列都列出相同埠，保留服務的協定與埠，主機只顯示名稱。`components/AttackReplay.tsx:137–138` 在角色名已是 attacker 時又畫一次 attacker，英文實見兩行相同，省略第二行相同文字。

### ARTEX 來源及放行條件

`git diff 9d31648..8525f8d` 未增加相依項、鎖檔、子模組或外來程式目錄。用原附錄相同方法串流比對 [ARTEX 指定提交](https://github.com/BaaRai/ARTEX/tree/5f949de9b40e45f94ffe18f9e902c74b89614d58)，讀取 3,044 個一般檔，選取 2,862 個程式及配置檔。本次新增區塊 24,491 個相異 32 token 片段，**0 個重合**。靜態檢閱未見複製或移植跡象。短片段、改名和改寫仍有可能漏檢。

**放行前**先讓非講師無法從相鄰回應取得講師引文及輸出，讓同一筆結果從卡片、鏈列到附件都能核對執行身分，修正歧義取檔、探針歸因、替代品和歷史報告顯示。保留已通過複驗的模組 9 整鏈門檻，再用上面的反例複驗。圖形頁要等到能可靠辨識哪一次測了哪個目標再接資料。

### 複審指令

從工作樹根目錄執行。完整 pytest、TypeScript／i18n／Vite 指令與本文件初審附錄的前兩段**逐字相同**，包含離線包裝、兩個 `--deselect` 及暫存建置參數。ARTEX 比對沿用初審附錄最後一段，唯一變動是將 `git diff -U0 e452e6a..9d31648 -- apps packages` 換成 `git diff -U0 9d31648..8525f8d -- apps packages`。下列是這次新增的完整驗證指令。

<details>
<summary>35 次本機 GET、四種身分、冷啟動與預存計畫、換批及檔案檢查</summary>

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
    target_host_ref='web',evidence_refs=['q1'])],relations=[],evidence=[dict(id='q1',quote='QA-A')],
    hosts=[dict(id='web')],services=[dict(id='svc',host_ref='web',name='Struts',catalogue_component=component)],
    environment_plan=dict(hosts=[dict(id='web',role='web',image_hint=component,component_mode='real',
        networks=['n'],services=[dict(name='http',port=8080,protocol='tcp')])],networks=[dict(id='n',internal=True)])))
sid=auth.create_user('qa','temporary-only','student')['id']
student={'Authorization':'Bearer '+auth.create_session(sid)['token']}
assert not auth.list_assignments(sid)
import json, hashlib
from app.traceability import step_snapshot
from app.validator import runner as v
from app.validator.test_runner import ValidationRunnerTests
q=ValidationRunnerTests()
report=q._fake_probe_report(f.ir['actions'])[0]
report['scenario_id']='s1'
q.doCleanups()
def account(role):
    i=auth.create_user('qa_'+role,'temporary-only',role)['id']
    if role=='student': auth.assign(i,'s1')
    return {'Authorization':'Bearer '+auth.create_session(i)['token']}
roles={'anon':{},'unassigned':student,'assigned':account('student'),'teacher':account('instructor')}
def seed(n,kind='ok',same=False):
    job=str(n)*32
    if not same: ps.create_job(job,'s1','execute')
    r=f.run_result('a1',job=job,proof_id=proof)
    log=f.logs[id(r)]
    if kind!='legacy': log['snapshot']=step_snapshot(f.ir,'s1','a1','web','svc')
    log['output']='QA-OUTPUT'
    if kind=='flag': r['evidence'][0]['redacted']=False
    f.seal(r)
    if kind=='flag': r['evidence'][0]['redacted']=True
    if kind=='extra': r['evidence'].append(old['evidence'][1])
    ps.save_run('s1',r)
    ps.set_job_state(job,'done')
    return r
def files():
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in f.root.rglob('*') if p.is_file()}
sock=socket.socket()
sock.bind(('127.0.0.1',0))
srv=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',log_level='error'))
th=threading.Thread(target=srv.run,kwargs={'sockets':[sock]},daemon=True)
th.start()
t='/api/poc/s1/trace'
def evidence(r,i=0):
    return t+'/evidence?action_id=a1&index='+str(i)+'&run_id='+f.logs[id(r)]['context']['run_id']+'&sha256='+r['evidence'][i]['sha256']
counts=collections.Counter()
def get(url=t,role='teacher'):
    r=c.get(url,headers=roles[role])
    counts[r.status_code]+=1
    print(url.split('?')[0],role,r.status_code,r.headers.get('cache-control'),[x for x in ('QA-A','QA-OUTPUT','poc-runs/','fake observation') if x in r.text],r.json().get('detail',''))
    return r.json()
try:
    while not srv.started and th.is_alive(): time.sleep(.02)
    with patch('app.deploy.manager._lifecycle_records',return_value=[dict(action='up',state='running',id=7,details={})]), httpx.Client(base_url='http://127.0.0.1:'+str(sock.getsockname()[1])) as c:
        before=files()
        get()
        print('cold new files',files().keys()-before.keys())
        before=files()
        get('/api/poc/s1/report')
        print('cold report new files',files().keys()-before.keys(),'empty plan',ps.get_plan('s1'))
        old=seed(1)
        ps.save_plan('s1',{'scenario_id':'s1','generated_at':'QA','items':[]})
        with v._db() as db:
            db.execute('INSERT INTO validation_reports(scenario_id,run_at,report_json) VALUES(?,?,?)',
                ('s1','QA',json.dumps(report)))
        before=files()
        for role in roles:
            get(t,role)
            get(evidence(old,1),role)
            get('/api/poc/s1/execute/status',role)
            get('/api/validate/s1/report',role)
            get('/api/poc/s1/report',role)
        print('read-only',files()==before,ps.get_plan('s1'))
        assert hashlib.sha256(get(evidence(old))['text'].encode()).hexdigest()==old['evidence'][0]['sha256']
        get(evidence(old)[:-64]+'0'*64)
        f.ir['environment_plan']['hosts'][0].update(image_hint='demo-api',component_mode='substitute',substitute_for='Struts')
        f.ir['evidence'][0]['quote']='QA-B'
        f.ir=store.update('s1',f.ir,bump_version=True)
        s=get()['steps'][0]
        print('changed',s['poc']['scenario_changed'],[(x['target']['kind'],x['quotes'][0]['quote']) for x in (s['planned'],s['poc']['recorded'])])
        second=seed(2)
        get(evidence(old))
        third=seed(2,same=True)
        print('two attempts',get()['steps'][0]['poc'])
        get(evidence(second))
        get(evidence(third))
        get(evidence(seed(3,'flag')))
        get(evidence(seed(4,'extra'),2))
        print('legacy',seed(5,'legacy')['status'],get()['steps'][0]['poc']['recorded'])
        r=seed(6)
        (f.root/r['evidence'][0]['path']).write_bytes(b'changed')
        print('tampered',get()['steps'][0]['poc'])
        get(evidence(r))
        before=files()
        get('/api/poc/s1/report')
        print('warm report changed files',set(files().items())-set(before.items()),ps.get_plan('s1'))
finally:
    srv.should_exit=True
    th.join(5)
    print('stopped',not th.is_alive(),counts)
    d.cleanup()
PY
```

</details>

<details>
<summary>12 組模組 8 和模組 9 對照，使用假探針和測試專用收據</summary>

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
        ch=validate_chain(ir['id'],ir,service.build_plan(ir['id'],ir),ps.get_runs(ir['id']))
        print(case, 'm9',ch['passes'],ch['per_action'],'m8',r['levels'],r['full_chain_capped'],r['fidelity']['reproduced'])
        print([(c['id'],c['status'],c.get('action_ref'),c.get('action_refs')) for c in r['checks'] if c['id'].startswith('attack') or c['status']!='PASS'])
        return r
from app.poc.chain.test_chain import ArtifactFixture
from app.poc import service, store as ps
f=ArtifactFixture()
f.setUp()
ir=deepcopy(IR)
ir.update(id='s1',hosts=[dict(id='web',role='web')],services=[dict(id='svc',name='Struts',
    host_ref='web',catalogue_component='vuln-struts2-s2-045',cve=['CVE-2017-5638'])],evidence=f.ir['evidence'])
p=ir['environment_plan']
p.pop('verify_blocked')
p['hosts'][1].update(image_hint='vuln-struts2-s2-045',component_mode='real')
ir['actions']=[dict(id='a1',name='QA-one',target_host_ref='web',attack_technique='T1190')]
case='stand-in'
p['hosts'][1].update(substitute_for='QA proprietary product',substitute_basis='user_chosen')
r=fake(ir)
print('subs',r['fidelity']['substitutes_used'])
for c in r['checks']:
    if c['id'] in ('action-a1','attack-1'):
        print(c['id'],c['status'],c['target'],c['observed'])
p['hosts'][1].pop('substitute_for')
p['hosts'][1].pop('substitute_basis')
case='segmentation'
p['verify_blocked']=deepcopy(IR['environment_plan']['verify_blocked'])
with patch.object(v,'_probe_blocked_all_addresses',return_value=('FAIL','QA segmentation failure')):
    fake(ir)
p.pop('verify_blocked')
case='one'
fake(ir)
ir['actions'].append(dict(id='a2',name='QA-two',target_host_ref='web',attack_technique='T1190'))
ir['relations']=f.ir['relations']
f.ir=ir
p['connections'][0]['reason']='a1 a2'
case='shared'
fake(ir)
case='mixed'
ir['actions'][0]['attack_technique']='T1046'
fake(ir)
ir['actions'][0]['attack_technique']='T1190'
p['connections'][0]['reason']='a1'
p['connections'].append(dict(p['connections'][0],reason='a2',from_host='db'))
print('plan',[(i['strategy'],i['required_predecessors']) for i in service.build_plan('s1',ir)['items']])
for n,case in enumerate(['missing','no receipt','reverse','pass','changed effect','pass after same-time damage','empty'],1):
    job=str(n)*32
    ps.create_job(job,'s1','execute')
    a=f.run_result('a1',job=job,start=20 if case=='reverse' else 0)
    b=f.run_result('a2',job=job)
    if case!='no receipt': f.state_pair(a,b)
    if case=='changed effect': (f.root/a['evidence'][0]['path']).write_bytes(b'changed')
    if case not in ('missing','empty'): ps.save_run('s1',a)
    if case!='empty': ps.save_run('s1',b)
    ps.set_job_state(job,'done')
    result=fake(ir)
    print('M9 report level',service.report('s1')['levels']['full_chain'])
f.doCleanups()
PY
```

</details>

<details>
<summary>計畫、Trace、送出前主機與服務解析</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts python -B - <<'PY'
import tempfile,os
tmp=tempfile.TemporaryDirectory()
os.environ.update(CR_DATA_DIR=tmp.name,HOME=tmp.name)
from app import store
from app.planner.topology import build_environment_plan
from app.poc import trace, service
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
    item=service.build_plan(ir['id'],ir)['items'][0]
    print(hid,[h['id'] for h in p['hosts']],item.get('service_ref'),service._compose_service_ref(ir,item),s['planned'])
    if not key:
        p['hosts'].append(dict(id='other'))
        print('multi',service._compose_service_ref(ir,item),s['planned']['host_ref'])
from app.iac.generator import inspect_plan
p=dict(hosts=[dict(id='guest',role='server',runtime='vm',networks=['int'],substitute_for='QA')],networks=[dict(id='int',internal=True)])
print(inspect_plan(p,'qa')[1]['components'],plan_targets({'environment_plan':p},'qa'))
PY
```

</details>

<details>
<summary>封存資料的一致性與替代品說明</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts python -B - <<'PY'
from copy import deepcopy
import os,tempfile
from unittest.mock import patch
d=tempfile.TemporaryDirectory()
os.environ.update(CR_DATA_DIR=d.name,HOME=d.name)
from app.poc.test_trace import TraceTests, trace
from app.traceability import step_snapshot
from app.poc.chain.evidence import execution_log
f=TraceTests()
f.setUp()
r=f.run_in(f.job())
log=f.logs[id(r)]
log['snapshot']=step_snapshot(f.ir,'s1','a1','db','svc-web')
f.seal(r)
p=f.step()['poc']
print('ownership vs recorded',execution_log(r)['ownership']['service_ref'],p['recorded'],p['tested'],p['status'])
print('verified',[(i['kind'],i['verified']) for i in p['evidence']])
r['stages']['delivered']=False
print('same sealed log, changed row',bool(execution_log(r)),f.step()['poc']['tested'],f.step()['poc']['status'])
f.doCleanups()
from app.validator.test_runner import ValidationRunnerTests
v=ValidationRunnerTests()
r=v._run_report()
for c in r['checks']:
    if c['id'] in ['service-up-web','service-up-attacker','action-a1','attack-1']:
        print(c['id'],c.get('target'),c.get('service'),c['expected'],c['observed'])
print('substitutes',r['fidelity']['substitutes_used'])
v.doCleanups()
PY
```

</details>

<details>
<summary>Chromium 合成兩批結果、舊格式報告、引文歸因、手機版全選及錯配回應</summary>

```bash
cd apps/web
export PATH="$HOME/.nvm/versions/node/v22.23.3/bin:$PATH"
node <<'JS'
const {chromium}=require('playwright'),{execFileSync}=require('node:child_process')
const user={username:'QA',role:'instructor',id:1}
const {ir,plan,trace,oldRun,sameTime,later,latest,report,legacy,chain,ev}=JSON.parse(execFileSync(process.env.HOME+'/cr-project/.venv/bin/python',['-B','-c',`
import os,tempfile,json
tmp=tempfile.TemporaryDirectory()
os.environ['CR_DATA_DIR']=tmp.name
from app.validator.test_runner import ValidationRunnerTests
from app.poc.test_trace import TraceTests, trace, JOB_A, JOB_B
v=ValidationRunnerTests()
acts=[dict(id='a1',name='QA-discovery',attack_technique='T1046',target_host_ref='web',evidence_refs=['q1']),
      dict(id='a2',name='QA-effect',attack_technique='T1190',target_host_ref='web')]
r=v._fake_probe_report(acts,reason='a1 a2')[0]
legacy=v._fake_probe_report(acts[1:],reason='a2')[0]
assert legacy.pop('full_chain_capped')
legacy.pop('steps')
legacy['levels']['full_chain']='PASS'
legacy['scenario_id']=r['scenario_id']='s1'
f=TraceTests()
f.setUp()
f.ir.update(id='s1',name='QA')
old=f.run_in(f.job(JOB_A),status='BLOCKED')
f.ir['evidence'][0]['quote']='QA-B'
new=f.run_in(f.job(JOB_B))
late=f.run_result('a1',status='BLOCKED',job=JOB_A,start=20)
s=f.step()['poc']
print(json.dumps(dict(ir=f.ir,plan=f.plan,trace=trace.build_trace('s1'),oldRun=old,sameTime=new,
    later=late,latest=s,report=r,legacy=legacy,chain=f.validate([new]),ev=[f.read(s,i) for i in (0,1)])))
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
   if(path.endsWith('/trace/evidence')){
    const i=Number(new URL(route.request().url()).searchParams.get('index'))
    if(width===430 && i===1) return route.fulfill({status:409,json:{detail:{code:'unavailable',message:'QA'}}})
    const data=width===430 ? {...ev[i],sha256:'b'.repeat(64),text:'QA-OTHER-JOB'} : ev[i]
    return route.fulfill({json:data})
   }
   const data={'/api/auth/me':user,'/api/scenario/s1':ir,'/api/deploy/s1/status':{state:'running'},'/api/validate/s1/report':width===1280?legacy:report,
    '/api/poc/s1/plan':plan,'/api/poc/s1/execute':[width===360?oldRun:width===390?later:sameTime],'/api/poc/s1/chain':chain,'/api/poc/s1/trace':trace}
   return route.fulfill({json:data[path]||{}})
  }
  return route.fulfill({path:path.startsWith('/assets/')?'dist'+path:'dist/index.html'})
 })
 const open=p.getByTestId('trace-open'),dlg=p.getByTestId('trace-dialog')
 async function inspect(btn,label){
  await btn.click()
  await dlg.waitFor()
  if(label==='result'){
   if(width===430) await dlg.getByRole('button').nth(2).waitFor()
   else await dlg.getByTestId('trace-evidence-text').nth(1).waitFor()
   if((await dlg.innerText()).includes('QA-OTHER-JOB')) wrong++
   if(lang==='en') console.log(width,'card',await p.getByTestId('poc-result').innerText(),'dialog', (await dlg.innerText()).split('\n').filter(x=>/QA-|pass|block|different run/i.test(x)))
  }
  dialogs++
  const ov=await p.evaluate(()=>[...document.querySelectorAll('html, main, .page,dialog,.trace-body')].filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>e.tagName+':'+(e.scrollWidth-e.clientWidth)))
  if(ov.length) {overflow++;console.log(lang,width,label,ov)}
  if(width===360 && label==='probe')console.log(lang,label,(await dlg.innerText()).replace(/\s+/g,' '))
  await p.keyboard.press('Escape')
  await dlg.waitFor({state:'detached'})
 }
 await p.goto('http://127.0.0.1/poc')
 await p.locator('.page button.primary').first().click()
 await inspect(open.nth(1),'plan')
 if(lang==='en') console.log(width,'select all clipped',await p.locator('.page thead').first().evaluate(el=>getComputedStyle(el).clipPath))
 await p.locator('.page button.primary:not(:disabled)').first().click()
 await inspect(p.getByTestId('poc-result').getByTestId('trace-open'),'result')
 if(await p.getByTestId('chain-row').count()) throw Error('premature row')
 await p.locator('.page > .card.flush').nth(2).locator('button.primary').click()
 await inspect(p.getByTestId('chain-row').nth(1).getByTestId('trace-open'),'chain')
 views++
 await p.goto('http://127.0.0.1/report')
 const level=p.getByTestId('level-behavior_repro'),full=p.getByTestId('level-full_chain')
 await level.locator('summary').click()
 if(width===1280){
   console.log('legacy',lang,await full.innerText())
   await full.locator('summary').click()
 }
 if(width===360)console.log(lang,'replay',await p.locator('.ar-node').allTextContents())
 await inspect(level.getByTestId('trace-open').first(),'probe')
 await inspect(full.getByTestId('trace-open').last(),'action')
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

## 複審 cb27d61

**結論：fix first（先修正，再進 Round 2）。** 審查 `8525f8d..cb27d61`；以下位置是 `cb27d618d67c8cc6e0c701b9113d38d9137c1c34` 的行號。對照 [需求簡報](artex-reference-brief.md)、[差距分析](artex-gap-analysis.md)、[逐項修正表](artex-round1-fixes.md)。前端路徑以 `apps/web/src/`、後端以 `apps/api/app/` 為根。只讀原始碼；測試只用暫存資料、假 Docker／PVE 和本機回環 API，沒有連接實機或使用憑證。

### 1　系統是否仍能運作

**離線主流程正常，這不代表下面的資料一致性反例已通過。** 完整 pytest：**1,455 passed、8 skipped、2 deselected、160 subtests passed、0 failed、2 warnings，136.58 秒**。其中 7 項 Docker、1 項 PVE E2E 因實機缺席自動跳過；兩個需要真 Docker 的整合測試明確排除。另單獨執行的 10 項 acceptance、64 項學生／登入／旗標單元測試、11 項離線 E2E（另 8 skipped）、54 項追溯／驗證單元測試全部通過；這些與完整 pytest 重疊，**不累加**。`git diff --check 8525f8d..cb27d61` 通過。

`apps/web` 的 `npm run typecheck`、`npm run i18n:check`、`node_modules/.bin/vite build --outDir <暫存目錄>/dist` **3/3 成功**：1,810 個雙語鍵、46 個檢查來源、0 個硬編碼字串、3 個既有 `ia.scope.*.hint` 未字面引用；Vite 2,184 模組、2.21 秒，主 JS 894.00 kB 有體積警告。中文、英文鍵及參數一致。既有 `dist` 的 JS/CSS 雜湊與暫存建置一致。

本機 FastAPI 使用 `127.0.0.1` 隨機埠、throwaway `CR_DATA_DIR`，39 個合成 GET：**200 × 17、401 × 5、403 × 10、404 × 3、409 × 4**。另直接 `TestClient` 對所有 13 條已掛載 `/api/poc` 與 `/api/validate` 路由檢查：匿名各 401、未指派與已指派學生各 403，講師讀取 trace／report 成功；成功的追溯及證據回應有 `no-store`。錯雜湊 409、兩筆同動作歧義檔案均 404，未找到無綁定或雜湊不符的附件交付。

學生／講師頁的實際路由檢查：`node_modules/.bin/playwright test e2e/auth.spec.ts e2e/mobile-rwd.spec.ts --grep 'login:|deploy|PoC page' --reporter=list --output=<暫存目錄> --timeout=20000` **9 passed，4.5 秒**。另以本機 FastAPI、假 Farm／探針及 Chromium 走過學生登入、390 px 學生頁、啟動 lab、終端 `echo QA`、提交 `FLAG{customer-table}`、停止 lab；這些操作請求皆 200，沒有呼叫 `/api/poc` 或 `/api/validate`。講師英文 1280 px 的 Deploy 下架／上架、Report 驗證執行、PoC 追溯對話框皆回 200，無 JS 例外。接受測試共 10 passed，內含 Equifax Struts：a1 仍解析為 `portal` 上 `vuln-struts2-s2-045` 的 `poc_exec`，假探針後 environment/behavior PASS，full_chain PARTIAL；「無單一計畫主機則拒絕」沒有破壞此案例。另比對 9 份封存情境、69 個動作：16 個 service_ref 改變，但 **0 個策略、計畫主機或可執行性退化**。真正 Docker/PVE E2E 未執行。

雙語 Chromium 對 PoC／Report 的 360、390、430、1280 px 共 **16 次頁面檢查、34 次追溯對話框開關、0 JS 例外、0 水平溢出、0 錯雜湊證據顯示**。舊報告顯示「依舊規則記錄」而非新整鏈 PASS；選取全項在手機可用。瀏覽器也重現下述跨批整鏈標頭反例。

### 2　矛盾與缺口（依嚴重度）

| 嚴重度 | 位置及反例 | 應修正 |
|---|---|---|
| **P0** | `routers/scenario.py:18,60–92` 的 `GET /api/scenario/s1` 沒有身分檢查，直接回 IR 的 `evidence[].quote`。同一暫存 QA-A 引文，匿名、未指派學生、已指派學生及講師都得到 200；新 `/api/poc`、`/api/validate` 的講師限制擋不住這條相鄰路徑。 | 對照學生真正需要的情境摘要，限制完整 IR／原始引文的讀取，並用未指派學生與匿名者測試所有可回同資料的路由。這是既存的相鄰路由，並非聲稱新 trace router 本身仍開放。 |
| **P1** | `traceability.py:105–130,174–188` 容許「服務列在 host.service_refs」或「service.host_ref 指向 host」其一成立；`poc/service.py:217–228` 卻優先用 `service.host_ref` 選部署主機；快照採 action 的 host；`poc/runner/guard.py:86–103` 只驗被選的 service_ref 擁有權。用 `validate_ir` 可接受的 IR：a1.target_host_ref=`web`、web.service_refs=`[struts]`、struts.host_ref=`db`、兩者都有計畫主機；結果 `poc_exec` 計畫與追溯是 web，執行目標解析為 db。 | 只有一個一致的 host/service 關聯才允許 PoC；IR 關聯衝突時拒跑，不要選其中一邊。把選定主機也送進所有權閘，比對計畫、快照與將送出的服務。 |
| **P1** | `poc/trace.py:42–57,74–86` 把所有權主機≠快照主機、封存 stages≠結果列等日誌標為 `unverifiable`；`poc/chain/validation.py:212–226` 的整鏈判定卻直接呼叫 `poc/chain/evidence.py:219–251`，後者不做同一組欄位一致性檢查。合成但雜湊有效的兩步交接案例，分別把封存主機改成 db、或封存 delivered 改成 false，模組 9 仍 `passes=true`，模組 8 的 `full_chain=PASS`，PoC report 也 PASS，追溯卻是「無法核對」。這是儲存層反例，未證明普通 HTTP 可製造這份日誌。 | 由同一個驗證函式判斷日誌、欄位、所有權及附件；任何追溯不可核對的執行也不能支撐整鏈 PASS。 |
| **P1** | `pages/PocPage.tsx:378–385,790–807` 的鏈列只用逐動作狀態判斷 `chain` 與新抓的 `trace` 是否同一批，標頭則直接顯示先前 `chain.passes`。以舊批交接 verified、新批交接 unverified、兩批逐動作都 PASS/PASS 的瀏覽器回放，列取自新 trace，標頭仍寫「目前執行批次整鏈通過」。390 px 即使藏了鏈列，標頭仍顯示 PASS。 | `chain` 與 `trace` 比對同一 job id／完整驗鏈身分；不符時遮蔽**標頭及列**並要求重讀。 |
| **P2** | `poc/chain/evidence.py:42–48` 冷讀部署識別時呼叫 `deploy/manager.py:45–62,91–101` 的 `_db()`。首次 `GET /api/poc/s1/trace` 建出 `deployments.db` 及表；`poc.db`、`validation.db` 未建。沒有執行部署／PoC，但修正表宣稱「冷 GET 不建 database」並不成立。 | 在檔案不存在時以純讀方式回空結果，冷 GET 不初始化資料庫。 |
| **P2** | `routers/poc.py:21–28,138–147` 共用 `_no_store` 寫入依賴注入的 Response，但 `export/download` 另回 `FileResponse`，實測成功的 ZIP 回應沒有 `Cache-Control`。 | 在 FileResponse 本身設定 `no-store`，並測實際 200 檔案回應。 |
| **P2** | `validator/runner.py:493–515` 對每個替代品保留可自訂的 `fidelity_difference`，`pages/ReportPage.tsx:350–369` 刪除差異欄後只留通用 `sub.noteReport`。若每個替代品有不同的限制，報告頁讀不到當次記錄的具體差異。 | 在當次報告的單一細節入口保留非共通差異；共通警語仍只顯示一次。 |

**已關閉的前次阻擋項。** 13 條 PoC／驗證路由均限講師，狀態只回工作摘要；結果卡依日誌 SHA-256 對應本批，沒有對應就無追溯入口；同一動作兩筆嘗試均無附件；單一路徑選 service，無單一計畫主機的動作不送往猜測主機；替代品上探針 PASS 仍使原步驟 PARTIAL；舊報告明列舊規則。合成探針的歸因、交接／前置／證據、錯雜湊與跨批附件在所測情境都守住。**例外**是上表的矛盾 IR、矛盾雜湊日誌及跨批整鏈標頭；所以不能視為整組 P1 已完全關閉。

模組 8 的 `full_chain` 改為「只有模組 9 同批驗鏈通過才可 PASS」與 [需求簡報](artex-reference-brief.md) 和 [展示情境](demo-scenario.md) 相符：論文海報的 probes 是觀測技術，不宣稱攻擊鏈通過。這個新門檻本身合理；上表指出實際驗鏈入口仍可接受自相矛盾的日誌。舊報告在 Report 頁標成早期規則，沒有用舊 PASS 冒充當前結論。

### 3　刪併、資訊保留與剩餘冗餘

修正表所列前輪 **8 個部分完成項**逐項複核：#5 可見全選（`pages/PocPage.tsx:109–122`）、#8 移除五指標自我介紹（`:810–818`）、#12 表格短觀測與視窗完整文字分開（`pages/ReportPage.tsx:170–195`）、#17 只有主機、產品、版本、選擇依據與服務相同才合併計畫／執行（`pages/PocPage.tsx:293–331`）、#19 歷史六階段仍可在視窗展開（`:333–334`）、#20 只在文字不同時供原文展開且支援檢查改連結（`pages/ReportPage.tsx:155–165`）均可接受。#4、#14、#15 仍需下面的精簡或補回個別資訊；其中 #15 有資訊損失，不只是文案。已核對先前的重讀、埠及 attacker 重複顯示已處理。

| 級別 | 位置 | 建議刪除／合併 |
|---|---|---|
| **P3** | `pages/PocPage.tsx:130,137–138`、`i18n/zh-TW.ts:1669`、`i18n/en.ts:1670` | 每一個可執行列都重複「依下方共通判準」指路句；下方已說完整判準。刪逐列指路句，只保留逐列特有理由及下方一次的規則；無個別理由時欄位可留空或合併欄位。 |
| **P3** | `pages/ReportPage.tsx:204–210,237–241,343–347` | 四個不同名稱的計數按鈕全部跳到**同一份未篩選**的步驟表。改成依所選狀態篩選，或讓四數只是非按鈕摘要並保留一個「看步驟檢查」入口。 |
| **P3** | `pages/ReportPage.tsx:367–368`、`components/VersionBasis.tsx:116–119` | Report 的當次替代清單與今日 VersionBasis 替代清單重複同一段 `sub.noteReport`。同時顯示兩清單時只留一處警語；保留「當次」／「今日」標籤以免合併後混淆時間。 |

### 4　ARTEX 來源與可重現指令

以 [ARTEX 指定提交](https://github.com/BaaRai/ARTEX/tree/5f949de9b40e45f94ffe18f9e902c74b89614d58) 的 3,044 個一般檔（其中 2,862 個程式／配置檔）比對本次 `apps/`、`packages/` 新增程式區塊：10,029 個相異 32 token 視窗，**0 個命中**。`git diff 8525f8d..cb27d61` 未見外來程式依賴或 ARTEX 程式複製痕跡；這是靜態片段檢查，改寫及短片段不在其保證範圍。

從本工作樹根目錄執行。以下為完整 pytest、重點測試及前端建置的**逐字指令**；它們只寫暫存目錄。其後的回環 API／瀏覽器反例使用本節附錄中的合成資料驅動器。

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
for group in [['tests/acceptance'],['tests/unit/test_auth.py','tests/unit/test_flag_scoring.py','tests/unit/test_flag_student_labs.py','tests/unit/test_student_labs.py'],['tests/e2e'],['apps/api/app/poc/test_trace.py','apps/api/app/validator/test_runner.py']]:
    print(group,flush=True)
    print('exit',pytest.main(['-q','-rs','-p','no:cacheprovider',*group]),flush=True)
PY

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

上列 `cd apps/web` 僅供最後一組使用；下列合成驅動器均從根目錄執行。Playwright 命令在 9 項測試段落已列明；隔離瀏覽器與 API 的完整驅動器接在下方。


<details>
<summary>學生／講師 FastAPI＋Playwright 流程（9 passed；Equifax、旗標與部署頁）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:$HOME/.nvm/versions/node/v22.23.3/bin:/usr/bin:/bin" CR_VENV="$HOME/cr-project/.venv" PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright" PYTHONPATH=apps/api:packages/contracts:tests/acceptance PYTHONDONTWRITEBYTECODE=1 python -u - <<'PY'
import os,tempfile,pytest,subprocess,threading,socket,time,json,uvicorn
from pathlib import Path
d=tempfile.TemporaryDirectory()
root=Path(d.name)
os.environ.update(CR_DATA_DIR=d.name,TMPDIR=d.name,HOME=d.name,CR_ALLOWED_CIDRS='127.0.0.1/32')
import test_platform_acceptance as a
from app.poc import service,trace
from app.validator import runner as v
from app.main import app
mp=pytest.MonkeyPatch()
gen=a.platform.__wrapped__(root,mp)
f=next(gen)
teach=f.as_user('teach')
sid,generated=a.prepare(teach)
ir=a.store.get(sid)
a.assign(teach,sid,'alice')
plan=a.ok(teach.post('/api/poc/'+sid+'/plan'))
print('Equifax IR',[(s.get('id'),s.get('name'),s.get('host_ref'),s.get('cve')) for s in ir['services']])
print('plan',[(i['action_id'],i['strategy'],i.get('service_ref'),service._compose_service_ref(ir,i),i.get('not_executable_reason')) for i in plan['items']])
print('trace',[(s['action_id'],s['planned']['host_ref'],s['planned']['target'],s['planned']['service']) for s in trace.build_trace(sid)['steps']])
print('generated',[(h['id'],h.get('image_hint')) for h in ir['environment_plan']['hosts']])
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi import HTTPException
from app.deploy import manager as m
state={'state':'running','backend':'local-docker','ok':True,'containers':[]}
def change(s):
    state['state']=s
    return dict(state)
for key,fn in dict(do_status=lambda *a:dict(state),deploy_preflight=lambda *a:dict(state),
    do_health=lambda *a:dict(state),do_up=lambda *a:change('running'),do_down=lambda *a:change('not_created'),
    records=lambda *a:[],vulnerable_hosts=lambda *a:[],
    compose_ps_result=lambda *a:dict(returncode=0,stdout=json.dumps([dict(Service=h['id'],State='running')
        for h in ir['environment_plan']['hosts']])),
    probe_in_service=lambda *a,**k:dict(returncode=0,stdout='CONNECTED',stderr=''),
    exec_in_service=lambda *a,**k:dict(returncode=0,stdout='python-runtime-ok accepting connections 16.16',stderr='')).items():
    mp.setattr(m,key,fn)
mp.setattr(v,'_attack_isolation_ok',lambda *a:(True,'QA'))
mp.setattr(v,'_ATTACK_PROBES',{'vuln-struts2-s2-045':lambda *a:('PASS','QA','fake observation',True)})
mp.setattr(v,'_probe_blocked_all_addresses',lambda *a:('PASS','QA'))
report=a.ok(teach.post(f'/api/validate/{sid}/run'))
print('validation',report['levels'],report['fidelity']['reproduced'])
app.mount('/assets',StaticFiles(directory='apps/web/dist/assets'))
@app.get('/{page:path}')
def web(page):
    if page.startswith('api/'): raise HTTPException(404)
    return FileResponse('apps/web/dist/index.html')
sock=socket.socket()
sock.bind(('127.0.0.1',0))
port=str(sock.getsockname()[1])
srv=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',log_level='error',timeout_graceful_shutdown=2))
th=threading.Thread(target=srv.run,kwargs={'sockets':[sock]},daemon=True)
th.start()
os.environ.update(CR_E2E_API_PORT=port,CR_E2E_WEB_PORT=port,CR_E2E_SCENARIO=sid,CR_VITE_CACHE_DIR=d.name+'/cache',
    CR_E2E_ARTIFACTS=d.name+'/evidence',npm_config_cache=d.name+'/npm')
try:
    while not srv.started and th.is_alive(): time.sleep(.02)
    assert srv.started
    cmd=['node_modules/.bin/playwright','test','e2e/auth.spec.ts','e2e/mobile-rwd.spec.ts','--grep','login:|deploy|PoC page',
         '--reporter=list','--output='+d.name+'/output','--timeout=20000']
    print('spec exit',subprocess.call(cmd,cwd='apps/web',timeout=200))
    js=r"""
const {chromium}=require('playwright')
const baseURL='http://127.0.0.1:'+process.env.CR_E2E_WEB_PORT
;(async()=>{
 const browser=await chromium.launch({headless:true})
 try {
  for (const [name,lang,width] of [['alice','zh-TW',390],['teach','en',1280]]){
   const p=await browser.newPage({baseURL,viewport:{width,height:890},reducedMotion:'reduce'})
   p.setDefaultTimeout(9000)
   p.on('dialog',d=>d.accept())
   const api=[],errors=[]
   p.on('pageerror',e=>errors.push(e.message))
   p.on('response',r=>{if(r.url().includes('/api/'))api.push([r.request().method(),new URL(r.url()).pathname,r.status()])})
   const res=await p.request.post('/api/auth/login',{data:{username:name,password:name+'-pass'}})
   const u=await res.json()
   await p.addInitScript(({lang,u,sid})=>Object.assign(localStorage,{'cr.locale':lang,'cr.scenario':sid,
     'cr.auth.token':u.token,'cr.auth.user':JSON.stringify(u)}),{lang,u,sid:process.env.CR_E2E_SCENARIO})
   try {
    if(name==='alice'){
     await p.goto('/student')
     await p.locator('.lab-actions button.primary').first().click()
     await p.getByTestId('lab-terminal').waitFor()
     const command=p.locator('#lab-term-input')
     await command.fill('echo QA')
     await Promise.all([p.waitForResponse(r=>r.url().endsWith('/lab/exec')),command.press('Enter')])
     const flag=p.locator('#flag-input')
     await flag.fill('FLAG{customer-table}')
     await flag.press('Enter')
     await p.getByTestId('flag-solved').waitFor()
     await p.locator('.lab-actions button.danger').click()
     await p.locator('.lab-actions button.primary').first().waitFor()
     if(api.some(a=>a[1].startsWith('/api/poc/')||a[1].startsWith('/api/validate/'))) throw Error('wrong endpoint')
    }else{
     await p.goto('/deploy')
     await p.locator('.placement-panel').waitFor()
     for(const [sel,act] of [['danger','down'],['primary','up']]){
       const [res]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/'+act)),p.locator('.page button.'+sel).first().click()])
       if(!res.ok()) throw Error('deploy HTTP '+res.status())
     }
     await p.goto('/report')
     await p.getByTestId('level-full_chain').waitFor()
     const [rr]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/run')),p.locator('.page button').first().click()])
     if(!rr.ok())throw Error('report HTTP '+rr.status())
     await p.getByTestId('level-full_chain').getByTestId('trace-open').last().click()
     await p.getByTestId('trace-dialog').waitFor()
    }
   }finally{console.log(name,'API',api.map(a=>a[1].split('/').pop()+'='+a[2]),'errors',errors)}
   if(errors.length||api.some(a=>a[2]>=400))throw Error('flow error')
   await p.close()
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
"""
    print('browser exit',subprocess.call(['node','-e',js],cwd='apps/web',timeout=80))
    print('lab idle',a.provisioning.wait_idle(20),'empty',not a.lab_vms(f.farm))
finally:
    srv.should_exit=True
    th.join(8)
    print('stopped',not th.is_alive())
    gen.close()
    mp.undo()
    d.cleanup()
PY
```

</details>

<details>
<summary>39 次 FastAPI GET：身分、引文、附件與雜湊</summary>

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
    target_host_ref='web',evidence_refs=['q1'])],relations=[],evidence=[dict(id='q1',quote='QA-A')],
    hosts=[dict(id='web')],services=[dict(id='svc',host_ref='web',name='Struts',catalogue_component=component)],
    environment_plan=dict(hosts=[dict(id='web',role='web',image_hint=component,component_mode='real',
        networks=['n'],services=[dict(name='http',port=8080,protocol='tcp')])],networks=[dict(id='n',internal=True)])))
sid=auth.create_user('qa','temporary-only','student')['id']
student={'Authorization':'Bearer '+auth.create_session(sid)['token']}
assert not auth.list_assignments(sid)
import json, hashlib
from app.traceability import step_snapshot
from app.validator import runner as v
from app.validator.test_runner import ValidationRunnerTests
q=ValidationRunnerTests()
report=q._fake_probe_report(f.ir['actions'])[0]
report['scenario_id']='s1'
q.doCleanups()
def account(role):
    i=auth.create_user('qa_'+role,'temporary-only',role)['id']
    if role=='student': auth.assign(i,'s1')
    return {'Authorization':'Bearer '+auth.create_session(i)['token']}
roles={'anon':{},'unassigned':student,'assigned':account('student'),'teacher':account('instructor')}
def seed(n,kind='ok',same=False):
    job=str(n)*32
    if not same: ps.create_job(job,'s1','execute')
    r=f.run_result('a1',job=job,proof_id=proof)
    log=f.logs[id(r)]
    if kind!='legacy': log['snapshot']=step_snapshot(f.ir,'s1','a1','web','svc')
    log['output']='QA-OUTPUT'
    if kind=='flag': r['evidence'][0]['redacted']=False
    f.seal(r)
    if kind=='flag': r['evidence'][0]['redacted']=True
    if kind=='extra': r['evidence'].append(old['evidence'][1])
    ps.save_run('s1',r)
    ps.set_job_state(job,'done')
    return r
def files():
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in f.root.rglob('*') if p.is_file()}
sock=socket.socket()
sock.bind(('127.0.0.1',0))
srv=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',log_level='error'))
th=threading.Thread(target=srv.run,kwargs={'sockets':[sock]},daemon=True)
th.start()
t='/api/poc/s1/trace'
def evidence(r,i=0):
    return t+'/evidence?action_id=a1&index='+str(i)+'&run_id='+f.logs[id(r)]['context']['run_id']+'&sha256='+r['evidence'][i]['sha256']
counts=collections.Counter()
def get(url=t,role='teacher'):
    r=c.get(url,headers=roles[role])
    counts[r.status_code]+=1
    print(url.split('?')[0],role,r.status_code,r.headers.get('cache-control'),[x for x in ('QA-A','QA-OUTPUT','poc-runs/','fake observation') if x in r.text],r.json().get('detail',''))
    return r.json()
try:
    while not srv.started and th.is_alive(): time.sleep(.02)
    with httpx.Client(base_url='http://127.0.0.1:'+str(sock.getsockname()[1])) as c:
        before=files()
        get()
        print('cold new files',files().keys()-before.keys())
        before=files()
        get('/api/poc/s1/report')
        print('cold report new files',files().keys()-before.keys(),'empty plan',ps.get_plan('s1'))
        old=seed(1)
        ps.save_plan('s1',{'scenario_id':'s1','generated_at':'QA','items':[]})
        with v._db() as db:
            db.execute('INSERT INTO validation_reports(scenario_id,run_at,report_json) VALUES(?,?,?)',
                ('s1','QA',json.dumps(report)))
        before=files()
        for role in roles:
            get('/api/scenario/s1',role)
            get(t,role)
            get(evidence(old,1),role)
            get('/api/poc/s1/execute/status',role)
            get('/api/validate/s1/report',role)
            get('/api/poc/s1/report',role)
        print('read-only',files()==before,ps.get_plan('s1'))
        assert hashlib.sha256(get(evidence(old))['text'].encode()).hexdigest()==old['evidence'][0]['sha256']
        get(evidence(old)[:-64]+'0'*64)
        f.ir['environment_plan']['hosts'][0].update(image_hint='demo-api',component_mode='substitute',substitute_for='Struts')
        f.ir['evidence'][0]['quote']='QA-B'
        f.ir=store.update('s1',f.ir,bump_version=True)
        s=get()['steps'][0]
        print('changed',s['poc']['scenario_changed'],[(x['target']['kind'],x['quotes'][0]['quote']) for x in (s['planned'],s['poc']['recorded'])])
        second=seed(2)
        get(evidence(old))
        third=seed(2,same=True)
        print('two attempts',get()['steps'][0]['poc'])
        get(evidence(second))
        get(evidence(third))
        get(evidence(seed(3,'flag')))
        get(evidence(seed(4,'extra'),2))
        print('legacy',seed(5,'legacy')['status'],get()['steps'][0]['poc']['recorded'])
        r=seed(6)
        (f.root/r['evidence'][0]['path']).write_bytes(b'changed')
        print('tampered',get()['steps'][0]['poc'])
        get(evidence(r))
        before=files()
        get('/api/poc/s1/report')
        print('warm report changed files',set(files().items())-set(before.items()),ps.get_plan('s1'))
finally:
    srv.should_exit=True
    th.join(5)
    print('stopped',not th.is_alive(),counts)
    d.cleanup()
PY
```

</details>

<details>
<summary>13 條路由身分矩陣與冷 GET／匯出檔快取</summary>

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
    target_host_ref='web',evidence_refs=['q1'])],relations=[],evidence=[dict(id='q1',quote='QA-A')],
    hosts=[dict(id='web')],services=[dict(id='svc',host_ref='web',name='Struts',catalogue_component=component)],
    environment_plan=dict(hosts=[dict(id='web',role='web',image_hint=component,component_mode='real',
        networks=['n'],services=[dict(name='http',port=8080,protocol='tcp')])],networks=[dict(id='n',internal=True)])))
sid=auth.create_user('qa','temporary-only','student')['id']
student={'Authorization':'Bearer '+auth.create_session(sid)['token']}
assert not auth.list_assignments(sid)
import json, hashlib
from app.traceability import step_snapshot
from app.validator import runner as v
from app.validator.test_runner import ValidationRunnerTests
q=ValidationRunnerTests()
report=q._fake_probe_report(f.ir['actions'])[0]
report['scenario_id']='s1'
q.doCleanups()
def account(role):
    i=auth.create_user('qa_'+role,'temporary-only',role)['id']
    if role=='student': auth.assign(i,'s1')
    return {'Authorization':'Bearer '+auth.create_session(i)['token']}
roles={'anon':{},'unassigned':student,'assigned':account('student'),'teacher':account('instructor')}
from pathlib import Path
from fastapi.testclient import TestClient
from app.poc.test_trace import AccessTests
from app.poc import export
c=TestClient(app)
for path in ('trace','report'):
    with tempfile.TemporaryDirectory() as cold:
        with patch.object(config,'DATA_DIR',Path(cold)):
            res=c.get('/api/poc/s1/'+path,headers=roles['teacher'])
            print(path,res.status_code,list(x.name for x in Path(cold).iterdir()))
for role in ('anon','unassigned','assigned'):
    statuses=collections.Counter()
    for method,url in list(AccessTests.ROUTES)+[('GET','/api/poc/s1/trace/evidence')]:
        assert not app.dependency_overrides
        res=c.request(method,url,headers=roles[role])
        statuses[res.status_code]+=1
    print(role,statuses)
fakefile=f.root/'QA-dummy.zip'
fakefile.write_bytes(b'QA')
with patch.object(export,'latest_bundle',return_value=fakefile):
    res=c.get('/api/poc/s1/export/download',headers=roles['teacher'])
    print('file',res.status_code,res.headers.get('Cache-Control'))
d.cleanup()
PY
```

</details>

<details>
<summary>整鏈及報告合成反例</summary>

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
         patch.object(v,'_ATTACK_PROBES',{'vuln-struts2-s2-045':lambda *a:('FAIL' if case=='mixed fail' else 'PASS','QA','fake observation',True)}):
        r=v.run(ir['id'])
        ch=validate_chain(ir['id'],ir,service.build_plan(ir['id'],ir),ps.get_runs(ir['id']))
        print(case,'m9',ch['passes'],'m8',r['levels']['full_chain'],r['full_chain_capped'],r['fidelity']['reproduced'],r['chain_validation'].get('passes'))
        if case in ('mixed','shared','stand-in','prefix','conflict','mixed fail'):
            print([(c['id'],c['status'],c.get('action_ref'),c.get('action_refs'),c.get('supported_by'),c.get('host_ref')) for c in r['checks'] if c['id'].startswith(('attack','action'))])
        return r
from app.poc.chain.test_chain import ArtifactFixture
from app.poc import service, store as ps
f=ArtifactFixture()
f.setUp()
ir=deepcopy(IR)
ir.update(id='s1',hosts=[dict(id='web',role='web')],services=[dict(id='svc',name='Struts',
    host_ref='web',catalogue_component='vuln-struts2-s2-045',cve=['CVE-2017-5638'])],evidence=f.ir['evidence'])
p=ir['environment_plan']
p.pop('verify_blocked')
p['hosts'][1].update(image_hint='vuln-struts2-s2-045',component_mode='real')
ir['actions']=[dict(id='a1',name='QA-one',target_host_ref='web',attack_technique='T1190')]
case='stand-in'
p['hosts'][1].update(substitute_for='QA proprietary product',substitute_basis='user_chosen')
r=fake(ir)
print('subs',r['fidelity']['substitutes_used'])
for c in r['checks']:
    if c['id'] in ('action-a1','attack-1'):
        print(c['id'],c['status'],c['target'],c['observed'])
p['hosts'][1].pop('substitute_for')
p['hosts'][1].pop('substitute_basis')
case='segmentation'
p['verify_blocked']=deepcopy(IR['environment_plan']['verify_blocked'])
with patch.object(v,'_probe_blocked_all_addresses',return_value=('FAIL','QA segmentation failure')):
    fake(ir)
p.pop('verify_blocked')
case='one'
fake(ir)
case='prefix'
ir['actions'][0]['target_host_ref']='host:web'
r=fake(ir)
print('recorded host',r['steps'][0]['host_ref'],'plan host',service._compose_service_ref(ir,service.build_plan('s1',ir)['items'][0]))
ir['actions'][0]['target_host_ref']='web'
ir['actions'].append(dict(id='a2',name='QA-two',target_host_ref='web',attack_technique='T1190'))
ir['relations']=f.ir['relations']
f.ir=ir
p['connections'][0]['reason']='a1 a2'
case='shared'
fake(ir)
case='mixed'
ir['actions'][0]['attack_technique']='T1046'
fake(ir)
case='mixed fail'
fake(ir)
ir['actions'][0]['attack_technique']='T1190'
p['connections'][0]['reason']='a1'
p['connections'].append(dict(p['connections'][0],reason='a2',from_host='db'))
print('plan',[(i['strategy'],i['required_predecessors']) for i in service.build_plan('s1',ir)['items']])
for n,case in enumerate(['missing','no receipt','reverse','pass','wrong host','wrong stages','changed effect','pass after same-time damage','empty'],1):
    job=str(n)*32
    ps.create_job(job,'s1','execute')
    a=f.run_result('a1',job=job,start=20 if case=='reverse' else 0)
    b=f.run_result('a2',job=job)
    if case!='no receipt': f.state_pair(a,b)
    if case in ('wrong host','wrong stages'):
        from app.traceability import step_snapshot
        f.logs[id(a)].update(snapshot=step_snapshot(ir,'s1','a1','db' if case=='wrong host' else 'web','svc'),
                            stages=dict(a['stages'],delivered=case!='wrong stages'),target_ownership_verified=True)
        f.seal(a)
    if case=='changed effect': (f.root/a['evidence'][0]['path']).write_bytes(b'changed')
    if case not in ('missing','empty'): ps.save_run('s1',a)
    if case!='empty': ps.save_run('s1',b)
    ps.set_job_state(job,'done')
    result=fake(ir)
    tr=trace.build_trace('s1')['steps'][0]
    print('M9 report',service.report('s1')['levels']['full_chain'],tr['status'],tr['poc'] and tr['poc']['state'])
f.doCleanups()
PY
```

</details>

<details>
<summary>合法 IR 的跨主機解析反例</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts python -B - <<'PY'
from copy import deepcopy
from app.scenario.graph import validate_ir
from app.validator.test_runner import IR
from app.poc import service
from app.traceability import step_snapshot
ir=deepcopy(IR)
ir['actions']=[dict(id='a1',name='Exploit Struts',target_host_ref='web',attack_technique='T1190',epistemic_status='supported',source='user')]
ir['hosts']=[dict(id='web',role='web',service_refs=['struts']),dict(id='db',role='db')]
ir['services']=[dict(id='struts',name='Apache Struts',host_ref='db',catalogue_component='vuln-struts2-s2-045',cve=['CVE-2017-5638'])]
for h in ir['environment_plan']['hosts']:
 if h['id'] in ('web','db'):h.update(image_hint='vuln-struts2-s2-045',component_mode='real')
print('valid',validate_ir(ir))
i=service._build_item(ir['actions'][0],ir)
print('plan',i['strategy'],i.get('service_ref'),'run-host',service._compose_service_ref(ir,i),
    'trace-host',step_snapshot(ir,ir['id'],'a1',None,i.get('service_ref'))['host_ref'])
PY
```

</details>

<details>
<summary>9 份封存情境、69 個動作的解析比對</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts python -B - <<'PY'
import tempfile,os
tmp=tempfile.TemporaryDirectory()
os.environ.update(CR_DATA_DIR=tmp.name,HOME=tmp.name)
from app import store
from app.planner.topology import build_environment_plan
from app.poc import trace, service
from app.traceability import plan_targets
from app.validator.runner import _host_ref_eq
import ast,subprocess,json,collections
from pathlib import Path
from unittest.mock import patch
from app.traceability import step_snapshot
old=ast.parse(subprocess.check_output(['git','show','8525f8d:apps/api/app/poc/service.py']))
ns=vars(service).copy()
for fun in old.body:
    if getattr(fun,'name','') in ('_service_for','_compose_service_ref','_build_item'):
        exec(compile(ast.Module([fun],type_ignores=[]),'prior','exec'),ns)
counts=collections.Counter()
root=Path('reports/overnight/evidence/scenario-eng/after-r2')
for f in sorted(root.glob('*/02-dependencies.json')):
    top=f.with_name('03-topology.json')
    if not top.is_file(): continue
    ir=json.loads(f.read_text())
    ir['environment_plan']=json.loads(top.read_text())
    counts['scenarios']+=1
    for a in ir['actions']:
        old=ns['_build_item'](a,ir)
        new=service._build_item(a,ir)
        def comp(i,fn): return (i['strategy'],i.get('service_ref'),fn(ir,i))
        before,after=comp(old,ns['_compose_service_ref']),comp(new,service._compose_service_ref)
        counts['actions']+=1
        counts['old poc']+=before[0]=='poc_exec'
        counts['new poc']+=after[0]=='poc_exec'
        counts['changed']+=before!=after
        counts['strategy changed']+=before[0]!=after[0]
        counts['service changed']+=before[1]!=after[1]
        counts['host changed']+=before[2]!=after[2]
        counts['unresolved PoC']+=after[0]=='poc_exec' and not after[2]
        counts['no id']+=not after[2]
        if after[0]=='poc_exec' or before[0]=='poc_exec':
            print(f.parent.name,a['id'],a['name'],a.get('target_host_ref'),before,after,step_snapshot(ir,'qa',a['id'])['target'])
print('archived',counts)
for kind in ('unique','no target','missing plan host','conflicting owner','folded','two services','disabled'):
    host='Web-01' if kind=='folded' else 'web'
    svc=dict(id='struts',host_ref=host,catalogue_component='vuln-struts2-s2-045',name='Apache Struts',cve=['CVE-2017-5638'])
    a=dict(id='a1',name='Exploit Apache Struts',target_host_ref=host,attack_technique='T1190')
    ir=dict(hosts=[dict(id=host,role='server',service_refs=['struts'])],actions=[a],services=[svc],relations=[])
    p=ir['environment_plan']=build_environment_plan(ir)
    if kind=='no target': a.pop('target_host_ref')
    if kind=='missing plan host': p['hosts']=[dict(id='other')]
    if kind=='conflicting owner':
        ir['hosts'].append(dict(id='other',role='server'))
        svc['host_ref']='other'
        p['hosts'].append(dict(id='other'))
    if kind=='two services': ir['services'].append(dict(svc,id='struts2'))
    if kind=='disabled': svc['lab_enabled']=False
    i=service._build_item(a,ir)
    t=step_snapshot(ir,'qa','a1',None,i.get('service_ref'))
    print(kind,'strategy/service/request',comp(i,service._compose_service_ref),'plan host',t['host_ref'])
PY
```

</details>

<details>
<summary>zh-TW／en、四種寬度的 Chromium 回放</summary>

```bash
cd apps/web
export PATH="$HOME/.nvm/versions/node/v22.23.3/bin:$PATH"
node <<'JS'
const {chromium}=require('playwright'),{execFileSync}=require('node:child_process')
const user={username:'QA',role:'instructor',id:1}
const {ir,plan,trace,oldRun,sameTime,later,latest,report,legacy,chain,ev,other,empty}=JSON.parse(execFileSync(process.env.HOME+'/cr-project/.venv/bin/python',['-B','-c',`
import os,tempfile,json
tmp=tempfile.TemporaryDirectory()
os.environ['CR_DATA_DIR']=tmp.name
from app.validator.test_runner import ValidationRunnerTests
from app.poc.test_trace import TraceTests, trace, JOB_A, JOB_B
v=ValidationRunnerTests()
acts=[dict(id='a1',name='QA-discovery',attack_technique='T1046',target_host_ref='web',evidence_refs=['q1']),
      dict(id='a2',name='QA-effect',attack_technique='T1190',target_host_ref='web')]
r=v._fake_probe_report(acts,reason='a1 a2')[0]
legacy=v._fake_probe_report(acts[1:],reason='a2')[0]
assert legacy.pop('full_chain_capped')
for k in ['steps','criteria_version','chain_validation']: legacy.pop(k)
legacy['levels']['full_chain']='PASS'
legacy['scenario_id']=r['scenario_id']='s1'
f=TraceTests()
f.setUp()
f.ir.update(id='s1',name='QA')
a=f.run_in(f.job(JOB_A))
b=f.run_in(JOB_A,'a2')
f.state_pair(a,b)
chain=f.validate([a,b])
assert chain['passes']
f.ir['evidence'][0]['quote']='QA-B'
new=f.run_in(f.job(JOB_B))
new2=f.run_in(JOB_B,'a2')
other=f.validate([new,new2])
assert not other['passes'] and other['per_action']==chain['per_action']
late=f.run_result('a1',status='BLOCKED',job=JOB_A,start=20)
s=f.step()['poc']
data=dict(ir=f.ir,plan=f.plan,trace=trace.build_trace('s1'),oldRun=a,sameTime=new,
    later=late,latest=s,report=r,legacy=legacy,chain=chain,other=other,ev=[f.read(s,i) for i in (0,1)])
f.job('c'*32)
print(json.dumps(dict(**data,empty=trace.build_trace('s1'))))
f.doCleanups()
v.doCleanups()
`],{env:{PATH:'/usr/bin:/bin',PYTHONPATH:'../api:../../packages/contracts'}}))
;(async()=>{
const browser=await chromium.launch({headless:true})
try {
console.log('actual',other.passes,other.transfers,'prior',chain.passes)
let views=0,dialogs=0,errors=0,overflow=0,wrong=0
for (const lang of ['zh-TW','en']) for(const width of [360,390,430,1280]){
 const p=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'})
 p.setDefaultTimeout(4000)
 p.on('pageerror',err=>{console.log(err.message);errors++})
 p.on('dialog',d=>d.accept())
 await p.addInitScript(({lang,user})=>Object.assign(localStorage,{'cr.locale':lang,'cr.auth.user':JSON.stringify(user),'cr.auth.token':'qa','cr.scenario':'s1'}),{lang,user})
 let changed=false
 await p.route('**/*',route=>{
  const path=new URL(route.request().url()).pathname
  if(width===390 && path.endsWith('/chain')) changed=true
  if(changed && path.endsWith('/trace')) return route.fulfill({json:empty})
  if(path.startsWith('/api/')){
   if(path.endsWith('/trace/evidence')){
    const i=Number(new URL(route.request().url()).searchParams.get('index'))
    if(width===430 && i===1) return route.fulfill({status:409,json:{detail:{code:'unavailable',message:'QA'}}})
    const data=width===430 ? {...ev[i],sha256:'b'.repeat(64),text:'QA-OTHER-JOB'} : ev[i]
    return route.fulfill({json:data})
   }
   const data={'/api/auth/me':user,'/api/scenario/s1':ir,'/api/deploy/s1/status':{state:'running'},'/api/validate/s1/report':width===1280?legacy:report,
    '/api/poc/s1/plan':plan,'/api/poc/s1/execute':[width===360?oldRun:width===390?later:sameTime],'/api/poc/s1/chain':chain,'/api/poc/s1/trace':trace}
   return route.fulfill({json:data[path]||{}})
  }
  return route.fulfill({path:path.startsWith('/assets/')?'dist'+path:'dist/index.html'})
 })
 const open=p.getByTestId('trace-open'),dlg=p.getByTestId('trace-dialog')
 async function inspect(btn,label){
  await btn.click()
  await dlg.waitFor()
  if(label==='result'){
   if(width===430) await dlg.getByRole('button').nth(1).waitFor()
   else await dlg.getByTestId('trace-evidence-text').nth(1).waitFor()
   if((await dlg.innerText()).includes('QA-OTHER-JOB')) wrong++
   if(width===430)console.log('stale',lang,(await dlg.innerText()).split('\n').slice(-8))
   await dlg.locator('summary').first().click()
   if(await dlg.locator('details .sr-only').count()!==6)throw Error('stages')
  }
  if(label==='chain' && !(await dlg.innerText()).includes('QA-B'))throw Error('B quote')
  if(label==='probe' && width!==1280 && (await dlg.innerText()).includes('QA-A'))throw Error('wrong attribution')
  dialogs++
  const ov=await p.evaluate(()=>[...document.querySelectorAll('html, main, .page,dialog,.trace-body')].filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>e.tagName+':'+(e.scrollWidth-e.clientWidth)))
  if(ov.length) {overflow++;console.log(lang,width,label,ov)}
  if(width===360 && label==='probe')console.log(lang,label,(await dlg.innerText()).replace(/\s+/g,' '))
  await p.keyboard.press('Escape')
  await dlg.waitFor({state:'detached'})
 }
 await p.goto('http://127.0.0.1/poc')
 await p.locator('.page button.primary').first().click()
 await inspect(open.nth(1),'plan')
 const all=p.getByTestId('poc-select-all')
 await all.click()
 if(await p.locator('.page input:checked').count()) throw Error('select none')
 await all.click()
 if(await p.locator('.page input:checked').count()!==2) throw Error('select all')
 await p.locator('.page button.primary:not(:disabled)').first().click()
 const card=p.getByTestId('poc-result')
 if(width<=390){
  await card.getByTestId('poc-result-unmatched').waitFor()
  if(await card.getByTestId('trace-open').count()) throw Error('wrong result')
 }else await inspect(card.getByTestId('trace-open'),'result')
 if(await p.getByTestId('chain-row').count()) throw Error('premature row')
 await p.locator('.page > .card.flush').nth(2).locator('button.primary').click()
 if(width===390) await p.getByTestId('chain-mismatch').waitFor()
 else await inspect(p.getByTestId('chain-row').first().getByTestId('trace-open'),'chain')
 console.log(lang,width,'rows',await p.getByTestId('chain-row').count(),'verdict',(await p.getByTestId('chain-verdict').innerText()).replace(/\n/g,' '))
 views++
 await p.goto('http://127.0.0.1/report')
 const level=p.getByTestId('level-behavior_repro'),full=p.getByTestId('level-full_chain')
 await level.locator('summary').click()
 if(width===1280){
   await p.getByTestId('report-legacy').waitFor()
   console.log('legacy',lang,await p.getByTestId('chain-legacy').innerText(),await p.locator('.ar-node').count())
 }
 if(width===360)console.log(lang,'replay',await p.locator('.ar-node').allTextContents())
 await inspect(level.getByTestId('trace-open').first(),'probe')
 await p.getByTestId('fidelity-count').first().click()
 if(width===360)console.log('changed substitutes',await p.getByTestId('subs-changed').count())
 await inspect(full.getByTestId('trace-open').last(),'action')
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
<summary>ARTEX 靜態片段比對</summary>

```bash
python3 -B - <<'PY'
import collections, re, subprocess, tarfile, urllib.request, pathlib
rev='5f949de9b40e45f94ffe18f9e902c74b89614d58'
url=f'https://codeload.github.com/BaaRai/ARTEX/tar.gz/{rev}'
diff=subprocess.check_output(['git','diff','-U0','8525f8d..cb27d61','--','apps','packages']).decode()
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

## 複審 681fa8f

**結論：fix first（先修正，再進 Round 2）。** 本節審查 cb27d61..681fa8f；行號對應 681fa8f。只讀原始碼；僅用暫存資料、假部署與回環 API，未呼叫實機 Docker／PVE，也未啟動其他 Agent。

### 1　系統是否仍能運作

| 檢查 | 實際結果 |
|---|---|
| 完整 pytest，假 Docker，排除兩項真 Docker 整合測試 | **1,461 passed、8 skipped、2 deselected、163 subtests passed、0 failed、2 warnings，152.99 秒**。7 項 Docker、1 項 PVE E2E 因實機缺席自動跳過。 |
| 單獨接受測試 | **10 passed、2 warnings，12.69 秒**；與完整 pytest 重疊，不累加。 |
| apps/web typecheck、i18n:check、Vite 暫存建置 | **3/3 成功**。1,810 雙語鍵、46 來源、0 硬編碼檢出；3 個既有 ia.scope.*.hint 未字面引用。Vite 2,184 模組、2.13 秒；主 JS 894.61 kB 體積警告。 |
| 五份可離線 Playwright 規格（auth、inventory-panel、mobile-rwd、motion、qa-fixes） | **37 passed、7 skipped，46.9 秒**。7 項是既已停用的 InstructorAccess 面板案例。排除 qa-fixes 內會呼叫 Docker 的一項；依任務限制未跑需真 Docker 的 full-flow.spec.ts。 |
| 本機 API＋Chromium 假 Farm／假探針 | 額外 Playwright **9 passed，4.1 秒**（與上列重疊）；學生頁啟動 lab、終端 echo QA、提交 FLAG{customer-table}、停止 lab 共 **14 筆 API 回應皆 200**，0 筆呼叫新限權路由。講師 **12/12 頁**（Home、Import、Analysis、Missing、Flow、Deps、Topology、IaC、Deploy、Report、PoC、Exercises）均載入，**0 筆 401/403、0 JS 例外**；假 Deploy down/up、Report run、Trace 對話框成功。fixture 無 PDF 原檔，因此三頁的 source/file 回 404，與權限無關。服務與瀏覽器已停止。 |
| Equifax Struts | 接受測試及本機假探針重驗：a1 仍是 portal 上的 vuln-struts2-s2-045、策略 poc_exec；環境及行為 PASS、full_chain PARTIAL。拒絕猜主機未破壞此情境。 |
| 四種身分與相鄰路由 | 從 app.openapi 實際讀到 **46 條** PoC、驗證、情境、規劃、匯入、IaC／Attack Flow 工作路由；既有 real_access 測試逐條核對匿名、壞權杖、未指派及已指派學生。獨立 TestClient 再驗：GET 單一情境匿名 401、未指派學生 403、已指派學生 200 且**只含 id/name/view**、講師 200 且可讀完整 IR；成功回應 no-store。 |
| 冷 GET、ZIP、雙語追溯 | 冷 GET trace **200、建立 0 檔案**；講師下載假 ZIP **200、no-store、22 bytes**。舊鏈 PASS／新鏈交接失敗但兩步皆 PASS 的中英文 390 px 回放：**2/2 顯示不符提示、0 個整鏈標頭、0 列**。三列替代品回放：中英文各有一個個別差異、一個共享差異，均只顯示一次。 |
| 檢查邊界 | git diff --check cb27d61..681fa8f 通過；未跑真 Docker/PVE 部署、真 payload、infra 工具實機流程。 |

### 2　前次項目複核及新矛盾

前次 **P0 引文旁路已關閉**：routers/scenario.py:19–22,59–81 將單一情境 GET 拆成角色過濾讀取；完整 IR 只有講師可見。routers/planning.py:18–22、routers/ingest.py:27–32、routers/iac.py:1–9、routers/attackflow.py:8–20，以及 routers/poc.py、routers/validate.py 都用同一講師依賴。學生 Shell 不載入 ScenarioProvider（App.tsx:207–216），實際學生操作不呼叫這批路由；講師十二頁無 401/403。

前次 **P1 主機、日誌及整鏈錯配已關閉（所測反例）**：traceability.py:105–137 的 run_host 拒絕 service.host_ref 與 action host 相反的服務；poc/service.py:217–231 與 poc/runner/runner.py:91–106,327–336 使用相同答案。有效但衝突的 IR 仍可通過 schema，計畫改為 not_executable、沒有服務；強行送 db 的測試在所有權閘前 BLOCKED。poc/chain/evidence.py:120–201 把封存主機、階段、所有權與結果列不一致的日誌當成無法核對；三種已重新封雜湊的反例都使模組 9 不通過、模組 8 full_chain 最高 PARTIAL，PoC report 與 Trace 不再顯示 PASS。手動交叉檢查含缺前置、缺交接收據、逆序、效果檔變更及完整通過情境。pages/PocPage.tsx:377–384,545–548,799–820 只用 Trace 同次讀取的整鏈判定畫標頭／列；兩語瀏覽器的舊批 PASS 反例均被遮蔽。論文海報的 probe 只表示技術觀測；模組 8 不能獨自宣稱整鏈 PASS，與此不矛盾。

前次 **P2 三項已關閉（所測反例）**：deploy/manager.py:91–101 在資料庫不存在時直接回空，冷 Trace GET 不建檔；routers/poc.py:132–143 在 FileResponse 自身加 no-store；pages/ReportPage.tsx:255–258,350–375 恢復每個替代品當次記錄的差異，重複差異只列一次。先前去重的 PlanTable 指路句、四個重複跳轉的計數按鈕及 Report 的第二張替代品卡也已刪併。

**新阻擋 P0：Deploy 仍可由未登入者及學生操控。** routers/deploy.py:13,54–83,106–131 沒有身分依賴；匿名、未指派及已指派學生呼叫 POST /api/deploy/s1/down，在 manager.do_down 被假函式取代時均獲 **200**，證明請求已進入生命週期函式。匿名 GET records 也獲 200；routers/deploy.py:134–163 的 WebSocket 匿名可連並收到 replay。測試沒有碰真部署。poc/test_trace.py:535–545 的路由矩陣未包含 /api/deploy。**意見：/api/deploy 全部 HTTP 路由及 events WebSocket 應限講師**；up 的 test_approved 和拓樸核准是操作條件，不能代替身分驗證。down 沒有這兩道條件，因此目前是實際的未授權下架入口。修正後需重跑學生／講師及部署流程。

**新阻擋 P1：示範腳本的一步驟登入權杖沒有傳入。** scripts/e2e_demo.sh:16–22 只把 Bearer 權杖加在 shell 的 curl 函式；:35–45 的獨立 Python urllib PATCH /api/scenario/{id}/relations/{id} 未帶 Authorization。對現行路由做同形狀、無權杖的 PATCH 實測 **401**；腳本會印出 confirm failed 並繼續，依賴關係未確認，後續拓樸／部署結果可能錯誤。補上權杖傳遞並讓這步失敗時停止腳本。此輪未執行整份 e2e_demo.sh，因其後段需真 Docker。tools/infra-validation/lifecycle_probe.py:64–68、repeat_up_probe.py:43–47 加入的 allow_instructor 在 TestClient 驗證後將同一 IaC GET 從 401 推進到 404（測試情境不存在），兩檔 AST 和腳本 bash -n 均通過；實際 infra 工具仍需 Docker，沒有執行。

### 3　剩餘冗餘與雙語

| 級別 | 位置 | 建議刪除或合併 |
|---|---|---|
| P3 | apps/web/src/pages/PocPage.tsx:91–96,114–115,123–130,137–138 | 刪除計畫表的「預期證據」整欄：poc_exec 列是空白，not_executable 的原因已在策略欄，共通判準在表下；只剩 config_check 的個別原因。把該原因放在策略欄下，保留表下每策略一次的判準。 |
| P3 | apps/api/app/validator/runner.py:507–510；apps/web/src/pages/ReportPage.tsx:364–374；apps/web/src/i18n/zh-TW.ts:306、en.ts:307 | 沒有自訂差異時，後端產生的「不重現原軟體／弱點」預設差異與表下通用警語說同一限制。保留有資訊量的逐項差異；對預設通用句只顯示一次，並保持原產品／替代品名稱在列內。 |

新 Trace 視窗未發現另一次重述相同結果的面板；計畫與實測分列、原產品與替代品、已測與僅計畫的標籤保留不同資訊。zh-TW／en 的鍵和參數一致，兩語整鏈與替代品回放未見不同判定。上表是仍可省去的內容，不影響本輪 P0/P1 放行判定。

### 4　ARTEX 與重現指令

以 ARTEX 指定提交 5f949de9b40e45f94ffe18f9e902c74b89614d58 的原始碼封存靜態比對本次 apps/、packages/ 新增區塊：3,044 個一般檔、2,862 個程式／配置檔、4,778 個相異 32 token 視窗，**0 命中**。未見複製或加入 AGPL 程式；短片段與改寫不在此檢查保證內。

以下指令均從本 worktree 根目錄執行；長的合成測試使用暫存目錄。主測試命令及反例驅動器逐字列於下方，便於重跑。測試數字重疊，不應相加。

<details>
<summary>完整 pytest（假 Docker；兩項真 Docker deselect）</summary>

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
<summary>接受測試（10 passed）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
import os, subprocess, tempfile, pytest
tmp=tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name,TMPDIR=tmp.name,CR_DATA_DIR=tmp.name+'/data')
real=subprocess.run
def offline(argv,*a,**kw):
    if isinstance(argv,(list,tuple)) and os.path.basename(argv[0])=='docker':
        return subprocess.CompletedProcess(argv,127,'','Docker disabled for review')
    return real(argv,*a,**kw)
subprocess.run=offline
raise SystemExit(pytest.main(['-q','-rs','-p','no:cacheprovider','tests/acceptance']))
PY
```

</details>

<details>
<summary>前端三項檢查</summary>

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
<summary>五份離線 Playwright 規格（37 passed、7 skipped）</summary>

```bash
python3 -B - <<'PY'
import os, subprocess, tempfile, socket
from pathlib import Path
with tempfile.TemporaryDirectory(prefix='artex-r1d-') as d:
    root=Path(d)
    (root/'empty.env').write_text('')
    def port():
        with socket.socket() as s:
            s.bind(('127.0.0.1',0))
            return s.getsockname()[1]
    api=port(); web=port(); llm=port()
    env=os.environ.copy()
    env.update(CR_VENV=str(Path.home()/'cr-project/.venv'),CR_ENV_FILE=str(root/'empty.env'),
        CR_DATA_DIR=str(root/'data'),CR_E2E_LLM='fixed',CR_E2E_API_PORT=str(api),
        CR_E2E_WEB_PORT=str(web),CR_E2E_LLM_PORT=str(llm),
        CR_VITE_CACHE_DIR=str(root/'vite'),CR_E2E_ARTIFACTS=str(root/'artifacts'),
        PLAYWRIGHT_BROWSERS_PATH=str(Path.home()/'.cache/ms-playwright'),
        PATH=str(Path.home()/'.nvm/versions/node/v22.23.3/bin')+':'+env['PATH'])
    cmd=['node_modules/.bin/playwright','test','e2e/auth.spec.ts','e2e/inventory-panel.spec.ts',
         'e2e/mobile-rwd.spec.ts','e2e/motion.spec.ts','e2e/qa-fixes.spec.ts',
         '--grep-invert','版本依據與平台閘道','--reporter=list','--output='+str(root/'output')]
    print('CMD', ' '.join(cmd),flush=True)
    print('PORTS',api,web,llm,flush=True)
    raise SystemExit(subprocess.call(cmd,cwd='apps/web',env=env,timeout=540))
PY
```

</details>

<details>
<summary>回環 API、十二頁、學生 lab／旗標、Equifax（另 9 Playwright passed）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:$HOME/.nvm/versions/node/v22.23.3/bin:/usr/bin:/bin" CR_VENV="$HOME/cr-project/.venv" PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright" PYTHONPATH=apps/api:packages/contracts:tests/acceptance PYTHONDONTWRITEBYTECODE=1 python -u - <<'PY'
import os,tempfile,pytest,subprocess,threading,socket,time,json,uvicorn
from pathlib import Path
d=tempfile.TemporaryDirectory()
root=Path(d.name)
os.environ.update(CR_DATA_DIR=d.name,TMPDIR=d.name,HOME=d.name,CR_ALLOWED_CIDRS='127.0.0.1/32')
import test_platform_acceptance as a
from app.poc import service,trace
from app.validator import runner as v
from app.main import app
mp=pytest.MonkeyPatch()
gen=a.platform.__wrapped__(root,mp)
f=next(gen)
teach=f.as_user('teach')
sid,generated=a.prepare(teach)
ir=a.store.get(sid)
a.assign(teach,sid,'alice')
plan=a.ok(teach.post('/api/poc/'+sid+'/plan'))
print('Equifax IR',[(s.get('id'),s.get('name'),s.get('host_ref'),s.get('cve')) for s in ir['services']])
print('plan',[(i['action_id'],i['strategy'],i.get('service_ref'),service._compose_service_ref(ir,i),i.get('not_executable_reason')) for i in plan['items']])
print('trace',[(s['action_id'],s['planned']['host_ref'],s['planned']['target'],s['planned']['service']) for s in trace.build_trace(sid)['steps']])
print('generated',[(h['id'],h.get('image_hint')) for h in ir['environment_plan']['hosts']])
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi import HTTPException
from app.deploy import manager as m
state={'state':'running','backend':'local-docker','ok':True,'containers':[]}
def change(s):
    state['state']=s
    return dict(state)
for key,fn in dict(do_status=lambda *a:dict(state),deploy_preflight=lambda *a:dict(state),
    do_health=lambda *a:dict(state),do_up=lambda *a:change('running'),do_down=lambda *a:change('not_created'),
    records=lambda *a:[],vulnerable_hosts=lambda *a:[],
    compose_ps_result=lambda *a:dict(returncode=0,stdout=json.dumps([dict(Service=h['id'],State='running')
        for h in ir['environment_plan']['hosts']])),
    probe_in_service=lambda *a,**k:dict(returncode=0,stdout='CONNECTED',stderr=''),
    exec_in_service=lambda *a,**k:dict(returncode=0,stdout='python-runtime-ok accepting connections 16.16',stderr='')).items():
    mp.setattr(m,key,fn)
mp.setattr(v,'_attack_isolation_ok',lambda *a:(True,'QA'))
mp.setattr(v,'_ATTACK_PROBES',{'vuln-struts2-s2-045':lambda *a:('PASS','QA','fake observation',True)})
mp.setattr(v,'_probe_blocked_all_addresses',lambda *a:('PASS','QA'))
report=a.ok(teach.post(f'/api/validate/{sid}/run'))
print('validation',report['levels'],report['fidelity']['reproduced'])
subprocess.check_call(['node_modules/.bin/vite','build','--outDir',str(root/'dist')],cwd='apps/web')
app.mount('/assets',StaticFiles(directory=str(root/'dist'/'assets')))
@app.get('/{page:path}')
def web(page):
    if page.startswith('api/'): raise HTTPException(404)
    return FileResponse(str(root/'dist'/'index.html'))
sock=socket.socket()
sock.bind(('127.0.0.1',0))
port=str(sock.getsockname()[1])
srv=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',log_level='error',timeout_graceful_shutdown=2))
th=threading.Thread(target=srv.run,kwargs={'sockets':[sock]},daemon=True)
th.start()
os.environ.update(CR_E2E_API_PORT=port,CR_E2E_WEB_PORT=port,CR_E2E_SCENARIO=sid,CR_VITE_CACHE_DIR=d.name+'/cache',
    CR_E2E_ARTIFACTS=d.name+'/evidence',npm_config_cache=d.name+'/npm')
try:
    while not srv.started and th.is_alive(): time.sleep(.02)
    assert srv.started
    cmd=['node_modules/.bin/playwright','test','e2e/auth.spec.ts','e2e/mobile-rwd.spec.ts','--grep','login:|deploy|PoC page',
         '--reporter=list','--output='+d.name+'/output','--timeout=20000']
    print('spec exit',subprocess.call(cmd,cwd='apps/web',timeout=200))
    js=r"""
const {chromium}=require('playwright')
const baseURL='http://127.0.0.1:'+process.env.CR_E2E_WEB_PORT
;(async()=>{
 const browser=await chromium.launch({headless:true})
 try {
  for (const [name,lang,width] of [['alice','zh-TW',390],['teach','en',1280]]){
   const p=await browser.newPage({baseURL,viewport:{width,height:890},reducedMotion:'reduce'})
   p.setDefaultTimeout(9000)
   p.on('dialog',d=>d.accept())
   const api=[],errors=[]
   p.on('pageerror',e=>errors.push(e.message))
   p.on('response',r=>{if(r.url().includes('/api/'))api.push([r.request().method(),new URL(r.url()).pathname,r.status()])})
   const res=await p.request.post('/api/auth/login',{data:{username:name,password:name+'-pass'}})
   const u=await res.json()
   await p.addInitScript(({lang,u,sid})=>Object.assign(localStorage,{'cr.locale':lang,'cr.scenario':sid,
     'cr.auth.token':u.token,'cr.auth.user':JSON.stringify(u)}),{lang,u,sid:process.env.CR_E2E_SCENARIO})
   try {
    if(name==='alice'){
     await p.goto('/student')
     await p.locator('.lab-actions button.primary').first().click()
     await p.getByTestId('lab-terminal').waitFor()
     const command=p.locator('#lab-term-input')
     await command.fill('echo QA')
     await Promise.all([p.waitForResponse(r=>r.url().endsWith('/lab/exec')),command.press('Enter')])
     const flag=p.locator('#flag-input')
     await flag.fill('FLAG{customer-table}')
     await flag.press('Enter')
     await p.getByTestId('flag-solved').waitFor()
     await p.locator('.lab-actions button.danger').click()
     await p.locator('.lab-actions button.primary').first().waitFor()
     if(api.some(a=>a[1].startsWith('/api/poc/')||a[1].startsWith('/api/validate/'))) throw Error('wrong endpoint')
    }else{
     for(const route of ['/','/import','/analysis','/missing','/flow','/deps','/topology','/iac','/deploy','/report','/poc','/exercises']){
       const start=api.length
       await p.goto(route)
       await p.locator('main.main').waitFor()
       await p.waitForTimeout(300)
       const calls=api.slice(start)
       const refused=calls.filter(x=>x[2]===401||x[2]===403)
       console.log('PAGE',route,'HTTP',calls.map(x=>x[1]+':'+x[2]).join(','),'REFUSED',refused.length)
       if(refused.length)throw Error('stage denied '+route)
     }
     await p.goto('/deploy')
     await p.locator('.placement-panel').waitFor()
     for(const [sel,act] of [['danger','down'],['primary','up']]){
       const [res]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/'+act)),p.locator('.page button.'+sel).first().click()])
       if(!res.ok()) throw Error('deploy HTTP '+res.status())
     }
     await p.goto('/report')
     await p.getByTestId('level-full_chain').waitFor()
     const [rr]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/run')),p.locator('.page button').first().click()])
     if(!rr.ok())throw Error('report HTTP '+rr.status())
     await p.getByTestId('level-full_chain').getByTestId('trace-open').last().click()
     await p.getByTestId('trace-dialog').waitFor()
    }
   }finally{console.log(name,'API',api.map(a=>a[1].split('/').pop()+'='+a[2]),'errors',errors)}
   if(errors.length||api.some(a=>a[2]>=400 && !(a[2]===404 && a[1].endsWith('/source/file'))))throw Error('flow error')
   await p.close()
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
"""
    browser_exit=subprocess.call(['node','-e',js],cwd='apps/web',timeout=80)
    print('browser exit',browser_exit)
    assert browser_exit==0
    print('lab idle',a.provisioning.wait_idle(20),'empty',not a.lab_vms(f.farm))
finally:
    srv.should_exit=True
    th.join(8)
    print('stopped',not th.is_alive())
    gen.close()
    mp.undo()
    d.cleanup()
PY
```

</details>

<details>
<summary>46 路由矩陣、Deploy 下架旁路、冷讀與 ZIP</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
import os,tempfile,copy
from pathlib import Path
from unittest.mock import patch
with tempfile.TemporaryDirectory(prefix='artex-r1d-access-') as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.main import app
 from app import store,store_auth,config
 from app.deploy import manager
 from app.poc import export
 from app.validator.test_runner import IR
 from fastapi.testclient import TestClient
 ir=copy.deepcopy(IR);ir['id']='s1';ir['name']='QA'
 ir['evidence']=[{'id':'q1','quote':'QA-SECRET'}]
 store.create(ir)
 ids={role:store_auth.create_user('qa_'+role,'temporary-only',role)['id'] for role in ('instructor','student')}
 assigned=store_auth.create_user('qa_assigned','temporary-only','student')['id']
 store_auth.assign(assigned,'s1')
 h=lambda i:{'Authorization':'Bearer '+store_auth.create_session(i)['token']}
 roles={'anon':{},'unassigned':h(ids['student']),'assigned':h(assigned),'instructor':h(ids['instructor'])}
 c=TestClient(app)
 prefixes=('/api/poc/','/api/validate/','/api/scenario/','/api/planning/','/api/ingest/','/api/iac/')
 routes=sorted((m,p) for p,ms in app.openapi()['paths'].items() if p.startswith(prefixes) for m in ms)
 print('scenario-work mounted routes',len(routes))
 for who,headers in roles.items():
  for path in ('/api/scenario/s1','/api/scenario/list','/api/ingest/attackflow/import'):
   method='POST' if 'import' in path else 'GET'
   r=c.request(method,path,headers=headers)
   print(who,method,path,r.status_code,r.headers.get('Cache-Control'),sorted(r.json()) if r.status_code==200 and path.endswith('/s1') else '')
  if who!='anon' and who!='instructor':
   assert c.get('/api/scenario/s1',headers=headers).status_code==(200 if who=='assigned' else 403)
 assert c.get('/api/scenario/s1',headers=roles['assigned']).json()=={'id':'s1','name':'QA','view':'student'}
 assert c.get('/api/scenario/s1',headers=roles['instructor']).json()['evidence'][0]['quote']=='QA-SECRET'
 print('overrides',app.dependency_overrides)
 with patch.object(manager,'do_down',return_value={'ok':True,'state':'stopped'}):
  for who in ('anon','unassigned','assigned'):
   r=c.post('/api/deploy/s1/down',headers=roles[who])
   print('deploy down',who,r.status_code,r.json())
 with tempfile.TemporaryDirectory(prefix='artex-r1d-cold-') as cold:
  with patch.object(config,'DATA_DIR',Path(cold)),patch.object(store,'get',return_value=ir):
   r=c.get('/api/poc/s1/trace',headers=roles['instructor'])
   print('cold trace',r.status_code,sorted(p.name for p in Path(cold).iterdir()))
 bundle=Path(d)/'b.zip';bundle.write_bytes(b'PK\x05\x06'+b'\0'*18)
 with patch.object(export,'latest_bundle',return_value=bundle):
  r=c.get('/api/poc/s1/export/download',headers=roles['instructor'])
  print('zip',r.status_code,r.headers.get('Cache-Control'),len(r.content))
PY
```

</details>

<details>
<summary>Deploy records／WebSocket 匿名反例</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python - <<'PY'
import os,tempfile
from unittest.mock import patch
with tempfile.TemporaryDirectory() as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.main import app
 from app.deploy import manager
 from fastapi.testclient import TestClient
 c=TestClient(app)
 with patch.object(manager,'records',return_value=[{'action':'down','details':{'reason':'QA'}}]):
  r=c.get('/api/deploy/s1/records')
  print('anonymous records',r.status_code,r.json())
 with c.websocket_connect('/api/deploy/s1/events') as ws:
  event=ws.receive_json()
  print('anonymous websocket',event['type'],len(event['events']))
PY
```

</details>

<details>
<summary>雜湊日誌與整鏈反例</summary>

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
         patch.object(v,'_ATTACK_PROBES',{'vuln-struts2-s2-045':lambda *a:('FAIL' if case=='mixed fail' else 'PASS','QA','fake observation',True)}):
        r=v.run(ir['id'])
        ch=validate_chain(ir['id'],ir,service.build_plan(ir['id'],ir),ps.get_runs(ir['id']))
        print(case,'m9',ch['passes'],'m8',r['levels']['full_chain'],r['full_chain_capped'],r['fidelity']['reproduced'],r['chain_validation'].get('passes'))
        if case in ('mixed','shared','stand-in','prefix','conflict','mixed fail'):
            print([(c['id'],c['status'],c.get('action_ref'),c.get('action_refs'),c.get('supported_by'),c.get('host_ref')) for c in r['checks'] if c['id'].startswith(('attack','action'))])
        return r
from app.poc.chain.test_chain import ArtifactFixture
from app.poc import service, store as ps
f=ArtifactFixture()
f.setUp()
ir=deepcopy(IR)
ir.update(id='s1',hosts=[dict(id='web',role='web')],services=[dict(id='svc',name='Struts',
    host_ref='web',catalogue_component='vuln-struts2-s2-045',cve=['CVE-2017-5638'])],evidence=f.ir['evidence'])
p=ir['environment_plan']
p.pop('verify_blocked')
p['hosts'][1].update(image_hint='vuln-struts2-s2-045',component_mode='real')
ir['actions']=[dict(id='a1',name='QA-one',target_host_ref='web',attack_technique='T1190')]
case='stand-in'
p['hosts'][1].update(substitute_for='QA proprietary product',substitute_basis='user_chosen')
r=fake(ir)
print('subs',r['fidelity']['substitutes_used'])
for c in r['checks']:
    if c['id'] in ('action-a1','attack-1'):
        print(c['id'],c['status'],c['target'],c['observed'])
p['hosts'][1].pop('substitute_for')
p['hosts'][1].pop('substitute_basis')
case='segmentation'
p['verify_blocked']=deepcopy(IR['environment_plan']['verify_blocked'])
with patch.object(v,'_probe_blocked_all_addresses',return_value=('FAIL','QA segmentation failure')):
    fake(ir)
p.pop('verify_blocked')
case='one'
fake(ir)
case='prefix'
ir['actions'][0]['target_host_ref']='host:web'
r=fake(ir)
print('recorded host',r['steps'][0]['host_ref'],'plan host',service._compose_service_ref(ir,service.build_plan('s1',ir)['items'][0]))
ir['actions'][0]['target_host_ref']='web'
ir['actions'].append(dict(id='a2',name='QA-two',target_host_ref='web',attack_technique='T1190'))
ir['relations']=f.ir['relations']
f.ir=ir
p['connections'][0]['reason']='a1 a2'
case='shared'
fake(ir)
case='mixed'
ir['actions'][0]['attack_technique']='T1046'
fake(ir)
case='mixed fail'
fake(ir)
ir['actions'][0]['attack_technique']='T1190'
p['connections'][0]['reason']='a1'
p['connections'].append(dict(p['connections'][0],reason='a2',from_host='db'))
print('plan',[(i['strategy'],i['required_predecessors']) for i in service.build_plan('s1',ir)['items']])
for n,case in enumerate(['missing','no receipt','reverse','pass','wrong host','wrong stages','changed effect','pass after same-time damage','empty'],1):
    job=str(n)*32
    ps.create_job(job,'s1','execute')
    a=f.run_result('a1',job=job,start=20 if case=='reverse' else 0)
    b=f.run_result('a2',job=job)
    if case!='no receipt': f.state_pair(a,b)
    if case in ('wrong host','wrong stages'):
        from app.traceability import step_snapshot
        f.logs[id(a)].update(snapshot=step_snapshot(ir,'s1','a1','db' if case=='wrong host' else 'web','svc'),
                            stages=dict(a['stages'],delivered=case!='wrong stages'),target_ownership_verified=True)
        f.seal(a)
    if case=='changed effect': (f.root/a['evidence'][0]['path']).write_bytes(b'changed')
    if case not in ('missing','empty'): ps.save_run('s1',a)
    if case!='empty': ps.save_run('s1',b)
    ps.set_job_state(job,'done')
    result=fake(ir)
    tr=trace.build_trace('s1')['steps'][0]
    print('M9 report',service.report('s1')['levels']['full_chain'],tr['status'],tr['poc'] and tr['poc']['state'])
f.doCleanups()
PY
```

</details>

<details>
<summary>主機解析反例</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts python -B - <<'PY'
from copy import deepcopy
from app.scenario.graph import validate_ir
from app.validator.test_runner import IR
from app.poc import service
from app.traceability import step_snapshot
ir=deepcopy(IR)
ir['actions']=[dict(id='a1',name='Exploit Struts',target_host_ref='web',attack_technique='T1190',epistemic_status='supported',source='user')]
ir['hosts']=[dict(id='web',role='web',service_refs=['struts']),dict(id='db',role='db')]
ir['services']=[dict(id='struts',name='Apache Struts',host_ref='db',catalogue_component='vuln-struts2-s2-045',cve=['CVE-2017-5638'])]
for h in ir['environment_plan']['hosts']:
 if h['id'] in ('web','db'):h.update(image_hint='vuln-struts2-s2-045',component_mode='real')
print('valid',validate_ir(ir))
i=service._build_item(ir['actions'][0],ir)
print('plan',i['strategy'],i.get('service_ref'),'run-host',service._compose_service_ref(ir,i),
    'trace-host',step_snapshot(ir,ir['id'],'a1',None,i.get('service_ref'))['host_ref'])
PY
```

</details>

<details>
<summary>雙語跨批整鏈標頭</summary>

```bash
python3 -B - <<'PY'
import os,subprocess,tempfile
from pathlib import Path
with tempfile.TemporaryDirectory(prefix='artex-r1d-ui-') as d:
 env=os.environ.copy()
 env['PATH']=str(Path.home()/'.nvm/versions/node/v22.23.3/bin')+':'+env['PATH']
 env['CR_REVIEW_DIST']=d+'/dist'
 env['CR_VITE_CACHE_DIR']=d+'/vite'
 subprocess.check_call(['node_modules/.bin/vite','build','--outDir',d+'/dist'],cwd='apps/web',env=env,stdout=subprocess.DEVNULL)
 script="const {chromium}=require('playwright'),{execFileSync}=require('node:child_process')\nconst user={username:'QA',role:'instructor',id:1}\nconst {ir,plan,trace,oldRun,sameTime,later,latest,report,legacy,chain,ev,other,empty}=JSON.parse(execFileSync(process.env.HOME+'/cr-project/.venv/bin/python',['-B','-c',`\nimport os,tempfile,json\ntmp=tempfile.TemporaryDirectory()\nos.environ['CR_DATA_DIR']=tmp.name\nfrom app.validator.test_runner import ValidationRunnerTests\nfrom app.poc.test_trace import TraceTests, trace, JOB_A, JOB_B\nv=ValidationRunnerTests()\nacts=[dict(id='a1',name='QA-discovery',attack_technique='T1046',target_host_ref='web',evidence_refs=['q1']),\n      dict(id='a2',name='QA-effect',attack_technique='T1190',target_host_ref='web')]\nr=v._fake_probe_report(acts,reason='a1 a2')[0]\nlegacy=v._fake_probe_report(acts[1:],reason='a2')[0]\nassert legacy.pop('full_chain_capped')\nfor k in ['steps','criteria_version','chain_validation']: legacy.pop(k)\nlegacy['levels']['full_chain']='PASS'\nlegacy['scenario_id']=r['scenario_id']='s1'\nf=TraceTests()\nf.setUp()\nf.ir.update(id='s1',name='QA')\na=f.run_in(f.job(JOB_A))\nb=f.run_in(JOB_A,'a2')\nf.state_pair(a,b)\nchain=f.validate([a,b])\nassert chain['passes']\nf.ir['evidence'][0]['quote']='QA-B'\nnew=f.run_in(f.job(JOB_B))\nnew2=f.run_in(JOB_B,'a2')\nother=f.validate([new,new2])\nassert not other['passes'] and other['per_action']==chain['per_action']\nlate=f.run_result('a1',status='BLOCKED',job=JOB_A,start=20)\ns=f.step()['poc']\ndata=dict(ir=f.ir,plan=f.plan,trace=trace.build_trace('s1'),oldRun=a,sameTime=new,\n    later=late,latest=s,report=r,legacy=legacy,chain=chain,other=other,ev=[f.read(s,i) for i in (0,1)])\nf.job('c'*32)\nprint(json.dumps(dict(**data,empty=trace.build_trace('s1'))))\nf.doCleanups()\nv.doCleanups()\n`],{env:{PATH:'/usr/bin:/bin',PYTHONPATH:'../api:../../packages/contracts'}}))\nconst fs=require('node:fs'),path=require('node:path')\n;(async()=>{\n const b=await chromium.launch({headless:true})\n try{\n  console.log('fixture old/current',chain.passes,trace.chain.passes,chain.per_action.map(x=>x.status),trace.steps.map(x=>x.status))\n  for(const lang of ['zh-TW','en']){\n   const p=await b.newPage({viewport:{width:390,height:850},reducedMotion:'reduce'})\n   p.setDefaultTimeout(6000)\n   p.on('pageerror',e=>{throw e})\n   await p.addInitScript(({lang,user})=>Object.assign(localStorage,{'cr.locale':lang,'cr.auth.user':JSON.stringify(user),'cr.auth.token':'qa','cr.scenario':'s1'}),{lang,user})\n   await p.route('**/*',route=>{\n    const path=new URL(route.request().url()).pathname\n    if(path.startsWith('/api/')){\n     const data={'/api/auth/me':user,'/api/scenario/s1':ir,'/api/deploy/s1/status':{state:'running'},'/api/validate/s1/report':report,\n      '/api/poc/s1/plan':plan,'/api/poc/s1/chain':chain,'/api/poc/s1/trace':trace}\n     return route.fulfill({json:data[path]||{}})\n    }\n    return route.fulfill({path:path.startsWith('/assets/')?process.env.CR_REVIEW_DIST+path:require('node:path').join(process.env.CR_REVIEW_DIST,'index.html')})\n   })\n   await p.goto('http://127.0.0.1/poc')\n   await p.locator('.page button.primary').first().click()\n   await p.locator('.page > .card.flush').nth(2).locator('button.primary').click()\n   await p.getByTestId('chain-mismatch').waitFor()\n   const header=await p.getByTestId('chain-verdict').count()\n   const rows=await p.getByTestId('chain-row').count()\n   console.log(lang,'mismatch',await p.getByTestId('chain-mismatch').count(),'header',header,'rows',rows)\n   if(header||rows)throw Error('stale chain displayed')\n   await p.close()\n  }\n }finally{await b.close()}\n})().catch(e=>{console.error(e);process.exitCode=1})\n"
 raise SystemExit(subprocess.call(['node','-e',script],cwd='apps/web',env=env))
PY
```

</details>

<details>
<summary>雙語逐項／共享替代差異</summary>

```bash
python3 -B - <<'PY'
import os,subprocess,tempfile
from pathlib import Path
with tempfile.TemporaryDirectory(prefix='artex-r1d-diff-') as d:
 env=os.environ.copy()
 env['PATH']=str(Path.home()/'.nvm/versions/node/v22.23.3/bin')+':'+env['PATH']
 env['CR_REVIEW_DIST']=d+'/dist'
 env['CR_VITE_CACHE_DIR']=d+'/vite'
 subprocess.check_call(['node_modules/.bin/vite','build','--outDir',d+'/dist'],cwd='apps/web',env=env,stdout=subprocess.DEVNULL)
 script="const {chromium}=require('playwright'),{execFileSync}=require('node:child_process')\nconst user={username:'QA',role:'instructor',id:1}\nconst {ir,plan,trace,oldRun,sameTime,later,latest,report,legacy,chain,ev,other,empty}=JSON.parse(execFileSync(process.env.HOME+'/cr-project/.venv/bin/python',['-B','-c',`\nimport os,tempfile,json\ntmp=tempfile.TemporaryDirectory()\nos.environ['CR_DATA_DIR']=tmp.name\nfrom app.validator.test_runner import ValidationRunnerTests\nfrom app.poc.test_trace import TraceTests, trace, JOB_A, JOB_B\nv=ValidationRunnerTests()\nacts=[dict(id='a1',name='QA-discovery',attack_technique='T1046',target_host_ref='web',evidence_refs=['q1']),\n      dict(id='a2',name='QA-effect',attack_technique='T1190',target_host_ref='web')]\nr=v._fake_probe_report(acts,reason='a1 a2')[0]\nlegacy=v._fake_probe_report(acts[1:],reason='a2')[0]\nassert legacy.pop('full_chain_capped')\nfor k in ['steps','criteria_version','chain_validation']: legacy.pop(k)\nlegacy['levels']['full_chain']='PASS'\nlegacy['scenario_id']=r['scenario_id']='s1'\nf=TraceTests()\nf.setUp()\nf.ir.update(id='s1',name='QA')\na=f.run_in(f.job(JOB_A))\nb=f.run_in(JOB_A,'a2')\nf.state_pair(a,b)\nchain=f.validate([a,b])\nassert chain['passes']\nf.ir['evidence'][0]['quote']='QA-B'\nnew=f.run_in(f.job(JOB_B))\nnew2=f.run_in(JOB_B,'a2')\nother=f.validate([new,new2])\nassert not other['passes'] and other['per_action']==chain['per_action']\nlate=f.run_result('a1',status='BLOCKED',job=JOB_A,start=20)\ns=f.step()['poc']\ndata=dict(ir=f.ir,plan=f.plan,trace=trace.build_trace('s1'),oldRun=a,sameTime=new,\n    later=late,latest=s,report=r,legacy=legacy,chain=chain,other=other,ev=[f.read(s,i) for i in (0,1)])\nf.job('c'*32)\nprint(json.dumps(dict(**data,empty=trace.build_trace('s1'))))\nf.doCleanups()\nv.doCleanups()\n`],{env:{PATH:'/usr/bin:/bin',PYTHONPATH:'../api:../../packages/contracts'}}))\n;(async()=>{\n const browser=await chromium.launch({headless:true})\n try{\n  const data=structuredClone(report)\n  data.fidelity.substitutes_used=[\n   {service_ref:'web',real:'Original A',substitute:'Demo X',difference:'QA-unique'},\n   {service_ref:'db',real:'Original B',substitute:'Demo Y',difference:'QA-shared'},\n   {service_ref:'other',real:'Original C',substitute:'Demo Z',difference:'QA-shared'}]\n  for(const lang of ['zh-TW','en']){\n   const p=await browser.newPage({viewport:{width:390,height:850}})\n   p.setDefaultTimeout(6000)\n   await p.addInitScript(({lang,user})=>Object.assign(localStorage,{'cr.locale':lang,'cr.auth.user':JSON.stringify(user),'cr.auth.token':'qa','cr.scenario':'s1'}),{lang,user})\n   await p.route('**/*',route=>{\n    const urlpath=new URL(route.request().url()).pathname\n    if(urlpath.startsWith('/api/')){\n     const values={'/api/auth/me':user,'/api/scenario/s1':ir,'/api/deploy/s1/status':{state:'running'},'/api/validate/s1/report':data}\n     return route.fulfill({json:values[urlpath]||{}})\n    }\n    return route.fulfill({path:urlpath.startsWith('/assets/')?process.env.CR_REVIEW_DIST+urlpath:require('node:path').join(process.env.CR_REVIEW_DIST,'index.html')})\n   })\n   await p.goto('http://127.0.0.1/report')\n   await p.getByTestId('report-substitutes').waitFor()\n   const unique=await p.getByTestId('sub-difference').allTextContents()\n   const shared=await p.getByTestId('sub-difference-shared').allTextContents()\n   console.log(lang,'unique',unique,'shared',shared,'rows',await p.getByTestId('report-substitutes').locator('tbody tr').count())\n   if(unique.join('|')!=='QA-unique'||shared.join('|')!=='QA-shared')throw Error('difference duplicated or missing')\n   await p.close()\n  }\n }finally{await browser.close()}\n})().catch(e=>{console.error(e);process.exitCode=1})\n"
 raise SystemExit(subprocess.call(['node','-e',script],cwd='apps/web',env=env))
PY
```

</details>

<details>
<summary>ARTEX 靜態片段比對</summary>

```bash
python3 -B - <<'PY'
import collections, re, subprocess, tarfile, urllib.request, pathlib
rev='5f949de9b40e45f94ffe18f9e902c74b89614d58'
url=f'https://codeload.github.com/BaaRai/ARTEX/tar.gz/{rev}'
diff=subprocess.check_output(['git','diff','-U0','cb27d61..681fa8f','--','apps','packages']).decode()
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
<details>
<summary>示範腳本／infra 工具的離線權限與語法檢查</summary>

```bash
bash -n scripts/e2e_demo.sh
python3 -B - <<'PY'
import ast
from pathlib import Path
for p in (Path('tools/infra-validation/lifecycle_probe.py'), Path('tools/infra-validation/repeat_up_probe.py')):
    ast.parse(p.read_text())
    print('AST OK', p)
PY
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python - <<'PY'
import os, tempfile
with tempfile.TemporaryDirectory() as d:
    os.environ.update(CR_DATA_DIR=d, HOME=d)
    from app.main import app
    from app.testing import allow_instructor, restore_instructor
    from fastapi.testclient import TestClient
    c = TestClient(app)
    print('e2e_demo urllib no auth', c.patch('/api/scenario/s1/relations/r1', json={'confirmed': True}).status_code)
    print('infra without override', c.get('/api/iac/s1').status_code)
    allow_instructor()
    print('infra with override', c.get('/api/iac/s1').status_code)
    restore_instructor()
    print('overrides after restore', len(app.dependency_overrides))
PY
```

輸出：e2e_demo urllib no auth **401**；infra without override **401**、with override **404**（無此情境，已通過身分檢查）；restore 後 overrides **0**。兩個 AST 與 bash -n 皆成功。

</details>


## 複審 fcf3ea7

**結論：fix first（先修正，再進 Round 2）。** 本節審查 681fa8f..fcf3ea7；行號對應 fcf3ea7。僅修改本報告；原始碼只讀。所有 API、部署進度與學生 lab 實測均用回環服務、暫存資料與假 Farm／假探針，沒有使用真 Docker、PVE 或其他 Agent。

### 1　系統是否仍能運作

| 檢查 | 結果 |
|---|---|
| 完整 pytest，假 Docker，明確排除兩項真 Docker 整合測試 | **1,465 passed、8 skipped、2 deselected、163 subtests passed、0 failed、2 warnings，157.91 秒**。7 項 Docker、1 項 PVE E2E 自動跳過。 |
| 接受測試（與完整 pytest 重疊） | **10 passed、2 warnings，11.45 秒**。 |
| apps/web typecheck、i18n:check、暫存 Vite build | **3/3 成功**；1,809 雙語鍵、46 來源檔、0 硬編碼檢出；3 個未字面引用的既有 ia.scope.*.hint。Vite 2,184 模組、2.17 秒，主 JS 894.54 kB 體積警告。 |
| 五份可離線 Playwright 規格 | **37 passed、7 skipped，46.6 秒**。7 個跳過是既有停用的 InstructorAccess 面板案例。排除 qa-fixes 中一個需 Docker 的案例；full-flow.spec.ts 需 Docker，未執行。 |
| 本機 FastAPI＋Chromium 假 Farm／假探針 | 額外 **9 passed，4.1 秒**（與上列重疊）。學生 zh-TW／390 px 登入、lab 開始、終端 echo、提交正確旗標、停止 lab：**14 筆 API 均 200**，沒有呼叫 /api/poc、/api/validate、/api/deploy，也沒有 JS 例外。講師 en／1280 px 的 Home、Import、Analysis、Missing、Flow、Deps、Topology、IaC、Deploy、Report、PoC、Exercises **12/12 載入**，**0 筆 401/403**、0 JS 例外；假 Deploy down/up、Report run、Trace 均成功。fixture 沒有 PDF，source/file 的 404 與權限無關。 |
| Deploy 即時進度 | 講師的瀏覽器實際建立 /api/deploy/{id}/events WebSocket；URL 沒有 token query，cr-session subprotocol 握手成功。以事件發布器合成一筆 up，Deploy 頁的進度元件出現；沒有呼叫真部署。 |
| Equifax Struts | 接受測試與本機假探針仍得到 a1 位於 portal 的 Struts poc_exec；環境、行為 PASS，full_chain PARTIAL。 |
| 邊界 | git diff --check 681fa8f..fcf3ea7 通過；本輪未跑真 Docker/PVE、真 payload、整份 e2e_demo.sh 或 infra-validation 實機流程；回環服務與瀏覽器已停止。 |

### 2　前次兩項複核、矛盾與新反例

**前次 P0 的新連線入口已關閉。** apps/api/app/routers/deploy.py:14–19 給全部 **7 條** /api/deploy HTTP 路由共用講師依賴，WebSocket 在 accept 前檢查講師；apps/api/app/auth.py:69–83 接受 Bearer header 或 `cr-session` subprotocol，不讀 URL token；apps/web/src/lib/deployEvents.ts:25–35 的實際 URL 也不含權杖。App-derived 7 路矩陣：匿名 **7×401**、壞權杖 **7×401**、學生 **7×403**，受保護的部署函式未被呼叫。WebSocket 匿名、壞權杖、學生 header、學生 subprotocol、錯誤協定、僅 URL 帶講師權杖均以 **1008** 拒絕；講師 header 與 subprotocol 均可讀 replay。講師 up 且 test_approved=false 回 **400**，證明身份通過後仍有操作閘。學生 lab 只走 /api/student，部署頁在講師身份下連得到即時進度。

**前次 P1 的示範腳本權杖傳遞已關閉（預設路徑）。** scripts/e2e_demo.sh:16–22,35–49 的 curl 與嵌入式 urllib 都帶同一 Bearer；本機假 HTTP 對依賴 PATCH 回 200 時腳本區塊退出 0，回 401 時退出 1。新靜態測試也在完整 pytest 內通過。

**P1，仍須修：撤銷講師 session 不會停止既有部署事件流。** apps/api/app/auth.py:75–83 僅在 WebSocket 握手時檢查 session；apps/api/app/routers/deploy.py:155–169 後續直接向訂閱者送事件，沒有再核對權杖或角色。無 mock 的 TestClient 反例：講師以 cr-session 連線先收到 replay；POST /api/auth/logout 回 **200**、store_auth 已刪 session；之後發布新的 up，該 socket 仍收到 **run_started**；同一權杖的新 HTTP GET 已回 **401**。正常前端離開 Deploy 頁會關閉自己的 socket，但持續連線的客戶端仍可讀後續事件，與「僅講師可讀」不一致。應在 session 撤銷／到期後關閉既有連線，並以登出後發布事件的測試守住此邊界。未觀察到登出後可呼叫 HTTP 部署動作。

**P2，當次報告藏掉了替代品的選擇依據。** apps/api/app/validator/runner.py:516–534 在預設差異上先設 `difference_default=true`，後來把 `substitute_basis` 及系統自動補齊、未經人員逐項確認的說明加進同一 `difference`；apps/web/src/pages/ReportPage.tsx:255–259,364–376 因該旗標把整段差異隱藏。合成 user_chosen 與 machine 兩列都得到 true；zh-TW／en 的 390 px 瀏覽器皆能顯示自訂差異，但兩列當次依據與 machine 未確認標記完全不可見。今日版本依據卡不能代替當次報告的紀錄；應只省略共通預設句，保留後加的逐項事實，並把系統產生的提示依 UI 語言呈現。

**P2，示範腳本使用自訂 OUT 或從別的工作目錄執行會讀錯 IR。** scripts/e2e_demo.sh:34,39 把當次情境寫到 `$OUT/_ir.json`，嵌入 Python 卻硬讀 `docs/e2e-evidence/_ir.json`（含不可達的 `if False` 分支）。暫存目錄反例：自訂 OUT 的檔案確實存在，關係確認仍以 FileNotFoundError 退出 1；在 repo 根目錄若預設檔已存在，則可能讀到舊情境。這項是前輪就存在的腳本問題，不影響本輪預設路徑的 Bearer 修正，但會使非預設示範流程失敗或確認錯的關係。應由 shell 傳入 OUT，開啟本次寫出的檔案。

模組 8 的 full_chain 最多 PARTIAL 直到模組 9 整鏈驗證通過，與 PoC、Report、Trace 的目前文案一致；論文海報的探針只聲稱觀測技術，沒有聲稱整鏈 PASS。這輪沒有找到新的主機／服務猜測、跨批 quote 或附件錯配；先前封存日誌、交接、前置條件與 hash 的反例仍在完整 pytest 及接受測試中通過。

### 3　PoC、Report、Trace 最後刪併核對

前次剩餘的兩項已落實：apps/web/src/pages/PocPage.tsx:99–139 移除空白「預期證據」欄並保留 config_check 個別原因與表下共通規則；apps/api/app/validator/runner.py:519–527、apps/web/src/pages/ReportPage.tsx:255–259,374–376 嘗試把預設差異去重。對照初審 20 項清單，PoC、Trace 未再找到同一結果的第二面板或無資訊量標籤；計畫／實測及原件／替代件仍各有不同用途。去重實作造成上列 P2 的當次資訊損失，須連同修正。

| 級別 | 位置 | 可刪／可併的剩餘文字 |
|---|---|---|
| P3 | apps/web/src/pages/ReportPage.tsx:258,367,376；apps/api/app/validator/runner.py:507–527 | **舊版已存報告**沒有 difference_default 旗標時，逐列仍顯示預設「不重現原軟體／弱點」句，表下 `sub.noteReport` 又說一次。依內容辨識舊版共通句，只顯示一次；保留逐項自訂差異與上述選擇依據。 |

zh-TW／en 的 i18n:check 通過，主要頁與替代品回放沒有不同判定；本輪找到的是兩種語言**都**隱藏當次依據，而非缺翻譯鍵。通用警語在兩語都有對應。新 Trace 視窗未見可安全再刪的重述。ARTEX 指定提交的原始碼靜態比對：本次 apps/、packages/ 新增片段 **1,623 個相異 32-token 視窗**，對 3,044 個一般檔／2,862 個程式與配置檔 **0 命中**；未見複製 AGPL 程式，短片段或改寫不在此檢查保證內。

### 4　重現指令與計數

以下命令從本 worktree 根目錄執行；Python wrapper 把資料、Vite 輸出和瀏覽器產物放在暫存目錄。多組測試重疊，不累加。完整 Docker／PVE 用例未執行。

<details>
<summary>完整 pytest（1,465 passed、8 skipped、2 deselected）</summary>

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
<summary>接受測試（10 passed）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
import os, subprocess, tempfile, pytest
tmp=tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name,TMPDIR=tmp.name,CR_DATA_DIR=tmp.name+'/data')
real=subprocess.run
def offline(argv,*a,**kw):
    if isinstance(argv,(list,tuple)) and os.path.basename(argv[0])=='docker':
        return subprocess.CompletedProcess(argv,127,'','Docker disabled for review')
    return real(argv,*a,**kw)
subprocess.run=offline
raise SystemExit(pytest.main(['-q','-rs','-p','no:cacheprovider','tests/acceptance']))
PY
```

</details>

<details>
<summary>前端 typecheck、i18n:check、Vite build（3/3）</summary>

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
<summary>可離線 Playwright 五份規格（37 passed、7 skipped）</summary>

```bash
python3 -B - <<'PY'
import os, subprocess, tempfile, socket
from pathlib import Path
with tempfile.TemporaryDirectory(prefix='artex-r1d-') as d:
    root=Path(d)
    (root/'empty.env').write_text('')
    def port():
        with socket.socket() as s:
            s.bind(('127.0.0.1',0))
            return s.getsockname()[1]
    api=port(); web=port(); llm=port()
    env=os.environ.copy()
    env.update(CR_ADMIN_PASS='temporary',CR_VENV=str(Path.home()/'cr-project/.venv'),CR_ENV_FILE=str(root/'empty.env'),
        CR_DATA_DIR=str(root/'data'),CR_E2E_LLM='fixed',CR_E2E_API_PORT=str(api),
        CR_E2E_WEB_PORT=str(web),CR_E2E_LLM_PORT=str(llm),
        CR_VITE_CACHE_DIR=str(root/'vite'),CR_E2E_ARTIFACTS=str(root/'artifacts'),
        PLAYWRIGHT_BROWSERS_PATH=str(Path.home()/'.cache/ms-playwright'),
        PATH=str(Path.home()/'.nvm/versions/node/v22.23.3/bin')+':'+env['PATH'])
    cmd=['node_modules/.bin/playwright','test','e2e/auth.spec.ts','e2e/inventory-panel.spec.ts',
         'e2e/mobile-rwd.spec.ts','e2e/motion.spec.ts','e2e/qa-fixes.spec.ts',
         '--grep-invert','版本依據與平台閘道','--reporter=list','--output='+str(root/'output')]
    print('CMD', ' '.join(cmd),flush=True)
    print('PORTS',api,web,llm,flush=True)
    raise SystemExit(subprocess.call(cmd,cwd='apps/web',env=env,timeout=540))
PY
```

</details>

<details>
<summary>回環 API、講師／學生、Equifax 與瀏覽器部署進度（9 passed）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:$HOME/.nvm/versions/node/v22.23.3/bin:/usr/bin:/bin" CR_VENV="$HOME/cr-project/.venv" PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright" PYTHONPATH=apps/api:packages/contracts:tests/acceptance PYTHONDONTWRITEBYTECODE=1 python -u - <<'PY'
import os,tempfile,pytest,subprocess,threading,socket,time,json,uvicorn
from pathlib import Path
d=tempfile.TemporaryDirectory()
root=Path(d.name)
os.environ.update(CR_DATA_DIR=d.name,TMPDIR=d.name,HOME=d.name,CR_ALLOWED_CIDRS='127.0.0.1/32',CR_ADMIN_PASS='temporary')
import test_platform_acceptance as a
from app.poc import service,trace
from app.validator import runner as v
from app.main import app
mp=pytest.MonkeyPatch()
gen=a.platform.__wrapped__(root,mp)
f=next(gen)
teach=f.as_user('teach')
sid,generated=a.prepare(teach)
ir=a.store.get(sid)
a.assign(teach,sid,'alice')
plan=a.ok(teach.post('/api/poc/'+sid+'/plan'))
print('Equifax IR',[(s.get('id'),s.get('name'),s.get('host_ref'),s.get('cve')) for s in ir['services']])
print('plan',[(i['action_id'],i['strategy'],i.get('service_ref'),service._compose_service_ref(ir,i),i.get('not_executable_reason')) for i in plan['items']])
print('trace',[(s['action_id'],s['planned']['host_ref'],s['planned']['target'],s['planned']['service']) for s in trace.build_trace(sid)['steps']])
print('generated',[(h['id'],h.get('image_hint')) for h in ir['environment_plan']['hosts']])
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi import HTTPException
from app.deploy import manager as m
state={'state':'running','backend':'local-docker','ok':True,'containers':[]}
def change(s):
    state['state']=s
    return dict(state)
for key,fn in dict(do_status=lambda *a:dict(state),deploy_preflight=lambda *a:dict(state),
    do_health=lambda *a:dict(state),do_up=lambda *a:change('running'),do_down=lambda *a:change('not_created'),
    records=lambda *a:[],vulnerable_hosts=lambda *a:[],
    compose_ps_result=lambda *a:dict(returncode=0,stdout=json.dumps([dict(Service=h['id'],State='running')
        for h in ir['environment_plan']['hosts']])),
    probe_in_service=lambda *a,**k:dict(returncode=0,stdout='CONNECTED',stderr=''),
    exec_in_service=lambda *a,**k:dict(returncode=0,stdout='python-runtime-ok accepting connections 16.16',stderr='')).items():
    mp.setattr(m,key,fn)
mp.setattr(v,'_attack_isolation_ok',lambda *a:(True,'QA'))
mp.setattr(v,'_ATTACK_PROBES',{'vuln-struts2-s2-045':lambda *a:('PASS','QA','fake observation',True)})
mp.setattr(v,'_probe_blocked_all_addresses',lambda *a:('PASS','QA'))
report=a.ok(teach.post(f'/api/validate/{sid}/run'))
print('validation',report['levels'],report['fidelity']['reproduced'])
subprocess.check_call(['node_modules/.bin/vite','build','--outDir',str(root/'dist')],cwd='apps/web')
from app.deploy import events
@app.post('/review/progress')
def qa_progress():
    with events.run(sid,'up','local-docker') as finish:
        events.stage('compose_up')
        finish({'ok':True,'state':'running'})
    return {'ok':True}
app.mount('/assets',StaticFiles(directory=str(root/'dist'/'assets')))
@app.get('/{page:path}')
def web(page):
    if page.startswith('api/'): raise HTTPException(404)
    return FileResponse(str(root/'dist'/'index.html'))
sock=socket.socket()
sock.bind(('127.0.0.1',0))
port=str(sock.getsockname()[1])
srv=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',log_level='error',timeout_graceful_shutdown=2))
th=threading.Thread(target=srv.run,kwargs={'sockets':[sock]},daemon=True)
th.start()
os.environ.update(CR_E2E_API_PORT=port,CR_E2E_WEB_PORT=port,CR_E2E_SCENARIO=sid,CR_VITE_CACHE_DIR=d.name+'/cache',
    CR_E2E_ARTIFACTS=d.name+'/evidence',npm_config_cache=d.name+'/npm')
try:
    while not srv.started and th.is_alive(): time.sleep(.02)
    assert srv.started
    cmd=['node_modules/.bin/playwright','test','e2e/auth.spec.ts','e2e/mobile-rwd.spec.ts','--grep','login:|deploy|PoC page',
         '--reporter=list','--output='+d.name+'/output','--timeout=20000']
    print('spec exit',subprocess.call(cmd,cwd='apps/web',timeout=200))
    js=r"""
const {chromium}=require('playwright')
const baseURL='http://127.0.0.1:'+process.env.CR_E2E_WEB_PORT
;(async()=>{
 const browser=await chromium.launch({headless:true})
 try {
  for (const [name,lang,width] of [['alice','zh-TW',390],['teach','en',1280]]){
   const p=await browser.newPage({baseURL,viewport:{width,height:890},reducedMotion:'reduce'})
   p.setDefaultTimeout(9000)
   p.on('dialog',d=>d.accept())
   const api=[],errors=[]
   p.on('pageerror',e=>errors.push(e.message))
   p.on('response',r=>{if(r.url().includes('/api/'))api.push([r.request().method(),new URL(r.url()).pathname,r.status()])})
   const res=await p.request.post('/api/auth/login',{data:{username:name,password:name+'-pass'}})
   const u=await res.json()
   await p.addInitScript(({lang,u,sid})=>Object.assign(localStorage,{'cr.locale':lang,'cr.scenario':sid,
     'cr.auth.token':u.token,'cr.auth.user':JSON.stringify(u)}),{lang,u,sid:process.env.CR_E2E_SCENARIO})
   try {
    if(name==='alice'){
     await p.goto('/student')
     await p.locator('.lab-actions button.primary').first().click()
     await p.getByTestId('lab-terminal').waitFor()
     const command=p.locator('#lab-term-input')
     await command.fill('echo QA')
     await Promise.all([p.waitForResponse(r=>r.url().endsWith('/lab/exec')),command.press('Enter')])
     const flag=p.locator('#flag-input')
     await flag.fill('FLAG{customer-table}')
     await flag.press('Enter')
     await p.getByTestId('flag-solved').waitFor()
     await p.locator('.lab-actions button.danger').click()
     await p.locator('.lab-actions button.primary').first().waitFor()
     if(api.some(a=>a[1].startsWith('/api/poc/')||a[1].startsWith('/api/validate/'))) throw Error('wrong endpoint')
    }else{
     for(const route of ['/','/import','/analysis','/missing','/flow','/deps','/topology','/iac','/deploy','/report','/poc','/exercises']){
       const start=api.length
       await p.goto(route)
       await p.locator('main.main').waitFor()
       await p.waitForTimeout(300)
       const calls=api.slice(start)
       const refused=calls.filter(x=>x[2]===401||x[2]===403)
       console.log('PAGE',route,'HTTP',calls.map(x=>x[1]+':'+x[2]).join(','),'REFUSED',refused.length)
       if(refused.length)throw Error('stage denied '+route)
     }
     const liveSocket=p.waitForEvent('websocket',w=>w.url().includes('/api/deploy/') && w.url().endsWith('/events'))
     await p.goto('/deploy')
     const ws=await liveSocket
     if(new URL(ws.url()).search)throw Error('token in websocket URL')
     await p.locator('.placement-panel').waitFor()
     const triggered=await p.request.post('/review/progress')
     if(!triggered.ok())throw Error('synthetic event failed')
     await p.getByTestId('deploy-progress').waitFor()
     console.log('LIVE PROGRESS',ws.url(),'visible',await p.getByTestId('deploy-progress').count())
     for(const [sel,act] of [['danger','down'],['primary','up']]){
       const [res]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/'+act)),p.locator('.page button.'+sel).first().click()])
       if(!res.ok()) throw Error('deploy HTTP '+res.status())
     }
     await p.goto('/report')
     await p.getByTestId('level-full_chain').waitFor()
     const [rr]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/run')),p.locator('.page button').first().click()])
     if(!rr.ok())throw Error('report HTTP '+rr.status())
     await p.getByTestId('level-full_chain').getByTestId('trace-open').last().click()
     await p.getByTestId('trace-dialog').waitFor()
    }
   }finally{console.log(name,'API',api.map(a=>a[1].split('/').pop()+'='+a[2]),'errors',errors)}
   if(errors.length||api.some(a=>a[2]>=400 && !(a[2]===404 && a[1].endsWith('/source/file'))))throw Error('flow error')
   await p.close()
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
"""
    browser_exit=subprocess.call(['node','-e',js],cwd='apps/web',timeout=80)
    print('browser exit',browser_exit)
    assert browser_exit==0
    print('lab idle',a.provisioning.wait_idle(20),'empty',not a.lab_vms(f.farm))
finally:
    srv.should_exit=True
    th.join(8)
    print('stopped',not th.is_alive())
    gen.close()
    mp.undo()
    d.cleanup()
PY
```

</details>

<details>
<summary>App-derived deploy HTTP／WebSocket 身分矩陣（7 路、6 種拒絕握手）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python - <<'PY'
import os,tempfile,collections
from unittest.mock import patch
from starlette.websockets import WebSocketDisconnect
with tempfile.TemporaryDirectory(prefix='artex-r1e-access-') as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.main import app
 from app import store_auth
 from app.deploy import manager
 from fastapi.testclient import TestClient
 c=TestClient(app)
 who={}
 for role,name in [('instructor','teach'),('student','alice'),('student','bob')]:
  uid=store_auth.create_user(name,'temporary-only',role)['id']
  who[name]=store_auth.create_session(uid)['token']
 auth=lambda name:{'Authorization':'Bearer '+who[name]}
 routes=sorted((method.upper(),path) for path,methods in app.openapi()['paths'].items() if path.startswith('/api/deploy/') for method in methods)
 print('mounted deploy HTTP routes',len(routes),routes)
 counts=collections.Counter()
 with patch.object(manager,'do_up',side_effect=AssertionError('up reached')),patch.object(manager,'do_down',side_effect=AssertionError('down reached')),patch.object(manager,'do_reset',side_effect=AssertionError('reset reached')),patch.object(manager,'records',side_effect=AssertionError('records reached')):
  for method,path in routes:
   url=path.replace('{scenario_id}','s1')
   for name,headers,expected in [('anon',{},401),('bad',{'Authorization':'Bearer bad'},401),('student',auth('alice'),403)]:
    r=c.request(method,url,headers=headers)
    counts[(name,r.status_code)]+=1
    assert r.status_code==expected,(name,method,url,r.status_code)
  r=c.post('/api/deploy/s1/up',headers=auth('teach'),json={'test_approved':False})
  print('instructor up without approval',r.status_code)
  assert r.status_code==400
 print('HTTP role matrix',counts)
 url='/api/deploy/s1/events'
 for name,kwargs in [('anon',{}),('bad',{'headers':{'Authorization':'Bearer bad'}}),('student-header',{'headers':auth('alice')}),('student-protocol',{'subprotocols':['cr-session',who['alice']]}),('wrong-protocol',{'subprotocols':['other',who['teach']]}),('query-only',{})]:
  try:
   with c.websocket_connect(url+('?token='+who['teach'] if name=='query-only' else ''),**kwargs) as ws:
    ws.receive_json()
   raise AssertionError(name+' accepted')
  except WebSocketDisconnect as e:
   print('WS refused',name,e.code)
   assert e.code==1008
 for name,kwargs in [('header',{'headers':auth('teach')}),('subprotocol',{'subprotocols':['cr-session',who['teach']]})]:
  with c.websocket_connect(url,**kwargs) as ws:
   msg=ws.receive_json()
   print('WS instructor',name,msg['type'],ws.accepted_subprotocol)
   assert msg['type']=='replay'
   assert ws.accepted_subprotocol==('cr-session' if name=='subprotocol' else None)
 print('overrides',app.dependency_overrides)
PY
```

</details>

<details>
<summary>e2e_demo.sh 關係 PATCH 假 HTTP（200→退出 0；401→退出 1）</summary>

```bash
python3 -B - <<'PY'
import json,os,subprocess,sys,tempfile,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
source=Path('scripts/e2e_demo.sh').read_text()
start=source.index('import json,os,sys,urllib.request',source.index('TOKEN="$TOKEN" python3 -'))
body=source[start:source.index('\nPY\n',start)]
seen=[];mode={'status':200}
class Handler(BaseHTTPRequestHandler):
 def do_PATCH(self):
  data=self.rfile.read(int(self.headers.get('Content-Length','0')))
  seen.append((self.path,self.headers.get('Authorization'),data))
  self.send_response(mode['status']);self.end_headers();self.wfile.write(b'{}')
 def log_message(self,*a):pass
server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
try:
 with tempfile.TemporaryDirectory(prefix='artex-r1e-script-') as d:
  p=Path(d)/'docs/e2e-evidence';p.mkdir(parents=True)
  (p/'_ir.json').write_text(json.dumps({'relations':[{'id':'r1','kind':'dependency'}]}))
  env=os.environ.copy();env['TOKEN']='QA-only-token';env['PYTHONDONTWRITEBYTECODE']='1'
  url=f'http://127.0.0.1:{server.server_port}'
  for status in (200,401):
   mode['status']=status
   r=subprocess.run([sys.executable,'-','s1',url],input=body,text=True,cwd=d,env=env,capture_output=True,timeout=5)
   print('mock PATCH',status,'exit',r.returncode,'output',r.stdout.strip(),'request',seen[-1][:2])
   assert r.returncode==(0 if status==200 else 1)
   assert seen[-1][0]=='/api/scenario/s1/relations/r1' and seen[-1][1]=='Bearer QA-only-token'
finally:
 server.shutdown();thread.join(2);server.server_close()
PY
```

</details>

<details>
<summary>後端替代差異旗標反例（2 列）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python - <<'PY'
import os,tempfile
with tempfile.TemporaryDirectory() as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.validator.runner import _build_substitutes
 components=[{'host_id':'web','component':'vuln-demo','substitute':True,'substitute_for':'Original Web',
              'substitute_basis':'user_chosen'},
             {'host_id':'db','component':'oss-demo','substitute':True,'substitute_for':'Original DB',
              'substitute_basis':'catalogue_substitute','substitute_origin':'machine'}]
 for row in _build_substitutes(components):
  print(row['service_ref'],'default',row.get('difference_default'),'difference',row['difference'])
  assert row['difference_default'] and '依據' in row['difference']
PY
```

</details>

<details>
<summary>報告頁雙語 390 px 替代差異回放（zh-TW／en）</summary>

```bash
python3 -B - <<'PY'
import os,subprocess,tempfile
from pathlib import Path
with tempfile.TemporaryDirectory(prefix='artex-r1e-diff-') as d:
 env=os.environ.copy()
 env['PATH']=str(Path.home()/'.nvm/versions/node/v22.23.3/bin')+':'+env['PATH']
 env['CR_REVIEW_DIST']=d+'/dist'
 env['CR_VITE_CACHE_DIR']=d+'/vite'
 subprocess.check_call(['node_modules/.bin/vite','build','--outDir',d+'/dist'],cwd='apps/web',env=env,stdout=subprocess.DEVNULL)
 script="const {chromium}=require('playwright'),{execFileSync}=require('node:child_process')\nconst user={username:'QA',role:'instructor',id:1}\nconst {ir,plan,trace,oldRun,sameTime,later,latest,report,legacy,chain,ev,other,empty}=JSON.parse(execFileSync(process.env.HOME+'/cr-project/.venv/bin/python',['-B','-c',`\nimport os,tempfile,json\ntmp=tempfile.TemporaryDirectory()\nos.environ['CR_DATA_DIR']=tmp.name\nfrom app.validator.test_runner import ValidationRunnerTests\nfrom app.poc.test_trace import TraceTests, trace, JOB_A, JOB_B\nv=ValidationRunnerTests()\nacts=[dict(id='a1',name='QA-discovery',attack_technique='T1046',target_host_ref='web',evidence_refs=['q1']),\n      dict(id='a2',name='QA-effect',attack_technique='T1190',target_host_ref='web')]\nr=v._fake_probe_report(acts,reason='a1 a2')[0]\nlegacy=v._fake_probe_report(acts[1:],reason='a2')[0]\nassert legacy.pop('full_chain_capped')\nfor k in ['steps','criteria_version','chain_validation']: legacy.pop(k)\nlegacy['levels']['full_chain']='PASS'\nlegacy['scenario_id']=r['scenario_id']='s1'\nf=TraceTests()\nf.setUp()\nf.ir.update(id='s1',name='QA')\na=f.run_in(f.job(JOB_A))\nb=f.run_in(JOB_A,'a2')\nf.state_pair(a,b)\nchain=f.validate([a,b])\nassert chain['passes']\nf.ir['evidence'][0]['quote']='QA-B'\nnew=f.run_in(f.job(JOB_B))\nnew2=f.run_in(JOB_B,'a2')\nother=f.validate([new,new2])\nassert not other['passes'] and other['per_action']==chain['per_action']\nlate=f.run_result('a1',status='BLOCKED',job=JOB_A,start=20)\ns=f.step()['poc']\ndata=dict(ir=f.ir,plan=f.plan,trace=trace.build_trace('s1'),oldRun=a,sameTime=new,\n    later=late,latest=s,report=r,legacy=legacy,chain=chain,other=other,ev=[f.read(s,i) for i in (0,1)])\nf.job('c'*32)\nprint(json.dumps(dict(**data,empty=trace.build_trace('s1'))))\nf.doCleanups()\nv.doCleanups()\n`],{env:{PATH:'/usr/bin:/bin',PYTHONPATH:'../api:../../packages/contracts'}}))\n;(async()=>{\n const browser=await chromium.launch({headless:true})\n try{\n  const data=structuredClone(report)\n  data.fidelity.substitutes_used=[\n   {service_ref:'web',real:'Original Web',substitute:'Demo Web',difference:'以 Demo Web 頂替 Original Web；不會重現原始軟體或其弱點（依據：user_chosen）',difference_default:true},\n   {service_ref:'db',real:'Original DB',substitute:'Demo DB',difference:'以 Demo DB 頂替 Original DB；不會重現原始軟體或其弱點（依據：catalogue_substitute；由系統自動補齊，未經人員逐項確認）',difference_default:true},\n   {service_ref:'other',real:'Original Other',substitute:'Demo Other',difference:'QA specific limit',difference_default:false}]\n  for(const lang of ['zh-TW','en']){\n   const p=await browser.newPage({viewport:{width:390,height:850}})\n   p.setDefaultTimeout(6000)\n   await p.addInitScript(({lang,user})=>Object.assign(localStorage,{'cr.locale':lang,'cr.auth.user':JSON.stringify(user),'cr.auth.token':'qa','cr.scenario':'s1'}),{lang,user})\n   await p.route('**/*',route=>{\n    const urlpath=new URL(route.request().url()).pathname\n    if(urlpath.startsWith('/api/')){\n     const values={'/api/auth/me':user,'/api/scenario/s1':ir,'/api/deploy/s1/status':{state:'running'},'/api/validate/s1/report':data}\n     return route.fulfill({json:values[urlpath]||{}})\n    }\n    return route.fulfill({path:urlpath.startsWith('/assets/')?process.env.CR_REVIEW_DIST+urlpath:require('node:path').join(process.env.CR_REVIEW_DIST,'index.html')})\n   })\n   await p.goto('http://127.0.0.1/report')\n   await p.getByTestId('report-substitutes').waitFor()\n   const table=await p.getByTestId('report-substitutes').innerText()\n   const shown=await p.getByTestId('sub-difference').allTextContents()\n   console.log(lang,'shown differences',shown,'basis visible',table.includes('user_chosen'),table.includes('未經人員逐項確認'))\n   if(shown.join('|')!=='QA specific limit')throw Error('custom difference lost')\n   if(table.includes('user_chosen')||table.includes('未經人員逐項確認'))throw Error('basis unexpectedly visible')\n   await p.close()\n  }\n }finally{await browser.close()}\n})().catch(e=>{console.error(e);process.exitCode=1})\n"
 raise SystemExit(subprocess.call(['node','-e',script],cwd='apps/web',env=env))
PY
```

</details>


<details>
<summary>WebSocket 登出後反例（HTTP 401，既有 socket 仍收到 run_started）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python -B - <<'PY'
import os,tempfile
from fastapi.testclient import TestClient
with tempfile.TemporaryDirectory(prefix='artex-r1e-ws-') as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.main import app
 from app import store_auth
 from app.deploy import events
 u=store_auth.create_user('teach','pass','instructor')
 token=store_auth.create_session(u['id'])['token']
 c=TestClient(app)
 with c.websocket_connect('/api/deploy/s1/events',subprotocols=['cr-session',token]) as ws:
  print('before logout',ws.receive_json()['type'],ws.accepted_subprotocol)
  r=c.post('/api/auth/logout',headers={'Authorization':'Bearer '+token})
  print('logout',r.status_code,'token live',store_auth.get_session_user(token) is not None)
  with events.run('s1','up','local-docker') as done: done({'ok':True,'state':'running'})
  print('after logout event',ws.receive_json()['type'])
  print('reconnect HTTP',c.get('/api/deploy/s1/status',headers={'Authorization':'Bearer '+token}).status_code)
PY
```

</details>

<details>
<summary>e2e_demo.sh 自訂 OUT 反例（FileNotFoundError）</summary>

```bash
python3 -B - <<'PY'
import json, os, subprocess, sys, tempfile
from pathlib import Path
src=Path('scripts/e2e_demo.sh').read_text(); a=src.index('import json,os,sys,urllib.request',src.index('TOKEN="$TOKEN" python3 -')); b=src.index('\nPY\n',a)
with tempfile.TemporaryDirectory(prefix='artex-r1e-out-') as d:
 p=Path(d)/'custom'; p.mkdir(); (p/'_ir.json').write_text(json.dumps({'relations':[]}))
 env=os.environ.copy(); env.update(OUT=str(p),TOKEN='fake')
 r=subprocess.run([sys.executable,'-','s1','http://127.0.0.1:1'],input=src[a:b],text=True,cwd=d,env=env,capture_output=True)
 print('custom OUT exists', (p/'_ir.json').exists(), 'exit',r.returncode, 'error',r.stderr.strip().splitlines()[-1])
PY
```

</details>

<details>
<summary>ARTEX 靜態 32-token 比對（1,623 視窗、0 命中）</summary>

```bash
python3 -B - <<'PY'
import collections, re, subprocess, tarfile, urllib.request, pathlib
rev='5f949de9b40e45f94ffe18f9e902c74b89614d58'
url=f'https://codeload.github.com/BaaRai/ARTEX/tar.gz/{rev}'
diff=subprocess.check_output(['git','diff','-U0','8525f8d..cb27d61','--','apps','packages']).decode()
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

## 複審 ce77c85

**結論：fix first（先修正，再進 Round 2）。** 本節審查 fcf3ea7..ce77c85，行號對應 ce77c85。只讀原始碼；僅追加本報告。測試使用暫存資料、假 Docker／假 Farm、回環 API 與 Chromium；未連真 Docker／PVE，未啟動其他 Agent。

### 1　系統是否仍能運作

| 檢查 | 結果 |
|---|---|
| 完整 pytest，假 Docker，排除兩項真 Docker 整合測試 | **1,470 passed、8 skipped、2 deselected、163 subtests passed、0 failed、2 warnings，134.50 秒**。7 項 Docker、1 項 PVE E2E 因環境自動跳過。 |
| 接受測試（與完整 pytest 重疊） | **10 passed、2 warnings，11.84 秒**。 |
| scripts/e2e_demo.sh 的獨立單元測試（與完整 pytest 重疊） | **3 passed、2 warnings，1.06 秒**；含自訂 OUT、含空白路徑、關係 PATCH 使用當次檔案和 Bearer，以及拒絕後退出。整份腳本需真 Docker，未執行。 |
| apps/web typecheck、i18n:check、暫存 Vite build | **3/3 成功**；1,808 雙語鍵、46 來源檔、0 硬編碼檢出；3 個既有 ia.scope.*.hint 無字面引用。Vite 2,184 模組、2.33 秒，主 JS 895.19 kB 體積警告。 |
| 五份可離線 Playwright 規格 | **37 passed、7 skipped，47.0 秒**。7 個跳過是既有停用 InstructorAccess 面板案例；排除 qa-fixes 中需 Docker 的一例，full-flow.spec.ts 需真 Docker，未執行。 |
| 回環 API＋Chromium 假 Farm／假探針 | 額外 **9 passed，約 4 秒**（與上列重疊）。講師十二頁 12/12 載入、**0 筆 401/403**、0 JS 例外；Deploy 即時 WebSocket 在頁面上顯示合成 up 進度，URL 無 token。學生 zh-TW／390 px 登入、lab 啟動、終端 echo、flag 提交、lab 停止均成功，**14 筆 API 全 200**，沒有呼叫講師限定路由。Equifax Struts a1 仍在 portal 採 poc_exec，環境／行為 PASS、full_chain PARTIAL。 |
| 雙語報告回放 | zh-TW／en 各在 390 px 顯示當次 user_chosen 與 machine 的逐列選擇者；自訂差異保留，預設差異只用表下共通句。舊格式缺 difference_default／chosen_by 時仍能從儲存文字還原選擇者；舊判準報告有 **1 個警示 Notice** 與歷史狀態 tag。兩個自製回放初次用了與手機欄位前綴不相容的相等斷言，修正為比對尾端後各雙語通過；產品頁未出錯。 |
| 身分與來源 | App-derived 部署 HTTP **7 路**：匿名 7×401、壞權杖 7×401、學生 7×403；六種無效 WebSocket 握手均 1008，講師 header／subprotocol 均可連。git diff --check fcf3ea7..ce77c85 通過。ARTEX 指定提交靜態比對本次 apps/、packages/ **1,956 個相異 32-token 視窗**，0 命中；未見複製 AGPL 程式。 |

### 2　前次四項複核與安全反例

**一般情況已修正。** apps/api/app/routers/auth.py:60–69 在登出後呼叫 revoke_session；apps/api/app/deploy/events.py:148–197 只通知使用同一權杖的 socket；apps/api/app/routers/deploy.py:168–174 在送每個新事件前檢查 session。實測：已到期的講師 socket 收到下一筆事件時改以 **1008** 關閉、無事件；另一位講師仍收到 run_started；登出另一位後其 socket 關閉。新建置、手機及講師頁均能連即時進度。

**P1，仍有可重現的驗證與傳送競態。** apps/api/app/routers/deploy.py:159–174 在 `events.subscribe` 後直接傳 replay，沒有重新驗證 session；新事件則先 `live()` 再 `send_json`，兩者之間沒有與撤銷動作同步。兩個獨立、無 Docker 的 TestClient 反例：

1. 在講師握手通過後、subscribe 回傳前刪掉同一 session，socket 首包仍收到 **replay 及 4 筆歷史事件**，當時 `get_session_user` 已是 None；下一包才 1008。此時間窗也適用於同時登出或到期。
2. 讓 run_started 通過 `live()` 後在 `send_json` 入口暫停，再完成 HTTP logout（200、session 已刪），放行傳送後 socket 仍收到 **run_started**，下一包才 1008。一般登出測試沒有覆蓋此排程；網路背壓可造成相同延遲。這違反本輪「登出／到期／刪除後不送事件」的要求。應讓 replay 與每次傳送及撤銷共享一致的同步邊界，補兩個競態測試；不能只在送前增加另一個無鎖檢查。

**P2，閒置 socket 到期後仍維持訂閱直到下一筆事件。** apps/api/app/routers/deploy.py:168–174 只在 `queue.get()` 返回時查到期；apps/api/app/deploy/events.py:168–187 的 revoke hook 只由 logout 呼叫。實測 0.2 秒 TTL、等待 0.4 秒後 session 已無效，但 events._sessions 仍有 **1** 筆；發布下一事件才 1008 並清為 0。沒有到期後資料外送，但「到期即關閉」尚未成立。可設有界的到期計時或週期重驗。

**其餘前次項目已關閉。** apps/api/app/validator/runner.py:532–539 把 chosen_by 與 stock difference 分開；apps/web/src/pages/ReportPage.tsx:83–95,375–397 逐列顯示選擇者，對舊存字串回推，並只顯示逐項特有差異。zh-TW／en 的 machine 均明示自動補齊；不會把它當成人員選擇。scripts/e2e_demo.sh:10–13,36–41,69 將 OUT 正規化、匯出，所有嵌入 Python 都讀寫當次 OUT；沒有固定相對路徑。舊報告的共通差異句不再逐列重複，只有一處舊判準警示；歷史整鏈 PASS 仍只以紀錄 tag 顯示，沒有當作目前 PASS。

PoC 的計畫主機／實測主機、來源引文、執行雜湊、附件歸屬、前置條件與 hand-over，以及 module 8 的 full_chain 限幅邏輯本輪未修改；完整 pytest、接受測試與 Equifax 回放未見回歸。論文海報對 probe 的技術觀測說法也未與整鏈判定衝突。

### 3　PoC、Report、Trace 的剩餘冗餘

前次 20 項刪併清單已保持；PoC 計畫表沒有空白預期證據欄，Trace 的計畫／實測資訊各有用途。Report 的預設替代警語在新舊報告均只用一次；逐列選擇者與表下各類選擇的解釋用途不同。**低優先 P3：** apps/web/src/pages/ReportPage.tsx:311,329 與 i18n/zh-TW.ts:1682–1684、en.ts:1683–1685 在舊報告的頂部警示和整鏈 tag 都寫「舊判準／earlier rules」。若保留頂部警示，可把 tag 簡為「當時紀錄：PASS／Recorded: PASS」，但要保留其非當前判定的語意；這不是本輪阻擋項。PoC 與新 Trace 未發現可安全再刪的重複面板或標籤。

### 4　重現指令

以下均從本 worktree 根目錄執行，所有新資料／建置在暫存目錄。完整 pytest、接受、腳本單元、前端、Playwright 及關鍵競態的逐字命令附後；重複測試數不累加。與上一節相同的 9 項回環瀏覽器命令及兩語 Report 回放基底，見前一節「重現指令與計數」，本節只修改回放斷言與舊報告欄位。

<details>
<summary>完整 pytest（1,470 passed、8 skipped、2 deselected）</summary>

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
<summary>接受測試（10 passed）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
import os, subprocess, tempfile, pytest
tmp=tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name,TMPDIR=tmp.name,CR_DATA_DIR=tmp.name+'/data')
real=subprocess.run
def offline(argv,*a,**kw):
    if isinstance(argv,(list,tuple)) and os.path.basename(argv[0])=='docker':
        return subprocess.CompletedProcess(argv,127,'','Docker disabled for review')
    return real(argv,*a,**kw)
subprocess.run=offline
raise SystemExit(pytest.main(['-q','-rs','-p','no:cacheprovider','tests/acceptance']))
PY
```

</details>

<details>
<summary>示範腳本單元測試（3 passed）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
import os,tempfile,pytest
with tempfile.TemporaryDirectory() as d:
 os.environ.update(HOME=d,TMPDIR=d,CR_DATA_DIR=d+'/data')
 raise SystemExit(pytest.main(['-q','-p','no:cacheprovider','tests/unit/test_demo_script_session.py']))
PY
```

</details>

<details>
<summary>前端三項檢查（3/3）</summary>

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
<summary>五份離線 Playwright（37 passed、7 skipped）</summary>

```bash
python3 -B - <<'PY'
import os, subprocess, tempfile, socket
from pathlib import Path
with tempfile.TemporaryDirectory(prefix='artex-r1d-') as d:
    root=Path(d)
    (root/'empty.env').write_text('')
    def port():
        with socket.socket() as s:
            s.bind(('127.0.0.1',0))
            return s.getsockname()[1]
    api=port(); web=port(); llm=port()
    env=os.environ.copy()
    env.update(CR_ADMIN_PASS='temporary',CR_VENV=str(Path.home()/'cr-project/.venv'),CR_ENV_FILE=str(root/'empty.env'),
        CR_DATA_DIR=str(root/'data'),CR_E2E_LLM='fixed',CR_E2E_API_PORT=str(api),
        CR_E2E_WEB_PORT=str(web),CR_E2E_LLM_PORT=str(llm),
        CR_VITE_CACHE_DIR=str(root/'vite'),CR_E2E_ARTIFACTS=str(root/'artifacts'),
        PLAYWRIGHT_BROWSERS_PATH=str(Path.home()/'.cache/ms-playwright'),
        PATH=str(Path.home()/'.nvm/versions/node/v22.23.3/bin')+':'+env['PATH'])
    cmd=['node_modules/.bin/playwright','test','e2e/auth.spec.ts','e2e/inventory-panel.spec.ts',
         'e2e/mobile-rwd.spec.ts','e2e/motion.spec.ts','e2e/qa-fixes.spec.ts',
         '--grep-invert','版本依據與平台閘道','--reporter=list','--output='+str(root/'output')]
    print('CMD', ' '.join(cmd),flush=True)
    print('PORTS',api,web,llm,flush=True)
    raise SystemExit(subprocess.call(cmd,cwd='apps/web',env=env,timeout=540))
PY
```

</details>

<details>
<summary>講師／學生 9 項回環瀏覽器回放（9 passed）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:$HOME/.nvm/versions/node/v22.23.3/bin:/usr/bin:/bin" CR_VENV="$HOME/cr-project/.venv" PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright" PYTHONPATH=apps/api:packages/contracts:tests/acceptance PYTHONDONTWRITEBYTECODE=1 python -u - <<'PY'
import os,tempfile,pytest,subprocess,threading,socket,time,json,uvicorn
from pathlib import Path
d=tempfile.TemporaryDirectory()
root=Path(d.name)
os.environ.update(CR_DATA_DIR=d.name,TMPDIR=d.name,HOME=d.name,CR_ALLOWED_CIDRS='127.0.0.1/32',CR_ADMIN_PASS='temporary')
import test_platform_acceptance as a
from app.poc import service,trace
from app.validator import runner as v
from app.main import app
mp=pytest.MonkeyPatch()
gen=a.platform.__wrapped__(root,mp)
f=next(gen)
teach=f.as_user('teach')
sid,generated=a.prepare(teach)
ir=a.store.get(sid)
a.assign(teach,sid,'alice')
plan=a.ok(teach.post('/api/poc/'+sid+'/plan'))
print('Equifax IR',[(s.get('id'),s.get('name'),s.get('host_ref'),s.get('cve')) for s in ir['services']])
print('plan',[(i['action_id'],i['strategy'],i.get('service_ref'),service._compose_service_ref(ir,i),i.get('not_executable_reason')) for i in plan['items']])
print('trace',[(s['action_id'],s['planned']['host_ref'],s['planned']['target'],s['planned']['service']) for s in trace.build_trace(sid)['steps']])
print('generated',[(h['id'],h.get('image_hint')) for h in ir['environment_plan']['hosts']])
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi import HTTPException
from app.deploy import manager as m
state={'state':'running','backend':'local-docker','ok':True,'containers':[]}
def change(s):
    state['state']=s
    return dict(state)
for key,fn in dict(do_status=lambda *a:dict(state),deploy_preflight=lambda *a:dict(state),
    do_health=lambda *a:dict(state),do_up=lambda *a:change('running'),do_down=lambda *a:change('not_created'),
    records=lambda *a:[],vulnerable_hosts=lambda *a:[],
    compose_ps_result=lambda *a:dict(returncode=0,stdout=json.dumps([dict(Service=h['id'],State='running')
        for h in ir['environment_plan']['hosts']])),
    probe_in_service=lambda *a,**k:dict(returncode=0,stdout='CONNECTED',stderr=''),
    exec_in_service=lambda *a,**k:dict(returncode=0,stdout='python-runtime-ok accepting connections 16.16',stderr='')).items():
    mp.setattr(m,key,fn)
mp.setattr(v,'_attack_isolation_ok',lambda *a:(True,'QA'))
mp.setattr(v,'_ATTACK_PROBES',{'vuln-struts2-s2-045':lambda *a:('PASS','QA','fake observation',True)})
mp.setattr(v,'_probe_blocked_all_addresses',lambda *a:('PASS','QA'))
report=a.ok(teach.post(f'/api/validate/{sid}/run'))
print('validation',report['levels'],report['fidelity']['reproduced'])
subprocess.check_call(['node_modules/.bin/vite','build','--outDir',str(root/'dist')],cwd='apps/web')
from app.deploy import events
@app.post('/review/progress')
def qa_progress():
    with events.run(sid,'up','local-docker') as finish:
        events.stage('compose_up')
        finish({'ok':True,'state':'running'})
    return {'ok':True}
app.mount('/assets',StaticFiles(directory=str(root/'dist'/'assets')))
@app.get('/{page:path}')
def web(page):
    if page.startswith('api/'): raise HTTPException(404)
    return FileResponse(str(root/'dist'/'index.html'))
sock=socket.socket()
sock.bind(('127.0.0.1',0))
port=str(sock.getsockname()[1])
srv=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',log_level='error',timeout_graceful_shutdown=2))
th=threading.Thread(target=srv.run,kwargs={'sockets':[sock]},daemon=True)
th.start()
os.environ.update(CR_E2E_API_PORT=port,CR_E2E_WEB_PORT=port,CR_E2E_SCENARIO=sid,CR_VITE_CACHE_DIR=d.name+'/cache',
    CR_E2E_ARTIFACTS=d.name+'/evidence',npm_config_cache=d.name+'/npm')
try:
    while not srv.started and th.is_alive(): time.sleep(.02)
    assert srv.started
    cmd=['node_modules/.bin/playwright','test','e2e/auth.spec.ts','e2e/mobile-rwd.spec.ts','--grep','login:|deploy|PoC page',
         '--reporter=list','--output='+d.name+'/output','--timeout=20000']
    print('spec exit',subprocess.call(cmd,cwd='apps/web',timeout=200))
    js=r"""
const {chromium}=require('playwright')
const baseURL='http://127.0.0.1:'+process.env.CR_E2E_WEB_PORT
;(async()=>{
 const browser=await chromium.launch({headless:true})
 try {
  for (const [name,lang,width] of [['alice','zh-TW',390],['teach','en',1280]]){
   const p=await browser.newPage({baseURL,viewport:{width,height:890},reducedMotion:'reduce'})
   p.setDefaultTimeout(9000)
   p.on('dialog',d=>d.accept())
   const api=[],errors=[]
   p.on('pageerror',e=>errors.push(e.message))
   p.on('response',r=>{if(r.url().includes('/api/'))api.push([r.request().method(),new URL(r.url()).pathname,r.status()])})
   const res=await p.request.post('/api/auth/login',{data:{username:name,password:name+'-pass'}})
   const u=await res.json()
   await p.addInitScript(({lang,u,sid})=>Object.assign(localStorage,{'cr.locale':lang,'cr.scenario':sid,
     'cr.auth.token':u.token,'cr.auth.user':JSON.stringify(u)}),{lang,u,sid:process.env.CR_E2E_SCENARIO})
   try {
    if(name==='alice'){
     await p.goto('/student')
     await p.locator('.lab-actions button.primary').first().click()
     await p.getByTestId('lab-terminal').waitFor()
     const command=p.locator('#lab-term-input')
     await command.fill('echo QA')
     await Promise.all([p.waitForResponse(r=>r.url().endsWith('/lab/exec')),command.press('Enter')])
     const flag=p.locator('#flag-input')
     await flag.fill('FLAG{customer-table}')
     await flag.press('Enter')
     await p.getByTestId('flag-solved').waitFor()
     await p.locator('.lab-actions button.danger').click()
     await p.locator('.lab-actions button.primary').first().waitFor()
     if(api.some(a=>a[1].startsWith('/api/poc/')||a[1].startsWith('/api/validate/'))) throw Error('wrong endpoint')
    }else{
     for(const route of ['/','/import','/analysis','/missing','/flow','/deps','/topology','/iac','/deploy','/report','/poc','/exercises']){
       const start=api.length
       await p.goto(route)
       await p.locator('main.main').waitFor()
       await p.waitForTimeout(300)
       const calls=api.slice(start)
       const refused=calls.filter(x=>x[2]===401||x[2]===403)
       console.log('PAGE',route,'HTTP',calls.map(x=>x[1]+':'+x[2]).join(','),'REFUSED',refused.length)
       if(refused.length)throw Error('stage denied '+route)
     }
     const liveSocket=p.waitForEvent('websocket',w=>w.url().includes('/api/deploy/') && w.url().endsWith('/events'))
     await p.goto('/deploy')
     const ws=await liveSocket
     if(new URL(ws.url()).search)throw Error('token in websocket URL')
     await p.locator('.placement-panel').waitFor()
     const triggered=await p.request.post('/review/progress')
     if(!triggered.ok())throw Error('synthetic event failed')
     await p.getByTestId('deploy-progress').waitFor()
     console.log('LIVE PROGRESS',ws.url(),'visible',await p.getByTestId('deploy-progress').count())
     for(const [sel,act] of [['danger','down'],['primary','up']]){
       const [res]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/'+act)),p.locator('.page button.'+sel).first().click()])
       if(!res.ok()) throw Error('deploy HTTP '+res.status())
     }
     await p.goto('/report')
     await p.getByTestId('level-full_chain').waitFor()
     const [rr]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/run')),p.locator('.page button').first().click()])
     if(!rr.ok())throw Error('report HTTP '+rr.status())
     await p.getByTestId('level-full_chain').getByTestId('trace-open').last().click()
     await p.getByTestId('trace-dialog').waitFor()
    }
   }finally{console.log(name,'API',api.map(a=>a[1].split('/').pop()+'='+a[2]),'errors',errors)}
   if(errors.length||api.some(a=>a[2]>=400 && !(a[2]===404 && a[1].endsWith('/source/file'))))throw Error('flow error')
   await p.close()
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
"""
    browser_exit=subprocess.call(['node','-e',js],cwd='apps/web',timeout=80)
    print('browser exit',browser_exit)
    assert browser_exit==0
    print('lab idle',a.provisioning.wait_idle(20),'empty',not a.lab_vms(f.farm))
finally:
    srv.should_exit=True
    th.join(8)
    print('stopped',not th.is_alive())
    gen.close()
    mp.undo()
    d.cleanup()
PY
```

</details>

<details>
<summary>舊 session 的首包 replay 競態（4 筆歷史事件外送）</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python -B - <<'PY'
import os,tempfile
from unittest.mock import patch
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
with tempfile.TemporaryDirectory(prefix='artex-r1f-replay-') as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.main import app
 from app import store_auth
 from app.deploy import events
 u=store_auth.create_user('teach','pass','instructor')
 token=store_auth.create_session(u['id'])['token']
 with events.run('s1','up','local-docker') as done: done({'ok':True,'state':'running'})
 old=events.subscribe
 def during_handshake(sid,session=None):
  result=old(sid,session)
  print('deleted inside subscribe',store_auth.delete_session(token))
  return result
 with patch.object(events,'subscribe',side_effect=during_handshake):
  with TestClient(app).websocket_connect('/api/deploy/s1/events',subprotocols=['cr-session',token]) as ws:
   msg=ws.receive_json()
   print('token live',store_auth.get_session_user(token) is not None,'first packet',msg['type'],'replayed events',len(msg['events']))
   events.revoke_session(token)
   try: ws.receive_json()
   except WebSocketDisconnect as e: print('closed',e.code)
PY
```

</details>

<details>
<summary>登出後 run_started 傳送競態</summary>

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python -B - <<'PY'
import asyncio,os,tempfile,threading
from unittest.mock import patch
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket,WebSocketDisconnect
with tempfile.TemporaryDirectory(prefix='artex-r1f-live-race-') as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.main import app
 from app import store_auth
 from app.deploy import events
 u=store_auth.create_user('teach','pass','instructor')
 token=store_auth.create_session(u['id'])['token']
 c=TestClient(app)
 entered=threading.Event(); release=threading.Event(); original=WebSocket.send_json
 async def paused_send(self,data,mode='text'):
  if data.get('type')=='run_started':
   entered.set()
   await asyncio.to_thread(release.wait)
  return await original(self,data,mode)
 with patch.object(WebSocket,'send_json',paused_send):
  with c.websocket_connect('/api/deploy/s1/events',headers={'Authorization':'Bearer '+token}) as ws:
   print('initial',ws.receive_json()['type'])
   with events.run('s1','up','local-docker') as done: done({'ok':True,'state':'running'})
   assert entered.wait(3),'run_started did not reach send'
   print('logout',c.post('/api/auth/logout',headers={'Authorization':'Bearer '+token}).status_code,'session live',store_auth.get_session_user(token) is not None)
   release.set()
   print('first packet after logout',ws.receive_json()['type'])
   try: ws.receive_json()
   except WebSocketDisconnect as e: print('then closed',e.code)
PY
```

</details>

<details>
<summary>ARTEX 靜態片段比對（1,956 視窗、0 命中）</summary>

```bash
python3 -B - <<'PY'
import collections, re, subprocess, tarfile, urllib.request, pathlib
rev='5f949de9b40e45f94ffe18f9e902c74b89614d58'
url=f'https://codeload.github.com/BaaRai/ARTEX/tar.gz/{rev}'
diff=subprocess.check_output(['git','diff','-U0','fcf3ea7..ce77c85','--','apps','packages']).decode()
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
