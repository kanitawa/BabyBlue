# CpZ_BTHelper 実装計画書

| 項目 | 内容 |
| :--- | :--- |
| 作成日 | 2026-12-17 |
| 対象プロジェクト | `CpZ_BTHelper`（M5Stack CardputerZero 用 Bluetooth 接続補助 TUI アプリケーション） |
| 準拠 ADR | [ADR-0001-architecture-and-bt-control.md](./ADR-0001-architecture-and-bt-control.md) |
| 参照一次資料 | [Bluetooth機器接続検証結果と既知問題.md](./Bluetooth機器接続検証結果と既知問題.md)、`kanitawa/CpZ_ExtKB` |

---

## 1. 目的・スコープ・動作前提

### 1.1 目的
M5Stack CardputerZero の内蔵 LCD（`M5CardputerZero-APPLaunch` 内蔵ターミナル `UISTPage`：45 桁 × 10 行、`TERM=st-256color`）および本体内蔵キーボードのみで、標準 `Settings` → `Bluetooth` では登録できない BLE キーボード（`Logi K250`・`Fintie Keyboard` 等）および汎用 BLE / Bluetooth 機器の検索・登録・接続・管理・`hci0` 復帰を完結させる軽量 TUI アプリケーションを実装する。

### 1.2 スコープ
- **対象とする機能**:
  - Bluetooth アダプタ状態（電源・Secure Connections・ハング検知）の表示、および複数コントローラ検出時（内蔵 UART＋外付け USB ドングル共存時）のみ表示する操作対象切替（`Switch Adapter`）
  - 登録済み機器の一覧表示および管理（`Connect` / `Disconnect` / `Trust` / `Remove`）
  - 周辺機器スキャン（`LE` / `Auto` 切替、可変 MAC 追従）および新規登録（`Standard Pair (SC:ON)` 先行 → 失敗時自動 `KB Safe Pair (SC:OFF)` フォールバック → 即時 `SC:ON` 復帰）
  - `dmesg` / CLI 出力からの既知低層エラー検知および案内
  - コントローラハング時のリセット（選択中コントローラのバス種別に応じ、`Bus: UART` なら `hci_uart`、`Bus: USB` なら `btusb` を自動判別して再ロード＋ `bluetooth.service` 再起動）
  - `.deb`（`Architecture: all`）パッケージ化および `APPLaunch` ホーム画面統合
- **スコープ外（非実装）**:
  - Bluetooth オーディオ専用機能（PipeWire / `pactl` / `paplay` 連携、`a2dp-sink` 強制切替、テスト音再生、BR/EDR 向け `pageto` 専用調整）
  - アプリからの自動的な内蔵 BT 無効化および `/boot/firmware/config.txt` 書換（恒久的に内蔵を止める `dtoverlay=disable-bt` の手順は `README.md` の運用ガイドに留める）
  - BLE マウスの Wayland 上におけるポインタ応答最適化
  - 常駐バックグラウンドデーモン
  - Python 外部パッケージ（`pip` 依存）

### 1.3 動作前提
- OS：Raspberry Pi OS（Debian GNU/Linux 13 `trixie`、`aarch64`）、Linux `6.18.39+rpt-rpi-v8`
- ランタイム：Python 3（標準ライブラリのみ）、BlueZ（`bluetoothctl` / `btmgmt` / `hciconfig`）
- 権限：実行ユーザーがパスワードなし `sudo`（`NOPASSWD`）を有すること（未構成時は `sudo -n` チェックで安全に中断・案内）。`dmesg` 参照は一般ユーザー権限（`kernel.dmesg_restrict = 0`）

---

## 2. リポジトリおよびパッケージ構成

`CpZ_ExtKB` の構成を踏襲し、常駐サービスを持たない簡潔なレイアウトとする。

