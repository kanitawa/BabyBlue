# ADR-0001: BabyBlue の基本アーキテクチャおよび Bluetooth 制御方式

| 項目 | 内容 |
| :--- | :--- |
| ステータス | 採用（Accepted） |
| 作成日 | 2026-12-16（改訂：2026-12-17、アプリ名を `BabyBlue`（旧称 `CpZ_BTHelper`）へ変更） |
| 対象プロジェクト | `BabyBlue`（M5Stack CardputerZero 用 Bluetooth 接続補助アプリケーション） |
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

1. **キーボード（BLE 2 機種および旧 BR/EDR 1 機種）**:
   - **Logicool `K250`（BLE / Passkey Entry 機種）**:
     - `Settings` → `Bluetooth` ではパスキーが画面へ表示されないまま約 3 秒後に `Authentication Canceled` で失敗する。
     - `bluetoothctl`（`agent DisplayOnly`）で直接ペアリングを試行した場合も、対象カーネルが BLE Secure Connections の Passkey Entry 中にキーボードから送信される SMP コマンド `0x0e`（`Pairing Keypress Notification`）を `unexpected SMP command 0x0e` として拒否・破棄するため、パスキー手入力による認証が成立しない。
     - 未ペアリング状態で先に `trust` を付与すると、`bluetoothd` の自動再接続が手動の `pair` 処理と競合し、`Authentication Failure (0x05)` で失敗する。
     - 初回ペアリング時のみ `btmgmt sc off` とし、`bluetoothctl --agent NoInputNoOutput`（Just Works）で `pair` 成功後に `trust` → `connect` を行う手順により接続が成立し、**OS 再起動後だけでなく、OS 再起動なしで即時 `btmgmt power off` → `sc on` → `power on` へ復帰した直後も、明示 `connect` なしで数秒後の打鍵により自動再接続・入力が成立する**ことを実機で実証済みである（なお、ペアリング待機入れ直し時に MAC 末尾が変化する個体挙動も確認済み）。
   - **`Fintie Keyboard`（SKU: `EB00074`、BLE / Just Works 許容機種）**:
     - `btmgmt sc off` は不要であり、既定の `secure-conn on` のまま `bluetoothctl`（`agent NoInputNoOutput`、`scan le`、`pair` → `trust` → `connect`）で 1 回で登録・接続に成功し、省電力切断後の打鍵による自動再接続・入力まで正常動作することを実機で実証済みである（`0x0e` エラーなし）。
   - **旧 BR/EDR キーボード（`20:20:01:3F:D8:03`）**:
     - `Page Timeout (0x04)` により接続できず、回避手順は未確立である。
2. **マウス（BLE マウス：`SC-Mouse1585`）**:
   - `Settings` → `Bluetooth` では `Authentication Timeout` または `Page Timeout` で失敗する。
   - ペアリング待機へ入れ直すたびにアドバタイズされる MAC アドレスが変化する。
   - `btmgmt sc off` は不要であり、既定の `secure-conn on` のまま `bluetoothctl`（`agent NoInputNoOutput`、`scan le`、`pair` → `trust` → `connect`）で接続およびスリープ復帰後の自動再接続が成立することが実機で実証済みである。ただし、Wayland（HDMI 出力）上でのポインタ動作には体感上のカクつきが見られた（直接原因は未特定）。
