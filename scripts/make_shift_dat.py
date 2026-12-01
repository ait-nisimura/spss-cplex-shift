#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""opl/shift_data.dat 生成スクリプト（oplrun 単体求解用の縮約インスタンス）.

``opl/shift.mod`` は 80 時間上限・50% ルールが 14 日全体（2025-03-16〜2025-03-29）に
またがるため 14 日全体を 1 問題として定式化するが、実規模（20 名 × 14 日 × 12 区分 = 3360 候補）
は CPLEX Community 版の変数・制約上限（1000）を超える。そこで本スクリプトは、14 日の範囲内から
**2 日分（平日 1 日 + 週末 1 日）** に縮約したインスタンスを生成し、``oplrun`` でのロード・
求解検証（1000 変数以内）に用いる。予測来客者数は ``spss/timeseries-forecast.csv`` の
``$TS-customers``（``reference_solver.load_forecast``）を四捨五入（0.5 は切り上げ）した整数、
希望枠・minDays は ``data/shift_availability.csv`` から作る。

出力は新 ``opl/shift.mod`` の 3 タプル集合に整合する OPL 構文の ``.dat``:

* ``Staffs``  = ``{StaffInfo}``  … ``<id, stype, minDays, capped>``
* ``Cands``   = ``{Cand}``       … ``<staff, date, slot>``（種別の許可 slot かつ available=1 のみ）
* ``Demands`` = ``{Demand}``     … ``<date, slot, predicted, price>``

代入先は ``.mod`` が宣言するデータ要素名（``Staffs`` / ``Cands`` / ``Demands``）に一致させる
（タプル型名ではなくデータ要素名でないと oplrun がロードに失敗する）。整数列は ``int``、
文字列列は ``"..."`` でクォートし、フィールド順・型を ``.mod`` の tuple 宣言に合わせる。

スタッフ定数（``STAFF_IDS`` / ``STAFF_TYPE`` / ``ALLOWED_SLOTS`` / ``CAPPED_TYPES``）・
時間帯定義（``SLOT_LABELS``）・単価表（``AVG_PRICE``）は ``generate_data`` を単一の定義元として再利用する（個別に再定義しない）。

