# Windows target 獨立安全／程式審查

- 日期：2026-12-30；審查者：獨立 QA（Codex）。
- 分支：`agent/windows-target`；HEAD：`fc301931baec93883304d1eaa1ac27647365992d`。
- 比較基準：`git diff main...HEAD`，main 為 `26ba3ec0d6214e7bf53557a1654e2298d3ed5223`，共 17 個變更檔案。
- 已先讀根目錄 `AGENTS.md`。未修改產品程式、未啟動其他 agent、未執行 git add/commit，未讀取或修改研究目錄，未連線 PVE，未執行任何真實 Docker 操作。本次唯一新增的 repository 檔案是本報告。

## 判定

**NO-GO：fc30193 不適合直接進行部署／啟動的真機驗證。**

保護 VMID 的寫入防護仍有效；沒有發現可對 80000 或其他保護 VMID 執行設定、開關機、刪除的允許路徑。問題在其他安全邊界：隔離證據可能誤用 pending 設定、Windows teardown 可刪除 Kali VM、新路由沒有登入／角色守門。另有一個確定的真機部署阻礙：範本繼承的 vmbr0 NIC 沒有處理，測試 fake 卻事先將它移除。

可以繼續做離線修正與唯讀檢查。恢復真機部署驗證前的條件列於本報告末段；這不是對真機操作的授權。

## 發現（依嚴重程度排序）

### H1 — 高：running NIC 與 pending NIC 不一致時，隔離證據可錯誤通過

證據：

- `apps/api/app/deploy/backends/proxmox.py:1203` 的 `isolation_report()` 以 `_assert_owned()` 回傳的 config 驗證 NIC。
- `apps/api/app/deploy/backends/proxmox.py:2918` 讀取自身 VM `/config` 時沒有 `params={"current": 1}`。
- `apps/api/app/deploy/backends/proxmox.py:2317` 把上述 config 交給 `windows_nic_errors()`；`proxmox.py:2332` 隨後可回報 `isolated=True`。
- node census 確實使用 current config（`proxmox.py:1621`），但 Windows farm scan 只拒絕「有 vmbr991 且有第二張 NIC」的 guest（`proxmox.py:2145`–`2150`）。自身 VM 若目前只有 vmbr0 一張 NIC，這項 scan 不會拒絕它。
- `apps/api/app/deploy/pve_client.py:774` 也明確將 `current=1` 註解為讀取 running configuration、避免 pending edits。

重現：先以既有 WinFarm 建立 fake Windows VM，再只對該 VM 的 `GET /config?current=1` 回傳 vmbr0 NIC；不帶 current 的讀取仍回傳 vmbr991 NIC。未修改產品程式。實際結果：

```json
{"current_net0":"bridge=vmbr0","default_pending_net0":"bridge=vmbr991","isolated":true,"checked":true,"health_qga_reachable":true}
```

影響：運行中的 VM 可以仍連在管理橋，程式卻以待套用的安全設定證明隔離，並繼續 QGA health。這是隔離證據錯誤；本次沒有在真機建立該狀態，也沒有實測網路逃逸。應以自身 VM 的 current config 驗證實際 NIC，並檢查所有 current NIC，而非只靠全節點的出口節點掃描。

### H2 — 高：Windows down 沒有部署模式邊界，可刪除現存 Kali VM

證據：

- `apps/api/app/deploy/manager.py:1228`–`1235` 的 Windows down 未檢查 Windows host manifest 或 durable source type。
- `apps/api/app/deploy/backends/proxmox.py:2348`–`2358` 僅依 `(scenario_id, host_id)` 找 reservation，直接呼叫共用 `_down_locked()`。
- 共用 `_assert_owned()` 接受 worker、Kali、Windows identity（`proxmox.py:2923`–`2926`；`pve_client.py:42`–`51`），這適合共用清理函式，卻不能取代 Windows 入口的模式檢查。
- `_reap_lab_orphan()` 同樣只按 scenario/host 篩選（`proxmox.py:2005`–`2011`），因此無 reservation 時也需要相同邊界。

重現：使用既有 `test_kali_lab.lab` fixture 與 `up()` 建立完整的兩台 fake Kali lab，然後呼叫 `backend.down_windows_target(kali.SCN, host_id=kali.KALI_HOST)`。實際結果：

```json
{"ok":true,"state":"removed","kali_still_exists":false,"target_still_exists":true,"lab_rows_left":1,"reservation_hosts_left":["lab-s1-target"]}
```

影響：Windows 入口成功刪掉另一模式的攻擊 VM，留下仍在運行的 Target 與 lab record。這是可重現的 Kali 路徑回歸；沒有碰到保護 VMID。對分析 worker 也沒有 Windows 模式的拒絕條件。修正須涵蓋 active、partial recovery、orphan 三種路徑，保留「功能停用後仍可清理真正 Windows VM」的能力。

### H3 — 高：三個新路由沒有登入／角色驗證；CIDR 守門存在，但不足以限制講師操作

證據：

- `apps/api/app/routers/deploy.py:12` 的 router 沒有 auth dependency；新增的三個 handler 在 `deploy.py:131`、`:149`、`:161` 也沒有。
- `apps/api/app/main.py:53` 納入 router 時沒有補上 auth dependency。
- 現有 auth 能力位於 `apps/api/app/auth.py:36`–`44`；本路由沒有使用。
- 來源限制由 `apps/api/app/main.py:23`–`35` 套用。預設允許 loopback 與 `192.168.0.0/16`（`apps/api/app/config.py:16`–`19`）。

以真正 FastAPI app、in-process TestClient、fake manager 測試；未提供 Authorization。up 的 topology approval 函式被 stub 成「已核准」，因此這項測試沒有繞過或否定 topology gate。結果：

```json
{"no_auth_up_down_health_statuses":[200,200,200],"up_without_explicit_approval":400,"outside_cidr_status":403}
```

允許網段內任何未登入呼叫者，都能操作已核准情境的 up/down，或取得 health。`test_approved=true` 是呼叫者可自行填入的欄位，不是身分驗證。down 不要求新的 topology approval，有利於清理，不應將這點本身當作漏洞。

這延續既有 `/api/deploy` 的未驗證設計，並擴大到新 Windows 功能；不是聲稱本提交移除了舊 auth。真機驗證前須加上角色／情境權限守門，或使用經核實、只有操作者可存取且會攔截所有其他流量的外部控制，不能把 CIDR 等同角色權限。

### M1 — 中：真實 clone 繼承 net0 時部署必定被拒絕；現有 fake 隱藏了這項阻礙

證據：

- fake 的範本明確含 `net0=e1000,bridge=vmbr0`（`apps/api/app/deploy/backends/test_windows_target.py:48`–`51`）。
- 但 fake clone 在 `test_windows_target.py:104` 排除了 `net0`，沒有模擬 NIC 繼承。
- 產品 `configure_windows_nic()` 在 `apps/api/app/deploy/pve_client.py:555`–`557` 遇到任何既有 NIC 即拒絕；沒有受控替換繼承 NIC 的流程。
- `apps/api/app/deploy/backends/proxmox.py:2285` 呼叫上述函式，之後才 read-back；成功返回 `_create_windows_vm()` 才會在 `proxmox.py:2225` start。

重現：只讓 fake clone 保留範本的 net0，其餘沿用既有 WinFarm 與真實 request guard。結果：

```json
{"ok":false,"error":"windows VM already has a NIC","start_calls":0,"cleanup_ok":true,"workers":[],"reservations":0}
```

因此目前普通 up 路徑**沒有把繼承 vmbr0 NIC 的 clone 啟動**，而是在 NIC 設定前拒絕並清理。但它也無法完成指定真實範本的部署。修正應只處理精確擁有的、已停止 clone，不得修改範本 80000；fake 必須保留繼承 NIC，再驗證 e1000/vmbr991 read-back 發生於 start 之前。

### M2 — 中：manifest 宣稱可部署任意正整數 template/spec，實際卻一律用 80000／4 CPU／4096 MiB

證據：

- `apps/api/app/iac/generator.py:549`–`557` 接受任何正整數 template VMID；`:565`–`568` 對 CPU/memory/disk 只要求正整數。
- `generator.py:582`–`585` 將其稱為 approved template，並標為 deployable。
- `apps/api/app/deploy/manager.py:1209`–`1214` 只檢查 host 存在，沒有比對／傳入 guest spec。
- 實際設定則固定 80000、4 CPU、4096 MiB（`apps/api/app/deploy/backends/pve_access.py:1054`–`1057`、`:1080`–`1083`；`proxmox.py:2259`、`:2279`–`2281`）。

重現：修改既有 `WINDOWS_PLAN` 的 guest 為 template 80001、Windows 11、1 CPU／1024 MiB／1 GiB。`inspect_plan()` 回報整體與該 VM 都 deployable，reason 聲稱是 approved template 80001。把這份 report 交給真正 manager 與 WinFarm backend，結果：

```json
{"up_ok":true,"clone_source":"/api2/json/nodes/pve4-bbf/qemu/80000/clone","cpu":4,"memory_mib":4096}
```

沒有複製／改動保護 VM 80001；80000 的傳輸守門未失效。問題是核准的計畫與實際部署不相符，OS/version/spec 會被靜默替換。應在生成與 up 同時拒絕不相符 spec；磁碟也必須如實描述實際範本規格，不能只驗證一個未使用的數值。

### M3 — 中：Windows planner 將非 readiness 的攻擊行為標為 reproducible

