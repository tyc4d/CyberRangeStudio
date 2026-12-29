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
