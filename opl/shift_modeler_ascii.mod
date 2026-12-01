// shift_modeler_ascii.mod -- ASCII-only copy of shift_modeler.mod for the SPSS Modeler CPLEX node
// Same tuples, objective and constraints. Comments removed (non-ASCII text).

tuple StaffInfo {
  string id;
  string stype;
  int    minDays;
  int    capped;
}
tuple Demand {
  string date;
  int    slot;
  int    predicted;
  int    price;
}
tuple Cand {
  string staff;
  string stype;
  string date;
  int    slot;
  int    predicted;
  int    price;
  int    minDays;
  int    capped;
}

{Cand}      Cands   = ...;
{StaffInfo} Staffs  = { <c.staff, c.stype, c.minDays, c.capped> | c in Cands };
{Demand}    Demands = { <c.date, c.slot, c.predicted, c.price>  | c in Cands };

int   Capacity = 10;
float Eps      = 0.01;
{string} StaffIds = { s.id   | s in Staffs };
{string} Days     = { d.date | d in Demands };
{int}    Slots    = { d.slot | d in Demands };

{string} DaysOf[sid in StaffIds] = { c.date | c in Cands : c.staff == sid };

tuple StaffDay { string staff; string date; }
{StaffDay} StaffDays = { <s.id, dt> | s in Staffs, dt in DaysOf[s.id] };

dvar int    x[c in Cands] in 0..1;
dvar float+ served[d in Demands];
dvar int    y[StaffDays] in 0..1;

maximize
  sum(d in Demands) served[d] * d.price
  - Eps * sum(c in Cands) x[c];

subject to {
  forall(d in Demands)
    ctServedDemand: served[d] <= d.predicted;
  forall(d in Demands)
    ctServedCap: served[d]
      <= Capacity * sum(c in Cands : c.date == d.date && c.slot == d.slot) x[c];

  forall(c in Cands)
    ctLinkUp: x[c] <= y[<c.staff, c.date>];
  forall(sd in StaffDays)
    ctLinkDown: y[sd]
      <= sum(c in Cands : c.staff == sd.staff && c.date == sd.date) x[c];

  forall(s in Staffs : s.minDays > 0)
    ctFifty: sum(dt in DaysOf[s.id]) y[<s.id, dt>] >= s.minDays;

  forall(s in Staffs : s.capped == 1)
    ctHours: sum(c in Cands : c.staff == s.id) x[c] <= 80;

}