3. **イヤホン（BR/EDR 完全ワイヤレス 2 機種：`FS-TWSGKDA03` および `DAISO_TWS005`）**:
   - `Settings` → `Bluetooth` では `Remote Name Request` の `Page Timeout (0x04)` による一覧未表示や、`Trusted: no` のまま残る問題が発生した。
   - HDMI 接続中も音が途切れやすく、`HDMICast` を ON にしたタイミングでは `vc4-drm` の GEM DMA 確保失敗と同時に `AVDTP Suspend/Abort timed out`、`hci0: command 0x0408 tx timeout`、`hci0: link tx timeout`、`killing stalled connection` が連続発生し強制切断された。
   - さらに 2026-12-17 午後の切り分け検証において、**HDMI 非接続・HDMICast OFF・既定 `pageto`（5.12 秒）・未登録クリーン状態**で `FS-TWSGKDA03` をオーディオ専用処理なしの汎用 `bluetoothctl` 手順（`scan on` → `pair` → `trust` → `connect`）で登録したところ、1 回（約 12 秒）で登録・接続および自動 `a2dp-sink` / 既定 Sink 化まで成立したものの、再生開始直後に `AVDTP Start / Abort: Connection timed out (110)` および `Acquire .../sep1/fd0 returned error: org.bluez.Error.Failed` が発生して無音となり、通話用 HFP（`headset-hf-output` / mono）へ自動フォールバックし、HFP 側でも `Failure in Bluetooth audio transport` および `hci0` ハングを起こした。
   - これにより、Bluetooth オーディオの不安定さは HDMI / HDMICast 併用時に限らず、CardputerZero 本体側の無線構造（`CYW4343A2` の 2.4 GHz 共用等）に起因する制約であることが確定した。
4. **コントローラ（`hci0`）のハング**:
   - `command 0x0408 tx timeout` 発生後に `Opcode 0x200c failed: -110` / `Opcode 0x0401 failed: -110` でスキャン不能（`org.bluez.Error.InProgress`）となるハングが実機で再発した。`btmgmt power off` および `rfkill` では復帰不能であったが、`modprobe -r hci_uart` → `modprobe hci_uart` → `bluetooth.service` 再起動で OS 再起動なしに完全復帰することを 3 回実証した。

### 1.3 利用体験上の要件

- `M5CardputerZero-APPLaunch` に登録されたアプリケーションとして内蔵 LCD 上で起動し、本体内蔵キーボードのみで全操作を完結できること。
- 標準の `Settings` → `Bluetooth` と同様に、現在接続中・登録済み機器の表示、周辺機器のスキャン、検出機器の登録・接続、および登録済み機器の再接続・管理を行えること。

---

## 2. 決定事項（Decision）

### 2.1 UI 形態および `M5CardputerZero-APPLaunch` への統合

- 本アプリケーションは、`M5CardputerZero-APPLaunch` の `Terminal=true` アプリケーション（内蔵ターミナル `UISTPage`：横 45 桁 × 縦 10 行、`TERM=st-256color`）として動作する固定レイアウト TUI とする。表示言語は全角文字幅ズレを防ぐため英語（ASCII）とする。
- `CpZ_ExtKB`（`tui.py`）で実証された手法を踏襲し、最終行末の改行を抑止した 45 桁 × 10 行の固定画面描画および raw モードのキー入力処理により、本体内蔵キーボードのみで操作を完結させる。
- **CardputerZero 物理配列および `UISTPage` 挙動に適合したキー操作設計**:
  - カーソル移動は矢印キーに加え、内蔵キーボードで `Fn` を押し損ねた際に入力される英字キー（`F`=↑、`X`=↓、`Z`=←、`C`=→、大小文字とも）を同等に受け付け、これら 4 キーには動作ショートカットを割り当てない。
  - アクション画面への遷移は `Enter` および `→`/`C`、サブ画面からメイン画面への復帰は `Esc` および `←`/`Z` とする。
  - 過戻り防止と他アプリとの操作感統一のため、メイン画面での `Esc` 短押しは `Hold Esc to exit` を表示し、約 0.7〜0.8 秒の長押し（`UISTPage` が送出する `\x1b` キーリピートを検知し、`APPLaunch` 側の強制終了が発動する手前で処理）によりクリーン終了する（`q` キーでの終了も併用）。
- 色彩設計は `TERM=st-256color` を活用した高コントラスト配色とし、特別に注意を引く必要がある警告・エラー表示を除き過度な原色の使用を避ける。
- `/usr/share/APPLaunch/applications/` への `.desktop` ファイル配置および `/usr/share/APPLaunch/share/images/` への `100 × 100` RGBA PNG アイコン配置によりホーム画面へ登録する。

### 2.2 画面構成および基本 UX

`Settings` → `Bluetooth` および Blueman（`blueman-manager`）の最小構成に相当する利用手順を 45 桁 × 10 行の制約内へ収めるため、以下の構成を基本とする。

