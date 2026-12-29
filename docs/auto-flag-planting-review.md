# 自動種旗設計審查

日期：2026-12-30。審查對象：`docs/auto-flag-planting-design.md`。程式基準：`26ba3ec0d6214e7bf53557a1654e2298d3ed5223`。

結論：**自動種旗與讀回確認的方向可行，但本提案不能直接照寫。** 必須先補上學員部署入口、明確的 lab 身分與評分回合、可寫且可取得的位置，以及核准與執行守門。現有通用 manager 路徑不能涵蓋每位學員或 kali-lab；Windows 也不是目前情境部署可以支援的種旗目標。

本次只讀程式與文件，只新增本報告；沒有修程式、啟動 Agent、執行 git add/commit、啟動 API、接觸 Docker/PVE 或執行攻擊。執行了五個記憶體檢查，結果見文末。沒有執行完整測試套件或真機驗收，不能據此宣稱功能已可用。啟動目錄實際為 `/home/tyc4d/cr-project`、分支為 `main`，與任務所述「自己的 worktree」不同，已先以 `hc send t31` 告知；未移動目錄或修改產品檔案。

## 1. 設計第 1 節逐項核對

以下路徑皆相對 repository root；範圍標示為相關程式區段。

| 原文主張 | 核對結果與證據 |
| --- | --- |
| 講師手動用 `PUT /api/instructor/exercises/{scenario_id}` 建立 exercise | 正確。路由有 instructor role gate，先確認 scenario 存在，再寫入 exercise：`apps/api/app/routers/exercises.py:107–119`。新 exercise **還必須有 title 與 flag**，不是只標記 scenario：`apps/api/app/store_auth.py:283–311`。 |
| 可以輸入 flag 或設 `seed_from_marker` | 正確。兩者同時提供會被拒絕；marker 由 `_marker_flag` 選取：`apps/api/app/routers/exercises.py:78–85,110–119`。更新時兩者皆不提供會保留舊旗標：`apps/api/app/store_auth.py:313–319`。另有舊的手動設旗入口 `POST /api/auth/flag`：`apps/api/app/routers/auth.py:100–108`；它也會把 exercise 改回 `flag_source=value`：`apps/api/app/store_auth.py:212–220`。 |
| marker 是唯一 vetted payload 的 `expected_marker`，Struts S2-045 | 正確。`KNOWN_POC_PROOFS` 只有一筆；marker 是固定的 `VULHUB_HEADER=54289`：`apps/api/app/poc/runner/payloads.py:6–8,29–36`。exercise 透過 service→proof mapping 找到它：`apps/api/app/routers/exercises.py:67–74`。 |
| 每位學員使用相同 marker | 正確，而且手輸旗標也是每 scenario 共用。`exercises.scenario_id` 為主鍵，只有一個 `flag`：`apps/api/app/store_auth.py:60–64`；評分用 scenario 查旗標，不查 lab 或 owner：`apps/api/app/store_auth.py:354–382`。 |
| Nothing writes a flag into the lab；no file/database row/secret | 在**內建部署實作**範圍內成立。已搜尋 `apps/api/app/{iac,deploy,planner}` 的旗標相關字詞並追讀寫入點。現有 guest 寫入為 Compose、env、demo/probe/access 檔：`apps/api/app/deploy/backends/proxmox.py:3064–3080`；資料庫初始化只放固定合成資料：`apps/api/app/iac/generator.py:947–955`、`apps/api/app/planner/synthetic_data.py:19–40`。應改成「沒有把**評分旗標**寫進 lab」，不要寫成「整個系統沒有 flag database row/secret」：API 的 `flags`、`exercises.flag`、`flag_submissions.submitted` 已有明文評分資料（`apps/api/app/store_auth.py:49–64,212–241`）。未盤查使用者自訂映像或外部 VM 內容。 |
| training / kali-lab 的 composer 已補 internal store 與 `synthetic-pii-v1` | **有條件成立，不是所有 training scenario 都有。** composing modes 是這兩個字串，analysis 原樣返回：`apps/api/app/planner/topology.py:650–656,773–785`。需要可部署且有證據的 application；沒有 primary 會提早返回：`:793–801`。PII signal 需要 verified quote 或 user 輸入：`:697–720`。只有 `if pii` 才補資料；可能重用既有 PostgreSQL/MySQL/MariaDB，也可能新建 PostgreSQL：`:838–869`。 |
| 已有 `composed-exfil-pii`，含 host/port/table/path/reachable，沒有 flag | 正確，欄位為 `target_host`、`target_port`、`target_data`、`path`、`reachable`：`apps/api/app/planner/topology.py:872–883`。**path/reachable 只是規劃圖的搜尋結果**，沒有查運行中的資料、帳密或漏洞：`:758–770`。不能稱為已證明的「攻擊路徑」。 |
| 沒有 Struts payload 的 scenario 沒有 automatic flag | 正確；更精確地說，目前任何 scenario 都不會因部署自動建立 exercise 或種旗。即使可用 marker，也要講師明確呼叫 seed。沒有 proof 時 seed 回 422：`apps/api/app/routers/exercises.py:78–85,107–119`。 |

