# ARTEX Round 3 review — 78e0143 + cd393f0

範圍：`git diff b1c0024..cd393f0`，依 `docs/artex-reference-brief.md` Round 3、`docs/artex-gap-analysis.md` Round 3 與 `docs/artex-round2-fixes.md`。僅讀來源；測試與瀏覽器使用暫存資料、固定假 LLM、假部署／探測，沒有接觸 Docker 或 Proxmox。以下 `P1` 須先修，故**整個 ARTEX rework 最終判定：fix first**。

## P1 — 會誤述規則或證據

1. **同一對步驟的不同交付物被合併，未驗證的交付被顯示成已驗證。** `apps/api/app/poc/provenance.py:66-79,183-192` 只用 `(from_action,to_action)` 找 transfer，丟掉 `carried`；既有規則卻逐條按交付物驗證，見 `apps/api/app/poc/chain/validation.py:130-166,248-254`。重現：兩條 `a1→a2` dependency 分別交付 `cred`、`token`；run 記錄 `cred` 未驗證、`token` 已驗證。`received()` 輸出兩筆 **token 已驗證**，`chain_why()` 輸出零筆未驗證交付；真正的 chain 不會 PASS。trace 的「收到什麼」和「為何未通過」因此與 run/chain 相反。按關係與交付物配對，保留每條關係的未驗證結果，並補重複 pair 的測試。

2. **chain.why 漏掉既有的連通條件，且把 `order_ok=false` 當成時間順序錯誤。** `apps/api/app/poc/provenance.py:175-194` 沒有 `connected`；`apps/web/src/pages/PocPage.tsx:399-416` 在原因列表空白時不顯示原因。既有 `apps/api/app/poc/chain/validation.py:227-255` 明確要求 dependency 圖連通。重現：三個 PASS 步驟只有 `a1→a2` 一條有引文、有已驗證交付、順序正確，`a3` 孤立；`validate_chain.passes=false`，但 `chain_why` 全部原因清單為空，PoC「Why the chain did not pass」完全不出現。反例：無 dependency、步驟 PASS 時，既有 `order_ok=false` 是因為沒有 cited edge，UI 卻說執行順序不符依賴 (`apps/web/src/i18n/en.ts:1717`, `zh-TW.ts:1716`)。應從同一個 chain 判定傳出逐項失敗原因，至少含不連通、無關係、無引文、cycle/真正時序與交付；不要把複合布林值直接翻譯成時序結論。

3. **Round 2 socket「已接受限制」的敏感度前提不成立。** Logout 路徑的新 transport gate 有效：遮蔽不可取消的 send，logout 約 2.02 秒回 200，client 收 1008、無後續事件 (`apps/api/app/deploy/events.py:210-250`; `apps/api/app/routers/deploy.py:167-203`)。但直接刪除／自然到期仍只在下一次檢查截斷；舊 frame 可送達 (`deploy.py:185-199`)。`docs/artex-round2-fixes.md`「Accepted limit」稱 frame **只有階段、狀態、代碼，沒有 command output**，實際 `apps/api/app/deploy/events.py:63-68,87-109` 帶 500 字 `detail`，`apps/api/app/deploy/manager.py:1145` 將 `stderr` 放進 detail。重現：暫存環境內將 `stage.detail='stderr: command output from failed deployment'` 卡在 send，直接 `store_auth.delete_session(token)` 後放行；已刪 session 的 socket 仍收該 detail。這個限制不能按目前文字接受；至少消除 socket 中自由文字／stderr，並讓文件與實測一致；更好是在所有 session 終止路徑主動 revoke。沒有觀察到 logout 後漏事件。

## P2 — 狀態與閘門的說法不準，或規格未完成

4. **「實際部署／靶標已部署」由情境層級的舊 running 紀錄推斷到每個目前計畫主機。** `apps/api/app/poc/trace.py:188-189,217-224` 只讀 `current_deployment_id(scenario_id)`，`apps/api/app/poc/provenance.py:83-119` 對任何有 `planned.host_ref` 的步驟回 `recorded_running` 並把 target precondition 標 `met`。`current_deployment_id` 只看情境部署生命週期，未核對目前 plan 的主機 (`apps/api/app/poc/chain/evidence.py:42-59`)。重現：舊部署仍記 running、目前計畫多一台 `new_host`，`facts(...host_ref='new_host', deployment_recorded=True)` 回 `deployed='recorded_running'`。雖然文字註明「紀錄顯示／未在此檢查」，在「實際部署」和「靶標已部署 ✓」下仍可把未部署的新主機讀成已部署。應按部署時記錄的主機／計畫綁定，或把此項標為「情境有部署紀錄，主機待確認」。