1. **メイン画面（接続中・登録済み機器一覧）**:
   - Bluetooth アダプタの稼働状態（電源および Secure Connections 状態）、登録済み・接続中機器の一覧（接続状態・`Trusted` 状態・種別 `[KB]`/`[MS]`/`[BT]`・名称、上下スクロール対応）、選択中機器の MAC アドレス等の補助情報、ステータス／エラー表示行、キーガイドを表示する。
   - 誤操作防止のため、`hci0` コントローラリセット機能は単押しショートカットとせず、メイン画面リスト内の専用メニュー項目（`[! Reset BT (hci0)]`）から `y/N` 2 段階確認を経て実行する。
2. **機器アクション画面（専用サブ画面）**:
   - メイン画面で登録済み機器を選択（`Enter` / `→` / `C`）すると 45 × 10 の専用サブ画面へ遷移し、`Connect` / `Disconnect`（接続状態に応じた切替）、`Trust`（未設定時）、`Remove Device`（`y/N` 2 段階確認付き）、`Back` を実行できる。
3. **スキャン・新規登録画面（`s` キーまたはメニュー）**:
   - スキャン方式（`LE` / `Auto`、`m` キー切替）で周辺機器を検索し、名称（未取得時は MAC アドレス）・種別・RSSI 等を一覧表示する。
   - ペアリング待機ごとに MAC アドレスが変化する BLE マウス・キーボードに対応するため、スキャン結果を随時更新し、最新のアドバタイズ対象を選択できるようにする。
4. **接続・登録実行（自動フォールバック）および低層エラー案内**:
   - 検出機器の選択後、利用者へ方式選択を強いず、まず **標準モード（`SC:ON`）** を試行し、失敗時に自動で **BLE キーボード安全モード（`SC:OFF` → 短時間再スキャン → `pair` → `trust` → `connect` → 即時 `SC:ON` 復帰）** へフォールバックする。進捗およびエラー内容は画面内へ表示する。
   - また、万一 `SC:OFF` ペアリング中に `APPLaunch` 側で強制終了された場合に備え、アプリ起動時に `SC:OFF` 残存を検知した場合は自動で `SC:ON` へ復帰する安全ガードを備える。

### 2.3 BlueZ 制御方式および実装言語・依存方針

- 標準の `Settings` → `Bluetooth` 画面には依存せず、BlueZ が提供するコマンドラインインターフェース（`bluetoothctl`、`btmgmt`、および `hci0` ハング検知用の `hciconfig`）とコントローラ復帰用の `modprobe` / `systemctl` のみを直接統制する。PipeWire / PulseAudio 関連コマンド（`pactl` / `paplay` 等）への依存は持たない。
- `bluetoothctl` は非対話パイプ入力では `bluetoothd` 接続完了前にコマンドが流れ `Failed to register agent object` となること、起動直後に `agent off` を送ると既定エージェント自動登録と競合して `Agent is already registered` で `NoInputNoOutput` への切替が無視される場合があること、`scan off` 直後に `Discovering: no` を待たず `pair` を送ると `ConnectionAttemptFailed` となること、およびスキャン終了後に時間が空くと未登録デバイスが `[DEL]` で消えて `not available` となることが実機で判明した。したがって、`bluetoothctl` の対話操作は **Python 標準ライブラリ `pty` を用いた `bluetoothctl --agent NoInputNoOutput` 単一セッション制御**とし、イベント応答（`Agent registered`、`Discovering: no`、`Pairing successful` 等）を同期監視する。
- 実装言語は **Python 3（標準ライブラリのみ）** とし、追加の `pip` パッケージへの依存を持たない構成を採用する（`CpZ_ExtKB` と同一方針）。

### 2.4 対象スコープ・ペアリング手順の分岐・安全復帰およびコントローラリセット

実機検証で確立した知見および実用性の評価に基づき、本アプリケーションの主対象を **BLE キーボード（SMP `0x0e` 回避ペアリング）および汎用 BT/BLE 機器の登録・管理** とし、以下の制御規則を必須仕様とする。

