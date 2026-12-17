# ADR-0001: CpZ_BTHelper の基本アーキテクチャおよび Bluetooth 制御方式

| 項目 | 内容 |
| :--- | :--- |
| ステータス | 採用（Accepted） |
| 作成日 | 2026-12-16（改訂：2026-12-17、イヤホン・`hci0` 復帰・前提環境の実機検証結果を反映） |
| 対象プロジェクト | `CpZ_BTHelper`（M5Stack CardputerZero 用 Bluetooth 接続補助アプリケーション） |
| 参照一次資料 | [Bluetooth機器接続検証結果と既知問題.md](./Bluetooth機器接続検証結果と既知問題.md)、`kanitawa/CpZ_ExtKB`（`README.md`、`doc/技術資料.md`、`src/cpz_extkb/tui.py`、`system/cpz-extkb.desktop`、`scripts/build_deb.sh`） |

---

## 1. 背景（Context）

### 1.1 対象環境（一次情報で確認済みの前提）

実機検証ログおよび `CpZ_ExtKB` の技術資料により確認されている CardputerZero の動作環境は以下の通りである。

- **ハードウェア**: M5Stack CardputerZero（Raspberry Pi Compute Module Zero 搭載、無線モジュール `CYW4343A2` / Murata Type-1YN、内蔵 LCD 320 × 170 px）
- **OS・カーネル**: Raspberry Pi OS（Debian GNU/Linux 13 `trixie`、`aarch64`）、Linux `6.18.39+rpt-rpi-v8`
- **Bluetooth・オーディオスタック**: BlueZ（`bluetoothd`、MGMT ver 1.23、既定設定 `powered bondable ssp br/edr le secure-conn`、`/etc/bluetooth/{input,main}.conf` は全項目既定）、PipeWire `1.4.2`（`pipewire` / `pipewire-pulse` / `wireplumber` `0.5.8`）
- **画面・ランチャー**: 内蔵 LCD 側 `M5CardputerZero-APPLaunch`（`seat1`、内蔵ターミナル `UISTPage` は横 45 桁 × 縦 10 行、`TERM=st-256color`）／HDMI 外部出力側 Wayland（`labwc`）。`APPLaunch` プロセスには `XDG_RUNTIME_DIR=/run/user/1000`、`DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`、および `/usr/sbin` を含む `PATH` が継承されている。
- **権限・導入ツール・メモリ**: `kernel.dmesg_restrict = 0`（一般ユーザーで `dmesg` 参照可）。`btmgmt` / `bluetoothctl` / `hciconfig` / `rfkill` / `pactl` / `wpctl` / `pw-play` / `paplay` / `speaker-test` / `busctl` / `gdbus` / `python3-dbus` が導入済みである。メモリは `352 MB`、`CmaTotal` は `64 MB` である。

### 1.2 既知の Bluetooth 接続課題（事実）

[Bluetooth機器接続検証結果と既知問題.md](./Bluetooth機器接続検証結果と既知問題.md) に記録された実機検証の結果、`M5CardputerZero-APPLaunch` 標準の `Settings` → `Bluetooth` 画面では以下の課題が確認されている。

1. **BLE キーボード（Logicool `K250`）**:
   - `Settings` → `Bluetooth` ではパスキーが画面へ表示されないまま約 3 秒後に `Authentication Canceled` で失敗する。
   - `bluetoothctl`（`agent DisplayOnly`）で直接ペアリングを試行した場合も、対象カーネルが BLE Secure Connections の Passkey Entry 中にキーボードから送信される SMP コマンド `0x0e`（`Pairing Keypress Notification`）を `unexpected SMP command 0x0e` として拒否・破棄するため、パスキー手入力による認証が成立しない。
   - 未ペアリング状態で先に `trust` を付与すると、`bluetoothd` の自動再接続が手動の `pair` 処理と競合し、`Authentication Failure (0x05)` で失敗する。
   - 初回ペアリング時のみ `btmgmt sc off` とし、`bluetoothctl` の `agent NoInputNoOutput`（Just Works）で `pair` 成功後に `trust` → `connect` を行う手順により接続および OS 再起動後（`secure-conn on` 復帰後）の自動再接続が成立することが実機で実証済みである。