證據：`apps/api/app/planner/reproducibility.py:47`–`60` 只要有 Windows catalogue VM，且不符合六個 technique prefix／少數英文詞，就把整個 action 標為 `reproducible`；這不是限定可用 readiness/identity check 的正向清單。該段也沒排除 `lab_enabled=False` 或 placement conflict。

實測以下輸入均回傳 `reproducible`：

- `在 Windows 利用漏洞取得系統權限`（沒有 technique ID）。
- `Dump Windows LSASS credentials`，technique `T1003.001`。
- `Windows CVE-2024-0001 RCE`（合成的 parser 測試字串，不代表真實 CVE）。
- `Read Windows OS version`，但對應 service 為 `lab_enabled=False`。

這是規劃能力的誤報，**不是已觀察到的 exploit 成功**。英文理由雖有 OS-only 附註，但 action 級狀態仍錯誤；應只對確實有 mapping 的 OS readiness/identity 行為給這個判定。

### L1 — 低：readiness 的非零 exit code 沒有擋住 up，validator 又把 running 說成 QGA reachable

證據：

- `apps/api/app/deploy/backends/proxmox.py:2296`–`2297` 只看 `_guest_exec()` 有沒有拋例外，未檢查 `exitcode`。
- `proxmox.py:2421` 的 health 卻以 `exitcode == 0` 決定 `qga_reachable`。
- `apps/api/app/validator/runner.py:567`–`568` 只憑 `vm-running=PASS` 就寫出 `guest agent reachable`；`:632`–`635` 的 identity PASS 也未要求 hostname check PASS。

將 fake 的 readiness 命令設成 exitcode=1，實際得到 `up_ok=true, up_state=running`，隨後 health 是 `qga_reachable=false`、`qga-reachable=FAIL`。這是 readiness 與描述不一致，沒有轉成攻擊成功。

## 六項指定重點的完整結論

### 1. Protected VMID 與 clone guard

- `PROTECTED_VMIDS` 完整包含 501、2001、2002、3001–3004、80000、80001（`pve_client.py:15`）。
- 唯一 80000 例外是精確 `POST /qemu/80000/clone`，須已附上驗證成功的 Windows settings；限定欄位、pool=cr-range、full=0、provisional name、worker target（`pve_client.py:263`–`280`）。
- 其他 write 最終經 `pve_client.py:296`–`324` 檢查；training/Kali/Windows 的前置例外各自也限縮到我方 VMID，沒有可對保護 VMID short-circuit 的匹配。
- 實際 worker 範圍更窄：900100–900999（`pve_client.py:947`–`950`、`proxmox.py:2897`–`2909`）。900000／900001／900002 保留給既有用途，不是新 clone 目的地。
- 額外對全部九個 protected VMID 測試 PUT config、DELETE、start、shutdown、stop、agent exec，加十種無效 clone target，共 **64 個請求皆被 guard 拒絕，0 次 transport**。既有測試另涵蓋未啟用 Windows、full=1、錯 pool/name。
- 沒有找到一般 analysis/Kali 程式分支會選用 80000；底層例外的權限來源是 client 上驗證成功的 Windows settings，不是使用者提供的 VMID。

### 2. NIC、read-back、啟動與隔離

- 對沒有 NIC 的 clone，NIC+agent 寫入固定為 `e1000,bridge=vmbr991,firewall=1`、agent=1（`pve_client.py:558`–`564`、`:814`–`832`）。
- `windows_nic_errors()` 確實拒絕 vmbr0、第二 NIC、錯 model、缺 firewall、無有效 MAC、額外 net0 options 與 ipconfig DHCP/gateway（`pve_access.py:1096`–`1118`）。
- read-back 在 start 之前（`proxmox.py:2287`–`2290` → `:2225`），但只有 NIC 不繼承的 fake 能走通。真實範本情況見 M1；運行中 current 證據缺口見 H1。
- 一般 up 沒有找到「繼承 vmbr0 但仍繼續 start」的分支。底層 `request_owned()` 僅證明 ownership，沒有獨立的 NIC start gate（`pve_client.py:453`–`466`）；安全性依賴上層 create/read-back 與沒有外部設定競態，不能把這個底層方法當成 NIC 防護。
- Windows farm scan 與 Kali 共用 `_node_guests()`，包含池外 QEMU/LXC 與 propagated VM.Audit 完整性檢查（`proxmox.py:1603`–`1629`）。
- Windows 沒有沿用 Kali 的 guest route／IPv6 驗證；`proxmox.py:2304`–`2306` 明確省略 guest-side route proof。既有核准隔離依據包含 guest 關 IPv6（`docs/approved-scope.md:48`）。本次不能從 PVE bridge 設定欄位證明 host runtime IPv6/link-local 或 Windows guest IPv6 狀態。這是**尚未驗證的條件**，不是本次實測到能連 host；真機條件不可省略它。

### 3. Ownership、reservation、容量與清理

- 沒有另建無鎖的 Windows 配額系統：Windows 使用相同 `_placement_lock()` SQLite exclusive lock、reservation table、owner token、generation ID（`proxmox.py:90`–`163`、`:2188`）。
- clone 前就持久化 12 字元 nonce、source、recovery identity、delete_intent，UPID 回來再持久化（`proxmox.py:2250`–`2268`）。provisional clone 在 live 模式會檢查 pool、精確 nonce name 與繼承 source fingerprint（`pve_client.py:613`–`615`、`:637`–`665`）。Windows fingerprint 是 tags/description 的 SHA-256（`:751`–`756`），不是磁碟內容雜湊。
- 相同 preflight 統計 pool 已配置 memory，包含 Linux template 及 Windows worker；檢查 node reserve、pool budget、storage、五台上限（`proxmox.py:623`–`663`、`:2197`–`2213`）。Windows 追加 4096 MiB gate（`:2170`–`2172`），沒有找到繞過 pool-memory gate 的正常路徑。
- down 共用 nonce 比對、active probe 防護、強制有界 shutdown、exact qmdestroy UPID 與 free-VMID 證據（`proxmox.py:2829`–`2857`、`:2884`–`2890`、`:2929`–`2964`）。Windows 並有 node-wide final census（`:2370`–`2383`；`:2021`–`2055`）。本次沒有重現「VM 還存在卻釋放它的 reservation」；H2 是模式邊界問題，不是 nonce 被移除。
- 額外故障探針：

| 模擬事件 | 實際結果 |
| --- | --- |
| clone 已建立，但回應遺失、UPID 未持久化 | up failed；cleanup false；VM 900100 保留且未 start；reservation 維持 clone_requested |
| delete 被拒絕 | down false；VM 保留；reservation 維持 deleting、delete_intent=pending |
| 新 backend instance，Windows enabled=false | 真正 Windows VM 仍可成功 down，VM 與 reservation 都消失 |
| 繼承 vmbr0 NIC 導致 create 失敗 | start 0 次；清理成功；VM 與 reservation 都消失 |

未知 UPID／delete intent 會保留資源並要求人工 reconciliation；因此「所有 crash 都自動清乾淨」不成立，但其保守行為有保留 reservation，沒有把洩漏隱藏成成功。真正的程序斷電／kill -9 沒有執行，上表是 fake transport/instance 故障模擬。

### 4. 路由核准、角色、來源與 host input

- up 有 `test_approved is True` 與現行 topology approval gate（`routers/deploy.py:134`–`141`）；manager 還會從 generated report 核對 host（`manager.py:1209`–`1211`）。
- `_windows_vm_hosts()` 透過 `get_generated()`，會重新檢查 inventory blockers/current plan，不能只靠舊 report.json 直接過關（`generator.py:1206`–`1218`）。
- role/CIDR 結果見 H3；down 的 host/type 邊界缺口見 H2。
- host_id 未在 FastAPI 宣告 regex，但真實 backend 的 up/down/health 最終都用 `_safe_id()`：`[a-z0-9][a-z0-9_-]{0,47}`（`proxmox.py:34`、`:56`–`59`、`:2193`、`:2341`、`:2445`）。PVE path 的 VMID 從 reservation 解析，不從 host_id 拼接。沒有發現 host path injection；錯誤 host 在 down 常呈現 503、health 呈現 unavailable，並非一致的 422。

### 5. 成功宣稱的誠實性

- QGA health 僅執行 `cmd.exe /c exit 0`、`ver`、`hostname`，並有明確 OS readiness-only note（`proxmox.py:2391`–`2439`）。未加入 Windows exploit、AD 或 Horizon 執行器。
- AD/Horizon 的明示文字仍先被分類為 needs_vm/not_reproducible（`reproducibility.py:35`–`40`），但 Windows 其他行為有 M3 的規劃能力誤報。
- validator 對 Windows attack probe 仍為 NOT_TESTED（`runner.py:861`–`863`）。action reproduced 要有 action-specific attack probe（`:972`–`1008`），QGA service_up/os_identity 不會直接進入 reproduced 清單。沒有找到將 QGA health 當 exploit／AD／Horizon 成功的新資料流。
- readiness/identity 描述的局部誤報見 L1。這不等同整條攻擊鏈已重現。

### 6. 回歸與 669-test 宣稱

環境為 Python 3.12.3，使用 repository 既有 venv。實際執行一次：

