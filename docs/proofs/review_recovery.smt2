; Induction over completed durable writes for one initially pending proposal.
; All ticket/target/actor/extra/marker domains have arbitrary cardinality.
; The ticket remembers the original caller, force flag and extra metadata.
; The source does not expose the actor. It exposes a marker and intact body.
(set-logic ALL)
(declare-sort Ticket 0)
(declare-sort Target 0)
(declare-sort Actor 0)
(declare-sort Extra 0)
(declare-sort Marker 0)
(declare-fun targetOf (Ticket) Target)
(declare-fun actorOf (Ticket) Actor)
(declare-fun forceUsed (Ticket) Bool)
(declare-fun extraOf (Ticket) Extra)
(declare-fun markOf (Ticket) Marker)
(declare-datatype Decision ((NoDecision) (Accept) (Decline)))
(declare-datatype Status ((Pending) (Approved) (Rejected)))
(declare-datatype Destination ((NoDestination) (Into (destination Target))))
(declare-datatype Command ((ApproveRequest) (RejectRequest)))
(declare-datatype Event ((Prepare) (ReplaceSource) (AppendApproval)
                         (AppendRejection) (Finalize) (NoWrite)))
(declare-datatype State
 ((mk (copies Int) (original Ticket) (present (Array Target Bool))
      (marks (Array Target Marker)) (hasIntent Bool) (intent Ticket)
      (decision Decision) (recorded Ticket) (status Status) (merged Destination))))

(define-fun emptyTargets () (Array Target Bool) ((as const (Array Target Bool)) false))
(define-fun initial ((s State)) Bool
 (and (= (copies s) 0) (= (present s) emptyTargets) (not (hasIntent s))
      (= (decision s) NoDecision) (= (status s) Pending) (= (merged s) NoDestination)))
(define-fun sourceAbsentAtIntent ((s State)) Bool
 (or (not (hasIntent s)) (not (select (present s) (targetOf (intent s))))))
(define-fun sourceMatchesIntent ((s State)) Bool
 (and (hasIntent s) (select (present s) (targetOf (intent s)))
      (= (select (marks s) (targetOf (intent s))) (markOf (intent s)))))

(define-fun prepared ((s State) (t Ticket)) State
 (mk (copies s) (original s) (present s) (marks s) true t
     (decision s) (recorded s) (status s) (merged s)))
(define-fun replaced ((s State) (t Ticket)) State
 ; 'original' is ghost provenance of the first physical write, regardless of later writes.
 (mk (+ 1 (copies s)) (ite (= (copies s) 0) t (original s))
     (store (present s) (targetOf t) true) (store (marks s) (targetOf t) (markOf t))
     (hasIntent s) (intent s) (decision s) (recorded s) (status s) (merged s)))
(define-fun appended ((s State) (d Decision) (t Ticket)) State
 (mk (copies s) (original s) (present s) (marks s) (hasIntent s) (intent s)
     d t (status s) (merged s)))
(define-fun finished ((s State)) State
 (mk (copies s) (original s) (present s) (marks s) false (intent s)
     (decision s) (recorded s) (ite (= (decision s) Accept) Approved Rejected)
     (ite (= (decision s) Accept) (Into (targetOf (recorded s))) NoDestination)))

(define-fun undecided ((s State)) Bool (and (= (status s) Pending) (= (decision s) NoDecision)))
(define-fun step ((s State) (n State) (e Event) (cmd Command) (t Ticket)) Bool
 (or
  ; Another approver may replace an uncommitted intent, including at the same target.
  (and (= e Prepare) (undecided s) (= cmd ApproveRequest) (sourceAbsentAtIntent s)
       (= n (prepared s t)))
  ; Source write for this locked approval, which previously stored this ticket.
  (and (= e ReplaceSource) (undecided s) (= cmd ApproveRequest)
       (hasIntent s) (= t (intent s)) (sourceAbsentAtIntent s)
       (not (select (present s) (targetOf t))) (= n (replaced s t)))
  ; This step is valid for either new command, irrespective of the retrying ticket.
  (and (= e AppendApproval) (undecided s) (sourceMatchesIntent s)
       (= n (appended s Accept (intent s))))
  (and (= e AppendRejection) (undecided s) (= cmd RejectRequest) (sourceAbsentAtIntent s)
       (= n (appended s Decline t)))
  (and (= e Finalize) (= (status s) Pending) (distinct (decision s) NoDecision)
       (= n (finished s)))
  ; Crashes before a write, policy failures, reads, mismatches and terminal retries.
  (and (= e NoWrite) (= s n))))

(define-fun sameProvenance ((a Ticket) (b Ticket)) Bool
 (and (= a b) (= (targetOf a) (targetOf b)) (= (actorOf a) (actorOf b))
      (= (forceUsed a) (forceUsed b)) (= (extraOf a) (extraOf b))))
(define-fun observedSafety ((s State)) Bool
 (and
  (<= 0 (copies s)) (<= (copies s) 1)
  (=> (= (decision s) Accept) (and (= (copies s) 1) (sameProvenance (original s) (recorded s))))
  (=> (= (decision s) Decline) (= (copies s) 0))
  (=> (= (status s) Approved)
      (and (= (decision s) Accept) (= (merged s) (Into (targetOf (original s))))))
  (=> (= (status s) Rejected) (= (decision s) Decline))
  (=> (distinct (status s) Approved) (= (merged s) NoDestination))
  (=> (distinct (status s) Pending) (not (hasIntent s)))))
