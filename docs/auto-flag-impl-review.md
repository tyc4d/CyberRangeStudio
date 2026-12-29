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

## 複審 10ae57a

**NO-GO。暫緩一個拋棄式 lab、講師先行、只種資料列的真機驗收。** 在零網卡 PostgreSQL 替身上，舊復原作業能刪掉同 VMID 的新一代工作機，且程序未退出或寫入尚在途中也能解除阻擋。即使全程只有一台 VM，復原後的部署與回合仍可能無法結案。這些問題都在預定路徑上。

2026-12-30，`agent/auto-flag`，審查 `f723c83..10ae57a`（`2bb1771`、`a566111`、`10ae57a`）。逐項核對 `docs/auto-flag-impl-review-response.md:59–95`、設計第 5 節（優先於第 3 節）及 `docs/auto-flag-planting-review.md:147–167`。行號依 `10ae57ad2f38594288ad00ba0eb28732314e6333`。後端路徑相對於 `apps/api/app/`，下文的 `proxmox.py` 指 `deploy/backends/proxmox.py`。既有離線套件 **379 passed**。另以暫存 SQLite、程序內 API 和假機房控制順序與錯誤，以下補測未計入 pytest。

### 嚴重 2　未結案，阻擋驗收

**2.1　講師以舊作業復原能刪除另一代 VM。** `proxmox.py:2889–2927` 在取得 placement lock 前查作業。進鎖後，身分不符與無終止證據都會讓 `resolve_flag_operation` 回傳未決作業。指定 `destroy` 時兩者都能進入清理，且只用 VMID 暫時豁免阻擋（`2808–2811,2756–2763`）。`2600–2621,2653–2661` 依**現有預留**的 creation nonce 驗證、移除及清除預留。這仍有一般 ownership 保護，但未證明是原作業那一代。Kali 路徑依情境與 host 查當下的 lab（`2160–2185`）。刪除後驗空（`2718–2733,2917–2919`）不能證明刪對了。

1. 講師工作機經 `manager.do_up`，讓假客體寫入失聯，回合為 `unknown`，作業為 `uncertain`。同一個 `POST /api/instructor/flag-operations/{id}/recover`，學生 403、匿名 401，講師不要求刪除回 409，VM 保留。
2. 講師要求刪除原機，只有最後的 `_release_flag_operation` 注入一次 SQLite 寫入失敗。HTTP 409，原機與預留已消失，作業仍未決。用真實 backend 的 `up` 對假機房重建同情境、同 host 的工作機，取得相同 VMID、不同 generation 及 creation nonce。分配時未排除未決作業的 VMID（`831–840,2666–2678`）。此步直接呼叫 backend，未宣稱第二次能由 manager 的 HTTP 入口建機，亦未手改作業或預留。
3. 舊作業的 `_flag_identity` 明確為 False，講師重試原作業刪除仍回 **200 / vm_destroyed，新機消失**。另測只換 Kali Target 現場 lab nonce，原作業的 backend 復原仍刪掉兩台。沒有證據顯示非講師可直接呼叫復原，亦未見能刪除任意受保護 VMID。

**2.2　尚無終止證據就放行。** 固定期限解除已移除。未決作業跨重啟，正常會阻擋 reset、down、recover、重種及回收，Kali 先擋整個 lab（`proxmox.py:1181–1182,2164–2173,2401,2610–2612,2752–2760,3010–3011,3045–3073`、`flags/test_deploy_paths.py:285–406,685–707`）。補測遺失預留且標記存活時，假機房 reaper 未移除 VM。以下反例仍會繞過阻擋。

| 獨立補測 | 觀察與證據 |
| --- | --- |
| PID 明確回 `exited=0`，掃描回 `gone` | 講師未要求刪除仍回 200，作業庫記 `no_process_with_marker`。`proxmox.py:2833–2849` 連已知未退出也繼續採信掃描。反向讓外層 PID 正常退出、假容器標記仍存活，亦直接解除。 |
| 保留未交付的寫入 POST，模擬回覆逾時、無 PID | 空掃描即解除，之後才交付同一 POST，假客體新增一筆資料，未決作業數已為 0。這是傳輸順序替身，未推定真機一定延遲執行。一次未找到標記不能排除尚在途的工作。`proxmox.py:398–402,2843–2869,3051–3064` 的掃描也無法區分所有讀取失敗和無標記。 |
| 原身分檢查通過後，查 PID 時更換建立 nonce 並模擬狀態查詢失敗 | 新身分的空掃描仍解除舊作業。`proxmox.py:2813–2828` 在有預留時才查 generation，Kali 只取 lab nonce 比摘要。`2845–2846` 的掃描沒有傳遞種旗命令使用的 `expected_description`。 |

**2.3　有操作入口，復原與稽核仍可能不完整。** `routers/exercises.py:53–56,208–260` 的清單、復原與重試限講師，預設不刪除。重試只接受 `teardown_failed`，重新排入一般清理，仍以情境和 host 找目前預留（`provisioning.py:895–907,918–964`）。先 stop、耗盡嘗試、復原同代再重試的正常案例通過（`tests/acceptance/test_platform_acceptance.py:371–412`）。但有三項限制。

- 在同代工作機上成功復原刪除，VM 消失且作業歸零，manager 仍有 active deployment，回合 `ended_at` 為空。接著 `do_down` 回需人工核對，`do_up` 也因隔離無法確認而失敗（`deploy/manager.py:268–289,1039–1053,1518–1535`）。另用平台替身在學員尚未 stop 時復原，兩台已消失，學員仍顯示 ready、重試清理 409，之後正常 stop 才轉 none。
- POST 在動作之後才寫 `flag_audit`。注入稽核寫入失敗，請求拋錯，VM 已刪且零筆操作稽核。另 `proxmox.py:436–447,2898–2902` 查詢欄位漏掉 `resolution`，前述空掃描對外和稽核均只記 `process_finished`。清單查詢、未授權及取得鎖前失敗也未經此稽核（`routers/exercises.py:208–239,248–255`、`flags/rounds.py:262–269`）。
- 身分或終止證據長期缺失時仍可能無限期占用容量。不能靠刪列、改期限、重用 VMID 或盲目重按刪除解除。需要可重試且精確綁定原實例的復原流程。沒有操作頁面本身不阻擋受限的 API 驗收。

### 嚴重 1　種旗命令的原反例已結案，復原掃描另見嚴重 2

- `proxmox.py:1933–1952,2957–3005,3425–3445` 每條 session 命令重新核對 active 預留、情境、host、VMID、generation、角色、nonce 及描述的 Compose 摘要。Kali 只允許該 lab 的 Target。預期描述一路帶到 `deploy/pve_client.py:426–444,614–635` 最後一次 config GET。學員啟動及重驗從伺服器取 VMID（`provisioning.py:424–441,837–852,881–887`）。補測在講師寫入最後一次讀取時分別換 creation nonce、Compose 摘要或 lab 角色，均為零次旗標寫入。只在讀回前換 nonce，只有一次寫入，結果 `unknown`。
- `proxmox.py:3007–3035,3037–3059` 每個 session 開始驗隔離、重算客體實際 Compose 檔摘要一次。要求單一完整容器 ID、運行中及正確的 project/service 標籤，再以固定 ID 寫讀，最後重查。每條命令核對描述摘要，沒有每次重算檔案，亦未另比對實際映像摘要。對照 `flags/test_deploy_paths.py:155–245,844–904` 和 `flags/planter.py:334–359`。
- **對限制 (a) 的判定**　最後 GET 與 POST 間仍有一次 HTTP 往返的競態。單看這個差距，可在一個受控拋棄式 lab 接受。須由單一操作員獨占控制平面，無其他部署者、背景重建、帶外變更或 VMID 重用，先核實映像及身分，有衝突即停。這項判定不涵蓋已讀到身分衝突仍進行刪除的情況。
### 高 1–7　逐項核對

**高 1　主要版本混用反例已結案，Kali 埠有剩餘競態。** `flags/planter.py:384–429,436–456,475–483` 對同一情境讀前後相等才接受 Compose、計畫及講師核准，讀到變更最多重試三次；`iac/generator.py:1173–1193` 驗產生物與計畫，講師及學員啟動都取此快照（`deploy/manager.py:953–969,1030–1039,1109–1113`、`provisioning.py:411–421,727–739`）。回合保存版本和摘要（`flags/rounds.py:80–89`）。補測在讀 Compose 時換成同名 PostgreSQL 計畫，會重讀新版，先前 nginx 與新核准不再混用。另依 `flags/test_planter.py:678–718`。但 Kali 的 `_target_ports` 在快照後又 `store.get`（`provisioning.py:334–361,731–739`）。補測先取 80 埠快照、再把情境改成 443，`_target_ports` 回 443，而原核准已是 `placement_not_approved`。這一版間混用只影響 Kali 網路埠，**本次限定零網卡講師工作機不會觸及**，學員 Kali 真機驗收前須修正。快照不是之後修改的全域鎖，驗收期間須凍結計畫與核准。

