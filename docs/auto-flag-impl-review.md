# 自動種旗實作獨立審查

**NO-GO。即使只用一個新建、可拋棄的 lab，也先暫緩真機驗收。** 假機房中，零網卡工作機的建立識別碼已不符，系統仍寫入且回報成功。種旗逾時後也能立即重設，無法證明前一個客體程序已結束。兩項都直接影響可安全操作的範圍。

- 審查日期為 2026-12-30。分支 `agent/auto-flag`，HEAD 為 `e452e6a17ec6a2a907f778aebed59752120166e4`。審查 `e3aecf7..e452e6a` 的四筆提交，另核對基線 `e3aecf7` 已加入的 planner、schema、核准判斷和 JSON 過濾。下列行號均指 HEAD。後端路徑以 `apps/api/app/` 為根，其他路徑從 repository 根目錄起算。
- 依 `docs/auto-flag-planting-design.md:100–132` 第 5 節優先，並核對 `docs/auto-flag-planting-review.md:99–121,138–167` 及 `docs/auto-flag-planting-implementation.md:29–50,61–74` 的主張。
- 兩批既有測試共 **266 passed，0 failed，0 skipped，4 則警告**。以下另列離線補測，未計入 pytest 數字。全程未啟動其他 Agent、實體服務、Docker 或 Proxmox。只新增本報告，未修改原始碼、測試或提交。

## 依嚴重程度排序的發現

### 嚴重 1　零網卡工作機的現場身分未綁到建立時的 nonce

`deploy/backends/proxmox.py:774–786,815–820` 在預留資料及 VM 描述中寫入 `creation_nonce`。新 fence 在 `deploy/backends/proxmox.py:2719–2746` 核對 VMID、scenario、host、active、generation 和隔離，但一般工作機的 `_assert_owned`（`deploy/backends/proxmox.py:2585–2601`）、零網卡隔離（`deploy/backends/proxmox.py:1211–1229,1288–1296`）及每次命令的 `deploy/pve_client.py:606–623` 均未比較這兩份 nonce。generation 取自預留表，單憑它無法證明目前佔用同一 VMID 的仍是原機。舊 SSH training 另有 `deploy/backends/proxmox.py:1463–1478` 的核對，Kali 也另有雙重核對。

**重現**　用 `flags/test_deploy_paths.py:27–43` 的 FlagFarm、規劃器產生的 nginx 情境及真正的後端身分與隔離檢查。先確認兩份 nonce 相同，僅在假機房改變 VM 描述的 nonce。隔離仍通過，觀察到兩次 Compose exec，結果為 `planted`。應在寫入和讀回各自送出前核對預留身分、角色、建立 nonce 及預期部署，任一不符或缺失就拒絕。可比照 `deploy/backends/proxmox.py:2517–2525` 的 teardown 核對。驗收應要求錯 nonce 時 **零次種旗命令**。

### 嚴重 2　逾時或程序中斷會丟失生命週期保護

正常時 `deploy/backends/proxmox.py:154–162,2720–2746` 的排他鎖涵蓋寫入與查詢。但 `deploy/backends/proxmox.py:3111–3122` 逾時只結束輪詢，未確認客體程序已退出。`flags/planter.py:154–161,227–257` 退出 session 釋鎖後記 `unknown`。`flags/rounds.py:24–28,90–104` 的 operation id 沒有條件更新、程序追蹤或復原機制。reset、down、recovery 只查 probe 作業（`deploy/backends/proxmox.py:367–373,1091–1100,2307–2310,2512–2516`），Kali 清理也沿用這些路徑（`deploy/backends/proxmox.py:2071–2102`）。

**重現**　假工作機送出命令時拋 TimeoutError，回傳 `unknown`，緊接的假 reset 成功。這證實未阻擋後續操作，未測量真機程序是否存活。重試、重設或回收前，需有可跨重啟的作業紀錄，綁定同代 VM 與本次操作，確認客體工作已完成或已停止。無法確認時保留阻擋。現有 `flags/test_planter.py:240–250` 直接重試，未驗證這項前提。

### 高 1　新核准可以套用到先前部署的容器

`deploy/manager.py:957–962,995–1000,1026–1038` 及 `provisioning.py:686–699,721–725` 先選 Compose，再於 up 完成後種旗。`flags/planter.py:51–66,270–298,307–315` 的 context 沒有部署時的 Compose 或 placement 摘要，重新查詢可編輯的最新 IR。`flags/rounds.py:63–73` 重用 lab 時只核對情境與 owner。`flags/planter.py:215–221` 的摘要比對只能保護已有摘要的回合，首次種旗直接採用最新值。`deploy/backends/proxmox.py:2742–2746` 兩次均靠 service 名稱尋址，未固定實際容器 ID、映像或啟動代次。

**重現**　假機房用計畫 A 完成 up，在首次種旗前切到另一份已核准計畫 B。寫入和讀回命令均選了只存在於 B 的 service。FakeGuest 不核對該服務是否存在，故此實驗只證明路由錯誤。應在部署前固定核准版本、placement、Compose 與服務身分，核對送入 guest 的實際版本。重入及 reset 應使用該 lab 的版本，無法核對就停止種旗。講師頁及學生目標也從最新計畫取值（`routers/exercises.py:104–110,119–127,266–274`），不同版本共存時可能顯示錯誤位置或任務。

### 高 2　核准摘要有作用，但核准者與學員啟動流程仍有缺口

- `routers/planning.py:25–28,82–83,104–112,127–146` 沿用無角色驗證的核准入口，接受請求中的 `approved_by`，此次新增了建立或更新評分題目的副作用。`main.py:24–29` 只限制來源地址。既有 `tests/acceptance/test_platform_acceptance.py:86–92,109–115,239–245` 及補測都以未登入的 TestClient 成功核准並建題。`routers/scenario.py:41–46,109–124` 另允許整份 IR 更新，包含 approval 欄位。`store.py:99–108` 雖遞增版本，`planner/approval.py:66–98` 仍以 IR 內的核准資料作判斷。摘要能偵測變更，不能證明是講師核准。
- `routers/deploy.py:54–78` 原有 test approval、拓樸與 inventory 守門保留。學員的 `provisioning.py:315–324,401–405,686–699` 和 `iac/generator.py:1173–1193` 在 up 前只核對 inventory 和生成內容。種旗本身會以 `flags/planter.py:284–298,313–315` 拒絕過期 placement，但此時 VM 已啟動。此部署差異先前存在。應由授權者建立伺服器管理的核准紀錄，編輯時清除外來核准資料，並在排隊後實際啟動前重驗。

