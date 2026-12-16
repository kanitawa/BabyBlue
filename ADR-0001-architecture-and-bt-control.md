# ADR-0001: CpZ_BTHelper の基本アーキテクチャおよび Bluetooth 制御方式

| 項目 | 内容 |
| :--- | :--- |
| ステータス | 採用（Accepted） |
| 作成日 | 2026-12-16 |
| 対象プロジェクト | `CpZ_BTHelper`（M5Stack CardputerZero 用 Bluetooth 接続補助アプリケーション） |
| 参照一次資料 | [Bluetooth機器接続検証結果と既知問題.md](./Bluetooth機器接続検証結果と既知問題.md)、`kanitawa/CpZ_ExtKB`（`README.md`、`doc/技術資料.md`、`src/cpz_extkb/tui.py`、`system/cpz-extkb.desktop`、`scripts/build_deb.sh`） |

---

## 1. 背景（Context）

### 1.1 対象環境（一次情報で確認済みの前提）

実機検証ログおよび `CpZ_ExtKB` の技術資料により確認されている CardputerZero の動作環境は以下の通りである。

- **ハードウェア**: M5Stack CardputerZero（Raspberry Pi Compute Module Zero 搭載、無線モジュール `CYW4343A2` / Murata Type-1YN、内蔵 LCD 320 × 170 px）
- **OS・カーネル**: Raspberry Pi OS（Debian GNU/Linux 13 `trixie`、`aarch64`）、Linux `6.18.39+rpt-rpi-v8`
- **Bluetooth・オーディオスタック**: BlueZ（`bluetoothd`、MGMT ver 1.23、既定設定 `powered bondable ssp br/edr le secure-conn`）、PipeWire `1.4.2`（`pipewire` / `pipewire-pulse` / `wireplumber`）
- **画面・ランチャー**: 内蔵 LCD 側 `M5CardputerZero-APPLaunch`（`seat1`、内蔵ターミナル `UISTPage` は横 45 桁 × 縦 10 行、`TERM=st-256color`）／HDMI 外部出力側 Wayland（`labwc`）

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
3. **BR/EDR イヤホン（`DAISO_TWS005`）**:
   - 初回スキャン時に `Remote Name Request` が `Page Timeout (0x04)` となり一覧へ表示されない事象が生じた。接近後に `Settings` → `Bluetooth` からペアリング・再接続自体は成功したものの、`Trusted: no` のまま残った。
   - 接続後も AVDTP（A2DP）接続失敗により `a2dp-sink` プロファイルが消失し、通話用 HFP 16 kHz モノラル（`SUSPENDED`）へ落ちて無音となる事象が確認されている（無音解消手順は実機未検証）。
4. **旧 BR/EDR キーボード（`20:20:01:3F:D8:03`）**:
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

- 標準の `Settings` → `Bluetooth` 画面には依存せず、BlueZ が提供するコマンドラインインターフェース（`bluetoothctl` および `btmgmt`）を直接統制する。また、オーディオプロファイル状態の参照・確認には `pactl` 等を利用する。
- 実装言語は **Python 3（標準ライブラリのみ）** とし、追加の `pip` パッケージへの依存を持たない構成を採用する（`CpZ_ExtKB` と同一方針）。

### 2.4 機器種別に応じたペアリング手順の分岐と安全復帰

実機検証で確立した知見に基づき、以下の制御規則を必須仕様とする。

1. **`pair` 先行後の `trust` 付与の徹底**:
   - 未ペアリング機器への先行 `trust` による競合（`Authentication Failure (0x05)`）を防止するため、新規登録時は**必ず `pair` の成功確認後に `trust` および `connect` を実行する**。
2. **機器種別・方式に応じた手順分岐**:
   - **BLE キーボード向け安全モード（SMP `0x0e` 回避）**:
     - 初回ペアリング時のみ一時的に `btmgmt power off` → `btmgmt sc off` → `btmgmt power on` を実行し、`bluetoothctl` にて `agent NoInputNoOutput`（Just Works）および `scan le` を用いて `pair` → `trust` → `connect` を実行する。
     - ペアリング完了時（成功・失敗およびアプリ終了・中断時を含む）には、安全のため速やかに `btmgmt sc on` へ自動復帰させる。
   - **BLE 標準モード（マウス等 Just Works 機種）**:
     - 既定の `secure-conn on` を維持したまま、`agent NoInputNoOutput` および `scan le` を用いて `pair` → `trust` → `connect` を実行する。
   - **BR/EDR・オーディオ機器モード**:
     - 既定の `secure-conn on` を維持したままスキャンおよび `pair` → `trust` → `connect` を実行し、`Trusted: yes` を確実に付与する。
