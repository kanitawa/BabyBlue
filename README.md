# BabyBlue — CardputerZero Bluetooth 接続補助 TUI

M5Stack CardputerZero（Raspberry Pi Compute Module Zero / Raspberry Pi OS）の内蔵 LCD（`M5CardputerZero-APPLaunch` 内蔵ターミナル `UISTPage`：45 桁 × 10 行、`TERM=st-256color`）および本体内蔵キーボードのみで、BLE キーボードや汎用 Bluetooth 機器の検索・登録・接続・管理・コントローラ復帰を完結させる軽量 TUI アプリケーションである。

## 主な機能

- **BLE キーボード対応の自動フォールバック登録**:
  - 新規登録時はまず既定の **Standard Pair（`SC:ON`）** を試行する（`Fintie Keyboard`・`SC-Mouse1585` 等はそのまま登録完了する）。
  - 対象カーネルの SMP `0x0e` 拒否等により失敗した場合は、自動で **KB Safe Pair（`btmgmt sc off` → 新規 PTY での `scan le` 再捕捉 → `pair` → `trust`）** へフォールバックし、成功・失敗・例外にかかわらず `finally` で即時 `SC:ON` へ復帰する。登録成功時は `bluetooth.service` を自動再同期して HID プロファイルを確立し接続する（Logicool `K250` 等の可変 MAC 個体に対応）。
  - 先行 `trust` による認証競合を避けるため、常に `pair` 成功確認後にのみ `trust`・`connect` を実行する。
  - 起動時・終了時に `SC:OFF` 残存を検知した場合は自動で `SC:ON` へ戻す安全ガードを備える。
- **登録済み機器の管理と複数コントローラ対応**:
  - 登録済み機器の一覧表示および `Connect` / `Disconnect` / `Set Trusted` / `Remove Device`（確認付き）を提供する。
  - 内蔵 UART コントローラ（`hci0`）に加えて外付け USB Bluetooth ドングル（`hci1` 等）を検出した場合のみ `[Switch Adapter]` を表示し、すべての BlueZ 操作前に `select <adapter_mac>` を明示送信して混線を防ぐ。
- **低層エラー検知およびコントローラリセット**:
  - `dmesg`（一般ユーザー参照可能）および `hciconfig` から、`unexpected SMP command 0x0e`・`command 0x0408 tx timeout`・`Opcode ... failed: -110`・`Page Timeout (0x04)` 等を検知してステータス行へ表示する。
  - `[! Reset BT (hciX)]`（`y/N` 確認付き）により、選択中コントローラのバス種別に応じてドライバモジュール（`Bus: UART` → `hci_uart`、`Bus: USB` → `btusb`）を再ロードし `bluetooth.service` を再起動する。
- **軽量・単体動作**:
  - Python 3 標準ライブラリと BlueZ CLI（`bluetoothctl` / `btmgmt` / `hciconfig`）のみで動作し、外部 `pip` パッケージや常駐デーモンを持たない。
  - `CpZ_ExtKB` が稼働中の場合は終了時に `SIGUSR1` を送出し、`UISTPage` の終了待機画面を自動スキップする（未導入環境でも単体動作する）。

## 動作前提・スコープ外

- **対象環境**: Raspberry Pi OS（Debian GNU/Linux 13 `trixie`、`aarch64`）、Python 3、`bluez`
- **権限前提**: `btmgmt` による `SC` 切替およびコントローラリセット（`modprobe` / `systemctl`）には、実行ユーザーがパスワードなし `sudo`（`NOPASSWD`）を有することが必要である（未構成環境では `sudo -n` チェックにより安全に中断・案内する）。`dmesg` 参照は既定の `kernel.dmesg_restrict = 0`（一般ユーザー権限）を前提とする。
- **スコープ外**:
  - Bluetooth オーディオ専用制御（PipeWire / `pactl` / `paplay` 連携、`a2dp-sink` 強制切替、テスト音再生）
  - BLE マウスの Wayland 上におけるポインタ応答最適化
  - `/boot/firmware/config.txt` の自動書換

## インストール・アンインストール（`.deb` パッケージ）

CardputerZero 上で `.deb` パッケージをインストールする。

```bash
sudo apt install ./babyblue_0.1.0_all.deb
```

導入時に `APPLaunch.service` が自動再起動され、ホーム画面に **`BabyBlue`** アイコンが表示される。

アンインストールする場合は以下を実行する。

```bash
sudo apt remove babyblue
```

## 操作方法（内蔵キーボード）

| 操作 | 割当キー（大小文字とも対応） | 備考 |
| :--- | :--- | :--- |
| カーソル上 / 下 | `Up` / `Down`、`F` / `X` | CardputerZero の `Fn` 押し損ねに対応 |
| 戻る / 進む | `Left` / `Right`、`Z` / `C` | サブ画面復帰 / アクション画面遷移 |
| 決定 / 実行 | `Enter` | 選択項目の実行 |
| スキャン画面を開く | `s` | メイン画面から遷移（メニュー項目からも可） |
| スキャン方式切替 | `m` | スキャン画面で `LE` ⇔ `Auto` を切替 |
| 再読込 | `r` | メイン画面でアダプタ・機器一覧を更新 |
| 確認ダイアログ | `y`（実行） / その他キー（キャンセル） | `Remove Device` および `Reset BT` |
| アプリ終了（メイン画面） | `Esc` 長押し（約 0.75 秒） / `q` | 短押し時は `Hold Esc to exit` を表示 |

※ `Z` / `X` / `C` / `F` はカーソル操作専用であり、機能ショートカットには割り当てていない。

## 運用ガイド：外付け USB Bluetooth ドングルの併用および内蔵 Bluetooth 無効化手順

外付け USB Bluetooth ドングルを接続すると、`BabyBlue` は内蔵 `hci0`（`UART`）と外付け `hci1`（`USB`）の共存を自動検出し、`[Switch Adapter (hci1/hci0)]` による操作対象切替および `btusb` 対象のコントローラリセットを提供する。実機検証では、TP-Link 製 USB アダプタ（`2357:0604` / 実チップ Realtek `RTL8761BU` BT 5.1、`btusb` 標準自動認識）を `hci1` として併用することで、内蔵 `CYW4343A2` では不安定になりやすい Bluetooth イヤホンの再生や、HDMI 接続下 Wayland 上での BLE マウス（`SC-Mouse1585`）操作も安定・滑らかに動作することを確認している。

外付け USB ドングルのみを常用し、内蔵 `CYW4343A2` Bluetooth（`hci0`）を恒久的に無効化したい場合は、`/boot/firmware/config.txt` の `[all]` セクション末尾へ以下を追記して再起動する（本アプリからは設定ファイルを自動変更しない）。

```ini
dtoverlay=disable-bt
```

元に戻す場合は当該行を削除またはコメントアウトして再起動する。

## 開発者向け（テストおよび `.deb` ビルド）

単体テストの実行：

```bash
python3 -m unittest discover -s tests -v
```

CardputerZero 実機（または Debian 系 Linux 環境）上での `.deb` パッケージビルド：

```bash
bash scripts/build_deb.sh
# -> dist/babyblue_0.1.0_all.deb が生成される
```

## 関連文書

- [ADR-0001-architecture-and-bt-control.md](./ADR-0001-architecture-and-bt-control.md)
- [IMPLEMENTATION_PLAN.md](./IMPLEMENTATION_PLAN.md)
- [Bluetooth機器接続検証結果と既知問題.md](./Bluetooth機器接続検証結果と既知問題.md)

## ライセンス

[MIT License](./LICENSE)
