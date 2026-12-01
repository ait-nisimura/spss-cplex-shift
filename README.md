# SPSS Modeler × CPLEX：来客予測からシフト表を作る

Qiita の連載「【SPSS Modeler × CPLEX】」で使うデータ、SPSS Modeler のストリーム、OPL モデル、Python スクリプトです。ハンバーガー店を題材に、SPSS Modeler の時系列モデルで来客者数を予測し、その予測を CPLEX に渡して売上が最大になるシフト表を作ります。

- 第1回 モデル編：来客者数を時系列モデルで予測する（URL は投稿後に追記）
- 第2回 CPLEX活用編：予測をシフト表に変える（URL は投稿後に追記）
- 第3回 CPLEX作成編（with IBM Bob）：近日公開

データはすべて架空です。実在の店舗のデータではありません。

## ダウンロード

このページの緑の「Code」ボタンから「Download ZIP」を選ぶと、全ファイルをまとめてダウンロードできます。

## ファイル構成

| パス | 内容 | 使う回 |
| --- | --- | --- |
| `data/train_customers.csv` | 学習データ（2025-02-09〜03-15、35 日 × 12 時間帯 = 420 行） | 第1回 |
| `data/weather_forecast2.csv` | 予測期間の天気予報（2025-03-16〜03-29、14 行） | 第1回 |
| `spss/timeseries1.str` | 時系列モデルのストリーム | 第1回 |
| `spss/timeseries-forecast.csv` | 時系列モデルの出力（予測結果、588 行） | 第1回・第2回 |
| `data/price_table.csv` | 時間帯別の平均単価 | 第2回 |
| `data/shift_availability.csv` | スタッフ 20 名の希望シフト（14 日分） | 第2回 |
| `opl/shift.mod` | シフト最適化の OPL モデル（14 日全体） | 第2回 |
| `opl/shift_data.dat` | `shift.mod` 用の縮約データ（2 日分） | 第2回 |
| `data/modeler_input.csv` | CPLEX 最適化ノードへの入力（2 日分、150 行） | 第2回 |
| `opl/shift_modeler.mod` | CPLEX 最適化ノード用の OPL モデル | 第2回 |
| `opl/shift_modeler_data.dat` | `shift_modeler.mod` を oplrun で確かめるためのデータ | 第2回 |
| `spss/optimization.str` | CPLEX 最適化ノードのストリーム | 第2回 |
| `scripts/` | データ生成・参照ソルバなどの Python スクリプト | 第2回 |
| `images/` | 記事に載せた画像 | 第1回・第2回 |

## 動作環境

- IBM SPSS Modeler 19.0（第2回の `optimization.str` は 19.0 で動作を確認しました。18.6 では CPLEX ノードの「その他のデータ」タブの設定が保存されず、結果が 0 件になりました）
- CPLEX Studio（oplrun でモデルを確かめる場合のみ。22.2 で確認）
- Python 3（スクリプトを動かす場合のみ。標準ライブラリだけで動きます）

## ストリームを開いたら最初にすること

ストリームの中のファイルパスは、作成者の PC のパスになっています。開いたら次のノードでパスを指定し直してください。

- `timeseries1.str`：2 つの「可変長ファイル」ノード（`train_customers.csv` と `weather_forecast2.csv`）
- `optimization.str`：「可変長ファイル」ノード（`modeler_input.csv`）と、「CPLEX の最適化」ノードのオプションタブの OPL モデルファイル（`opl/shift_modeler.mod`）

**CPLEX の最適化ノードの設定画面は、OK ではなく「キャンセル」で閉じてください。** OK で閉じると内部の対応表に誤った行が入り、エラーなしで結果が 0 件になることがあります。0 件になった場合は、第2回の記事の「落とし穴」を参照してください。

`optimization.str` を正しく実行すると、テーブルは 150 行で、`_OBJECTIVE` は 884148.840 になります。

## スクリプトの使い方

リポジトリのフォルダで実行します。

```
python scripts/reference_solver.py
```

14 日分のシフト表、出勤比率一覧、売上サマリを表示します（理論上の売上 6,757,529 円、シフトを組んだ売上 5,410,810 円）。

oplrun でモデルを確かめる場合は次のとおりです。どちらも `OBJECTIVE: 884148.8` になります。

```
oplrun opl/shift.mod opl/shift_data.dat
oplrun opl/shift_modeler.mod opl/shift_modeler_data.dat
```

## ライセンス

MIT License です。詳しくは `LICENSE` を参照してください。SPSS Modeler と CPLEX は IBM の製品で、このリポジトリには含まれていません。
