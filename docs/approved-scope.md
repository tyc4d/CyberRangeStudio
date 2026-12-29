# 已核准範圍（產品負責人）

依 AGENTS.md：只有列在這裡的項目可以開發。由 Lead 維護；每筆註明核准日期。

## 八個模組（2026-11-14／15 核准）
1 情資報告分析、2 缺失項目補齊、3 攻擊流程編輯、4 軟體依賴分析、5 拓樸分析、6 IaC 生成、7 環境部署、8 PoC 驗證，以及其必要整合、測試、修復。不新增第九模組。

## Windows／VM 支援（B4 Phase 1，2026-11-15 核准）
本機 libvirt/KVM 開一台 Windows Server 2022 評估版 VM、隔離網路、可靠清理、原生健康檢查。已完成並驗證。

## 相同 CVE 有可用練習映像時的行為（2026-11-15，經 Codex Lead 記錄於 docs/product-questions.md）
主動提供給使用者確認的教學替代；不自動套用，不宣稱為原產品的真實重現。

## Proxmox VM Farm 執行環境（2026-11-15 核准）
設計：`docs/proxmox-farm-design.md`（infra-eng 分支 d2a1176 起）。
- 目標：PVE 9.2.2，`https://192.168.16.214:8006`，節點 `pve4-bbf`，磁碟 `local-lvm`，ISO／範本檔在 `local`，實驗 bridge `vmbr990`（無上行、無位址），資源池 `cr-range`。
- 模型：每情境一台拋棄式 Linux 工作 VM，容器跑在 VM 內；Windows 主機為同網段的另一台 VM。
- **硬性限制**：該 PVE 不是乾淨環境。不得刪除、停止、修改或重設既有機器：VMID 501 kaliatk、2001 Hill1-Docker、2002 Hill1-Docker-DMZ、3001 DEVCORE-DC01、3002 DEVCORE-DB01、3003 DEVCORE-WEBAP、3004 DEVCORE-DB02、80001 Win11、80000 WindowsServer2019（範本）。只操作自己建立、位於 `cr-range`、帶我方標記的 VM。空間不足時通知產品負責人，不得為騰空間刪除非我方資源。token 只放 `.env`。
- 決定：
  - D3 連入方式：**另建跳板機**（受控的連入通道；需納入隔離設計並重新驗證）。
  - D6：**禁止**在本機 Docker 後端部署漏洞映像與執行攻擊探針；本機 Docker 只做非攻擊類 QA。
  - D4 範本：**由我方自動建置**，產品負責人另給建置用權限。
  - D7：本機 libvirt 後端在 Proxmox 的 Windows 階段（P4）驗收後**移除**。
  - Lead 採用的預設（負責人未反對）：VMID 區間 900000–900999；初始預設為同時一個情境（已於 2026-11-15 核准調為 2、2026-11-16 再核准調為 5，此處僅為歷史紀錄）、工作 VM 2 核／4 GiB（節點記憶體僅剩約 7.8 GiB）；TLS 釘選憑證指紋；Windows 評估版接受定期重建範本。
  - **工作 VM 硬上限調為 5（2026-11-16 產品負責人明確核准）**：同時最多 5 台我方工作 VM（先前上限為 2）。這是硬上限，不代表現有資源可同時部署到 5 台。每台仍為 4096 MiB／20 GiB，保留 3072 MiB 與 40 GiB；目前 PVE `cr-range` 記憶體預算為 16384 MiB，且包含 4096 MiB 範本，因此 pool memory gate 最多容納 3 台 worker（範本 4 GiB＋worker 12 GiB）；節點記憶體與儲存檢查還可能進一步降低數量。節點／pool 記憶體、儲存、預留鎖的拒絕檢查全部保留；任何一項不足仍不建立，也不為騰出空間停止或刪除任何 VM。上線時須先停掉所有舊版 API 程序，再啟動新版（預留表一次性轉換，不可新舊版混跑）。若要讓 5 台同時通過 pool memory gate，需另行核定至少 24576 MiB pool 記憶體預算，並確認節點記憶體與儲存裕度；也可由產品負責人另核定降低單台規格。

## 驗證與規劃行為（2026-11-15 產品負責人決定）
- **探針一律實跑**：不論部署的是原產品還是替代品，驗證都要依「實際部署的服務」把對應的攻擊探針真的跑一遍；不再以假設或推論代替執行。（取代先前「不對替代靶標跑原產品探針」的做法。）報告如實寫明「在什麼上面實際測了什麼、結果如何」：同產品同漏洞＝該行為重現（版本為假設時註明）；跨產品替代＝在替代靶標上實測到該技術，不宣稱為原產品的重現。隔離守門仍須先通過。
- **情資未寫 CVE 編號**：產品名稱與目錄中的漏洞產品相符、且原文寫明該產品弱點被利用時，提出該產品的漏洞練習映像供使用者確認；不自動套用，CVE 與版本標為假設。
- **推定入口**：情資未寫對外主機時，依初始入侵步驟推定入口主機，標「推定入口・待確認」，核准前可改。