另有兩個應在「現況」補述的限制：

- `_auth_signal` 表示某個 application 的 login/accounts 文句，**不是通用 credential store 偵測器**：`apps/api/app/planner/topology.py:665–668,744–749`。identity DB 只有在 `auth and not wired`、且來源未寫 identity 主機時才建立，且**目前不建立 objective**：`:887–895`；既有測試明確確認沒有 objectives：`apps/api/app/planner/test_composition.py:181–187`。不能從有 auth signal 推定必然存在 `app_accounts`。
- seed marker 不要求 exploit 已驗證成功：`_marker_flag` 沒有檢查 `validated`（`apps/api/app/routers/exercises.py:78–85`）。而 `validated` 是任何 PASS run 或整體 chain objective 的 OR，並非逐 proof 的專屬成功證據（`:65–74`）。marker 本身只證明固定的 HTTP header 計算，非檔案取得、資料外洩或完整 RCE：`apps/api/app/poc/runner/payloads.py:9–24,40–49`。新旗標取得不能沿用這個成功標記來宣稱 exfiltration 成功。

## 2. 問題 1：exec-after-up 適用哪些後端？

**適用於已有對應能力的容器，但要新增以明確 lab context 為參數的種旗服務；不能直接呼叫現在的 scenario-only manager helper。**

| 路徑 | 現有能力 | 提案原樣的問題與必要修改 |
| --- | --- | --- |
| 本機 Docker，無害 QA 容器 | `exec_in_service` 可進容器：`apps/api/app/deploy/backends/local_docker.py:217–225`。 | 可做無害寫入/讀回 QA。但 `manager.do_up(...deploy_mode=training)` 會拒絕非 PVE：`apps/api/app/deploy/manager.py:875–890`。D6 也禁止部署/檢查 vulnerable image：`apps/api/app/deploy/backends/local_docker.py:164–167,218–221`；PoC runner 禁止本機攻擊：`apps/api/app/poc/runner/runner.py:152–160`。不得為種旗繞過它，或宣稱本機可跑完整攻擊驗收。 |
| 一般 PVE worker，scenario 講師部署 | 現有 manager 在 owned worker 內跑 `docker compose exec -T`，要求 isolation：`apps/api/app/deploy/manager.py:363–377`。public `guest_exec` 檢查 active reservation、ownership 與 isolation：`apps/api/app/deploy/backends/proxmox.py:2668–2686`。 | 新 worker 的 running `up` record 到 `apps/api/app/deploy/manager.py:955–962` 才建立；在此之前 `_pve_guest_exec` 從紀錄找不到新 worker，可能找不到或找到較舊者（`:258–278,321–333`）。要用本次 `backend.up()` 回傳、已核對的明確身分；不可為了讓 helper 可用而先假報 running/planted。 |
| 每學員的單一零 NIC PVE worker | `provisioning._provision` 直接 `backend.up(host_id=lab-s<id>)`，沒有走 manager `do_up`：`apps/api/app/provisioning.py:254–255,667–710`。 | manager 只讀 `action IN ('up','down')`，學員寫的是 `lab_up`：`apps/api/app/deploy/manager.py:91–101`、`apps/api/app/provisioning.py:725–745`。只在 manager 加 hook 會完全漏掉學員，且不可用 scenario id 路由到任意同 scenario 的講師或別人的 worker。種旗須接在 provisioning 的隔離複查之後、ready/terminal 之前。 |
| kali-lab 的 Target VM 內容器 | `backend.up(deploy_mode=kali-lab)` 建兩台 VM；Target 啟動同一個生成的 Compose：`apps/api/app/deploy/backends/proxmox.py:695–707,1752–1775,1883–1901`。容器不等於 Windows guest。 | 學員列的 `vmid` 是 **Kali**；terminal 明確不允許 Target 作目的地：`apps/api/app/provisioning.py:586–599,625–627`。內部種旗須取本 lab 的 `target_vmid` 與 `lab-s<id>-target`，經現有 owned `guest_exec` 在 Target 內執行 Compose；role mapping 見 `apps/api/app/deploy/backends/pve_access.py:879–881`。不可把 Target 的管理 exec 暴露成學生可選 VMID 的 API。 |
| IR 中 `runtime=vm` 的 Linux/Windows 主機 | 情境 IaC 會標不可部署並阻擋：`apps/api/app/iac/generator.py:547–580,844–849`。 | 「Windows 透過 QGA 寫檔」是尚未接通的新能力，不是現有後端可沿用的路徑。現有 guest 檔案白名單也沒有任意 flag path：`apps/api/app/deploy/backends/proxmox.py:3064–3071`、`apps/api/app/deploy/pve_client.py:334–345`。本版應標 unsupported/null，不可借受保護/既有 Windows VM 或另開 VM 功能。 |

兩個模式名稱目前混用，必須先拆清楚：