### 高 3　停止後仍可首次得分，reset 失敗仍顯示已驗證

- `provisioning.py:860–867,890–895` 停機後呼叫 `end_lab`。`flags/rounds.py:107–114` 保留成功狀態，`flags/rounds.py:128–132,157–174` 只排除已被新回合取代的資料，未排除 `ended_at` 或核對當前 ready lab。`store_auth.py:460–469,501–508` 沿用這一筆。**補測**在假 Kali lab 尚未有任何答題紀錄時停止，確認 lab 為 `none`、回合 `ended=true`，學生仍看到 `planted`，首次交舊旗得到 HTTP 200、`correct=true`、`solved=true`。停機至新回合建立之間及新建回合失敗時都有空窗。歷史成績應保留，交旗資格應獨立核對當前 lab、owner、回合、版本及可使用狀態。
- `deploy/manager.py:1480–1494` 在 reset 成功後才重種，先前驗證到 `flags/planter.py:227–231` 才清除。`deploy/backends/proxmox.py:1127–1149` 可能已回滾又在重啟或隔離檢查失敗。**補測**清空假客體的檔案並使回滾後的 QGA 等待失敗，reset 回報失敗，但資料仍為 `planted / placement_verified=1`。學員重複 start 也直接回舊狀態（`provisioning.py:391–396`）。回滾前應使驗證失效，容器或 VM 重啟後應重驗。`flags/test_planter.py:319–326` 主動再呼叫 planter，未涵蓋失敗前段。

### 高 4　錯誤處理、診斷與切換題型有明文路徑

| 路徑 | 證據與離線結果 |
| --- | --- |
| PVE journal | `deploy/pve_client.py:69–97,859–871` 正常摘要只保留命令與輸出雜湊和長度。HTTP 非 2xx 卻在 `deploy/pve_client.py:354–355,378–388` 把回應前 2048 bytes 經通用遮罩後放進 `records.error` 及例外。`deploy/pve_client.py:19–20,47–55` 未涵蓋平台旗標。模擬 exec-status HTTP 500 且 body 含測試旗，journal 與例外均有明文。planter 捕捉後只記類別，未見該例外直接傳給前端。既有假機房 `deploy/backends/test_kali_lab.py:67–72` 跳過真正的 HTTP 錯誤處理。 |
| API 驗證錯誤 | `routers/exercises.py:52–54,277–290` 只處理進入 handler 後的錯誤，`main.py:32–54` 僅過濾 placement。補測將已種的測試旗包在型別錯誤的 value 陣列中，HTTP 422 的驗證錯誤原樣包含輸入。這是回顯呼叫者送入的值，未見後端洩露未提交的正解。 |
| 客體日誌及部署紀錄 | `flags/planter.py:104–127` 將旗標放入 argv，DB 寫入更放入 SQL 常值。若客體記錄命令或錯誤 SQL，就可能留下明文。`deploy/manager.py:1332–1344,1140–1143,1184–1205` 會收集先前容器的 log tail、healthcheck 輸出並保存及回傳，`routers/deploy.py:81–83,128–131` 可回傳失敗內容及紀錄。注入含測試旗的模擬舊日誌後，紀錄及失敗結果均含旗，該次進度事件沒有。未觀察真實客體日誌，不能斷言每個引擎實際都會記錄。 |
| 題型切換 | **提交當下為 planted 的已記錄嘗試**，正誤均使用摘要、長度、判定與識別欄位，`submitted=NULL`。但 `store_auth.py:499–521,283–294` 依當下來源決定是否保存原文。切到 typed 後再交先前的真旗，判錯且資料庫存下完整原文。`tests/unit/test_flag_scoring.py:119–129` 有此情境但只驗判定。這不是 planted 分支的明文寫入，仍違反實際旗值不得落紀錄的要求。 |

應在收集前限制診斷及傳輸錯誤欄位，移除驗證錯誤中的輸入，避免把旗值嵌入可記錄的命令及 SQL，並讓跨題型交回的真旗也不落明文。另以含測試旗的輸出、錯誤和逾時做端到端檢查。

### 高 5　學生仍可讀出位置資訊，ZIP 可包含完整 placement

`main.py:39–54` 只處理含 `flag_placement` 的 JSON，`flags/profiles.py:217–238` 移除該物件內的位置欄位及含 flag 的 notes。學生的 `/api/student/exercise` 及正常的 topology objective 確實沒有直接傳放置物件，仍有兩條旁路。

1. **JSON**　假 PII 情境下，學生取得的 `/api/planning/{id}/topology` 保留指名主機的合成個資備註和 `hosts[].seed_data`（`planner/topology.py:871–875,883–890`）。`/api/iac/{id}` 回傳的 Compose 中，同一 service 的 `CR_SEED_SQL` 可讀到目標表和欄名（`routers/iac.py:9–13,22–26`、`iac/generator.py:949–957`、`planner/synthetic_data.py:23–31`）。確認可定位主機、表與欄，沒有在該 SQL 中看到固定旗標列鍵或值。`flags/test_placement.py:230–237` 只檢查 objectives 子樹。
2. **ZIP**　`routers/poc.py:87–109` 的匯出和下載都沒有講師驗證。`poc/export/bundle.py:704–708,981–990` 直接序列化經一般秘密遮罩的 IR。以 `tests/unit/test_flag_scoring.py:31–48` 的檔案型計畫補測，學生建立及下載 full ZIP 均為 HTTP 200，內含 `scenario/scenario.json` 的完整 placement，與講師版本相同。解開逐檔檢查未發現該學生旗值或主金鑰。另用規劃器產生的 nginx、PII 及平台驗收案例，匯出均回 409。兩個規劃器案例查到預設規則的星號觸發既有解析保護（`planner/topology.py:546,638`、`poc/export/bundle.py:415–432`），這些未產生的 ZIP 不能算通過。

