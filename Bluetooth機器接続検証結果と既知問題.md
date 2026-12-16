# CardputerZero における Bluetooth 機器接続検証結果と既知問題

本文書は、M5Stack CardputerZero 上で実施した Bluetooth 機器（キーボード・マウス・イヤホン）の接続検証結果を、別プロジェクト（`CpZ_BTHelper`）への引き継ぎ資料として取りまとめたものである。実機ログ等の一次情報で確認できた「事実」と、そこから導いた「推論・未検証事項」を明示的に区別して記載する。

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
| オーディオスタック | PipeWire `1.4.2`（`pipewire` / `pipewire-pulse` / `wireplumber`） |
| 画面・ランチャー | 内蔵 LCD 側：`M5CardputerZero-APPLaunch`（`seat1`）／HDMI 外部出力側：Wayland（`labwc`） |

---

## 2. 検証結果サマリ

| 種別 | 検証機種（方式） | `Settings` → `Bluetooth` | カーネル `0x0e` エラー | 実機実証済みの回避策 | 残課題 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| キーボード（主） | Logicool `K250`（BLE） | 失敗（パスキー未表示で 3 秒後キャンセル） | **発生**（`unexpected SMP command 0x0e`） | 初回のみ `btmgmt sc off` ＋ `bluetoothctl`（`agent NoInputNoOutput`、`pair` 先行後に `trust`） | MITM 必須機種は未検証 |
| キーボード（参考） | 旧個体 `20:20:01:3F:D8:03`（BR/EDR） | 失敗（`Page Timeout`） | 未到達 | 未確立（BLE キーボード推奨） | 個体・コントローラ相性切り分け未完 |
| マウス | `SC-Mouse1585`（BLE） | 失敗（`Authentication Timeout` / `Page Timeout`） | **未発生**（`secure-conn on` のまま成功） | `sc off` 不要で `bluetoothctl`（`scan le` ＋ `agent NoInputNoOutput`、`pair` → `trust` → `connect`） | 複合 HID の副次キーボード側扱い |
| イヤホン | `DAISO_TWS005`（BR/EDR） | 接近後にペアリング・再接続成功（初回は `Page Timeout` で未表示） | **未発生**（`secure-conn on` のまま成功） | **無音解消手順は実機未検証** | A2DP 接続失敗による HFP 落ち・無音の解消 |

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
- **【実機未検証の補足】**:
  - Just Works（`NoInputNoOutput`）を拒否し MITM 保護を必須とする BLE キーボードの場合は、`btmgmt sc off`（BLE Legacy Pairing）下で `agent DisplayOnly` を用いたパスキー入力を試す必要がある（実機未検証）。

---

### 3.2 参考：旧 BR/EDR（クラシック Bluetooth）キーボード（`20:20:01:3F:D8:03`）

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
   - Wayland コンポジタ（`labwc`）が自動でマウス側をオープンし、HDMI モニタ上でカーソル移動およびクリックが正常に動作した。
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

## 5. イヤホン（BR/EDR 完全ワイヤレス：`DAISO_TWS005`、`AF:C4:15:75:4A:41`、`bluetooth:v05D6p000Ad0240`）

### 起こった事象（事実）
1. **初回スキャン時の未表示・名前取得失敗**:
   - `Settings` → `Bluetooth` でスキャンしても一覧に何も表示されなかった。
   - `btmon` では `AF:C4:15:75:4A:41`（`Class: 0x240404` / `Wearable Headset Device`、`RSSI: -70 dBm`）が BR/EDR Inquiry で検出されていたが、直後の `Remote Name Request` が `Status: Page Timeout (0x04)`（`Name Request Failed`）となり、デバイス名を取得できていなかった。
2. **接近後のペアリング・再接続成功（`0x0e` 未発生）**:
   - イヤホンを CardputerZero 付近へ置き再度ペアリング待機（赤青交互点滅）にしたところ、`DAISO_TWS005` として名前取得に成功（検出時 `RSSI: -94 dBm`）し、**`Settings` → `Bluetooth` から既定の `secure-conn on` のまま** ペアリング・接続・再接続まで成功した（`Paired: yes` / `Bonded: yes` / `Connected: yes`、`dmesg` に `0x0e` エラーなし）。
   - ただし `bluetoothctl info` 上は **`Trusted: no`** のままであった。
   - なお、生成された `/dev/input/event8`（`DAISO_TWS005 (AVRCP)`）には `ID_INPUT_KEYBOARD=1` が付与されないため、`cpz-extkb-bridge` との干渉はなかった。
3. **接続済みにもかかわらずイヤホンから音が出ない（A2DP 失敗・HFP 落ち）**:
   - `bluetooth.service` および `wireplumber` ログに以下の連続エラーが記録された。
     - `profiles/audio/avdtp.c:cancel_request() Start: Connection timed out (110)`
     - `wireplumber`: `Acquire /org/bluez/hci0/dev_AF_C4_15_75_4A_41/sep1/fd0 returned error: org.bluez.Error.Failed`
     - `btd_service_connect() a2dp-sink profile connect failed for AF:C4:15:75:4A_41: Device or resource busy`
     - `btd_service_connect() a2dp-sink profile connect failed for AF:C4:15:75:4A_41: Input/output error`
   - `pactl list cards` を確認したところ、`bluez_card.AF_C4_15_75_4A_41` の利用可能プロファイルから **`a2dp-sink` が消失**しており、通話用の **`headset-head-unit`（HFP/HSP、mSBC、`s16le 1ch 16000Hz`）** および `headset-head-unit-cvsd` のみとなっていた。
   - `wpctl status` 上で `M5CardputerZero-Music` の出力ストリームが `DAISO_TWS005:playback_MONO [init]` のまま停止し、既定 Sink（`bluez_output.AF_C4_15_75_4A_41.1`）は `SUSPENDED` のままで音が出なかった。
   - また、`dmesg` 末尾に `Bluetooth: hci0: command 0x0408 tx timeout` が 1 件記録された。