2. **BLE マウス（`SC-Mouse1585`）**:
   - `Settings` → `Bluetooth` では `Authentication Timeout` または `Page Timeout` で失敗する。
   - ペアリング待機へ入れ直すたびにアドバタイズされる MAC アドレスが変化する。
   - `btmgmt sc off` は不要であり、既定の `secure-conn on` のまま `bluetoothctl`（`agent NoInputNoOutput`、`scan le`、`pair` → `trust` → `connect`）で接続およびスリープ復帰後の自動再接続が成立することが実機で実証済みである。
3. **BR/EDR イヤホン（`FS-TWSGKDA03` および `DAISO_TWS005`、いずれも `bluetooth:v05D6p000Ad0240`）**:
   - `Settings` → `Bluetooth` では `Remote Name Request` の `Page Timeout (0x04)` による一覧未表示や、`Trusted: no` のまま残る問題が発生した。また、既定 `pageto`（5.12 秒）では至近距離（`RSSI: -56 dBm`）でも `Page Timeout (0x04)` が発生した。
   - HDMI 非接続・`hci0` 正常状態・`hciconfig hci0 pageto 16000`（10 秒）・`bluetoothctl` 一貫登録（`pair` → `trust` → `connect`）・`a2dp-sink` 明示切替により、`FS-TWSGKDA03` でテスト音・`M5CardputerZero-Music`・ケース出し入れ自動再接続まで正常発音（`btmon` 欠損約 5%）、`DAISO_TWS005` でも発音を確認した（ただし `DAISO_TWS005` は欠損約 39% と不安定で途切れ・無音が出やすい）。
   - HDMI 接続中も途切れやすくなる上、**`HDMICast` を ON にしたタイミング**で `vc4-drm` の GEM DMA 確保失敗と同時に `AVDTP Suspend/Abort timed out`、`hci0: command 0x0408 tx timeout`、`hci0: link tx timeout`、`killing stalled connection` が連続発生し強制切断された。
4. **コントローラ（`hci0`）のハング**:
   - `command 0x0408 tx timeout` 発生後に `Opcode 0x200c failed: -110` / `Opcode 0x0401 failed: -110` でスキャン不能（`org.bluez.Error.InProgress`）となるハングが実機で再発した。`btmgmt power off` および `rfkill` では復帰不能であったが、`modprobe -r hci_uart` → `modprobe hci_uart` → `bluetooth.service` 再起動で OS 再起動なしに完全復帰することを 2 回実証した。
5. **旧 BR/EDR キーボード（`20:20:01:3F:D8:03`）**:
   - `Page Timeout (0x04)` により接続できず、回避手順は未確立である。

### 1.3 利用体験上の要件

- `M5CardputerZero-APPLaunch` に登録されたアプリケーションとして内蔵 LCD 上で起動し、本体内蔵キーボードのみで全操作を完結できること。
- 標準の `Settings` → `Bluetooth` と同様に、現在接続中・登録済み機器の表示、周辺機器のスキャン、検出機器の登録・接続、および登録済み機器の再接続・管理を行えること。

---

## 2. 決定事項（Decision）

### 2.1 UI 形態および `M5CardputerZero-APPLaunch` への統合

- 本アプリケーションは、`M5CardputerZero-APPLaunch` の `Terminal=true` アプリケーション（内蔵ターミナル `UISTPage`：横 45 桁 × 縦 10 行、`TERM=st-256color`）として動作する固定レイアウト TUI とする。
- `CpZ_ExtKB`（`tui.py`）で実証された手法を踏襲し、最終行末の改行を抑止した 45 桁 × 10 行の固定画面描画および raw モードのキー入力処理により、本体内蔵キーボード（`Up`/`Down`/`Left`/`Right`/`Enter`/`Esc` および補助キー）のみで操作を完結させる。
- 色彩設計は `TERM=st-256color` を活用した高コントラスト配色とし、特別に注意を引く必要がある警告・エラー表示を除き過度な原色の使用を避ける。
- `/usr/share/APPLaunch/applications/` への `.desktop` ファイル配置および `/usr/share/APPLaunch/share/images/` への `100 × 100` RGBA PNG アイコン配置によりホーム画面へ登録する。

### 2.2 画面構成および基本 UX

`Settings` → `Bluetooth` と同等の利用手順を 45 桁 × 10 行の制約内へ収めるため、以下の構成を基本とする。

