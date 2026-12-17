# CardputerZero における Bluetooth 機器接続検証結果と既知問題

本文書は、M5Stack CardputerZero 上で実施した Bluetooth 機器（キーボード・マウス・イヤホン）の接続検証結果を、別プロジェクト（`BabyBlue`、旧称 `CpZ_BTHelper`）への引き継ぎ資料として取りまとめたものである。実機ログ等の一次情報で確認できた「事実」と、そこから導いた「推論・未検証事項」を明示的に区別して記載する。

---

## 1. 検証環境（共通前提）

| 項目 | 確認値（一次情報） |
| :--- | :--- |
| ハードウェア | M5Stack CardputerZero（Raspberry Pi Compute Module Zero 搭載） |
| 無線モジュール | `CYW4343A2`（Murata Type-1YN、2.4 GHz Wi-Fi / Bluetooth 共用、`brcmfmac` 既定 `power_save on`） |
| OS | Raspberry Pi OS（Debian GNU/Linux 13 `trixie`、`aarch64`） |
| カーネル | Linux `6.18.39+rpt-rpi-v8` |
| Bluetooth スタック | BlueZ（`bluetoothd`）、MGMT ver 1.23 |
| `btmgmt` 既定設定 | `powered bondable ssp br/edr le secure-conn` |
| オーディオスタック | PipeWire `1.4.2`（`pipewire` / `pipewire-pulse` / `wireplumber` `0.5.8`） |
| 画面・ランチャー | 内蔵 LCD 側：`M5CardputerZero-APPLaunch`（`seat1`）／HDMI 外部出力側：Wayland（`labwc`） |
| `APPLaunch` 継承環境 | `XDG_RUNTIME_DIR=/run/user/1000`、`DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`、`PATH` に `/usr/sbin` 含有 |
| 権限・導入済みツール | `kernel.dmesg_restrict = 0`（一般ユーザーで `dmesg` 参照可）。`btmgmt` / `bluetoothctl` / `hciconfig` / `rfkill` / `pactl` / `wpctl` / `pw-play` / `paplay` / `speaker-test` / `busctl` / `gdbus` / `python3-dbus` 導入済み。`/etc/bluetooth/{input,main}.conf` は全項目既定 |
| メモリ・CMA | `Mem: 352 MB`、`CmaTotal: 64 MB`（`65536 kB`） |

---

## 2. 検証結果サマリ

| 種別 | 検証機種（方式） | `Settings` → `Bluetooth` | カーネル `0x0e` エラー | 実機実証済みの回避策 | 残課題 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| キーボード（主） | Logicool `K250`（BLE） | 失敗（パスキー未表示で 3 秒後キャンセル） | **発生**（`unexpected SMP command 0x0e`） | 初回のみ `btmgmt sc off` ＋ `bluetoothctl --agent NoInputNoOutput`（`pair` 先行後に `trust`）＋即時 `sc on` 復帰で自動再接続まで実証 | MITM 必須機種は未検証 |
| キーボード（副） | `Fintie Keyboard`（`EB00074`、BLE） | 未検証（`bluetoothctl` で直接実施） | **未発生**（`secure-conn on` のまま成功） | `sc off` 不要で `bluetoothctl`（`scan le` ＋ `agent NoInputNoOutput`、`pair` → `trust` → `connect`）で登録・自動再接続・入力成功 | 特になし |
| キーボード（参考） | 旧個体 `20:20:01:3F:D8:03`（BR/EDR） | 失敗（`Page Timeout`） | 未到達 | 未確立（BLE キーボード推奨） | 個体・コントローラ相性切り分け未完 |
| マウス | `SC-Mouse1585`（BLE） | 失敗（`Authentication Timeout` / `Page Timeout`） | **未発生**（`secure-conn on` のまま成功） | `sc off` 不要で `bluetoothctl`（`scan le` ＋ `agent NoInputNoOutput`、`pair` → `trust` → `connect`） | 複合 HID の副次キーボード側扱い、HDMI/Wayland 上でのポインタ動作のカクつき（原因未特定） |
| イヤホン（主） | `FS-TWSGKDA03`（BR/EDR） | 未検証（`bluetoothctl` で直接実施） | **未発生**（`secure-conn on` のまま成功） | HDMI 非接続下で汎用 `bluetoothctl`（`pair` → `trust` → `connect`）のみで自動 `a2dp-sink` 化・発音に成功する試行あり（欠損約 5%） | **HDMI 非接続・HDMICast OFF 下でも再生開始時に `AVDTP Start timed out`→HFP フォールバック・無音化が再現**。HDMI 接続時の途切れ・HDMICast ON 時の強制切断と合わせ、本体側構造制約により実用不可 |
| イヤホン（副） | `DAISO_TWS005`（BR/EDR） | 接近後にペアリング・再接続成功（初回は `Page Timeout` で未表示、`Trusted: no` のまま） | **未発生**（`secure-conn on` のまま成功） | HDMI 非接続下で同一手順＋ `pactl set-card-profile ... a2dp-sink` 明示切替により発音確認 | 欠損約 39%（`wlan0 power_save off` で約 22%）と不安定で途切れ・無音が出やすい |
| コントローラ異常 | `hci0`（`CYW4343A2`） | スキャン不能（`InProgress` 等） | — | `sudo modprobe -r hci_uart` → `sudo modprobe hci_uart` → `bluetooth.service` 再起動で OS 再起動なしに復帰（2 回実証） | HDMICast 等による再発条件の抜本抑制は未確立 |

