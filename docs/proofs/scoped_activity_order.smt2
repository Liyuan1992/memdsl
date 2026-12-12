; A plan has a fixed order of observed operation occurrences and an explicit domain per occurrence.
; outside projects the plan onto ALL occurrences outside the selected scope, retaining sequence order.
(set-logic ALL)
(set-option :timeout 5000)
(declare-sort Domain 0)
(declare-sort Operation 0)
(declare-fun domain (Operation) Domain)
(declare-datatypes () ((Plan empty (next (item Operation) (rest Plan)))))
(define-fun-rec remove-first ((d Domain) (s Plan)) Plan
  (ite ((_ is empty) s) empty
    (ite (= (domain (item s)) d) (rest s)
      (next (item s) (remove-first d (rest s))))))
(define-fun-rec outside ((d Domain) (s Plan)) Plan
  (ite ((_ is empty) s) empty
    (ite (= (domain (item s)) d) (outside d (rest s))
      (next (item s) (outside d (rest s))))))
(declare-const d Domain)
(declare-const op Operation)
(declare-const tail Plan)
; Empty plan.
(push)
(assert (distinct (outside d (remove-first d empty)) (outside d empty)))
(check-sat)
(pop)
; The first item belongs to the selected scope, so removing it changes no outside occurrence.
(push)
(assert (= (domain op) d))
(assert (distinct (outside d (remove-first d (next op tail))) (outside d (next op tail))))
(check-sat)
(pop)
; Outside head, for an arbitrary tail satisfying the induction hypothesis.
(push)
(assert (distinct (domain op) d))
(assert (= (outside d (remove-first d tail)) (outside d tail)))
(assert (distinct (outside d (remove-first d (next op tail))) (outside d (next op tail))))
(check-sat)
(pop)
; Domain-blind deletion loses an occurrence in another domain on a two-item plan.
(declare-const other Operation)
(push)
(assert (distinct (domain op) d))
(assert (= (domain other) d))
(assert (distinct (outside d (rest (next op (next other empty))))
                  (outside d (next op (next other empty)))))
(check-sat)
(pop)
