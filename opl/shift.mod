// shift.mod — CPLEX シフト最適化モデル（UTF-8 BOMなしで保存）
//            — 14 日全体・売上最大化
//
// 設計方針（14 日全体で解く）:
//   80 時間上限・50% ルールは 14 日全体（2025-03-16〜2025-03-29）にまたがる制約で
//   あるため、14 日全体を 1 つの問題として定式化する。CPLEX Community 版は
//   変数・制約の上限（1000）があり実規模（20 名 × 14 日 × 12 区分 = 3360 候補）は
//   上限を超えるため、本 .mod は full CPLEX 前提の定式化の提示とし、oplrun 検証は
//   縮約インスタンス（shift_data.dat、14 日範囲内の 2 日分）での単体求解確認に用いる。

// ---- 入力タプル -------------------------------------------------------------
// スタッフ基本情報：種別と 50% ルールの出勤日数下限、80h 上限の有無。
tuple StaffInfo {
  string id;        // スタッフID（"P01".."F06"）
  string stype;     // 種別 "part" / "arbeit" / "freeter"
  int    minDays;   // 50% ルールの出勤日数下限 = ceil(0.5 × 希望日数)。freeter は 0
  int    capped;    // 14 日間 80h 上限の対象なら 1、対象外(freeter)なら 0
}
// 割り当て候補：種別の許可 slot かつ希望 available=1 の枠のみを供給する。
tuple Cand {
  string staff;     // スタッフID
  string date;      // 日付 "YYYY-MM-DD"
  int    slot;      // 時間帯 1..12
}
// 需要：各日・各時間帯の予測来客者数と平均単価。
tuple Demand {
  string date;      // 日付
  int    slot;      // 時間帯 1..12
  int    predicted; // 予測来客者数（0 以上）
  int    price;     // 平均単価（円, 正）
}

{StaffInfo} Staffs  = ...;   // Modeler から注入（oplrun 検証時は .dat）
{Cand}      Cands   = ...;   // 許可 slot かつ available=1 の枠のみを含む
{Demand}    Demands = ...;

int   Capacity = 10;         // 処理能力（人／人・時間）
float Eps      = 0.01;       // tie-break 用の微小重み（下記 目的関数 参照）

// ---- 名前付き集合 -----------------------------------------------------------
// forall の範囲にインライン集合を直書きせず、先に名前付き集合を宣言する。
{string} StaffIds = { s.id   | s in Staffs };   // スタッフID集合
{string} Days     = { d.date | d in Demands };  // 日付集合（14 日全体）
{int}    Slots    = { d.slot | d in Demands };  // 時間帯集合（1..12）

// 各スタッフの日付集合（割り当て候補が存在する (staff,date) の組の日付）。
{string} DaysOf[sid in StaffIds] = { c.date | c in Cands : c.staff == sid };

// 出勤日変数 y の添字集合：候補が存在する (staff, date) の組だけを含む疎な集合。
// dvar の添字にデータ依存の可変集合（DaysOf[s.id]）を直接書くことはできない
// （「generic array の可変添字は不可」）。そこで (staff, date) のタプル集合を
// 先に宣言し、y をこの集合で添字付けする。
tuple StaffDay { string staff; string date; }
{StaffDay} StaffDays = { <s.id, dt> | s in Staffs, dt in DaysOf[s.id] };

// ---- 決定変数 ---------------------------------------------------------------
// boolean ではなく int ... in 0..1 で宣言する（割り当て 0/1）。
dvar int    x[c in Cands] in 0..1;              // 割り当て 0/1（許可 slot・希望枠のみ）
dvar float+ served[d in Demands];               // 捌ける来客者数（>= 0, 連続。最適で整数）
dvar int    y[StaffDays] in 0..1;               // その日 1 区分以上なら 1（候補のある組のみ）

// ---- 目的関数 ---------------------------------------------------------------
// 第1目的：売上最大化（Σ served × 平均単価）。
// tie-break：延べ割り当て人数の最小化（微小重み -Eps）。
//   Eps の根拠：売上 1 単位の増分は最小でも最小単価（>=600円）であるのに対し、
//   労働項の最大値は Eps × 全候補数（<= 20×14×12 = 3360）。Eps=0.01 なら
//   0.01 × 3360 = 33.6 < 600 となり、労働最小化が売上を 1 円でも犠牲にしない。
maximize
  sum(d in Demands) served[d] * d.price
  - Eps * sum(c in Cands) x[c];

// ---- 制約 -------------------------------------------------------------------
subject to {
  // served の定義（2 条件）：予測以下、かつ 割当人数 × 処理能力 以下。
  //   目的が売上最大化なので最適解では served[d] = min(predicted, assigned×cap)。
  forall(d in Demands)
    ctServedDemand: served[d] <= d.predicted;
  forall(d in Demands)
    ctServedCap: served[d]
      <= Capacity * sum(c in Cands : c.date == d.date && c.slot == d.slot) x[c];

  // 出勤日リンク：同日に 1 区分でも割り当てたら y=1、割り当て 0 なら y=0。
  // 可変サイズ次元（DaysOf[s.id]）上ではラベル付き制約を作れないため、平坦な
  // 集合（Cands / StaffDays）を添字にする。各候補 c の (c.staff, c.date) は
  // 構成上 StaffDays に含まれる。
  forall(c in Cands)
    ctLinkUp: x[c] <= y[<c.staff, c.date>];
  forall(sd in StaffDays)
    ctLinkDown: y[sd]
      <= sum(c in Cands : c.staff == sd.staff && c.date == sd.date) x[c];

  // 50% ルール（part/arbeit のみ、minDays>0）：出勤日数 >= ceil(0.5 × 希望日数)。
  forall(s in Staffs : s.minDays > 0)
    ctFifty: sum(dt in DaysOf[s.id]) y[<s.id, dt>] >= s.minDays;

  // 14 日間の 80 時間上限（part/arbeit のみ、capped==1。1 区分 = 1 時間）。
  forall(s in Staffs : s.capped == 1)
    ctHours: sum(c in Cands : c.staff == s.id) x[c] <= 80;

  // 時間帯制約（要件 5.6）と希望シフト制約（要件 5.7）は、「種別の許可 slot かつ
  // 希望 available=1 の枠だけを Cands に供給する」ことで表現する。範囲外・勤務不可
  // の枠には変数 x 自体が存在しないため、x=0 固定と等価になる。
}
