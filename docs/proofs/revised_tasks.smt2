; Membership of one rule at the moment of checking a draft.
; A and B are distinct, independently confirmed tasks. A clear correction
; withdraws A. The source, global status, and B's membership stay fixed.
(set-logic QF_UF)
(declare-const global Bool)
(declare-const a Bool)
(declare-const b Bool)
(declare-const rule-for-a Bool)
(declare-const rule-for-b Bool)
(define-fun applies ((active-a Bool) (active-b Bool)) Bool
  (or global (and active-a rule-for-a) (and active-b rule-for-b)))
(define-fun after-cancel-a () Bool (applies false b))
(push)
(assert (distinct after-cancel-a (or global (and b rule-for-b))))
(check-sat)
(pop)
; Clearing all rules owned by the withdrawn task can remove a shared guard.
(push)
(assert (and (not global) a b rule-for-a rule-for-b))
(assert (distinct after-cancel-a (and (applies a b) (not rule-for-a))))
(check-sat)
(pop)
; Merely taking the union of every mentioned task keeps a withdrawn guard.
(push)
(assert (and (not global) a rule-for-a (not b)))
(assert (distinct after-cancel-a (applies a b)))
(check-sat)
(pop)
; Unless a predicate is true, A is requested. With an unobserved predicate
; use both outcomes. If the other branch is empty, only independent work
; may guarantee A's rule.
(define-fun unless-world ((predicate Bool)) Bool (applies (and (not predicate) a) b))
(push)
(assert (distinct (and (unless-world true) (unless-world false)) after-cancel-a))
(check-sat)
(pop)
