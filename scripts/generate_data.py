#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SPSS Modeler × CPLEX シフト表記事 — サンプルデータ生成スクリプト。

本モジュールは記事が参照する 4 つの CSV（学習データ・平均単価・天気予報・
希望シフト）を決定的に生成するための基盤を提供する。Python 標準ライブラリ
（``csv`` / ``datetime`` / ``random`` / ``math``）のみを用い、外部依存を持たない。

このファイル先頭の定数・区分定義は、全 CSV および OPL モデルで同一集合・
同一順序を用いるための **単一の定義元（single source of truth）** である。
各データセット生成関数・OPL 向けデータ書き出しは、ここで定義した集合と順序
のみを参照し、個別に区分を再定義してはならない。

対応要件: 3.3, 3.5, 3.6, 3.8, 10.1, 10.2
"""

import argparse
import collections
import csv
import datetime
import math
import os
import random
import sys
import tempfile

# ---------------------------------------------------------------------------
# 再現性・基本パラメータ
# ---------------------------------------------------------------------------

#: 乱数シード。生成スクリプトはこのシードで決定的に動作する。
SEED = 42

#: 処理能力（アルバイト 1 人が 1 時間に捌ける来客者数、人／人・時間）。要件 3.8。
CAPACITY = 10

#: 来客者数生成の基準人数（平日・晴れ・基準時間帯の目安）。
BASE = 40


# ---------------------------------------------------------------------------
# 営業時間帯（12 区分）— slot インデックスと文字列表記の対応
#   全 CSV・OPL で同一集合・同一順序を用いる（要件 3.5, 10.2）。
#   SLOT_LABELS を唯一の定義元とし、以降の集合・写像はここから導出する。
# ---------------------------------------------------------------------------

#: (slot, 時間帯表記) の順序付きタプル。slot は 1..12、順序は時刻の昇順で固定。
SLOT_LABELS = (
    (1, "10:00-11:00"),
    (2, "11:00-12:00"),
    (3, "12:00-13:00"),
    (4, "13:00-14:00"),
    (5, "14:00-15:00"),
    (6, "15:00-16:00"),
    (7, "16:00-17:00"),
    (8, "17:00-18:00"),
    (9, "18:00-19:00"),
    (10, "19:00-20:00"),
    (11, "20:00-21:00"),
    (12, "21:00-22:00"),
)

#: slot インデックスの順序付きリスト [1, 2, ..., 12]。
SLOTS = [slot for slot, _label in SLOT_LABELS]

#: 時間帯表記（文字列）の順序付きリスト。CSV の ``timeslot`` 列はこの順序に従う。
TIMESLOTS = [label for _slot, label in SLOT_LABELS]

#: slot インデックス -> 時間帯表記 の写像。
SLOT_TO_LABEL = {slot: label for slot, label in SLOT_LABELS}

#: 時間帯表記 -> slot インデックス の写像。
LABEL_TO_SLOT = {label: slot for slot, label in SLOT_LABELS}


# ---------------------------------------------------------------------------
# 天候区分（晴れ / 曇り / 雨）— 学習データと天気予報で一致（要件 3.6, 10.1）。
# ---------------------------------------------------------------------------

#: 天候区分の順序付きリスト（晴れ→曇り→雨で平均が単調減少する順）。
WEATHERS = ["晴れ", "曇り", "雨"]


# ---------------------------------------------------------------------------
# 曜日区分（平日 / 週末）— 月〜金=平日、土・日=週末（要件 8.4, 10.1）。
# ---------------------------------------------------------------------------

#: 曜日区分の順序付きリスト。
DAYTYPES = ["平日", "週末"]

#: 平日を表す区分名。
WEEKDAY = "平日"

#: 週末を表す区分名。
WEEKEND = "週末"


# ---------------------------------------------------------------------------
# スタッフ定数（3 種別・20 名）— 要件 3.3, 3.4, 9.2, 9.5, 10.1, 10.2。
#   旧設計の「アルバイト A〜T の 20 名（単一種別）」を撤廃し、パート・アルバイト・
#   フリーターの 3 種別に再設計する。本ブロックを全 CSV・OPL・参照ソルバが参照する
#   単一の定義元（single source of truth）とし、種別・許可 slot・80h/50% 対象種別を
#   個別に再定義してはならない（要件 10.2）。
# ---------------------------------------------------------------------------

#: パート ID の順序付きリスト（7 名）。許可 slot は 1〜6（10:00-16:00）。
PART_IDS = ["P01", "P02", "P03", "P04", "P05", "P06", "P07"]

#: アルバイト ID の順序付きリスト（7 名）。許可 slot は 7〜12（16:00-22:00）。
ARBEIT_IDS = ["A01", "A02", "A03", "A04", "A05", "A06", "A07"]

#: フリーター ID の順序付きリスト（6 名）。許可 slot は全 12 区分。
FREETER_IDS = ["F01", "F02", "F03", "F04", "F05", "F06"]

#: 全スタッフ ID の順序付きリスト（計 20 名、順序固定・一意）。
#   パート → アルバイト → フリーターの順で連結する。
STAFF_IDS = PART_IDS + ARBEIT_IDS + FREETER_IDS

#: staff_id -> 種別名（``"part"`` / ``"arbeit"`` / ``"freeter"``）の写像。
STAFF_TYPE = {sid: "part" for sid in PART_IDS}
STAFF_TYPE.update({sid: "arbeit" for sid in ARBEIT_IDS})
STAFF_TYPE.update({sid: "freeter" for sid in FREETER_IDS})

#: 種別 -> 許可 slot 集合（時間帯制約）。要件 3.4, 5.6, 9.5。
#   パート=1〜6（10:00-16:00）、アルバイト=7〜12（16:00-22:00）、フリーター=全 12 区分。
ALLOWED_SLOTS = {
    "part": [1, 2, 3, 4, 5, 6],
    "arbeit": [7, 8, 9, 10, 11, 12],
    "freeter": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
}

#: 月間 80 時間上限・50% ルールの対象種別（フリーターは対象外）。要件 5.8, 5.9。
CAPPED_TYPES = {"part", "arbeit"}

#: 月間労働時間の上限（時間）。1 区分 = 1 時間のため月間割り当て区分数の上限でもある。
#   part/arbeit のみ対象（CAPPED_TYPES）。要件 5.8, 9.7。全モジュール共通の定義元とする。
MONTHLY_HOUR_CAP = 80


# ---------------------------------------------------------------------------
# 来客者数生成ロジックの係数（design.md「来客者数生成ロジック」の係数表）
#   customers = round(BASE × f_slot × f_weather × f_day × noise)
# ---------------------------------------------------------------------------

#: 時間帯係数（昼と夜にピーク）。キーは slot インデックス 1..12。
F_SLOT = {
    1: 0.6,
    2: 0.9,
    3: 1.5,
    4: 1.4,
    5: 0.8,
    6: 0.6,
    7: 0.7,
    8: 1.0,
    9: 1.4,
    10: 1.3,
    11: 0.9,
    12: 0.5,
}

#: 天候係数（晴れ > 曇り > 雨）。
F_WEATHER = {
    "晴れ": 1.1,
    "曇り": 1.0,
    "雨": 0.75,
}

#: 曜日係数（週末は平日の約 2 倍）。
F_DAY = {
    "平日": 1.0,
    "週末": 2.0,
}

# ---------------------------------------------------------------------------
# 中核純関数 — 来客者数とその派生量（売上見込み・捌ける来客者数 served）
#   design.md「来客者数生成ロジック」および C3 の関数インターフェースに対応。
#   いずれも副作用を持たず、同一入力から常に同一出力を返す純関数である。
#   売上最大化・ソフト需要への再設計に伴い、本流は served_of（捌ける来客者数）を
#   用いる。need_of（必要人数の切り上げ）は旧設計用として後方互換のため残す。
#   対応要件: 5.2, 5.3, 6.7, 6.8, 3.10, 3.11
# ---------------------------------------------------------------------------


def customers(base, slot, weather, daytype, noise):
    """来客者数を乗算モデル＋ノイズで算出し、0 以上の整数にクランプして返す。

    design.md の生成ロジック::

        customers = round(base × F_SLOT[slot] × F_WEATHER[weather]
                           × F_DAY[daytype] × noise)
        customers = max(0, customers)      # 0 未満は 0 にクランプ

    時間帯係数・天候係数・曜日係数は本モジュール先頭で定義した単一の定義元
    （``F_SLOT`` / ``F_WEATHER`` / ``F_DAY``）のみを参照する。

    Args:
        base: 基準人数（平日・晴れ・基準時間帯の目安）。通常は ``BASE``。
        slot: 時間帯インデックス（1..12）。``F_SLOT`` のキー。
        weather: 天候区分（``"晴れ"`` / ``"曇り"`` / ``"雨"``）。``F_WEATHER`` のキー。
        daytype: 曜日区分（``"平日"`` / ``"週末"``）。``F_DAY`` のキー。
        noise: ノイズ係数（通常は区間 [0.9, 1.1] の一様乱数）。

    Returns:
        0 以上の整数の来客者数（要件 6.8）。

    Raises:
        KeyError: ``slot`` / ``weather`` / ``daytype`` が定義済み区分にない場合。
    """
    raw = base * F_SLOT[slot] * F_WEATHER[weather] * F_DAY[daytype] * noise
    return max(0, int(round(raw)))


def need_of(customers, capacity):
    """【旧設計・本流では未使用】来客者数と処理能力から必要人数を切り上げで返す。

    ``need = ceil(customers / capacity)``。

    .. warning::
        本関数は旧設計（「割り当て人数 ≥ 必要人数」を満たす必要人数充足のハード
        制約）用である。売上最大化・ソフト需要（処理能力を超える来客を取りこぼし
        として許容）への再設計に伴い、本流のデータ生成・参照ソルバ・OPL では
        **使用しない**。本流で捌ける来客者数を扱う際は :func:`served_of` を用いる。
        後方互換のために関数自体は残置するが、新規コードから参照してはならない。

    Args:
        customers: 来客者数（非負整数）。
        capacity: 処理能力（正整数、1 人が 1 時間に捌ける来客者数）。通常は ``CAPACITY``。

    Returns:
        必要人数（整数）。``customers == 0`` のときは 0。

    Raises:
        ZeroDivisionError: ``capacity`` が 0 の場合。
    """
    return math.ceil(customers / capacity)


def revenue_of(customers, price):
    """来客者数と平均単価から売上見込みを返す。

    ``revenue = customers × price``。要件 5.2 / 3.7（売上見込み＝来客者数×平均単価）
    に対応する。

    Args:
        customers: 来客者数（非負整数）。
        price: 平均単価（正整数、円）。

    Returns:
        売上見込み（整数、円）。
    """
    return customers * price


def served_of(predicted, assigned, capacity):
    """予測来客者数・割り当て人数・処理能力から捌ける来客者数 served を返す。

    ``served = min(predicted, assigned × capacity)``。要件 5.3 / 3.11（ある日・ある
    時間帯に捌ける来客者数は「予測来客者数」と「割り当てスタッフ人数 × 処理能力」の
    小さい方で定まり、処理能力を超える需要は取りこぼし（機会損失）として許容する）に
    対応する。副作用を持たず、同一入力に対して常に同一の値を返す純関数である。

    ``0 ≤ predicted``・``0 ≤ assigned``・``0 < capacity`` の正常入力では、戻り値は
    ``0 ≤ served ≤ predicted`` かつ ``served ≤ assigned × capacity`` を満たす。

    Args:
        predicted: 予測来客者数（非負整数）。
        assigned: 割り当てスタッフ人数（非負整数）。
        capacity: 処理能力（正整数、1 人が 1 時間に捌ける来客者数）。通常は ``CAPACITY``。

    Returns:
        捌ける来客者数 served（整数）。``predicted`` と ``assigned × capacity`` の小さい方。
    """
    return min(predicted, assigned * capacity)

# ---------------------------------------------------------------------------
# 学習データセット生成 — generate_training（要件6）
#   design.md「学習データセット train_customers.csv」「来客者数生成ロジック」に対応。
#   5 列 date,daytype,weather,timeslot,customers を、連続した日付（既定 35 日、
#   ≥30 日）× 12 時間帯で生成する。週末係数により週末は平日の約 2 倍、ノイズは
#   区間 [0.9, 1.1]。週間変動 ±15% と週末比 1.8〜2.2 倍を満たさない場合はシードを
#   進めて再生成する決定的ループで保証する。
#   対応要件: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8, 6.9
# ---------------------------------------------------------------------------

#: 学習データセット CSV の列（順序固定）。要件 6.2。
TRAINING_HEADER = ["date", "daytype", "weather", "timeslot", "customers"]

#: 学習データセットの既定日数（連続 35 日、≥30 日 — 要件 6.9）。
TRAINING_DAYS = 35

#: 平日の週間変動の許容割合（各曜日平均が全平日平均の ±15% 以内 — 要件 6.5）。
WEEKDAY_VARIATION_TOLERANCE = 0.15

#: 週末比の許容範囲（週末の 1 日平均が平日の 1.8〜2.2 倍 — 要件 6.6）。
WEEKEND_RATIO_MIN = 1.8
WEEKEND_RATIO_MAX = 2.2

#: 不変条件を満たすシードを探索する際の最大試行回数。
_TRAINING_MAX_ATTEMPTS = 10000


def _as_date(value):
    """``datetime.date`` / ``datetime.datetime`` / ISO 文字列を ``date`` に正規化する。"""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str):
        return datetime.date.fromisoformat(value)
    raise TypeError(
        "start_date は datetime.date / datetime.datetime / ISO 文字列のいずれか"
        " である必要があります: {!r}".format(value)
    )


def _daytype_of(d):
    """暦日 ``d`` の曜日区分を返す（土・日=週末、月〜金=平日 — 要件 8.4 と共通）。"""
    return WEEKEND if d.weekday() >= 5 else WEEKDAY


def _build_training_rows(start_date, days, rng):
    """連続 ``days`` 日 × 12 時間帯のデータ行を 1 回分生成する（純粋な組み立て）。

    1 日ごとに天候を 1 つ抽選し、その日の全時間帯に適用する。各レコードの来客者数は
    中核純関数 :func:`customers` に区間 [0.9, 1.1] のノイズを与えて算出する。

    Args:
        start_date: 開始日（``datetime.date``）。
        days: 生成する連続日数。
        rng: ``random.Random`` インスタンス（決定性のため呼び出し側が固定する）。

    Returns:
        ``[date, daytype, weather, timeslot, customers]`` 行のリスト（ヘッダー除く）。
    """
    rows = []
    for offset in range(days):
        d = start_date + datetime.timedelta(days=offset)
        daytype = _daytype_of(d)
        weather = rng.choice(WEATHERS)
        date_str = d.isoformat()
        for slot, label in SLOT_LABELS:
            noise = rng.uniform(0.9, 1.1)
            count = customers(BASE, slot, weather, daytype, noise)
            rows.append([date_str, daytype, weather, label, count])
    return rows


def _training_invariants_ok(rows):
    """学習データ行が要件 6.3〜6.9 の不変条件をすべて満たすか判定する。

    検査内容:
      * 天候 3 値がすべて出現（要件 6.3）
      * 時間帯 12 区分がすべて出現（要件 6.4）
      * 来客者数が 0 以上の整数（要件 6.8）
      * 各曜日（月〜金）の 1 日平均が全平日平均の ±15% 以内（要件 6.5）
      * 週末の 1 日平均が平日の 1.8〜2.2 倍（要件 6.6）
      * 天候別平均が 晴れ ≥ 曇り ≥ 雨、週末平均 > 平日平均（要件 6.7）
    日付の連続性（要件 6.9）は生成側で保証するためここでは検査しない。
    """
    # 天候・時間帯の網羅（要件 6.3, 6.4）
    if not set(WEATHERS).issubset({r[2] for r in rows}):
        return False
    if not set(TIMESLOTS).issubset({r[3] for r in rows}):
        return False

    # 来客者数の値域（要件 6.8）
    if any(not isinstance(r[4], int) or r[4] < 0 for r in rows):
        return False

    # 日別の合計来客者数と曜日区分を集計
    daily_total = collections.OrderedDict()
    daily_daytype = {}
    weather_counts = collections.defaultdict(lambda: [0, 0])  # 天候 -> [合計, 件数]
    for date_str, daytype, weather, _label, count in rows:
        daily_total[date_str] = daily_total.get(date_str, 0) + count
        daily_daytype[date_str] = daytype
        agg = weather_counts[weather]
        agg[0] += count
        agg[1] += 1

    weekday_totals = []
    weekend_totals = []
    by_weekday = collections.defaultdict(list)  # weekday() 0..4 -> 日別合計のリスト
    for date_str, total in daily_total.items():
        if daily_daytype[date_str] == WEEKEND:
            weekend_totals.append(total)
        else:
            weekday_totals.append(total)
            by_weekday[datetime.date.fromisoformat(date_str).weekday()].append(total)

    if not weekday_totals or not weekend_totals:
        return False

    weekday_avg = sum(weekday_totals) / len(weekday_totals)
    if weekday_avg <= 0:
        return False

    # 平日の週間変動 ±15%（要件 6.5）
    for totals in by_weekday.values():
        day_of_week_avg = sum(totals) / len(totals)
        if abs(day_of_week_avg - weekday_avg) > WEEKDAY_VARIATION_TOLERANCE * weekday_avg:
            return False

    # 週末比 1.8〜2.2 倍（要件 6.6）＋ 週末平均 > 平日平均（要件 6.7）
    weekend_avg = sum(weekend_totals) / len(weekend_totals)
    ratio = weekend_avg / weekday_avg
    if not (WEEKEND_RATIO_MIN <= ratio <= WEEKEND_RATIO_MAX):
        return False

    # 天候別平均の単調性 晴れ ≥ 曇り ≥ 雨（要件 6.7）
    weather_avg = {w: (agg[0] / agg[1]) for w, agg in weather_counts.items()}
    if not (weather_avg["晴れ"] >= weather_avg["曇り"] >= weather_avg["雨"]):
        return False

    return True


def generate_training(start_date, days=TRAINING_DAYS, seed=SEED):
    """学習データセット（``train_customers.csv`` 相当）の行列を決定的に生成する。

    ``start_date`` から ``days`` 日ぶんの連続した日付（抜けなし、既定 35 日）× 12
    時間帯について、5 列 ``date,daytype,weather,timeslot,customers`` の行を生成し、
    先頭にヘッダー行を付与して返す。来客者数は中核純関数 :func:`customers`（乗算
    モデル＋区間 [0.9, 1.1] のノイズ）で算出し、週末係数により週末は平日の約 2 倍
    となる。

    週間変動（各平日曜日の 1 日平均が全平日平均の ±15% 以内）と週末比（週末の 1 日
    平均が平日の 1.8〜2.2 倍）、天候 3 値・時間帯 12 区分の網羅を満たさない抽選結果が
    得られた場合は、シードを 1 ずつ進めて再生成する決定的ループで不変条件を保証する。

    Args:
        start_date: 開始日。``datetime.date`` / ``datetime.datetime`` / ISO 文字列。
        days: 生成する連続日数（既定 35、要件 6.9 のため 30 以上を要求）。
        seed: 乱数シード（既定 ``SEED``）。同一入力は常に同一出力を返す。

    Returns:
        ヘッダー行を先頭に含む行のリスト。各データ行は
        ``[date, daytype, weather, timeslot, customers]``。

    Raises:
        ValueError: ``days`` が 30 未満の場合（要件 6.9 を満たせない）。
        RuntimeError: 既定の試行回数内に不変条件を満たすデータを生成できない場合。
    """
    start = _as_date(start_date)
    if days < 30:
        raise ValueError("days は 30 以上である必要があります（要件 6.9）: {}".format(days))

    attempt_seed = seed
    for _attempt in range(_TRAINING_MAX_ATTEMPTS):
        rng = random.Random(attempt_seed)
        rows = _build_training_rows(start, days, rng)
        if _training_invariants_ok(rows):
            return [list(TRAINING_HEADER)] + rows
        attempt_seed += 1

    raise RuntimeError(
        "不変条件（週間変動 ±15% / 週末比 1.8〜2.2 倍 / カテゴリ網羅）を満たす学習"
        "データを {} 回の試行内に生成できませんでした。".format(_TRAINING_MAX_ATTEMPTS)
    )

# ---------------------------------------------------------------------------
# 平均単価テーブル生成 — generate_price_table（要件7）
#   design.md「平均単価テーブル price_table.csv」に対応。
#   2 列 timeslot,avg_price を、営業時間帯 12 区分について過不足なく 1 行ずつ
#   生成する。単価は正の整数（円）で、朝 ≈600・昼 ≈800・夜 ≈1000 を中心に設計表
#   どおり配置する。時間帯集合・順序は本モジュール先頭の単一定義元（TIMESLOTS）
#   のみを参照し、個別に区分を再定義しない（要件 10.2）。
#   対応要件: 7.1, 7.2, 7.3, 7.4
# ---------------------------------------------------------------------------

#: 平均単価テーブル CSV の列（順序固定）。要件 7.2。
PRICE_TABLE_HEADER = ["timeslot", "avg_price"]

#: 時間帯表記 -> 平均単価（円）の写像（design.md「平均単価テーブル」の設計表）。
#   朝 ≈600・昼 ≈800・夜 ≈1000 を中心に正の整数で配置する（要件 7.3）。
AVG_PRICE = {
    "10:00-11:00": 600,
    "11:00-12:00": 650,
    "12:00-13:00": 800,
    "13:00-14:00": 800,
    "14:00-15:00": 750,
    "15:00-16:00": 700,
    "16:00-17:00": 750,
    "17:00-18:00": 850,
    "18:00-19:00": 1000,
    "19:00-20:00": 1000,
    "20:00-21:00": 950,
    "21:00-22:00": 900,
}


def generate_price_table():
    """平均単価テーブル（``price_table.csv`` 相当）の行列を決定的に生成する。

    営業時間帯の 12 区分（``TIMESLOTS``）について、2 列 ``timeslot,avg_price`` の
    行を時刻の昇順で過不足なく 1 行ずつ生成し、先頭にヘッダー行を付与して返す。
    単価は本モジュールの設計表 :data:`AVG_PRICE`（朝 ≈600・昼 ≈800・夜 ≈1000 を
    中心とする正の整数）から参照する。入力に依存しない純粋な関数であり、呼び出し
    ごとに常に同一の行列を返す。

    Returns:
        ヘッダー行を先頭に含む行のリスト。各データ行は ``[timeslot, avg_price]``
        で、``avg_price`` は正の整数（円）。

    Raises:
        KeyError: 時間帯区分 ``TIMESLOTS`` に対応する単価が設計表にない場合
            （区分集合と単価表の不整合を早期に検出する）。
    """
    rows = [[label, AVG_PRICE[label]] for label in TIMESLOTS]
    return [list(PRICE_TABLE_HEADER)] + rows

# ---------------------------------------------------------------------------
# 天気予報データセット生成 — generate_forecast（要件8, 10）
#   design.md「天気予報データセット weather_forecast.csv」に対応。
#   3 列 date,daytype,weather を、学習終了日の翌日から days 日間（既定 14 日）について
#   1 日 1 行で生成する。date は YYYY-MM-DD、daytype は土日=週末／月〜金=平日
#   （_daytype_of を再利用）、weather は晴れ/曇り/雨のいずれか正確に 1 つを乱数
#   で付与する。天候区分集合（WEATHERS）・曜日区分集合（DAYTYPES）は学習データ
#   と完全一致させる（要件 10.1）。
#   対応要件: 8.1, 8.2, 8.3, 8.4, 8.5
# ---------------------------------------------------------------------------

#: 天気予報データセット CSV の列（順序固定）。要件 8.2。
FORECAST_HEADER = ["date", "daytype", "weather"]


def generate_forecast(train_end_date, days=14, seed=SEED):
    """天気予報（``weather_forecast.csv`` 相当）を再現・検証補助として決定的に生成する。

    既定パイプラインの正本は :func:`read_forecast` が読む ``data/weather_forecast2.csv``
    であり、本関数はそれを置き換えない（``weather_forecast2.csv`` を上書きしない —
    要件 8.6, 10.3）。本関数は、正本と同形式の 14 日ウィンドウを再現したり、正本の
    曜日区分などを照合したりするための補助である。

    ``train_end_date``（学習終了日）の翌日から ``days`` 日間（既定 14 日。学習終了日
    2025-03-15 なら 2025-03-16〜2025-03-29）について、3 列 ``date,daytype,weather`` を
    日付昇順で 1 日 1 行生成し、先頭にヘッダー行を付与して返す。``daytype`` は
    :func:`_daytype_of`（土・日=週末／月〜金=平日）、``weather`` は :data:`WEATHERS` から
    乱数で 1 つ付与する。同一の引数に対して常に同一の行列を返す。

    Args:
        train_end_date: 学習終了日。``datetime.date`` / ``datetime.datetime`` / ISO 文字列。
        days: 生成する連続日数（既定 14、1 以上）。
        seed: 乱数シード（既定 ``SEED``）。

    Returns:
        ヘッダー行を先頭に含む行のリスト。各データ行は ``[date, daytype, weather]``。

    Raises:
        ValueError: ``days`` が 1 未満の場合。
    """
    if days < 1:
        raise ValueError("days は 1 以上である必要があります: {}".format(days))
    first = _as_date(train_end_date) + datetime.timedelta(days=1)
    rng = random.Random(seed)

    rows = []
    for i in range(days):
        d = first + datetime.timedelta(days=i)
        rows.append([d.isoformat(), _daytype_of(d), rng.choice(WEATHERS)])

    return [list(FORECAST_HEADER)] + rows
# ---------------------------------------------------------------------------
# 希望シフトデータセット生成 — generate_shift（要件9, 10）
#   design.md「希望シフトデータセット shift_availability.csv」「希望シフト生成ロジック」
#   に対応。5 列 staff_id,staff_type,date,timeslot,available をロング形式で、20 名
#   （STAFF_IDS）× 天気予報の全日 × 12 時間帯（SLOT_LABELS）について生成する。
#
#   設計（売上最大化・ソフト需要への再設計）:
#     * 各スタッフの希望日数を種別で抽選する（part/arbeit は 12〜18 日、freeter は
#       16〜26 日）。希望日は天気予報の全日から無作為に選ぶ（要件 9.6：各スタッフは
#       1 日以上の希望日を持つ）。
#     * 各希望日について、そのスタッフの許可 slot（ALLOWED_SLOTS[staff_type]）の
#       範囲内で連続ブロック（part/arbeit は長さ 3〜6、freeter は長さ 4〜8）を
#       available=1 にする（要件 9.5）。
#     * 許可 slot 外（時間帯制約の範囲外）と希望日以外の日は常に available=0
#       （要件 9.5）。
#     * 実行可能性の担保（要件 9.7）: part/arbeit は minDays = ceil(0.5 × 希望日数)
#       の出勤日を希望日から選べ、各出勤日に 1 区分割り当てれば 50% ルールと
#       80h 上限（MONTHLY_HOUR_CAP）を同時に満たせる。生成後に全 part/arbeit で
#       希望日数 ≥ minDays かつ minDays ≤ 80 を検査し、満たさないスタッフがあれば
#       実行不能条件として列挙・通知する（要件 9.8）。
#   日付範囲は天気予報と完全一致させ、範囲外の日付・時間帯は含めない（要件 9.4, 10.3）。
#   staff_type 列は STAFF_TYPE[staff_id] と整合させる（要件 9.2）。
#   対応要件: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 9.8, 10.3, 10.4
# ---------------------------------------------------------------------------

#: 希望シフトデータセット CSV の列（順序固定）。要件 9.1, 9.2, 9.3。
SHIFT_HEADER = ["staff_id", "staff_type", "date", "timeslot", "available"]

#: 種別 -> 希望日数の抽選範囲（両端含む）。予測・シフト対象は 14 日ウィンドウ
#   （2025-03-16〜2025-03-29）であるため、part/arbeit は 6〜10 日、freeter は 8〜13 日。
#   design.md「希望シフト生成ロジック」C7 に対応（要件 9.6, 9.7）。
DESIRED_DAYS_RANGE = {
    "part": (6, 10),
    "arbeit": (6, 10),
    "freeter": (8, 13),
}

#: 種別 -> 希望日あたりの連続ブロック長の抽選範囲（両端含む）。
#   part/arbeit は 3〜6 区分、freeter は 4〜8 区分。許可 slot の範囲内に収める（要件 9.5）。
BLOCK_LEN_RANGE = {
    "part": (3, 6),
    "arbeit": (3, 6),
    "freeter": (4, 8),
}


def generate_shift(forecast, seed=SEED):
    """希望シフトデータセット（``shift_availability.csv`` 相当）の行列を決定的に生成する。

    :func:`generate_forecast` が返すヘッダー付き行列 ``forecast``（列 ``date,daytype,
    weather``）の全日について、20 名（:data:`STAFF_IDS`）× 12 時間帯（:data:`SLOT_LABELS`）
    の直積を対象に、5 列 ``staff_id,staff_type,date,timeslot,available`` のロング形式の
    行を生成し、先頭にヘッダー行を付与して返す。日付範囲は ``forecast`` と完全一致し、
    範囲外の日付・時間帯は含めない（要件 9.4, 10.3）。``staff_type`` 列は
    :data:`STAFF_TYPE` と整合する（要件 9.2）。

    生成ロジック（design.md「希望シフト生成ロジック」）:
        * 各スタッフの **希望日数** を種別に応じて抽選する（:data:`DESIRED_DAYS_RANGE`：
          part/arbeit は 12〜18 日、freeter は 16〜26 日）。希望日は天気予報の全日から
          無作為に選ぶ。各スタッフは必ず 1 日以上の希望日を持つ（要件 9.6）。
        * 各希望日について、そのスタッフの許可 slot（:data:`ALLOWED_SLOTS`）の範囲内で
          連続ブロック（:data:`BLOCK_LEN_RANGE`：part/arbeit は長さ 3〜6、freeter は
          長さ 4〜8）を ``available=1`` にする。許可 slot 外（時間帯制約の範囲外）と
          希望日以外の日は常に ``available=0``（要件 9.5）。

    実行可能性の担保（要件 9.7, 9.8）:
        part/arbeit（:data:`CAPPED_TYPES`）について ``minDays = ceil(0.5 × 希望日数)`` を
        求め、``希望日数 ≥ minDays`` かつ ``minDays ≤`` :data:`MONTHLY_HOUR_CAP`（80）を
        検査する。希望日ごとに連続ブロックで available な枠を与えているため、各出勤日に
        1 区分割り当てれば 50% ルールと 80h 上限を同時に満たす実行可能解が存在する。
        いずれかの part/arbeit がこの条件を満たさない場合、当該スタッフを列挙した
        ``ValueError`` を送出して実行不能条件を通知する。

    同一の ``forecast`` / ``seed`` に対しては常に同一の行列を返す。

    Args:
        forecast: :func:`generate_forecast` の戻り値（ヘッダー行 + ``[date, daytype,
            weather]`` 行のリスト）。先頭のヘッダー行は読み飛ばし、曜日・天候列は
            希望シフト生成では用いない（日付範囲のみを参照する）。
        seed: 乱数シード（既定 ``SEED``）。希望日数・希望日・連続ブロックの抽選の
            決定性を担保する。

    Returns:
        ヘッダー行を先頭に含む行のリスト。各データ行は
        ``[staff_id, staff_type, date, timeslot, available]`` で、``available`` は
        0 または 1。行は staff_id → date → timeslot の順で並ぶ。

    Raises:
        ValueError: いずれかの part/arbeit で ``希望日数 ≥ ceil(0.5 × 希望日数)`` または
            ``ceil(0.5 × 希望日数) ≤ 80`` を満たせず、50% ルールと 80h 上限を同時に
            満たす実行可能解が存在しない場合。メッセージに当該スタッフ・希望日数・
            minDays を列挙する（要件 9.8）。
    """
    rng = random.Random(seed)

    # 天気予報の日付範囲（ヘッダーを除く各行の date 列）をそのまま用いる
    # （要件 9.4, 10.3）。曜日・天候列は希望シフト生成では参照しない。
    days = [row[0] for row in forecast[1:]]
    day_count = len(days)

    # (staff_id, date, timeslot) -> 0/1。既定は 0（希望日以外・許可 slot 外は常に 0）。
    availability = {}
    infeasible = []  # 実行不能なスタッフ (staff_id, staff_type, 希望日数, minDays)

    for sid in STAFF_IDS:
        stype = STAFF_TYPE[sid]
        allowed = ALLOWED_SLOTS[stype]

        # 1) 希望日数を種別に応じて抽選する（天気予報の日数が少なければそれで頭打ち、
        #    ただし各スタッフは 1 日以上の希望日を持つ — 要件 9.6）。
        d_min, d_max = DESIRED_DAYS_RANGE[stype]
        desired_count = rng.randint(d_min, d_max)
        desired_count = max(1, min(desired_count, day_count))

        # 2) 希望日を天気予報の全日から無作為に選ぶ。
        desired_days = rng.sample(days, desired_count)

        # 3) 各希望日について、許可 slot の範囲内で連続ブロックを available=1 にする。
        b_min, b_max = BLOCK_LEN_RANGE[stype]
        for date_str in desired_days:
            block_len = rng.randint(b_min, b_max)
            block_len = min(block_len, len(allowed))  # 許可 slot 数を超えない
            start = rng.randint(0, len(allowed) - block_len)
            for slot in allowed[start:start + block_len]:
                availability[(sid, date_str, SLOT_TO_LABEL[slot])] = 1

        # 4) 実行可能性の検査（part/arbeit のみ — 要件 9.7, 9.8）。
        if stype in CAPPED_TYPES:
            min_days = math.ceil(0.5 * desired_count)
            if not (desired_count >= min_days and min_days <= MONTHLY_HOUR_CAP):
                infeasible.append((sid, stype, desired_count, min_days))

    if infeasible:
        detail = ", ".join(
            "{}（{}, 希望日数 {} 日, minDays {} 日）".format(sid, stype, dc, md)
            for sid, stype, dc, md in infeasible
        )
        raise ValueError(
            "50% ルールと 80h 上限を同時に満たせない実行不能なスタッフがあります"
            "（要件 9.7, 9.8）: " + detail
        )

    # ロング形式で staff_id → date → timeslot の順に出力する。許可 slot 外・希望日
    # 以外の枠は availability に登録されていないため 0 となる（要件 9.5）。
    rows = []
    for sid in STAFF_IDS:
        stype = STAFF_TYPE[sid]
        for date_str in days:
            for _slot, label in SLOT_LABELS:
                rows.append(
                    [sid, stype, date_str, label, availability.get((sid, date_str, label), 0)]
                )

    return [list(SHIFT_HEADER)] + rows

# ---------------------------------------------------------------------------
# 出力先・固定基準日（CLI の結線 — 要件 6.10, 7.5, 8.6, 9.6）
#   data/ 配下へ 4 CSV を決定的に書き出す。基準日は既定で実行日（翌暦月を対象）、
#   記事掲載サンプルの再現用に固定基準日 FIXED_BASE_DATE を用意する。
# ---------------------------------------------------------------------------

#: 本スクリプトのあるディレクトリ（``scripts/``）。
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

#: ワークスペースルート（``scripts/`` の親）。
_REPO_ROOT = os.path.dirname(_SCRIPT_DIR)

#: CSV の既定出力先（``<repo>/data``）。
DEFAULT_DATA_DIR = os.path.join(_REPO_ROOT, "data")

#: 記事掲載サンプルの再現用固定基準日。学習期間の末日（2025-03-15）であり、その
#: 直後の 14 日間（2025-03-16〜2025-03-29）を予測・シフトの対象とする（design.md
#: 「予測・シフト対象期間（14 日ウィンドウ）」）。``--fixed`` 指定時や ``main`` の
#: ``fixed=True`` でこの基準日を用い、学習データ（35 日）の末日として機能する。
FIXED_BASE_DATE = datetime.date(2025, 3, 15)

#: 出力ファイル名（design.md「ディレクトリ構成とファイル配置」）。
TRAIN_CUSTOMERS_FILE = "train_customers.csv"
PRICE_TABLE_FILE = "price_table.csv"
#: 旧設計（翌暦月）の天気予報ファイル名。後方互換のため残置するが、既定パイプライン
#: では生成しない（:data:`WEATHER_FORECAST2_FILE` を正本として読む）。
WEATHER_FORECAST_FILE = "weather_forecast.csv"
#: 予測対象期間（14 日ウィンドウ、2025-03-16〜2025-03-29）の天気予報の正本ファイル名。
#: ユーザー提供の読み込み専用ファイルであり、既定パイプラインでは**再生成しない**
#: （要件 8.6, 10.3 / design.md「予測・シフト対象期間」）。
WEATHER_FORECAST2_FILE = "weather_forecast2.csv"
SHIFT_AVAILABILITY_FILE = "shift_availability.csv"


def read_forecast(path):
    """天気予報の正本 CSV（``weather_forecast2.csv``）を読み、行列として返す。

    予測・シフト対象の 14 日ウィンドウ（2025-03-16〜2025-03-29）の天気予報は
    ユーザー提供の ``data/weather_forecast2.csv``（列 ``date,daytype,weather``、
    14 行）を正本（authoritative）とする。本関数はこのファイルを **読み込むだけ** で
    上書き・再生成は行わない（要件 8.6, 10.3）。戻り値は :func:`generate_forecast` と
    同一形式（先頭ヘッダー行 + ``[date, daytype, weather]`` のデータ行）であり、
    そのまま :func:`generate_shift` / :func:`_validate_shift_rows` に渡せる。

    Args:
        path: 天気予報 CSV のパス（通常は ``<data>/weather_forecast2.csv``）。

    Returns:
        ヘッダー行を先頭に含む行のリスト。各データ行は ``[date, daytype, weather]``。

    Raises:
        ValueError: ファイルが空、ヘッダーが ``date,daytype,weather`` でない、
            データ行の列数が 3 でない、日付が YYYY-MM-DD で解釈できない、曜日区分が
            :func:`_daytype_of` と不整合、天候が :data:`WEATHERS` 外、のいずれか。
        OSError: ファイルの読み込みに失敗した場合（要件 8.7）。
    """
    with open(path, encoding="utf-8", newline="") as f:
        all_rows = [row for row in csv.reader(f) if row]

    if not all_rows:
        raise ValueError("天気予報の正本ファイルが空です（要件 8.7）: {}".format(path))
    if all_rows[0] != list(FORECAST_HEADER):
        raise ValueError(
            "天気予報の正本ファイルのヘッダーが date,daytype,weather ではありません"
            "（要件 8.1）: {!r}".format(all_rows[0])
        )

    data = all_rows[1:]
    if not data:
        raise ValueError("天気予報の正本ファイルにデータ行がありません（要件 8.3）: {}".format(path))

    for row in data:
        if len(row) != len(FORECAST_HEADER):
            raise ValueError(
                "天気予報の正本ファイルの列数が {} 列ではありません（要件 8.1）: {!r}".format(
                    len(FORECAST_HEADER), row
                )
            )
        date_str, daytype, weather = row
        d = datetime.date.fromisoformat(date_str)  # 不正日付は ValueError
        if daytype != _daytype_of(d):
            raise ValueError(
                "天気予報の曜日区分が不正です（要件 8.4）: {} -> {}".format(date_str, daytype)
            )
        if weather not in WEATHERS:
            raise ValueError(
                "天気予報の天候区分が不正です（要件 8.5）: {} -> {}".format(date_str, weather)
            )

    return all_rows


# ---------------------------------------------------------------------------
# 原子的 CSV 書き込み（要件 6.10, 7.5, 8.6）
#   同一ディレクトリ内の一時ファイルへ全行を書き出し、不変条件検証に合格した後に
#   本ファイルへ原子的にリネーム（os.replace）する。検証失敗・書き込み例外時は
#   一時ファイルを削除し、不完全な出力を本ファイルとして残さない。
# ---------------------------------------------------------------------------


def write_csv_atomic(path, rows, validate=None):
    """CSV を原子的に書き込む（検証合格後に本ファイルへリネーム）。

    まず ``path`` と同一ディレクトリに一時ファイルを作成して全 ``rows`` を UTF-8 で
    書き出す。``validate`` が与えられた場合は書き出した行に対して検証を実行し、合格
    したときのみ一時ファイルを本ファイル ``path`` へ原子的にリネームする。検証が
    例外を送出した場合や書き込み中に例外が生じた場合は、一時ファイルを削除して不完全
    な出力を残さず、例外をそのまま再送出する（要件 6.10 / 7.5 / 8.6）。

    Args:
        path: 出力先の本ファイルパス。親ディレクトリが無ければ作成する。
        rows: CSV に書き出す行の反復可能オブジェクト（ヘッダー行を含む）。
        validate: ``validate(rows)`` の呼び出し可能オブジェクト（任意）。不変条件
            違反時に例外を送出することで生成を失敗扱いにする。

    Raises:
        Exception: ``validate`` が送出した例外、または書き込み中に生じた例外。
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)

    # 同一ディレクトリに一時ファイルを作る（os.replace を同一ファイルシステムで
    # 原子的に行うため）。
    fd, tmp_path = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".", suffix=".tmp", dir=directory
    )
    os.close(fd)
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerows(rows)

        if validate is not None:
            validate(rows)

        os.replace(tmp_path, path)
    except BaseException:
        # 検証違反・例外時は一時ファイルを削除し、不完全出力を残さない。
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