建議為學生使用明確允許欄位的回應，限制完整情境、IaC、匯出及既有 ZIP 下載的讀取權。講師匯出可依設計保留 placement。不可因部分案例無法匯出而依賴 409 保密。

### 高 6　讀回已截斷仍可能判定成功

`flags/planter.py:232–247` 的成功分支確實需要第二次命令、exit 0、空 stderr，並在去除至多一個尾端換行後精確比較。**未找到新回合單靠寫入成功就標為 planted 的分支。** 但 `deploy/backends/proxmox.py:3115–3120` 及 `flags/planter.py:155–158` 丟棄 `out-truncated / err-truncated`。以假的 QGA 回應保留正確可見值、同時標示截斷，實際得到 `planted`。`flags/test_planter.py:64–66,226–236` 只測內容少幾個字元。須要求結果完整且程序正常結束，傳輸層不能丟失截斷訊號。高 3 另示範沒有本次讀回仍沿用舊成功的路徑。

### 高 7　講師手動旗標僅在已有 exercise 時受到保護

`routers/auth.py:100–108` 的舊入口可以在建題前設旗。`store_auth.py:255–275` 寫 `flags`、只更新已存在的 exercise，讀取則優先採 exercise。`store_auth.py:412–425` 自動建題只看 exercises。補測先用 `set_flag` 設旗再核准，原有 flags 列雖未刪，生效來源變成 `planted`，`get_flag` 從原值變為空。應先保留或遷移這種既有選擇。已經有 typed 或 marker exercise 時，重核准及部署沒有改寫來源，補測 marker 亦為零次種旗命令。

### 中 1　檔案 profile 沒有 UID 與安全建立保證

`flags/profiles.py:21–31,70–75` 只固定路徑與 mode。`flags/planter.py:76–89` 可接受已存在的目錄，只以多次路徑檢查防符號連結，暫存檔以 PID 命名且先移除再開啟。目錄和檔案擁有者未驗證，檢查與開啟之間可能換目標。應固定執行 UID、核對目錄與檔案 owner、限制目錄寫入，採不跟隨連結的排他建立及原子替換。`flags/test_planter.py:30–35` 的字典替身不會執行這段 shell。未補齊前不宜驗收檔案 profile。

### 中 2　本機 QA 仍可能在隔離未確認時種旗

`deploy/manager.py:1085–1103` 重入時先種後查隔離，`deploy/manager.py:1153–1168,1178–1181` 首次啟動只在有漏洞映像時才因隔離失敗而撤銷成功。替身回 `isolated=false, checked=false` 且無漏洞映像時，首次及重入都回 `planted`。`flags/planter.py:163–171` 的程序內鎖只包 planter，`deploy/manager.py:1443–1451` 的 down 未共用。`deploy/backends/local_docker.py:89–91` 的逾時會轉成 returncode 124，被 `flags/planter.py:236–242` 當一般失敗。D6 仍在。若保留本機 QA 種旗，應在確認隔離後才寫、與生命週期共用鎖並正確處理未知結果。

### 中 3　來源與回合變更後，成績或畫面可沿用舊狀態

`store_auth.py:389–398,447–469,508–511` 切換來源時增加 revision，但非 planted 評分彙總所有回合，planted 顯示也未檢查 revision。補測先解出 planted 再改 typed，未交新答案即顯示已解。切回 planted 後，舊回合仍顯示 `planted`，實際提交卻得 409。另 `apps/web/src/pages/StudentPage.tsx:268–287,303–312,342–358,443–444` 的 FlagBox 只在掛載載入題目，優先採用上次提交，lab 變動只重載 brief。已解者在同頁重啟可能仍看不到新回合表單。應使用一致的回合與版本篩選，換 lab 時重載並清除先前提交結果。此 UI 項為靜態審查，未執行瀏覽器測試。

## 核對通過的部分與界線