- **規劃模式**的 `training/kali-lab/analysis` 決定 composition；topology API 未帶 mode，使用 training 預設（`apps/api/app/routers/planning.py:68–75`、`apps/api/app/planner/topology.py:919–923`）。
- **PVE 網路部署模式**決定零 NIC / 舊 SSH training / Kali。既有講師 HTTP up 的 request 沒有 deploy_mode，呼叫 manager 預設 analysis（`apps/api/app/routers/deploy.py:15–18,76–77`）；學員非 Kali 也是 analysis（`apps/api/app/provisioning.py:403,686–689`）。

因此「只在 deploy_mode=training 種旗」會漏掉現有一般學員、講師 HTTP 流程及本機 QA；「analysis 一律不種」也會錯把有 training objective 的零 NIC lab 排除。建議保存明確的 **plan mode / exercise flag policy**，以已核准的教學 objective 決定是否種旗；transport 的 analysis 不等於來源分析模式。此修改不得自動啟用 SSH training 或變更網路。

執行仍有以下實作前提：

1. **可寫位置要依實際容器 profile，不能只依 OS。** 預設 `read_only=true`，可寫的只有既有 `/tmp` 與 profile tmpfs；demo 以 UID 10001 運作（`apps/api/app/iac/generator.py:920–937,959–975`）。`/root` 或一般 OS 固定位置多半不能寫。要選經核准的專用 tmpfs/固定檔案，明定 uid、mode、可讀者與服務是否會提供它；不可自動取消 read_only、加 privilege、掛主機目錄或為種旗加對外埠。可寫 `/tmp` 本身也不代表學員能取得檔案。
2. **DB 要按實際引擎適配。** 現有 seed 支援 PostgreSQL、MySQL、MariaDB（`apps/api/app/iac/generator.py:42–45`），且 database、帳戶與認證方式不同（`apps/api/app/planner/catalogue/components.json:240–259,393–403,481–491`）。兩個表都沒有 flag 欄位（`apps/api/app/planner/synthetic_data.py:19–36`）。提案要指定資料庫名、table、column、固定 row key、權限及 idempotent upsert；不能只寫「多一列」。不要將 flag 塞進 DATE、SSN 或不夠長的欄位。`app_accounts` 是無密碼的假帳號表，新增 flag 不得變成可登入帳號。
3. **「parameterised」要真的落到 client 能力。** 現有 helper 只接 argv，沒有 DB driver/綁參數介面。各引擎要有經測試的固定操作；SQL identifiers 必須來自程式白名單，不能把 plan 的 table/path 當任意指令。不要假設 `psql/mysql -c/-e` 自動提供 driver 的 bind semantics，也不要在隔離 guest 臨時下載工具。沒有適配器就明確 unsupported。
4. **重啟後狀態會失真。** PostgreSQL/MySQL/MariaDB data 目前在 tmpfs（`apps/api/app/planner/catalogue/components.json:242–244,395–397,483–485`）；seed 來自固定 SQL 的 init entrypoint（`apps/api/app/iac/generator.py:947–955`）。worker/容器重建後可能只剩固定資料、沒有 flag。初次讀回成功不代表 reset/reboot 後仍存在；每次重新準備 lab 都須重種並重驗，不可只沿用歷史 planted。

## 3. 問題 2：HMAC、random 與生命週期

就功能契約而言，HMAC 或「儲存的 random 值」都可實作；**本提案會出問題的是未定義 generation、owner、round 與歷史評分，不是需要更換演算法。** 建議保留既有標準 HMAC 用法，先將輸入與生命週期定義完整。

