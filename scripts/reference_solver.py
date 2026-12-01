#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SPSS Modeler × CPLEX シフト表記事 — 14 日全体参照ソルバ（売上最大化）。

``opl/shift.mod`` の制約・目的（売上最大化）を Python 標準ライブラリのみで再現し、
予測対象 14 日（2025-03-16〜2025-03-29）全体を 1 問題として決定的に解く。
厳密最適ではなく、次をすべて満たす実行可能解を貪欲法で構成する（design.md C3, C6）。

* 時間帯制約: スタッフは ``ALLOWED_SLOTS[種別]`` の slot にのみ入る。
* 希望枠限定: ``available=1`` の枠にのみ入る。
* 80h 上限: part/arbeit（``CAPPED_TYPES``）の月間割り当て枠数 ≤ ``MONTHLY_HOUR_CAP``。
* 50% ルール: part/arbeit の出勤日数 ≥ ``ceil(0.5 × 希望日数)``。
* served 定義: ``served = min(predicted, assigned × CAPACITY)``（予測は小数のまま）。
* 理論売上 ≥ シフト売上（円への丸めは集計時に 1 回だけ、0.5 は切り上げ）。

予測来客者数の正本は ``spss/timeseries-forecast.csv`` の ``$TS-customers``
（``$FutureFlag=1`` の 168 行）。``customers()`` による近似は CSV が無い環境での
フォールバックに限り、使用時は標準出力に警告を出す（記事の数値には使わない）。

対応要件: 5.1, 5.3〜5.12, 5.14, 10.4〜10.10, 10.12
"""

import csv
import io
import math
import os
import sys
from collections import defaultdict

try:  # scripts/ 直下から実行する場合
    import generate_data as _gd
except ImportError:  # パッケージ経由
    from scripts import generate_data as _gd  # type: ignore[no-redef]

ALLOWED_SLOTS = _gd.ALLOWED_SLOTS
AVG_PRICE = _gd.AVG_PRICE
CAPACITY = _gd.CAPACITY
CAPPED_TYPES = _gd.CAPPED_TYPES
LABEL_TO_SLOT = _gd.LABEL_TO_SLOT
MONTHLY_HOUR_CAP = _gd.MONTHLY_HOUR_CAP
SLOT_TO_LABEL = _gd.SLOT_TO_LABEL
SLOTS = _gd.SLOTS
STAFF_IDS = _gd.STAFF_IDS
STAFF_TYPE = _gd.STAFF_TYPE
served_of = _gd.served_of

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_FORECAST_PATH = os.path.join(_REPO_ROOT, "spss", "timeseries-forecast.csv")
DEFAULT_SHIFT_PATH = os.path.join(_REPO_ROOT, "data", "shift_availability.csv")
DEFAULT_PRICE_PATH = os.path.join(_REPO_ROOT, "data", "price_table.csv")
DEFAULT_WEATHER_PATH = os.path.join(_REPO_ROOT, "data", _gd.WEATHER_FORECAST2_FILE)

#: 予測対象の日数・総行数（要件 5.1）。
FORECAST_DAYS = 14
FORECAST_ROWS = FORECAST_DAYS * len(SLOTS)

_STAFF_ORDER = {sid: i for i, sid in enumerate(STAFF_IDS)}


def _staff_key(sid):
    return (_STAFF_ORDER.get(sid, len(STAFF_IDS)), str(sid))


def round_yen(x):
    """円単位へ四捨五入する（0.5 は切り上げ）。集計時に 1 回だけ使う。"""
    return int(math.floor(x + 0.5))


# ---------------------------------------------------------------------------
# 予測の読み込み（C6 load_forecast）
# ---------------------------------------------------------------------------


def _decode(raw):
    """UTF-8-SIG（BOM あり）→ UTF-8 厳密 → CP932 の順で復号する。"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp932")