## 講師連線資訊（2026-11-16 產品負責人核准）
- 部署頁需提供講師可用的連線資訊，並列出情境主機、服務、協定/埠、網段與允許的內部連線。
- 只有後端明確回報且實際可達的端點才能標示為講師入口；loopback 只限本機使用，內部服務埠不能冒稱為可從講師電腦連線。
- 尚未建立外部連入路徑時，明確顯示講師入口尚未提供；不得臆測 IP、URL 或帳密。此 UI 核准不授權建立跳板機、變更網路/防火牆或部署資源。
- **2026-11-16 後續指示：** 產品負責人已授權 Lead 自行建立講師連入所需的隔離網路與入口，不需再詢問。仍須採跳板機隔離設計，不得把實驗服務直接接到管理 LAN；只允許已觀察到的本地網段 `192.168.16.0/20` 作為預設來源範圍（比先前預覽頁的 `/16` 更窄）。PVE 唯讀 API 清單顯示 `vmbr990`、`nic0`、`nic1`、`wlp7s0`；使用者提供的 Network 截圖則顯示 `vmbr0`（接 `nic0`、管理位址 `192.168.16.214/24`）及 `vmbr1`（comment `ctf1`），但截圖未含 node 標題，且最新 runtime/build token API GET 仍未列出這兩個 bridge。差異尚待核實；不得把管理 LAN 當靶場入口，也不把截圖單獨視為可達性證據。現有 runtime/build token 沒有 `Sys.Modify` 或 `SDN.Modify`。在設定一致、用途與權限可核實前，不宣稱入口已建立、不發布服務連接埠，並保持目前零網卡工作 VM 守門。詳見 `reports/overnight/worker-reports/acceptance-network-bridge-screenshot-followup.md`。

## Inventory 盤點（2026-11-16 產品負責人核准）
- 分析前盤點本機可部署、可取得及無法提供的作業系統與服務版本。
- 情資提到無法提供的元件時，提出同 CVE／技術的教學替代供使用者確認，不自動套用。
- 保留真實缺失問題；清楚標示替代品、版本依據及實際可重現的 CVE，不把替代說成原產品。
- 設計與驗收紀錄：`docs/inventory/DESIGN.md`。

## Kali 靶場模式（kali-lab / HTB 式,2026-12-29 產品負責人核准）
產品負責人本次明確指示並授權(「使用 vm kali 方式」「以最少網路規則為主」「直接做完」):
- **拓樸**:每個練習 = 兩台我方 VM —— Kali 攻擊機(範本 **VMID 900001**,`cr-role-kali`,內含 nmap/sqlmap/hydra/curl/python3)+ Target 靶機(沿用範本 900000,跑該情境的 demo-app 容器),皆掛既有隔離橋 **vmbr991**(無上行、無主機位址)。範圍仍 900000–900999、帶我方標記、資源池 `cr-range`;保護清單 VMID(501/2001/2002/3001-3004/80001/80000)絕不碰。
- **連入**:學員以**瀏覽器終端機經 QGA** 操作 Kali(不需 SSH,**不建跳板機**)。取代先前 D3 的跳板機/講師連線路線。
- **隔離方針(產品負責人選項 A,最少網路規則)**:僅「對外逃逸」隔離 —— vmbr991 無上行 + guest 無預設路由 + guest 關 IPv6(已真機實證:vmbr991 上的 guest 連不到主機 IPv4/IPv6、無法對外)。**不做逐 lab 防火牆規則**,跨學員隔離明確不在範圍(一次一人/同學互信)。全程**零主機網路變更**(未建橋、未改 vmbr0)。
- **隔離守門(安全審查後保留)**:每次 exec/terminal 前重掃節點全員,拒絕任何「vmbr991 + 第二張網卡」的潛在出口節點;teardown 須實證兩台 VM 都消失才釋放 /30;netplan 寫入僅經 lab nonce/deploy_mode 守門。
- **場景完整度**:planner 於 training 模式加「組合層」,為確有 PII 的情境補一台**內部 PII 資料庫**(oss-postgres,合成假資料,僅內網、無對外埠),標 `epistemic_status=composed`;並加「證據守門」避免把 prose 提到的軟體誤掛到無關主機。
- **待產品負責人決策**:(a) 是否授予 runtime token 全節點 `VM.Audit`(讓出口節點掃描看得到池外 VM;ACL 變更,不影響連線);(b) 是否在主機端永久關閉 vmbr991 的 IPv6(目前實證安全,此為永久化);(c) 反向 shell(Target→Kali)預設不通,是否要支援。