| 情況 | 程式事實與風險 | 設計應明定 |
| --- | --- | --- |
| 一般 PVE snapshot reset | reset 不換 reservation generation；generation 只在新 reservation INSERT 產生，ON CONFLICT 保留（`apps/api/app/deploy/backends/proxmox.py:223–237,1077–1138`）。snapshot 在 backend up 內先建立（`:905–907`），manager-after-up 才種的旗不會在 snapshot 中。 | 重用同一 flag round，rollback、啟服務及隔離檢查後重種、讀回。不要重新取任意「最新 generation」。 |
| down/up 或學生 stop/start | 學員新 lab 會產生新 `lab_id`（`apps/api/app/provisioning.py:391–422`）；新 worker 也有新 generation。 | 建議新 lab 開新 round；舊成績保留為歷史。若產品要每份 assignment 永久同旗，改用 assignment epoch，交由 Lead 確認，不能同時宣稱每 lab 都新旗。 |
| kali-lab | 兩個 VM 各有 reservation；up 回傳的 generation 是 **Kali** 的（`apps/api/app/deploy/backends/proxmox.py:1769–1774`），非 Target 的。lab 另有 nonce（`apps/api/app/deploy/backends/pve_access.py:895–903,924–941`）。 | scoring round 與 transport identity 分開；固定保存 round id，另保存雙 VM generation/nonces 作寫入守門，不能在不同路徑各選一個 generation 來推導。 |
| kali-lab reset | 通用 reset 的 `_training_reset_gate` 會因 deploy_mode=kali-lab 拒絕（`apps/api/app/deploy/backends/proxmox.py:1417–1424`），且 Kali up 沒有建立通用 deployed snapshot（`:1752–1775`）。學員 HTTP 沒有 reset route（`apps/api/app/routers/student.py:36–71`）。 | 不得承諾「所有 reset 都可沿用」。本版明列 Kali reset unsupported；停止後重新開始是新 lab/round。若要雙 VM reset 是另一個須設計與驗收的生命週期功能。 |
| instructor redeploy | 提案所有講師都使用字串 `instructor`；現有部署 request 沒有取得 authenticated instructor identity（`apps/api/app/routers/deploy.py:53–77`）。 | 若需要個人歸屬，使用伺服端取得的 `instructor:<id>`；若只是共用講師 instance，記錄其專屬 instance id，明確與 student scoring 分開。前端不可指定 owner。 |
| key 遺失、輪換或多 API 程序同時啟動 | 提案稱「like existing admin password」不符現況：目前 admin 是環境變數或隨機生成後寫 log，並只存 password hash（`apps/api/app/store_auth.py:72–85,433–449`），不是一個 0600 明文 key 檔。 | 使用獨立的 key 管理契約：一次性原子建立、限制權限、拒絕 symlink/錯誤檔案、跨程序共用、備份與 key_id；舊 round 綁定舊 key_id。已有 round 卻缺 key 時 fail closed，不可悄悄重生 key 使靶場與評分不同步。master key 不得進 guest 或 export。 |
| 已 solved 後換旗或改 source | 目前 `_score` 以 student+scenario 彙總；一旦 solved 後不再記錄新 attempt（`apps/api/app/store_auth.py:342–345,371–382`）。 | 保留既有 attempt/rate-limit 行為，但增加 round/revision binding；不要讓上一代 solved 自動等於新 lab solved。source 切換需明確定義是否開新 round，保留歷史，不得因某個學生重新部署而覆蓋全班 typed/marker 設定。 |

具體資料契約建議：保存 `flag_round_id`、`key_id`、`exercise_revision`、`placement_digest`；若同 round 有多個不同旗標，再加入 `objective_id`。HMAC 輸入使用有版本與用途標記的 canonical tuple，不用未定義的字串串接。`scenario_id`、owner、round 皆從伺服端已驗證記錄取得。學生送出的 generation 或 VMID 不可作選取依據。

stored random 也不能省掉 round/state 表；如果仍要支援「講師顯示旗標」，只存不可還原的比對值不夠。這是兩種方式的功能取捨，沒有必要為本次功能自行設計新的密碼演算法。

## 4. 問題 3：fallback placement 是否合理？

**可以有自動的教學 capture objective；不能把它描述成來源的敏感資料位置或完整攻擊成功。** 沒有敏感資料證據時不必完全禁止自動旗標，但應新增獨立的 `capture_artifact` 類型，明寫「系統為練習放置的檔案」。若沒有支援且可取得的宿主，就保持 `flag_placement=null` 並說明能力缺口，不為達成自動化硬補漏洞或開網路。

「最後 deployable action target」本身不足以定義位置：

- actions 可分支、平行、沒有 target 或指向外部 C2；陣列最後一項不能代表因果終點。planner 只允許 confirmed dependency 增加跨主機路徑，不用 temporal order 開連線（`apps/api/app/planner/topology.py:601–603`）；新選取規則應同樣尊重它。
- 以**本次生成且實際部署**的 service/component 清單判斷能力，排除 attacker、gateway、listener、`deployable=false`、不部署與 VM blocker。不要只看 IR 有 target 或 profile 的 OS 名稱。IaC 已可略過不部署主機/連線（`apps/api/app/iac/generator.py:525–534,747–760`）。
- `_pii_signal` 是全 scenario signal，不提供每一份資料的精確宿主（`apps/api/app/planner/topology.py:713–720`）；`_auth_signal` 也不保證 identity DB 存在（`:887–895`）。有 PII 又有 auth 時須明定優先級與指定 objective，不能任選表。
- 「有連線」不等於「可外洩」。composer 的 `reachable` 只是 BFS（`apps/api/app/planner/topology.py:758–770,872–883`）；app wiring 僅對 catalogue `wiring` 規則設定環境，不會為每個服務建立資料查詢或漏洞（`apps/api/app/iac/generator.py:802–825`）。無害 demo 只提供 `/health`、`/demo`，不會因寫入檔案就新增下載入口（`infra/templates/demo-app/server.py:8–21`）。

應分開紀錄 `placement_verified`（管理通道讀回）與 `acquisition_verified`（在核准的學員視角，實際取得）。後者沒跑就標未驗證；不要求平台自動突破任何服務，也不可將 planted 併成 PoC PASS、資料外洩或 chain objective reached。現有 runner 的 PASS 有獨立 pin/verifier 守門（`apps/api/app/poc/runner/runner.py:295–319,359–365`），應保留。

若保持「學生不顯示位置」的要求，需新增學生專用 objective 描述：現有 PII objective 的 description 已含 host id（`apps/api/app/planner/topology.py:881`），不能原樣拿來當不洩露位置的簡介。

## 5. 問題 4：核准、隔離、ownership 與資訊安全