**高 2　已結案。** `flags/planter.py:384–429` 對有 planted 題而失去契約的計畫回 `placement_not_approved`，`provisioning.py:402–421,435–441,727–739` 在排隊前及建機前拒絕。沒有題或講師手填／marker 題仍不自動種（`flags/planter.py:400–408`、`store_auth.py:453–489`）。無講師 session 的一般核准不建立伺服器種旗資格，見 `routers/planning.py:94–96,135–145`。對應 `tests/unit/test_flag_student_labs.py:275–319`。原核准與新增位置的區隔仍由 `flags/test_placement.py:191–217` 覆蓋。

**高 3　一般 reset 競態已結案，重驗失效故障仍未結案。** reset 在 backend placement lock 內、回滾前失效（`deploy/manager.py:1580–1594`、`proxmox.py:1164–1203`）。舊種旗結果帶 operation token，只在當前回合未結束且 token 相符時更新（`flags/planter.py:287–294,327–359,529–540`、`flags/rounds.py:105–129`）。我在最後存 `planted` 前插入 `invalidate`，結果 `unknown / placement_verified=0`。講師重入若隔離不明會失效（`deploy/manager.py:1039–1053`）。`tests/unit/test_flag_student_labs.py:242–259` 的正常 ready 重驗也先關閉計分。但 `provisioning.py:861–875` 捕捉 `invalidate` 的錯後照樣排背景工作。補測先清空假客體內容、讓失效寫庫丟出 SQLite 錯，`start_lab` 回 ready 且背景未執行時，舊旗仍回 `correct=True`。此失效保護在資料庫故障時未 fail closed，影響未能保證目前客體持旗的評分。

**高 4　正常路徑已改善，任意診斷文字及結構化位置仍有缺口。** `flags/planter.py:126–179` 用 stdin 傳寫入 SQL，容器命令 argv 只有固定指令，`proxmox.py:3037–3059,3425–3445` 將輸入交 QGA。講師真實 manager 與 PostgreSQL 假機房的完整 up/down 補測顯示兩條旗標命令同一容器，旗值與金鑰未進 IR、生成物、API 答覆、manager 紀錄、PVE 請求紀錄或 argv。兩次 exec 各自有最後身分核對。資料庫客戶端的真正 SQL 日誌設定仍待真機用無敏感值確認，`flags/planter.py:131–155` 只提供設定意圖。
`flags/scrub.py:13–34` 已遮 `CR{…}`、固定路徑、欄名及 SQL 形式的列鍵，`provisioning.py:230–236` 保存前清理 lab 字串，PVE journal 只留輸入摘要及長度（`deploy/pve_client.py:49–100,870–883`）。但是補測令假 backend 的 down 回錯誤文字，內容含測試旗、完整檔案路徑及 `{"host":"web","table":"customer_records","column":"exercise_note","row_key":9001}`。已存的部署紀錄及講師 HTTP 503 遮住旗值、固定路徑與欄名，仍含 host、table、數字 row_key。證據為 `flags/scrub.py:19–34` 的有限字串規則、`deploy/manager.py:1512–1540` 原樣傳失敗內容，以及 `routers/deploy.py:107–113` 回傳結果。這是注入的診斷文字，未證明真 PVE 一定產生它，亦未經學生路由取得，因 planted 情境的角色守門回 403。**「每一個存下的文字都去掉位置」尚未達成**。需用安全錯誤代碼或依資料型別清除位置，且不把自由格式後端文字寫紀錄或回 API。

**高 5　目前含契約的 ZIP 與新連線已守門，舊 ZIP 未結案。** `main.py:48–94` 對 planted 情境的規劃與匯出路徑限講師，未建題或已切 typed 但目前計畫仍有契約時，ZIP 亦限講師。JSON 會過 `flags/profiles.py:263–280` 的位置投影。`routers/deploy.py:145–180` 對新 WebSocket 連線依 session 限 planted 情境講師，其他情境的匿名和學員事件移除 `detail`，前端送 session（`apps/web/src/lib/deployEvents.ts:33`）。補測在 planted 情境新建匿名、學員連線均以 1008 拒絕。切換前已連上的匿名 socket 仍收到四項事件，但 `detail` 均為 null，無旗值或注入的位置。
`routers/poc.py:87–109` 的下載讀的是最近一次匯出，`poc/export/bundle.py:1064–1098` 只查情境與檔案路徑，不查**匯出檔內容**。補測講師建立含 PostgreSQL 資料列位置的 full ZIP，改成 typed 旗，再把目前 IR 的 objective 契約移除，匿名及學員下載舊 ZIP 均 **200**，`scenario/scenario.json` 的完整 placement 與原件相同。檔內沒有旗值或金鑰，但精確位置已外洩。之前的檔案 profile 反例亦同。這個序列由講師或具 IR 修改權者進行，若驗收全程不下載 ZIP、不換來源、不移除契約，可隔離風險，但仍不符合一般「學生永遠無法取位置」的契約。需以 ZIP 的實際內容或存檔時分類做授權，涵蓋歷史匯出。

**高 6　身分查詢加嚴，異常旗標命令回覆仍未結案。** `proxmox.py:2999–3035,3446–3468` 對身分查詢拒絕非零、截斷、stderr、signal 與缺 PID；容器 ID 必須是一行 64 位十六進位。補測用假 PVE 將兩條旗標命令的 `exited` 改為字串 `"0"`，仍回 `planted`、零未決作業，因 `if result.get("exited")` 接受非空字串。首條寫入 status 同時有 `exitcode=0` 和 `signal=9` 時，`proxmox.py:3061–3064` 留下未決作業，`flags/planter.py:202–206,340–359` 卻回 `planted`，管理結果與阻擋狀態相矛盾。兩者均為不規範回覆的替身。還要正面拒絕含 signal 的寫入、無效終態及矛盾的證據，不能只靠讀回成功。

**高 7　維持結案。** `store_auth.py:453–489`、`flags/planter.py:400–408` 保留講師 typed／marker 選擇，既有題不被種旗替換。匿名一般核准不能取得種旗資格（`routers/planning.py:94–96,135–145`）。核准位置摘要與連線及版本一致才有效（`store_auth.py:343–369`）；改位置需重核准，舊無位置計畫維持舊核准語意（`flags/test_placement.py:191–217`）。

### 計分、隱私與中 1–3

- **計分的正常規則結案，高 3 的故障例外仍在。** `flags/rounds.py:155–183,215–228` 只取登入學員目前回合且要求未結束、版本一致、已精確讀回、本人 lab ready。`store_auth.py:555–604` 用 `hmac.compare_digest` 並保留原限速與已解規則。假 API 補測他人的旗判錯、自己的判對，正誤兩筆皆 `submitted=NULL`，有 SHA-256 摘要、長度與判定。`store_auth.py:293–310,338–341` 使舊 planted 值在切 typed 後也不以原文存。`flags/rounds.py:240–259` 與 `routers/exercises.py:148–161` 使 reveal 只限講師、目前未結束及未被取代的 planted 回合，`no-store` 且稽核無值。切換 typed 後舊 reveal 回 409，匿名 401、學生 403。
- **中 1　限本次資料列範圍可接受，檔案型另驗。** `flags/profiles.py:29–44,73–88` 把 FILE 的 UID 固定在型錄所釘的映像使用者，缺 UID 的映像不產生 file profile。`flags/planter.py:101–124,158–169` 腳本檢查身分與檔案權限，`flags/test_planter.py:620–672` 用暫存目錄做錯 UID、連結與權限測試。同 UID 並行更換路徑的檢查與使用競態仍在。**同意限制 (e)**，首次真機驗收排除 FILE，只選 PostgreSQL synthetic row；不得把資料列通過推論成 FILE、MySQL 或 MariaDB 通過。
- **中 2　原本機重入問題結案，首次驗收不含本機。** 隔離回來後可沿原核准位置重種（`flags/planter.py:489–520,548–559`、`flags/test_deploy_paths.py:1007–1023`）。本機沒有 PVE 的持久作業紀錄，不能把本次假機房結果套用至本機 Docker。
- **中 3　伺服器狀態修正，畫面未經瀏覽器驗證。** `apps/web/src/pages/StudentPage.tsx:268–293` 每 15 秒重讀，當伺服器 state／solved／attempts 改變會清除上次提交結果。typed 與 marker 互換未增加 revision 的語意仍需產品確認，暫與本次只用 planted 資料列、講師先行的驗收無關。未跑實體瀏覽器、雙語頁面或手機寬度測試。