5. **已結束的批次仍顯示「等待中／尚未執行」。** `apps/api/app/poc/trace.py:230-231` 已有 job `state`，卻未傳給 `provenance.waiting()` (`trace.py:223-224`)；`apps/api/app/poc/provenance.py:129-150` 在步驟沒有 PoC run 時一律回 waiting/not_run_yet。對 cancelled/failed/completed 且未嘗試的步驟，這不是仍在等待的工作；應顯示「本批次未執行」及終止原因，與真正 running/queued 分開。直接函式重現：`strategy=poc_exec, status=NOT_TESTED, poc=None` 回 `waiting/not_run_yet`，不可能輸入已結束的 job state。

6. **Deploy 啟動條件與實際 approval gate 矛盾。** `apps/web/src/pages/DeployPage.tsx:209,220-236` 正確依 backend refusal 禁止 Start；但新增 checklist 在 `DeployPage.tsx:272-282` 只看 plan metadata 的 `approved`，仍顯示「拓樸已核准 ✓」。假環境回 `approval={deployable:false,code:'scenario_changed'}`、舊計畫 metadata `approved=true`，1440/390、zh-TW/en 都實見三個條件全 ✓，旁邊仍是 stale approval 拒絕。清單應用同一個 `approvalRefusal`/backend gate 給出目前是否能啟動，避免與 Start 及警示相反。

7. **Round 3 長流程 waiting 尚未涵蓋規格。** `docs/artex-reference-brief.md:21-23` 要求長流程顯示等待、阻塞與失敗原因；`docs/artex-gap-analysis.md:138-139` 明記 analysis/ingest 沒有新 waiting 顯示；Report 目前只有非 PASS 行為按 reason 分組 (`apps/web/src/pages/ReportPage.tsx:338-346,416-420`)，沒有驗證工作本身的 waiting/precondition。這是驗收缺項，**阻擋 whole rework 的 done**，不是僅可留作未來優化。請在這些長流程以真實 job/stage 狀態補足；不應用推測的計時順序當前置條件。

## P3 — 可刪／可合併的重複資訊

1. PoC plan 表 `apps/web/src/pages/PocPage.tsx:125-134`：`strategy=not_executable` 已帶具體理由；Standing 再寫「plan marks this step as not executable」沒有新事實。保留具體理由，在 Standing 僅顯示狀態或隱藏通用 blocker。
2. PoC trace `PocPage.tsx:306-318,335-357`：在沒有 run 的實測畫面，「無部署紀錄」出現在 Deployed fact、Waiting blocker、Target precondition 三次；「未測」在標題 pill、Tested fact、This run 空狀態三次。保留三種 fact 和具體 checklist；dialog 內只顯示 Standing 狀態、不要再逐字重複 checklist blocker；沒有 run 時可省略 This run 空區或合併成 Tested fact。手機 390px 此重複使使用者必須捲過同一事實。
3. PoC chain `PocPage.tsx:425-447,451-455`：row 的 WaitingLine 已說 blocker，後方手交表又列同一 hand-over。保留手交表為證據細節，row 只列狀態與需要的前一步／可跳到該表。
4. Report `apps/web/src/pages/ReportPage.tsx:338-346,416-428`：同一非 PASS action 在 reason group 與展開的 check table 再列一次。分組有快速定位價值，可把 names 改成連至單一 check 的摘要，或預設只顯示聚合數並讓表格給詳細文字；勿刪去 recorded reason。
5. Deploy `apps/web/src/pages/DeployPage.tsx:272-319`：Checklist 與緊接的 no-plan/not-approved/no-files/runtime notice 重述每個 gate。保留 checklist 作總覽，警示只給原因和下一步；或將行動連結放進未成立的 checklist row，刪重述的 notice。必須先修上面的 approval 矛盾。

## WORKS／已核對的規則

- `git diff --check b1c0024..cd393f0`：0 錯。來源／lockfile 無新增依賴。對固定 ARTEX 來源版 `5f949de9b40e45f94ffe18f9e902c74b89614d58` 掃新增程式碼 32-token 視窗：13,922 個視窗，ARTEX 2,862 個選取檔，**0 相符**；未見 ARTEX import／標記。這是靜態抽樣，非授權鑑定。
- 同一 Equifax Struts 假環境、同一資料，將 `b1c0024:apps/api/app/poc/trace.py` 以 `git show` 在記憶體載入，與目前 `build_trace` 比較原有 `chain.{passes,objective_reached,order_ok,transfers}` 及每步 status：完全相同（此案 `false/false/false`、兩步 `NOT_TESTED`）。`validator/runner.py` 在本 diff 只增 report host basis 欄位；沒有 verdict 分支變更。假 probe 驗證仍為 `env_build=PASS, behavior_repro=PASS, full_chain=PARTIAL`，沒有因新增 provenance 變成 chain PASS。
- `why.after` 僅讀 temporal，`depends_on` 與 preconditions 僅讀 dependency／plan required predecessors (`provenance.py:35-52,106-126`)：未找到把時間先後推成前置條件的路徑。run quotes 與今日 plan quotes 有標籤；三種 fact 是獨立欄位，substitute/original tag 仍顯示。上述 P1/P2 是「來源解析／稱謂」問題，而不是新 verdict 規則。
- 暫存 FastAPI＋Vite 假環境：PoC、Report、Deploy 與 PoC trace dialog，zh-TW/en × 1440/390，**12 個頁面組合＋4 個 dialog**，0 JS error、0 水平 overflow；dialog 390px `scrollWidth=clientWidth=350`。另以 backend `approval.deployable=false,code=scenario_changed` 重跑同矩陣，確認第 6 點。Report 使用已記錄的 topology；無新邊宣稱 chain PASS。關閉服務後 `lab idle=True, empty=True, stopped=True`。示範的 Equifax plan 仍將 Struts 動作對到 `portal`，不相關第二步是 `not_executable`。
- 英中對應：`i18n:check` 為 1,902 keys、0 hard-coded strings，抽看的新增 waiting/chain/Deploy 文案兩語含義一致；未見缺鍵。上述「order」是**兩語同樣錯的邏輯說法**。