### 5.1 新增 placement 目前不會自動增加版本或作廢核准

**直接加入 `flag_placement`，目前既不會自動 bump `ir_version`，也不會使既有 approval digest 失效。**

- `connections_digest` 只雜湊連線的 from/to/port/protocol，不含 objective、host profile 或 flag placement：`apps/api/app/planner/topology.py:17–28`。
- approval check 比對版本欄位及上述 digest：`apps/api/app/planner/approval.py:65–95`。
- `store.update` 預設不 bump；只有呼叫者傳 `bump_version=True` 才更新版本：`apps/api/app/store.py:92–111`。planning update 預設也不 bump（`apps/api/app/routers/planning.py:43–48`）。重跑 topology 是重建 plan，屬另一個路徑，不能拿它證明原地補欄位安全。
- `scenario-ir.schema.json:447–448` 僅引用 **environment-plan schema**；目前後者甚至沒有 objectives 定義，且容許未知欄位（`packages/contracts/schemas/environment-plan.schema.json:6–8,90–104`）。提案只列改 scenario-ir schema 不足。TS 的 `EnvironmentPlan` 也沒有 objectives：`packages/contracts/src/types.ts:185–191`。

建議：placement 在**核准前**隨 topology 產生，列入獨立的 `placement_digest` 或 versioned plan digest，核准一併綁定。舊 plan 的首次補 placement 必須重核准；placement 的 host/profile/path/table/column 或新增可寫 mount 改變，都使相關核准失效，依本 repo 的既有 image override 先例（`apps/api/app/routers/planning.py:243–250`）。純執行期的 planted/failed、timestamp/round 不回寫 IR，不 bump IR。live lab 持續綁已部署版本，不因當前可編輯 plan 改變而改種另一台或改評分。

現有部署路由的 test approval 與 topology gate 必須保留（`apps/api/app/routers/deploy.py:53–75`）。**但不要假設學員入口已走相同 gate**：`provisioning._compose_for` 只做 inventory blockers 與 get_generated（`apps/api/app/provisioning.py:315–324`），而 get_generated 驗證 Compose/plan 一致，沒有呼叫 topology approval（`apps/api/app/iac/generator.py:1171–1191`）。種旗共用入口應檢查相同的核准版本/placement 契約，不可複製這個缺口。

### 5.2 「與 probes 共用 guarded exec」說法必須改精確

普通 `exec_in_service` / `guest_exec` 和 PoC runner 不是同一組完整保障。PoC 另有固定 payload/verifier、target container labels、隔離網路檢查、generation pin，以及可取消的 durable operation fence（`apps/api/app/poc/runner/guard.py:45–73,96–130`、`apps/api/app/poc/runner/runner.py:152–175,295–319`、`apps/api/app/deploy/manager.py:427–456`）。新 planter 可共用底層 ownership/isolation，不能宣稱只呼叫 helper 就繼承了全部保障。

具體要求：

1. 固定 backend、lab id、server-owned owner、VMID、host role、reservation generation、creation/lab nonce、Compose/placement digest 與 service/container 身分。Kali 已有雙 nonce/role 檢查可沿用（`apps/api/app/deploy/backends/proxmox.py:1829–1847`）；每次寫入與讀回都必須對同一代 lab。
2. 在同一個可恢復 operation 中完成 write/readback，對 down/reset/redeploy 設生命週期 fence。public `guest_exec` 每呼叫一次各取得 placement lock（`apps/api/app/deploy/backends/proxmox.py:2674–2686`），兩次分開呼叫不會自動保障中間不被 reset。up 內本來就持鎖（`:710–717`），不能在其中再呼叫會另開 DB lock 的 public helper；應在 up 返回後以明確 context 進新 operation，或使用傳入同一 reservation transaction 的內部實作。
3. 普通 QGA exec 超時只拋錯，沒有在該函式 kill/join guest process（`apps/api/app/deploy/backends/proxmox.py:3054–3062`）。timeout 是結果未知，未必沒寫入。不得當作已確定清理；需要可恢復/有界的工作、idempotent upsert，且在確認前不將該 round 標 planted 或釋出其執行 fence。
4. 保留 PVE pool/tags/description、保護清單與 worker range（`apps/api/app/deploy/backends/proxmox.py:2565–2580`）、kali 雙 VM nonce、全節點出口掃描（`:1620–1629,1935–1951`）。不為種旗拓寬 file-write/netplan 白名單、接管理 LAN、接第二 NIC，或改範本/既有 VM。旗標只需 VM 內控制通道，不需新的網路權限。
5. 目標檔案系統是學生可影響的：固定目錄與 basename、拒絕 traversal/symlink、限定檔案大小、原子更新及驗證 owner/mode。shell/SQL 命令固定，plan 只選 profile。讀回須檢查 exit code、精確內容、不接受 substring、輸出截斷或錯誤訊息中的 token；還要確認 DB commit 後的新查詢能讀到值，不能只 echo 輸入。

### 5.3 旗標不外洩的契約還不完整

