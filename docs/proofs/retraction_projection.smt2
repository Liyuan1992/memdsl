; Arbitrary reference membership models set operations pointwise.
(set-logic QF_UF)
(declare-const provided-by-confirmed Bool)
(declare-const required-by-all Bool)
(declare-const present Bool)
(declare-const named Bool)
(push)
; Every confirmed card contributes its rules in each possible branch.
(assert (=> provided-by-confirmed required-by-all))
; Removing those guaranteed references and then adding them back is redundant.
(assert (xor required-by-all (or (and required-by-all (not provided-by-confirmed)) provided-by-confirmed)))
(check-sat)
(pop)
(define-fun surviving () Bool (and present (not named)))
(push)
; Withdrawing a named member twice is idempotent, including after an earlier partitive.
(assert (xor surviving (and surviving (not named))))
(check-sat)
(pop)
(push)
; Unrelated instructions receive no change in any feasible world.
(assert (and (not named) (xor surviving present)))
(check-sat)
(pop)
(exit)