### 測試指令與實際計數

以下皆設 throwaway `HOME/TMPDIR/CR_DATA_DIR`，且以 `subprocess.run` 假函式拒絕 Docker；pytest 關閉 cache。未執行真 Docker/PVE。`pytest` 的 2 deselected 是原任務指定的兩個 real-Docker integration tests。

```sh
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
# 1484 passed, 8 skipped, 2 deselected; 163 subtests passed; 2 warnings
```

Acceptance：相同 `env -i`／`offline()` 包裝，執行 `pytest.main(['-q','-rs','-p','no:cacheprovider','tests/acceptance'])`；**10 passed，2 warnings**。

Playwright：以 `python3 -B` 的暫存目錄 wrapper 設 `CR_E2E_LLM=fixed`、`CR_E2E_API_PORT`／`CR_E2E_WEB_PORT`／`CR_E2E_LLM_PORT` 為 127.0.0.1 空閒埠、`CR_DATA_DIR`／`CR_E2E_ARTIFACTS`／`CR_VITE_CACHE_DIR` 為暫存路徑，於 `apps/web` 執行：

```sh
node_modules/.bin/playwright test e2e/auth.spec.ts e2e/inventory-panel.spec.ts e2e/mobile-rwd.spec.ts e2e/motion.spec.ts e2e/qa-fixes.spec.ts --grep-invert '版本依據與平台閘道' --reporter=list --output=<temporary>/output
# 37 passed, 7 skipped, 0 failed (44 tests)
```

被 grep 排除的是需要真平台資料的「版本依據與平台閘道」測試，未算成 pass；`mobile-rwd.spec.ts` 已包含並執行。前端於 `apps/web` 執行 `npm run typecheck`（exit 0）、`npm run i18n:check`（exit 0；1,902 keys）、`node_modules/.bin/vite build --outDir <temporary>/dist`（exit 0；2,186 modules；大型 chunk 警告）。

## 結案前必修與後續

必修：按交付物綁定 hand-over；補全 chain.why 對真實規則的原因；處理 socket detail 的可洩內容與限制文字；修正 per-host deployed、terminal job waiting、Deploy checklist 的真假；補 analysis/ingest 與 validation 長流程的等待／阻塞。上述驗收後才能重判 `done`。可後續精簡的項目為 P3 五項；沒有需要新增依賴或引入 ARTEX 原碼的理由。

---

## 複審 332a280

範圍：`git diff cd393f0..332a280`、`docs/artex-round3-fixes.md`。仍僅讀來源；本檔是唯一修改的 repository 檔案。**整個 ARTEX rework 的 FINAL verdict：fix first。** 上輪三個 P1 的直接反例已修，但新進度功能有兩處會把另一個／尚未完成的工作標成完成，與 Round 3 的核心要求相反。

### P1 — 新增且阻擋結案

1. **驗證「行為檢查完成」早於真正的攻擊行為探測。** `apps/api/app/validator/runner.py:754,771,899-919` 在初始化幾個字典後，把 stage 從 `behavior` 改為 `paths`；真正決定 `behavior_repro` 的 `_ATTACK_PROBES` 卻在後面的 connection loop 裡執行。受控 Equifax Struts 假探測函式在被呼叫當下讀 `GET /api/validate/{id}/progress` 所用的同一進度紀錄，得到 `behavior=done, paths=running`，但此時 probe 尚未回傳結果；同批最終 `behavior_repro=PASS`。使用者會在證據尚未產生時看見「行為檢查完成」。請按真實程式範圍標階段；行為與路徑若交錯進行，合併或拆成實際可觀察的工作單位，不能用預設階段順序推成完成。原有驗證 verdict 未因此改變。