```sh
PYTHONDONTWRITEBYTECODE=1 \
CR_DATA_DIR=/tmp/windows-target-review-data \
CR_PVE_MODE=probe CR_PVE_LIVE_ENABLED=false CR_LAB_SWEEPER=false \
PYTEST_ADDOPTS='-p no:cacheprovider --deselect=apps/api/app/deploy/test_local_compose_integration.py::LocalComposeIntegrationTests::test_two_container_up_status_validate_down --deselect=apps/api/app/deploy/test_local_compose_integration.py::HostIsolationIntegrationTests::test_container_on_generated_lab_network_cannot_reach_a_host_service' \
/home/tyc4d/cr-project/.venv/bin/python -m pytest apps/api -q
```

結果（exit code 0）：

```text
667 passed, 2 deselected, 2 warnings, 131 subtests passed in 29.03s
```

兩項被排除者會走真實 Docker integration（`test_local_compose_integration.py:24`–`35`、`:395`–`398`），為遵守本次禁止真實 Docker 操作而明確排除。其餘 local supervisor 測試只用測試自己建立的 fake Docker CLI 與 harmless sleep subprocess（`test_probe_supervisor.py:1`–`5`、`:106`–`134`）。未關閉沙盒，也未為測試接通 Docker/PVE。

因此本次確認 **667 項測試與 131 個 subtest 通過**，不能確認「669 項全部通過」；可確認同一 suite 有 669 項，另外兩項未跑。兩個 warning 都是既有 jsonschema.RefResolver deprecation。既有 worker/Kali 測試通過，但沒有涵蓋 H2 的跨模式入口、H1 的 current/pending 差異、M1 的 NIC 繼承，以及新增路由角色檢查。

除這次 pytest 外，上述各發現均以 stdin Python、既有 fixtures、臨時目錄和 in-memory fake/stub 單獨重現，未寫入測試檔或產品檔。

## 恢復真機驗證的明確條件

1. **先修安全邊界並以 fakes 回歸**：H1 自身 current NIC 證據、H2 全清理路徑的 Windows identity/source 邊界、H3 角色／情境權限或等效且經核實的存取控制。Kali lab 不得再被 Windows down 刪除任何一台。
2. **先修 M1 再啟動 clone**：fake 必須保留 template net0；在已停止、nonce/owner/source 正確的我方 clone 上處理繼承 NIC。精確 read-back 只有 e1000/net0/vmbr991/firewall=1/有效 MAC 才能 start，並加入 read-back 錯誤時 start=0 的測試；80000 永不修改。
3. **核准內容須與部署一致**：生成與 up 拒絕 M2 的不同 template/OS/spec；M3/L1 的輸出不得當作行為已重現或 QGA 已成功。
4. **真機先做唯讀 preflight**：確認範本 80000 身分與狀態、可用 worker VMID、共用絕對 reservation DB、沒有未解 reservation/probe、node/pool/storage 全部通過、全節點 VM.Audit census 完整、vmbr991 無 uplink/host 位址/出口 guest。token 權限、容量或證據不足就停止，不得動既有機器排除障礙。
5. **補足 Windows 的實際隔離依據**：核實 host bridge runtime IPv4/IPv6（含 link-local）及 Windows guest 的 NIC/route/IPv6 狀態；目前程式的 bridge config 與 QGA readiness 本身不構成這些證據。若需變更主機設定，交 Lead 依既有核准範圍處理。
6. **限一台受控 clone，確認清理**：第一次驗證只建立 900100–900999、cr-range、我方 nonce/tags/owner 的 linked clone；記錄 clone/start/delete UPID 與 read-back 順序。完成後必須 exact destroy task 成功、VMID free 與 node-wide census 都證明消失才報 removed；失敗就保留 reservation 並回報 uncertain。不得因清理困難碰觸任何保護 VMID。

以上條件尚未由本次審查達成；未宣稱已完成真機 Windows 部署、網路隔離或攻擊驗證。

## 複審 5e3bae5

日期：2026-12-30。審查範圍為 `git diff fc30193..5e3bae5`；本次 HEAD 是 `5e3bae5`，仍在原 worktree。原審查保留作為歷史紀錄，本節的判定適用於這次修訂。未修改產品程式、未啟動 agent、未執行 git add/commit、未連線真實 Docker/PVE；僅追加本檔。測試與故障注入都在 fake、in-process app 及 `/tmp` 進行。

### 複審判定：NO-GO（單台受控 live clone 亦先暫緩）

**H1、H3、M1、M2、L1 的原問題已關閉；H2、M3 部分關閉。** 原本一般 Kali reservation 可被 Windows down 刪除的路徑已擋住，但「Windows reservation 與現有 VM 的模式描述不一致」時，partial recovery 分支仍可刪除非 Windows identity 的 VM。這項破壞性清理邊界尚未一致，是本次 NO-GO 的主要原因。NIC helper 另有條件式 template identity 缺口（下列 N1）；M3 尚有混合行為的規劃誤報。未發現這些規劃文字轉成實際 exploit 成功。

### 七項原發現逐項檢查

| 原項目 | 結果 | 5e3bae5 的 file:line 證據與驗證 |
| --- | --- | --- |
| H1 current/pending NIC | **關閉** | `apps/api/app/deploy/backends/proxmox.py:2304`–`2323` 新函式讀取 `current=1`，兩份 config 各自驗證且比較所有 net/ipconfig fields；空值、第二 NIC、vmbr0 或 MAC 不一致都失敗。create 在 `:2299` 先執行，running isolation 在 `:2361` 再執行。`test_windows_target.py:395`–`415`、`:435`–`463` 驗證錯誤 current/read-back 不 start／不 exec，已隨全套測試通過。 |
| H2 Windows teardown 邊界 | **部分關閉** | `apps/api/app/deploy/backends/pve_access.py:1077`–`1090` 驗證 reservation 的兩份 durable metadata 都源自 80000；`proxmox.py:2407` 拒絕其他來源。active VM 另於 `:2415`–`2420` 驗證 live Windows identity。Windows 專用 orphan scan 在 `:2457`–`2475` 拒絕非 Windows identity。一般 Kali active/partial/orphan 的拒絕與雙模式共存測試位於 `test_windows_kali_boundary.py:62`–`134`，已通過。**仍漏掉來源為 Windows、但現有 VM identity 衝突的 partial branch**，詳下。 |
| H3 auth、角色、ID | **關閉** | `apps/api/app/routers/deploy.py:132` 建立 instructor dependency，up/down/health 分別在 `:148`、`:168`、`:182` 套用；`:135`–`144` 驗證兩個 ID 與 scenario 存在。up 仍保留 explicit test approval、current topology approval（`:152`–`159`）。`test_windows_routes.py:53`–`97` 實測未登入/無效 token=401、student=403、instructor=200、無 scenario=404、錯 host ID=422、未核准=400/409，全部通過。CIDR middleware `apps/api/app/main.py:23`–`35` 未變，仍在 router 之外執行。 |
| M1 繼承 vmbr0 NIC | **關閉** | `apps/api/app/deploy/pve_client.py:562`–`575` 現在先證明 Windows ownership、確認 status=stopped、拒絕 net0 以外的 NIC，才替換 clone 的 net0。fake 在 `test_windows_target.py:110`–`118` 已保留繼承 NIC。`:376`–`402` 的測試確認 clone→NIC write→current read-back→start 的順序；錯誤 read-back 時 start=0，並確認 template 不受寫入。 |
| M2 核准 spec 與部署不符 | **關閉（輸入／部署契約）** | `apps/api/app/deploy/backends/pve_access.py:1049`–`1067` 的 `WIN_GUEST_SPEC` 限定 Windows Server 2019、80000、4 vCPU、4096 MiB、32 GiB，嚴格檢查型別，拒絕 bool/string/其他數值。generator 在 `apps/api/app/iac/generator.py:561`–`567` 同時檢查 spec 與可部署的 catalogue entry；manager 在 `apps/api/app/deploy/manager.py:1226`–`1233` 重查並傳給 backend；backend 在 `proxmox.py:2192`–`2196` 再查。`test_windows_only_2019.py`、`test_windows_manager.py` 與 `test_windows_target.py:487`–`504` 的拒絕／接受測試均通過。真實 template 磁碟與 OS 身分仍須由唯讀盤點核實，見條件段。 |
| M3 Windows 行為能力誤報 | **部分關閉** | `apps/api/app/planner/reproducibility.py:57`–`61` 排除 disabled/conflict service；`:68`–`71` 拒絕任意 ATT&CK technique/tactic、增加中英文攻擊詞且要求 readiness 關鍵詞。原審查的中文 exploit、LSASS、CVE/RCE 例子均變成 needs_vm，相關新增測試通過。但 readiness 仍是 substring search，混合其他行為時可誤標整個 action，詳下。 |
| L1 readiness／identity 誤報 | **關閉** | `apps/api/app/deploy/backends/proxmox.py:2334`–`2337` 要求 readiness 的 exitcode 為真正的 int 0，非零即失敗；`:2533` 要求 identity 輸出非空。`apps/api/app/validator/runner.py:494`–`518` 分開 VM running 與 QGA answer，OS identity 要 QGA/version/hostname 三項 PASS 且有兩份 evidence。`test_windows_target.py:468`–`482`、`test_windows_routes.py:115`–`136` 已驗證並通過。 |

### 殘留 H2-R：partial recovery 只查 durable source，未拒絕現有 VM 的衝突模式

**高（需異常 metadata／恢復狀態；未證明一般 API 呼叫可自行製造此狀態）。** 新增的 live Windows identity 檢查只在 `held["state"] == "active"` 分支執行（`apps/api/app/deploy/backends/proxmox.py:2413`–`2422`）。其他狀態在 `:2426`–`2429` 直接進共用 `_recover_down_locked()`。

