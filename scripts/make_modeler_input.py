#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Modeler 入力 CSV と Cands の .dat の生成スクリプト（要件 12 / 設計 C10）.

縮約インスタンス（``make_shift_dat.REDUCED_DATES``）の割り当て候補を、SPSS Modeler の
CPLEX 最適化ノードに供給できるフラット CSV（1 行 = 1 候補、8 列）に変換する。あわせて、
同じ行から oplrun 用の ``Cands`` のみの .dat を合成する。

候補・スタッフ属性・需要は ``make_shift_dat`` の ``build_cands()`` / ``build_staff_info()`` /
``build_demands()`` を再利用し、個別に再計算しない（``opl/shift_data.dat`` と同一データの保証）。

出力:
  * ``data/modeler_input.csv``        … UTF-8（BOM なし）・LF・ASCII のみ。150 行 + ヘッダー
  * ``opl/shift_modeler_data.dat``    … ``Cands = { <...>, ... };`` のみ

``verify_rows`` が違反を検出した場合は標準エラーに表示して非 0 で終了し、本ファイルを作らない。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_shift_dat as _msd  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = _ROOT / "data" / "modeler_input.csv"
DAT_PATH = _ROOT / "opl" / "shift_modeler_data.dat"

#: CSV の列（Cands のタプル項目名と同一・順序固定）。
COLUMNS = ("staff", "stype", "date", "slot", "predicted", "price", "minDays", "capped")
HEADER = ",".join(COLUMNS)

#: 文字列列（先頭 3 列）と整数列（残り 5 列）。
N_STR = 3

#: CPLEX Community 版の変数上限（未満に収める）。
CPLEX_VAR_LIMIT = _msd.CPLEX_VAR_LIMIT


def build_modeler_rows(staff_info, cands, demands):
    """候補 1 件につき 1 行 ``(staff, stype, date, slot, predicted, price, minDays, capped)``。

    順序は ``cands`` の順を保つ。純関数。
    """
    info = {sid: (stype, min_days, capped) for sid, stype, min_days, capped in staff_info}
    demand = {(d, s): (pred, price) for d, s, pred, price in demands}
    rows = []
    for staff, date_str, slot in cands:
        stype, min_days, capped = info[staff]
        predicted, price = demand[(date_str, slot)]
        rows.append((staff, stype, date_str, int(slot), int(predicted), int(price),
                     int(min_days), int(capped)))
    return rows


def render_csv(rows) -> str:
    """ヘッダー 1 行 + 各行を LF 区切りで返す（末尾も LF）。"""
    lines = [HEADER]
    lines.extend(",".join(str(v) for v in row) for row in rows)
    return "\n".join(lines) + "\n"


def parse_csv(text: str):
    """``render_csv`` の逆。slot 以降の 5 列は int に変換する。"""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines or lines[0] != HEADER:
        raise ValueError(f"ヘッダーが不正です: {lines[0] if lines else '(空)'}")
    rows = []
    for ln in lines[1:]:
        cells = ln.split(",")
        if len(cells) != len(COLUMNS):
            raise ValueError(f"列数が {len(COLUMNS)} ではありません: {ln!r}")
        rows.append(tuple(cells[:N_STR]) + tuple(int(c) for c in cells[N_STR:]))
    return rows


def derive_model_sets(rows):
    """``shift_modeler.mod`` の導出式の Python 版。``(Staffs, Demands)`` の集合を返す。"""
    staffs = {(r[0], r[1], r[6], r[7]) for r in rows}      # <staff, stype, minDays, capped>
    demands = {(r[2], r[3], r[4], r[5]) for r in rows}     # <date, slot, predicted, price>
    return staffs, demands


def render_cands_dat(rows) -> str:
    """行位置で ``Cands = { <"P02", "part", "2025-03-17", 1, 128, 600, 1, 1>, ... };`` を合成する。"""
    body = ",\n".join(
        f'  <"{s}", "{t}", "{d}", {slot}, {pred}, {price}, {md}, {cp}>'
        for s, t, d, slot, pred, price, md, cp in rows
    )
    header = (
        "// shift_modeler_data.dat — data/modeler_input.csv から行位置で合成した Cands のみの .dat\n"
        "// UTF-8（BOM なし・LF）。opl/shift_modeler.mod の {Cand} Cands に対応する。\n"
        "// Cand: <staff, stype, date, slot, predicted, price, minDays, capped>\n"
    )
    return f"{header}Cands = {{\n{body}\n}};\n"


