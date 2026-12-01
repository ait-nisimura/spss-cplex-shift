// smoke_modeler.mod -- minimal model to check the Modeler CPLEX node wiring (ASCII only)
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
{Cand} Cands = ...;

dvar int x[c in Cands] in 0..1;

maximize
  sum(c in Cands) c.price * x[c];

subject to {
  forall(c in Cands)
    ctUpper: x[c] <= 1;
}