- **不要誤報現有 PVE journal 會原樣存命令。** 它已將 command/content/input-data 記錄成雜湊與長度（`apps/api/app/deploy/pve_client.py:69–96`），exec-status output 也只存雜湊/長度（`:859–871`）。應沿用並加旗標回歸測試。
- 但 `_guest_exec` 回傳的 stdout/stderr 仍是資料；目前 regex 不會自動隱去 `CR{...}`（`apps/api/app/deploy/pve_client.py:19–20,58–66`、`apps/api/app/deploy/backends/proxmox.py:3057–3060`）。manager 的 record 直接 JSON 序列化 details（`apps/api/app/deploy/manager.py:66–76`），provisioning 也會保存 outcome（`apps/api/app/provisioning.py:725–727`）。planter 必須只回傳 sanitised code/state/verification metadata，不能把讀回值、argv、SQL、原始錯誤寫進 outcome/records/progress；避免在 exception 中包含 flag。
- 即使不存 expected，**目前正確的 submitted flag 仍會明文進 auth DB**（`apps/api/app/store_auth.py:381–382`）。應明確訂定 planted submission 的保留策略，例如只留 digest/長度與正誤，既有 typed/marker 相容性另處理。不能只改 expected 儲存就宣稱資料庫沒有旗標。
- 講師 reveal 必須是 authenticated instructor-only、依 server-side lab 選取、`Cache-Control: no-store`、不進 access/error/event body log；稽核只記 actor/subject/round/時間/結果，不記 value。不能掛在現有未帶 role dependency 的 deploy/status/records 路由。那些路由及 topology GET 本身不做 instructor role gate：`apps/api/app/routers/deploy.py:93–96,127–130`、`apps/api/app/routers/planning.py:126–137`；main 的全域守門只有來源 IP，不等於帳戶授權（`apps/api/app/main.py:23–35`）。
- 若「學生不知道精確位置」是存取規則，而非只是一種 UI 呈現，必須對讀 plan/metadata 做 role-filtered projection；前端不顯示無法阻止學生直接讀現有 topology API。新欄位也不可無差別出現在 export 的 runtime evidence/log。
- 每人不同 flag 只能防「直接拿別人的字串來交」。Kali 模式並未提供跨學員防火牆隔離；核准範圍明確是互信/一次一人（`docs/approved-scope.md` 的 Kali 靶場模式）。不要宣稱種旗能補足跨學員隔離或完全防作弊，也不要為本功能偷偷增加網路規則。

## 6. 問題 5：一旗還是 staged flags？

建議第一版**每個 lab round 一個明確的 scoring objective**。plan 可保留其他教學 objectives，但需有唯一 `scoring_objective_id`，不能每個 objective 都放同一 flag 卻宣稱學生完成所有步驟。

原因是目前 API 只接 value/scenario_id（`apps/api/app/routers/exercises.py:43–45,211–224`），storage、rate limit、solved 都以 student+scenario 計算（`apps/api/app/store_auth.py:342–382`）。user/root 分段需新 objective id、逐段權限/分數/先決條件/進度契約，這是產品範圍決定，應由 Lead 詢問產品負責人；本次不應暗中加入。即使未來做 staged flags，也不能用讀回或收旗代替現有 chain 的行為證據。

## 7. 問題 6：測試缺項與 Lead 必跑的 PVE 驗收

### 7.1 單元與 fake backend 測試

可延伸的現有測試位置：`apps/api/app/planner/test_composition.py:44,87,143,154,166,181,207`、`tests/unit/test_exercises.py:66,83,101,111,127,173,288,331`、`tests/unit/test_student_labs.py:173,326,393,405,461`、`apps/api/app/test_kali_student_lab.py:103,120,128,182`、`apps/api/app/deploy/backends/test_kali_lab.py:325,394,403,483,502`、`apps/api/app/deploy/backends/test_probe_operations.py:249,345`。這些是可沿用的測試基礎，**本次沒有重跑，也不是新功能已被覆蓋**。