1. **`pair` 先行後の `trust` 付与の徹底**:
   - 未ペアリング機器への先行 `trust` による競合（`Authentication Failure (0x05)`）を防止するため、新規登録時は**必ず `pair` の成功確認後に `trust` および `connect` を実行する**。
2. **機器種別（キーボード／マウス／イヤホン）ごとの方針およびペアリング方式の分岐**:
   - **キーボード（主対象）**:
     - **BLE キーボード向け安全モード（SMP `0x0e` 回避、`Logi K250` 等）**: 初回ペアリング時のみ一時的に `btmgmt power off` → `btmgmt sc off` → `btmgmt power on` を実行し、PTY 経由の `bluetoothctl --agent NoInputNoOutput` および `scan le` を用いて `pair` → `trust` を実行する。完了時（成功・失敗およびアプリ終了・中断時を含む）には速やかに `btmgmt power off` → `sc on` → `power on` へ自動復帰させ、登録成功時はさらに `systemctl restart bluetooth.service` で `bluetoothd`（`input-hog` プロファイル）を再同期してから接続する（2026-12-17 の E2E 検証において、`btmgmt` による電源切替後に `bluetoothd` を再同期しない場合 `input-hog profile accept failed` / `Report Map read failed` で HID 入力が生成されない事象と、再同期により手動リセット不要で即座に入力開通する動作を実機実証済み）。
     - **標準モード（Just Works 許容機種、`Fintie Keyboard` 等）**: 既定の `secure-conn on` を維持したまま `bluetoothctl --agent NoInputNoOutput` および `scan le` で `pair` → `trust` → `connect` を実行する。
   - **マウス（標準・汎用モードで対応、Wayland 最適化は対象外）**:
     - 既定の `secure-conn on` を維持したまま標準モード（`scan le` → `pair` → `trust` → `connect`）で登録・再接続を行う（可変 MAC に対応）。HDMI / Wayland 上のポインタ応答のカクつき改善は対象外とする。
   - **イヤホン（オーディオ専用機能はスコープ除外）**:
     - `pactl` による `a2dp-sink` プロファイル強制切替・既定 Sink 設定、`paplay` / `wave` によるテスト音再生、および BR/EDR オーディオ向け `hciconfig pageto 16000` 専用調整は、本体側の無線構造制約により実用的な再生品質を保証できないため**スコープ外（非実装）**とする。標準・汎用モード（`scan on`）で登録・接続すること自体は妨げないが、プロファイル切替や再生品質はサポート対象外とする。
3. **既知低層エラーの検知と可視化**:
   - `bluetoothctl` / `btmgmt` / `hciconfig` の応答および `dmesg`（一般ユーザー参照可能）から、`unexpected SMP command 0x0e`、`Page Timeout (0x04)`、`Connection Timeout (0x08)`、`Authentication Failure (0x05)`、`hci0: command 0x0408 tx timeout` / `link tx timeout` 等の低層エラーを検知し、画面上のステータス領域へ原因および対処の目安を簡潔に表示する。
4. **`hci0` ハング検知およびコントローラリセット機能**:
   - `hciconfig hci0 pageto` の `Connection timed out (110)` や `dmesg` の `command 0x0408 tx timeout` / `failed: -110` によりコントローラハングを検知した場合、または利用者がメニューから明示選択した場合に、`sudo modprobe -r hci_uart` → 待機 → `sudo modprobe hci_uart` → 待機 → `sudo systemctl restart bluetooth.service` により OS 再起動なしで `hci0` を再初期化する機能を提供する。

### 2.5 権限前提および配布形態

- `btmgmt`（`power` / `sc`）および `hci0` リセット（`modprobe` / `systemctl restart bluetooth.service`）の実行には管理者権限を要するため、`CpZ_ExtKB` と同様に、実行ユーザーがパスワードなし `sudo`（`NOPASSWD`、M5Imager 等の標準初期ユーザー環境で既定有効）を有することを前提とする。`sudo -n` が実行できない環境では処理を安全に中断し、権限不足である旨を画面へ表示する。
- なお、`dmesg` の参照（`kernel.dmesg_restrict = 0`）については一般ユーザー権限で動作することを実機で確認済みである。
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