---

## 3. キーボード

### 3.1 BLE キーボード（Logicool `K250`、`C0:CE:78:6C:11:6D`、`046d:b397`）

#### 起こった事象（事実）
1. **`APPLaunch` の `Settings` → `Bluetooth` からのペアリング失敗**:
   - スキャンでデバイスが検出され無線接続までは成立するが、画面上にパスキーが表示されないまま約 3 秒後に `GDBus.Error:org.bluez.Error.AuthenticationCanceled: Authentication Canceled` で失敗した。
2. **`bluetoothctl` 直接実行時のカーネルエラー（`unexpected SMP command 0x0e`）**:
   - `bluetoothctl`（`agent DisplayOnly`）でペアリングを実行すると 6 桁のパスキーが表示され、キーボード側も入力待機（`SMP: Pairing Keypress Notification: Passkey entry started`）へ移行した。
   - しかし、キーボード側で数字および `Enter` を入力するたびに `dmesg` へ以下のエラーが連続出力（実測 8 回）され、認証が完了しなかった。
     ```text
     Bluetooth: hci0: unexpected SMP command 0x0e from C0:CE:78:6C:11:6D
     ```
3. **パスキー入力猶予時間の短さ（`Connection Timeout`）**:
   - `btmon` 実測で、パスキー生成（`Passkey Notify`）から約 6.8 秒後（別試行でも約 14 秒前後）に `HCI Event: Disconnect Complete`（`Reason: Connection Timeout (0x08)`）で BLE リンクが切断され、`AuthenticationCanceled` となった。
4. **先行 `trust` による競合失敗**:
   - 未ペアリング状態で先に `trust` を設定してから `pair` を実行したところ、`bluetoothd` による自動再接続が先に走って競合し、`Disconnect`（`Authentication Failure (0x05)`）で失敗した。

#### 考えられる原因
- **【一次情報で確認済み】カーネルによる SMP `0x0e` パケット拒否**:
  - SMP コマンド `0x0e` は、BLE Secure Connections（SC）の Passkey Entry 中にキーボードが 1 キー押下するごとに送信する通知パケット（`Pairing Keypress Notification`）である。
  - 対象カーネル（Linux `6.18.39+rpt-rpi-v8`、`net/bluetooth/smp.c`）が当該 `0x0e` を想定外コマンドとして拒否・破棄するため、SC 下でのパスキー手入力ペアリングが成立しない。
- **【一次情報で確認済み】先行 `trust` による接続競合**:
  - 未ペアリング機器へ `trust` を先行付与すると、`bluetoothd` がバックグラウンドで自動接続を試行し、手動の `pair` 処理と競合する。
- **【未特定】`Settings` → `Bluetooth` でパスキーが表示されない直接原因**:
  - `M5CardputerZero-APPLaunch` バイナリ自体は `org.bluez.Agent1`（`KeyboardDisplay` / `DisplayPasskey`）の定義を有しており、起動ログにもエージェント登録エラーは出ていない。実機上でパスキー未表示のままキャンセルされる直接原因（他エージェントとの競合、UI コールバック未到達等）は未特定である。

#### 対処方法（実機検証済み）
初回ペアリング時のみ LE Secure Connections を一時無効化（`btmgmt sc off`）し、`bluetoothctl` の `agent NoInputNoOutput`（Just Works）でパスキー入力を省略する。また、**必ず `pair` 成功後に `trust` を設定**する。

```bash
# 1. LE Secure Connections を一時無効化（OS 再起動で既定の secure-conn on に自動復帰）
sudo btmgmt power off
sudo btmgmt sc off
sudo btmgmt power on

# 2. bluetoothctl でペアリング（キーボードをペアリング待機状態にして実施）
bluetoothctl
```

```text
agent off
agent NoInputNoOutput
default-agent
scan le
# 対象 MAC アドレスを確認後
scan off
pair <MAC>
# Pairing successful 確認後に trust / connect を実行
trust <MAC>
connect <MAC>
quit
```

- **実機検証結果**:
  - パスキー入力なしで `Paired: yes` / `Bonded: yes` / `Trusted: yes` / `Connected: yes` となり、`/dev/input/event6`（`Logi K250 Keyboard`、`ID_INPUT_KEYBOARD=1`）が生成された。
  - 省電力切断後の再打鍵による自動再接続、および **OS 再起動後（`btmgmt` が既定の `secure-conn on` へ復帰した後）の自動再接続** まで正常動作を確認した。
  - さらに 12/17 午後の追加検証において、ペアリング待機へ入れ直した個体（MAC 末尾が `11:6D` → `11:6E` へ変化）に対し **`bluetoothctl --agent NoInputNoOutput`** を用いて `sc off` 下で登録・接続した直後に、**OS 再起動なしで即時 `btmgmt power off` → `sc on` → `power on`** を実行したところ、明示 `connect` なしで数秒後の打鍵により自動再接続・キー入力（`input16` / `input17`）まで成立することを確認した。
  - なお、`bluetoothctl` 起動直後に `agent off` → `agent NoInputNoOutput` を送ると、既定エージェントの自動登録と競合して `Agent is already registered` で無視されパスキー要求（`0x0e` エラー）が発生するレース条件も確認されたため、**`bluetoothctl --agent NoInputNoOutput`** で起動し `Agent registered` を待つ方式が必須である。
