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