2. **同情境重疊驗證共享一筆進度，會把仍在執行的批次顯示成已完成。** `apps/api/app/routers/validate.py:25-46` 的鍵固定為 `validation:{scenario_id}`；`apps/api/app/progress.py:44-57,62-71,83-91` 只以該鍵更新／結束，`apps/web/src/pages/ReportPage.tsx:303-311,378-380` 也未持有 run id。兩個允許並行的驗證請求 A、B 同情境：B 後啟動且先結束；在 A 仍處於 `precondition` 時 GET 回 `state=done`，A 真正進到 `environment` 後該紀錄仍是 done，因 `stage()` 不再更新已結束的 B 紀錄。受控雙執行緒重現了這兩次讀值。請為每次驗證產生身份並讓前端只讀自己那批，或以明確互斥／拒絕並行維持一筆真實工作；進度紀錄與收尾須綁同一 run。也要防止下一次開始前讀到上次的 done。

### P2 — 使用者提示位置

- `apps/web/src/i18n/en.ts:1686`、`zh-TW.ts:1685` 的通用失敗文案叫人「看**上方**訊息」；實際 `apps/web/src/pages/ImportPage.tsx:378-389` 與 `ReportPage.tsx:379-381` 都先畫 stage card，後畫錯誤 Notice。390px 失敗畫面實見說明在上、錯誤在下。改成不指定方向的「查看錯誤訊息」，或調整顯示順序；兩語同步。

### 上輪各項結案核對

| 上輪項目 | 複審結果 |
|---|---|
| P1-1 hand-over 同 pair 不同 carried | **已修**。`apps/api/app/poc/provenance.py:50-74` 按 `(from,to,carried)` 逐條取出並消耗記錄；舊反例輸出 `cred: verified=false`、`token: verified=true`，沒有承襲 token 的證實。兩條相同 pair 的 hand-over 同時會出現在 chain.why 的未驗證列表。 |
| P1-2 chain.why 漏連通／誤稱順序 | **已修**。`apps/api/app/poc/chain/validation.py:201-248,305-321` 在判 verdict 的同一次呼叫填 `explain`；舊三步反例 `passes=false`、`disconnected_steps=['a3']`、`complete=true`。無 dependency 時不再說執行時間錯；`out_of_order` 僅針對兩筆現存 run 的時間，`PocPage.tsx:400-424,847-853` 有完整原因及兜底。未加新通過規則。 |
| P1-3 socket detail 洩漏 | **已修到記載的限制**。`apps/api/app/deploy/events.py:160-212` 的 `wire` 不帶 detail；`routers/deploy.py:187-225` 的單一 hand-over gate 逐 frame 審查。以含 `stderr: secret command output` 的失敗事件重測：WebSocket replay 沒有 secret，只含 `has_detail=true`；直接刪 session 後放行的在途 frame 亦只有階段、狀態與 has_detail。新 `GET /api/deploy/s1/stage-details`：instructor **200/no-store** 並有 detail，student **403**，未登入 **401**。Logout 遮蔽在途 frame 的既有測試仍通過。到期／直接刪除後最多一筆已過檢查的**無自由文字** frame 是已記載的限制，可接受。 |
| P2-4 per-host deployed | **已修**。`provenance.py:79-114`：新 plan 主機＋舊 scenario running 紀錄 → `scenario_record_only`、target precondition `unknown`（非 met）；`verified_at_run` 只來自選定 run 的 ownership。 |
| P2-5 terminal waiting | **已修**。`provenance.py:125-160`：無 job、done、failed、cancelled 且無 run 均為 `not_run`；只有 pending/running 為 `waiting`，ended batch 帶實際 job state。 |
| P2-6 Deploy approval | **已修**。`DeployPage.tsx:224-241,277-287` 清單與 Start 使用 backend refusal。假回 `approved=true, deployable=false, code=scenario_changed` 時，zh-TW/en × 1440/390 均顯示「拓樸已核准 ✗」，不再全 ✓。 |
| P2-7 analysis/validation waiting | **有實際進度 UI，但未結案**。`app/progress.py`、`ImportPage.tsx:137-149,370-389`、`ReportPage.tsx:303-311,378-380` 會顯示工作中／失敗階段與未到達；假模型拒絕、假驗證例外兩語兩尺寸共 8 個失敗畫面正確顯示到達／未到達且無水平溢出。然而上述兩個新 P1 使驗證進度仍可說錯。 |
| P3 五項 | **主要刪併已套用**：不可執行的通用 blocker 刪除；trace 無 run 區塊刪除、checklist blocker 不再在 Standing 重述；chain row 不再重述 hand-over；Report 原因 group 留理由與數量、名稱留表格；Deploy 無計畫／無檔 notice 留原因與下一步。見 `provenance.py:141-149`、`PocPage.tsx:315-318,335-360,448-455`、`ReportPage.tsx:343-351,421-437`、`DeployPage.tsx:277-309`。 |

### 最後的冗贅盤點（不影響 verdict）

