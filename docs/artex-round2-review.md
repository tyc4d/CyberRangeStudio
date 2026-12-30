# ARTEX Round 2 複查（d811ef3、9724a5a）

範圍：`ce77c85..9724a5a`，對照 `docs/artex-reference-brief.md` Round 2、`docs/artex-gap-analysis.md` Round 2 及 `docs/artex-round1-fixes.md` 第六部分。只讀取原始碼；僅本檔是工作樹新增檔案。沒有連接真實 Docker、Proxmox，也沒有啟動其他 agent。

**結論：fix first。** WebSocket 登出邊界仍可漏出一筆事件，Report 圖會把舊 run 的結果誤貼到今日 plan；390px 的 Deploy 觸控驗收也失敗。其餘通過的測試不能覆蓋這三個問題。

## P1 — 修妥後再進 Round 3

1. **登出成功後，既有 socket 仍可收到事件。** `apps/api/app/deploy/events.py:190-203` 的 `gate.acquire(timeout=5)` 若等不到發送完成，就把 socket 標為 revoked 並讓 logout 回傳；`apps/api/app/routers/deploy.py:166-172` 已經持鎖的 `send_json` 隨後仍可完成。使用臨時資料目錄、TestClient、假 `send_json` 暫停 `run_started`，測得 logout **HTTP 200，5.02 秒，session 已失效**，放開發送後 socket **收到 `run_started`，之後才以 1008 關閉**。這直接違反「登出後不再送事件」；平常的撤銷、replay 二次檢查、15 秒閒置檢查已有實作，但 5 秒超時分支沒有保障。修法須讓 logout 成功與送出完成／socket 關閉形成可驗證的順序；不能僅改短等待或再加一次發送前檢查。

2. **Report 圖的主機及檢查結果沒有綁在同一份 run。** `apps/web/src/pages/ReportPage.tsx:193-217` 從*目前*的 `ir.environment_plan` 畫主機和邊，卻用舊 report 的 `steps.host_ref` 畫主機狀態，並以 `connectivity-1`、`segmentation-1` 等**位置索引**套舊檢查。獨立瀏覽器反例：報告當時記錄 `portal` 與兩條 PASS 連線；攔截 GET scenario，把今日 plan 的 `portal` 改為 `replacement`，保持路徑數和順序。圖只畫 `replacement`，三台主機都說「沒有步驟以此主機為目標」；今日的 replacement 連線卻顯示舊 `portal` 的 PASS。`rp.g.note`（`apps/web/src/i18n/zh-TW.ts:1658`、`en.ts:1659`）坦承拓樸來自今日 plan，但這不能使「驗證結果圖」上的 PASS 有效。應保存／引用 run 當時的拓樸，按端點、協定、埠及 run 身分綁定檢查；無法還原的舊結果應明確停用圖面狀態，不能以新 plan 的索引代替。圖上的線不宣稱整條攻擊鏈 PASS，這項界線仍成立。

## P2 — 圖面及互動

3. **390px Deploy 圖有不可讀、不可點的小物件；改過的手機 e2e 仍失敗。** `apps/web/src/components/ScenarioGraph.tsx:147,347-357` 固定 270px 主機卡與大範圍布局，再 `fitView` 壓進手機寬度；`apps/web/src/styles/theme.css:972,979` 的 44px zone 按鈕也一起縮小。16 個頁面視圖中，390px 的 Topology、Deploy、Report 縮放約 **0.24–0.265**，卡片文字讀不到；`e2e/mobile-rwd.spec.ts:215-225` 的 `/deploy` 44px 觸控檢查失敗，實測 zone toggle **15.288×15.288px**，其他節點高度約 31–41px。手機下方完整主機清單可開細節，卻沒有解除圖本身的小觸控目標。改為手機可讀的平移/縮放初始倍率，或手機僅用可點的摘要與清單、停止把縮小圖作為互動入口；重跑該 e2e。全頁沒有水平溢出。

