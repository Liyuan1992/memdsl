; Host reports finitely many confirmed and possible intent IDs.
; Membership predicates suffice for the pointwise identity on arbitrary IDs.
(set-logic UF)
(declare-sort Intent 0)
(declare-fun confirmed (Intent) Bool)
(declare-fun possible (Intent) Bool)
(declare-fun redundant (Intent) Bool)
(declare-const i Intent)
(define-fun unresolved ((x Intent)) Bool (and (possible x) (not (confirmed x))))
(define-fun enlarged ((x Intent)) Bool
  (and (or (possible x) (redundant x)) (not (confirmed x))))

; Adding any subset of confirmed IDs to "possible" preserves unresolved IDs.
(push 1)
(assert (forall ((x Intent)) (=> (redundant x) (confirmed x))))
(assert (distinct (unresolved i) (enlarged i)))
(check-sat)
(pop 1)

; Confirmed and unresolved are disjoint.
(push 1)
(assert (and (confirmed i) (unresolved i)))
(check-sat)
(pop 1)

; A nonempty raw possible list alone used to force unnecessary review.
(push 1)
(assert (confirmed i))
(assert (possible i))
(assert (forall ((x Intent)) (=> (possible x) (confirmed x))))
(assert (not (exists ((x Intent)) (unresolved x))))
(check-sat)
(pop 1)