def load_forecast(path):
    """``timeseries-forecast.csv`` から予測来客者数を読む。

    ``$FutureFlag=1`` の行だけを採用し、``YMDH`` から ``date``（YYYY-MM-DD）と
    ``slot = 時 − 9``（10 時→1、21 時→12）を導出する。列は ASCII 名
    ``YMDH`` / ``$FutureFlag`` / ``$TS-customers`` をヘッダから解決し、見つからなければ
    位置 0・1・5 を用いる。

    Returns:
        ``{(date, slot): float}``（168 要素）。

    Raises:
        ValueError: 168 行・14 日・各日 12 区分が揃わない、または値が空・負・数値でない
            場合。メッセージに不足・不正セルを列挙する。
    """
    with open(path, "rb") as f:
        text = _decode(f.read())
    rows = [r for r in csv.reader(io.StringIO(text, newline="")) if r]
    if not rows:
        raise ValueError("予測 CSV が空です: {}".format(path))

    header = [h.strip() for h in rows[0]]

    def col(name, default):
        return header.index(name) if name in header else default

    i_ymdh = col("YMDH", 0)
    i_flag = col("$FutureFlag", 1)
    i_val = col("$TS-customers", 5)

    demand = {}
    problems = []
    for r in rows[1:]:
        if len(r) <= max(i_ymdh, i_flag, i_val):
            continue
        try:
            future = float(r[i_flag]) == 1
        except ValueError:
            continue
        if not future:
            continue
        ymdh = r[i_ymdh].strip()
        try:
            date, clock = ymdh.split(" ")
            slot = int(clock.split(":")[0]) - 9
        except ValueError:
            problems.append("YMDH 解釈不能: {!r}".format(ymdh))
            continue
        if slot not in SLOT_TO_LABEL:
            problems.append("営業時間外の時刻: {}".format(ymdh))
            continue
        key = (date, slot)
        raw = r[i_val].strip()
        if key in demand:
            problems.append("重複 {}".format(key))
            continue
        if raw == "":
            problems.append("空 {}".format(key))
            demand[key] = None
            continue
        try:
            v = float(raw)
        except ValueError:
            problems.append("非数値 {} = {!r}".format(key, raw))
            demand[key] = None
            continue
        if not math.isfinite(v) or v < 0:
            problems.append("負または非有限 {} = {!r}".format(key, raw))
            demand[key] = None
            continue
        demand[key] = v

    dates = sorted({d for d, _ in demand})
    if len(dates) != FORECAST_DAYS:
        problems.append("日数が {} 日（期待 {} 日）: {}".format(len(dates), FORECAST_DAYS, dates))
    missing = [(d, s) for d in dates for s in SLOTS if (d, s) not in demand]
    if missing:
        problems.append("不足セル: {}".format(missing))
    if len(demand) != FORECAST_ROWS and not missing:
        problems.append("行数が {}（期待 {}）".format(len(demand), FORECAST_ROWS))
    if problems:
        raise ValueError("予測 CSV の検証に失敗しました（{}）: {}".format(path, "; ".join(problems)))
    return dict(demand)


def fallback_forecast(weather_path=DEFAULT_WEATHER_PATH):
    """CSV が無い環境向けのフォールバック。``customers()`` による近似を返す。

    使用時は警告を標準出力に表示する。記事の数値には使わない。
    """
    print("警告: spss/timeseries-forecast.csv が無いため customers() 近似を使用します"
          "（記事の数値には使わないでください）")
    out = {}
    for row in _gd.read_forecast(weather_path)[1:]:
        date, daytype, weather = row
        for s in SLOTS:
            out[(date, s)] = float(_gd.customers(_gd.BASE, s, weather, daytype, 1.0))
    return out


def load_demand(path=DEFAULT_FORECAST_PATH):
    """予測 CSV があれば :func:`load_forecast`、無ければフォールバックを返す。"""
    if os.path.exists(path):
        return load_forecast(path)
    return fallback_forecast()


# ---------------------------------------------------------------------------
# 入力の読み込み補助
# ---------------------------------------------------------------------------


def load_availability(path=DEFAULT_SHIFT_PATH):
    """希望シフト CSV を ``[(staff_id, date, slot, available)]`` として返す。"""
    out = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            out.append((r["staff_id"], r["date"], LABEL_TO_SLOT[r["timeslot"]],
                        int(r["available"])))
    return out