4. **Deploy 的存取規則數恆為零。** `apps/web/src/pages/DeployPage.tsx:253-257,314-320` 及 `apps/web/src/pages/PlacementPanel.tsx:73,135-145` 重建圖用 plan 時漏掉 `access_rules`；`apps/web/src/components/ScenarioGraph.tsx:210-211,69-77` 因此顯示 `Default deny · 0 allow rules`，即使 Topology 的原 plan 有 allow 規則。傳入完整且同一版本的 plan，並檢查 gateway 數與 Topology 一致。

5. **折疊會藏掉允許／阻擋路徑，平行路徑互相遮蓋。** `apps/web/src/components/ScenarioGraph.tsx:231-251` 把同一折疊網段內的兩端解析成同一節點後直接丟棄；不同 allowed/blocked 路徑解析到同一對網段時共用 Bezier 軌跡和標籤位置。實測 Equifax 圖的兩個網段收合後，7 條邊變 5 條，同網段 `tcp/5432` 允許路徑不見，跨網段 allowed/blocked 線重疊；圖會把仍需審閱的路徑藏起來。折疊盒至少顯示隱藏路徑的 allowed/blocked 數量，平行邊分開排放；不要讓紅線蓋掉藍線。`apps/web/src/components/ScenarioGraph.tsx:223-228` 還會在主機的主要網段折疊時省略其第二網段的隸屬線。

6. **部署狀態變更會把操作中的視角重設。** `apps/web/src/components/ScenarioGraph.tsx:313-317,347-358` 將每個 host/edge 狀態文字放進 ReactFlow 的 `key`，每次狀態輪詢更新都重建元件。Deploy 桌面圖放大後，用假部署事件更新狀態，viewport 由 `scale(1.05049)` 跳回 `scale(0.875407)`，pan 亦丟失。初次載入、切換計畫或按「重設」才應 fit；即時狀態應更新節點／邊資料並保留視角。細節面板開關導致 fit 屬版面變動，可接受，但也應避免打斷正在放大的使用者。

7. **相同數量的新 plan 在 Deploy 可沿用舊圖。** `apps/web/src/pages/PlacementPanel.tsx:73,135` 只把主機、網段及路徑的**數量**組成 `planKey`；`apps/web/src/components/ScenarioGraph.tsx:347-349` 用 `defaultNodes/defaultEdges`，key 不變時 ReactFlow 不會套新資料。若目前頁面收到主機名稱、網段、連線或 runtime 變更而數量不變，圖與上層資料可分歧。改用 plan 版本／內容摘要，或改受控 nodes/edges。這是原始碼可推導的未覆蓋路徑，未在瀏覽器重現。

## P3 — 可刪／可合併的重複內容

- `apps/web/src/pages/ReportPage.tsx:216-217` 與 `apps/web/src/i18n/zh-TW.ts:1658-1659`、`en.ts:1659-1660`：圖上說明和 legend 都講「線色是單一檢查」。合併成一處，保留「不代表攻擊鏈通過」；待 P1 修好後移除「今日 plan + 舊 run」的說明。
- `apps/web/src/components/ScenarioGraph.tsx:366-379`：手機同時給微縮主機卡和全尺寸主機清單，主機名稱、型態、狀態重複。清單現在是唯一可讀入口，先保留清單；解決 P2 後在手機停用／隱藏微縮卡的互動，或改成真正可讀且可點的圖，再刪清單。
- `apps/web/src/pages/ReportPage.tsx:218-229,236-252,391-394`：選中主機後的檢查列，與下方各 level 的表格再列一次狀態、名稱、Trace。合併為從主機細節跳到對應表格列，或只在一處保留完整列；仍須保留依主機找檢查和開 Trace 的能力。
- `apps/web/src/pages/PlacementPanel.tsx:109-113` 與 `apps/web/src/i18n/zh-TW.ts:908`、`en.ts:909`：`pl.desc` 再說「依網段列主機」，網段與主機已直接可見。刪描述及兩個 locale 鍵；標題和實際部署位置仍保留。
- `apps/web/src/components/ScenarioGraph.tsx:379`：桌面版全部網段收合時仍顯示「點選主機查看詳細資料」，此時沒有可點主機。全部收合時隱藏提示，或改為「先展開網段」。手機版已有清單，CSS 隱藏該提示。
- `apps/web/src/components/ScenarioGraph.tsx:299,301`、`apps/web/src/pages/PlacementPanel.tsx:135`：`hostClass="placement-host"` 只加上 class，沒有對應樣式或其他用途；刪 prop 和 class。`apps/web/src/styles/theme.css:912` 的 `.legend-dot` 無呼叫端，可刪。