### 本次驗收判定與界線

| 情況 | 對「一個零網卡講師 lab，PostgreSQL 資料列」的判定 |
| --- | --- |
| 最後 ownership GET 到 POST 的一次往返 | 單獨可接受的受控殘餘競態。須凍結計畫、核准及控制平面，單一操作員，且不得帶外重建或重用 VMID。現有錯刪反例不在此豁免內。 |
| FILE profile 暫不測 | 同意。僅能宣稱 PostgreSQL synthetic row 的那條講師路徑，其他 profile 另測。 |
| 一般 topology approve 路由未整體限講師 | 是既有權限問題。本次限定使用登入講師核准、核實伺服器種旗核准紀錄、封閉匿名與學員操作時，可另案處理，不能把匿名 200 當種旗資格（`routers/planning.py:94–96,135–145`）。 |
| 學員 lab 尚無通用 topology approval gate | 是既有問題。此次只走講師入口，故不單獨阻擋。planted 學員路徑無有效核准須拒絕（`provisioning.py:402–421`）。 |
| 無題情境仍可看到主機清單 | 一般主機清單另案。位置欄位已從 JSON 刪除（`main.py:83–94`、`flags/profiles.py:263–280`），但舊 ZIP 反例仍阻擋全域隱私要求。 |
| WebSocket 舊連線 | 補測當前事件已清掉非講師的詳細文字，新連線有角色守門。舊連線持續接收進度類別本身為另案，前提是後續任何事件也不得含位置或旗值。 |

本批 diff 未見為旗標增設網卡、埠、掛載或特權，未移除 Compose `read_only`，亦未見放寬 D6、pool、受保護 VMID 或原 ownership 檢查。新增的復原豁免 **破壞了代次綁定**，詳見嚴重 2。講師假機房的正常 up 與 down 仍經既有 isolation 與清理門檻，不能代替真機證據。

### 離線測試

在本 worktree 根目錄執行下列原樣命令，**379 passed，0 failed，0 skipped，2 warnings，114.53 秒，exit 0**。警告均為 `packages/contracts/cr_contracts/__init__.py:10` 的 `jsonschema.RefResolver` 棄用。另用相同離線稽核鉤、暫存資料庫、`TestClient` 和假 PVE farm 直接執行上述故障注入。它們不是 379 項套件的一部分。只有既有檔案腳本測試可在暫存目錄執行本機 shell。沒有連接外網、真實 Docker、Proxmox、真實資料庫，亦未啟動 Agent。未重跑實作者完整 suite 或前端建置。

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
    "apps/api/app/deploy/backends/test_probe_operations.py",
    "tests/unit/test_student_labs.py", "apps/api/app/test_kali_student_lab.py"]))
