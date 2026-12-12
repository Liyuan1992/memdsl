; A rule is guaranteed precisely when it is required in every possible branch.
; This models the catalog stage for known activities, before authority checks.
(set-logic UF)
(declare-sort Activity 0)
(declare-sort Rule 0)
(declare-fun requires (Activity Rule) Bool)
(declare-const first Activity)
(declare-const second Activity)
(declare-const third Activity)
(declare-const rule Rule)
(declare-const chosen Activity)
(define-fun both () Bool (and (requires first rule) (requires second rule)))
(define-fun either () Bool (or (requires first rule) (requires second rule)))
(assert (distinct first second third))
(check-sat)

; Compare the computed set intersection with the possible-worlds definition.
(push)
(assert (not (= both (forall ((world Activity))
  (=> (or (= world first) (= world second)) (requires world rule))))))
(check-sat)
(pop)

; Adding a third option cannot create a guaranteed rule under this definition.
(push)
(assert (forall ((world Activity))
  (=> (or (= world first) (= world second) (= world third)) (requires world rule))))
(assert (not both))
(check-sat)
(pop)

; Counterexample to treating every possible rule as required in the chosen branch.
(push)
(assert either)
(assert (or (= chosen first) (= chosen second)))
(assert (not (requires chosen rule)))
(check-sat)
(pop)

; Two distinct activity IDs can share a rule while neither ID is guaranteed.
(push)
(assert both)
(assert (not (= first second)))
(check-sat)
(pop)