Topology 圖的路徑和下方核准清單（`apps/web/src/pages/TopologyPage.tsx:90-123`）有相同端點，但清單另有每條原因及核准用途；現階段不建議刪。Deploy 的容器表在折疊的技術細節內，提供健康狀態和平台 gateway，並非單純的圖複本。Flow 圖例常列 dependency 與 time order 是必要區分。

## 已驗證的邊界與可行性

- 以一次性 CR_DATA_DIR、假 runtime/probe、127.0.0.1 瀏覽器環境開啟 **Topology、Deploy、Report、Flow × zh-TW/en × 1440/390 = 16 視圖**。16/16 可開啟，0 前端例外、0 全頁水平溢出；三個 plan 圖可開關主機細節、展開/收合網段，Flow 精簡卡可開關；桌面沒有主機卡重疊。390px 的卡片雖無溢出但很小。Equifax Struts 假 probe 的環境／行為 PASS、chain PARTIAL，沒有用圖邊或單一成功推定整鏈 PASS。
- `ScenarioGraph.tsx:37-45,99-108,161-175,203-228` 的 VM/container 字樣、網段歸屬、其他網段線、allowed/blocked 線來自傳入 plan；Topology 和 Report 傳入完整 plan。Report 的 run 綁定除上述 P1 外不成立；Deploy 的 access rules 除上述 P2 外不成立。`apps/web/src/lib/deployState.ts:17-24` 只把 runtime 回報的本主機 state 顯示為部署狀態，沒有以整體 running 猜每台主機。色調 `ok/warn/err/muted` 共用 `apps/web/src/lib/palette.ts:10-12`；頁面用文字區分「部署狀態」與「單一驗證檢查」。zh-TW/en 新圖文案鍵成對，未見語意相反的翻譯。
- Flow 的 `apps/web/src/pages/FlowPage.tsx:268-286,416-440,703-721` 依 `Relation.kind` 畫實線 dependency 和虛線 temporal；新增關係時種類是明確選擇，沒有由時間順序自動升格依賴。沒有偵測到無限循環動畫。
- `git diff --check ce77c85..9724a5a` 通過。`git diff --name-only ce77c85..9724a5a` 沒有 `package.json`、lockfile 或 vendor 變動；仍用既有 `reactflow` 11.11.4。對 ARTEX 指定 commit `5f949de9` 的靜態 32-token 視窗比對：本輪新增 `apps/`、`packages/` 共 **14,231** 個不同視窗，ARTEX **3,044** 個檔案（其中 **2,862** 個原始碼／設定檔），**0 命中**；這是字面片段檢查，不能證明所有程式來源。

## 執行命令與結果

所有測試使用暫存 HOME/CR_DATA_DIR，阻斷子程序中的 Docker 命令；真 Docker/PVE 測試沒有執行。接受測試包含在全量 pytest 中，另外單跑確認。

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

結果：**1473 passed、8 skipped、2 deselected、163 subtests passed、2 warnings；125.80s**。略過項目為 7 個真 Docker 和 1 個 PVE e2e。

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

結果：**10 passed、2 warnings；12.01s**。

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

結果：**3/3 exit 0**。i18n **1809** 鍵、**47** 原始檔、**0** 硬編碼字串；有 3 個舊 `ia.scope.*.hint` 未使用鍵。Vite 處理 **2185** modules、2.31s；main JS **895.46kB**，有 chunk size warning。

Playwright 在臨時埠啟動 fake API/web/LLM，臨時 artifacts，執行下列命令；`--grep-invert` 的一組測試需要實際 Proxmox，故排除。