- **【実機未検証の補足】**:
  - Just Works（`NoInputNoOutput`）を拒否し MITM 保護を必須とする BLE キーボードの場合は、`btmgmt sc off`（BLE Legacy Pairing）下で `agent DisplayOnly` を用いたパスキー入力を試す必要がある（実機未検証）。

---

### 3.2 BLE キーボード（`Fintie Keyboard` / SKU: `EB00074`、`CB:0D:23:8C:C0:BC`、`bluetooth:v0171p0422d0004`）

#### 起こった事象（事実・12/17 午後）
1. **既定の `secure-conn on` のままでの正常登録・接続**:
   - `btmgmt sc off` を使用せず、既定の `secure-conn on` のまま、`bluetoothctl` 単一 PTY セッションで `agent NoInputNoOutput` → `scan le` → `scan off`・`Discovering: no` 待機 → `pair` → `trust` → `connect` を実行したところ、1 回で `Paired: yes` / `Bonded: yes` / `Trusted: yes` / `Connected: yes` / `WakeAllowed: yes` となった。
   - `dmesg` に `unexpected SMP command 0x0e` 等の Bluetooth カーネルエラーは一切発生せず、`BLUETOOTH HID v0.04 Keyboard [Fintie Keyboard]` として認識された。
2. **省電力切断後の自動再接続・入力**:
   - 無操作により省電力切断（`Connected: no`）となった後も、打鍵により即座に自動再接続して `hid-generic`（`dmesg` 上で `input7`〜`input11` の再生成を確認）が立ち上がり、キー入力が正常に行えることを確認した。
3. **未登録デバイスキャッシュ切れ（`[DEL]`）の挙動**:
   - 初回スキャン終了後に時間を置いて別セッションから `pair CB:0D:23:8C:C0:BC` を実行した試行では、BlueZ の未登録キャッシュ期限切れによる `[DEL]` が発生し、`Device CB:0D:23:8C:C0:BC not available` となった。同一セッション内で検出後ただちに `scan off` → `pair` することで解消した。

#### 考えられる原因と対処
- **【一次情報で確認済み】`0x0e` エラーが発生しない理由**:
  - Just Works（`NoInputNoOutput`）を許容する BLE キーボードは Passkey Entry（SMP `0x0e`）を使用しないため、既定の `secure-conn on` のまま正常にペアリングできる。
- **対処方法**:
  - `btmgmt sc off` は不要であり、BLE マウスと同一の標準手順（`secure-conn on`、`agent NoInputNoOutput`、`scan le`、`pair` → `trust` → `connect`）で登録する。

---

### 3.3 参考：旧 BR/EDR（クラシック Bluetooth）キーボード（`20:20:01:3F:D8:03`）

#### 起こった事象（事実）
- `Settings` → `Bluetooth` および `bluetoothctl`（`scan bredr`、ページタイムアウト延長 `pageto 16000` を含む）のいずれでも、`HCI Status: Page Timeout (0x04)` で接続できなかった。
- 同一個体は Windows PC には正常接続・入力可能であったが、過去に Raspberry Pi 3（同系統 Broadcom 無線チップ）でも接続が不安定であった経緯がある。

#### 考えられる原因（推論・未特定）
- 当該キーボード個体と Broadcom 系 Bluetooth コントローラ（`CYW4343A2` 等）との BR/EDR ページング相性問題、または 2.4 GHz 帯の共存干渉が疑われるが、根本原因は未特定である。

#### 対処方法
- 当該 BR/EDR 個体での解決策は未確立である。CardputerZero では Bluetooth 5.0 / BLE 対応キーボードの使用を推奨する。

---

## 4. マウス（BLE マウス：`SC-Mouse1585`、`13:08:AC:00:02:3D`、`usb:v1235pAA22d0001`）

### 起こった事象（事実）
1. **`Settings` → `Bluetooth` からのペアリング失敗**:
   - `APPLaunch` の `Settings` → `Bluetooth` から接続を試行したところ、`Authentication Timeout` または `Page Timeout` で失敗した。
2. **ペアリング待機ごとの MAC アドレス変化**:
   - マウス側をペアリング待機へ入れ直すたびに、アドバタイズされる MAC アドレス末尾が変化した（実測：`02:53` → `01:0B` → `02:F8` → `02:3D`）。
3. **`bluetoothctl` での正常接続（`secure-conn on` のまま成功）**:
   - 既定の **`secure-conn on` のまま（`btmgmt sc off` 不使用）**、`bluetoothctl` で `agent NoInputNoOutput` ＋ `scan le` ＋ `pair` → `trust` → `connect` を実行したところ、1 回で `Paired: yes` / `Bonded: yes` / `Trusted: yes` / `Connected: yes` となった。
   - `dmesg` に `0x0e` を含む Bluetooth カーネルエラーは一切発生しなかった。