生成物は UTF-8（BOM なし・LF 改行）で保存する。
"""
import datetime
import math
import sys
from pathlib import Path

# 共通定数・純関数は generate_data を単一の定義元として再利用する。
try:  # スクリプトとして scripts/ 直下から実行する場合
    from generate_data import (
        ALLOWED_SLOTS,
        AVG_PRICE,
        CAPPED_TYPES,
        SLOT_LABELS,
        STAFF_IDS,
        STAFF_TYPE,
    )
except ImportError:  # パッケージ（scripts）経由で import する場合
    from scripts.generate_data import (  # type: ignore[no-redef]
        ALLOWED_SLOTS,
        AVG_PRICE,
        CAPPED_TYPES,
        SLOT_LABELS,
        STAFF_IDS,
        STAFF_TYPE,
    )

# ---------------------------------------------------------------------------
# 縮約インスタンスの定義
#   14 日全体（2025-03-16〜2025-03-29）から 2 日分に縮約する。平日 1 日 + 週末 1 日を
#   選び、週末で来客（売上）が増えることも確認できるようにする。
# ---------------------------------------------------------------------------

#: CPLEX Community 版の変数・制約上限（これ未満に収める）。要件 5.13。
CPLEX_VAR_LIMIT = 1000

#: 縮約インスタンスの対象日（平日 1 日 + 週末 1 日）。
#:   2025-03-17 は月曜（平日）、2025-03-22 は土曜（週末）。いずれも 14 日範囲内。
REDUCED_DATES = ("2025-03-17", "2025-03-22")

#: 14 日範囲（予測対象期間）。
RANGE_START = "2025-03-16"
RANGE_END = "2025-03-29"

_ROOT = Path(__file__).resolve().parent.parent
FORECAST_CSV = _ROOT / "spss" / "timeseries-forecast.csv"
SHIFT_CSV = _ROOT / "data" / "shift_availability.csv"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reference_solver as _rs  # noqa: E402  (load_forecast / load_availability)


def round_half_up(x: float) -> int:
    """四捨五入（0.5 は切り上げ）。"""
    return int(math.floor(x + 0.5))

#: 50% ルールの出勤日数下限の係数（希望日数の 50% を切り上げ）。要件 5.9。
FIFTY_RULE_RATIO = 0.5


def _daytype_of(date_str: str) -> str:
    """ISO 日付文字列の曜日区分を返す（土・日=週末、月〜金=平日。generate_data と共通）。"""
    d = datetime.date.fromisoformat(date_str)
    return "週末" if d.weekday() >= 5 else "平日"


def _load_availability():
    """希望枠 ``{(staff, date, slot)}``（縮約対象日・available=1・種別の許可 slot のみ）。"""
    out = set()
    for sid, date_str, slot, av in _rs.load_availability(str(SHIFT_CSV)):
        if av != 1 or date_str not in REDUCED_DATES or sid not in STAFF_TYPE:
            continue
        if slot in ALLOWED_SLOTS[STAFF_TYPE[sid]]:
            out.add((sid, date_str, slot))
    return out


def build_staff_info():
    """StaffInfo レコード ``(id, stype, minDays, capped)`` のリストを STAFF_IDS 順で返す。

    part/arbeit の ``minDays = ceil(0.5 × 縮約期間の希望日数)`` かつ ``capped = 1``、
    freeter は ``minDays = 0``・``capped = 0``（80h 上限・50% ルールの対象外）。
    希望日数は ``data/shift_availability.csv`` の縮約対象日で available=1 の日の数。
    """
    desired = {sid: set() for sid in STAFF_IDS}
    for sid, date_str, _slot in _load_availability():
        desired[sid].add(date_str)
    records = []
    for sid in STAFF_IDS:
        stype = STAFF_TYPE[sid]
        if stype in CAPPED_TYPES:  # part / arbeit
            min_days = math.ceil(FIFTY_RULE_RATIO * len(desired[sid]))
            capped = 1
        else:  # freeter
            min_days = 0
            capped = 0
        records.append((sid, stype, min_days, capped))
    return records


def build_cands():
    """Cand レコード ``(staff, date, slot)`` のリストを返す。

    種別の許可 slot かつ available=1 の枠のみを供給する（``.mod`` の設計方針どおり）。
    """
    order = {sid: i for i, sid in enumerate(STAFF_IDS)}
    return sorted(_load_availability(), key=lambda c: (order[c[0]], c[1], c[2]))


def build_demands():
    """Demand レコード ``(date, slot, predicted, price)`` のリストを返す。

    予測来客者数は ``load_forecast``（``spss/timeseries-forecast.csv`` の
    ``$TS-customers``）を四捨五入（0.5 は切り上げ）した整数。平均単価は ``AVG_PRICE``。
    """
    forecast = _rs.load_forecast(str(FORECAST_CSV))
    demands = []
    for date_str in REDUCED_DATES:
        assert RANGE_START <= date_str <= RANGE_END, date_str
        for slot, label in SLOT_LABELS:
            demands.append((date_str, slot, round_half_up(forecast[(date_str, slot)]),
                            AVG_PRICE[label]))
    return demands

def count_variables(staff_info, cands, demands):
    """縮約インスタンスの決定変数の概数を返す（x + served + y）。

    ``.mod`` の宣言に対応:
      * x[c in Cands]                 → len(cands)
      * served[d in Demands]          → len(demands)
      * y[s in Staffs][DaysOf[s.id]]  → 各スタッフの候補が存在する日数の総和
    """
    x_vars = len(cands)
    served_vars = len(demands)
    days_of = {sid: set() for sid, *_ in staff_info}
    for staff, date_str, _slot in cands:
        days_of[staff].add(date_str)
    y_vars = sum(len(days) for days in days_of.values())
    return x_vars, served_vars, y_vars


def verify_instance(staff_info, cands, demands):
    """縮約インスタンスの妥当性（変数数上限・実行可能性・区分網羅）を検証する。

    検査内容:
      * 決定変数の概数が CPLEX Community 版の上限（1000）未満（要件 5.13）
      * 各 Demand 日で 12 区分すべてが存在する（``.mod`` の Slots 網羅）
      * 各 part/arbeit（minDays>0）が minDays 以上の異なる候補日を持つ（50% ルール
        を満たす実行可能解の存在。要件 5.9）
    """
    x_vars, served_vars, y_vars = count_variables(staff_info, cands, demands)
    total = x_vars + served_vars + y_vars
    assert total < CPLEX_VAR_LIMIT, (
        f"変数数 {total} が上限 {CPLEX_VAR_LIMIT} 以上です"
        f"（x={x_vars}, served={served_vars}, y={y_vars}）"
    )

    # 各日で 12 区分を網羅しているか。
    slots_by_date = {}
    for date_str, slot, _pred, _price in demands:
        slots_by_date.setdefault(date_str, set()).add(slot)
    expected_slots = {slot for slot, _label in SLOT_LABELS}
    for date_str, slots in slots_by_date.items():
        assert slots == expected_slots, (
            f"{date_str} の時間帯区分が 12 区分と一致しません: {sorted(slots)}"
        )

    # 各 part/arbeit が minDays 以上の候補日を持つか（50% ルールの実行可能性）。
    days_of = {}
    for staff, date_str, _slot in cands:
        days_of.setdefault(staff, set()).add(date_str)
    for sid, _stype, min_days, _capped in staff_info:
        if min_days > 0:
            n_days = len(days_of.get(sid, set()))
            assert n_days >= min_days, (
                f"スタッフ {sid}: 候補日数 {n_days} < minDays {min_days}"
                "（50% ルールを満たせません）"
            )

    return x_vars, served_vars, y_vars, total


def _fmt_int(value: int) -> str:
    return str(int(value))


def _fmt_str(value: str) -> str:
    return f'"{value}"'


def render(staff_info, cands, demands) -> str:
    """3 タプル集合を OPL 構文（``.mod`` のデータ要素名・フィールド順）で整形して返す。"""
    staff_body = ",\n".join(
        f"  <{_fmt_str(sid)}, {_fmt_str(stype)}, {_fmt_int(min_days)}, {_fmt_int(capped)}>"
        for sid, stype, min_days, capped in staff_info
    )
    cand_body = ",\n".join(
        f"  <{_fmt_str(staff)}, {_fmt_str(date_str)}, {_fmt_int(slot)}>"
        for staff, date_str, slot in cands
    )
    demand_body = ",\n".join(
        f"  <{_fmt_str(date_str)}, {_fmt_int(slot)}, {_fmt_int(pred)}, {_fmt_int(price)}>"
        for date_str, slot, pred, price in demands
    )

    dates_label = ", ".join(
        f"{d}（{_daytype_of(d)}）" for d in REDUCED_DATES
    )
    header = (
        "// shift_data.dat — oplrun 単体求解用の縮約インスタンス（14 日範囲 2025-03-16〜03-29 から 2 日分）\n"
        "// UTF-8（BOM なし・LF）。opl/shift.mod の 3 タプル集合に整合する。\n"
        f"// 対象日: {dates_label}\n"
        "// Staffs  = {StaffInfo}  : <id, stype, minDays, capped>\n"
        "// Cands   = {Cand}       : <staff, date, slot>（許可 slot かつ available=1 のみ）\n"
        "// Demands = {Demand}     : <date, slot, predicted, price>\n"
        "// 代入先は .mod のデータ要素名（Staffs/Cands/Demands）に一致させる。\n"
    )
    return (
        f"{header}"
        f"Staffs = {{\n{staff_body}\n}};\n\n"
        f"Cands = {{\n{cand_body}\n}};\n\n"
        f"Demands = {{\n{demand_body}\n}};\n"
    )


def main():
    staff_info = build_staff_info()
    cands = build_cands()
    demands = build_demands()

    x_vars, served_vars, y_vars, total = verify_instance(staff_info, cands, demands)

    out = Path(__file__).resolve().parent.parent / "opl" / "shift_data.dat"
    out.write_text(render(staff_info, cands, demands), encoding="utf-8", newline="\n")

    print(f"written: {out} ({out.stat().st_size} bytes)")
    print(f"  dates   : {', '.join(REDUCED_DATES)}")
    print(f"  Staffs  : {len(staff_info)} records")
    print(f"  Cands   : {len(cands)} records")
    print(f"  Demands : {len(demands)} records")
    print(
        f"  variables: x={x_vars} + served={served_vars} + y={y_vars} = {total}"
        f" (< {CPLEX_VAR_LIMIT})"
    )


if __name__ == "__main__":
    main()