```bash
cd apps/web
node_modules/.bin/playwright test e2e/auth.spec.ts e2e/inventory-panel.spec.ts e2e/mobile-rwd.spec.ts e2e/motion.spec.ts e2e/qa-fixes.spec.ts --grep-invert '版本依據與平台閘道' --reporter=list --output=<temporary-output-dir>
```

結果：**36 passed、1 failed、7 skipped；47.7s**。失敗是 `e2e/mobile-rwd.spec.ts:215-225` 的 `/deploy` 44px 觸控目標；針對它單跑：

```bash
cd apps/web
node_modules/.bin/playwright test e2e/mobile-rwd.spec.ts --grep 'controls are at least 44px on /deploy' --reporter=list --output=<temporary-output-dir>
```

結果：**0 passed、1 failed**，同一失敗。`<temporary-output-dir>` 是每次 Python 暫存目錄的實際路徑；兩次使用相同的 fake 伺服器啟動方式和臨時 CR_DATA_DIR，沒有沿用真實環境。另用 TestClient 暫停 `WebSocket.send_json` 的競態探針 **1/1** 重現登出後事件，並用 Playwright 攔截 scenario GET 的變更 plan 探針 **1/1** 重現 Report 錯置；16 視圖檢查和折疊/狀態變更檢查如上。

以上 Playwright 命令的 `<temporary-output-dir>` 由下列實際執行的 wrapper 產生；wrapper 同時指定臨時埠、資料、瀏覽器與假 LLM：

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

針對失敗檢查單跑的實際 wrapper：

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
    cmd=['node_modules/.bin/playwright','test','e2e/mobile-rwd.spec.ts','--grep','controls are at least 44px on /deploy','--reporter=list','--output='+str(root/'output')]
    print('CMD', ' '.join(cmd),flush=True)
    print('PORTS',api,web,llm,flush=True)
    raise SystemExit(subprocess.call(cmd,cwd='apps/web',env=env,timeout=540))