1. **メイン画面（接続中・登録済み機器一覧）**:
   - Bluetooth アダプタの稼働状態（電源および Secure Connections 状態）、登録済み・接続中機器の一覧（接続状態・`Trusted` 状態・種別・名称、上下スクロール対応）、選択中機器の MAC アドレス等の補助情報、ステータス／エラー表示行、キーガイドを表示する。
   - 登録済み機器を選択して `Connect`（再接続）、`Disconnect`、`Trust` 付与、`Remove`（登録解除）、およびオーディオ機器向けプロファイル確認等の操作を実行できる。
2. **スキャン画面**:
   - スキャン方式（`LE` / `BR/EDR` / `Auto`）を切り替えて周辺機器を検索し、名称（未取得時は MAC アドレス）・種別・RSSI 等を一覧表示する。
   - ペアリング待機ごとに MAC アドレスが変化する BLE マウス等に対応するため、スキャン結果を随時更新し、最新のアドバタイズ対象を選択できるようにする。
3. **接続・登録実行および低層エラー案内**:
   - 検出機器の選択後に機器種別・方式に応じたペアリング手順を実行し、進捗およびエラー内容を画面内へ表示する。

### 2.3 BlueZ 制御方式および実装言語・依存方針

- 標準の `Settings` → `Bluetooth` 画面には依存せず、BlueZ が提供するコマンドラインインターフェース（`bluetoothctl`、`btmgmt`、`hciconfig`）およびコントローラ復帰用の `modprobe` / `systemctl` を直接統制する。また、オーディオプロファイルの確認・切替および簡易テスト音再生には `pactl` および `paplay` を利用する。
- `bluetoothctl` は非対話パイプ入力では `bluetoothd` 接続完了前にコマンドが流れ `Failed to register agent object` となること、また `scan off` 直後に `Discovering: no` を待たず `pair` を送ると `ConnectionAttemptFailed` となることが実機で判明した。したがって、`bluetoothctl` の対話操作は **Python 標準ライブラリ `pty` を用いた単一セッション制御**とし、イベント応答（`Agent registered`、`Discovering: no`、`Pairing successful` 等）を同期監視する。
- 実装言語は **Python 3（標準ライブラリのみ）** とし、追加の `pip` パッケージへの依存を持たない構成を採用する（`CpZ_ExtKB` と同一方針）。

### 2.4 機器種別に応じたペアリング手順の分岐・安全復帰およびコントローラリセット

実機検証で確立した知見に基づき、以下の制御規則を必須仕様とする。

1. **`pair` 先行後の `trust` 付与の徹底**:
   - 未ペアリング機器への先行 `trust` による競合（`Authentication Failure (0x05)`）を防止するため、新規登録時は**必ず `pair` の成功確認後に `trust` および `connect` を実行する**。
2. **機器種別・方式に応じた手順分岐**:
   - **BLE キーボード向け安全モード（SMP `0x0e` 回避）**:
     - 初回ペアリング時のみ一時的に `btmgmt power off` → `btmgmt sc off` → `btmgmt power on` を実行し、PTY 経由の `bluetoothctl` にて `agent NoInputNoOutput`（Just Works）および `scan le` を用いて `pair` → `trust` → `connect` を実行する。
     - ペアリング完了時（成功・失敗およびアプリ終了・中断時を含む）には、安全のため速やかに `btmgmt sc on` へ自動復帰させる。
   - **BLE 標準モード（マウス等 Just Works 機種）**:
     - 既定の `secure-conn on` を維持したまま、`agent NoInputNoOutput` および `scan le` を用いて `pair` → `trust` → `connect` を実行する。
   - **BR/EDR・オーディオ機器モード**:
     - 既定の `secure-conn on` を維持したまま、事前に `sudo hciconfig hci0 pageto 16000`（10 秒）を設定した上で `scan bredr` → `scan off`・`Discovering: no` 待機 → `pair` → `trust` → `connect` を実行する。
     - WirePlumber が過去の `off` / `headset-head-unit` 状態を保持し得るため、接続後に `pactl list cards` で `Active Profile` を確認し、`a2dp-sink` が利用可能かつ未選択の場合は `pactl set-card-profile bluez_card.<MAC_U> a2dp-sink` および `pactl set-default-sink bluez_output.<MAC_U>.1` を明示実行する。
     - 機器アクション画面から `paplay` による短いステレオテスト音再生（Python 標準ライブラリ `wave` で一時 WAV を生成・再生後削除）を実行できるようにする。
