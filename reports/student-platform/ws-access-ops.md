# 學員 SSH 連入：PVE 主機設定手冊（給產品負責人）

> 對象：產品負責人（在 pve4-bbf 上有 root）。日期：2026-12-04。
> 這些步驟**程式做不到**：API token 只能呼叫 `/api2/json`，不能改主機網路、叢集防火牆，也不能建立新的 bridge。
> 下列指令我**沒有執行過**，也沒有權限執行。請先讀過再執行。
> 設計與安全論證見同資料夾的 `ws-access-design.md`。

## 0. 現況（2026-12-04 以唯讀方式實測）

| 項目 | 結果 |
|---|---|
| 主機上的 bridge | 只有 `vmbr990`（沒有實體埠、沒有位址）。實體網卡 `nic0`（使用中）、`nic1`（未啟用）、`wlp7s0`。**沒有 `vmbr0`** |
| `cr-range` 成員 | 只有範本 `900000`。跳板機 `900002` **尚未建立** |
| token `root@pam!crs-dev` 的權限 | `/pool/cr-range` 有 `VM.Config.Network`、`VM.Config.Cloudinit` 等；`SDN.Use` **只有** `vmbr990`；`/` 沒有 `Sys.Audit` |
| 叢集防火牆狀態 | token 讀不到（403：需要 `/` 的 `Sys.Audit`） |
| 新程式的連入前置檢查（唯讀實跑） | 拒絕，原因三項：`vmbr991` 不存在、讀不到叢集防火牆狀態、跳板機 900002 不存在 |

**「vmbr990 能不能直接當連入網段？」** 從網路層看可以：它沒有實體埠、沒有位址，token 也已經有它的 `SDN.Use`。
但目前程式**刻意拒絕**用 `vmbr990`。原因是分析模式靠一條很單純的規則：「`vmbr990` 上永遠不接任何 VM 網卡」。
建議另建 `vmbr991`。若您希望省掉第 1 步，請告訴 Lead；改動只有一行，但要經過安全審查。

（PVE 的 Linux bridge 名稱必須是 `vmbrN`，所以任務說明中的「vmbr-access」在這裡是指用途，實際名稱用 `vmbr991`。）

執行前先在 PVE shell 記錄現況（唯讀）：

```sh
cp -a /etc/network/interfaces /root/interfaces.before-cr-access
pvesh get /cluster/firewall/options
pvesh get /nodes/pve4-bbf/firewall/options
grep -l '^enable: 1' /etc/pve/firewall/*.fw 2>/dev/null   # 已經開啟 VM 防火牆的既有機器
```

## 1. 建立連入用 bridge `vmbr991`（沒有實體埠、沒有位址）

```sh
pvesh create /nodes/pve4-bbf/network --iface vmbr991 --type bridge --autostart 1 \
  --comments "CyberRange training access: no uplink, no host IP"
pvesh set /nodes/pve4-bbf/network          # 套用（ifreload）
pvesh get /nodes/pve4-bbf/network/vmbr991  # 應看到 type=bridge，沒有 bridge_ports、沒有 address/cidr/gateway
ip -br addr show vmbr991                   # 應該沒有任何 IPv4/IPv6 位址
```

不要勾選 VLAN aware，不要加實體埠，不要設位址。程式每次部署前都會讀這些設定，不符合就拒絕部署。

## 2. 給執行用 token 兩項最小權限

```sh
# a. 可以把工作 VM 的網卡接到 vmbr991（與 vmbr990 現有的權限相同）
pveum acl modify /sdn/zones/localnetwork/vmbr991 -token 'root@pam!crs-dev' -role PVESDNUser

# b. 只讀叢集層級設定，用來確認叢集防火牆已開啟（不往下繼承）
pveum role add CRFirewallAudit -privs "Sys.Audit"
pveum acl modify / -token 'root@pam!crs-dev' -role CRFirewallAudit -propagate 0
```

- 不要給 `/` 的 `PVEAuditor`：它含 `VM.Audit`，會讓 token 讀到所有既有機器的設定。
- 不要給任何 `Sys.Modify`。程式不會修改叢集或主機的防火牆。
- 沒有 b 項，連入模式會一直拒絕部署。這是刻意的設計：程式無法證明防火牆有開，就不放行。

## 3. 開啟 PVE 防火牆（叢集層級；這是負責人的決定，對應 farm design D13）

每台工作 VM 的網卡規則，只有在**叢集層級防火牆開啟**時才會生效。
下列順序的目標是**不改變主機本身與既有 VM 的行為**：

```sh
# 先關閉「主機本身」的防火牆規則，主機流量維持現在的樣子（不會把自己鎖在外面）
pvesh set /nodes/pve4-bbf/firewall/options --enable 0
# 再開啟叢集層級防火牆（讓 VM 層級規則生效）
pvesh set /cluster/firewall/options --enable 1
pve-firewall status        # 應為 enabled/running
```