4. **複合 HID 認識と Wayland での動作**:
   - 接続時に `/dev/input/event6`（`SC-Mouse1585 Mouse`、`ID_INPUT_MOUSE=1`）と `/dev/input/event7`（`SC-Mouse1585 Keyboard`、`ID_INPUT_KEYBOARD=1`）の 2 つが生成された。
   - Wayland コンポジタ（`labwc`）が自動でマウス側をオープンし、HDMI モニタ上でカーソル移動およびクリックが動作した。ただし、実機体感上はポインタの動きに顕著なカクつきが見られた（HDMI の 2.4 GHz EMI 干渉、BLE 接続間隔、または `labwc` 側の描画負荷など、直接原因の切り分けは未実施）。
5. **無操作スリープ後の自動再接続**:
   - 約 2 分間の無操作（`11:09:42` 接続 → `11:11:44` 切断）でマウス側が自動切断されたが、再操作時に同一 MAC（`13:08:AC:00:02:3D`）で `ADV_IND` を発信し、CardputerZero 側から自動再接続（初回 `Connection Failed to be Established (0x3e)` 後の自動リトライで確立）され、Wayland 上で復帰することを確認した。

### 考えられる原因
- **【一次情報で確認済み】`0x0e` エラーが発生しない理由**:
  - Just Works 方式の BLE マウスは Passkey Entry（SMP `0x0e`）を使用しないため、キーボードで発生したカーネル側の `0x0e` 拒否は起きない。
- **【推論・未特定】`Settings` → `Bluetooth` で失敗した理由**:
  - `APPLaunch` 側のスキャン方式（BR/EDR・LE 混在）やエージェント処理、およびペアリング待機ごとに変化する MAC アドレスへの追従不良が関与している可能性があるが、直接原因は未特定である。

### 対処方法（実機検証済み）
**`btmgmt sc off` は不要**であり、既定の `secure-conn on` のまま `bluetoothctl` で BLE スキャン・ペアリングを行う。

```bash
bluetoothctl
```

```text
agent off
agent NoInputNoOutput
default-agent
scan le
# ペアリング待機中の最新 MAC アドレスを確認後
scan off
pair <MAC>
trust <MAC>
connect <MAC>
quit
```

- **留意点**:
  - 複合 HID マウスは副次的に `ID_INPUT_KEYBOARD=1` の evdev ノードを生成する場合がある。`CpZ_ExtKB` のように外部キーボードを `EVIOCGRAB` する仕組みと併用する場合、通常のポインタ操作・クリックには影響しないが、キーボード信号を送出する特殊ボタンは `Ext KB Mode: ON` 中は `APPLaunch` 側へ送られる。

---

## 5. イヤホンおよびコントローラ異常（BR/EDR 完全ワイヤレス 2 機種）

### 5.1 `DAISO_TWS005`（`AF:C4:15:75:4A:41`、`bluetooth:v05D6p000Ad0240`）

#### 起こった事象（事実）
1. **初回スキャン時の未表示・名前取得失敗（12/16）**:
   - `Settings` → `Bluetooth` でスキャンしても一覧に何も表示されなかった。
   - `btmon` では `AF:C4:15:75:4A:41`（`Class: 0x240404` / `Wearable Headset Device`、`RSSI: -70 dBm`）が BR/EDR Inquiry で検出されていたが、直後の `Remote Name Request` が `Status: Page Timeout (0x04)`（`Name Request Failed`）となり、デバイス名を取得できていなかった。
2. **接近後のペアリング・再接続成功と A2DP 失敗（12/16、HDMI・BLE マウス接続下）**:
   - イヤホンを CardputerZero 付近へ置き再度ペアリング待機（赤青交互点滅）にしたところ、`DAISO_TWS005` として名前取得に成功（検出時 `RSSI: -94 dBm`）し、`Settings` → `Bluetooth` から既定の `secure-conn on` のままペアリング・接続・再接続まで成功した（`dmesg` に `0x0e` エラーなし）。ただし `bluetoothctl info` 上は **`Trusted: no`** のままであった。
   - なお、生成された `/dev/input/event8`（`DAISO_TWS005 (AVRCP)`）には `ID_INPUT_KEYBOARD=1` が付与されないため、`cpz-extkb-bridge` との干渉はなかった。
   - 一方で `bluetooth.service` および `wireplumber` ログに `AVDTP Start: Connection timed out (110)`、`Acquire ... returned error: org.bluez.Error.Failed`、`a2dp-sink profile connect failed: Device or resource busy` / `Input/output error` が連続記録され、`bluez_card.AF_C4_15_75_4A_41` から `a2dp-sink` が消失して通話用 `headset-head-unit`（HFP 16 kHz モノラル、`SUSPENDED`）へ落ち無音となった。また `dmesg` 末尾に `Bluetooth: hci0: command 0x0408 tx timeout` が 1 件記録された。