# ---------------------------------------------------------------------------
# 生成後の不変条件検証（データセットごと）
#   各 validator はヘッダー行を含む行列を受け取り、不変条件違反時に ValueError を
#   送出する。write_csv_atomic に validate として渡し、違反時は本ファイル未生成の
#   まま失敗扱いにする。
# ---------------------------------------------------------------------------


def _validate_training_rows(rows):
    """学習データの不変条件（値域・カテゴリ網羅・週間変動・週末比・連続性）を検証する。

    要件 6.3〜6.9。:func:`_training_invariants_ok`（値域・網羅・週間変動 ±15%・週末比
    1.8〜2.2 倍・単調差）に加え、日付の連続性と最小日数（要件 6.9）を検査する。
    """
    data = rows[1:]
    if not data:
        raise ValueError("学習データにデータ行がありません（要件 6.1）")

    if not _training_invariants_ok(data):
        raise ValueError(
            "学習データが不変条件（値域・カテゴリ網羅・週間変動 ±15%・週末比 "
            "1.8〜2.2 倍・単調差）を満たしません（要件 6.3〜6.8）"
        )

    # 日付の連続性と最小日数（要件 6.9）
    dates = sorted({datetime.date.fromisoformat(r[0]) for r in data})
    if len(dates) < 30:
        raise ValueError(
            "学習データのユニーク日数が 30 未満です（要件 6.9）: {} 日".format(len(dates))
        )
    for prev, cur in zip(dates, dates[1:]):
        if (cur - prev).days != 1:
            raise ValueError(
                "学習データの日付が連続していません（要件 6.9）: {} の次が {}".format(
                    prev.isoformat(), cur.isoformat()
                )
            )