```text
CpZ_BTHelper/
├── ADR-0001-architecture-and-bt-control.md
├── Bluetooth機器接続検証結果と既知問題.md
├── IMPLEMENTATION_PLAN.md
├── README.md
├── LICENSE
├── .gitignore
├── src/
│   └── cpz_bthelper/
│       ├── __init__.py          # __version__ 定義
│       ├── models.py            # AdapterState / DeviceInfo / ActionResult 等のデータモデル
│       ├── parsers.py           # bluetoothctl / btmgmt / hciconfig / dmesg 出力パーサ
│       ├── bt_system.py         # btmgmt / hciconfig / modprobe / systemctl / dmesg / sudo -n 制御
│       ├── bt_session.py        # pty による bluetoothctl --agent NoInputNoOutput 単一セッション制御
│       ├── tui.py               # 45x10 固定画面描画・画面遷移・キー入力処理
│       └── cli.py               # エントリポイント（端末 raw モード・起動時 SC ガード・終了時復帰）
├── system/
│   ├── cpz-bthelper.desktop     # APPLaunch デスクトップエントリ（Terminal=true）
│   └── bthelper_100.png         # 100x100 RGBA PNG アイコン
├── scripts/
│   ├── build_deb.sh             # Architecture: all の .deb パッケージビルドスクリプト
│   └── generate_icon.py         # 100x100 PNG アイコン生成スクリプト（標準ライブラリ zlib/struct）
└── tests/
    ├── test_parsers.py          # 実機ログベースのパーサ単体テスト
    ├── test_bt_session.py       # PTY / モックによるセッション・フォールバック遷移テスト
    └── test_tui_logic.py        # キー入力（ZXCF / Esc長押し）・画面描画幅（45桁x10行）テスト
```

### Debian パッケージ（`cpz-bthelper`、`Architecture: all`）配置先
| 配置先パス | 役割 |
| :--- | :--- |
| `/usr/lib/cpz-bthelper/cpz_bthelper/*.py` | アプリケーション本体モジュール群 |
| `/usr/bin/cpz-bthelper-tui` | 起動ラッパー（`PYTHONPATH=/usr/lib/cpz-bthelper python3 -m cpz_bthelper.cli`） |
| `/usr/share/APPLaunch/applications/cpz-bthelper.desktop` | `APPLaunch` 登録エントリ（`Name=BTHelper`、`Terminal=true`） |
| `/usr/share/APPLaunch/share/images/bthelper_100.png` | `APPLaunch` アプリアイコン（`100 × 100` RGBA PNG） |
| `/usr/share/doc/cpz-bthelper/copyright` | ライセンス文書 |

- `Depends`: `python3, bluez`
- `postinst` / `postrm`: `CpZ_ExtKB` と同様のヘルパーにより稼働中ユーザーの `APPLaunch.service` を再起動してアイコンを即時反映する。

---

## 3. UI/UX・画面遷移・キー操作仕様

### 3.1 共通描画ルール
- **サイズ**: 厳密に横 45 桁 × 縦 10 行（最終行末の改行を抑止しスクロール崩れを防止）。
- **言語**: 英語（ASCII のみ。全角幅ズレを防止）。
- **配色**: `TERM=st-256color` の高コントラスト配色。ヘッダ・フッタは落ち着いた寒色系、本文パネルは明灰背景＋黒文字、選択行は視認性の高い反転／強調色とし、過度な原色の乱用を避け警告・エラー表示のみに注意色を用いる。

### 3.2 キーバインド仕様（実機配列・`UISTPage` 挙動準拠）
| 操作 | 割当キー（大小文字とも対応） | 備考 |
| :--- | :--- | :--- |
| カーソル上 | `Up` / `F` | CardputerZero の Fn 押し損ね対応 |
| カーソル下 | `Down` / `X` | 同上 |
| カーソル左 / 戻る | `Left` / `Z` | サブ画面からメイン画面へ戻る |
| カーソル右 / 進む | `Right` / `C` | メイン画面から Device Action へ遷移 |
| 決定 / 実行 | `Enter` | 各画面の項目実行 |
| サブ画面から戻る | `Esc` / `Left` / `Z` | メイン画面では過戻りしない |
| アプリ終了（メイン画面） | `Esc` 長押し（約 0.7〜0.8 秒） / `q` | 短押し時は `Hold Esc to exit` を表示。`APPLaunch` 側強制終了の手前でクリーン終了 |
| スキャン画面を開く | `s` | メイン画面から遷移（リスト項目からも可） |
| スキャン方式切替 | `m` | スキャン画面で `LE` ⇔ `Auto` を切替 |
| 確認ダイアログ | `y`（実行） / その他キー（キャンセル） | `Remove Device` および `Reset BT (hci0)` |