共用 recovery 在 `proxmox.py:2771`–`2772` 用一般 `_assert_owned()` 接受任何合法 worker/Kali/Windows identity；`:2811`–`2817` 比對 nonce 後進一般 `_down_locked()`。它沒有要求目前 description 的 `template/deploy_mode/lab_role` 與 Windows reservation 相符。一般 ownership 的跨模式接受本身是共用函式的設計，缺的是 Windows 入口在這個恢復分支的限制。

**實測程序**：先以 WinFarm 成功建立 Windows VM，保留原 Windows source/recovery metadata、creation nonce、owner、tags 與真實 fake clone UPID；將該 VM 的 description 改為合法 Kali identity（template=900001、deploy_mode=kali-lab、lab_role=attacker）。再分別把 reservation state 設為 active、clone_complete、cloning、reconcile，呼叫 Windows down。只修改 fake VM 與臨時 SQLite，未改產品程式或真實資源。

| reservation state | Windows down 結果 | shutdown／DELETE | VM 存在 | reservation 存在 |
| --- | --- | --- | --- | --- |
| active | refused，ok=false | 無 | 是 | 是 |
| clone_complete | removed，ok=true | **都有送出** | 否 | 否 |
| cloning | removed，ok=true | **都有送出** | 否 | 否 |
| reconcile（delete_intent 仍為 not_requested） | removed，ok=true | **都有送出** | 否 | 否 |

這不是原先「普通 Kali reservation 被刪」的再次重現；本次刻意建立 **durable Windows source 與 live Kali identity 衝突** 的故障狀態，也沒有把原 Windows guest 磁碟變成真正 Kali guest。問題是同樣的衝突在 active 會安全拒絕，在 partial state 卻會被清理。若以 live identity 作模式安全邊界，就必須讓這些分支一致拒絕；不能只因 reservation 舊來源是 80000 就忽略衝突。

修正方向：讓 Windows recovery 在識別為已配置的 owned VM 後，再檢查 Windows live identity，衝突時零破壞性 write、保留 reservation、回報 refused/uncertain。尚未寫入我方 description 的真正 provisional clone，仍可依精確 pending name、source fingerprint、nonce 與 clone task 證據清理，不應一律要求它已有 Windows description。需加入以上 state×identity 交叉測試，並保留真正 Windows partial cleanup 能成功的測試。

### 殘留 M3-R：混合 action 只要含 readiness 詞仍可被標可重現

**中（規劃誤報；不是實跑成功）。** `apps/api/app/planner/reproducibility.py:21`–`23` 的 readiness regex 配合 `:71` 的 `.search()`，只是找出一段文字，不是確認整個 action 都能由既有 check 驗證。新增攻擊詞在 `:16`–`19` 沒涵蓋停用安全工具／停止服務。

以既有 `test_reproducibility._ir()` 與 `classify_action()` 直接測試，沒有執行這些文字描述的動作：

| action name（無 technique/tactic） | 實際 classification |
| --- | --- |
| 在 Windows 利用漏洞取得系統權限 | needs_vm（原問題已擋住） |
| Dump Windows LSASS credentials | needs_vm（原問題已擋住） |
| Windows CVE-2024-0001 RCE | needs_vm（原問題已擋住；合成測試字串） |
| Read Windows OS version | reproducible（符合現有 check） |
| **Disable Windows Defender and read OS version** | **reproducible（仍誤報整個 action）** |
| **Stop the security service and read Windows OS version** | **reproducible（仍誤報整個 action）** |

建議將混合／不明行為保持未重現，或先拆成能對應既有 check 的獨立 readiness action；只讀 OS 版本不能代表停用 Defender／停止安全服務可重現。validator 的 attack reproduced 邏輯沒有改成把這些文字直接算成功，因此這項殘留不應被描述為「已偽報 exploit 實跑成功」。

### 額外指定檢查 (a)：Windows NIC guard 提前是否打通其他模式

**正常 worker/Kali/Windows identity 的規則沒有互通，但有不一致 identity 的反例 N1。**

- `apps/api/app/deploy/pve_client.py:264`–`268` 將 Windows guard 放在 Kali 前，但 Windows 規則只認精確 `PUT {net0, agent}`，要求 `_win_nic_proof == vmid`、固定 e1000/vmbr991/firewall=1/agent=1（`:833`–`843`）。
- Kali NIC 是精確 `PUT {net0}`，要求另一個 `_lab_nic_proof` 與固定 virtio（`:794`–`802`）。Windows 規則不認這個欄位集合，仍交給 Kali 規則。
- proof 的正常產生路徑先查身分：Windows 在 `:540`–`548`，Kali 在 `:496`–`506`；都由 finally 清除 proof（`:537`、`:575`）。順序不會替另一模式產生 proof。直接改 Python 私有 proof 屬於改動受信任程序記憶體，不是本次入口可利用的路徑。
- **額外獨立 probe**：使用 MixedFarm 同時附上合法 Windows/Kali settings，先建立完整 Kali lab，再成功建立 Windows VM。Windows NIC helper 對 Kali attacker/target 都拒絕且 write=0；Kali NIC helper 對 Windows 拒絕。另測兩台 Kali、一台 Windows 與 80000，各搭配 Windows/Kali payload 與混合 payload，**16 個沒有 proof 的原始 PUT 全部拒絕**。既有雙模式 up/down 測試也通過。

**N1 — 中（不一致 identity 的底層 helper 缺口）**：`pve_client.py:547` 只要求 Windows mode/role，沒要求 template=80000。其前面的通用 `template_identity_ok()` 對 template=900000 只要求 lab_role 不是 attacker（`:45`–`47`）。因此一份 **template=900000、deploy_mode=windows-target、lab_role=windows** 的 owned VM description 可以通過 Windows helper，由它產生真正 `_win_nic_proof`，最終進 Windows NIC 規則。

額外 probe：建立 fake Windows VM 後僅把 description.template 改為 900000，保留 Windows mode/role、既有 ownership；將 fake status 設 stopped、net0 設成 virtio/vmbr0，再呼叫 `configure_windows_nic()`。結果 **accepted=true、config write=1**，net0 被改成 e1000/vmbr991。這沒有偽造 proof 私有欄位，也沒有繞過 pool/tag/owner 檢查；它證明的是 helper 沒有拒絕 **宣稱 Linux template 的衝突 identity**，不是證明某個普通 Linux clone 或未授權 HTTP 請求能自行製造這些 marker。應在產生 Windows NIC proof 前套用完整的 Windows identity（含 template=80000）檢查，並增加反例測試。一般 Kali identity 仍不能藉此通過。

### 額外指定檢查 (b)：替換繼承 net0 的權限與停止條件

**一般可達建立路徑未發現寫 80000、running VM 或非我方 ownership 的繞過；不同 source identity 的限制另有 N1。**

- Windows helper 先經 `_verify_owned_vmid()` 的 worker range／pool／tags／description/backend identity，再要求 Windows mode/role（`pve_client.py:540`–`548`）；80000 在 range 檢查就拒絕。最後 write allowlist 的 protected VMID 判斷也保留（`:300`–`305`）；前置 Windows/Kali NIC 規則只匹配 900100–900999。
- status 必須精確 stopped（`:563`–`565`）；任何 net1 等額外 NIC 都拒絕（`:566`–`568`）。允許改的是停機 clone 的既有 net0，payload 不能加入 delete、其他裝置或其他橋。
- 額外 helper probe 對 **80000、running Windows、一般 worker identity、缺 ownership tag、錯 host、錯 backend** 均拒絕；每個拒絕案例 **破壞性 write=0**。
- 正常 up 在持有 placement lock 時完成 provisional clone nonce/source 證明，然後設定 metadata/NIC/read-back 才 start（`proxmox.py:2197`、`:2286`–`2302`、`:2234`）。單獨 NIC helper 是底層 ownership API，不另外以 reservation DB owner token 作呼叫授權；HTTP 入口不接受任意 VMID。停止狀態與 write 之間仍不是 PVE 原子交易，受控驗證期間不得有外部操作員同時改 VM 狀態或設定。

### 額外指定檢查 (c)：專用 orphan reaper、VM 洩漏與 reservation 釋放

- 正常 Kali source 在 active/partial 狀態已被 `windows_reservation_errors()` 拒絕；無 reservation 的非 Windows owned VM 則由 `_reap_windows_orphan()` 拒絕，未發現這兩條正常路徑仍刪除 Kali 的問題。殘留範圍是上述 **H2-R 的 conflicting live identity + Windows source + partial recovery**。
- 專用 orphan reaper 仍要求相同 scenario/host、未被 reservation 持有、屬於這個 DB owner token 的 Windows VM（`proxmox.py:2463`–`2475`）；其他 DB、非我方、未知身分或 node census 不完整時，不應回報已清除。
- 刪除後依舊先有 exact qmdestroy task + pool/VMID free 證據，再清 reservation（`proxmox.py:3039`–`3064`、`:2990`），Windows 入口再做全節點 final census（`:2444`）。本次未重現 **VM 還存在卻清除它的 reservation**。
- 額外 fake 探針結果：

| 探針 | 實際結果 |
| --- | --- |
| 真正 Windows identity，reservation 改為 clone_complete | down 成功；VM 消失；reservation 清除 |
| DELETE 回報成功 task，但 fake VM 實際仍存在 | down uncertain；VM 存在；reservation 保留 |
| 有 reservation 的 Windows VM 被移出 pool，但仍在 node | down uncertain；VM 存在；reservation 保留 |