def _validate_price_table_rows(rows):
    """平均単価テーブルの不変条件（12 区分の過不足なし・正値）を検証する（要件 7.3, 7.4）。"""
    data = rows[1:]
    labels = [r[0] for r in data]
    if labels != list(TIMESLOTS):
        raise ValueError(
            "平均単価テーブルの時間帯が 12 区分と一致しません（要件 7.3）: {}".format(labels)
        )
    for label, price in data:
        if not isinstance(price, int) or price <= 0:
            raise ValueError(
                "平均単価が正の整数ではありません（要件 7.4）: {}={!r}".format(label, price)
            )


def _validate_forecast_rows(rows, days=14):
    """天気予報の不変条件（``days`` 日・日付連続・曜日区分・天候 1 値）を検証する。

    要件 8.3, 8.4, 8.5。データ行がちょうど ``days`` 行（既定 14）で、日付が 1 日刻みで
    連続し、曜日区分が :func:`_daytype_of`（土日=週末／月〜金=平日）と一致し、天候が
    :data:`WEATHERS` のいずれか 1 つであることを検査する。

    Raises:
        ValueError: いずれかに違反する場合。
    """
    data = rows[1:]
    if len(data) != days:
        raise ValueError(
            "天気予報の日数が不正です（要件 8.3）: 期待 {} 日, 実際 {} 日".format(days, len(data))
        )
    got = [datetime.date.fromisoformat(r[0]) for r in data]
    for prev, cur in zip(got, got[1:]):
        if cur - prev != datetime.timedelta(days=1):
            raise ValueError(
                "天気予報の日付が連続していません（要件 8.3）: {} -> {}".format(prev, cur)
            )
    for date_str, daytype, weather in data:
        d = datetime.date.fromisoformat(date_str)
        if daytype != _daytype_of(d):
            raise ValueError(
                "天気予報の曜日区分が不正です（要件 8.4）: {} -> {}".format(date_str, daytype)
            )
        if weather not in WEATHERS:
            raise ValueError(
                "天気予報の天候区分が不正です（要件 8.5）: {} -> {}".format(date_str, weather)
            )