### 考えられる原因
- **【一次情報で確認済み（直接原因）】A2DP 失敗と HFP モノラルへのフォールバック**:
  - A2DP（AVDTP）の Start タイムアウトおよび `Device or resource busy` / `Input/output error` により `a2dp-sink` プロファイルが確立できず、PipeWire が HFP 16 kHz モノラル（`SUSPENDED`）状態へ落ちていることが無音の直接事象である。
- **【推論・未検証（背景要因）】**:
  1. **A2DP / HFP 同時接続競合および `Trusted: no` の影響**: `pactl list cards` 上 `bluez5.auto-connect = "[ hfp_hf hsp_hs a2dp_sink hfp_ag hsp_ag a2dp_source ]"` となっており、再接続時に HFP と A2DP が競合して `Device or resource busy` を引き起こしている可能性がある。
  2. **2.4 GHz 帯のリンク品質・共存負荷**: 検証時は 2.4 GHz Wi-Fi（`CYW4343A2`、`power_save on`）および BLE マウス（`SC-Mouse1585`）が同時接続中であり、検出時の `RSSI: -94 dBm`、`Page Timeout`、`hci0: command 0x0408 tx timeout` もあわせて、無線共存負荷・リンク不安定が AVDTP タイムアウトを招いた可能性がある。
  3. **再生アプリ側の HFP 非対応／SCO 開始失敗**: `M5CardputerZero-Music` が HFP 16 kHz モノラル Sink を駆動できず `[init]` で停止している、または HFP SCO 音声リンク自体が開始できていない可能性がある。
  4. **初回未表示の要因**: `Settings` → `Bluetooth` がデバイス名取得済みの機器のみを表示する仕様である場合、`Remote Name Request` の `Page Timeout` により一覧へ表示されなかった可能性がある（UI 仕様は未確認）。

### 対処方法（すべて実機未検証・`CpZ_BTHelper` での検証候補）
イヤホン側の無音解消はまだ実機で検証していない。別プロジェクトでは以下の順序で切り分け・検証を行うことが妥当である。

1. **`trust` 付与と再接続による A2DP 復帰確認**:
   - `bluetoothctl` で `trust <MAC>` を設定したうえで `disconnect` → `connect` を実行し、`pactl list cards` に `a2dp-sink` プロファイルが現れるか確認する。
2. **Bluetooth オーディオ層とアプリ層の切り分け**:
   - `pw-play` / `paplay` / `speaker-test` 等で短いテスト音を直接 `bluez_output` へ出力し、`M5CardputerZero-Music` 側の問題か PipeWire／BlueZ 層の問題かを切り分ける。
3. **A2DP 明示切替および HFP 競合の抑制**:
   - `pactl set-card-profile bluez_card.<MAC> a2dp-sink` でプロファイル切替を試す。
   - 再接続時に HFP と競合する場合は、WirePlumber 設定で A2DP 優先（または `bluez5.auto-connect` の絞り込み）を検証する。
4. **2.4 GHz 無線共存負荷の切り分け**:
   - イヤホンを本体至近距離へ置き、他 BLE 機器の切断や `sudo iw dev wlan0 set power_save off`（一時設定）の条件下で AVDTP タイムアウトや `hci0` タイムアウトが解消するか確認する。
5. **ペアリング時の運用上の注意**:
   - TWS イヤホンはケースから取り出した直後に既存ペアリング先（PC・スマートフォン等）へ自動接続しやすいため、ペアリング時は既存接続先の Bluetooth をオフにした上で、イヤホンがペアリング待機（赤青交互点滅）にあることを確認してからスキャンする。

---

## 6. `CpZ_BTHelper` 設計に向けた引き継ぎ事項

1. **標準 `Settings` → `Bluetooth` 画面の限界**:
   - 実機検証した 3 種別のうち、BLE キーボードおよび BLE マウスはいずれも `Settings` → `Bluetooth` からの初回ペアリングに失敗し、BR/EDR イヤホンでも `Trusted: no` のまま残る・名前取得失敗時に一覧へ出ない等の課題があった。
   - したがって、`CpZ_BTHelper` は `Settings` 画面に依存せず、BlueZ（D-Bus API または `bluetoothctl` / `btmgmt`）を直接統制してペアリングを行う設計が適している。
2. **機器種別に応じたペアリング手順の分岐**:
   - **BLE キーボード（Passkey Entry 機種）**: 初回のみ `btmgmt sc off` ＋ `agent NoInputNoOutput` ＋ `scan le` ＋ `pair` 先行後の `trust` / `connect`（完了後または再起動で `secure-conn on` へ戻す）。
   - **BLE マウス（Just Works 機種）**: `secure-conn on` のまま `agent NoInputNoOutput` ＋ `scan le` ＋ `pair` → `trust` → `connect`（可変 MAC に対応するためスキャン結果から都度選択）。
   - **BR/EDR オーディオ機器**: `secure-conn on` のまま BR/EDR スキャン＋ `pair` → `trust` → `connect` に加え、接続後の PipeWire プロファイル確認（`a2dp-sink` 選択）および簡易テスト音再生があると実用性が高い。
3. **エラー状態の可視化**:
   - `CYW4343A2` の 2.4 GHz 共存負荷やカーネル制約により、`unexpected SMP command 0x0e`、`Page Timeout (0x04)`、`Connection Timeout (0x08)`、`AVDTP Start timed out` といった低層エラーが実運用上発生し得る。TUI 上でこれらを検知・案内できると原因切り分けが容易になる。