| 檢查 | 結果及行號 |
| --- | --- |
| 金鑰與正常資料流 | `flags/keys.py:32–61,64–105,108–113` 使用私有檔案、0600 建立、拒絕符號連結及不安全權限，依 key id 取回金鑰。已有用鍵的回合時遺失金鑰不會補造（`flags/rounds.py:67–77,141–146,171–174`）。未發現主金鑰送進客體、IR、Compose、env、匯出、紀錄、journal、事件、日誌或 API 錯誤的路徑。正常流程只在執行時衍生旗值，seed 欄位初值為 NULL。未見種旗流程將旗值寫入 IR、Compose、env 或匯出內容。`flags/planter.py:250–259,333–338`、`deploy/manager.py:908–916,1033–1041`、`provisioning.py:721–725,739–742,782–807` 只傳狀態摘要，lab nonce 已移除。既有測試掃描見 `tests/acceptance/test_platform_acceptance.py:286–294`、`flags/test_deploy_paths.py:233–245`。這些不涵蓋高 4 的錯誤與跨題型路徑。 |
| 寫入、隔離與 VMID | 學員先通過兩機隔離再種旗，最後才 ready（`provisioning.py:703–725,746–752`）。Kali 用 Target 自身的 VMID、host、generation、lab nonce（`provisioning.py:794–804`、`deploy/backends/proxmox.py:1786–1795,1849–1868,1935–1964,2730–2740`）。管理命令不由學生提供 VMID，終端只選 Kali（`routers/student.py:24–29,51–69`、`provisioning.py:596–601,630–637`）。正常鎖內寫讀可擋並行 teardown，錯角色、錯 generation、錯 nonce、隔離失敗及保護 VMID 會被 Kali 路徑拒絕（`flags/test_deploy_paths.py:87–131`）。 |
| 既有安全限制 | `deploy/backends/proxmox.py:2585–2601,3097–3109` 保留受保護清單、工作機範圍、pool、標記及描述核對。`deploy/manager.py:944–955,1253–1265`、`deploy/backends/local_docker.py:164–167,217–225` 保留後端衝突與 D6 拒絕。未見為旗標新增網卡、掛載、埠、權限、擴充 guest file-write 或移除 read_only。`iac/generator.py:922–957` 沿用舊 profile 例外，基線 `planner/synthetic_data.py:12–15,23–45` 只調整合成欄位及 NULL。`flags/test_placement.py:142–151` 比較含與不含放置資訊的 Compose。 |
| 核准及舊版 | `flags/profiles.py:172–192` 摘要涵蓋計分目標和整個 placement。`routers/planning.py:104–129` 保存，`planner/approval.py:91–105` 重算。未同步更新核准時，改位置、移除或新增均失效（`flags/test_placement.py:191–217`）。補測不帶契約與摘要的舊計畫，核准檢查仍回傳 `deployable=true`。即使已有 planted 題目，`flags/planter.py:281–285,308–310` 也返回空結果，客體命令數為 0。舊 seeded IaC 若 SQL 已不同，仍須重新產生（`iac/generator.py:1189–1193`），此項與核准有效性分開。 |
| 計分、限速、揭示 | `routers/exercises.py:245–252,277–294` 由登入學生及指派選題。`flags/rounds.py:128–132,144–146,164–174` 綁 owner、回合和 revision。新回合取代舊回合後，舊旗、他人旗與講師旗均不算分，補測有自己的有效回合時提交講師旗也判錯。`store_auth.py:488–524` 用 `hmac.compare_digest`、保留長度及跨回合的學生／題目限速，解出後重交不增次數。`tests/unit/test_flag_scoring.py:238–286` 覆蓋換回合、儲存、429、重設與撤銷。`routers/exercises.py:130–143` 限講師並核對 scenario，成功回應有 `Cache-Control: no-store`。`flags/rounds.py:185–199` 僅稽核人員、回合、時間、結果等資料，未記旗值。401、403 和找不到配對的 404 先返回，未進入 reveal 稽核（`tests/unit/test_flag_scoring.py:313–335`）。 |
| 成功的意義 | `flags/rounds.py:35–45` 將管理讀回和學生取得分開，`acquisition_verified` 維持空值。`flags/test_deploy_paths.py:254–274,297–303` 驗證失敗時部署仍可 running、正常 reset 同回合重種，且未產生 PoC 成功紀錄。未驗證學生能從真實服務取得旗標。 |

## 離線測試紀錄

從 worktree 根目錄執行。兩次均停用 pytest 快取、第三方外掛自動載入及 bytecode，使用 `/tmp` 的暫存資料庫與測試工作目錄。Python audit hook 阻擋網路連線及子程序。兩批測試各有兩則 `packages/contracts/cr_contracts/__init__.py:10` 的 `jsonschema.RefResolver` 棄用警告。`git diff --check e3aecf7..e452e6a` 無輸出。

**種旗、進度及平台驗收測試**　124 passed，2 warnings，30.24s，exit 0。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 CR_LAB_SWEEPER=false ../../.venv/bin/python -B - <<'PY'
import os, sys, tempfile
temp = tempfile.TemporaryDirectory(dir="/tmp")
os.environ.update(CR_DATA_DIR=temp.name + "/data", TMPDIR=temp.name)
tempfile.tempdir = temp.name
def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system", "os.posix_spawn"}:
        raise RuntimeError("offline review: " + event)
sys.addaudithook(offline)
import pytest
sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short",
    "apps/api/app/flags", "apps/api/app/deploy/test_events.py",
    "tests/unit/test_flag_scoring.py", "tests/unit/test_flag_student_labs.py",
    "tests/acceptance/test_platform_acceptance.py"]))
PY
```

**既有規劃、題目、Kali 和 probe 生命週期回歸測試**　142 passed，2 warnings，22.39s，exit 0。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 CR_LAB_SWEEPER=false ../../.venv/bin/python -B - <<'PY'
import os, sys, tempfile
temp = tempfile.TemporaryDirectory(dir="/tmp")
os.environ.update(CR_DATA_DIR=temp.name + "/data", TMPDIR=temp.name)
tempfile.tempdir = temp.name
def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system", "os.posix_spawn"}:
        raise RuntimeError("offline review: " + event)
sys.addaudithook(offline)
import pytest
sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short",
    "apps/api/app/planner/test_composition.py", "tests/unit/test_exercises.py",
    "apps/api/app/deploy/backends/test_kali_lab.py",
    "apps/api/app/deploy/backends/test_probe_operations.py"]))
PY
```

額外補測以同一離線限制從 stdin 載入上述 fixture、TestClient、FlagFarm 和 Mock，資料均為暫存合成資料。各項觀察和觸發條件列在發現中，沒有留下腳本、ZIP、金鑰或真實旗值。正常測試通過不代表這些補測符合規格。未執行真實 DB client、客體 shell、PVE、Docker、瀏覽器或學員取得路徑。

## 重新評估單一 lab 的條件

1. 先將本次反例納入替身回歸。須證明身分、部署摘要、角色或隔離不符時不送寫入，未知程序仍受保護，重設失敗及截斷均不得顯示已驗證。計分與顯示須區分歷史和可交旗的回合。補齊授權、位置過濾、講師既有旗標保留及錯誤資料保護，重跑上述兩批和新增反例。
2. Lead 確認授權與驗收範圍。`docs/auto-flag-planting-implementation.md:74` 已註明 `docs/approved-scope.md` 尚缺本功能條目。先指定單一已通過上述檢查的模式與 profile。未通過檔案安全檢查時排除檔案型，未修正本機隔離時排除本機 QA。其他模式的測試不得代替本次路徑。
3. 通過重審後，僅由 Lead 使用一個新建且可證實歸屬的拋棄式 lab，依 `docs/auto-flag-planting-review.md:147–154` 先查容量、quota、pool、受保護 VMID、nonce、出口及隔離。不得改橋接、ACL 或既有 VM。核對寫讀、拒絕錯旗、受控失敗、適用的重設或重建、日誌與匯出去密，最後確認僅本次資源已清除且預留釋放。Kali reset 維持不支援。單一 lab 的管理讀回不能證明其他引擎、跨學員隔離或學員取得成功。