PY
```

`git diff --check f723c83..10ae57a` 無輸出。此次只附加本審查文件，未改來源。

### Lead 重新評估 GO 的確切條件

1. 先修 **嚴重 2**。任何 `destroy` 前，在同一把鎖內重讀原作業，證明情境、host、VMID、generation、建立 nonce、Kali lab nonce／角色及原作業 ID 均屬同一實例。身分衝突或資料缺失時零刪除。未決作業的 VMID 不得被新機重用。模擬原機已刪、最後寫庫失敗、VMID 已重用與 Kali nonce 異動，再次復原必須保留新機及新 lab 的 VM、預留和網段。
2. 終止證據要能覆蓋 POST 在途、無 PID、PID 明確未退出、掃描失敗或標記消失、錯誤／矛盾狀態、API 重啟和身分改變。無可靠證據持續阻擋 reset、down、recover、新 session 和 reaper。操作員可以查詢、重試及精確清理原實例，清理完成要一致更新部署、學員 lab、回合、容量和可稽核的操作結果。避免刪 VM 後稽核寫入失敗造成無紀錄的復原。
3. 修高 3、4、5、6 的驗收相關剩餘反例，至少讓重驗失效寫庫故障時無法交舊旗，異常 exec 回覆不得報 planted，後端診斷與歷史 ZIP 不會透出旗值或精確位置。高 1 的 Kali 埠快照另案修妥後才測 Kali。新增負面測試並重跑離線套件，完成獨立重審。
4. 取得 GO 後，Lead 核對 `docs/approved-scope.md` 的授權（實作報告 `docs/auto-flag-planting-implementation.md:81` 仍記缺項），只用一台新建、可驗所有權、零網卡的拋棄式 worker，講師 session 及有效伺服器核准，PostgreSQL synthetic row，單一操作員，凍結計畫與控制平面。先通過 quota、pool、VMID、nonce、容量、隔離和實際映像檢查，且不得開額外網路、埠、掛載或權限。用不含秘密的值先驗 QGA stdin、容器 ID、SQL 記錄設定及終止復原，才進行有限真機驗收。
5. 真機結果只可宣稱該路徑。依 `docs/auto-flag-planting-review.md:147–154` 保留去密的寫入、精確讀回、計分、受控失敗及 teardown 證據，確認只清除此新建資源且預留已釋放。學員實際取得、Kali、FILE、MySQL、MariaDB、reset 和本機 Docker 各自另驗。

## 複審 40f11f0

**NO-GO。暫緩一個受控、講師先行、僅 PostgreSQL 資料列的真機驗收。** 本輪已擋住前審的同 VMID 誤刪、提早解除、歷史 ZIP 與異常回覆反例。仍有兩個可重現的故障路徑。重驗失效寫庫失敗後重啟 API，舊旗重新可計分。復原已刪 VM，但在回合與部署結案前中斷 API，重試只得到 404，留下仍顯示 active 的部署與未結束的回合。兩者都不能靠限定一台工作機消除。

2026-12-30，`agent/auto-flag` 的 `40f11f097c92da8ec4a21a2c0953dc417931489e`。核對 `10ae57a..40f11f0`（`a5690eb`、`40f11f0`）、`docs/auto-flag-impl-review-response.md:99–130`、設計第 5 節及 `docs/auto-flag-planting-review.md:147–154`。以下後端行號依此 HEAD，路徑相對 `apps/api/app/`。

### 依嚴重程度排序的發現

**嚴重 1　計分失效狀態只在記憶體中，重啟後舊旗可得分。** `flags/planter.py:543–558` 先呼叫 `rounds.close_scoring`，即使寫庫失敗也會在當前程序擋住提交。`flags/rounds.py:23–44,203–216` 的集合只存在於 API 程序，重啟後清空。自製學員假 lab 先精確讀回並保留 `ready`，再清掉客體旗，令 `rounds.set_state` 在 ready 重驗失效時丟出 SQLite 錯並延後背景工作。當前程序交舊旗回 `FlagNotReady`，資料庫回合仍為 `planted`。用 `importlib.reload(rounds)` 模擬程序重啟，`scoring_closed=False`，同一舊旗立即回 `correct=True`。模擬重啟本身未改回合資料列。計分仍依登入學員自己的 ready 回合，故仍落在 `store_auth.py:573–603` 的正常評分路徑。這是實作者明列的限制，**屬安全漏洞，不接受作為本次驗收殘餘風險**。

**嚴重 2　復原刪機與其他紀錄結案不是可重試的一筆操作。** `deploy/backends/proxmox.py:2954–3007` 先完成 VM 刪除與 flag operation 的 `done` 寫入。`routers/exercises.py:263–300` 才在釋放 `_BACKEND_LOCK` 後，逐項結束回合、部署、學員 lab。每項例外只記 log 然後繼續（`276–287`）。若程序在後端成功與結案之間中斷，作業已不在未決清單，路由沒有重試入口。自製零網卡 PostgreSQL 替身先以真實 `manager.do_up` 建立未知狀態的回合，再直接呼叫真實 backend `recover_flag_operation(destroy=True)`，模擬 HTTP 處理器尚未執行結案時中斷。後端回 `released=True, removed=True` 且 VM 消失。講師重試同一 HTTP 復原回 **404 / no_operation**，`manager._active_proxmox_deployment` 仍非空、回合 `ended_at` 仍為 NULL，`manager.do_down` 失敗。正常未中斷的路由會結案，自製測試也確認了。需保存可重試的結案意圖或對已完成作業提供冪等對帳，並以同代 VM 身分更新三種紀錄。學員對帳目前只按 VMID 查 live lab（`provisioning.py:897–911`），處理器又先釋鎖，重用 VMID 時亦應驗證 generation。

**高 3　狀態更新未命中時也能打開記憶體計分阻擋。** `flags/rounds.py:120–143` 的 SQL 有 `expect_operation` 條件，但沒有檢查影響列數。之後只看舊資料列仍是 `planted`，便把 lab 從 `_SCORING_CLOSED` 移除。補測在上述失效寫庫故障後，直接以錯誤的 `expect_operation` 呼叫一次 `set_state(..., "planted")`。SQL 沒更新，集合卻從 closed 變 open，舊旗在**同一程序**回 `correct=True`。此補測是刻意插入的較舊結果，尚未證明正常排程必然產生該順序。它直接推翻「只有本次成功記錄 planted 才解除阻擋」的條件，應按 SQL 更新成功及本次 operation token 決定是否放行。

**高 4　結構化位置已遮罩，純文字仍可留下目標主機。** `flags/scrub.py:13–40` 現在遮住欄名、資料表、row key、profile 及 JSON/Python 形式的 `host` 等欄位，`deploy/manager.py` 的 down 結果亦經 scrub。重跑前審的假後端錯誤，旗值、檔案路徑、欄位及表名都未進部署紀錄或 HTTP 503。可是 `scrub_text("flag is on web")` 原樣返回，將該字串交 `manager.record` 也原樣存入，因為 `web` 是純文字主機 ID。這未經學生路由外洩，planted 情境的學生與匿名部署 API 均回 403。但「所有存下的自由格式位置文字均遮罩」尚未成立。應使不受信任的診斷只存安全代碼，或在存入前按已知 placement 上下文淨化。單一 host ID 出現在普通拓樸描述本身仍屬既有資料，本反例特指明確說出旗位置的錯誤句子。

### 前審各項結案情形

| 前審項目 | 本輪核對結果 |
| --- | --- |
| 嚴重 1，最後身分、客體 Compose 及同容器寫讀 | **原問題結案。** `deploy/backends/proxmox.py:3010–3154,3513–3564` 保留每命令的 pinned 身分、客體 Compose 摘要與固定容器 ID，`deploy/pve_client.py:426–444,614–635` 把身分帶至最後一次 ownership GET。補測換 creation nonce、Compose digest 或角色均零旗命令。GET 與 POST 之間仍有一次控制平面往返，僅在單一操作員、無帶外變更的拋棄式 lab 可接受。 |
| 嚴重 2.1，舊作業刪新 VM | **原誤刪結案。** `proxmox.py:2674–2690,2764–2775,2825–2872,2954–3007` 把 generation 與 creation nonce digest 固定在作業，Kali 另核 lab nonce 與 Target 角色，只有 `same` 才能刪，未決 VMID 不再由 allocator 分配。重跑前審失敗寫庫序列，原 VM 消失、作業未決時新 backend `up` 得到另一 VMID。原機消失後重試只回 `own_vm_absent`，無刪新機。只改現場 nonce 或角色的假案例回 `not_the_operations_vm`。結案跨層故障另見嚴重 2。 |
| 嚴重 2.2，無終止證據就解除 | **原提早放行結案。** `proxmox.py:398–409,2885–2948` 同時要求記錄的 PID 正常退出、可計數且無標記的掃描、前後同一實例。無 PID 不能靠空掃描或時間解除。補測 no PID 且現場 nonce 改變，講師要求刪除回 409、VM 留存、作業未決。原操作若 VM 已證明消失可按 `own_vm_absent` 結案。 |
| 嚴重 2.3，講師入口、稽核與結案 | **正常路徑修正，故障結案未完成。** `routers/exercises.py:201–300` 先寫稽核意圖，失敗回 503、零刪除。自製假案例確認正常要求刪除後 VM 消失、部署停止、回合結束。前述中斷可永久留舊紀錄，詳見嚴重 2。講師清單及清理重試仍有入口（`241–317`）。 |
| 高 1–2，快照、核准與無契約的 planted 題 | **結案。** `flags/planter.py:408–439,446–468` 綁位置摘要、連線與版本。`provisioning.py:334–361,412–442,729–740` 連 Kali 埠都取同一快照，題目失去有效核准則不建新學員 VM。舊無位置核准與講師 typed／marker 不自動換旗的規則未變。 |
| 高 3，reset 與比對後寫入 | **reset 及 CAS 主路徑結案，計分故障未結案。** backend lock 內先失效再回滾（`deploy/manager.py:1596–1608`），一般 late plant 的 CAS 不會覆蓋較新狀態（`flags/rounds.py:132–139`）。重驗故障及未命中 CAS 的記憶體解除見嚴重 1、高 3。 |
| 高 4，秘密傳遞和保存 | **正常路徑與結構化錯誤結案，純文字位置未結案。** `flags/planter.py:126–179` 只在 stdin 傳旗；PVE journal 只留命令及輸入摘要（`deploy/pve_client.py:49–100,870–883`）。假 SQL 寫讀同容器、兩條命令、argv 無旗。正誤 planted 提交仍只存摘要、長度與判定（`store_auth.py:555–604`）。講師 reveal 仍限未結束、未取代的回合，無快取且稽核無旗值（`flags/rounds.py:273–291`、`routers/exercises.py:148–161`）。真正 SQL 記錄設定未經真機驗證。 |
| 高 5，ZIP、事件及學生位置 | **前審 ZIP 反例結案。** `routers/poc.py:102–136` 檢查 ZIP 內容，含 `flag_placement` 或無法讀取時只給講師。重新跑 PostgreSQL 舊 ZIP 序列，切 typed 並移除目前計畫契約後，匿名及學員均 403。JSON 投影與 WebSocket 新連線守門仍在（`main.py:48–94`、`routers/deploy.py:145–180`）。補測原先已連的匿名 socket，事件仍有四項進度，`detail` 均 null，未見旗或位置。 |
| 高 6–7，異常回覆及講師原旗 | **結案。** `proxmox.py:3548–3564,3146–3154` 與 `flags/planter.py:202–211,345–369` 對字串 `exited` 或 signal 回 `unknown`，保留未決作業，不報 planted。補測字串 `"0"` 與 signal 9 均如此。原有 typed／marker 不被替換（`store_auth.py:453–489`）。 |
| 中 1–3 | **本次限制下可接受。** FILE 的固定 UID 與腳本檢查仍在（`flags/profiles.py:29–44,73–88`），同 UID 並行路徑風險未以真機排除，首次驗收不含 FILE。本機重入可再種（`flags/planter.py:504–536`），本機 Docker 亦不在範圍。學生畫面定期重讀狀態（`apps/web/src/pages/StudentPage.tsx:268–293`），本輪未開瀏覽器或手機測試。 |

### 明列限制與驗收範圍

- **無 PID 且實例身分不可證明時，API 無法解除作業。** `proxmox.py:2825–2942,2954–3007` 對身分 `unknown` 維持阻擋，較盲目解除安全。自製假案例在現場 nonce 變動後，復原回 409，容量持續占用。可在單一拋棄式 lab 接受此失敗安全狀態，前提是 Lead 事先有人工查證、隔離與清理該**原實例**的程序，不能刪作業列或強行重用 VMID。此條件不解除上述 NO-GO。
- **記憶體計分阻擋在重啟時消失。** 已重現舊旗得分，必須改成持久且可與回合更新一起驗證的狀態；不能列為可接受殘餘風險。
- **依形狀遮罩不認純文字 host ID。** 已重現「flag is on web」可存紀錄。對學生及匿名 JSON 守門仍通過，但一旦要求任何紀錄都不保存旗位置，須改用安全診斷碼或上下文清理。不能把現有 regex 宣稱為完整遮罩。
- 一次 ownership GET 至 POST 的競態在單人、凍結控制平面的 lab 可接受。FILE 排除首次驗收。既有開放的 topology approve 路由、一般學員啟動的總拓樸核准閘與無題情境的普通主機清單，屬另案。此次講師需登入並確認伺服器核准紀錄，不以匿名 approve 回 200 作種旗授權。舊匿名 WebSocket 只收無 `detail` 進度的狀況另案，若將來出現可識別位置的進度欄位必須重審。

本輪 diff 未修改 Compose 生成器、D6 或學員 API 的 VMID 選擇。靜態核對未見新增掛載、埠、特權或移除 `read_only`。後端仍拒絕受保護 VMID，操作前驗 pool 與 ownership（`deploy/backends/proxmox.py:2692–2705,3010–3098,3513–3534`）。新風險集中在結案與計分的持久性。

### 離線測試

以下在本 worktree 根目錄原樣執行，**402 passed，0 failed，0 skipped，2 warnings，166.33 秒，exit 0**。警告為 `packages/contracts/cr_contracts/__init__.py:10` 的 `jsonschema.RefResolver` 棄用。另用相同離線稽核鉤、暫存 SQLite、`TestClient` 和假 PVE farm 直接運行上述注入與控制順序案例，不算入 402 項。只允許既有檔案腳本測試在暫存目錄啟動本機 shell。未啟動 Agent、真實 Docker、Proxmox、資料庫或外部連線，亦未重跑實作者整套 1515 項和前端建置。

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
    "apps/api/app/deploy/backends/test_probe_operations.py",
    "tests/unit/test_student_labs.py", "apps/api/app/test_kali_student_lab.py"]))
PY
```