def write_csv_atomic(path, text: str) -> None:
    """一時ファイルへ書いてから改名する。例外時は一時ファイルを削除する（要件 12.8）。

    UTF-8（BOM なし）・LF で書く。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def verify_rows(rows, expected_count=None):
    """行の不変条件を検査し、違反メッセージのリストを返す（空なら合格）。

    検査: 行数（``expected_count`` 指定時）、列数 8、型（先頭 3 列 str・残り int）、
    全セル ASCII、(date, slot) 内で predicted/price 一致、staff 内で stype/minDays/capped 一致、
    種別ルール（part/arbeit は capped=1、freeter は minDays=0 かつ capped=0）、
    変数合計（x + served + y）< 1000。
    """
    errors = []
    if expected_count is not None and len(rows) != expected_count:
        errors.append(f"行数 {len(rows)} が候補数 {expected_count} と一致しません")

    for i, row in enumerate(rows):
        if len(row) != len(COLUMNS):
            errors.append(f"行 {i + 1}: 列数 {len(row)} が {len(COLUMNS)} ではありません")
            continue
        for j, v in enumerate(row):
            if j < N_STR and not isinstance(v, str):
                errors.append(f"行 {i + 1}: {COLUMNS[j]} が文字列ではありません: {v!r}")
            elif j >= N_STR and not _is_int(v):
                errors.append(f"行 {i + 1}: {COLUMNS[j]} が整数ではありません: {v!r}")
            if not str(v).isascii():
                errors.append(f"行 {i + 1}: {COLUMNS[j]} に非 ASCII 文字があります: {v!r}")
    if errors:
        return errors  # 型が壊れていると以降の検査が成立しない

    demand_vals = {}
    staff_vals = {}
    for staff, stype, date_str, slot, predicted, price, min_days, capped in rows:
        key = (date_str, slot)
        if demand_vals.setdefault(key, (predicted, price)) != (predicted, price):
            errors.append(f"{date_str} slot {slot}: predicted/price が行間で不一致です")
        if staff_vals.setdefault(staff, (stype, min_days, capped)) != (stype, min_days, capped):
            errors.append(f"{staff}: stype/minDays/capped が行間で不一致です")
        if stype in ("part", "arbeit") and capped != 1:
            errors.append(f"{staff}: {stype} は capped=1 である必要があります（{capped}）")
        if stype == "freeter" and (min_days != 0 or capped != 0):
            errors.append(f"{staff}: freeter は minDays=0 かつ capped=0 である必要があります")

    x_vars = len(rows)
    served_vars = len(demand_vals)
    y_vars = len({(r[0], r[2]) for r in rows})
    total = x_vars + served_vars + y_vars
    if total >= CPLEX_VAR_LIMIT:
        errors.append(
            f"変数数 {total} が上限 {CPLEX_VAR_LIMIT} 以上です"
            f"（x={x_vars}, served={served_vars}, y={y_vars}）"
        )
    return errors


def main() -> int:
    try:
        staff_info = _msd.build_staff_info()
        cands = _msd.build_cands()
        demands = _msd.build_demands()
        rows = build_modeler_rows(staff_info, cands, demands)
    except Exception as e:  # 入力の読み込み・組み立て失敗
        print(f"ERROR: Modeler 入力の生成に失敗しました: {e}", file=sys.stderr)
        return 1

    errors = verify_rows(rows, expected_count=len(cands))
    if errors:
        print("ERROR: Modeler 入力の検証に失敗しました。出力ファイルは作成しません。", file=sys.stderr)
        for msg in errors:
            print(f"  - {msg}", file=sys.stderr)
        return 1

    csv_text = render_csv(rows)
    dat_text = render_cands_dat(parse_csv(csv_text))  # CSV を読み戻して行位置で合成
    try:
        write_csv_atomic(CSV_PATH, csv_text)
        write_csv_atomic(DAT_PATH, dat_text)
    except Exception as e:
        print(f"ERROR: 書き込みに失敗しました: {e}", file=sys.stderr)
        return 1

    x_vars = len(rows)
    served_vars = len({(r[2], r[3]) for r in rows})
    y_vars = len({(r[0], r[2]) for r in rows})
    print(f"written: {CSV_PATH} ({CSV_PATH.stat().st_size} bytes)")
    print(f"written: {DAT_PATH} ({DAT_PATH.stat().st_size} bytes)")
    print(f"  rows    : {len(rows)}")
    print(f"  columns : {len(COLUMNS)} ({', '.join(COLUMNS)})")
    print(f"  variables: x={x_vars} + served={served_vars} + y={y_vars}"
          f" = {x_vars + served_vars + y_vars} (< {CPLEX_VAR_LIMIT})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