- **禁止事項**: `Z` / `X` / `C` / `F` はカーソル操作専用とし、機能ショートカットには一切割り当てない。

### 3.3 画面構成（全 4 状態）
1. **メイン画面（Paired / Connected Devices）**:
   - 1 行目：タイトルおよびアダプタ状態（単一時は `[BT:ON SC:ON]` / `[BT:OFF]` / `[HCI:ERR]`、複数コントローラ検出時は `[hci0:UART SC:ON]` / `[hci1:USB SC:ON]` のように操作対象を明示）
   - 2〜6 行目（5 行スクロール窓）：選択中コントローラに紐づく登録済み機器一覧（`*`/`o`、`T`、`[KB]`/`[MS]`/`[BT]`、名称）および末尾に `[+ Scan / Add Device]`、複数コントローラ検出時のみ `[Switch Adapter (hci0/hci1)]`、`[! Reset BT (hciX)]`
   - 7 行目：選択中機器の補助情報（MAC・`Conn`・`Trust`）または選択メニューの説明
   - 8 行目：区切りまたは補助案内
   - 9 行目：ステータス／エラー表示行（`Hold Esc to exit`・`dmesg` 検知エラー・確認プロンプト等）
   - 10 行目：キーガイド（`Up/Dn:Sel Ent:Act s:Scan q:Quit`）
2. **機器アクション画面（Device Action、10 行固定サブ画面）**:
   - 2〜3 行目：選択機器の名称・種別・MAC・接続/`Trust` 状態
   - 5〜8 行目：`Connect` / `Disconnect`、`Set Trusted`（既設定時は `Trust (already yes)`）、`Remove Device`（`y/N` 確認）、`Back`
   - 9 行目：ステータス／確認プロンプト
   - 10 行目：キーガイド（`Up/Dn:Sel Ent:Run Esc/Lt:Back`）
3. **スキャン画面（Scan Devices）**:
   - 1 行目：`Scan Devices [Mode: LE ] (Scanning...)`
   - 2〜6 行目：検出済み未登録機器一覧（種別・名称または MAC・RSSI、随時更新）
   - 7 行目：選択中機器の MAC および案内
   - 9 行目：ステータス行
   - 10 行目：キーガイド（`Up/Dn:Sel m:LE/Auto Ent:Pair Esc:Back`）
4. **実行中プログレス表示（Pairing / Resetting）**:
   - ペアリングまたは `hci0` リセット実行中は、現在ステップ（例：`[1/3] Standard Pair...`、`[Fallback] SC off -> Rescan -> Pair...`、`[2/3] Reloading hci_uart...`）をリアルタイム描画する。

---

## 4. モジュール詳細設計

### 4.1 `models.py`
- `AdapterState`: `index: int`（既定 `0`）, `name: str`（例：`hci0`）, `bus: str`（`UART` / `USB` / `UNKNOWN`）, `powered: bool`, `secure_conn: bool`, `hung: bool`, `address: str`, `error_hint: str`
- `DeviceInfo`: `mac: str`, `name: str`, `kind: str`（`KB`/`MS`/`BT`）, `paired: bool`, `bonded: bool`, `trusted: bool`, `connected: bool`, `rssi: int | None`
- `OperationResult`: `ok: bool`, `message: str`, `error_code: str | None`, `used_sc_fallback: bool`

### 4.2 `parsers.py`
- `parse_btmgmt_info_all(output: str) -> list[AdapterState]`：全コントローラ（`hci0`, `hci1`, ...）の `index`・`address`・`powered`・`secure_conn` を一覧解析
- `parse_hciconfig_buses(output: str) -> dict[str, str]`：各 `hciX` の `Bus: UART` / `Bus: USB` を抽出
- `parse_bluetoothctl_devices(output: str) -> list[tuple[str, str]]`
- `parse_bluetoothctl_info(mac: str, output: str) -> DeviceInfo`
  - 種別判定：`Icon: input-keyboard` または `Appearance: 0x03c1` → `KB`、`Icon: input-mouse` または `Appearance: 0x03c2` → `MS`、その他すべて → `BT`