`git diff --check 10ae57a..40f11f0` 無輸出。此次只附加本審查報告，未改來源。

### Lead 重新評估 GO 的必要條件

1. 把重驗失效、reset 及其他 void 的拒絕計分狀態持久化。寫庫失敗或 API 重啟後，該 round 不得仍可提交，直到同一代 lab 再次完成精確讀回且更新成功。只在本次 CAS 真正更新回合並驗證 operation token 時重新開放計分。以本文的重啟及錯誤 token 替身作回歸。
2. 將操作員刪 VM、釋放作業與關閉部署、回合、學員 lab 做成可重試的持久對帳流程。注入 API 在 backend 刪除後、各項結案前中斷，重啟重試須完成結案，不得錯停同 VMID 的新一代學員 lab。保留先寫稽核意圖與精確身分；任何情況都不得以未決作業解除作為刪其他 VM 的權限。
3. 自由格式 PVE／客體／後端診斷不得把明文旗或準確位置寫入紀錄、journal、事件與 API 錯誤。用安全代碼或完整上下文遮罩補本文純文字反例，並保持舊 ZIP 依內容守門、學生 JSON 位置投影和全部 planted 嘗試只存摘要／長度／判定。重跑離線套件及新增故障回歸，再獨立重審。
4. 取得 GO 後由 Lead 核對 `docs/approved-scope.md` 授權，才在單一新建且可證明所有權的拋棄式零網卡工作機走講師入口及 PostgreSQL synthetic row。凍結計畫、核准與控制平面，確認 quota、pool、受保護 VMID、nonce、隔離、實際映像及容量，不能增設埠、掛載或權限。先以非秘密值驗 QGA stdin、容器 pin、SQL 記錄設定和 `/proc` 掃描；人工對帳程序需可用。依 `docs/auto-flag-planting-review.md:147–154` 留去密證據並核實只清理本次資源。FILE、Kali、其他資料庫與學員取得路徑各自另驗。

## 複審 9a69cca

**NO-GO。仍暫緩一個講師專用、PostgreSQL 資料列、排除 FILE 的拋棄式 lab 真機驗收。** 基本的持久失效標記、舊作業重試及位置文字遮罩已有進展。補測仍重現「VM 刪除成功、釋放作業寫庫失敗、API 在對帳前中斷」後，重試回 200，部署與回合卻留在使用中。另有一個可控制順序的標記競態。這些是未完成的復原與計分不變條件。

2026-12-30，`agent/auto-flag` 的 `9a69ccaddd81e3d7d46d71cb5b611d9f3c12947c`。核對 `40f11f0..9a69cca`（`ca6cfc8`、`9a69cca`）、`docs/auto-flag-impl-review-response.md:132–158`、設計第 5 節與前審。下述後端路徑相對於 `apps/api/app/`。離線套件 **412 passed**，另以暫存 SQLite、假 PVE 與程序內 API 控制失敗及呼叫順序，未將自製案例計入 pytest。

### 嚴重 1　復原重試仍有一條不結案路徑

`deploy/backends/proxmox.py:2965–3013` 現在能查已完成的作業，若狀態已是 `done`，會再判斷原 VM 是否 `absent/replaced`，讓路由重做結案。`routers/exercises.py:269–329` 以 VMID 加 generation 找回回合，依 lab ID 關學員 lab，講師部署也查 generation。正常中斷補測通過。先直接由真實 backend 的假機房復原刪機，模擬 HTTP 處理器尚未跑對帳就中斷。講師重試回 200，關閉部署與回合，再重試也不重複 down 紀錄。新機重用同 VMID 後，再問舊作業回 200，新機和新回合保留。

**組合故障仍失敗。** 用零網卡 PostgreSQL 假機房讓 `manager.do_up` 留下 `uncertain` 作業。呼叫真實 backend 的 `recover_flag_operation(destroy=True)`，僅在最後的 `_release_flag_operation` 注入 SQLite 寫入錯。結果為 `removed=True, released=False, reason=release_not_recorded`，原 VM 與預留都已消失，未決作業還在。模擬 HTTP 處理器在執行 `_close_removed_instance` 前中斷。講師用原作業 ID 重試 HTTP 復原，回 **200 / released=True / proof=own_vm_absent / removed=False**。作業已結案，但 `manager._active_proxmox_deployment` 仍非空、回合 `ended_at` 仍是 NULL，`manager.do_down` 失敗。原因是未決作業分支的 `resolve_flag_operation` 找到原 VM 已消失並寫成 `done` 後，`recover_flag_operation` 在 `proxmox.py:2982–2984` 返回原本預設的 `removed=False`。`routers/exercises.py:276–282` 因此跳過對帳。這是前審「刪機後最後一次寫庫失敗」與本次「處理器中斷」的組合，未修改 PVE、預留或作業資料列。需讓**所有**已證明原 VM 消失的復原結果攜帶原實例的結案義務，包含未決作業在本次請求中才轉 `done` 的分支。重試須驗同代身分並完成回合、部署與學員 lab 對帳，不能只回成功碼。

### 高 1　失效標記可被較早的成功種旗呼叫清掉

`flags/rounds.py:28–73,149–176` 把標記放在驗證資料庫旁的 `flag-void` 目錄。失效時先寫檔、fsync 檔及該目錄，再改回合列（`flags/planter.py:560–575`）。提交前的 `is_void` 在程序重啟後仍會查該檔（`flags/rounds.py:242–255`）。補測先清空假客體旗，令失效的資料列寫入丟錯，再重新載入 rounds 模組。舊旗仍回 `FlagNotReady`，資料列雖顯示 planted，視圖為 unknown。錯 token 的 planted 更新 `applied=False`，不清標記。未帶 `expect_operation` 的更新即使 `applied=True`，也不清標記。恢復資料庫及精確讀回後，正確旗得分。若標記根本無法寫入，ready 重驗不派工作，客體未被觸動，原本還在客體內的旗維持有效。若完成讀回後的 `_clear_void` 暫時失敗，回合回 unknown 且標記仍在，修復檔案操作後再次重驗可恢復得分。這些原反例已結案。

**新交錯反例。** `rounds.set_state` 在資料庫已成功寫 planted 並釋鎖後，才呼叫 `_clear_void`（`flags/rounds.py:163–175`）。`planter.invalidate` 的 `mark_void` 未和它共用同一把跨檔案／資料庫鎖，且資料列更新錯誤會被記錄後返回（`flags/planter.py:560–580`）。假學員 ready 回合先模擬先前種旗已到最後存檔，接著在 `_clear_void` 前插入另一次 `invalidate`，使其標記寫入成功、資料列寫入丟 SQLite 錯。原呼叫隨後刪掉**新**標記。最終 `applied=True`、資料庫 planted、`is_void=False`，舊旗回 `correct=True`。這是人為控制順序的並行替身，尚未證明單一講師請求會產生該時序。程式有可能來源，因講師已部署 lab 的重新 up 若隔離未確認，會在 placement lock **外**呼叫 `_void_flag`（`deploy/manager.py:1052–1057`），而另一個重新 up 的種旗 session 可正在完成（`1067–1079`）。應讓標記與回合 token 以同一操作次序處理，較早結果不能刪較新失效的標記。本次一人、無並行請求可縮小風險，不能把目前做法宣稱普遍安全。

**持久性界線。** 首次建立 `flag-void` 目錄時，`mark_void` fsync 標記檔與新目錄，未 fsync 它在上層資料目錄的目錄項（`flags/rounds.py:40–51`）。我以攔截 `os.fsync` 的暫存替身觀察到兩次呼叫只對標記與 `flag-void`。這沒有模擬主機斷電，不能證明實際掉檔，但新目錄的斷電持久性未完整證明。修正或在真機前以可稽核方式預建並同步該目錄。標記在 lab 結束後未清理，長期 inode 使用另案處理，一個 lab 不受容量影響。

### 高 2　位置遮罩的受限驗收判定

`flags/scrub.py:37–78` 從目前計畫與歷來回合取得放置 host／table，用 `placement_context` 對自由文字遮罩。此 context 已接入部署 up/down/reset、紀錄、事件、學員建機與清理（`deploy/manager.py:68–78,1015–1021,1512–1515,1576–1581`、`deploy/events.py:65–77`、`provisioning.py:230–241,720–724,896–913,1036–1039`）。補測 `manager.record` 的「flag is on web」正常存為「flag is on [FLAG LOCATION REDACTED]」，前審的結構化錯誤、歷史 ZIP 與學生／匿名守門仍通過。