## 複審 f723c83

**NO-GO。仍暫緩單一拋棄式 lab 的真機驗收。** 最直接的風險是未能證明客體程序結束就可清理，反過來也可能一直無法釋放容量。另有最後一次身分檢查未擋住變更、核准與 Compose 版本混用、舊驗證可重新生效，以及位置和明文保護缺口。限制為一個 lab 仍會遇到這些情況。

2026-12-30，`agent/auto-flag`，核對 `e452e6a..f723c83` 的 `93913a2`、`b140055`、`f723c83` 與 `docs/auto-flag-impl-review-response.md:13–47`。以下行號均依 `f723c8343093a72824ba700c4468c81121af2714`，後端相對於 `apps/api/app/`。沿用設計第 5 節及前審的驗收要求。兩批離線測試共 **350 passed，0 failed，0 skipped，4 則棄用警告**。另外用替身注入故障及控制執行順序，結果如下，未算入 pytest 數字。

### 嚴重 1　部分修正。每次會重查，但最後讀到不相符的身分仍可發出命令

- `deploy/backends/proxmox.py:2819–2854,2863–2887` 在開啟 session 和每次 `ps → write → read → ps` 前都執行 `verify()`。檢查 active reservation、情境、host、VMID、generation、角色、預留與現場 nonce 及 VM 描述的 Compose 摘要。Kali 另核對 Target、兩個 nonce、角色及 lab（`deploy/backends/proxmox.py:1900–1919`）。隔離在 session 開頭驗一次。學員入口由伺服器選 VM，管理命令用 Target，學生終端用 Kali（`provisioning.py:734–753,821–836,620–625,641–661`、`routers/student.py:51–69`）。原零網卡反例已擋下（`flags/test_deploy_paths.py:469–504`）。補測在首個 ps 後分別改建立 nonce、lab nonce、lab 角色及 Compose 摘要，四次均為零次寫入。
- **仍可誤寫。** `verify()` 後還有兩次現場讀取。`deploy/backends/proxmox.py:3246–3262,2641–2657` 和 `deploy/pve_client.py:426–439,609–626` 僅重查通用 ownership。用 FlagFarm 在寫入即將進入真正的 `request_owned` 前，分別改 Target 的建立 nonce、lab 角色或 Compose 摘要。最後的 config GET 已讀到異動，三次仍各送出一次寫入，假客體已有旗，下一次檢查才回 `unknown`。這是模擬控制平面變動，未假定學生有修改 PVE 的能力。應將同一組預期身分帶至最後的 ownership 核對，讀到任何衝突即拒絕，本例須為零寫入。
- 核對的摘要來自 VM 描述。命令仍以客體檔案及服務名執行（`deploy/backends/proxmox.py:66–69,2844–2845,2881–2887`）。只在假客體 Compose 加一行註解、保留原描述仍為 `planted`。這只證明未重算實際檔案，替身不會執行 Compose。另見高 1。

### 嚴重 2　未結案。作業可提早解除，也可能無限期阻塞

**正常路徑改善。** 排他鎖跨越整次寫讀，另有獨立提交的 `.flagops`。每次命令前更新期限，取得 PID 後保存。連線拋錯時留下 `uncertain`（`deploy/backends/proxmox.py:155–163,401–435,2856–2895`）。有預留的 reset、recover、down 及新種旗 session 都會查詢（同檔 `1150–1151,2362–2364,2571–2572,2850–2851`）。補測重建 backend 後仍阻擋，恢復相同 PID 的退出回覆後重試清理成功。

| 補測條件 | 實際結果與證據 |
| --- | --- |
| exec POST 已發出，回覆遺失，沒有 PID | 先阻擋。讓 API 時鐘前進 120 秒，假客體程序仍無結束證據，即可清除作業並成功 down。期限從送出前開始算，另加 5 秒及 30 秒。`deploy/backends/proxmox.py:2775–2792,2865–2877` 沒有確認何時真正啟動或停止。既有測試 `flags/test_deploy_paths.py:263–282,570–574` 把時間經過當成完成。 |
| 寫入回覆為空物件，或 timeout 包裝程序返回 124 | 前者 `failed`，後者 `unknown`，兩者均立即沒有 active 作業且可 down。`deploy/backends/proxmox.py:3263–3267,2870–2879,2889–2895` 只要函式返回就移除 lost 標記。`timeout` 包住 VM 裡的 Compose 用戶端，沒有容器內任務已停止的證據。未以真機推定該任務必然存活。 |
| 有 PID，但狀態永久不可查，或 VM 身分已變 | 模擬過一天仍為 `uncertain`，recover、down 都失敗。Kali 可先被清掉，Target 仍在，網段未釋放（`deploy/backends/proxmox.py:2125–2156,2174–2182`）。反向補測更換現場 nonce 和摘要後，同 PID 的退出回覆仍清掉舊作業。`deploy/backends/proxmox.py:418–427,2764–2792` 按 VMID 查詢，未驗 generation、nonce、啟動代次或 PID 所屬操作。 |
| 只在暫存替身庫模擬遺失 Target 預留，保留所有權及未決作業 | 假機房的 orphan reaper 回報已移除 Target，作業仍 `uncertain`。`deploy/backends/proxmox.py:2059–2072,2312–2318,2454–2472,2518–2553` 的無預留清理未查 flag 作業。一般預留存在時不走這條路。 |
| 學員 lab 清理連續失敗，之後後端恢復 | 累計 5 次後再 stop 及 sweep 都未重試。仍為 `teardown_failed` 且佔用名額。`provisioning.py:69–72,459–479,935–951,998–1004`。回覆文件第 44–45 行漏了重試上限。 |

