; Run with: z3 docs/proofs/pagination.smt2
; Expected answers in order: sat, unsat, unsat, unsat, unsat, unsat, sat.
; Integer parameters are arbitrary. A satisfying negated obligation is a
; counterexample. This model assumes a monotone positive-prefix fit predicate
; in _wire.fitting_prefix: a tested length i fits exactly when i <= k.
; The caller handles the possibly smaller final page separately.
(set-logic QF_LIA)
(declare-const n Int)
(declare-const k Int)
(declare-const lo Int)
(declare-const hi Int)
(define-fun bounded () Bool (and (<= 0 k) (<= k n)))
(define-fun exp-inv () Bool
  (and bounded (<= 0 lo) (<= lo k) (< lo hi)))
(define-fun expand () Bool (and (< hi n) (<= hi k)))
(define-fun capped () Int (ite (< hi n) hi n))
(define-fun mid () Int (div (+ lo hi 1) 2))
(define-fun next-lo () Int (ite (<= mid k) mid lo))
(define-fun next-hi () Int (ite (<= mid k) hi (- mid 1)))

(echo "representative doubling step is reachable")
(push)
(assert (and exp-inv expand))
(check-sat)
(pop)

(echo "initial exponential bracket is valid at lo=0, hi=1")
(push)
(assert (and bounded (= lo 0) (= hi 1) (not exp-inv)))
(check-sat)
(pop)

(echo "doubling preserves the invariant and decreases n-lo")
(push)
(assert (and exp-inv expand))
(assert (not (and (<= 0 hi) (<= hi k) (< hi (* 2 hi))
                  (<= 0 (- n hi)) (< (- n hi) (- n lo)))))
(check-sat)
(pop)

(echo "leaving exponential search brackets the maximal prefix")
(push)
(assert (and exp-inv (not expand)))
(assert (not (and (<= lo k) (<= k capped) (<= capped n))))
(check-sat)
(pop)

(echo "bisection preserves the bracket and strictly decreases its width")
(push)
(assert (and bounded (<= 0 lo) (<= lo k) (<= k hi) (<= hi n) (< lo hi)))
(assert (not (and (<= 0 next-lo) (<= next-lo k) (<= k next-hi)
                  (<= next-hi n) (< (- next-hi next-lo) (- hi lo)))))
(check-sat)
(pop)

; At bisection exit lo = hi, so lo <= k <= hi implies lo = k.
; For a list page set total-edges=offset-edges=taken-edges=0.
(declare-const total-nodes Int)
(declare-const total-edges Int)
(declare-const offset-nodes Int)
(declare-const offset-edges Int)
(declare-const taken-nodes Int)
(declare-const taken-edges Int)
(define-fun rank-before () Int
  (+ (- total-nodes offset-nodes) (- total-edges offset-edges)))
(define-fun rank-after () Int
  (+ (- total-nodes (+ offset-nodes taken-nodes))
     (- total-edges (+ offset-edges taken-edges))))
(define-fun valid-slices () Bool
  (and (<= 0 offset-nodes) (<= 0 offset-edges)
       (<= 0 taken-nodes) (<= 0 taken-edges)
       (<= (+ offset-nodes taken-nodes) total-nodes)
       (<= (+ offset-edges taken-edges) total-edges)))

(echo "every nonempty page decreases the remaining work")
(push)
(assert (and valid-slices (> (+ taken-nodes taken-edges) 0)))
(assert (not (and (<= 0 rank-after) (< rank-after rank-before))))
(check-sat)
(pop)

(echo "allowing an empty continuation admits a repeat with work remaining")
(push)
(assert (and valid-slices (> rank-before 0) (= rank-before rank-after)))
(check-sat)
(get-value (total-nodes total-edges offset-nodes offset-edges taken-nodes taken-edges))
(pop)
