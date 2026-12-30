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