**遮罩失敗時的殘留已重現。** `place_terms` 對計畫或回合讀取失敗直接 `except Exception: pass`（`flags/scrub.py:40–57`）。在假機房已有 planted 回合時，僅令 `store.get` 擲出 SQLite 讀取錯，隨後 `manager.record` 仍成功保存原句「flag is on web」。即使查詢正常，「the flag is in the database」這類不含已知 host、table 或固定模式的句子仍會原樣存。補測任意結構化診斷 `{"flag_location": "web"}`，亦原樣保存 `web`，因 `scrub_text` 明確保留不含空白的單一識別字（`flags/scrub.py:70–78`）。這是位置文字未完全淨化，不能把 regex 當作「所有位置文字都不落盤」的證明。沒有補測顯示學生或匿名可讀這些 planted 部署紀錄。若 Lead 把首次驗收限定為**只有講師帳號、沒有學生帳號或學生 session、匿名匯出持續受守門限制**的獨立 lab，並把紀錄／journal 存取限於驗收者，這一項可列為後續修正，**單獨不阻擋**一次受控真機驗收。一般學生開放前仍須改為安全錯誤代碼或讓無法取得遮罩上下文時拒絕保存自由文字與結構化位置欄位。固定形狀的明文旗遮罩仍須保留。

### 其他結案項與限制

- 原同 VMID 誤刪與清理放行反例維持結案。作業對 VMID、generation、creation nonce digest，Kali 另對 lab nonce 與 Target 角色，只有同代可刪（`deploy/backends/proxmox.py:2674–2690,2825–2872,2954–3013`）。PID 正常退出與可計數且無標記的掃描仍須同時成立，或原 VM 已被證實消失（`2885–2948`）。無 PID、且目前 VM 不能證明是原代時，講師 API 維持阻擋並占容量。此失敗安全狀態在一台拋棄式 lab 可接受，須先有人工查證原實例的復原程序，不可盲目重用 VMID。
- 原核准與 Compose 快照、講師 typed／marker 保留、零額外埠／掛載／特權、`read_only`、D6、pool、受保護 VMID 及原 ownership 守門在本批 diff 未見放寬。最後一次 ownership GET 至 POST 的一次往返，在單一操作員且不准帶外改控制平面的受控 lab 可接受。FILE 及同 UID 並行路徑未納入。舊 ZIP 依內容限講師，學生 JSON 位置投影與事件角色守門仍在；本批未改相關入口（`routers/poc.py:102–136`、`main.py:48–94`、`routers/deploy.py:145–180`）。
- 無學生的首次講師驗收只能證明管理端寫入、精確讀回、隱私與清理。不能宣稱學員實際取得、計分、Kali、FILE、MySQL、MariaDB 或本機 Docker 通過。既有匿名 topology approve 路由及一般學員啟動的總核准閘另案處理。仍須講師 session 與伺服器保存的核准，不能以匿名 approve 成功當成種旗授權。

### 離線測試與交付

在 worktree 根目錄原樣執行下列命令，**412 passed，0 failed，0 skipped，2 warnings，154.13 秒，exit 0**。兩則警告均為 `packages/contracts/cr_contracts/__init__.py:10` 的 `jsonschema.RefResolver` 棄用。額外替身只在 `/tmp` 使用暫存 SQLite、`TestClient`、假 PVE 和 Python 注入，未計入 pytest。沒有執行真實 Docker、Proxmox、資料庫客戶端、網路連線、其他 Agent 或瀏覽器。未重跑實作者的完整 1525 項測試或前端建置。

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
    "apps/api/app/deploy/backends/test_probe_operations.py",
    "tests/unit/test_student_labs.py", "apps/api/app/test_kali_student_lab.py"]))