def _validate_shift_rows(rows, forecast):
    """希望シフトの不変条件（識別子・種別・値域・時間帯整合・範囲・実行可能性）を検証する。

    要件 9.2〜9.8, 10.3。売上最大化・ソフト需要への再設計に伴い、旧「各枠で
    ``sum(available) >= need[d,t]``（必要人数充足可能性）」の検証を撤廃し、以下を検査する:

    (a) staff_id が :data:`STAFF_IDS`（P01〜P07・A01〜A07・F01〜F06 の 20 名）と一意に
        一致し、各行の staff_type が :data:`STAFF_TYPE`（staff_id の種別）と整合する
        （要件 9.2）。
    (b) available が 0 または 1 のみ（要件 9.3）。
    (c) 種別の許可 slot（:data:`ALLOWED_SLOTS`）外の枠は常に available=0（パートは
        slot 7〜12、アルバイトは slot 1〜6 が常に 0 — 要件 9.5）。
    (d) (staff_id, date, timeslot) の組が天気予報 ``forecast`` の全日 × 12 区分
        （:data:`SLOT_LABELS`）× 20 名の直積に一致し、範囲外の日付・時間帯や欠落が
        存在しない（要件 9.4, 10.3）。
    (e) 各スタッフが 1 日以上の希望日（available=1 の枠を 1 つ以上持つ日）を持ち
        （要件 9.6）、part/arbeit（:data:`CAPPED_TYPES`）は ``希望日数 ≥
        ceil(0.5 × 希望日数)`` かつ ``ceil(0.5 × 希望日数) ≤``
        :data:`MONTHLY_HOUR_CAP`（80）を満たして 50% ルールと 80h 上限を同時に満たす
        実行可能解を持つ（要件 9.7）。

    いずれかに違反、または実行不能な part/arbeit が存在する場合、該当スタッフ・条件を
    列挙した ``ValueError`` を送出して通知する（要件 9.8）。

    Args:
        rows: ヘッダー行を含む希望シフトの行列（各データ行は 5 列
            ``[staff_id, staff_type, date, timeslot, available]``）。
        forecast: :func:`generate_forecast` の戻り値（ヘッダー行 + ``[date, daytype,
            weather]``）。希望シフトが被覆すべき日付範囲（14 日）を与える。

    Raises:
        ValueError: 上記 (a)〜(e) のいずれかに違反する場合。
    """
    data = rows[1:]

    # 天気予報の日付範囲（翌月全日）と 12 区分の直積を期待セルとする（要件 9.4, 10.3）。
    expected_dates = {row[0] for row in forecast[1:]}
    expected_labels = set(TIMESLOTS)

    seen = set()
    staff_seen = set()
    # staff_id -> 希望日（available=1 の枠を 1 つ以上持つ日付）の集合。
    desired_days = collections.defaultdict(set)

    for row in data:
        if len(row) != len(SHIFT_HEADER):
            raise ValueError(
                "希望シフトの列数が {} 列ではありません（要件 9.1）: {!r}".format(
                    len(SHIFT_HEADER), row
                )
            )
        staff, staff_type, date_str, timeslot, available = row

        # (a) staff_id の存在と staff_type の種別整合（要件 9.2）
        if staff not in STAFF_TYPE:
            raise ValueError(
                "希望シフトに未知の staff_id が含まれます（要件 9.2）: {}".format(staff)
            )
        if staff_type != STAFF_TYPE[staff]:
            raise ValueError(
                "希望シフトの staff_type が staff_id の種別と整合しません（要件 9.2）: "
                "{} -> {}（期待 {}）".format(staff, staff_type, STAFF_TYPE[staff])
            )
        staff_seen.add(staff)

        # (b) available は 0/1 のみ（要件 9.3）
        if available not in (0, 1):
            raise ValueError(
                "available が 0/1 ではありません（要件 9.3）: {!r}".format(available)
            )

        # (d) 重複・範囲外の検査（要件 9.4, 10.3）
        key = (staff, date_str, timeslot)
        if key in seen:
            raise ValueError("希望シフトに重複レコードがあります（要件 9.4）: {}".format(key))
        seen.add(key)
        if date_str not in expected_dates or timeslot not in expected_labels:
            raise ValueError(
                "希望シフトが天気予報の範囲外の枠を含みます（要件 9.4, 10.3）: "
                "{}@{}".format(date_str, timeslot)
            )

        # (c) 種別の許可 slot 外は常に available=0（種別時間帯整合 — 要件 9.5）
        slot = LABEL_TO_SLOT[timeslot]
        if slot not in ALLOWED_SLOTS[staff_type] and available != 0:
            raise ValueError(
                "種別の許可 slot 外に available=1 があります（要件 9.5）: "
                "{}（{}）@{}".format(staff, staff_type, timeslot)
            )

        # 希望日（available=1 の枠を持つ日）の集計（要件 9.6, 9.7 の判定に用いる）。
        if available == 1:
            desired_days[staff].add(date_str)

    # (a) 識別子の網羅と一意性（要件 9.2）
    if staff_seen != set(STAFF_IDS):
        raise ValueError(
            "希望シフトの staff_id が P01〜P07・A01〜A07・F01〜F06 の 20 名と一致しません"
            "（要件 9.2）: {}".format(sorted(staff_seen))
        )

    # (d) (staff, date, timeslot) が直積に一致（範囲外・欠落なし — 要件 9.4, 10.3）
    expected_cells = len(STAFF_IDS) * len(expected_dates) * len(expected_labels)
    if len(seen) != expected_cells:
        raise ValueError(
            "希望シフトが全日 × 12 区分 × 20 名の直積に一致しません（要件 9.4, 10.3）: "
            "期待 {} 行, 実際 {} 行".format(expected_cells, len(seen))
        )

    # (e) 各スタッフが 1 日以上の希望日を持つ（要件 9.6）
    no_desired = [sid for sid in STAFF_IDS if not desired_days[sid]]
    if no_desired:
        raise ValueError(
            "希望日（available=1 の枠を持つ日）が 1 日もないスタッフがあります"
            "（要件 9.6）: {}".format(no_desired)
        )

    # (e) part/arbeit の実行可能性 希望日数 ≥ minDays かつ minDays ≤ 80（要件 9.7, 9.8）
    infeasible = []
    for sid in STAFF_IDS:
        stype = STAFF_TYPE[sid]
        if stype not in CAPPED_TYPES:
            continue
        desired_count = len(desired_days[sid])
        min_days = math.ceil(0.5 * desired_count)
        if not (desired_count >= min_days and min_days <= MONTHLY_HOUR_CAP):
            infeasible.append((sid, stype, desired_count, min_days))

    if infeasible:
        detail = ", ".join(
            "{}（{}, 希望日数 {} 日, minDays {} 日）".format(sid, stype, dc, md)
            for sid, stype, dc, md in infeasible
        )
        raise ValueError(
            "50% ルールと 80h 上限を同時に満たせない実行不能なスタッフがあります"
            "（要件 9.7, 9.8）: " + detail
        )


