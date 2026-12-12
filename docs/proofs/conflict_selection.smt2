; Fixed source resolution and fixed relative ranks of active query matches.
; Each endpoint is an otherwise eligible guidance or context hit.
(set-logic QF_LIA)
(declare-const budget Int)
(declare-const source-rank Int)
(declare-const target-rank Int)
(declare-const new-ahead-source Int)
(declare-const new-ahead-target Int)
(declare-const source-active Bool)
(declare-const target-active Bool)
(declare-const resolved-conflict Bool)
(assert (and (>= source-rank 0) (>= target-rank 0)
             (>= new-ahead-source 0) (>= new-ahead-target 0)))
(define-fun selected ((active Bool) (rank Int)) Bool
  (and active (< rank budget)))
(define-fun visible ((s Int) (t Int)) Bool
  (and resolved-conflict (selected source-active s) (selected target-active t)))
; In a mixed list the rank includes preceding provisional matches. Filtering
; by lifecycle before applying the limit removes exactly those matches.
(define-fun lane-rank ((mixed Int) (provisional Int)) Int (- mixed provisional))
(define-fun mixed-source () Int (+ source-rank new-ahead-source))
(define-fun mixed-target () Int (+ target-rank new-ahead-target))
(push)
(assert (xor (visible source-rank target-rank)
             (visible (lane-rank mixed-source new-ahead-source)
                      (lane-rank mixed-target new-ahead-target))))
(check-sat)
(pop)
(push)
(assert (and (visible source-rank target-rank)
             (or (not source-active) (not target-active) (<= budget 0))))
(check-sat)
(pop)
; Two active endpoints fit. A provisional match sorted before both would
; remove the second endpoint if all lifecycles competed for the same limit.
(push)
(assert (and (= budget 2) (= source-rank 0) (= target-rank 1)
             (= new-ahead-source 1) (= new-ahead-target 1)))
(assert (and (visible source-rank target-rank)
             (not (visible mixed-source mixed-target))))
(check-sat)
(pop)