- 既有 VM：只有網卡設了 `firewall=1`，**而且**該 VM 的防火牆選項 `enable=1` 時，規則才會生效。預設值都是關閉，所以既有機器不受影響。若第 0 步的 `grep` 列出了既有機器的 `.fw` 檔，請先看過那些規則，因為開啟後它們會開始生效。
- 建議在維護時段做，並準備好主控台（不要只靠遠端 SSH）。
- 若要撤回：`pvesh set /cluster/firewall/options --enable 0`。撤回後連入模式會自動拒絕部署。

## 4. 建立跳板機 VM 900002（學員唯一的 SSH 入口）

### 4a. 跳板機的區網那一側

跳板機需要一張接學員所在區網的網卡。主機的區網目前直接設在 `nic0` 上，沒有 bridge。

- **建議（方案 A）**：把 `nic1` 接上學員區網的線，然後建一個不帶主機位址的 bridge：
  ```sh
  pvesh create /nodes/pve4-bbf/network --iface vmbr992 --type bridge --bridge_ports nic1 --autostart 1 \
    --comments "CyberRange bastion LAN leg: no host IP"
  pvesh set /nodes/pve4-bbf/network
  ```
  主機的管理位址仍在 `nic0` 上，完全不動。
- 方案 B（沒有第二條線時）：主機對 `nic0` 上的一個埠做 DNAT，轉到一條只連主機與跳板機的 /30 小 bridge。
  這個方案較複雜，主機也會多一個位址。需要時請找 Lead，另外寫步驟。
- **不要**把 `nic0` 改成 `vmbr0`（會搬動主機的管理位址，遠端操作有斷線風險）。

### 4b. 建立 VM（root 或建置用 token；位置在我方範本區間）

```sh
# 先準備 Debian 13 genericcloud 映像（或您慣用的最小雲端映像）
qm create 900002 --name cr-bastion --pool cr-range --memory 512 --cores 1 \
  --scsi0 local-lvm:0,import-from=/var/lib/vz/import/debian-13-genericcloud-amd64.qcow2 \
  --ide2 local-lvm:cloudinit --boot order=scsi0 --agent enabled=1 --serial0 socket \
  --net0 virtio,bridge=vmbr992,firewall=1 --net1 virtio,bridge=vmbr991,firewall=1 \
  --ipconfig0 ip=<BASTION_LAN_IP>/<PREFIX>,gw=<LAN_GATEWAY> --ipconfig1 ip=10.99.0.2/24 \
  --tags 'cyberrange;cr-role-bastion' \
  --description '{"created_by":"cyberrange","role":"bastion"}'
```

- 標籤與說明必須**完全**如上。程式每次寫入跳板機之前，都會確認池成員資格、`cr-role-bastion` 標籤，以及說明中的 `created_by`／`role`。
- `ipconfig1` **不要**設 gateway。
- `10.99.0.0/24` 是建議值。若改用其他網段，第 7 步的設定要一起改。
- 記憶體會計入 `cr-range` 的 16384 MiB 預算（目前範本已占 4096 MiB），所以可同時開的工作 VM 會少一些。

### 4c. 跳板機內部設定（主控台或 `qm guest exec`；先裝套件，再上鎖）

```sh
apt-get update && apt-get install -y openssh-server nftables qemu-guest-agent
useradd -m -s /usr/sbin/nologin cr && usermod -p '*' cr          # 只用金鑰；沒有可用的 shell
useradd -M -r -s /usr/sbin/nologin cr-keys                       # 只用來讀金鑰清單
install -d -m 0755 -o root -g root /etc/cr-bastion /etc/cr-bastion/keys.d
# 每個 API 執行個體只寫自己的 keys.d/<owner>.keys，彼此不會覆寫；sshd 讀取全部檔案的聯集。
install -m 0755 -o root -g root infra/templates/access/bastion/cr-bastion-keys /usr/local/sbin/cr-bastion-keys
# 把 repo 的 infra/templates/access/bastion/sshd_config 放到 /etc/ssh/sshd_config，
# 並把 <BASTION_LAN_IP> 換成實際的區網位址（sshd 只聽區網那一側）。
# 它用 AuthorizedKeysCommand 讀 keys.d；不要改回單一的 AuthorizedKeysFile。
# 平台用 QGA 寫入金鑰檔時，檔案權限是 0600（只有 root 能讀），但 sshd 是以 cr-keys 身分讀取。
# 所以平台會先執行 `/usr/bin/chmod 0644 <檔>.new`，再 `mv` 成正式檔，最後讀回 `stat -c '%a %U:%G'`，
# 必須是 `644 root:root`。這些指令需要 /usr/bin/{chmod,mv,stat,sha256sum}（Debian 預設就有）。
# 不要把 keys.d 或其中的檔案改成其他擁有者或權限。
ssh-keygen -A && sshd -t
echo 'net.ipv4.ip_forward=0' > /etc/sysctl.d/90-cr-bastion.conf && sysctl --system
```