1. PoC trace `apps/web/src/pages/PocPage.tsx:304-318`：標題 status「未測」、三種事實中的 Tested「未執行」、Standing「未執行」仍重述同一狀態；保留三事實，但無 run 時可省略 Standing 的純狀態，或讓標題 pill 不重複它。Deployed fact 的「沒有執行中的部署紀錄」又在 Target precondition 的 detail 重述；保留後者做待處理依據，前者只顯示「主機未確認」等不同層級的資訊。
2. PoC plan 表 `PocPage.tsx:125-135` 的 Strategy「不可執行」與 Standing「這裡不執行」對同一步仍近義；具體不可執行原因已留在 Strategy，可只在 Standing 顯示需要使用者處理的不同 blocker。
3. Deploy `DeployPage.tsx:277-309` 的未核准／缺檔 checklist 行與緊接 notice 標題仍有少量近義重複；notice 的行動按鈕有用，可把按鈕接在未成立的清單行並移除同義標題。Report 的 reason count 與明細表各有用途；Round 2 手機清單、圖例及 Topology/Flow 已合併的項目未再看到新的重複實作。
4. Import/Report 新進度 `ImportPage.tsx:370-389`、`ReportPage.tsx:378-381` 的 Busy spinner 與目前階段 spinner 會同時顯示；保留 elapsed timer 與階段名稱，只需一個動態指示。

### DOES IT WORK：指令、數量、介面與界線

- 全量 pytest：**1500 passed、8 skipped、2 deselected、166 subtests passed、2 warnings**（126.88s）。執行本檔前段「測試指令」的完整 `env -i ... python - <<'PY' ... pytest.main(['-q','-rs','-p','no:cacheprovider', '--deselect='+f+'LocalComposeIntegrationTests::test_two_container_up_status_validate_down', '--deselect='+f+'HostIsolationIntegrationTests::test_container_on_generated_lab_network_cannot_reach_a_host_service']) ... PY`，原指令與 Docker 拒絕 wrapper 不變；8 skipped 包含 7 真 Docker、1 PVE。
- Acceptance：同一 `env -i`／Docker 拒絕 wrapper，`pytest.main(['-q','-rs','-p','no:cacheprovider','tests/acceptance'])`：**10 passed、2 warnings**（11.74s）。
- Playwright：本檔前段的暫存目錄＋固定假 LLM wrapper，`node_modules/.bin/playwright test e2e/auth.spec.ts e2e/inventory-panel.spec.ts e2e/mobile-rwd.spec.ts e2e/motion.spec.ts e2e/qa-fixes.spec.ts --grep-invert '版本依據與平台閘道' --reporter=list --output=<temporary>/output`：**37 passed、7 skipped、0 failed**（44 個，46.8s）。7 跳過的固定平台狀態案例未冒充成功；含 360/390/430px 手機檢查。
- `cd apps/web` 後 `npm run typecheck`、`npm run i18n:check`、`node_modules/.bin/vite build --outDir <temporary>/dist`：**3/3 exit 0**；i18n **1941 keys／48 source files／0 hard-coded strings**，3 個既有 hint 鍵可能未引用；Vite **2186 modules**，只有既有大型 chunk 警告。
- 暫存 FastAPI＋build 後靜態 Web，固定 Equifax 假環境：**Import、PoC、Report、Deploy × zh-TW/en × 1440/390 = 16 頁面視圖**，另 PoC trace dialog 4 視圖，0 JS exception、0 全頁水平 overflow；dialog 手機 `scrollWidth=clientWidth=350`。Import/Report 的假失敗各 4 視圖，stage/card 0 水平 overflow；Deploy stale approval 4 視圖。暫存服務停止、假 lab 清空；未連真 Docker/PVE。新增英中訊息相互對應，未見缺鍵。
- 在記憶體執行 `git show cd393f0:apps/api/app/validator/runner.py` 與舊 trace 模組，對同一假 Equifax 資料比新舊 report levels／14 check verdicts／fidelity 類別及 trace 的 chain／步驟 verdict：**全相同**；兩版均 `env_build=PASS, behavior_repro=PASS, full_chain=PARTIAL`。新 `validate_chain(explain=...)` 只填原因，原判定回傳碼與不帶 explain 的呼叫一致；`progress.stage()` 無改 verdict 分支。來源 `git diff --check cd393f0..332a280` 通過，無 package/lock/requirements 變更。固定 ARTEX 版 `5f949de9` 的 32-token 靜態比對：本 diff 新增程式片段 **12,959** 個視窗、ARTEX 選取檔 **2,862** 個、**0 命中**（字面抽樣，非法律鑑定）。

### 後續

先修兩個進度 P1 並補「攻擊 probe 尚未結束」與「兩次同情境重疊」的驗收測試，再改錯誤提示方向。其後可做上列 P3 文案精簡。**可帶入部署維運的 follow-up**：`app/progress.py:23-26,95-117` 的 stage records 只存在單一 server process、最多 200 筆；重啟／多 worker 查不到舊紀錄時須顯示「無紀錄」，不得補造已完成階段。這個保存界線本身可接受，但每批身份與讀取一致性必須先修。

---

## 複審 f353ae1