3. **既知低層エラーの検知と可視化**:
   - `bluetoothctl` / `btmgmt` / `hciconfig` の応答および `dmesg`（一般ユーザー参照可能）から、`unexpected SMP command 0x0e`、`Page Timeout (0x04)`、`Connection Timeout (0x08)`、`Authentication Failure (0x05)`、`AVDTP Start/Suspend timed out`、`hci0: command 0x0408 tx timeout` / `link tx timeout` 等の低層エラーを検知し、画面上のステータス領域へ原因および対処の目安を簡潔に表示する。
4. **`hci0` ハング検知およびコントローラリセット機能**:
   - `hciconfig hci0 pageto` の `Connection timed out (110)` や `dmesg` の `command 0x0408 tx timeout` / `failed: -110` によりコントローラハングを検知した場合、または利用者がメニューから明示選択した場合に、`sudo modprobe -r hci_uart` → 待機 → `sudo modprobe hci_uart` → 待機 → `sudo systemctl restart bluetooth.service` により OS 再起動なしで `hci0` を再初期化する機能を提供する。

### 2.5 権限前提および配布形態

- `btmgmt`（`power` / `sc`）、`hciconfig`（`pageto`）、および `hci0` リセット（`modprobe` / `systemctl restart bluetooth.service`）の実行には管理者権限を要するため、`CpZ_ExtKB` と同様に、実行ユーザーがパスワードなし `sudo`（`NOPASSWD`、M5Imager 等の標準初期ユーザー環境で既定有効）を有することを前提とする。`sudo -n` が実行できない環境では処理を安全に中断し、権限不足である旨を画面へ表示する。
- なお、`dmesg` の参照（`kernel.dmesg_restrict = 0`）および `pactl` / `paplay` の実行（`APPLaunch` 継承環境変数あり）については一般ユーザー権限で動作することを実機で確認済みである。
- 配布形態は `CpZ_ExtKB` と同様の Debian パッケージ（`Architecture: all`、`.deb`）および開発向けインストールスクリプトとする。

---

## 3. 検討した代替案（Alternatives Considered）

### 3.1 BlueZ D-Bus API を Python バインディング（`dbus-python` 等）で直接制御する案

- **利点**: CLI 出力の文字列解析を避けられ、BlueZ プロパティ監視や `org.bluez.Agent1` 実装を構造的に扱える。
- **不採用とした理由**: 実機確認により `python3-dbus` が導入済みであることは判明したものの、初期構築においては `CpZ_ExtKB` と同一の「Python 3 標準ライブラリのみ」制約および実機実証済みの `bluetoothctl`（PTY 制御）／`btmgmt`／`hciconfig` による直接統制を優先する。将来、複雑な対話エージェント（MITM パスキー表示等）で CLI 制御の限界が顕在化した場合は再評価する。

### 3.2 標準 `Settings` → `Bluetooth` 画面の改修または Wayland GUI アプリ化

- **不採用とした理由**: `M5CardputerZero-APPLaunch` バイナリ本体は外部提供物であり、パスキー未表示の直接原因も未特定であるため改修リスクが高い。また、Wayland（`labwc`）は HDMI 外部出力側であり、内蔵 LCD 単体での操作要件を満たさない。

### 3.3 OS 全体で `btmgmt sc off` を恒久適用する案

- **不採用とした理由**: LE Secure Connections を常時無効化することはセキュリティ上の後退を招く。実機検証において、初回ペアリング時のみ `sc off` とし OS 再起動後に既定の `secure-conn on` へ復帰した後も Logicool `K250` が正常に自動再接続することが確認されているため、恒久無効化は不要である。

### 3.4 WirePlumber の BlueZ 設定改変および `wlan0 power_save off` の常時適用案