`/etc/nftables.conf`（`<LAN_IF>`／`<ACCESS_IF>` 用 `ip -br link` 依 MAC 對照 net0／net1；
`<STUDENT_CIDR>` 是允許連入的學員來源網段，由您決定）：

```
flush ruleset
table inet cr_bastion {
  chain input  { type filter hook input priority 0; policy drop;
    iif lo accept
    ct state established,related accept
    iifname "<LAN_IF>" ip saddr <STUDENT_CIDR> tcp dport 22 accept
  }
  chain forward { type filter hook forward priority 0; policy drop; }
  chain output { type filter hook output priority 0; policy drop;
    oif lo accept
    ct state established,related accept
    oifname "<ACCESS_IF>" ip daddr 10.99.0.0/24 tcp dport 2222 accept
  }
}
```

```sh
nft -c -f /etc/nftables.conf && systemctl enable --now nftables ssh qemu-guest-agent
```

### 4d. 跳板機的 PVE 防火牆（在 VM 之外；VM 內的 root 改不到）

```sh
F=/nodes/pve4-bbf/qemu/900002/firewall
pvesh set    $F/options --enable 1 --policy_in DROP --policy_out DROP --ipfilter 1 --macfilter 1
pvesh create $F/ipset --name ipfilter-net0 && pvesh create $F/ipset/ipfilter-net0 --cidr <BASTION_LAN_IP>
pvesh create $F/ipset --name ipfilter-net1 && pvesh create $F/ipset/ipfilter-net1 --cidr 10.99.0.2
pvesh create $F/rules --type in  --action ACCEPT --iface net0 --proto tcp --dport 22   --source <STUDENT_CIDR> --enable 1
pvesh create $F/rules --type out --action ACCEPT --iface net1 --proto tcp --dport 2222 --dest 10.99.0.0/24 --enable 1
```

效果：區網只能進跳板機的 22；跳板機只能主動連各工作 VM 的 2222；其他一律丟棄（回應封包不受影響）。

## 5. 工作 VM 範本 900000 要補的內容（依 P3 範本建置流程，用建置用 token）

1. 預先載入學員落地容器的映像 `cr-jump:1`（工作 VM 沒有網路，部署時用 `--pull never`）：
   ```sh
   docker build -t cr-jump:1 infra/templates/access/jump
   docker save cr-jump:1 | gzip > cr-jump-1.tar.gz      # 在範本內 docker load
   ```
2. 範本內必須有 `/usr/sbin/nft`（nftables 套件）與 `/usr/sbin/ip`（iproute2）。
3. cloud-init 要能套用 PVE 的 `ipconfig0`（靜態位址、沒有 gateway）。clone 後由 PVE 重新產生 cloud-init 磁碟。
4. **（必要）開機時套用連入過濾規則的 systemd unit。** 沒有它，VM 只要在平台以外重新開機一次
   （主機重開、當機、OOM），VM 內的過濾規則就會消失，直到這個實驗環境結束。
   ```sh
   install -m 0644 infra/templates/access/worker/cr-access-nft.service /etc/systemd/system/
   systemctl daemon-reload && systemctl enable cr-access-nft.service
   ```
   - unit 在 `docker.service` 之前執行，並設為 docker 的必要條件：規則載入失敗時，容器不會啟動。
   - 分析模式（零網卡）的 VM 沒有規則檔，unit 會自動略過，行為不變。
   - 平台寫入規則後，用 `systemctl restart cr-access-nft.service` 套用。每次隔離檢查都會確認它
     `enabled` 且 `active`，並且排在 `docker.service` 之前。缺少時一律拒絕部署並自動清除。

第 2、3、4 項若缺，部署會失敗並自動清除，不會留下有網卡、卻沒有過濾的 VM。

## 6. API 端設定（Lead 處理）

```sh
CR_PVE_TRAINING_ENABLED=true
CR_PVE_ACCESS_BRIDGE=vmbr991
CR_PVE_ACCESS_SUBNET=10.99.0.0/24
CR_PVE_ACCESS_BASTION_IP=10.99.0.2
CR_PVE_ACCESS_BASTION_HOST=<學員用來連跳板機的區網名稱或 IP>
CR_PVE_ACCESS_JUMP_IMAGE=cr-jump:1
CR_PVE_ACCESS_KEY_TTL_HOURS=8
CR_PVE_ACCESS_REGISTRY=<絕對路徑，例如 /srv/cyberrange/access-ip-registry.sqlite3>
```