# ---------------------------------------------------------------------------
# エンドツーエンド生成（4 CSV の決定的出力）
# ---------------------------------------------------------------------------


def generate_all(
    base_date=None,
    seed=SEED,
    data_dir=None,
    training_days=TRAINING_DAYS,
    forecast_path=None,
):
    """学習データ・平均単価・希望シフトの 3 CSV を決定的に生成・検証して書き出す。

    学習データは ``base_date`` を末日とする連続 ``training_days`` 日（既定 35 日、
    既定運用では 2025-02-09〜2025-03-15）を対象とする。**予測・シフト対象期間の天気
    予報はユーザー提供の正本 ``weather_forecast2.csv``（14 日、2025-03-16〜2025-03-29）
    を読み込むのみで再生成しない**（要件 8.6, 10.3）。その 14 日ぶんの天気予報を
    :func:`generate_shift` に渡して希望シフト（20 名 × 14 日 × 12 区分 = 3360 行）を
    生成する。各 CSV は :func:`write_csv_atomic` で原子的に書き出し、書き出し前に生成後
    不変条件（週末約 2 倍・週間変動 ±15%・値域・日付連続性・種別の時間帯整合・各
    part/arbeit の 50%+80h 実行可能性など）を検証する。いずれかの検証に違反した場合は
    本ファイルを残さず例外を送出する（要件 6.10 / 7.5 / 9.7, 9.8）。

    Args:
        base_date: 基準日（学習期間の末日）。``None`` のとき実行日（システム日付）を
            用いる。``datetime.date`` / ``datetime.datetime`` / ISO 文字列も受け付ける。
        seed: 乱数シード（既定 ``SEED``）。同一入力は常に同一出力を返す。
        data_dir: 出力先ディレクトリ（既定 :data:`DEFAULT_DATA_DIR`）。
        training_days: 学習データの連続日数（既定 :data:`TRAINING_DAYS`、30 以上）。
        forecast_path: 天気予報の正本 CSV のパス。``None`` のとき
            ``<DEFAULT_DATA_DIR>/weather_forecast2.csv`` を読む。

    Returns:
        データセット名 -> 出力ファイルパス の ``dict``（生成した 3 CSV）。

    Raises:
        ValueError / RuntimeError: 生成データまたは正本天気予報が不変条件を満たさない場合。
        OSError: 天気予報の正本ファイルの読み込みに失敗した場合（要件 8.7）。
    """
    base = datetime.date.today() if base_date is None else _as_date(base_date)
    out_dir = DEFAULT_DATA_DIR if data_dir is None else data_dir
    fc_path = (
        os.path.join(DEFAULT_DATA_DIR, WEATHER_FORECAST2_FILE)
        if forecast_path is None
        else forecast_path
    )

    # 学習データは基準日を末日とする連続 training_days 日（予測対象の手前の履歴）。
    training_start = base - datetime.timedelta(days=training_days - 1)

    training_rows = generate_training(training_start, days=training_days, seed=seed)
    price_rows = generate_price_table()
    # 予測・シフト対象 14 日の天気予報は正本 weather_forecast2.csv を読む（再生成しない）。
    forecast_rows = read_forecast(fc_path)
    shift_rows = generate_shift(forecast_rows, seed=seed)

    datasets = [
        (TRAIN_CUSTOMERS_FILE, training_rows, _validate_training_rows),
        (PRICE_TABLE_FILE, price_rows, _validate_price_table_rows),
        (
            SHIFT_AVAILABILITY_FILE,
            shift_rows,
            lambda rows: _validate_shift_rows(rows, forecast_rows),
        ),
    ]

    written = {}
    for filename, rows, validator in datasets:
        path = os.path.join(out_dir, filename)
        write_csv_atomic(path, rows, validate=validator)
        written[filename] = path
    return written