## 補充缺失一鍵自動補齊（2026-12-29 產品負責人核准）
- 補充缺失頁新增「一鍵自動補齊」：對每個未解項目套用其最佳 AI 建議（有替代品→`substitute_chosen`；僅範例者依現有晶片對應為 `user_supplied`），沒有可用建議者標 `accepted_unknown` 並附 UNKNOWN_DEFAULT_NOTE。套用前顯示確認摘要（列出每項值、狀態、警語），批次執行、逐項仍可編輯。前端已完成於 `agent/unslop-dossier`（commit 4fdb2bb）。
- **誠實要求（產品負責人 2026-12-29 決定）**：自動補齊的答案必須帶「機器推論（machine / inferred）」來源標記，與使用者親自輸入可明確區分；UI 顯示其來源，規劃／計分可辨識；自動填入值可覆寫。不得把 AI 猜測記成使用者事實。此需後端與 contract 變更（`supplement` 目前一律存 `source="user"`、僅接受三種 status，皆非 inferred）。
- 已知品質注意：建議首選常為通用猜測（種子情境把 OS 與 OS 版本都填「Windows Server」），故「可辨識、可覆寫」為必要條件。

## 部署即時進度（WebSocket，2026-12-29 產品負責人核准）
- 部署頁改為透過 WebSocket (`/api/deploy/{id}/events`) 即時顯示部署進度階段，取代純計時輪詢（輪詢保留為後援：無 socket 時 5s、有 socket 時 30s，因 events 不含自行停止的容器）。
- 後端純加法：`do_up`/`do_reset` 改為薄包裝，內部 `_do_up`/`_do_reset` 僅新增事件發送，不改任何部署邏輯、隔離守門、PVE 網路或阻斷語意；事件無法中斷部署，run 以外不發送。
- 發送階段（真實階段，非假進度）：PVE up = preflight, vm_clone, vm_start, files, compose_up, isolation, ready；reset 另有 vm_stop/rollback；本機 Docker = preflight, compose_up, isolation；失敗後 cleanup；每個 run 有 run_started/run_finished；dry-run 僅 preflight→planned。結束後無任何持續動畫。
- WS 存取控管：`app/net_guard.py` 於 accept 前對所有 WebSocket 套用與 REST 相同的來源位址規則（CIDR 原本未涵蓋 WS）；另檢查瀏覽器 Origin（API 自身 host、localhost、CR_ALLOWED_CIDRS 內 IP；其餘需加入 CR_WS_ALLOWED_ORIGINS，否則前端退回輪詢）。REST 部署路由本無登入檢查，WS 亦同。
- 限制：階段歷史存於記憶體，API 重啟後 stepper 清空（deployment_records 仍為持久紀錄）；down 無階段；reset 事件存在但頁面尚無 reset 按鈕。尚未對真實 Proxmox 實跑（測試時以替身取代所有 hypervisor 呼叫）。測試：後端 954 passed/4 skipped（27 新，deploy/test_events.py）、tsc/i18n/build 綠；Playwright e2e 未跑。於 agent/unslop-dossier。

## 使用 VMID 80000 Windows 範本（2026-12-30 產品負責人核准）
- 產品負責人授權：**VMID 80000（WindowsServer2019 範本）現在可用**。其餘保護清單（501、2001/2002、3001-3004、**80001 Win11**）與 **vmbr0／主機網路** 仍一律不碰。
- 安全模式：只**複製** 80000 範本成我方 900000–900999 Windows 靶機（帶 ownership 標記、掛隔離橋 **vmbr991**、可靠清理），**絕不修改/刪除/停止 80000 本身**，全程經 app guarded backend（ownership/隔離/保護 VMID 守門）。
- 關鍵風險：80000 的 `net0` 掛在 **vmbr0**；複製後**必須把網卡改到 vmbr991**，隔離守門須在開機前拒絕任何 vmbr0 網卡。ostype=win10、4 GiB/4 core、磁碟 32G（local-lvm）。節點記憶體預算仍是硬限制。

## 補充缺失網路查證（web lookup，2026-12-30 產品負責人核准）
- 一鍵自動補齊可對「公開可查」的缺口（CVE 對應產品/版本、OS、OS release、預設埠）用 OpenAI 網路搜尋提出**有引用來源**的建議；預設關閉（CR_WEB_SEARCH=1 開啟），僅在按下自動補齊、確認前執行；analysis/extraction 不搜尋。
- 誠實：只有實際搜尋且句子帶引用、值格式正確才保留；否則維持 open。來源標記 origin=web + citation；人工編輯後變 user 並移除引用；epistemic_status 不變。限制：伺服器不開引用頁比對，句子是模型措辭，UI 提示使用者自行開來源。
- **隱私（產品負責人知悉）**：送到搜尋的只有「產品/協定/OS 名稱與 CVE 編號」；**不送**主機名、引文、情境名稱。含網域/IP/@ 的名稱會被丟棄，但產品名內含的組織名可能漏網。成本約每次搜尋 US$0.01，每題至多 3 搜尋、每次至多 8 題，受預算守門。
