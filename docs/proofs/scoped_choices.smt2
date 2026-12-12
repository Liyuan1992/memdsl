; Membership abstraction for one operator occurrence and one rule. A name
; match already supplies its interval and owning domain. Zero denotes an
; unspecified domain. Positive integers denote distinct declared domains.
(set-logic QF_LIA)
(declare-const host Int)
(declare-const opening Int)
(declare-const local Int)
(declare-const owner Int)
(declare-const prior-owner-matched Bool)
(declare-const covers-token Bool)
(assert (and (>= host 0) (>= opening 0) (>= local 0) (> owner 0)))
(define-fun scope () Int (ite (> host 0) host (ite (> local 0) local opening)))
(define-fun eligible () Bool (or (= scope 0) (= owner scope)))
(define-fun protected-now () Bool (or prior-owner-matched (and covers-token eligible)))
; Adding one covering alias from a different domain cannot change protection.
(push)
(assert (and (> scope 0) (distinct scope owner)
             (distinct prior-owner-matched protected-now)))
(check-sat)
(pop)
; Checking only the position and ignoring ownership can swallow an operator.
(push)
(assert (and (> scope 0) (distinct scope owner) covers-token
             (not prior-owner-matched) (not protected-now)))
(check-sat)
(pop)
; Each branch evaluates its local override from the same opening scope.
; An override on branch two cannot change the inherited scope of branch three.
(push)
(declare-const other-branch-local Int)
(assert (and (= host 0) (= local 0) (> opening 0)
             (> other-branch-local 0) (distinct other-branch-local opening)
             (distinct scope opening)))
(check-sat)
(pop)
; An unrecognized alternative has no guaranteed local obligation. An
; independently mandatory global remains enforceable in every branch.
(declare-const prior-branches-guarantee Bool)
(declare-const mandatory-global Bool)
(define-fun with-unknown () Bool (or mandatory-global (and prior-branches-guarantee false)))
(push)
(assert (distinct with-unknown mandatory-global))
(check-sat)
(pop)