def load_prices(path=DEFAULT_PRICE_PATH):
    """単価 CSV を ``{slot: price}`` として返す。"""
    out = {}
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            out[LABEL_TO_SLOT[r["timeslot"]]] = int(r["avg_price"])
    return out


# ---------------------------------------------------------------------------
# 結果オブジェクト
# ---------------------------------------------------------------------------


class ScheduleResult:
    """14 日全体の求解結果。"""

    def __init__(self, assignment, predicted, price, staff_info, desired_days,
                 min_days, infeasible):
        #: {(date, slot): [staff_id, ...]}（STAFF_IDS 順）
        self._assignment = {k: sorted(v, key=_staff_key) for k, v in assignment.items()}
        self._predicted = dict(predicted)
        self._price = dict(price)
        self._staff_info = dict(staff_info)
        self._desired_days = dict(desired_days)
        self._min_days = dict(min_days)
        self._infeasible = list(infeasible)

    def shift_table(self):
        """``{(date, slot): [staff_id, ...]}``。全セルを含む（無人は空リスト）。"""
        return {k: list(self._assignment.get(k, [])) for k in sorted(self._predicted)}

    def served(self, date, slot):
        """``min(predicted, assigned × CAPACITY)``（小数のまま）。"""
        n = len(self._assignment.get((date, slot), []))
        return served_of(self._predicted[(date, slot)], n, CAPACITY)

    def worked_days(self, staff_id):
        return len({d for (d, _s), v in self._assignment.items() if staff_id in v})

    def worked_slots(self, staff_id):
        return sum(1 for v in self._assignment.values() if staff_id in v)

    def ratio_table(self):
        """``{staff_id: (種別, 希望日数, 出勤日数, 比率)}``（比率=出勤/希望、希望 0 は 0.0）。"""
        out = {}
        for sid in sorted(self._staff_info, key=_staff_key):
            desired = self._desired_days.get(sid, 0)
            worked = self.worked_days(sid)
            out[sid] = (self._staff_info[sid], desired, worked,
                        worked / desired if desired else 0.0)
        return out

    def theoretical_revenue(self):
        """理論売上 ``Σ predicted × price``（円、集計時に 1 回丸め）。"""
        return round_yen(sum(p * self._price[s] for (_d, s), p in self._predicted.items()))

    def shift_revenue(self):
        """シフト売上 ``Σ served × price``（円、集計時に 1 回丸め）。"""
        return round_yen(sum(self.served(d, s) * self._price[s]
                             for (d, s) in self._predicted))

    def opportunity_loss(self):
        """機会損失 = 丸め後の理論売上 − 丸め後のシフト売上。"""
        return self.theoretical_revenue() - self.shift_revenue()

    def infeasible_staff(self):
        """50%/80h を満たせないスタッフ ``[(staff_id, 理由)]``。"""
        return list(self._infeasible)

    def min_days(self, staff_id):
        return self._min_days.get(staff_id, 0)


# ---------------------------------------------------------------------------
# ソルバ本体（C6 手順 1〜5）
# ---------------------------------------------------------------------------