- `parse_scan_line(line: str)`：`[NEW]` / `[CHG]` / `[DEL]` の ANSI エスケープ除去および MAC・名称・RSSI 抽出
- `detect_dmesg_bt_error(output: str) -> str | None`：`unexpected SMP command 0x0e`、`command 0x0408 tx timeout`、`link tx timeout`、`Opcode ... failed: -110` 等の検知

### 4.3 `bt_system.py`
- `check_sudo_nopasswd() -> bool`：`sudo -n true` による事前確認
- `list_adapters() -> list[AdapterState]`：`sudo -n btmgmt info` および `hciconfig -a` / `hciconfig <hci> pageto` により全コントローラの状態・バス種別（`UART`/`USB`）・ハング有無（`Connection timed out (110)`）を取得する。
- `set_secure_connections(enabled: bool, index: int = 0) -> tuple[bool, str]`：`btmgmt --index <idx> power off` → `sc on|off` → `power on`
- `ensure_sc_on_guard() -> str | None`：起動時および終了時に `SC:OFF` が残存しているコントローラを検知した場合、該当 `index` を自動で `SC:ON` へ復帰
- `reset_controller(bus: str, progress_cb) -> OperationResult`：選択中コントローラのバス種別に応じてドライバモジュールを自動切替（`UART` → `hci_uart`、`USB` → `btusb`）し、`sudo -n modprobe -r <mod>` → 2 秒待機 → `sudo -n modprobe <mod>` → 3 秒待機 → `sudo -n systemctl restart bluetooth.service` → 2 秒待機 → 正常応答確認を実行する。
- `read_recent_dmesg() -> str`：`dmesg` 末尾取得（一般ユーザー権限）

### 4.4 `bt_session.py`
- **PTY 単一セッション管理・対象コントローラ明示選択**:
  - `bluetoothctl --agent NoInputNoOutput` を `pty.openpty()` で起動し、`Agent registered` を待機してから `default-agent` を送信（起動直後の `agent off` レース条件を構造的に排除）。
  - すべての操作（`devices` / `info` / `scan` / `pair` / `trust` / `connect` / `disconnect` / `remove`）の前に、選択中コントローラの MAC アドレスに対して **`select <adapter_mac>`** を送信し、複数コントローラ共存時の混線を完全に防止する。
- **スキャン制御**:
  - `scan le` または `scan on` を開始し、ノンブロッキング読み取りで検出デバイス一覧を随時更新。終了時は `scan off` 後に `Discovering: no`（＋ 0.8 秒安定待機）を待つ。
- **キャッシュ切れ対策付きペアリング**:
  - 対象 MAC が BlueZ キャッシュから `[DEL]` で消えていた場合（`not available`）、同一セッション内で短時間再スキャン（同一 MAC または同一名称を最大 8 秒待機）してから `scan off` → `Discovering: no` 待機 → `pair` を実行。
- **自動フォールバック登録フロー**:
  1. **Phase A（Standard Pair / `SC:ON`）**: タイムアウト 15 秒で `pair` を試行。成功時は `trust` → `connect` を実行して完了。
  2. **Phase B（KB Safe Pair / `SC:OFF` フォールバック）**: Phase A が認証系エラー・`0x0e`・タイムアウト等で失敗し未ペアリングの場合、`btmgmt sc off` を実行し、新 PTY セッションで短時間 `scan le`（同一 MAC または同一デバイス名捕捉）→ `scan off`・`Discovering: no` 待機 → `pair` → 成功後に `trust` → `connect` を実行。
  3. **`try ... finally` 保証**: Phase B に入った場合は、成功・失敗・例外・割り込みにかかわらず `finally` ブロックで必ず `btmgmt sc on` へ自動復帰させる。