3. **HDMI 接続下での `Trusted: yes` 再接続・無音と AVDTP タイムアウト（12/17 午前）**:
   - `Trusted: yes` を付与してケースから取り出したところ自動接続し、`Active Profile: a2dp-sink`（SBC、`48 kHz`、Joint Stereo、`bitpool 38`、`sep1`・`sep2` ともに SBC のみ対応、電池残量 `90%`）が自動選択された。
   - しかし、HDMI ケーブル接続中（`alsa_output.platform-3f902000.hdmi.hdmi-stereo` 有効）の環境では、`btmon` 上で AVDTP Start に Accept（`32 07`）が返り非ゼロの SBC フレームが送出されていたにもかかわらずイヤホンからは無音であり（イヤホン自体の `Connected` アナウンスは鳴り、別 PC では正常再生できる個体）、`wlan0 power_save on` 時は再生終了後に `AVDTP Suspend: Connection timed out (110)` が 2 回連続発生して切断された。
   - 一時設定として WirePlumber に `bluez5.enable-hw-volume = false`、`bluez5.enable-sbc-xq = false`、`bluez5.codecs = [ sbc ]`、`bluez5.dummy-avrcp-player = true`、`bluez5.auto-connect = [ a2dp_sink ]` を適用したところ、再接続時に `avdtp_connect_cb: Connection refused (111)` が発生して `a2dp-sink` プロファイル自体が消失したため撤去した。
4. **HDMI 非接続・`hci0` 復帰・クリーン再ペアリングでの発音確認と欠損計測（12/17 昼）**:
   - HDMI ケーブルを外し、`hci_uart` 再ロードで `hci0` を復帰させた上で `hciconfig hci0 pageto 16000`（10 秒）を適用し、`bluetoothctl` 単一 PTY セッションで `agent NoInputNoOutput` → `scan bredr` → `Discovering: no` 待機 → `pair` → `trust` → `connect` を実行したところ 1 回で登録・接続に成功した。
   - WirePlumber に以前の `Active Profile: off` 状態が保持されていたため、`pactl set-card-profile bluez_card.AF_C4_15_75_4A_41 a2dp-sink` および `pactl set-default-sink` を実行して 4 秒テスト音（音量 80%）を再生したところ、**イヤホンからの発音を確認**した（ただしブツブツ途切れがち）。
   - `btmon` による 4 秒再生時の RTP 欠損比較：
     - `wlan0 power_save on`：`RTP seq=0..232` 中 `143` パケット送出、**欠損 `90 / 233`（約 39%）**（途切れながら発音）。
     - `wlan0 power_save off`：`RTP seq=0..225` 中 `176` パケット送出、**欠損 `50 / 226`（約 22%）**（数値上は減少したものの体感改善は乏しく、無音となった試行もあった）。

---

### 5.2 `FS-TWSGKDA03`（`77:AB:DA:FA:90:36`、`bluetooth:v05D6p000Ad0240`）

#### 起こった事象（事実・12/17）
1. **ペアリング時の `Page Timeout (0x04)` および `scan off` 競合**:
   - `scan off` 直後に `Discovering: no` を待たず `pair` を送ると `org.bluez.Error.ConnectionAttemptFailed` で失敗した。
   - `wlan0 power_save off` かつ既定 `pageto`（5.12 秒）の状態でペアリングしたところ、`btmon` 上 `RSSI: -56 dBm` の至近距離でありながら 5.12 秒後に `Status: Page Timeout (0x04)` で失敗した。
2. **`pageto 16000` ＋ `bluetoothctl` 一貫登録での正常接続・発音・自動再接続（HDMI 非接続）**:
   - `wlan0 power_save on`（既定）＋ `hciconfig hci0 pageto 16000`（10 秒）＋ `bluetoothctl` 単一 PTY セッション（`Discovering: no` 待機後に `pair` → `trust` → `connect`）により、1 回で `Paired: yes` / `Bonded: yes` / `Trusted: yes` / `Connected: yes` となった。
   - チップ ID は `DAISO_TWS005` と同一の `bluetooth:v05D6p000Ad0240`（`sep1` は SBC 最大 bitpool 38、`sep2` は AAC だが標準 PipeWire では SBC を使用）、`Active Profile: a2dp-sink`（SBC、`48 kHz`、初期 `Volume: 127`）が自動選択され、既定 Sink も `bluez_output.77_AB_DA_FA_90_36.1` へ自動切替された。
   - 4 秒テスト音（`paplay`、音量 70%）が正常に発音し、`btmon` 上は `RTP seq=0..277` 中 `263` パケット送出（**欠損 `15 / 278`、約 5%**）と安定していた。
   - 内蔵アプリ `M5CardputerZero-Music` からの音楽再生、および充電ケースへの出し入れによる**自動再接続後の `a2dp-sink` 復帰・発音**まで正常動作を確認した（再生開始直後に一時的な `AVDTP Start: Connection timed out (110)` が 1 回出た際も、`Trusted: yes` により自動再接続で `a2dp-sink` へ復帰した）。