def _parse_args(argv):
    """コマンドライン引数を解釈する（基準日・シード・出力先・学習日数・固定基準日）。"""
    parser = argparse.ArgumentParser(
        description=(
            "SPSS Modeler × CPLEX シフト表記事のサンプルデータ（学習データ・平均単価・"
            "希望シフトの 3 CSV）を生成する。天気予報は正本 weather_forecast2.csv を読む。"
        )
    )
    parser.add_argument(
        "--base-date",
        dest="base_date",
        default=None,
        help=(
            "基準日（YYYY-MM-DD、学習期間の末日）。既定は実行日。希望シフトの対象は"
            "正本 weather_forecast2.csv の 14 日（2025-03-16〜2025-03-29）。"
        ),
    )
    parser.add_argument(
        "--forecast",
        dest="forecast_path",
        default=None,
        help=(
            "天気予報の正本 CSV パス（既定 {}）。読み込み専用で再生成しない。".format(
                os.path.join(DEFAULT_DATA_DIR, WEATHER_FORECAST2_FILE)
            )
        ),
    )
    parser.add_argument(
        "--fixed",
        action="store_true",
        help="記事掲載サンプル用の固定基準日（{}）を用いる。".format(
            FIXED_BASE_DATE.isoformat()
        ),
    )
    parser.add_argument(
        "--seed", type=int, default=SEED, help="乱数シード（既定 {}）。".format(SEED)
    )
    parser.add_argument(
        "--out",
        dest="data_dir",
        default=DEFAULT_DATA_DIR,
        help="出力先ディレクトリ（既定 {}）。".format(DEFAULT_DATA_DIR),
    )
    parser.add_argument(
        "--days",
        type=int,
        default=TRAINING_DAYS,
        help="学習データの連続日数（既定 {}、30 以上）。".format(TRAINING_DAYS),
    )
    return parser.parse_args(argv)