- **不採用とした理由**: 実機検証において、`bluez5.enable-hw-volume = false`・`bluez5.codecs = [ sbc ]`・`bluez5.auto-connect = [ a2dp_sink ]` 等を WirePlumber 設定ファイルへ適用したところ、再接続時に `avdtp_connect_cb: Connection refused (111)` が生じて `a2dp-sink` プロファイルが消失した。また、`wlan0 power_save off` は `DAISO_TWS005` の RTP 欠損率を約 39% から約 22% へ下げたものの体感上の途切れ・無音解消には至らず、かつ単一アンテナ環境下で BR/EDR ページングへ悪影響を与える懸念もあるため、いずれも既定維持とする。

### 3.5 `btmgmt power off` または `rfkill` による `hci0` ハング復帰案

- **不採用とした理由**: `command 0x0408 tx timeout` ハング状態の実機において、`btmgmt power off` は `status 0x05 (Authentication Failed)`、`rfkill block` は `Error when powering off device on rfkill (-110)` となり復帰できなかった。これに対し `modprobe -r hci_uart && modprobe hci_uart` は 2 回とも完全復帰したため、ドライバ再ロード方式を採用する。

---

## 4. 影響・制約（Consequences）

### 4.1 正の影響

- SSH 接続や手動のコマンド入力を行わず、CardputerZero 本体と内蔵キーボードのみで BLE キーボード・BLE マウス・BR/EDR 機器の登録・接続・再接続を完結できる。
- `btmgmt sc off` の適用を BLE キーボード初回ペアリング処理中に限定し自動復帰させることで、セキュリティおよび他機器への影響を最小化できる。
- `CpZ_ExtKB` と同一の画面仕様（45 桁 × 10 行）、依存関係（Python 3 標準ライブラリ）、および配布形式（`.deb`）を採用するため、保守および導入手順の一貫性を確保できる。

### 4.2 負の影響・留意事項

- `bluetoothctl` および `btmgmt` の出力文字列は BlueZ の更新に伴い微細に変化し得るため、出力パーサを独立モジュール化し、実機ログに基づく単体テストで検証する必要がある。
- `UISTPage` は子プロセス終了時に `-- Press any key to exit --` の待機画面を表示する仕様である。`CpZ_ExtKB` 非導入環境でも単体動作させることを基本とし、キー 1 回の押下による復帰を許容する（`CpZ_ExtKB` との任意連携は必要に応じて検討する）。
- 複合 HID マウス（`SC-Mouse1585` 等）は副次的な `ID_INPUT_KEYBOARD=1` ノードを生成する場合があるため、`CpZ_ExtKB` 併用時の挙動は既知事項として扱う。
- `sudo`（`NOPASSWD`）を無効化している環境では、`btmgmt sc off` を伴う BLE キーボード初回ペアリングが動作しない。

---

## 5. 未検証事項および後続検証・改訂への保留範囲（Deferred Items）

以下の事項は現時点で実機未検証または抜本対策未確立であるため、実機確認の進展に応じて本 ADR の改訂または後続 ADR にて扱う。

1. **BLE キーボード＋BLE マウス＋BR/EDR イヤホンの同時接続挙動**:
   - `CYW4343A2` の 2.4 GHz 共存下において、3 種別の Bluetooth 機器を同時接続・併用した際の安定性（入力遅延・音途切れ・切断の有無）は実機未検証である。
2. **BLE キーボード初回登録直後の即時 `btmgmt sc on` 復帰挙動**:
   - OS 再起動後に `secure-conn on` へ復帰した後の自動再接続は確認済みだが、ペアリング直後に OS 再起動なしで `btmgmt power off` → `sc on` → `power on` を実行した直後の自動再接続挙動は実機未検証である。
3. **HDMICast 併用時の Bluetooth オーディオ不安定化への抜本対策**:
   - HDMICast ON 時に `vc4-drm` GEM DMA 確保失敗と同時に `hci0: link tx timeout`・強制切断が発生することが確認されている。現時点では「Bluetooth オーディオ利用時は HDMICast OFF を推奨し、ハング発生時はコントローラリセット機能で復帰する」運用前提とする。
4. **MITM 保護必須の BLE キーボードへの対応**:
   - `btmgmt sc off`（BLE Legacy Pairing）下での `agent DisplayOnly` によるパスキー入力の成否は実機未検証であり、対象機種での確認後に必要性を判断する。
5. **旧 BR/EDR キーボード（`Page Timeout (0x04)`）への対応**:
   - 個体およびコントローラ間の相性切り分けが未完了であるため、現時点では BLE キーボードの利用を前提とする。