### 3.6 Bluetooth オーディオ専用制御（`a2dp-sink` 強制切替・テスト音再生等）をアプリへ組み込む案

- **不採用とした理由**: 2026-12-17 午後の切り分け検証により、HDMI 非接続・HDMICast OFF のクリーン環境であっても、`FS-TWSGKDA03` の再生開始時に `AVDTP Start / Abort: Connection timed out (110)` → `Acquire .../sep1/fd0 returned error: org.bluez.Error.Failed` → HFP（mono）フォールバック・無音化が発生することが一次ログで確認された。HDMI / HDMICast 併用時の途切れ・強制切断も含め、本体側の無線制約（`CYW4343A2` の 2.4 GHz 共用等）により実用的な再生品質を保証できないため、PipeWire / `pactl` / `paplay` 連携やテスト音再生に実装・保守コストを割かない判断とした。

---

## 4. 影響・制約（Consequences）

### 4.1 正の影響

- SSH 接続や手動のコマンド入力を行わず、CardputerZero 本体と内蔵キーボードのみで BLE キーボードおよび汎用 BT/BLE 機器の登録・接続・再接続を完結できる。
- `btmgmt sc off` の適用を BLE キーボード初回ペアリング処理中に限定し自動復帰させることで、セキュリティおよび他機器への影響を最小化できる。
- PipeWire / `pactl` / `paplay` への依存およびオーディオ専用フローを排除することで、コードベース・テスト範囲・保守負担を大幅に簡素化できる。
- `CpZ_ExtKB` と同一の画面仕様（45 桁 × 10 行）、依存関係（Python 3 標準ライブラリ）、および配布形式（`.deb`）を採用するため、保守および導入手順の一貫性を確保できる。

### 4.2 負の影響・留意事項

- `bluetoothctl` および `btmgmt` の出力文字列は BlueZ の更新に伴い微細に変化し得るため、出力パーサを独立モジュール化し、実機ログに基づく単体テストで検証する必要がある。
- `UISTPage` は子プロセス終了時に `-- Press any key to exit --` の待機画面を表示する仕様である。`CpZ_ExtKB` 非導入環境でも単体動作させることを基本とし、キー 1 回の押下による復帰を許容する（`CpZ_ExtKB` との任意連携は必要に応じて検討する）。
- 複合 HID マウス（`SC-Mouse1585` 等）は副次的な `ID_INPUT_KEYBOARD=1` ノードを生成する場合があるため、`CpZ_ExtKB` 併用時の挙動は既知事項として扱う。
- `sudo`（`NOPASSWD`）を無効化している環境では、`btmgmt sc off` を伴う BLE キーボード初回ペアリングが動作しない。

---

## 5. 未検証事項および後続検証・改訂への保留範囲（Deferred Items）

以下の事項は現時点で実機未検証または対象外であるため、実機確認の進展に応じて本 ADR の改訂または後続 ADR にて扱う。なお、オーディオ専用機能のスコープ除外に伴い「3 機種同時接続検証」および「HDMICast 併用時の Bluetooth オーディオ対策」は対象外とし、また「BLE キーボード初回登録直後の即時 `btmgmt sc on` 復帰挙動」および「`hci0` リセット（`hci_uart` 再ロード＋`bluetooth.service` 再起動）直後の BLE キーボード自動再接続・入力開通」はいずれも 2026-12-17 の実機 E2E 検証（`Logi K250`・`Fintie Keyboard`）で実証完了したため保留一覧から除外した。

1. **MITM 保護必須の BLE キーボードへの対応**:
   - `btmgmt sc off`（BLE Legacy Pairing）下での `agent DisplayOnly` によるパスキー入力の成否は実機未検証であり、対象機種での確認後に必要性を判断する。
2. **旧 BR/EDR キーボード（`Page Timeout (0x04)`）への対応**:
   - 個体およびコントローラ間の相性切り分けが未完了であるため、現時点では BLE キーボードの利用を前提とする。