範圍：`git diff 332a280..f353ae1`、`docs/artex-round3-fixes.md` 第二部分。來源唯讀；本節是唯一 repository 修改。**Rounds 1–3 FINAL verdict：fix first。** 上輪兩個 P1 的直接反例已關閉，但新增的保留上限使「每批只改自己的進度」仍可被打破。

### P1 — 結案前必修

1. **進度紀錄逐出後，舊請求能結束另一請求的同名紀錄。** `apps/api/app/progress.py:26-30,41-72,75-105` 以字串 key 放入最多 200 筆的 `_records`，逐出最舊者；`stage()` 與 `_end()` 也只按這個字串查表，沒有核對建立紀錄的請求。受控雙執行緒重現：A 以 `validation:s1:run00001` 開始並停在 `precondition`；200 個其他紀錄逐出 A；B 以**同一 ID**開始並仍在 `precondition`；A 進入 `environment` 並結束。此時 B 仍在執行，`progress.read` 卻回 `state=done`，`precondition=done`、`environment=done`、其餘 `not_reached`。A 寫了 B 的紀錄；被逐出後重用的 ID 也不再符合「重用 ID 不記錄」。路由 `apps/api/app/routers/validate.py:25-39` 不禁止這個情況。請讓 active record 不能被逐出，且讓每次 `stage/fail/_end` 綁到建立時的紀錄實體或 generation；重新使用已發出的 ID 也必須有明確拒絕／保留策略。補「逐出＋同名重疊」測試，不能只測兩個不同 ID 與尚在表內的重用。

### P2 — API 契約邊界

2. **路由接受的最長 ID 無法記錄進度。** 情境 ID 最長 48 字 (`apps/api/app/iac/generator.py:21`)，`progress_id` 最長 64 字 (`apps/api/app/routers/validate.py:21-39`)；合成的 `validation:`＋48＋`:`＋64 是 **124** 字，卻超過 `progress.py:26,37-47` 的 96 字內部限制，`track()` 靜默跳過記錄，GET 只會回 `state:none`。瀏覽器目前產生 32 字 hex，所以正常頁面沒有遇到；API 呼叫者使用路由承諾的長度會遇到。請讓路由限制與內部 key 長度一致，或把 ID 作不碰撞的固定長度編碼。

### 已關閉的項目與反例核對

| 上輪項目 | 複審結果 |
|---|---|
| P1 驗證 stage 過早標完成 | **直接反例已修**。`apps/api/app/validator/runner.py:754-775,909-919,1013` 合併交錯的連線／行為／隔離工作為 `probes`，最後一項探測後才到 `rollup`。假 Equifax Struts probe **在自己的呼叫中**讀進度：`precondition=done, environment=done, probes=running, rollup=not_reached`；回傳後四階段才全 done。容量逐出反例另見 P1。 |
| P1 同情境並行批次共用紀錄 | **一般並行已修，容量邊界未修**。頁面在 `apps/web/src/pages/ReportPage.tsx:303-313` 產生每批 32 字 hex，只讀自己的 `/progress/{progress_id}`；兩個不同 ID 的受控並行，先結束 B 時 A 仍為 running；表內同名重用不覆寫原紀錄。逐出後則有上述跨批寫入。 |
| P2 錯誤訊息誤稱在「上方」 | **已修**。`apps/web/src/i18n/en.ts:1674`、`zh-TW.ts:1673` 均說「查看錯誤訊息」，不指定方向；假失敗 Import/Report 的英中 1440/390 共 8 視圖皆能讀到相應失敗階段與未到達階段。 |
| P3 四項刪併 | **已套用，未丟必要資訊**。PoC 無 run 的 Standing 不再重複狀態、Target precondition 不再重述 Deployed fact (`PocPage.tsx:317-321`,`Waiting.tsx:69-78`)；不可執行的 Standing 為「—」，具體理由留在 Method (`PocPage.tsx:125-136`)；Deploy 未成立清單列直接帶原因與行動，無計畫／未核准／缺檔 notice 僅在沒有清單的 running 狀態顯示 (`DeployPage.tsx:282-313`)；stage 只在 elapsed Busy 有動態 spinner (`Waiting.tsx:138-156`)。Report 的原因數與 check 明細仍各提供摘要與證據。 |

### DOES IT WORK、規則與介面