保守保留 VM/reservation 的未知狀態仍需人工 reconciliation，並非承諾任何中斷都自動清空。上述均為故障注入，不是實際斷電測試。

### 複審實際測試命令與結果

與前次相同，明確排除會操作真實 Docker 的兩項整合測試；執行一次全套，其餘測試未排除：

```sh
PYTHONDONTWRITEBYTECODE=1 \
CR_DATA_DIR=/tmp/windows-target-review-2-data \
CR_PVE_MODE=probe CR_PVE_LIVE_ENABLED=false CR_LAB_SWEEPER=false \
PYTEST_ADDOPTS='-p no:cacheprovider --deselect=apps/api/app/deploy/test_local_compose_integration.py::LocalComposeIntegrationTests::test_two_container_up_status_validate_down --deselect=apps/api/app/deploy/test_local_compose_integration.py::HostIsolationIntegrationTests::test_container_on_generated_lab_network_cannot_reach_a_host_service' \
/home/tyc4d/cr-project/.venv/bin/python -m pytest apps/api -q
```

Exit code 0，結果：

```text
756 passed, 2 deselected, 2 warnings, 131 subtests passed in 38.11s
```

兩個 warning 為既有 jsonschema.RefResolver deprecation。可確認這次 suite 共 758 項，其中 756 項與 131 個 subtest 通過，兩項 Docker integration 沒有執行。新增 tests 全過並未覆蓋 H2-R/M3-R 的額外反例；反例另以 stdin Python 重現，沒有新增或修改測試檔。

### 單台受控真機 clone 的剩餘條件

1. **先補 H2-R／N1，再重審模式邊界**：Windows 的 active、partial recovery、orphan 路徑須一致拒絕已配置 VM 的非 Windows identity；conflict 時保留 reservation、零 shutdown/DELETE。NIC helper 產生 proof 前也須檢查 template=80000。精確 provisional clone 與真正 Windows partial cleanup 仍須可用。
2. **M3-R 保持未重現**：混合停用安全工具／停止服務的 action 不得因帶有 OS version 字樣就宣稱可重現。這是規劃誠實性條件，不代表本次有執行此類動作。
3. **僅 Windows Server 2019**：唯讀核實 80000 確為預期範本、磁碟實際 32 GiB、其他裝置與預期一致；程式的 spec 比對不能自行證明模板磁碟或 guest OS 未漂移。不改範本或其他保護 VMID。
4. **先核實尚未由程式證明的隔離**：host bridge runtime IPv4/IPv6/link-local、Windows guest route/IPv6 仍列於 `proxmox.py:2362` 的 not_verified。必須先有適用的獨立證據／既有隔離控制，不能把 NIC config 與 QGA readiness 等同完整隔離。
5. **維持既有部署閘**：講師身分、scenario/host 存在、明確 test approval、當前 topology approval、全節點 audit census、無 vmbr991 出口 guest、node/pool/storage 容量與共用 reservation lock 全數通過；有 unresolved reservation/probe 就停止。
6. **只做一台、全程有序證據**：限 worker 900100–900999、cr-range、full=0、我方 nonce/owner/tags；沒有其他操作者同時改動這台 clone。NIC current/pending read-back 都通過才啟動。驗證只可聲稱 OS/QGA readiness；結束後 exact task、VMID free 與 node census 均證明消失才報 removed；任何不確定都保留 reservation 並交 Lead 處理。

在 H2-R／N1 尚未修正與上述條件尚未核實前，**本次複審不給單台 live clone 的 GO**。

## 複審 b72706e

日期：2026-12-30；HEAD：`b72706e`；比較：`git diff 5e3bae5..b72706e`，共 5 個變更檔案。已重新讀取 `AGENTS.md`。本次仍未修改產品程式、啟動 agent、執行 git add/commit 或連線真實 Docker/PVE；只追加本報告。測試與反例使用既有 fake／stdin Python／`/tmp`。

### 判定：NO-GO（ONE controlled live clone 也先暫緩）

**原 H2-R 的已配置 VM identity 衝突、N1 的 template 缺漏，以及 M3 的原混合文字反例，均已修正。** 但本次找到兩個剩餘問題：

1. **高、條件式破壞性清理風險**：unconfigured provisional 例外無法辨別「名稱及繼承 metadata 相同、實際磁碟不同」的替換／foreign VM；即使 clone task 明確失敗，仍會 DELETE 並清除 reservation。這是本次 NO-GO 的主要原因。
2. **中、規劃誤報**：Windows 分支仍漏讀合約支援的 `technique_id`／`tactic_id`，所以有 ATT&CK 標籤的步驟仍可被判為 reproducible。沒有觀察到它被轉為實際 exploit 成功。

以下完整列出已關閉範圍與反例前提；沒有將故障注入當成真實 PVE 事件。

### (a) H2-R：所有 lifecycle、failed-up cleanup、orphan 與 provisional 例外

**已配置 VM 的原反例已關閉。** `apps/api/app/deploy/backends/proxmox.py:2417`–`2424` 在 active/partial 分流前執行 `_windows_live_identity_errors()`；回傳錯誤或讀取失敗就回報 uncertain、保留 reservation、零破壞性 write。正常 down 與 failed-up cleanup 分別由 `:2390`、`:2251` 進入相同 `_down_windows_locked()`，沒有另一個 Windows failed-up 直接 shutdown/delete 分支。

獨立重跑原反例：成功建立 fake Windows VM，保留 Windows durable source 與 creation nonce，改成合法 Kali description；逐一測試七種 reservation state。結果全部為：

| state | 結果 | write 數 | VM／reservation |
| --- | --- | --- | --- |
| active | uncertain | 0 | 都保留 |
| clone_requested | uncertain | 0 | 都保留 |
| cloning | uncertain | 0 | 都保留 |
| clone_complete | uncertain | 0 | 都保留 |
| creating | uncertain | 0 | 都保留 |
| reconcile | uncertain | 0 | 都保留 |
| deleting | uncertain | 0 | 都保留 |

另在 up 已寫 ownership metadata、進入 NIC helper 時注入 Kali identity 並拋 PveError，實際得到 `up_ok=false, cleanup_ok=false, cleanup_state=uncertain, cleanup_writes=0, reservation_count=1`。因此 failed-up 也會經過新 guard。新增 repository 測試 `apps/api/app/deploy/backends/test_windows_target.py:570`–`595` 的 state×identity／真正 Windows partial cleanup 測試均隨全套通過。

**沒有 reservation 的 orphan 路徑不會呼叫這個 helper**，但另有 Windows 專用檢查：`proxmox.py:2497`–`2515` 先查 full Windows identity、未被預留及屬於此 DB owner，再交共用 reaper。共用 reaper 在 `:2935`–`2938` 綁定 scan 時讀到的 nonce，shutdown/delete 在 `:3127`–`3140` 再核對。一般 Kali/worker orphan 不因略過新 helper 就被允許刪除。這仍以沒有外部操作員在檢查與 mutation 間改動同一 VM metadata 為前提，不是 PVE 原子身分交易。

**pool 沒有該 VM 時 helper 回傳空錯誤串列**（`:2475`–`2479`），也不等於可刪任意 VM：active 的 `_assert_owned()` 仍拒絕，partial recovery 的 pool membership 檢查仍在 `:2798`–`2803`；已有 delete UPID 的分支只等待 exact task 與 absence proof，不另送 DELETE。

#### H2-P — 高：provisional 例外在失敗 clone task 下仍可刪除 metadata 相同的 foreign VM

例外實際條件不是「description 為空」，而是 **description.created_by != cyberrange 且 name 等於 reservation 的精確 provisional_name**（`proxmox.py:2483`–`2487`）。這有相容需求：真實 clone 會繼承範本原本的 description；該 description 可以是非空文字。單靠這個 early return 不是 DELETE 授權，後續還有檢查：

- durable recovery identity、pending name 的 nonce、clone UPID 與 terminal task：`proxmox.py:2774`–`2796`。
- pool 與精確 pending name：`:2798`–`2818`。
- client 重新查 worker range、pool、精確 nonce name 與來源 fingerprint：`apps/api/app/deploy/pve_client.py:656`–`681`。

因此 **只碰巧同名的 foreign VM 會被擋住**；問題是該 fingerprint 僅涵蓋 **tags 與 description**（`pve_client.py:770`–`775`），不含磁碟、裝置或 VM 建立實例的唯一綁定。同名、同 inherited tags/description 的不同 VM 會有同一 fingerprint。

更關鍵的是：共用 recovery 在 `proxmox.py:2790`–`2796` 只要求 clone task 已終止並有非空 exitstatus，**沒有先要求 exitstatus=OK**。非 owned／provisional 分支在 `:2813`–`2842` 已可 DELETE；明確要求成功的判斷要到 owned 分支 `:2847`–`2850` 才執行。

獨立故障注入結果：

| fake 狀態 | cleanup | DELETE | VM／reservation |
| --- | --- | --- | --- |
| 真正未配置的 Windows clone，configure 失敗 | 成功 removed | 1 | 都移除（應有行為） |
| foreign VM 只有相同 pending name，tags/description 不同 | uncertain | 0 | 都保留 |
| foreign VM 同名，description 與 tags 都空白 | uncertain | 0 | 都保留（本 fixture 的 template metadata 非空） |
| 同名 VM 有非我方 Kali description | uncertain | 0 | 都保留 |
| 替換 VM 同名、同 inherited tags/description，但磁碟改為 foreign 999 GiB | **成功 removed** | **1** | **都移除** |
| **clone task 回報 ERROR: VM already exists；該 VMID 只有上述同名同 metadata 的 foreign VM** | **成功 removed** | **1** | **都移除** |