**操作員目前沒有保證安全的通用解法。** 若原 VM、原程序的退出證據恢復，既有檢查與清理可重試。若 PID 永遠不可查，或學員清理已用盡重試，未找到可核實身分、補登終止證據並重啟清理的受控流程。這是持續阻塞，未發現 SQLite 互鎖。不得靠刪作業列、改期限、移除預留或強制重用 VMID 解鎖。應持久保存與該代客體及容器工作相綁的完成證據，未確認前持續阻擋所有清理入口。提供經授權、留稽核的查詢與復原流程，在可驗證原工作確已結束或原實例已不存在時才解除，並可重試耗盡次數的清理。

### 高 1–7

**高 1　部分修正。核准後的快照能保留，取得快照前仍可能混用版本。** `flags/planter.py:361–401,407–423,429–459` 在 up 前擷取 placement，`flags/rounds.py:67–89` 固定回合資料。up 後改核准不再改種新服務，講師與學生視圖也依回合（`routers/exercises.py:125–139,278–287`）。但 `provisioning.py:710–726` 先讀 Compose 和埠，等待後端鎖後才讀核准。講師路徑也分開讀（`deploy/manager.py:1013–1018,1048–1056,1085–1091`）。`iac/generator.py:1180–1193` 只驗讀檔當時的計畫。補測在第二次準備核准時將同名 web 的 nginx 計畫換成已核准的 PostgreSQL 計畫，舊 Compose 仍送給 up，兩次 exec 都選了 psql。替身接受而回 `planted`，真 nginx 能否執行 psql 未驗證。這證明會將寫入內容送向錯誤的服務版本。`flags/planter.py:284–298,311–336` 只比服務名和首尾容器 ID，未把命令固定到該容器。應在同一版計畫下核對最終 Compose、實際映像、服務、核准和發布埠，持有同一容器身分完成寫讀。

**高 2　核准者已修正，學員啟動仍有缺口。** `routers/planning.py:94–96,112–146`、`routers/scenario.py:119–127`、`store_auth.py:343–366`、`flags/planter.py:377–390` 以講師 session 和伺服器紀錄綁版本、連線與 placement。補測匿名初次核准回 200，未建題、無種旗資格。已有 planted 題且保留契約時，清除伺服器核准後得到 `not_ready`，零台假 VM。但移除契約和核准、保留 planted 題，`prepare()` 回 None，`provisioning.py:400–407,423–425,720–726` 仍啟動一台並回 `ready / flag=None`。此測試使用固定的有效 Compose 替身，未測真實 IaC 重新產生。需區分沒有種旗題的舊計畫與缺少契約的 planted 題。原相容性測試 `flags/test_placement.py:191–217` 通過，舊版無 placement 的核准仍有效，新增、移除或變更位置須重核准。

**高 3　停止與一般 reset 已修正，重驗及並行 reset 仍有空窗。**

- `routers/exercises.py:257–265,290–307` 依登入者和指派選題。`flags/rounds.py:137–165,197–210`、`provisioning.py:392–397,473–479`、`store_auth.py:569–599` 只允許自己未被取代、未結束、版本一致、已驗證且 ready 的回合。補測 stop 後 ready id 為空且拒絕計分，換回合後舊旗及他人旗判錯，本人旗判對。講師旗、撤銷與限速見 `tests/unit/test_flag_scoring.py:214–245,284–301`。比較使用 `hmac.compare_digest`，未改輸入長度、限速或已解後的次數規則。
- `provisioning.py:414–418,842–853` 對 ready 重入只排入背景重驗，`flags/planter.py:304–308` 才清除舊驗證。補測清空假客體旗檔，延後背景工作，重入立即返回 ready，首次交舊旗仍判對。執行重驗並使讀回不符後才變 failed。這時資料庫的回合雖符合上述條件，客體已無旗。
- `deploy/manager.py:1558–1579` 在 rollback 前失效，單獨失敗已通過 `flags/test_deploy_paths.py:532–550`。但失效在 backend 取得鎖之前，`flags/rounds.py:92–106` 更新只看 round id。補測在失效後、真正進入 reset 前插入同回合重種，再模擬回滾清空及 QGA 失敗，reset 失敗且無檔案，回合仍為 `planted`。另測 PVE 重入隔離失敗，拒絕部署但舊回合仍為 `planted`（`deploy/manager.py:1019–1037`）。需讓失效、重驗與生命週期序列化，避免較舊的結果覆蓋目前狀態。

**高 4　部分修正。正常傳輸及提交已改善，清理錯誤仍會保存明文。**

- `flags/planter.py:117–169,317–323` 的檔案內容或含旗 SQL 只送寫入 stdin。PVE 用 `input-data`，本機用 subprocess input（`deploy/backends/proxmox.py:2871–2882,3255–3262`、`deploy/backends/local_docker.py:78–90,220–230`）。兩邊 argv 都沒有旗。SQL 仍含明文常值，安靜設定能否在實際資料庫阻止所有記錄，離線測試無法證明。`flags/keys.py:66–113` 的金鑰未見送出，補測遺失金鑰後交旗回 409，沒有自動補造。
- 本次檢查未見正常流程將真旗或金鑰寫至 IR、Compose、env、部署紀錄、進度或匯出。講師 full ZIP 成功，逐檔掃描兩個回合的旗值與金鑰均未命中。PVE 請求與 exec-status 留摘要，HTTP 500 的真旗已遮罩，422 不再回顯測試旗（`deploy/pve_client.py:49–57,72–100,381–391,862–874`、`main.py:84–89`、`deploy/manager.py:68–80,987–991`）。`store_auth.py:290–307,334–338,593–599` 兩條提交路徑均只保留 planted 嘗試的摘要、長度、判定及必要識別資料。補測正誤兩筆 `submitted=NULL`，均有 64 字元摘要及正確長度，轉 typed 後交舊旗也無原文。
- **反例。** 將該 lab 的實際測試旗放入假後端 down 例外，recover 也失敗。`provisioning.py:894–910,935–950,230–234` 直接把錯誤存進 `student_labs.error`。資料列與講師 `list_live` 有明文，學生 `lab_view` 和經遮罩的部署稽核沒有（`provisioning.py:483–525`）。這是診斷資料注入，未觀察真實後端是否會產生該文字。應統一在保存前改用安全代碼。位置未被遮罩的另一反例見高 5。
- 揭示仍限講師、比對情境、回 `no-store` 且稽核無值（`routers/exercises.py:142–155`、`flags/rounds.py:222–237`）。補測匿名 401、學生 403。已結束的回合拒絕。只被取代或切換來源、尚未標 ended 的回合，講師仍能揭示，該權限不代表可交旗。驗證角色前或找不到配對即返回的請求仍不進 reveal 稽核。

