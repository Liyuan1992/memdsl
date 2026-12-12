; One activity kind with a nonnegative number of completed, distinct objects.
; Its presence in an activity set records only whether that number is positive.
(set-logic QF_LIA)
(declare-const left Int)
(declare-const right Int)
(assert (and (>= left 0) (>= right 0)))
(define-fun present ((n Int)) Bool (> n 0))
(push)
(assert (and (= left 1) (= right 2) (= (present left) (present right))))
(assert (distinct (= left 2) (= right 2)))
(check-sat)
(pop)
; The membership projection does preserve the existential question.
(push)
(assert (and (= (present left) (present right)) (distinct (>= left 1) (>= right 1))))
(check-sat)
(pop)
; Independent lists of roles and durations lose their pairing. Both worlds
; contain one preview, one final, and the same pair of durations.
(declare-const preview Int)
(declare-const final Int)
(push)
(assert (and (= preview 10) (= final 11)))
(assert (distinct (= final 10) (= preview 10)))
(check-sat)
(pop)
; A partial manifest can establish a lower bound on the number of matches.
(declare-const seen Int)
(declare-const wanted Int)
(assert (and (>= seen 0) (>= wanted 0) (>= left seen) (>= right seen)))
(push)
(assert (and (>= seen wanted) (< left wanted)))
(check-sat)
(pop)
; Even when exactly the desired number are visible, an unseen extra object
; can change the answer to the exact-count question.
(push)
(assert (and (= seen 2) (= wanted 2) (= left 2) (= right 3)))
(assert (distinct (= left wanted) (= right wanted)))
(check-sat)
(pop)