最後一列的實際輸出：

```json
{"up_ok":false,"up_error":"PVE asynchronous task failed","cleanup_ok":true,"foreign_vm_kept":false,"delete_calls":1,"reservation_count":0}
```

反例是在 fake clone transport 回應時，於目標 VMID 放入 stopped foreign VM，使用本次預定名稱與可繼承的 template tags/description，但磁碟不同；clone UPID 回傳 source=80000 且 terminal error。它刻意模擬**完整名稱／metadata 相符的碰撞或替換**，不是證明正常 API 呼叫者能猜出隨機 nonce，也沒有建立、刪除任何真實 VM。前提比「任意同名 VM」更強，但正是本次要求檢查的 matching foreign VM 情況；目前程式沒有證據將它與本次 clone task 的產物區分。

修正至少須使 **failed／unknown clone task 不以這組可繼承 metadata 作自動刪除授權**。在尚無正面的、能綁定「本次 task 確實建立此 VM 實例」的證據時，保留 VM/reservation 並人工 reconciliation；不得把 metadata 比對等同建立身分。真正 configure 失敗、成功 clone 的清理案例仍需測試，但不能因此放寬失敗 clone 的所有權判定。這個弱點沿用共用 provisional recovery，不能因原 H2-R 已擋住 configured Kali description 就宣稱 Windows 清理邊界已全部關閉。

### (b) N1 與 NIC creation_nonce 來源

**原 N1 已關閉，未發現產品 caller 從任意 live description 取 nonce 來自我授權。**

- `apps/api/app/deploy/pve_client.py:547`–`556` 要求 nonce 是 12 位小寫 hex，且 live description 的 mode=windows-target、role=windows、template=80000、creation_nonce 全部相符。900000＋Windows marker 的舊反例現在在 template 檢查失敗。
- NIC helper 仍先驗證 pool/tag/scenario/host/backend ownership，再要求 stopped 與只有 net0；驗證完成才產生 `_win_nic_proof`，finally 清除（`:549`、`:570`–`583`）。80000、running VM 或其他 mode 不會因新增 nonce 參數而繞過既有 guard。
- 全 repository callsite 搜尋只有一個產品呼叫點：`apps/api/app/deploy/backends/proxmox.py:2296`–`2298`。它傳的是 `_create_windows_vm()` 在 `:2259` 產生的 **local nonce**；同一值已在 clone 前經 `:2262`–`2265` 持久化到 reservation recovery identity，並寫入 pending name 與 ownership description（`:2260`、`:2282`）。因此它不是每次從 SQLite 讀回，但其來源是已持久化的同一份建立身分，且此流程在 placement lock 內。
- `test_windows_target.py:538`–`539` 的 `nonce_of()` 是測試 helper，會從 fake description 讀取 nonce；沒有被產品碼呼叫。不能把測試的便利讀法描述成 runtime 授權來源。
- 底層 PveClient 不自行讀 reservation DB；它驗證的是受信任 caller 提供的 expected nonce。HTTP 路由不提供任意 VMID／nonce 入口。若未來新增 caller，必須維持這個 provenance，不能只把當下 VM 自述的 nonce 當 expected nonce。

額外獨立 probe 在真正產品 callsite 攔截參數，使用該 create 持有的 SQLite connection 讀 reservation：`argument_matches_durable_nonce=true, state=clone_complete, name_contains_nonce=true`，up 成功。另測 template=900000、live nonce 改變、傳錯 expected nonce、格式錯誤 nonce 四種情況：**全部拒絕、write=0、proof cleared=true**。

### (c) readiness vocabulary 與剩餘 ATT&CK alias 反例

**原混合文字問題已關閉。** `apps/api/app/planner/reproducibility.py:28`–`47` 要求 name+description 的所有 token 都屬 readiness vocabulary；未知英文詞與未消去的其他文字會失敗，並仍要求至少一個 readiness marker。`classify_action()` 在 `:91`–`95` 同時檢查整份描述與 ATT&CK/攻擊詞。

本次獨立測試以下均為 needs_vm：停用 Defender＋讀 OS version、停止安全服務＋讀 OS version、讀版本後 erase logs、中文「讀取系統版本並關閉防毒」、注入 payload。純 `Read Windows OS version and query hostname` 與 `確認 Windows 主機名稱` 為 reproducible，符合目前 OS readiness/identity 能力。未找到靠這些未授權動詞通過新 vocabulary 的文字反例。

**M3-A — 中：合約支援的另一組 ATT&CK 欄位仍遭忽略。** `_all_text()` 在 `reproducibility.py:50`–`51`、`attack_step` 在 `:92`–`94` 只讀 `attack_technique`／`attack_tactic`，沒有讀 `technique_id`／`tactic_id`。後兩者不是測試捏造的未知欄位：`packages/contracts/schemas/scenario-ir.schema.json:167`–`171` 明確支援；planner topology 使用 `technique_id` fallback（`apps/api/app/planner/topology.py:215`），validator 也使用它（`apps/api/app/validator/runner.py:962`）。

對同一個 `name="Read the Windows OS version", target_host_ref="dc01"`，實際結果：

| 附加欄位 | classification |
| --- | --- |
| 無標籤 | reproducible |
| attack_technique=T1082 | needs_vm |
| **technique_id=T1082** | **reproducible** |
| **technique_id=T1190** | **reproducible** |
| **tactic_id=TA0007** | **reproducible** |

也就是「任何 ATT&CK technique/tactic 都不把攻擊步驟當 readiness」的政策仍未涵蓋所有支援欄位。應統一正規化／檢查兩組欄位，並對衝突或只有 alias 的輸入採相同保守判定。標題像 readiness 不能覆蓋明確的攻擊標籤。這是規劃可重現性的誤報；沒有執行此類動作，也沒有將 QGA health 變成攻擊成功。

### 本次測試命令與實際數字

執行一次完整 fake-backed suite，維持只排除兩項會操作真實 Docker 的 integration tests：

```sh
PYTHONDONTWRITEBYTECODE=1 \
CR_DATA_DIR=/tmp/windows-target-review-3-data \
CR_PVE_MODE=probe CR_PVE_LIVE_ENABLED=false CR_LAB_SWEEPER=false \
PYTEST_ADDOPTS='-p no:cacheprovider --deselect=apps/api/app/deploy/test_local_compose_integration.py::LocalComposeIntegrationTests::test_two_container_up_status_validate_down --deselect=apps/api/app/deploy/test_local_compose_integration.py::HostIsolationIntegrationTests::test_container_on_generated_lab_network_cannot_reach_a_host_service' \
/home/tyc4d/cr-project/.venv/bin/python -m pytest apps/api -q
```

Exit code 0：

```text
811 passed, 2 deselected, 2 warnings, 131 subtests passed in 34.47s
```

兩個 warning 仍是 jsonschema.RefResolver deprecation。可確認 suite 共 813 項；811 項與 131 個 subtest 通過，兩項真實 Docker integration 未執行。H2-P、M3-A 反例不在現有 suite 的通過項目內；本次另以 stdin Python 和既有 fixtures 重現，沒有新增測試檔或修改產品碼。

### ONE controlled live clone 的剩餘條件

1. **先關閉 H2-P 的破壞性清理缺口**：失敗／未知 clone task、沒有本次建立身分的 matching foreign VM，一律零 shutdown/DELETE、保留 reservation 並回報 uncertain。補上「同 pending name＋同 tags/description＋不同磁碟＋failed clone」的 fake 測試。正常 Windows、真正成功 clone 但 configure 失敗、七種 lifecycle 衝突的行為也不得退化。
2. **補齊 M3-A alias**：兩組 technique/tactic 欄位與互相衝突的標籤要同樣拒絕攻擊行為的 readiness 誤報。這不授權擴大 Windows 攻擊能力或執行新探針。
3. **Lead 先做唯讀盤點與隔離證據核實**：80000 確為 Windows Server 2019、32 GiB 與核准裝置；保護 VMID 不改動。確認 vmbr991 無 uplink/host 位址/出口 guest，包含 host runtime IPv6/link-local 的獨立證據；Windows guest route/IPv6 仍不是目前 `isolation_report` 自動證明的部分，不能以 QGA readiness 代替。
4. **維持角色、核准、容量及 durability 閘**：講師登入、現行情境/host/固定 WIN_GUEST_SPEC、explicit test approval、current topology approval、node-wide VM.Audit、pool/node/storage 容量、共用絕對 reservation DB、無 unresolved reservation/probe 全部通過。禁止其他操作者同時改這台 clone 的 VMID、狀態、metadata、裝置。
5. **僅一台受控 clone**：限 900100–900999、cr-range、full=0，記錄 nonce、task、pending/current NIC read-back 的順序，通過才 start；只聲稱 OS/QGA readiness。清理須 exact qmdestroy task、VMID free 與 node census 都證明移除；未知狀態保持 reservation，不以刪除其他資源排除障礙。

**上述修正與真機前提尚未達成。本次未給單台 live clone 的 GO，也未進行任何 live 操作。**

## 複審 1d5cb90

日期：2026-12-30；HEAD：`1d5cb90`；比較：`git diff b72706e..1d5cb90`，共 4 個變更檔案。已重新讀取 `AGENTS.md`。本次只追加此報告，未修改產品程式、啟動 agent、執行 git add/commit 或操作真實 Docker/PVE。以下 live storage 資訊是 **Lead 本輪提供的唯讀觀測**，不是我自行連線取得。