def solve_schedule(availability, demand, staff_info=None):
    """14 日全体を 1 問題として解く。

    Args:
        availability: ``(staff_id, date, slot, available)`` の反復可能。``slot`` は
            int（1..12）。``available`` は 0/1。
        demand: ``(predicted, price)`` ではなく 2 要素を束ねた辞書
            ``{"predicted": {(date, slot): float}, "price": {slot: int}}``。
        staff_info: ``{staff_id: 種別}``。省略時は ``STAFF_TYPE``。

    Returns:
        :class:`ScheduleResult`。決定的（同点は STAFF_IDS 順・(date, slot) 昇順）。
    """
    predicted = demand["predicted"]
    price = demand["price"]
    staff_info = dict(STAFF_TYPE if staff_info is None else staff_info)

    # 1) 前処理: 許可 slot かつ available=1 の候補
    cand = defaultdict(list)          # (date, slot) -> [staff_id]
    desired = defaultdict(set)        # staff -> 希望日
    avail_slots = defaultdict(lambda: defaultdict(list))  # staff -> date -> [slot]
    for sid, date, slot, av in availability:
        if int(av) != 1 or sid not in staff_info:
            continue
        if slot not in ALLOWED_SLOTS[staff_info[sid]] or (date, slot) not in predicted:
            continue
        cand[(date, slot)].append(sid)
        desired[sid].add(date)
        avail_slots[sid][date].append(slot)
    for k in cand:
        cand[k] = sorted(set(cand[k]), key=_staff_key)
    for sid in avail_slots:
        for d in avail_slots[sid]:
            avail_slots[sid][d] = sorted(set(avail_slots[sid][d]))

    desired_days = {sid: len(desired[sid]) for sid in staff_info}
    min_days = {sid: (math.ceil(0.5 * desired_days[sid])
                      if staff_info[sid] in CAPPED_TYPES else 0) for sid in staff_info}
    remain = {sid: (MONTHLY_HOUR_CAP if staff_info[sid] in CAPPED_TYPES else None)
              for sid in staff_info}

    assignment = defaultdict(list)

    def can_take(sid):
        return remain[sid] is None or remain[sid] > 0

    def take(sid, date, slot):
        assignment[(date, slot)].append(sid)
        if remain[sid] is not None:
            remain[sid] -= 1

    # 2) 限界売上の降順に貪欲割り当て
    entries = []
    for (date, slot), staff in cand.items():
        p = predicted[(date, slot)]
        for k in range(1, len(staff) + 1):
            gain = (min(p, k * CAPACITY) - min(p, (k - 1) * CAPACITY)) * price[slot]
            if gain <= 0:
                break
            entries.append((-gain, date, slot, k))
    entries.sort()
    for _neg, date, slot, _k in entries:
        taken = assignment[(date, slot)]
        # 上限なし種別（フリーター）を先に使い、part/arbeit の残労働を温存する
        pool = [s for s in cand[(date, slot)] if s not in taken and can_take(s)]
        if not pool:
            continue
        pool.sort(key=lambda s: (staff_info[s] in CAPPED_TYPES, _staff_key(s)))
        take(pool[0], date, slot)

    # 3) 50% ルール補正
    def worked(sid):
        return {d for (d, _s), v in assignment.items() if sid in v}

    infeasible = []
    for sid in sorted(staff_info, key=_staff_key):
        if staff_info[sid] not in CAPPED_TYPES:
            continue
        w = worked(sid)
        for date in sorted(desired[sid]):
            if len(w) >= min_days[sid]:
                break
            if date in w or not can_take(sid):
                continue
            slot = next((s for s in avail_slots[sid][date] if sid not in assignment[(date, s)]),
                        None)
            if slot is None:
                continue
            take(sid, date, slot)
            w.add(date)
        if len(w) < min_days[sid]:
            infeasible.append((sid, "出勤日数 {} < minDays {}".format(len(w), min_days[sid])))
        if MONTHLY_HOUR_CAP - (remain[sid] or 0) > MONTHLY_HOUR_CAP:
            infeasible.append((sid, "80h 超過"))  # 防御的（到達しない）

    return ScheduleResult(
        {k: v for k, v in assignment.items() if v},
        predicted, price, staff_info, desired_days, min_days, infeasible,
    )


def solve_from_files(forecast_path=DEFAULT_FORECAST_PATH, shift_path=DEFAULT_SHIFT_PATH,
                     price_path=DEFAULT_PRICE_PATH):
    """実データ（予測 CSV・希望シフト・単価）を読んで 14 日全体を解く。"""
    predicted = load_demand(forecast_path)
    result = solve_schedule(
        load_availability(shift_path),
        {"predicted": predicted, "price": load_prices(price_path)},
        STAFF_TYPE,
    )
    return result


# ---------------------------------------------------------------------------
# 検証・Markdown 出力
# ---------------------------------------------------------------------------