PY
```

## 複審 b1c0024

範圍：`9724a5a..b1c0024`（`636702c` backend、`b1c0024` web），對照 `docs/artex-round2-fixes.md`。仍只讀取原始碼；本節只附加到本 review。沒有真 Docker／Proxmox，也沒有 agent。

**結論：fix first。** Report 的 run 拓樸與路徑檢查綁定、手機可點性、Deploy 規則數、收合計數、狀態更新保留視角都已修好；但 WebSocket 仍在「無法取消的發送超過 30 秒」和「session 直接失效時已有發送在途」兩條路徑外送事件。手機列也漏掉桌面卡上的來源／版本依據。

### P1 — WebSocket 撤銷後仍有可外送的路徑

**30 秒確認等待的結果被忽略。** `apps/api/app/deploy/events.py:152-164,204-241` 在撤銷時標記 revoked、排除訂閱並取消 sender，然後 `record.stopped.wait(REVOKE_CONFIRM_SECONDS)`；無論 `wait` 回傳真或假都返回成功。若傳輸中的 `send_json` 不接受取消，`apps/api/app/routers/deploy.py:166-180` 已進入的發送會繼續。使用原本的 **30 秒** 值，TestClient 內以 `anyio.CancelScope(shield=True)` 模擬不可取消的發送：登出回 **HTTP 200，30.02 秒，session 已失效**；再解除阻塞，socket **收到 `run_started`**。可取消的 `asyncio.sleep` 情形如新增測試所驗證，會及時取消；本反例驗證的是被忽略的 timeout 分支。登出成功前須確定該發送已結束，或確定底層 socket 已關閉且不能再送；等待到期不得當作已確認。

**非 logout 的 session 失效也有在途競態。** `apps/api/app/routers/deploy.py:163-180` 只在 `send_json` 前查 `instructor_session`；直接 `store_auth.delete_session(token)` 不呼叫 `events.revoke_session`（`apps/api/app/routers/auth.py:63-67` 只有 logout 呼叫）。將 `run_started` 暫停在 `send_json`，刪 session 回 `True`、查詢已不存在，再放開發送，socket 收到 `run_started`。這重開了 Round 1 的「刪除／到期後不得送事件」邊界；閒置 15 秒重查和下一筆事件前重查無法攔住已在途的發送。需要讓所有 session 失效途徑終止既有發送，並測這個精確時序。

### P2 — 手機資訊與報告變更提示

1. **手機主機列遺失桌面卡的重要依據，點開細節也看不到。** 桌面 `apps/web/src/components/ScenarioGraph.tsx:104-127` 顯示版本依據 `BasisTag`、實際版本、推定入口、原埠移動、不能部署、機器產生標記及替代依據提示；手機 `PhoneOutline` 的主機列（`ScenarioGraph.tsx:364-375`）只列角色、VM/container、替代原品、另一網段與狀態，`HostDetail`（`ScenarioGraph.tsx:303-327`）也未補版本依據、埠移動等資訊。Equifax 桌面 Topology 的 portal 卡明示「Assumed version」，390px 列和細節沒有。另 `apps/api/app/validator/runner.py:109-123` 的 Report 快照主機白名單沒收 `version_basis`、`deployed_version`、`exposure_basis`，因此 Report 桌面卡也無法顯示當次 run 的這些依據。這些是產品誠實度資訊；手機版與 Report 快照應各保留一處可讀的同義標記／欄位，尤其假設版本與替代埠，不必把桌面所有 tag 原樣複製。

2. **只改網段邊界時，Report 圖不提示「今日 plan 已不同」。** `apps/web/src/pages/ReportPage.tsx:194-199,229-234` 的 `topologyKey` 比主機與路徑，沒有比較 `networks[].segment` 或 `networks[].internal`。瀏覽器把今日 plan 的 `scenario-internal` 改名並改成非隔離，圖正確保留 run 的舊網段，卻沒有 `result-graph-changed` 提示（**0**）。應把網段 ID、名稱、隔離狀態及 gateway allow count 納入差異判斷。圖本身沒有混用今日 plan，這是提示缺口。

### P3 — 尚可減的重複與名稱

- `apps/web/src/components/ScenarioGraph.tsx:450` 的手機圖例仍說「同一主機只畫一次」；手機沒有圖，`ScenarioGraph.tsx:372` 的「同時屬於／Also on」已直接列出另一網段。手機隱藏該圖例文字，保留每台主機的隸屬欄位。中英兩版同一處刪。
- `apps/web/src/pages/ReportPage.tsx:231-234` 與 `apps/web/src/i18n/en.ts:1665`、`zh-TW.ts:1664` 仍稱「驗證結果圖／Validation result graph」，390px 實際是主機及路徑列。用兩種版面都成立的標題，例如「驗證結果概覽」，合併手機與桌面命名。
- `apps/web/src/pages/ReportPage.tsx:235-245,253-268` 的主機細節只留下可開 Trace 的檢查名，表格保留狀態和觀察；這個少量重複可接受，因為是依主機找同一筆檢查的入口。Topology 的核准路徑表、Deploy 摺疊技術表、Flow 的 dependency/time order 圖例仍有各自必要資訊，不建議刪。

### 上輪逐項核對

| 上輪項目 | 結果 |
|---|---|
| P1 socket 登出後零外送 | **未結案**：一般可取消的發送已修；30 秒等待超時與直接刪除 session 的在途發送仍漏出。 |
| P1 Report run 拓樸與路徑綁定 | **主體結案**：`apps/api/app/validator/runner.py:109-123,1179-1185` 存 run 快照；`apps/web/src/pages/ReportPage.tsx:206-234` 僅畫快照。把今日 plan 的 portal 換成新 VM replacement 並多加連線，Report 仍只畫舊 portal，變更提示出現；分別改錯 check 的來源、目標、埠、協定，`tcp/8080 · Pass` 均退為無結果的 `tcp/8080`；舊報告沒有快照時不畫圖。網段變更提示缺口見 P2。 |
| P2 手機圖太小、觸控失敗 | **可點性結案**：390px 沒有 ReactFlow canvas，改為 48px 的網段摘要與主機列；三頁各有 3 主機、2 網段、2 allowed 路徑、1 blocked 路徑，能開細節。桌面與手機資訊等值尚有 P2 缺口。 |
| P2 Deploy allow 數顯示 0 | **結案**：假 Equifax plan 的 Topology、Deploy、Report 都顯示 **2 allow rules**；`DeployPage.tsx:258,315-320` 有傳數量。 |
| P2 收合漏路徑、重疊 | **結案（本情境）**：全收合後盒內 1 allowed、0 blocked，跨盒 1 allowed、1 blocked，合計回到 2 allowed、1 blocked；`ScenarioGraph.tsx:195-211,246-298` 也保留第二網段隸屬線並分軌。 |
| P2 狀態變更重設視角 | **結案**：等縮放動畫穩定後，以假部署事件改狀態，前後 viewport 都是 `translate(-209.818px, -45.4316px) scale(1.26059)`；`ScenarioGraph.tsx:419-431` 只更新節點／線。開關細節會 fit，仍屬布局改變時的預期操作。 |
| P2 同數量新 plan 沿用舊圖 | **結案**：`PlacementPanel.tsx:75-78,139` 的 key 用主機、網段、路徑內容，不再只用數量。 |
| 6 項冗贅清理 | **已處理**：Report 重複 line-colour 說明、手機微縮卡、主機細節重複檢查資料、Deploy 描述、全部收合時「選主機」、無用 class/CSS 都已移除或合併。手機另有上述 2 處新剩餘文案。 |

### 系統仍可運作：命令與數量

與本檔上半部「執行命令與結果」的三段完整 wrapper **逐字同一命令**，在 `b1c0024` 重新執行：

- `env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONDONTWRITEBYTECODE=1 python - <<'PY' ... pytest.main(['-q','-rs','-p','no:cacheprovider', '--deselect=…LocalComposeIntegrationTests…', '--deselect=…HostIsolationIntegrationTests…']) ... PY`：**1475 passed、8 skipped、2 deselected、163 subtests passed、2 warnings，128.32s**。8 skip 為 7 真 Docker、1 PVE；無真實後端操作。
- 同 wrapper 跑 `pytest.main(['-q','-rs','-p','no:cacheprovider','tests/acceptance'])`：**10 passed、2 warnings，11.73s**（與全量重疊）。
- `python3 -B - <<'PY' ... subprocess.call(['node_modules/.bin/playwright','test','e2e/auth.spec.ts','e2e/inventory-panel.spec.ts','e2e/mobile-rwd.spec.ts','e2e/motion.spec.ts','e2e/qa-fixes.spec.ts','--grep-invert','版本依據與平台閘道','--reporter=list','--output='+str(root/'output')], cwd='apps/web', env=env) ... PY`：**37 passed、7 skipped、0 failed，46.9s**；`/deploy` 390px 觸控檢查已通過。Vite 的開發 WebSocket proxy 曾輸出 `ECONNRESET`（測試換頁時），測試不失敗。
- `cd apps/web` 後以本檔原 wrapper 執行 `npm run typecheck`、`npm run i18n:check`、`node_modules/.bin/vite build --outDir <temp>/dist`：**3/3 exit 0**；i18n **1815** 鍵、**47** 檔、**0** 硬編碼文案，3 個既有未引用 hint 鍵；Vite **2185** modules、**2.26s**，main JS **900.44 kB**，仍有 chunk size warning。
- 假環境在 `127.0.0.1` 開 **Topology／Deploy／Report／Flow × zh-TW/en × 1440/390 = 16 視圖**：16/16 開啟、0 JS 例外、0 全頁水平溢出；1440px 3 plan 圖各 3 主機、2 網段、7 條含結構線的邊、0 主機卡重疊，390px 沒有 canvas，主機／路徑數與原 plan 一致；主機細節可開關，手機網段可收合，Flow 2 卡可精簡。Equifax 假 probe 仍是 env/behavior PASS、full_chain PARTIAL，沒有由圖邊推定整鏈 PASS。
- `git diff --check 9724a5a..b1c0024` 通過；`git diff --name-only 9724a5a..b1c0024` 無 package/lock/vendor 變更。指定 ARTEX commit `5f949de9` 的 32-token 靜態片段比對：本輪 apps/packages 新增 **7,078** 個不同視窗，ARTEX **3,044** 檔／其中 **2,862** 個原始碼或設定檔，**0 命中**。這只能檢查字面片段。

### 後續順序

先修 P1 兩種 socket 在途外送，再重測包含取消無效與直接刪 session 的時序。Round 3 開始時補手機假設版本／替代埠／推定來源的可讀欄位、Report 網段變更提示，並刪手機無圖的多網段圖例與改中性標題；接著依原 brief 做 step provenance、前提／交接與等待原因。

<details>
<summary>P1 反例的精確命令（僅 TestClient、暫存資料；兩次皆重現）</summary>

登出後 30 秒 timeout 的探針：

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python -B - <<'PY'
import asyncio, os, tempfile, threading, time, anyio
from unittest.mock import patch
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect
with tempfile.TemporaryDirectory(prefix='artex-r2b-gate-') as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.main import app
 from app import store_auth
 from app.deploy import events
 u=store_auth.create_user('teach','pass','instructor')
 token=store_auth.create_session(u['id'])['token']
 c=TestClient(app)
 entered=threading.Event(); release=threading.Event(); original=WebSocket.send_json
 async def held_send(self,data,mode='text'):
  if data.get('type')=='run_started':
   entered.set()
   with anyio.CancelScope(shield=True):
    await asyncio.to_thread(release.wait)
    return await original(self,data,mode)
  return await original(self,data,mode)
 with patch.object(WebSocket,'send_json',held_send):
  with c.websocket_connect('/api/deploy/s1/events',headers={'Authorization':'Bearer '+token}) as ws:
   print('initial',ws.receive_json()['type'],flush=True)
   with events.run('s1','up','local-docker') as done: done({'ok':True,'state':'running'})
   assert entered.wait(3)
   t=time.monotonic();out=c.post('/api/auth/logout',headers={'Authorization':'Bearer '+token})
   print('logout',out.status_code,'elapsed',round(time.monotonic()-t,2),'session',store_auth.get_session_user(token),flush=True)
   release.set()
   try: print('after logout',ws.receive_json()['type'],flush=True)
   except WebSocketDisconnect as e: print('closed',e.code,flush=True)
PY
```