**高 5　部分修正。planted 期間的 HTTP 守門通過，ZIP 和事件仍可透露位置。**

- `main.py:37–81`、`store_auth.py:486–489` 只在目前來源為 planted 時擋住受保護的路徑。既有路由矩陣通過（`tests/unit/test_flag_scoring.py:321–371`），補測該狀態下匿名讀 topology、學生匯出和下載均 403。學生題目僅回目標種類。內部 `flag_rounds.placement_json` 及講師視圖為保存該代計畫所需，應維持僅授權可讀。
- **ZIP。** 用同一檔案型情境，建題前匿名建立及下載 full ZIP 都回 200，切至 typed 後學生兩個操作也都回 200。兩次 `scenario/scenario.json` 的完整 placement 均等於講師原件。`flags/profiles.py:248–265` 只改 JSON，`routers/poc.py:87–109`、`poc/export/bundle.py:704–708,981–990` 未限制此時的檔案。日後以同位置核准，事前下載者已知答案位置。應按資料內容及存取者保護匯出與既有下載，涵蓋建題前及切換來源後。
- **WebSocket。** `routers/deploy.py:134–153` 只有來源限制。`deploy/events.py:65–71,115–134` 會傳失敗文字，`deploy/backends/proxmox.py:1008–1011` 及 `deploy/manager.py:1210–1214` 也將錯誤送入進度。`flags/scrub.py:12–29` 只辨識旗形。補測使 manager 失敗訊息同時含測試旗及真實 profile 路徑，匿名、學生均能收到 replay 中的路徑，旗值已遮罩。另模擬 PVE HTTP 500 含同一訊息，journal 和例外均保留路徑。這驗證了診斷轉送能力，正常種旗階段只傳狀態與代碼（`deploy/manager.py:898–905`）。建議事件只傳允許的欄位及錯誤代碼，且部署事件比照 HTTP 權限。

**高 6　原截斷反例已修正，異常回覆未完全拒絕。** `deploy/backends/proxmox.py:3269–3281`、`flags/planter.py:192–196,317–336` 拒絕讀回非零、stderr、截斷、signal 及不精確值，最多忽略一個末尾換行。補測讀回帶 signal 判 failed。正常路徑未見只寫就報成功。但 `deploy/backends/proxmox.py:3263–3265` 在無有效 PID 時直接返回回覆物件。令兩次 exec 的非標準回覆帶 `exited=false`、`exitcode=0` 及匹配的 stdout，仍得到 `planted`，未輪詢確認退出。另只使首尾 ps 的輸出標示截斷且帶 stderr，仍為 `planted`（`deploy/backends/proxmox.py:2884–2887`）。兩項均為異常替身資料，不是實機行為的推論。應嚴格驗證命令和身分查詢的終態、完整性及格式。

**高 7　已結案。** `store_auth.py:453–483` 在沒有 exercise 時先沿用舊 flags 值，有 typed／marker 時不改來源。補測先經 `routers/auth.py:100–108` 設旗再核准，原值保留且 `prepare()` 為 None。改 marker 再核准亦保留且不種旗。對照 `tests/unit/test_flag_scoring.py:112–122,436–448`。

### 中 1–3

- **中 1　部分修正。** `flags/planter.py:95–115` 檢查擁有者和權限，以 mktemp 建檔、限長、替換，讀取時拒絕符號連結。已跑 `flags/test_planter.py:608–656` 在暫存目錄執行的 shell 測試。未驗不同 UID 或同 UID 並行換路徑。`flags/profiles.py:22–32,71–76` 沒有限定預期 UID，腳本以執行時的 id 為準。若同一帳號可改目錄，分開的檢查與操作仍可能讀到不同物件。檔案型需再證明映像、執行 UID、目錄與檔案身分，否則本輪排除。
- **中 2　原隔離問題已結案，另有本機限制。** `deploy/manager.py:959–972,1153–1160,1245–1257,1520–1525` 首次及重入均要求 checked 和 isolated，明確 down 與種旗共用鎖。D6 保留（`deploy/backends/local_docker.py:220–230`）。補測未檢查時零命令，日後恢復隔離重入仍為 unsupported，因 `flags/planter.py:447–448` 直接回舊狀態。回傳 124 會列 unknown，但程序內鎖無法提供持久復原，失敗清理另走 `deploy/manager.py:1445`。本機 QA 不納入 PVE 驗收。
- **中 3　planted 回合及切換計分修正，同一 lab 的更新仍不完整。** `store_auth.py:440–449,511–544` 依 revision 和回合隔離，`tests/unit/test_flag_scoring.py:481–507` 通過。補測切至 typed 後舊解題紀錄不算。另測 typed 解出再改 marker，revision 仍為 2，沿用已解狀態。這是手動題型之間的既有語意，另案確認。`apps/web/src/pages/StudentPage.tsx:268–287,443–446` 在 lab id 或狀態改變時重掛 FlagBox，同為 ready 時來源切換或背景重驗不會改 key，仍優先顯示上次結果。僅靜態核對，未跑瀏覽器或 RWD。

### 行為改變與本輪驗收範圍

