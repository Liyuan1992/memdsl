; For a single fixed, visible reference, a,b,c,d say whether each
; operation requires the reference. Two independent requested choices
; contribute (a or b) and (c or d), where each "or" selects one operation.
(set-logic QF_UF)
(declare-const a Bool)
(declare-const b Bool)
(declare-const c Bool)
(declare-const d Bool)
(define-fun all-four () Bool (and (or a c) (or a d) (or b c) (or b d)))
(define-fun per-choice () Bool (or (and a b) (and c d)))
(push)
(assert (distinct all-four per-choice))
(check-sat)
(pop)
; Retaining only correlated outcomes can increase, but cannot diminish,
; the required context because fewer completions remain possible.
(define-fun correlated () Bool (and (or a c) (or b d)))
(push)
(assert (and all-four (not correlated)))
(check-sat)
(pop)
(push)
(assert (and correlated (not all-four)))
(check-sat)
(pop)
; Equal spelling in different roles cannot establish a shared memory.
; In order, these four flags mean rule-in-A, memory-in-A, rule-in-B,
; memory-in-B.
(push)
(assert (and a (not b) (not c) d))
(assert (and (and (or a b) (or c d)) (not (and b d))))
(check-sat)
(pop)