def main(argv=None):
    """CLI エントリポイント。3 CSV を生成し、成功時は概要、失敗時はエラーを表示する。

    ``--fixed`` 指定時は :data:`FIXED_BASE_DATE` を基準日（学習期間の末日）に用いる。
    予測・シフト対象の 14 日（2025-03-16〜2025-03-29）の天気予報は正本
    ``weather_forecast2.csv`` を読み込むのみで再生成しない。生成に失敗した場合
    （不変条件違反・書き込み例外・正本読み込み失敗）はエラーを標準エラー出力へ表示し、
    不完全な出力を残さずに終了コード 1 を返す（要件 6.10 / 7.5 / 8.6, 8.7 / 9.6）。

    Returns:
        終了コード（成功 0 / 失敗 1）。
    """
    args = _parse_args(argv)
    base_date = FIXED_BASE_DATE if args.fixed else args.base_date

    try:
        written = generate_all(
            base_date=base_date,
            seed=args.seed,
            data_dir=args.data_dir,
            training_days=args.days,
            forecast_path=args.forecast_path,
        )
    except Exception as exc:  # noqa: BLE001 — CLI の失敗表示にまとめる
        print("エラー: データ生成に失敗しました: {}".format(exc), file=sys.stderr)
        return 1

    resolved_base = (
        datetime.date.today() if base_date is None else _as_date(base_date)
    )
    fc_path = (
        os.path.join(DEFAULT_DATA_DIR, WEATHER_FORECAST2_FILE)
        if args.forecast_path is None
        else args.forecast_path
    )
    print(
        "データ生成に成功しました（基準日 {} / 予測・シフト対象は正本 {} の 14 日 / "
        "シード {}）:".format(
            resolved_base.isoformat(), os.path.basename(fc_path), args.seed
        )
    )
    for filename in (
        TRAIN_CUSTOMERS_FILE,
        PRICE_TABLE_FILE,
        SHIFT_AVAILABILITY_FILE,
    ):
        print("  - {}".format(written[filename]))
    print("  - {}（正本・読み込みのみ／再生成なし）".format(fc_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