(define-fun inv ((s State)) Bool
 (and (observedSafety s)
      (= (present s) (ite (= (copies s) 0) emptyTargets
                          (store emptyTargets (targetOf (original s)) true)))
      (=> (= (copies s) 1) (= (select (marks s) (targetOf (original s))) (markOf (original s))))
      (=> (and (= (copies s) 1) (hasIntent s)) (= (intent s) (original s)))
      (=> (and (= (copies s) 1) (= (decision s) NoDecision)) (hasIntent s))))

(declare-const s State)
(declare-const n State)
(declare-const e Event)
(declare-const cmd Command)
(declare-const x Ticket)
(declare-const y Ticket)

(echo "initial state implies strengthened invariant")
(push)
(assert (initial s))
(assert (not (inv s)))
(check-sat)
(pop)

; Each obligation is universal by refuting an arbitrary one-step counterexample.
(push)
(assert (inv s))
(assert (step s n e cmd x))
(assert (not (inv n)))
(echo "prepare preserves invariant")
(push) (assert (= e Prepare)) (check-sat) (pop)
(echo "source replacement preserves invariant")
(push) (assert (= e ReplaceSource)) (check-sat) (pop)
(echo "append approval preserves invariant")
(push) (assert (= e AppendApproval)) (check-sat) (pop)
(echo "append rejection preserves invariant")
(push) (assert (= e AppendRejection)) (check-sat) (pop)
(echo "finalize preserves invariant")
(push) (assert (= e Finalize)) (check-sat) (pop)
(echo "no write preserves invariant")
(push) (assert (= e NoWrite)) (check-sat) (pop)
(pop)

(echo "once materialized, original source and marker are immutable")
(push)
(assert (inv s))
(assert (= (copies s) 1))
(assert (step s n e cmd x))
(assert (not (and (= (copies s) (copies n)) (= (original s) (original n))
                  (= (present s) (present n)) (= (marks s) (marks n)))))
(check-sat)
(pop)
(echo "once decided, action and recorded ticket are immutable")
(push)
(assert (inv s))
(assert (distinct (decision s) NoDecision))
(assert (step s n e cmd x))
(assert (not (and (= (decision s) (decision n)) (= (recorded s) (recorded n)))))
(check-sat)
(pop)

; Explicit positive witnesses. The same real marker value may be shared by two
; different tickets; no secrecy, ticket uniqueness per target, or injectivity of
; marker/actor/metadata projections is needed.
(declare-const a State)
(declare-const b State)
(declare-const c State)
(declare-const d State)
(declare-const f State)
(push)
(assert (initial s))
(assert (distinct (actorOf x) (actorOf y)))
(assert (distinct (targetOf x) (targetOf y)))
(assert (distinct (extraOf x) (extraOf y)))
(assert (distinct (forceUsed x) (forceUsed y)))
(assert (= (markOf x) (markOf y)))
(assert (step s a Prepare ApproveRequest x))
(assert (step a b Prepare ApproveRequest y))
(assert (step b c ReplaceSource ApproveRequest y))
(assert (step d f Finalize cmd x))
(assert (= (status f) Approved))
(assert (= (recorded f) y))
(assert (= (merged f) (Into (targetOf y))))
(assert (step f n NoWrite cmd x))
(echo "reachable retarget before source then reject after source recovers original approval")
(push) (assert (step c d AppendApproval RejectRequest x)) (check-sat) (pop)
(echo "reachable retarget before source then alternate approval recovers original approval")
(push) (assert (step c d AppendApproval ApproveRequest x)) (check-sat) (pop)
(pop)

(echo "reachable cancel before source then finalize rejection")
(push)
(assert (initial s))
(assert (distinct (actorOf x) (actorOf y)))
(assert (step s a Prepare ApproveRequest x))
(assert (step a b AppendRejection RejectRequest y))
(assert (step b c Finalize ApproveRequest x))
(assert (= (status c) Rejected))
(assert (= (copies c) 0))
(assert (= (recorded c) y))
(check-sat)
(pop)

; Reuse the same I/O effects for the old model. Its checks inspect the target
; of the NEW request and have no write-ahead intent. The shared properties
; here omit strengthened invariants that only the new implementation promises.
(echo "legacy witness: changed target creates two physical writes")
(push)
(assert (initial s))
(assert (distinct (targetOf x) (targetOf y)))
(assert (not (select (present s) (targetOf x))))
(assert (= a (replaced s x)))
(assert (undecided a))
(assert (not (select (present a) (targetOf y))))
(assert (= b (replaced a y)))
(assert (= (copies b) 2))
(assert (not (observedSafety b)))
(check-sat)
(pop)

(echo "legacy witness: rejection after materialization")
(push)
(assert (initial s))
(assert (= a (replaced s x)))
(assert (undecided a))
(assert (= b (appended a Decline y)))
(assert (= (copies b) 1))
(assert (not (observedSafety b)))
(check-sat)
(pop)

(echo "legacy witness: same-target retry substitutes another approver")
(push)
(assert (initial s))
(assert (= a (replaced s x)))
(assert (undecided a))
(assert (= (targetOf x) (targetOf y)))
(assert (= (markOf x) (markOf y)))
(assert (not (forceUsed y)))
(assert (distinct (actorOf x) (actorOf y)))
(assert (select (present a) (targetOf y)))
(assert (= b (appended a Accept y)))
(assert (not (observedSafety b)))
(check-sat)
(pop)
