; One arbitrary catalog pair (action, object) in a sequence of independent,
; positive, unambiguous clauses. Seen describes membership before appending a
; clause. Previously observed action and object alone do not imply the pair.
(set-logic QF_LIA)
(declare-const action Int)
(declare-const object Int)
(declare-const last-action Int)
(declare-const last-object Int)
(declare-const seen Bool)
(define-fun in-clause () Bool (and (= action last-action) (= object last-object)))
(define-fun new-membership () Bool (or seen in-clause))
; If the previous prefix agrees with the stated pairs, one union step
; includes exactly the pairs in the extended prefix. Empty membership is false.
(push)
(assert (ite in-clause (not new-membership) (distinct seen new-membership)))
(check-sat)
(pop)
; With distinct verbs and objects, cross-clause slot matching invents a pair.
(declare-const first-action Int)
(declare-const first-object Int)
(assert (distinct first-action last-action))
(assert (distinct first-object last-object))
(assert (and (= action first-action) (= object last-object)))
(assert (not (or (and (= action first-action) (= object first-object)) in-clause)))
(check-sat)