### 判定：GO，僅限 ONE controlled live Windows clone，且必須先滿足本節條件

**1d5cb90 已關閉 Windows 專用入口的 H2-P failed-clone 反例，以及 M3-A 的正式合約欄位漏查。** 我認為「本次可信 clone request 回傳、即時持久化的 UPID，經核實 qmclone/80000/正確 node/stopped/OK」可以作為本次 VM 建立的正向證據；磁碟 layout/size 是第二層一致性檢查。這足以支持**預留資料完整、同一 VMID 未被外部刪除重建、單一操作者且只走 Windows 專用入口**的一台受控驗證。

這個 GO **不是**對一般上線、多操作者、跨模式回收或任意 crash 後自動恢復的放行。磁碟檢查無法證明 LVM-thin origin，也無法辨別「成功建立後，另一方以完全相同 API 欄位重建同 VMID」；舊通用 recovery 仍可繞過新的 Windows 前置檢查。這些限制是以下條件的理由，不能省略。

### H2-P：新正向證據的效力與來源

Lead 提供的實際格式是：

```text
clone:    local-lvm:vm-900200-disk-0,iothread=1,size=32G,ssd=1
template: local-lvm:base-80000-disk-0,...size=32G
storage content: parent=None, format=raw
```

因此，不應要求程式從這個 API 字串讀出不存在的 thin origin，也不能把 `vm-<vmid>-disk-N` 命名本身稱為來源證明。新程式在 `apps/api/app/deploy/backends/proxmox.py:2512`–`2513` 已明確寫出這項限制，沒有把可選的 base prefix 當必要欄位。

證據鏈如下：

1. `_clone_worker()` 實際送出的 request 同時包含 source endpoint 與 `newid`（`proxmox.py:502`–`506`）；從這個 request 的回應取得 UPID，先交 `on_task()` 再 wait（`:510`–`516`）。Windows 在 clone 前持久化目標 VMID、nonce、pending name、source/recovery identity，並在 callback 記錄回應的 UPID（`:2259`–`2270`）。沒有從 HTTP 使用者欄位接收一個任意 UPID 來授權刪除。
2. `_down_windows_locked()` 仍在 active/partial 分流前呼叫 `_windows_live_identity_errors()`（`:2417`–`2437`）。對尚無 CyberRange description、名稱相符的 provisional candidate，現在改呼叫 `_windows_provisional_proof_errors()`（`:2484`–`2490`），不再直接放行。
3. 新 helper 要求 durable UPID 存在，並核對 task operation/source/node/status/exitstatus；**failed、running、unknown、未記錄或非 OK 全拒絕**（`:2514`–`2525`）。這是上次缺少的建立證據。
4. 然後以唯讀 `current=1` 取得 80000 template，比對 active disk device keys、size、local-lvm、此目標 VMID 的 volume 名稱，若有 base prefix 也只能是 80000（`:2526`–`2552`）。未讀到 template、缺 size、多磁碟、不同裝置／VMID／storage／size 都失敗。這是 layout/ownership-name 檢查，**不是 thin-origin 或磁碟內容驗證**。
5. 進入共用 recovery 後，精確 pending name、nonce、source fingerprint、pool 仍會再檢查；最後還有 exact qmdestroy 與 VMID free 證據（`apps/api/app/deploy/pve_client.py:656`–`681`；`proxmox.py:2831`–`2897`、`:3136`–`3161`）。

判斷關鍵是 **UPID 與本次 request/newid 的可信關聯**，不是 UPID 字串裡能讀到 destination。qmclone UPID 的 id 欄位是 source=80000；單獨拿另一個成功的同來源 UPID，不足以授權這台 VM。此程式依賴受信任 PVE 回應與未被改寫的 reservation 保存這個關聯。

### 獨立 fake 反例結果

除新增 unit tests 外，另用既有 WinFarm、stdin Python 注入以下情況；未改產品碼：

| 反例／正常例 | Windows cleanup | DELETE | VM／reservation |
| --- | --- | --- | --- |
| failed clone task，foreign VM 名稱/metadata/32 GiB disk 外觀都符合 | **uncertain** | **0** | 都保留 |
| running clone task，符合外觀的 VM | uncertain | 0 | 都保留 |
| 成功 task，但 disk=999 GiB | uncertain | 0 | 都保留 |
| 回應 UPID 是 qmdestroy，而非 qmclone | uncertain | 0 | 都保留 |
| 回應 UPID 的 clone source 是 900000 | uncertain | 0 | 都保留 |
| cleanup 比對時 template 讀取失敗 | uncertain | 0 | 都保留 |
| volume 屬於本 VMID，但缺 size | uncertain | 0 | 都保留 |
| 成功 task，disk 為 Lead 提供的 local-lvm 格式（無 parent/base prefix，帶 iothread/ssd） | **removed** | **1** | 都移除 |

新增 repository tests 也涵蓋 failed/running/unknown/unrecorded task、其他 source、其他 storage/VMID/base/device/size、多磁碟，以及成功 clone 後 configure 失敗可清理（`apps/api/app/deploy/backends/test_windows_target.py:693`–`771`），本次全套均通過。先前的 **failed task + matching foreign VM** 沒有再次突破 Windows 專用入口。

我也刻意測試了新證據的兩個邊界：

- **API 欄位完全相同、但 fake 另標記 backing data 已被外部替換**：成功 UPID 仍有效時，程式會接受並刪除。這個模擬只有 fake 知道來源已換，API 沒有任何可區別欄位；它展示的是 VMID continuity 的必要假設，不能宣稱程式能查出不可見的 thin origin。沒有找到產品正常 up 會自行做這種替換。
- **人工改 reservation，把 clone_upid 換成另一個已成功的同 source task**：會被接受。本次是 QA 直接改臨時 SQLite，不是產品 caller 的行為。程式會檢查 UPID 的型別/source/node/result，但不能重建已被破壞的 request↔UPID 關聯。因此 DB 不可手改／複製舊 task 授權，與本次 VMID 不可被外部重用，是受控 GO 的必要條件。

若上述可信關聯或 VMID continuity 無法成立，**這份證據就不充分，該次操作應為 NO-GO／人工 reconciliation**，不能僅因磁碟長得像就刪除。成功 UPID 不是對任意同名同規格 VM 的永久刪除權。

### M3-A：正式欄位已關閉，任意非合約資料形狀仍不保證

`apps/api/app/planner/reproducibility.py:38`–`54` 的 `_attack_markers()` 現在掃描所有 **action 頂層 key**，以不分大小寫的 technique/tactic 字樣識別欄位；字串、list/tuple/set 與 dict **values** 都會遞迴收集。`classify_action()` 在 `:111`–`113` 用它拒絕 attack readiness 誤報。

獨立確認下列 readiness 標題加標籤的情況，全部為 needs_vm：

- `technique_id=T1082`、`tactic_id=TA0007`。
- `attack_technique=""` 但 `technique_id=T1190`。
- `Technique_ID=T1190`（大小寫變體）。
- `attack_techniques=[{"id":"T1082"}]`。
- `some_tactic_field={"x":[null,"TA0007"]}`。

這涵蓋原 M3-A 的正式合約雙欄位、衝突與字串/list/dict-value 變體；新增 `test_reproducibility.py:112`–`129` 的相應測試均通過。空標籤的純 readiness 仍可 reproducible，未改成把 QGA 當 exploit 成功。

**非阻擋本次 clone 的 parser 邊界（後續列管）**：以下額外資料形狀仍會回傳 reproducible：

```json
{"techniques":{"T1190":true}}
{"metadata":{"technique_id":"T1190"}}
```

前者的標籤在 dict **key**，但 `values()` 只讀 value 且忽略 bool（`:45`–`49`）；後者頂層 key 是 metadata，不符合搜尋條件（`:52`–`54`）。這兩者不是原合約 `technique_id`／`tactic_id` 的 string 型別，現有其他模組也沒有把它們正規化成正式 ATT&CK 欄位；不能據此宣稱原合約反例尚未修正。但新 helper 註解的「every label」不應被解讀為任意巢狀格式都已支援。若要接收這類額外 shape，需先正規化或拒絕，否則文字 readiness 仍可能掩蓋它們。**本次受控 run 限制使用已核對的正式欄位，不以這些未知 shape 或任何規劃狀態宣稱攻擊重現。**

### SH1 — 高、既存共用 recovery 問題，另行列管

`_recover_down_locked()` 本輪確實未修改：

- `apps/api/app/deploy/backends/proxmox.py:2847`–`2853` 仍只要求 clone task terminal 且 exitstatus 非空，沒有在 provisional 分支前要求 OK。
- provisional 分支 `:2868`–`2897` 可先進 `delete_creating_clone()`；要求 `exitstatus == OK` 的檢查在後面的 configured-owned 分支 `:2904`–`2907`。
- `recover_down()`（`:2770`–`2774`）可直接進入它，沒有 Windows 專用 proof。

獨立重現：先以 **failed clone + matching foreign VM + 999 GiB disk** 讓 Windows 專用 cleanup 正確拒絕、保留 VM/reservation；隨後直接呼叫 `backend.recover_down(SCN, host_id=HOST)`，結果：

```json
{"windows_gate_kept_foreign":true,"generic_recovery_ok":true,"generic_delete_calls":1,"vm_exists_after_generic":false,"reservation_count":0}
```