PY
```

`git diff --check 40f11f0..9a69cca` 無輸出。此次只附加本審查報告，未修改來源。

### Lead 重新評估 GO 的確切條件

1. 修復嚴重 1。模擬原 VM 刪除、釋放作業列寫入失敗、API 在對帳前中斷，重啟後以同一作業 ID 重試必須完成**原代**部署、回合及學員 lab 的結案，結果不得回成功卻留下 active。重用 VMID 的新代資源不得被碰。回歸涵蓋已是 done 與在重試時才轉 done 的兩條分支。
2. 讓失效標記與 planted 狀態清除具同一可驗證次序。失效較晚且資料列更新失敗時，較早種旗結果不得刪標記。補上述控制順序測試，並確認重啟仍不計分，後續精確讀回可恢復。完成首次建 `flag-void` 目錄的上層同步，或先預建並同步後核實。保留標記寫入失敗時零客體操作的行為。
3. 重跑包含新增反例的離線測試並獨立重審。Lead 核對 `docs/approved-scope.md` 的授權、講師唯一存取及沒有學生帳號或 session，再在**一個**新建、可證所有權、零網卡、PostgreSQL synthetic row 的拋棄式 worker 上驗收。凍結計畫及控制平面，先確認 quota、pool、VMID、nonce、隔離、映像、容量、QGA stdin、容器 ID、SQL 記錄設定、`/proc` 掃描與人工對帳流程，不新增埠、掛載或權限。
4. 真機只用去密證據記錄講師寫入、精確讀回、故障時 unknown／failed、部署紀錄及最後清理；確認只清本次資源與預留。依 `docs/auto-flag-planting-review.md:147–154` 將學員路徑、計分與其他 profile 分開驗證。公開給學生前，必須解決 `placement_context` 查詢失敗及未辨識自由文字的位置殘留。

## 複審 c2ab0f5

**GO，限一個受控的講師 PostgreSQL synthetic row 真機種旗驗收；不代表學員計分或完整 7.2 驗收通過。** FILE、Kali、其他 DB、學員帳號及學員路徑不在本次範圍。2026-12-30 核對 `agent/auto-flag` 的 `9a69cca..c2ab0f5`、實作者回覆 `docs/auto-flag-impl-review-response.md:163–184`、前審反例及設計第 5 節。`git diff --check 9a69cca..c2ab0f5` 無輸出。以下來源路徑相對於 `apps/api/app/`；沒有執行真實 Docker、PVE、網路連線或建立 Agent。

### 嚴重 1　原三重故障在講師路徑已結案；學員停止狀態仍有成功碼漏洞

後端每次復原都在 placement lock 內，於原分支執行後重新判定**原作業的 VM**是否消失，並重讀作業列是否 `done`（`deploy/backends/proxmox.py:2954–2980`）。刪除只能在 `_flag_instance == same` 下執行，實際移除及釋放寫入分開處理（`proxmox.py:2989–3025`）。路由在 `removed` 時重做回合、部署、學員 lab 對帳，再重讀仍開啟的項目；有殘留回 503 與 `remaining`（`routers/exercises.py:269–304,307–358`）。回合和講師部署依 VMID＋generation 結案（`flags/rounds.py:254–279`、`deploy/manager.py:994–1002`）。

自製暫存 SQLite／假 PVE／程序內 HTTP 補測：先讓原 VM 刪除、`_release_flag_operation` 寫入失敗，並在路由對帳前模擬 API 中斷，得到 `removed=True, released=False`；重試時再讓回合、部署寫入失敗，回 **503 `remaining=[round,deployment]`**；解除故障重試回 **200**，原回合已結束、部署已關閉。另一補測強制假農場在**相同 VMID**建立新 generation，問舊作業的復原回 200、`proof=own_vm_replaced`，舊作業沒有再呼叫 destroy，新 VM 與新回合都仍在。正常 allocator 會跳過未決作業的 VMID（`proxmox.py:2674–2690`）；強制重用是驗路由與代次守門的故障注入。實作者新增的測試見 `flags/test_deploy_paths.py:1342–1427`。就本次**無學員**的講師路徑，前審嚴重 1 已關閉。

**仍有高風險學員路徑反例，阻擋日後學員開放。** `_close_removed_instance` 對 ready 學員 lab 只呼叫 `provisioning.instance_removed`（`routers/exercises.py:317–326`）；該函式把 lab 改成 `stopping` 後非同步派送清理（`provisioning.py:919–944,478–499`）。但 `_still_open` 所用的 `lab_still_holds` **不把 `stopping` 當作尚未關閉**（`provisioning.py:947–953`）。以真實 ready 假學員 lab、暫停背景派送、假後端回「原 VM 已消失且作業已釋放」呼叫講師 HTTP 復原，實得 **200 / removed=True，資料庫的 lab 仍為 `stopping`**。若 API 此時終止，清理尚未完成；成功碼不能作為「學員 lab 已結案」證據。這不會在本次禁止學員帳號與學員 lab 的驗收出現；一般開放前須讓 `stopping` 持續列在 `remaining`，直到資料庫明示 stopped/error 且清理可證明完成。後端僅證明 guest process 已結束、VM 仍在時可回 200 且保留 lab；那是非刪除復原，不能冒稱 teardown 完成（`proxmox.py:2989–3001`、`routers/exercises.py:277–304`）。

### 高 1　void token 與持久性已結案

`mark_void` 先在同資料庫旁的目錄寫入帶 operation token 的暫存檔，fsync 檔、rename、fsync 目錄；首次建目錄也同步父目錄（`flags/rounds.py:40–87`）。`_clear_void` 用程序鎖加本機 `flock`，鎖內比對 token 才刪標記並同步目錄（`rounds.py:98–113`）。種旗在任何 guest 操作前標 void；只有本次作業對仍由它持有、未結束的回合成功寫入 `planted`，才嘗試清自己的標記（`flags/planter.py:333–350`、`flags/rounds.py:209–238`）。`invalidate` 的新 token 即使後續資料列寫入失敗，也會先持久化遮斷（`flags/planter.py:560–580`）；計分查標記（`flags/rounds.py:317–330`）。回合結束才刪標記，結束列本身不再計分（`rounds.py:241–251`）。實作者回歸見 `flags/test_planter.py:882–983`。

自製交錯補測：初始回合 planted，較晚 `invalidate` 已寫新標記但回合寫入丟 SQLite 錯；較早作業的 `set_state(planted, expect_operation=舊 token)` **確實更新了資料列**，但未清新標記，視圖 unknown、舊旗提交拒絕。重新載入 `rounds` 模組模擬 API 重啟後仍拒絕；`end_lab` 後標記移除且回合已結束。這關閉了前審高 1 的交錯反例。鎖與標記的保證以單機、本機檔案系統為界；本次驗收須符合此界線。

### 保留限制與本次驗收邊界

- 位置遮罩仍是形狀與可讀上下文的遮罩，`place_terms` 查計畫／回合失敗時直接略過，單一結構欄位值也可保留（`flags/scrub.py:37–78`）。前審的純文字位置殘留仍成立。**沒有學員帳號及 session、只有講師能讀紀錄、匿名匯出依內容守門**是本次 GO 的硬條件；開放學員前須改安全代碼或對上下文讀取失敗採拒存，並修上述 `stopping` 誤報。先前的公開 topology approve／一般學員啟動總核准閘亦非本次講師入口的通過證據。
- 真實 QGA、容器、PostgreSQL 客戶端、stdin、SQL 日誌、PID／掃描及最後 ownership GET→POST 間的一次往返均未經本審查真機驗證。僅一名操作員、無其他 farm writer、固定控制平面時，這個剩餘往返風險可接受一次拋棄式驗收。無 PID 且原 VM 不能證明是本作業所有時，API 應維持占位／拒絕；Lead 須先備妥人工查證及對帳途徑，不得盲目釋放或重用 VMID。
- **無學生帳號就不能做真機的正確／錯誤／舊旗計分提交。** `flags/rounds.py:300–330,362–375` 只允許呼叫者自己的 ready 學員 lab；講師 round 不能代替。Lead 必須把此三項標為「本次真機未驗」，附上本次離線結果（例如 `tests/unit/test_flag_student_labs.py:86–98,144–158`），不得寫成真機 PASS。若 Lead 定義本次驗收必須包含三種**真機**計分，則在「平台無學生帳號」條件下為 **NO-GO**，應停止而非繞過角色守門。

### Lead 的單 lab 驗收條件、證據與停損

**開始前：**確認產品授權與 `docs/approved-scope.md` 範圍；只在一個新建、零網卡、有我方 ownership 與預留的 disposable PVE worker，使用合成 PostgreSQL row profile、講師 session 與伺服器保存的有效 approval。固定 IR、Compose、placement digest、exercise revision；確認 quota／容量／pool／受保護 VMID／generation／creation nonce digest、全節點出口及隔離守門；不增網卡、埠、掛載、特權，不碰 D6。只有單一操作員及單機本機標記檔系統，停用或排除其他 farm writer、舊版 API、學員帳號／session；先核實 QGA stdin、容器 ID、實際 DB 工具、SQL 記錄設定及安全人工對帳程序。範圍不含 FILE。

**每一步記去密證據：**① 記 scenario、plan／approval／Compose digest、VMID、generation、nonce **摘要**、隔離與核准結果。② 講師啟動後記 plant `operation_id`、作業終態、guest 寫入及讀回的退出狀態、**精確相等布林結果**（不記旗或讀回原文），以及 `round_id`、`state=planted`、`placement_verified=true`、`verified_at`；核對進度、journal、部署紀錄、API 錯誤及 export 無明文旗與放置資訊。③ 計分欄逐項記「正確／錯誤／舊旗：真機未驗；離線替身通過」，不可在講師 round 假造提交。④ snapshot reset 前記 void／不再計分狀態，reset 後記相同 `round_id`、新 `plant_count`、精確讀回與 planted；若任何一步不符，勿宣稱成功。⑤ down／必要時操作員復原，記先寫的 audit intent、作業 ID 與釋放證明、原 VM 實際不存在、回合 `ended_at`、部署 stopped、預留清除，並核對其他 VM 完好；只清此次資源。依 `docs/auto-flag-planting-review.md:147–154` 保管去密證據。

**立即停止條件：**approval／placement digest 不符，任何 ownership、pool、保護 VMID、isolation 或容量證據缺失；客體身分／stdin／精確讀回不可證、回合非 planted、讀寫出錯或進入 unknown；旗／key／準確位置出現在可存取紀錄、事件、ZIP、API；void／audit intent 寫入失敗；未決作業無程序退出與無標記掃描或原 VM 消失的正面證明；reset 改了 round；teardown 無法證明只移除原代 VM、回合／部署／預留未結案。停止後只走已核准、可稽核的同代復原；不能用手動解除守門替代證明。

### 離線測試

在 worktree 根目錄執行下列精確命令：**419 passed，0 failed，0 skipped，2 warnings，145.47 秒，exit 0**。警告均為 `packages/contracts/cr_contracts/__init__.py:10` 的 `jsonschema.RefResolver` 棄用。自製補測另用 `/tmp` 暫存 SQLite、假農場與程序內 HTTP，未計入 419；未跑實作者的完整 1532 項套件或前端建置。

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
    "apps/api/app/deploy/backends/test_probe_operations.py",
    "tests/unit/test_student_labs.py", "apps/api/app/test_kali_student_lab.py"]))
PY
```

## 複審 84dd592

**程式修正確認；runbook 目前 NO-GO，修正下列步驟後才沿用前審的單一講師 lab 有條件 GO。** 2026-12-30 核對 `c2ab0f5..84dd592`（實作 `2d93d6b`、文件 `84dd592`）、`docs/auto-flag-impl-review-response.md` 最後一節與 `docs/auto-flag-live-acceptance-runbook.md`。只用 `/tmp` 暫存資料、假農場及程序內 HTTP；未執行真實 Docker／PVE，也未改來源。`git diff --check c2ab0f5..84dd592` 無輸出。

### 學員 lab 的 200 誤報：已修

`apps/api/app/provisioning.py:951–960` 的 `lab_still_holds` 現在把 `queued/provisioning/ready/stopping/teardown_failed` 全算未結案，只有 `stopped/error` 算結束。`instance_removed` 對 ready 與清理失敗的 lab 在請求內執行 teardown，再由路由重讀（`provisioning.py:919–948`、`routers/exercises.py:307–358`）；殘留會回 503 `remaining=["lab"]`（`routers/exercises.py:276–304`）。自製假 ready 學員 lab 設為 `stopping` 並暫停背景清理，講師復原 HTTP 實得 **503 / remaining=[lab]**；把資料列結案為 `stopped` 後重試才 **200**。實作者亦新增各狀態回歸（`tests/unit/test_flag_student_labs.py:484–570`）。前審「`stopping` 仍回 200」反例已關閉。

### Runbook 必改項（依風險排序）