3. **HDMI 非接続・HDMICast OFF・オーディオ専用処理なしでの汎用 BT 接続検証（12/17 午後）**:
   - OS 再起動後（13:03 起動）・HDMI 非接続・HDMICast OFF・未登録クリーン状態・既定 `pageto`（5.12 秒）・`secure-conn on` のまま、`pactl` 等のオーディオ専用処理を一切行わず、`bluetoothctl` の汎用手順（`agent NoInputNoOutput` → `scan on` → `scan off` → `pair` → `trust` → `connect`）のみで登録・接続したところ、1 回（約 12 秒）で成功した。
   - 接続後、自動で `Active Profile: a2dp-sink` および `Default Sink: bluez_output.77_AB_DA_FA_90_36.1` へ切り替わった。
   - しかし、`M5CardputerZero-Music` での再生開始時（13:07:29）に `bluetoothd` で `avdtp.c:cancel_request() Start: Connection timed out (110)` および `Abort: Connection timed out (110)`、`wireplumber` で `Acquire /org/bluez/hci0/dev_77_AB_DA_FA_90_36/sep1/fd0 returned error: org.bluez.Error.Failed` および `Failure in Bluetooth audio transport` が発生して無音となった。
   - その後、プロファイルは自動で通話用 HFP（`Active Port: headset-hf-output` / mono）へフォールバックし、13:08:12 には HFP 側でも `Failure in Bluetooth audio transport` が発生した。これにより、HDMI / HDMICast 非使用の単独運用であっても BT オーディオが安定動作しないことが一次ログで確定した。

---

### 5.3 HDMI / HDMICast 併用時の障害および `hci0` ハング復帰（12/17 実証）

#### 起こった事象（事実）
1. **HDMI 接続および HDMICast ON による BT オーディオ強制切断**:
   - `FS-TWSGKDA03` で再生中、HDMI ケーブルを接続しただけの状態では途切れつつも長時間発音が維持されたが、**`HDMICast` を ON にしたタイミング**でイヤホンから音が出なくなり切断された。
   - 同時刻の一次ログには以下が連続記録された：
     - `bluetooth.service`: `AVDTP Suspend / Abort: Connection timed out (110)`
     - `wireplumber`: `Failure in Bluetooth audio transport`
     - `kernel`: `vc4-drm soc:gpu: [drm] *ERROR* Failed to allocate from GEM DMA helper:`（`Mem: 352 MB` / `CmaTotal: 64 MB`）
     - `kernel`: `Bluetooth: hci0: command 0x0408 tx timeout`、`Bluetooth: hci0: link tx timeout`、**`Bluetooth: hci0: killing stalled connection 77:ab:da:fa:90:36`**
2. **`hci0` ハングの症状と復帰手順の実証**:
   - `command 0x0408 tx timeout` 発生後、`hci0` は `Opcode 0x200c failed: -110`（`LE Set Scan Enable`）および `Opcode 0x0401 failed: -110`（`Inquiry`）を繰り返し、`bluetoothctl` のスキャンが `org.bluez.Error.InProgress`、`hciconfig hci0 pageto` が `Connection timed out (110)` となる完全ハング状態へ陥った。
   - `sudo btmgmt power off`（`status 0x05` 失敗）および `sudo rfkill block/unblock bluetooth`（`Error when powering off device on rfkill (-110)` 失敗）では復帰できなかった。
   - **`sudo modprobe -r hci_uart` → 2 秒待機 → `sudo modprobe hci_uart` → 3 秒待機 → `sudo systemctl restart bluetooth.service`** により、`CYW4343A2` ファームウェア（`BCM4343A2.raspberrypi,0-compute-module.hcd`）が再ロードされ、**OS 再起動なしで完全に正常復帰することを実機で 2 回実証**した（Wi-Fi の `brcmfmac` とは別モジュールのため SSH も維持された）。

#### 考えられる原因（事実と推論の区別）
- **【一次情報で確認済み】HDMI 非接続下でも発生する `AVDTP Start` タイムアウト・`Active Profile` 状態保持・`Discovering: no` 未待機**:
  - HDMI 非接続・HDMICast OFF・標準 PipeWire 設定のクリーン状態であっても、再生開始時に `AVDTP Start: Connection timed out (110)` → `Acquire ... returned error` → HFP（mono）フォールバック・無音化が発生することが実機ログで確認された。
  - WirePlumber は過去の `off` / `headset-head-unit` 状態を保持するため、再接続時に自動で `a2dp-sink` へ戻らないことがある。
  - `bluetoothctl` 非対話リダイレクトでの実行や `scan off` 直後の `Discovering: no` 未待機は、エージェント登録失敗や `ConnectionAttemptFailed` を招く。
- **【推論・未特定】`CYW4343A2` の構造的制約・HDMI / HDMICast 併用時の悪化・個体差**:
  - HDMI 非接続下でも `AVDTP Start` タイムアウトや RTP 欠損が生じる背景には、`CYW4343A2` の 2.4 GHz Wi-Fi / Bluetooth 共用単一アンテナおよび UART 経由 HCI に起因する本体側の構造的制約があると考えられる。
  - HDMI 接続時のさらなる途切れには 2.4 GHz 帯への EMI 干渉、HDMICast ON 時の強制切断および `hci0` ハングには `vc4-drm` の CMA/DMA 圧迫を伴うシステム・電力・UART 負荷が関与している可能性が高い。
  - 同一チップ ID（`05D6:000A`）である `FS-TWSGKDA03`（欠損約 5%）と `DAISO_TWS005`（欠損約 39%）の差には、イヤホン側のアンテナ性能・ファームウェア差・初期 AVRCP 音量設定（`127` vs `39`）等が影響している可能性があるが、直接原因は未特定である。