### 4.5 `cli.py` および `tui.py`
- `cli.py`：起動時に `ensure_sc_on_guard()` を実行し、`termios` / `tty.setraw()` で端末を初期化して `tui.py` のメインループを開始。終了時は端末復元＋`sc on` 確認に加え、`CpZ_ExtKB`（`/run/cpz-extkb/status.json`）が稼働中の場合は任意で `SIGUSR1` を送出し、`UISTPage` 終了待機画面を自動スキップする（未導入環境では静かにスキップ）。
- `tui.py`：状態機械（`MAIN` / `ACTION` / `SCAN` / `PROGRESS` / `CONFIRM`）と 45×10 レンダラ、および `Esc` 長押しタイマー（連続 `\x1b` の経過時間と途切れ判定）を実装。

---

## 5. 実装フェーズ計画

| Phase | 作業内容 | 主な成果物 | 完了条件 |
| :--- | :--- | :--- | :--- |
| **Phase 1** | 基盤・データモデル・パーサ実装 | `models.py`, `parsers.py`, `tests/test_parsers.py` | 実機ログを用いた全パーサ単体テストが合格 |
| **Phase 2** | BlueZ システム制御・PTY セッション実装 | `bt_system.py`, `bt_session.py`, `tests/test_bt_session.py` | モック・PTY テストで `pair`→`trust`→`connect` および `SC:OFF` 自動フォールバック＋`SC:ON` 復帰が合格 |
| **Phase 3** | 45×10 TUI・キー入力（ZXCF / Esc 長押し）実装 | `tui.py`, `cli.py`, `tests/test_tui_logic.py` | 全画面の 45 桁 × 10 行制約・ZXCF ナビ・Esc 過戻り防止テストが合格 |
| **Phase 4** | パッケージ化・ドキュメント整備 | `system/cpz-bthelper.desktop`, `bthelper_100.png`, `scripts/build_deb.sh`, `README.md`, `LICENSE`, `.gitignore` | `.deb` が正常生成され、内容物・権限が仕様通り |
| **Phase 5** | CardputerZero 実機導入・E2E 検証 | 実機検証ログ・必要に応じた微調整 | 実機 `APPLaunch` 上で下記 6.2 の全項目が合格 |

---

## 6. テストおよび実機検証計画

### 6.1 自動単体テスト（開発機上、`uv run pytest` または `python3 -m unittest`）
- `parsers.py`: 実機で取得済みの `btmgmt info`、`bluetoothctl devices/info`、`hciconfig hci0 pageto`、`dmesg` ログに対する正常系・異常系パーステスト。
- `bt_session.py`: モック PTY に対する `Agent registered` 待機、`Discovering: no` 待機、キャッシュ切れ再スキャン、`Standard` 失敗時の `SC:OFF` 自動フォールバック、`finally` での `SC:ON` 復帰保証テスト。
- `tui.py`: 各画面の 45 桁 × 10 行収まり確認、`Z`/`X`/`C`/`F` キーマップ、メイン画面での `Esc` 短押し（非終了）と長押し（終了）の判定テスト。

### 6.2 CardputerZero 実機検証項目（Phase 5）
1. `.deb` インストール後、`APPLaunch` ホーム画面に `BTHelper` アイコンが表示され、内蔵 LCD（45×10）で崩れず起動すること。
2. 内蔵キーボードのみで `↑`/`↓`/`←`/`→` および `F`/`X`/`Z`/`C`、`Enter`、`Esc` 復帰、メイン画面 `Esc` 長押しクリーン終了が意図通り動作すること。
3. `Fintie Keyboard`（`EB00074`）が 1 回目の `Standard Pair (SC:ON)` のまま登録・接続・打鍵再接続できること。
4. `Logi K250` が `Standard Pair` 失敗後に自動で `KB Safe Pair (SC:OFF)` へフォールバックし、登録・接続・即時 `SC:ON` 復帰・打鍵再接続まで完了すること。
5. 登録済み機器に対する `Disconnect` / `Connect` / `Trust` / `Remove`（確認付き）が正常動作すること。
6. `[! Reset BT (hci0)]` が確認付きで動作し、復帰後に `btmgmt`・`bluetoothctl` が正常応答すること（あわせて `hci0` リセット直後の BLE キーボード再接続挙動を確認・記録）。