- 全量 pytest **1503 passed、8 skipped、2 deselected、166 subtests passed、2 warnings**（138.56s）；acceptance **10 passed、2 warnings**。8 skipped 是 1 個需 PVE、7 個需真 Docker；2 deselected 是指定的 real-Docker integration tests。兩者用暫存 `HOME/TMPDIR/CR_DATA_DIR`、關閉 pytest cache，`subprocess.run` wrapper 對 `docker` 回 127，沒有接觸真 Docker/PVE。
- Playwright **37 passed、7 skipped、0 failed**（44 tests，47.1s），含 `mobile-rwd.spec.ts`。7 skipped 是既有平台狀態案例；排除需要真平台資料的「版本依據與平台閘道」。固定假 LLM，API/Web 僅綁 `127.0.0.1`，所有測試輸出在暫存目錄。
- `apps/web` 的 `npm run typecheck`、`npm run i18n:check`、`node_modules/.bin/vite build --outDir <temporary>/dist` **3/3 exit 0**；i18n **1940 keys／48 source files／0 hard-coded strings**，3 個既有 hint 鍵可能未引用；Vite **2186 modules**，只有大型 chunk 警告。
- 暫存 FastAPI＋build 靜態 Web／固定 Equifax 假環境：**Import、Report、Deploy × zh-TW/en × 1440/390 = 12 視圖**，0 JS exception、0 全頁水平 overflow；Import/Report 假失敗 **8 視圖**的 stage 卡正確顯示 failed/not reached、雙語沒有缺鍵。截圖亦人工查看了手機與桌面的表單、報告圖與部署圖；無新裁切或重疊。假 lab 清空、服務停止。結果三層是 `env_build=PASS, behavior_repro=PASS, full_chain=PARTIAL`；沒有把有一個重現步驟說成整鏈通過。
- 在同一假 Equifax 資料下，把 `332a280:apps/api/app/validator/runner.py` 從 `git show` 載入記憶體與目前版逐項比較：**三層 level、14 個 check verdict、fidelity 全相同**。`progress.stage()` 新增位置未改任何 verdict 分支。`git diff --check 332a280..f353ae1` 0 錯，無 package/lock/requirements 變更；ARTEX 固定版 `5f949de9` 的 32-token 靜態比對，本次新增程式 **2012** 個視窗、ARTEX 選取檔 **2862** 個，**0 命中**。這是程式碼字面抽樣，非法律鑑定。

實際執行的指令（以下在 repository root；Python wrapper 避開真 Docker 且把資料寫到暫存目錄）：

```sh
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
cd ../..
git diff --check 332a280..f353ae1
```

### 冗贅與整體 follow-up

本輪四項重複已刪併；PoC／Trace 的三種 fact、Report 的原因計數與明細、Deploy 的起始清單與執行狀態各承擔不同判斷，**目前未見仍應刪除而不損失資訊的重複欄位或文案**。若再精簡，須以實際畫面測試保留原產品／替代品、已部署／已測試及整鏈規則的區別，不宜只按字面相似刪除。

整體唯一 follow-up 清單：**結案前**修復 P1 的逐出／重用跨批污染並補容量邊界測試；**契約修正**對齊可接受的情境與進度 ID 長度；**維運**處理 `apps/api/app/progress.py:23-29,108-130` 目前只在單一 server process、只保留最多 200 筆的限制（重啟或多 worker 可能讀不到，應顯示無紀錄且絕不可補造完成階段）。其他 Rounds 1–3 的已修項目沒有重新出現的反例。

---

## 複審 11fc6f6

範圍：`git diff f353ae1..11fc6f6`、`docs/artex-round3-fixes.md` 第三部分。來源唯讀；本節是唯一 repository 修改。**Rounds 1–3 FINAL verdict：done。** 上輪 P1 的「舊批次把新批次標為完成」不能再由容量逐出造成；上輪 P2 的路由／內部鍵長矛盾也已關閉。以下記憶體保留界線需作為限制告知使用者與維運者。

### 兩項必修的複審與破壞性測試

| 項目 | 結果 |
|---|---|
| P1 每批只寫自己的紀錄 | **已修**。`apps/api/app/progress.py:33-38,49-90,93-124` 的 context 持有建立時的 **record object**；`stage/fail/_end` 不再按 ID 重查表。`_open` 只逐出已結束紀錄；全部仍在執行時回 `None`，不會逐出任何 active record。在獨立程序把上限縮成 3，A 執行中、8 個其他批次先後結束：A 仍為 `running` 且在表內；B 重用 A 的 ID，B 的 stage 不寫入 A；A 自己才把兩階段結束。新增的 `test_a_request_writes_only_to_the_record_it_opened_even_when_its_id_names_a_newer_one` 更強制移除 A 的表項，讓 B 同名開新 object，A 的後續寫入／結束也沒有碰 B。 |
| P2 ID 與 422 | **已修**。`progress.py:27-31,45-46,74-79` 的內部上限是 160；路由可產生的最長 validation key 是 124。獨立邊界測試：124、160 字可記錄，161 字 `track` 拒絕。`apps/api/app/routers/validate.py:21-47`、`routers/ingest.py:72-90` 都在讀寫前檢查 ID，超出可接受長度回 422。新增路由測試用 48 字情境＋64 字 progress ID，POST 之後 GET 讀到同一筆 failed/precondition/not_deployed；65 字 progress ID 的 POST/GET 與 analysis 均回 422。 |