| 測試面向 | 必備案例與斷言 |
| --- | --- |
| planner / honesty | analysis plan 不產生；PII 必須有 verified quote/user basis；無可部署 app、不部署 host、VM、未確認 dependency 不憑空繞過。PII 重用現有 PostgreSQL/MySQL/MariaDB；有 auth 但無 identity DB、auth+PII、有既有 AD、無敏感證據 fallback、分支終點均有明確結果。placement 一律 composed，保留 rationale/evidence_refs/資料來源與教學目的區分。 |
| schema / approval | 正確 schema 在 environment-plan；kind-specific oneOf、required/enum/size、host/service/table/path/profile cross-check、null+reason。placement 改動使核准失效；runtime state 不改 IR。舊 plan、舊 exercise/auth DB migration 不將 placeholder 當正確答案；生成 bundle 僅有 placement/placeholder。 |
| 導出與比對的正確性 | 用固定測試 key/round 驗證已知輸入及重啟後一致，兩位學生與新 round 不相同；owner/key_id/objective/round 不由 caller 指定。reset 同 round、stop/start 新 round、舊 key 仍可處理舊 round、key 缺失不默默重建。只驗功能與標準 library 使用，不自行設計密碼元件。 |
| transport routing / 防寫錯 lab | 同 scenario 兩個學員加講師 worker；manager 查最新 scenario record 不能被拿來當學生 context。Kali 指向 Target 的 role/VMID/generation/nonce，學生 terminal 仍只能 Kali。沒有 active reservation、換代/VMID reuse、錯 nonce、隔離掃描未知或 failed、backend conflict、protected/template VMID 時，在任何 write 前拒絕。local D6 不放寬。 |
| DB / file adapters | 各宣稱支援的實際 DB client 介面、database/user、row schema與欄位長度；重試只留一列、不破壞假資料；write failure、rollback/commit failure、讀回不相同/有 stderr/truncated 都不 planted。read_only root、UID/permissions、missing tool、symlink/traversal、檔案已有/缺失與 profile 不支援有明確結果。 |
| lifecycle / race | up 已健康但 active metadata 尚未寫入；already-running 重入；write 後 API crash、read 後落盤失敗、timeout 程序仍可能存活、取消/stop/reset 穿插、重啟恢復與重試。planted 要綁同代 lab；未完成/unknown 的 operation 不得被 down/redeploy 忽略。DB tmpfs 在容器/VM restart 後不能沿用舊 planted。 |
| scoring / 自動建題 | 新 exercise definition 不需先有人成功部署才能指派；學生只可交自己的 assigned exercise/current permitted round。自己的未種成功 lab，即使另一人 planted 也不得得分；舊 generation、他人旗標、講師旗標不算。來源手動切換不被下一次學生 up 覆蓋。保留 constant-time compare、原有輸入限制、rate limit、attempt/solved 歷史與 explicit progress reset 行為。 |
| no-secret / roles / UI | 正常與所有錯誤/timeout 路徑的 IR、Compose、env、export ZIP、PVE request journal、deployment/lab/audit records、API errors/progress 均無真實旗標/master key。學生簡介與 plan projection 不給應隱藏的位置；reveal 未登入/學生/錯 owner 被拒，成功僅稽核 metadata且不快取。繁中/英文完整 locale、360/430px 與桌面檢查 planned/planting/planted/failed/unsupported/unknown 等狀態。 |

### 7.2 PVE 真機驗收（由 Lead 在實作後執行，本次未執行）

1. 使用新建、帶我方 ownership 的 disposable lab；先通過既有 quota、容量、pool、nonce、全節點出口與 isolation preflight，不碰受保護 VM/範本、不改 bridge/ACL。容量不夠就依序測，不為本功能擴權或停別人的 VM。
2. **一般 worker 路徑**：從實際使用的講師/學員入口啟動一個有 PII objective 的案例，證明正確 worker/container/table 寫入並讀回；再測目前自稱支援的其他 DB 引擎。記錄 stage/round/placement/驗證結果，證據去除旗標。不能只拿 mock 回應當真機成功。
3. **Kali 路徑**：以學員登入實際 provisioning 建雙 VM。確認種在 Target 容器，不在 Kali、API host 或其他人的 VM；從 Kali 依核准的實際練習路徑取得旗標並提交。管理 QGA 可讀回但 Kali 無法取得時，分開回報「種旗已驗證、取得路徑未通」，不得宣稱可玩的完整練習或 exfiltration PASS。PII store 保持原有內部拓樸，不為驗收直接公開 DB。
4. 兩個學生同 scenario（不足容量可先後測）：自己的旗標可交、彼此的與講師的不可交；新 lab 舊旗不可交；舊 round 的成績行為符合契約。保留原 rate limit/assignment/revocation/role gates。這只驗證評分隔離，不宣稱跨學員網路隔離。
5. **復原**：一般 worker 真正 snapshot reset、容器 restart、VM reboot 後，以同 round 重種/讀回與學生視角提交確認；stop/start 則驗新 round。Kali 先明確驗證 reset unsupported 的誠實呈現，不能呼叫通用 worker reset 冒稱成功；若另核准實作 Kali reset，再驗雙 VM/nonce/資料與隔離完整性。
6. 在 disposable fixture 上讓種旗步驟遇到受控的工具/權限/讀回失敗；lab 是否仍 running 與 flag_state 是否 failed/unknown、scoring 是否停用須一致。新故障不可放寬 isolation。檢查 deployment records、API 回應、export/logs 無旗標，最後僅清理這次新建資源，證實雙 VM/容器消失且 reservation/subnet 正確釋放。

## 8. 建議直接修改提案的內容

建議 Lead 討論後將第 3 節改成以下可實作的順序；本次只提案，沒有開發：