直接刪除 session 後的在途探針：

```bash
env -i PATH="$HOME/cr-project/.venv/bin:/usr/bin:/bin" PYTHONPATH=apps/api:packages/contracts PYTHONDONTWRITEBYTECODE=1 CR_ADMIN_PASS=temporary python -B - <<'PY'
import asyncio,os,tempfile,threading
from unittest.mock import patch
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket,WebSocketDisconnect
with tempfile.TemporaryDirectory(prefix='artex-r2b-delete-') as d:
 os.environ.update(CR_DATA_DIR=d,HOME=d)
 from app.main import app
 from app import store_auth
 from app.deploy import events
 u=store_auth.create_user('teach','pass','instructor')
 token=store_auth.create_session(u['id'])['token']
 c=TestClient(app)
 entered=threading.Event(); release=threading.Event(); original=WebSocket.send_json
 async def held_send(self,data,mode='text'):
  if data.get('type')=='run_started':
   entered.set()
   await asyncio.to_thread(release.wait)
  return await original(self,data,mode)
 with patch.object(WebSocket,'send_json',held_send):
  with c.websocket_connect('/api/deploy/s1/events',headers={'Authorization':'Bearer '+token}) as ws:
   print('initial',ws.receive_json()['type'])
   with events.run('s1','up','local-docker') as done: done({'ok':True,'state':'running'})
   assert entered.wait(3)
   print('delete session',store_auth.delete_session(token),'live',store_auth.get_session_user(token))
   release.set()
   try: print('after deletion',ws.receive_json()['type'])
   except WebSocketDisconnect as e: print('closed',e.code)
PY
```

</details>