**保留界線（不阻擋 verdict）**：`progress.py:49-66,127-149` 只記住表內 ID。已**結束**的 A 被逐出後，GET A 先回 `state:none`；若請求者刻意再次送相同 ID，會建立新紀錄。獨立縮小上限的重現得到「A 逐出後 none；同 ID 新批次 done」。所以「重用 ID 不開新紀錄」只在原 ID **仍保留於表內**時成立，不能聲稱跨逐出或重啟永久成立。正常 Report 頁每批使用新產生的 128-bit 隨機 ID (`apps/web/src/pages/ReportPage.tsx:303-313`)；進度不參與 verdict、證據或 chain 的判定。另以 3 筆全為 running 重測，新批次進度為 `state:none`、既有三筆未被逐出；正式上限為 200。此時長請求仍可執行，頁面只有 Busy 而沒有 stage，**不會憑空顯示已完成**。若將來要求永久 ID 不重用或全容量仍有進度，需另設持久 ID 歷史／容量回應；目前按「單程序、最新 200 筆」接受。

### DOES IT WORK／矛盾／冗贅

- 全量 pytest：**1507 passed、8 skipped、2 deselected、166 subtests passed、2 warnings**（126.12s）。Acceptance：**10 passed、2 warnings**（11.76s）。執行上節已完整列出的兩個 `env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONDONTWRITEBYTECODE=1 python - <<'PY' ... pytest.main(...) ... PY` 指令，`pytest.main` 參數分別為 `['-q','-rs','-p','no:cacheprovider', <兩個 real-Docker test 的 --deselect>]` 與 `['-q','-rs','-p','no:cacheprovider','tests/acceptance']`；本次 wrapper 原樣重用，暫存 HOME/TMPDIR/CR_DATA_DIR、拒絕 Docker。8 skipped 為 7 個真 Docker、1 個 PVE；2 deselected 為指定的 real-Docker integration tests。
- Playwright：同上節的 `python3 -B` 暫存 wrapper 原樣重跑 `node_modules/.bin/playwright test e2e/auth.spec.ts e2e/inventory-panel.spec.ts e2e/mobile-rwd.spec.ts e2e/motion.spec.ts e2e/qa-fixes.spec.ts --grep-invert '版本依據與平台閘道' --reporter=list --output=<temporary>/output`：**37 passed、7 skipped、0 failed**（46.8s）。固定假 LLM；API/Web 僅在 127.0.0.1。這 7 個 skipped 是固定平台狀態案例。
- 額外重跑上節的 `cd apps/web`、`npm run typecheck`、`npm run i18n:check`、`node_modules/.bin/vite build --outDir <temporary>/dist`：**3/3 exit 0**；i18n **1940 keys／48 files／0 hard-coded strings**，build **2186 modules**。本 commit 沒有 web 檔、locale、package/lock 或 verdict 邏輯變更；前輪雙語 1440/390 視覺檢查仍適用。驗證 stage 只記真實抵達的程式點，無新 precondition／chain 規則。
- `git diff --check f353ae1..11fc6f6`：0 錯。固定 ARTEX 版 `5f949de9` 的 32-token 靜態比對：本次新增程式 **2024** 個視窗、ARTEX 選取檔 **2862** 個、**0 命中**；沒有 ARTEX import 或新依賴。這是字面抽樣，非法律鑑定。
- **矛盾**：沒有發現新 trace／plan／IR／run／verdict 矛盾；需把上面的 ID 保留界線說準，特別是 `progress.py:52-54` 已明示「在表內」與「全在執行則不記錄」，但 `routers/validate.py:25-29`／`routers/ingest.py:72-76` 的「不可記錄的 ID 一律拒絕」若被讀成容量保證則太寬。422 保證的是**格式／鍵長不合法**，不是滿載或已保留 ID；進度缺失應保持 `none`，不可推成 done。
- **冗贅**：本次只改後端進度與路由，PoC、Report、Deploy、Trace 的 UI 沒有新增面板、標籤或文案。上輪已刪併的項目未回歸；目前沒有需要再刪／合併而不損失三種 fact、整鏈原因或起始閘資訊的項目。

### 給產品負責人的單一後續清單

1. **已接受的限制**：進度只存單一 API process、最多 200 筆；重啟／多 worker 查到的可能是 `none`。200 筆全在執行時新批次沒有 stage；已結束紀錄逐出後同 ID 可再用。這些情況不能補造已完成階段。單次模型呼叫內也只有實際程式點的粗粒度 stage。Round 2 已記載的 WebSocket 限制仍是：直接刪除／到期後，已通過 transport gate 的一筆**無自由文字** frame 可能送達；stage detail 僅走 instructor-only、no-store HTTP。
2. **未在本次沙盒實跑**：真 Docker／Compose、Proxmox、實際脆弱靶、真代理／外部 LLM、真網路部署與其端到端證據鏈；上述 8 skipped、2 deselected 與 Playwright 7 skipped 不算通過。交付前由有權限的環境執行相應 live 驗收並核對 evidence/hash、socket 終止與多 worker 進度行為。