- `CR_PVE_ACCESS_REGISTRY` 是**整個機房共用**的連入位址登記檔。**每一個**可能開啟連入模式的 API 執行個體
  （不論用哪一個預約資料庫）都要指向同一個檔案；不在同一台主機時，要放在共用檔案系統上。
- 除了登記檔，平台在配發位址前還會即時讀取兩項資料：`cr-range` 內所有工作 VM 已使用的位址，以及跳板機上
  **所有**執行個體金鑰仍允許連線的位址。這兩類位址都不會再配發。因此即使登記檔設定錯誤，也不會把仍在使用、
  或仍有舊金鑰指向的位址發給另一個實驗環境。

`CR_PVE_TRAINING_ENABLED` 不設，或任一值不合法，連入模式就拒絕部署。分析模式不受這些設定影響。

## 7. 完成後的唯讀確認（Lead 執行，不會寫入任何東西）

```sh
cd apps/api && set -a && . /home/tyc4d/cr-project/.env && set +a
CR_PVE_MODE=probe CR_PVE_RESERVATION_DB= CR_PVE_TRAINING_ENABLED=true CR_PVE_ACCESS_BRIDGE=vmbr991 \
CR_PVE_ACCESS_SUBNET=10.99.0.0/24 CR_PVE_ACCESS_BASTION_IP=10.99.0.2 \
/home/tyc4d/cr-project/.venv/bin/python -c "import json; from app.deploy.backends.proxmox import ProxmoxBackend; \
print(json.dumps(ProxmoxBackend.from_env().training_preflight(), indent=1))"
```

預期 `"ok": true`：bridge 沒有埠、沒有位址；`datacenter_firewall: true`；`bastion: "running"`。
另外再跑一次一般的 `preflight()`，確認分析模式在跳板機加入 `cr-range` 後仍正常。

## 8. 第一次實機測試（Lead／安全審查；在上面全部完成之後）

- 使用**自己的**預約資料庫與資料夾（例如新建的 `/home/tyc4d/cr-project/.pve-access-test/`）。
  **不要**碰 `.pve-live` 或 `.data-demo` 的資料庫。VMID 只在 900100–900999，不碰保護清單。
- 用一個有攻擊端主機的情境，以 `deploy_mode="training"` 部署。之後從區網上的另一台機器：
  1. 用拿到的私鑰與 `ssh_config` 登入，應落在 `cr-jump`，帳號 `student`；
  2. 在跳板機上要求 shell、轉接到其他目的地、轉接到 PVE 8006／22，都應被拒（對應 farm design J2）；
  3. 從 `cr-jump` 連跳板機、PVE、區網閘道、另一台工作 VM，應全部失敗；靶機仍然可以連到；
  4. 從靶機容器連 `cr-jump` 以外的任何位址，應全部失敗（與分析模式相同）。
- 重新開機測試：從 PVE 直接重開該工作 VM（不經平台），確認 `nft list table inet cr_access` 仍存在、
  `cr-access-nft.service` 為 active，且第 3、4 項的結果不變。
- 清除後確認：跳板機 `keys.d/<owner>.keys` 已經沒有這把金鑰、舊私鑰連不上、`pve_access_leases` 是空的、
  登記檔中沒有這個位址、`cr-range` 回到 `[900000, 900002]`。

## 9. 已知限制（目前不改程式）

- **R2-3 登記檔只適合單一主機。** `CR_PVE_ACCESS_REGISTRY` 是 SQLite 檔案，靠檔案鎖確保同一個位址不會配給兩個實驗環境。
  NFS 等網路檔案系統上的 SQLite 鎖不可靠。因此**所有會開啟連入模式的 API 執行個體，請放在同一台主機上**，
  並指向這台主機本機磁碟上的同一個檔案。平台配發位址前另有即時檢查：工作 VM 已使用的位址，以及跳板機上仍有
  金鑰的位址，這些都不會再配發，可擋住大部分錯誤設定；但兩台主機在同一瞬間配發同一個空位址的情況擋不住。
  若日後需要跨主機，要改成由跳板機（或其他單一服務）統一配發。
- **R2-4 QGA 輸出可能被截斷。** 平台讀取跳板機上全部金鑰時，透過 guest agent 取回指令輸出；輸出太大時，PVE 可能截斷。
  截斷後「仍有金鑰的位址」清單會不完整，可能提早釋放位址。以目前規模（每把金鑰約 200 位元組、位址池 252 個）
  遠低於上限，但同時存在的金鑰若大幅增加，要改成讀取時檢查截斷旗標，或分批讀取。