#### 対処方法（実機検証済み）
1. **BR/EDR オーディオ機器の登録・接続手順**:
   - `hciconfig hci0 pageto 16000` でページタイムアウトを 10 秒へ延長した上で、PTY 経由の単一 `bluetoothctl` セッションにて `agent NoInputNoOutput` → `scan bredr` → 検出後に `scan off` および `Discovering: no` 待機 → `pair` → 成功確認後に `trust` → `connect` を実行する。
   - 接続後、`pactl list cards` で `Active Profile` を確認し、`a2dp-sink` でなければ `pactl set-card-profile bluez_card.<MAC_U> a2dp-sink` および `pactl set-default-sink bluez_output.<MAC_U>.1` を明示実行する。
   - 既定の WirePlumber 設定は変更しない（`bluez5.auto-connect` 絞り込み等の個別改変は `Connection refused (111)` を招いたため不採用）。
2. **`hci0` ハング発生時の復帰手順**:
   - `hciconfig hci0 pageto` の `Connection timed out (110)` や `dmesg` の `command 0x0408 tx timeout` / `failed: -110` を検知した場合、以下を実行して `hci0` を再初期化する。
   ```bash
   sudo modprobe -r hci_uart
   sleep 2
   sudo modprobe hci_uart
   sleep 3
   sudo systemctl restart bluetooth.service
   ```
3. **運用上の注意**:
   - Bluetooth オーディオ利用時は **HDMICast を OFF** にする（HDMI ケーブル接続中も途切れやすくなる点に留意）。
   - ペアリング時は既存接続先（PC・スマートフォン等）の Bluetooth をオフにし、イヤホンがペアリング待機（赤青交互点滅等）にあることを確認してからスキャンする。

---

## 6. `BabyBlue` 設計に向けた引き継ぎ事項

1. **標準 `Settings` → `Bluetooth` 画面の限界と実用対象の見極め**:
   - 実機検証した機器のうち、BLE キーボード（`Logi K250`）および BLE マウス（`SC-Mouse1585`）はいずれも `Settings` → `Bluetooth` からの初回ペアリングに失敗した。
   - 一方で、Bluetooth オーディオ（BR/EDR イヤホン 2 機種）は HDMI 非接続・HDMICast OFF であっても再生開始時に `AVDTP Start: Connection timed out (110)` → HFP フォールバック・無音化が再現し、本体側の無線制約により実用的な再生品質を保証できないことが確定した。また BLE マウスも、必要となる HDMI/Wayland 環境下でポインタのカクつきが見られた。
   - 以上から、`BabyBlue` は標準 `Settings` 画面に依存せず BlueZ（PTY 経由の `bluetoothctl`、`btmgmt`、`hciconfig`）を直接統制しつつ、**オーディオ専用機能（PipeWire / `pactl` / `paplay` 連携や `a2dp-sink` 強制切替）はスコープ外とし、実用性が高い BLE キーボードおよび汎用 BT 機器の登録・管理へ集中する設計**が適している。
2. **`bluetoothctl` 制御の実装要件**:
   - 非対話パイプ入力では `bluetoothd` 接続前にコマンドが流れ `Failed to register agent object` となるため、**PTY セッション**でプロンプト・イベント応答を同期監視する。
   - 起動直後に `agent off` を送ると既定エージェント登録と競合し `Agent is already registered` で `NoInputNoOutput` への切替が無視される場合があるため、**`bluetoothctl --agent NoInputNoOutput`** で起動して `Agent registered` を待つ。
   - `scan off` 実行後は必ず **`Discovering: no`**（および 0.8〜1.0 秒程度の安定待機）を待ってから `pair` を開始する。また、スキャン後に時間が空くと未登録デバイスが BlueZ キャッシュから `[DEL]` で消えるため、選択直後にキャッシュ不在なら短時間再スキャンを挟んで同一セッション内で `pair` を実行する。
3. **機器種別（キーボード／マウス／イヤホン）ごとの方針**:
   - **キーボード（主対象）**:
     - Passkey Entry 機種（`Logi K250` 等）：初回のみ `btmgmt sc off` ＋ `bluetoothctl --agent NoInputNoOutput` ＋ `scan le` ＋ `pair` 先行後の `trust` / `connect` ＋ 即時 `btmgmt sc on` 復帰（OS 再起動なしでの打鍵自動再接続を実証済み）。
     - Just Works 許容機種（`Fintie Keyboard` / `EB00074` 等）：`secure-conn on` のまま標準手順（`scan le` ＋ `pair` → `trust` → `connect`）で登録・自動再接続・入力を実証済み。
   - **マウス（汎用対応・最適化は対象外）**:
     - `SC-Mouse1585` 等の Just Works 機種は `secure-conn on` のまま標準手順で登録・再接続可能（可変 MAC に対応するためスキャン結果から都度選択）。HDMI / Wayland 上のポインタ応答のカクつき改善は対象外とする。
   - **イヤホン（オーディオ専用機能はスコープ外）**:
     - HDMI 非接続・HDMICast OFF 下でも `AVDTP Start: Connection timed out (110)` → HFP（mono）フォールバック・無音化および `hci0` ハングが再現したため、PipeWire / `pactl` / `paplay` 連携・`a2dp-sink` 強制切替・テスト音再生は実装しない（標準モードでの汎用登録・接続自体は妨げないがサポート対象外）。