3. **既知低層エラーの検知と可視化**:
   - `bluetoothctl` / `btmgmt` の応答やシステムログから、`unexpected SMP command 0x0e`、`Page Timeout (0x04)`、`Connection Timeout (0x08)`、`Authentication Failure (0x05)`、`AVDTP Start timed out` 等の低層エラーを検知し、画面上のステータス領域へ原因および対処の目安を簡潔に表示する。

### 2.5 権限前提および配布形態

- `btmgmt` によるコントローラ設定変更（`power` / `sc`）には管理者権限を要するため、`CpZ_ExtKB` と同様に、実行ユーザーがパスワードなし `sudo`（`NOPASSWD`、M5Imager 等の標準初期ユーザー環境で既定有効）を有することを前提とする。`sudo -n` が実行できない環境では処理を安全に中断し、権限不足である旨を画面へ表示する。
- 配布形態は `CpZ_ExtKB` と同様の Debian パッケージ（`Architecture: all`、`.deb`）および開発向けインストールスクリプトとする。

---

## 3. 検討した代替案（Alternatives Considered）

### 3.1 BlueZ D-Bus API を Python バインディング（`dbus-python` 等）で直接制御する案

- **利点**: CLI 出力の文字列解析を避けられ、BlueZ プロパティ監視や `org.bluez.Agent1` 実装を構造的に扱える。
- **不採用とした理由**: CardputerZero 標準 OS 環境における `python3-dbus` 等の標準導入状況は一次情報として未確認であり、追加依存または外部パッケージ導入を要する可能性がある。初期構築においては `CpZ_ExtKB` と同一の「Python 3 標準ライブラリのみ」制約を優先し、実機実証済みの `bluetoothctl` / `btmgmt` 制御を採用する。将来 CLI 制御に構造的な限界が生じた場合は、実機環境の依存状況を確認した上で再評価する。

### 3.2 標準 `Settings` → `Bluetooth` 画面の改修または Wayland GUI アプリ化

- **不採用とした理由**: `M5CardputerZero-APPLaunch` バイナリ本体は外部提供物であり、パスキー未表示の直接原因も未特定であるため改修リスクが高い。また、Wayland（`labwc`）は HDMI 外部出力側であり、内蔵 LCD 単体での操作要件を満たさない。

### 3.3 OS 全体で `btmgmt sc off` を恒久適用する案

- **不採用とした理由**: LE Secure Connections を常時無効化することはセキュリティ上の後退を招く。実機検証において、初回ペアリング時のみ `sc off` とし OS 再起動後に既定の `secure-conn on` へ復帰した後も Logicool `K250` が正常に自動再接続することが確認されているため、恒久無効化は不要である。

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

## 5. 未検証事項および後続 ADR への保留範囲（Deferred Items）

以下の事項は一次情報上「実機未検証」または「未確立」であるため、本 ADR では設計を固定せず、実機での切り分け検証完了後に後続の ADR にて確定する。

1. **BR/EDR イヤホン（`DAISO_TWS005`）の無音解消仕様**:
   - `trust` 付与後の再接続、`pw-play` / `paplay` 等によるオーディオ層とアプリ層の切り分け、`pactl set-card-profile` による `a2dp-sink` 明示切替、WirePlumber の `bluez5.auto-connect` 調整、および 2.4 GHz 無線共存負荷（`wlan0 power_save off` 等）の実機検証結果を受け、オーディオ修復およびテスト音再生の詳細仕様を確定する。
2. **MITM 保護必須の BLE キーボードへの対応**:
   - `btmgmt sc off`（BLE Legacy Pairing）下での `agent DisplayOnly` によるパスキー入力の成否は実機未検証であり、対象機種での確認後に必要性を判断する。
3. **旧 BR/EDR キーボード（`Page Timeout (0x04)`）への対応**:
   - 個体およびコントローラ間の相性切り分けが未完了であるため、現時点では BLE キーボードの利用を前提とする。
4. **実機権限・環境変数の詳細確認（一次情報未確認事項）**:
   - 一般ユーザーからの `dmesg` 参照可否（`kernel.dmesg_restrict` の設定値）および `APPLaunch` 配下の TUI における PipeWire 関連環境変数（`XDG_RUNTIME_DIR`、`DBUS_SESSION_BUS_ADDRESS` 等）の継承状況については、実装着手前に実機で確認する。