1. **高：復原 200 不一定代表 teardown。** Runbook 第 13 步寫「200 only when everything is closed」，且只在第 12 步 down 被未決作業擋住後呼叫 recover（`docs/auto-flag-live-acceptance-runbook.md:80–81`）。路由只有 `removed=true` 才對帳及檢查部署／回合／lab；若只證明客體程序結束，會回 **200、`removed=false`**，VM 仍在（`apps/api/app/routers/exercises.py:276–304`）。自製假 PVE 實測：`do_down.ok=false`，清除假客體 PID 與 marker 後 POST recover `{}` 得 **200 / proof=process_exited_and_no_marker / removed=false**，原 VM、active deployment、未結束回合全仍在。第 13 步須明分支：`removed=false` 只表示作業解鎖，**重新 POST down**，再查 VM 消失、預留清除、回合 ended、部署 stopped；`removed=true` 才核對 503 `remaining`、重試及最後對帳。任一分支不可單憑 200 收工。若 409 無證明，不可自動按 `destroy=true`；先核原作業的 VMID、generation、creation nonce 摘要與稽核意圖，僅刪可證本作業所有的 VM。
2. **高：第 6 步把應實測的讀回證據當成狀態推論。** `runbook.md:74` 說寫／讀回退出狀態及精確相等布林「由 `planted`＋`placement_verified` 代表」；這只能證明應用程式**聲稱**成功，沒有獨立的真客體 PostgreSQL row 讀回證據。依前審 `複審 c2ab0f5` 與 `auto-flag-planting-review.md:147–154`，Lead 須用已核准的唯讀客體／資料庫查核，在程序記憶體比較，僅保存退出狀態、相等布林、目標容器及 row 身分摘要，**不得**在命令列、shell 歷史、SQL 日誌、證據檔保存旗值或讀回原文；若無安全查核方法，明記「只驗應用程式 read-back，未獨立驗 DB row」，不得寫成完全真機驗證。
3. **中：前置條件與 preflight 證據需分清。** `runbook.md:34–37` 要求在第 1 步前於「本次新 worker」用非秘密值測 QGA、docker、psql、`/proc`，但 worker 到第 6 步 `up` 才建立。須改為已有**同版範本／映像**的去密能力證據，或在獲授權的另一個安全預檢階段測；無證據則停，不能把待驗能力打勾。第 5 步的 `GET preflight` 僅涵蓋後端當時可讀的橋、範本、pool、容量等（`deploy/manager.py:836–849`、`deploy/backends/proxmox.py:648–740`），不等於已驗本次新 VM 的全部所有權、節點出口與部署後隔離；第 6 步仍須記實際 up／隔離結果。`runbook.md:20–21` 正確指出 `approved-scope.md` 尚無此功能，必須先取得**產品負責人**授權並由 Lead 登錄，不能由 Lead 自行視為核准。
4. **中：持久路徑和故障步驟需具體化。** `CR_PVE_RESERVATION_DB` 必須明確設絕對路徑，runbook 第 53 行與程式驗證一致（`deploy/pve_client.py:145–168`）；`.flagops` 確實在該路徑旁（`deploy/backends/proxmox.py:416–426`）。補寫該路徑、`.flagops`、`CR_DATA_DIR/auth.db`、`flag-keys.json`、`flag-void/` 要在同一台 API 重啟後**持續存在、可寫且仍指向同一路徑**，不可用臨時或不同副本；確認沒有其他 PVE writer／reaper。第 11 步若要做受控失敗，事前固定只碰本次 VM 的方法及其安全退出方式；若未執行，列「未驗」，勿稱故障路徑 PASS（`runbook.md:79,83–84`）。

第 8 步的無 session 403 預期以**已建立 planted exercise** 為前提；middleware 對該情境守門，對無 exercise 的情境只做 JSON 投影（`apps/api/app/main.py:34–94`）。第 6 步須確定第 3 步真是 `flag_source=planted`，再引用第 8 步的 403；匿名下載舊 ZIP 仍依 ZIP 內容守門（`routers/poc.py:102–135`）。本輪限制仍是 PostgreSQL row、講師、單操作員、零網卡、無學員帳號；FILE、Kali、MySQL、MariaDB 與本機 Docker 不在 GO 內。

### 學員使用前仍待完成

- 修位置資訊落盤：`flags/scrub.py:37–78` 的上下文讀取錯會被吞掉，未識別自由句與單一結構欄位仍可留準確位置；改安全代碼或失敗時拒存。另核對匿名／學員對無 exercise 情境的計畫 JSON 投影、公開 topology approve 路由，以及一般學員啟動缺總核准閘；這些不阻擋本次講師專用驗收，不能沿用其 GO 給學員。
- 實際學員路徑須另驗自己／他人／講師／舊旗計分、正確與錯誤提交、rate limit、重設同 round、stop/start 新 round、取得路徑與 Target 身分，並依使用 profile 真機驗 DB／FILE／Kali。無學生帳號的本次講師驗收須在三種真機計分欄標「未驗」。
- 若一個已是 `stopping` 的學員背景 teardown 在**同一 API 程序**未派送或遺失，現在正確回 503，卻不會自行重跑：`instance_removed` 對 `stopping` 直接返回（`provisioning.py:933–934`），同 boot 的 sweep 不視為遺留且 `retry_cleanup` 只接受 `teardown_failed`（`provisioning.py:963–975,1115–1132`）。自製替身暫停 `_dispatch` 後，sweep 無重試、retry API 拒絕，容量持續占用。學員上線前需安全的同代重試／人工對帳程序，不能以手改資料列解除。

### 離線測試

在 worktree 根目錄執行以下精確命令：**427 passed，0 failed，0 skipped，2 warnings，137.24 秒，exit 0**。兩則警告為 `packages/contracts/cr_contracts/__init__.py:10` 的 `jsonschema.RefResolver` 棄用。自製暫存 SQLite／假 PVE／HTTP 測試不計入 427；未跑實作者全套 1540 項或前端建置。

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
    "apps/api/app/deploy/backends/test_probe_operations.py",
    "tests/unit/test_student_labs.py", "apps/api/app/test_kali_student_lab.py"]))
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

## 複審 62437d2

**Runbook 尚未 OK；原單一講師 PostgreSQL 資料列 lab 的技術有條件 GO 不變，但不能照此版本逐項簽收。** 只核對 `84dd592..62437d2` 文件差異，未跑測試或碰 Docker／PVE。產品負責人授權仍是開始前硬條件（`docs/auto-flag-live-acceptance-runbook.md:20–23`）。絕對且持久的 `CR_PVE_RESERVATION_DB`、單一 writer、同映像非秘密能力證據、應用讀回與獨立讀回的區分、四項 teardown 對帳，以及學員使用前待辦，已按前審補入（`runbook.md:24–58,70–71,90–107,152–170`）。

1. **復原表漏掉兩個正常結果。** `runbook.md:115–120` 只列 13b 的 `200/removed=false` 與 13c 的 `200/removed=true`。但後端無論 `destroy` 參數為何，都先重試程序／VM 消失的證明，然後重算 `removed`（`apps/api/app/deploy/backends/proxmox.py:2965–2980,2989–3001`）；故 13b `{}` 可得 **200/removed=true**（原 VM 已消失），13c `destroy=true` 亦可得 **200/removed=false**（程序剛好證明結束，VM 未刪）。表格應在**兩個呼叫**都依回傳的 `removed` 分流：true 查 §3.1 四項；false 重新 `POST down` 再查 §3.1。現有「200 不是 teardown 證明」總則（`runbook.md:100–111,122–124`）正確，但表格沒有給操作員這兩條完成路徑。
2. **停損條件誤判講師允許的 ZIP／計畫為洩漏。** `runbook.md:135` 說準確位置一出現在「可觸及的 ZIP 或 API answer」就停；第 8 步卻要求講師建立並下載 ZIP（`runbook.md:94`），講師的計畫／ZIP 本來就可含 `flag_placement`，匿名下載由內容守門（`apps/api/app/main.py:48–94`、`routers/poc.py:117–135`）。將「旗值或 key 出現在不該有的紀錄／事件／ZIP／回答」與「準確位置可被學生或匿名取得，或意外落入自由格式紀錄」分開寫；講師授權取得的 placement 本身不是失敗。第 8 步也應明記檢查 ZIP **無旗值／key**、匿名或學員不能下載含 placement 的 ZIP，勿要求講師 ZIP 完全無 placement。
3. **新資料目錄的前置證據措辭需放寬而保持持久性。** `runbook.md:39–42` 建議在第 1 步前展示 `flag-keys.json`、`flag-void/`、`.flagops`「重啟後仍存在」；新環境這些檔案可能尚未由首次 round／操作建立（`apps/api/app/flags/keys.py:83–94`、`flags/rounds.py:40–50`、`deploy/backends/proxmox.py:416–426`）。開始前應驗證**設定的絕對路徑、父目錄、本機持久檔案系統及寫入權限**；檔案由程式正常建立後，再核對跨 API 重啟的同一路徑及內容。不要為滿足清單手造 key 或標記。

修正上述三處後，runbook 可作為前審限定範圍的操作指引；仍須先完成產品授權與全部實際前置證據。沒有學生帳號時，三種真機計分、學員取得及其他 profile 均標未驗，§6 不得被本次 GO 覆蓋。`git diff --check 84dd592..62437d2` 無輸出；本次只附加本報告。