因此不能把此次修正描述為 analysis/Kali/所有 recovery 都已安全。請 Lead 將 **SH1** 另外立案修正；本報告是此次唯一可寫檔案，所以問題先記於此，未建立外部 issue 或第二份檔案。

**對本次 Windows-only run 的判斷**：它可以是獨立的既存問題，**不必自動阻擋一台受控驗證**，前提是 run/failed-up/down 全部走 Windows 專用入口，且通用 recovery 不可被呼叫或由背景工作觸發。如果做不到這個隔離，SH1 就會成為本次阻擋項。

需要特別避免的碰撞是 `host_id="worker"`：manager 會略過 Windows lifecycle records（`apps/api/app/deploy/manager.py:264`–`267`），但一般 `do_down()` 找不到 analysis record 時仍以 worker 呼叫 generic recovery（`:1412`–`1417`）。所以本次須用**新 scenario、唯一且不是 worker 的 Windows host id**，且不得有此 scenario 的舊 analysis/Kali lifecycle record；只限制為「我們原本打算操作 Windows」仍不夠。通用 cleanup 路由、reaper、sweeper 及其他操作者都要被排除在此次驗證之外。

### 測試命令與數字

本次完整 fake-backed suite 執行一次，仍只排除兩項真實 Docker integration：

```sh
PYTHONDONTWRITEBYTECODE=1 \
CR_DATA_DIR=/tmp/windows-target-review-4-data \
CR_PVE_MODE=probe CR_PVE_LIVE_ENABLED=false CR_LAB_SWEEPER=false \
PYTEST_ADDOPTS='-p no:cacheprovider --deselect=apps/api/app/deploy/test_local_compose_integration.py::LocalComposeIntegrationTests::test_two_container_up_status_validate_down --deselect=apps/api/app/deploy/test_local_compose_integration.py::HostIsolationIntegrationTests::test_container_on_generated_lab_network_cannot_reach_a_host_service' \
/home/tyc4d/cr-project/.venv/bin/python -m pytest apps/api -q
```

Exit code 0：

```text
841 passed, 2 deselected, 2 warnings, 131 subtests passed in 37.39s
```

兩個 warning 為既有 jsonschema.RefResolver deprecation。共 843 項：841 項與 131 個 subtest 通過，兩項真實 Docker integration 未跑。另行執行的 fake counter-examples 如上，不包含在 841 的數字裡；未新增測試檔或修改產品碼。

### Lead 必須先滿足的精確條件

1. **只有本版本與一個受控操作者**：確認執行的是 1d5cb90，停止會共用 farm 的舊版部署／清理程序與背景自動化。將本次 API 操作入口限制給 Lead，阻止其他人／工作呼叫 generic down、recover、orphan reaper、sweeper；不混跑 analysis/Kali。若無法排除這些 mutation 來源，本次即為 NO-GO。
2. **新的情境與獨立 host**：使用新 scenario，Windows host id 不為 worker，無舊 analysis/Kali lifecycle record。從 up 到失敗清理到 down，只用 Windows 專用 manager/backend 路徑；不得在 Windows cleanup 回報 uncertain 後改呼叫通用 recovery 嘗試清掉它。
3. **建立身分連續且 DB 完整**：所有程序使用同一個絕對 reservation DB，不手改 nonce/UPID/source、不拿其他成功 task 補填。記錄本次 POST 的 source=80000、newid、pending name 與回應 UPID，核實該任務 stopped/OK。從這次 request 到清理期間，此 VMID 不得被外部刪除、重建、改 metadata 或換磁碟。若有中斷且無法證明這段連續性，停止自動清理並人工 reconciliation。
4. **僅一台與全部原守門**：保持固定 Windows Server 2019／4 vCPU／4096 MiB／32 GiB；目的 VMID 由配置器選出且位於 900100–900999、cr-range、full=0，沒有 unresolved reservation/probe。講師登入、explicit test approval、current topology approval、node/pool/storage 容量與全節點 audit census 全數通過。80000 及其他保護 VMID 不變更。
5. **先有隔離實證再啟動**：Lead 核實 template/clone 的完整裝置與核准 spec；vmbr991 無 uplink、host runtime IPv4/IPv6/link-local 位址或出口 guest。Windows NIC 的 pending/current read-back 都需為單一 e1000/vmbr991/firewall=1、有效 MAC，才可 start。guest route/IPv6 仍需獨立核實，不能用 OS/QGA readiness 取代；有未知隔離狀態就停止。
6. **僅驗證 readiness 並證明移除**：此次使用已核對的正式 action 欄位，不接收未知的巢狀 ATT&CK shape，不宣稱 exploit/AD/Horizon 成功。完成後以 Windows 專用 down 取得 exact qmdestroy、VMID free 與 node census 的移除證據。failed/running/unknown clone task 或任一 proof 失敗，就保留 VM/reservation、回報 uncertain，交 Lead 核對，不走 SH1 作 fallback。

**GO 的含義僅是：上述前提都已由 Lead 核實後，可以開始一台受控 Windows clone 的 live 驗證。前提不成立則 NO-GO；本次 QA 本身沒有執行或宣稱完成該 live 驗證。**

## Lead live-run plan consult

**NO-GO（1d5cb90，依 Lead 提供的現況）。** 原條件 5 未滿足。現在不要送 up、停 8099、匯出環境或刪 900200。以下行號以 `apps/api/app/deploy/` 為基準，`proxmox.py` 位於 `backends/`。

1. **先取得主機端唯讀證據。** 須證明 vmbr991 無上行、出口 guest 或執行中 IPv4／IPv6 位址，含介面啟用後的 link-local。無法核實就停，不改主機網路。空白網路設定、policy_in ACCEPT 和 NIC 的 firewall=1 都不足以證明隔離。
   `proxmox.py:1309–1328,2232–2238,2348–2364` 只查橋設定，up 自動開機後才等 QGA，明列主機位址與 guest 路由／IPv6 未驗。開機後才能發現暴露，且[多播未回覆](https://www.rfc-editor.org/rfc/rfc4443.html#section-4.1)或兩個 TCP 埠不通都無法排除主機位址。
2. **新 DB 僅限完全互斥的測試時段。** 900100 可維持運行。先唯讀核對舊庫的 active 預留與該 VM 相符，無未決預留、租約衝突、探針或在途工作。確認 8099 不會自動重啟、8131 與其他程序不能寫入或清理，所有測試程序共用同一新庫直至結案。
   `CR_DATA_DIR` 不選預留庫。live 必須另設全新絕對路徑 `CR_PVE_RESERVATION_DB`（`pve_client.py:149–172`）。鎖、owner、預留與租約只看本庫，開庫可自動遷移（`proxmox.py:90–159,2206–2226`）。禁止分支開啟或複製沿用示範庫。
3. **預檢會讀兩台，不會因缺預留就停機或刪除。** 仍須通過 vmbr990、PVE 9.2、900000、節點／池記憶體、五台上限與儲存檢查。900100 及池內已停止的 900200 都占台數與配置記憶體（`proxmox.py:575–663`）。儲存公式採 20 GiB，另核實 Windows 32 GiB 與保留空間（`proxmox.py:28,662`）。
   Windows 另查 vmbr991、80000 範本旗標、餘額 4096 MiB 與全節點 VM.Audit。任何 guest 接該橋且有第二張 NIC 即拒絕，含停機者。零網卡或單網卡本身不擋（`proxmox.py:1603–1629,2142–2175,2223–2228`）。
4. **保留 900200 停機並防止他人啟動。** 單網卡無須為過關而刪。若另案清理，先核實 cr-range、原始建立紀錄、VMID 連續性與停機狀態，僅名稱及 cr-owned 不足（`docs/approved-scope.md:18,25`）。
   配置器從 900100 查 cluster/nextid，遇 `already exists` 跳過，其他 PVE 錯誤中止。兩台都無永久排除，刪後號碼可重用（`proxmox.py:3094–3106`）。無已知目標 VMID 時，無法辨識的 900200 可令最終盤點回報 uncertain，不能據此刪它（`proxmox.py:2039–2051`）。
5. **其餘原條件全數保留。** 限 Lead、新情境、非 worker 主機、講師與兩項核准、已生成的固定規格及單台 Windows 專用操作（`routers/deploy.py:147–159`、`manager.py:1217–1233`）。核實裝置與 pending/current NIC，另驗 guest 路由及 IPv6，僅判定 readiness。
   留存 80000→newid、nonce、pending name、回應 UPID，獨立核實 qmclone/80000/stopped/OK。一般 wait_task 對缺 exitstatus 預設 OK，up 回應未直接提供 UPID（`proxmox.py:2259–2270`、`pve_client.py:706–719`、`manager.py:1238–1244`）。
6. **只走 Windows down。** 失敗 up 也可自動清理。預留路徑核對來源與身分，孤兒路徑限同情境、主機、Windows 身分及本庫 owner，兩台既有 VM 均不應被寫入（`proxmox.py:2248–2253,2395–2445,2554–2572,2961–2982`）。禁用通用 down/recovery、reaper、sweeper，uncertain 即保留現場人工核對。
   核實精確 qmdestroy/OK、VMID 可用與節點盤點（`proxmox.py:2450–2460,3136–3161`）。先停測試 API，再依原版本、工作目錄、命令及設定復原 8099，核對 900100 身分與運行狀態。token 只留原 .env，禁止另存整份環境，即使權限為 0600（`docs/approved-scope.md:18`）。