def check_constraints(result, availability):
    """全制約の充足を検査し ``{名前: bool}`` を返す。"""
    avail = {(s, d, sl): a for s, d, sl, a in availability}
    table = result.shift_table()
    slot_ok = avail_ok = dup_ok = True
    for (d, sl), staff in table.items():
        if len(set(staff)) != len(staff):
            dup_ok = False
        for s in staff:
            if sl not in ALLOWED_SLOTS[STAFF_TYPE[s]]:
                slot_ok = False
            if avail.get((s, d, sl), 0) != 1:
                avail_ok = False
    cap_ok = all(result.worked_slots(s) <= MONTHLY_HOUR_CAP
                 for s in STAFF_IDS if STAFF_TYPE[s] in CAPPED_TYPES)
    rule_ok = all(result.worked_days(s) >= result.min_days(s)
                  for s in STAFF_IDS if STAFF_TYPE[s] in CAPPED_TYPES)
    served_ok = all(
        abs(result.served(d, sl) - min(result._predicted[(d, sl)], len(staff) * CAPACITY)) < 1e-9
        for (d, sl), staff in table.items())
    theory_ok = result.theoretical_revenue() >= result.shift_revenue()
    day_served = defaultdict(float)
    for (d, sl) in table:
        day_served[d] += result.served(d, sl)
    import datetime
    wk = [v for d, v in day_served.items() if datetime.date.fromisoformat(d).weekday() < 5]
    we = [v for d, v in day_served.items() if datetime.date.fromisoformat(d).weekday() >= 5]
    weekend_ok = bool(wk and we and max(we) > max(wk))
    return {
        "時間帯制約": slot_ok, "希望枠限定": avail_ok, "同一枠の重複なし": dup_ok,
        "80h上限": cap_ok, "50%ルール": rule_ok, "served定義": served_ok,
        "理論>=シフト": theory_ok, "週末served>全平日": weekend_ok,
        "実行不能スタッフなし": not result.infeasible_staff(),
    }


def shift_table_markdown(result, date):
    """表5: 代表日 ``date`` のシフト表（時間帯 × 割り当てスタッフ）を Markdown で返す。"""
    lines = ["| 時間帯 | 予測来客者数 | 割り当て | 人数 | served |",
             "| --- | ---: | --- | ---: | ---: |"]
    for s in SLOTS:
        staff = result.shift_table().get((date, s), [])
        lines.append("| {} | {:.1f} | {} | {} | {:.1f} |".format(
            SLOT_TO_LABEL[s], result._predicted[(date, s)],
            "、".join(staff) if staff else "（なし）", len(staff), result.served(date, s)))
    return "\n".join(lines)


def ratio_table_markdown(result):
    """表6: 出勤比率一覧を Markdown で返す。"""
    lines = ["| staff_id | 種別 | 希望日数 | 出勤日数 | 比率 |", "| --- | --- | ---: | ---: | ---: |"]
    for sid, (t, d, w, r) in result.ratio_table().items():
        lines.append("| {} | {} | {} | {} | {:.0%} |".format(sid, t, d, w, r))
    return "\n".join(lines)


def revenue_summary_markdown(result):
    """表7: 売上サマリ（円）を Markdown で返す。"""
    return "\n".join([
        "| 項目 | 金額（円） |", "| --- | ---: |",
        "| 理論上の売上金額 | {:,} |".format(result.theoretical_revenue()),
        "| シフトを組んだ売上金額 | {:,} |".format(result.shift_revenue()),
        "| 差（機会損失） | {:,} |".format(result.opportunity_loss()),
    ])


def representative_day(result):
    """代表日: served 合計が最大の日（同点は日付昇順の先頭）。"""
    tot = defaultdict(float)
    for (d, s) in result._predicted:
        tot[d] += result.served(d, s)
    return min(tot, key=lambda d: (-tot[d], d))


def main():
    result = solve_from_files()
    day = representative_day(result)
    print("## 表5 シフト表（{}）\n".format(day))
    print(shift_table_markdown(result, day))
    print("\n## 表6 出勤比率一覧\n")
    print(ratio_table_markdown(result))
    print("\n## 表7 売上サマリ\n")
    print(revenue_summary_markdown(result))
    checks = check_constraints(result, load_availability())
    print("\n## 制約チェック\n")
    for k, v in checks.items():
        print("- {}: {}".format(k, "OK" if v else "NG"))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
