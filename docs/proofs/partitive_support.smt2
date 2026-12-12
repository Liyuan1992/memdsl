; The four cells partition any finite request multiset by support and deletion.
(set-logic QF_LIA)
(declare-const s Int)
(declare-const u Int)
(declare-const k Int)
(declare-const ds Int)
(declare-const du Int)
(assert (and (>= s 0) (>= u 0) (>= k 0) (<= k (+ s u))))
(define-fun legal ((a Int) (b Int)) Bool
 (and (<= 0 a) (<= a s) (<= 0 b) (<= b u) (= (+ a b) k)))
(define-fun worst () Int (ite (< s k) s k))
(push)
; For every n and every quota k, support greater than k survives every feasible deletion.
(assert (and (legal ds du) (> s k) (= (- s ds) 0)))
(check-sat)
(pop)
(push)
; The explicit worst-case choice min(s,k) supporting deletions is always feasible.
(assert (not (legal worst (- k worst))))
(check-sat)
(pop)
(push)
; For every s <= k, this witness removes every supporter: the threshold is necessary.
(assert (and (<= s k) (> (- s worst) 0)))
(check-sat)
(pop)
(push)
; Counterexample to counting distinct activity IDs when two required requests repeat one activity.
(assert (and (= s 2) (= u 0) (= k 1) (legal ds du) (not (> 1 k)) (> (- s ds) 0)))
(check-sat)
(pop)
(exit)