1. **先有可指派的 exercise definition，再有每 lab 的種旗結果。** 已核准的教學 plan 定義唯一 scoring objective、placement profile、來源/教學標示與 digest；自動建立/補齊 exercise definition 可在此時做，尚未種旗時標 planned，不宣稱 planted。原提案「至少一處 planted 才建立 exercise」會卡住現有 assign route 先要求 exercise 存在的流程（`apps/api/app/routers/exercises.py:124–127`）。不要依賴隱藏的舊 `/auth/assign` 繞路才能啟動第一次練習。
2. **分三種資料。** plan 只存 composed placement/basis；exercise 存 source/policy/metadata；runtime 表以 lab/round/objective 存 placement digest、VM/container generation、operation/state/驗證時間與 sanitised error。新增 planted source 所需 migration：目前 `flag NOT NULL` 且 `FLAG_SOURCES=(value,marker)`（`apps/api/app/store_auth.py:60–64,261–262`），不能直接把 None 或 export placeholder 塞入現有欄位。學生一人的成功不能把全班 lab 都標 planted。
3. **限定 placement profile。** 第一版只承諾經驗證的 container file / synthetic DB adapters；每個 profile 固定 kind、image family、db/table/column 或檔案目錄、uid/mode、初始化方式與 reset 策略。Windows/unsupported 維持 null+reason。schema 同步更新 environment-plan 與 TS/API；補原提案 schema 清單漏掉的 evidence_refs/basis。新 mount/資料 schema 在核准前生成。
4. **建立共用 `plant_and_verify(lab_context, approved_placement)` 服務。** manager 和 provisioning 都呼叫；在 up 已完成、active reservation/ownership/isolation 已核對後，於 handing-out ready 之前執行。以 explicit context 操作本次 worker/Target，不依 scenario 最新 up 紀錄找目標；寫入讀回具 fencing、idempotency、崩潰恢復。不要把內部 Target exec 做成學生通用功能。
5. **round 與 key 契約固定。** 如本報告第 3 節；scoring 只接受此學生已成功種旗、已綁定的 round。初次建立、手動 typed/marker 轉換、重新部署與重設進度各有獨立規則。已有 typed/marker 的講師決定不被 auto upsert 偷換。
6. **stage 與 availability 分開。** 有 `planned / planting / planted / failed / unsupported / unknown` 等可追蹤狀態；僅精確讀回且保存成功才 planted。lab running 不等於 exercise 可評分；部分/全部失敗不得因另一 objective 成功而含糊通過。再次啟動/重設時先使舊驗證失效。種旗結果不影響 PoC verifier 的 PASS/FAIL。
7. **補真實進度通道與讀取介面。** 現有 backend manager 是同步回傳/落紀錄（`apps/api/app/deploy/manager.py:875,962–979`）；前端每 5 秒輪詢 status/health，records 另載入（`apps/web/src/pages/DeployPage.tsx:13,174–191`）。沒有可直接「加一個名稱」就取得的 deploy stage event 契約。定義 operation id、持久進度、輪詢/事件讀取與 provisioning 的 stage view；不要只在 PoC progress 中混入種旗或只在完成後補一筆紀錄冒稱 live stage。
8. **最後才顯示與評分。** 講師看每位學員的 lab 狀態與 placement，學生看不含精確位置的 objective/status；reveal 有 role gate/no-store/不含 value 的 audit。狀態錯誤為清楚的繁中/英文 locale；把 unsupported、未跑取得測試與真正 failed 分開。

需交 Lead/產品負責人決定的產品項目只有：新 lab 是否開新評分回合、無敏感證據時是否採教學 capture objective，以及未來是否另做 staged flags/Kali reset。其餘 backend routing、schema、秘密處理、fencing 與 readback 是達成目前功能的工程必要條件。

## 9. 本次實際驗證紀錄

執行方式：`PYTHONDONTWRITEBYTECODE=1 python3 -B -`，以 stdin 執行，不建立 script/cache/evidence 檔。從現有檔案以 AST 取出相關函式，在記憶體傳入 fixture；synthetic SQL 僅用 SQLite `:memory:`。沒有 import/啟動 app，沒有讀取 live data DB、環境憑證或連線 VM。

| 檢查 | 實際結果 |
| --- | --- |
| 現行 `topology_approval_state` + `connections_digest`：已核准的 v1 plan 原地新增 objective.flag_placement | `deployable` 仍為 true。確認新欄位不自動作廢核准。 |
| 現行 environment-plan JSON Schema：放入不存在的 host、未知 kind、非字串 path | Draft7Validator 回傳零 errors。確認目前沒有 placement 型別/參照驗證。 |
| 執行現有兩份 SEED_SQL，查表列數與欄位 | `customer_records`、`app_accounts` 各 25 列，均無 flag 欄位。此檢查不代表 PostgreSQL/MySQL/MariaDB 真機通過。 |
| 取出現行 `_training_reset_gate`，傳入 kali-lab metadata | 拋 `worker carries an unknown deploy mode`。未呼叫任何 backend/client。 |
| 取出 `_path_between`，只給 attacker→web→store 的 connection fixture | 回傳完整 path。沒有執行任何服務、漏洞或資料存取。 |

上述五項最終皆通過預期斷言，驗證的是**現況限制**，不是自動種旗功能。第一次空白 harness 嘗試因 `__future__` import 順序出現 SyntaxError，修正 stdin harness 後才執行上述五項，沒有修改程式檔。完整產品測試、UI 兩語/RWD、Docker/PVE/Windows 與學生實際取得旗標：**本次均未執行**。