4. **エラー状態の可視化およびコントローラリセット機能**:
   - `CYW4343A2` の 2.4 GHz 共存負荷やカーネル制約等により、`unexpected SMP command 0x0e`、`Page Timeout (0x04)`、`Connection Timeout (0x08)`、`hci0: command 0x0408 tx timeout` / `link tx timeout` といった低層エラーが実運用上発生し得る。
   - 一般ユーザー権限で `dmesg` を参照可能（`kernel.dmesg_restrict = 0`）であるため、TUI 上でこれらを検知・案内するとともに、ハング検知時に **`modprobe -r hci_uart && modprobe hci_uart` による Bluetooth コントローラリセット機能** を提供する。

---

## 7. 追記：外付け USB Bluetooth アダプタおよび `BabyBlue` 実機 E2E 検証結果（2026-12-17 夕方）

### 7.1 `BabyBlue` v0.1.0 による内蔵 `hci0` 実機 E2E 検証（事実）

1. **BLE キーボード 2 機種および BLE マウス**:
   - `Fintie Keyboard`（`SC:ON` のまま 3 秒で登録・接続・打鍵再接続）、`Logi K250`（自動 `SC:OFF` フォールバック → 即時 `SC:ON` 復帰 → `bluetooth.service` 再同期 → 打鍵再接続）、および `SC-Mouse1585`（`ConnectionAttemptFailed` 1 回後の自動 `SC:ON` リトライで登録・接続・Wayland 動作）の 3 機種すべてが `BabyBlue` 単体から登録・運用できた。
   - **`btmgmt` 切替後の `bluetoothd` 再同期の必要性**: `btmgmt --index 0 power off` → `sc on` → `power on` を実行した直後に `bluetoothd` を再起動せずに BLE HID キーボードへ接続すると、`bluetoothd` が `src/service.c:service_accept() input-hog profile accept failed` および `Report Map read failed: Request attribute has encountered an unlikely error` を出力して `/dev/input/event*`（`uhid`）を生成できない事象を 2 回確認した。`SC:ON` 復帰直後に `systemctl restart bluetooth.service` を自動実行することで、手動リセットなしで即座にキー入力が開通することを実証した。
2. **BT イヤホン同時利用および実ハングからの `[! Reset BT (hci0)]` 復帰**:
   - 内蔵 `hci0` で `Mode: Auto` により BT イヤホン（`FS-TWSGKDA03`）を接続し、`Music` 再生および `Logi K250` メディアキーによる再生／停止・曲送りの同時動作を確認した直後、再度 `hci0` ハング（`[HCI:ERR]` 検知）が発生した。
   - そのまま `BabyBlue` の `[! Reset BT (hci0)]`（`hci_uart` 再ロード＋`bluetooth.service` 再起動）を実行したところ、OS 再起動なしで正常復帰し再接続まで完了した。

### 7.2 外付け USB Bluetooth アダプタ（TP-Link `UB4A` / 実チップ `RTL8761BU`）の検証結果（事実）

| 項目 | 確認値（一次情報） |
| :--- | :--- |
| 製品外箱表記 | TP-Link `UB4A`（Bluetooth 4.0 Nano USB アダプター） |
| USB ID（`lsusb`） | `2357:0604`（`TP-Link Bluetooth USB Adapter`） |
| 実チップ・バージョン | Realtek `RTL8761BU`（`HCI/LMP Version: 5.1 (0xa)`、`Manufacturer: Realtek Semiconductor Corporation (93)`） |
| ドライバ・ファームウェア | Linux 標準 `btusb` ＋ `rtl_bt/rtl8761bu_fw.bin` / `rtl8761bu_config.bin`（追加設定なしで自動ロード） |
| HCI・設定状態 | `hci1`（`Bus: USB`、`E0:D3:62:EC:F7:B8`、`UP RUNNING`、`current settings: powered bondable ssp br/edr le secure-conn wide-band-speech`） |

- **複数コントローラ切替および BT イヤホン・BLE マウス接続結果**:
  - `BabyBlue` が `hci1 (USB)` と内蔵 `hci0 (UART)` の 2 台共存を自動検出し、`[Switch Adapter (hci1/hci0)]` および `[! Reset BT (hci1)]`（`btusb` 対象）を表示することを確認した。
  - `hci0` 側のイヤホン登録を削除した上で `hci1 (USB)` 側へ切り替えてスキャン・登録・接続したところ、内蔵 `hci0` で不安定であった BT イヤホンが安定して接続・再生できることを実機で確認した。
  - さらに、内蔵 `hci0` 経由では HDMI 接続下の Wayland（`labwc`）上で顕著なポインタのカクつきが見られた BLE マウス（`SC-Mouse1585`）についても、`hci1 (USB)` 経由では HDMI 接続下の Wayland 上で滑らかに動作することを実機で確認した。
  - これにより、内蔵 `hci0` での BT オーディオ不安定・ハングおよび BLE マウスのポインタ応答低下の主因が、内蔵 `CYW4343A2`（2.4 GHz Wi-Fi 共用・UART 経由 HCI・本体内配置での HDMI 干渉）側の制約にあることが、外付け USB アダプタとの比較実測により裏付けられた。