| 行為 | 對單一 lab 的判定 |
| --- | --- |
| 沒有講師 session 的核准不建種旗題、不授予種旗資格 | **可接受。** 新驗收必須登入講師、核准指定版本並確認伺服器紀錄和 IaC 一致。匿名拓樸核准仍可能回 200，不能視為取得種旗資格。既有一般核准入口的權限問題另案處理。 |
| 已有 planted 題但核准無效時拒絕新建 lab | **可接受，實作缺口阻擋。** 須一併拒絕缺少契約或版本不一致的情況，排隊後再檢查。已在運行的 lab 仍應綁原核准版本。 |
| 所有學員 lab 尚無通用拓樸核准守門 | **既有問題另案。** `provisioning.py:316–325` 一般入口只查 inventory 及 IaC。限本輪已具有效講師核准的 planted 路徑，不能以此豁免高 1、2。講師部署的 test approval、拓樸和 inventory 檢查仍在（`routers/deploy.py:54–78`）。 |
| 部署 WebSocket 沒有角色限制 | **目前阻擋。** 會傳自由格式診斷，已重現位置外洩。若修成確實只傳安全代碼，是否對一般進度另設角色限制可另案處理。 |
| 未建題情境仍回傳主機 | **一般主機清單本身另案。** 若可直接指認放置位置或取得完整 ZIP，則阻擋。正常學生練習所需的目標清單及透過練習實際取得的內容，應與平台直接送出正解或放置資料分開驗證。 |

本次 diff 未見為旗標新增網卡、埠、掛載或權限、移除 read_only、放寬 D6、保護 VMID、pool、標記或 guest file-write 清單（`deploy/backends/proxmox.py:2641–2657,3249–3256,3283–3290`、`deploy/pve_client.py:300–307,337–351`）。身分與清理的剩餘風險見兩項嚴重發現。

### 離線命令與界線

在 worktree 根目錄逐批執行。第一批 **311 passed，2 warnings，73.76 秒，exit 0**。第二批補跑兩套學員生命週期測試，**39 passed，2 warnings，19.28 秒，exit 0**。警告均為 `packages/contracts/cr_contracts/__init__.py:10` 的 `jsonschema.RefResolver` 棄用。未重跑實作者完整套件或前端建置。

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 CR_LAB_SWEEPER=false ../../.venv/bin/python -B - <<'PY'
import os, sys, tempfile
temp = tempfile.TemporaryDirectory(dir="/tmp")
os.environ.update(CR_DATA_DIR=temp.name + "/data", TMPDIR=temp.name)
tempfile.tempdir = temp.name
def offline(event, args):
    if event == "subprocess.Popen" and args[0] == "/bin/sh" and "test_the_real_file_scripts_" in os.getenv("PYTEST_CURRENT_TEST", "") and temp.name in args[1][2]:
        return
    if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system", "os.posix_spawn"}:
        raise RuntimeError("offline review: " + event)
sys.addaudithook(offline)
import pytest
sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short",
    "apps/api/app/flags", "apps/api/app/deploy/test_events.py",
    "tests/unit/test_flag_scoring.py", "tests/unit/test_flag_student_labs.py",
    "tests/acceptance/test_platform_acceptance.py",
    "apps/api/app/planner/test_composition.py", "tests/unit/test_exercises.py",
    "apps/api/app/deploy/backends/test_kali_lab.py",
    "apps/api/app/deploy/backends/test_probe_operations.py"]))
PY
```

```sh
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 CR_LAB_SWEEPER=false ../../.venv/bin/python -B - <<'PY'
import os, sys, tempfile
temp = tempfile.TemporaryDirectory(dir="/tmp")
os.environ.update(CR_DATA_DIR=temp.name + "/data", TMPDIR=temp.name)
tempfile.tempdir = temp.name
def offline(event, args):
    if event == "subprocess.Popen" and args[0] == "/bin/sh" and "test_the_real_file_scripts_" in os.getenv("PYTEST_CURRENT_TEST", "") and temp.name in args[1][2]:
        return
    if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system", "os.posix_spawn"}:
        raise RuntimeError("offline review: " + event)
sys.addaudithook(offline)
import pytest
sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short",
    "tests/unit/test_student_labs.py", "apps/api/app/test_kali_student_lab.py"]))
PY
```

補測均以 stdin 和暫存資料庫執行，採同一離線防護。以 `flags/test_deploy_paths.py:37–105,342–429,635–674` 的假機房及本機替身、`tests/unit/test_flag_student_labs.py:23–78` 的假學員後端與 `tests/unit/test_flag_scoring.py:24–81` 的 TestClient 注入上述異常。HTTP 500 使用替換的連線物件，WebSocket 為程序內測試。測試只允許第一批既有檔案測試在暫存目錄執行本機 shell。沒有啟動其他 Agent、對外服務、真實 Docker、Proxmox 或資料庫客戶端。`git diff --check e452e6a..f723c83` 無輸出。

### Lead 可重新評估 GO 的必要條件

1. 先補兩項嚴重發現的離線回歸。最後一次身分不符須零寫入。無 PID、遺失回覆、程序遭中斷、PID 失效、API 重啟及預留遺失時，在確認同一工作終止前，不得 reset、down、recover、回收或重種。示範一次操作員安全復原、清理重試與容量釋放，不以等待固定秒數代替終止證據。
2. 對驗收路徑先修正高 1–6 的剩餘問題。測試跨版本與同名服務、缺契約、重驗等待中、並行 reset、異常回覆、清理錯誤、未建題或換來源的匯出及事件回放。確認無錯寫、誤判成功或計分，學生及匿名端無精確位置，旗值與金鑰不落紀錄。重跑上述兩批及新增反例，通過獨立重審。
3. Lead 核對授權範圍（`docs/auto-flag-planting-implementation.md:81` 仍記載核准清單缺項），限定一種已通過檢查的模式和 profile，一人一次一個新建、可證明所有權的拋棄式 lab。保留既有 quota、容量、pool、受保護 VMID、出口與隔離預檢，不更動橋接、ACL、範本或既有 VM。先確認該模式的 QGA stdin、終止與復原機制及所需客戶端可用，SQL 記錄防護先用無敏感值測試。檔案型未能證明 UID 和安全存取則排除。
4. 取得 GO 後才由 Lead 依 `docs/auto-flag-planting-review.md:147–154` 驗收單一路徑。記錄去密的身分、讀回、計分、受控失敗、適用的 reset／重建和清理證據。Kali reset 維持不支援。確認此次資源、預留及網段均已釋放。管理讀回、學生實際取得與其他模式仍須分開判定。
