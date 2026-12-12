; Inductive cut lemma for pruning finished nodes in a sorted DFS cycle search.
(declare-sort Vertex 0)
(declare-fun closed (Vertex) Bool)
(declare-fun active (Vertex) Bool)
(declare-fun edge (Vertex Vertex) Bool)
(declare-const root Vertex)
(declare-const u Vertex)
(declare-const v Vertex)
(assert (active root))
(assert (forall ((a Vertex)) (=> (closed a) (not (active a)))))
; Every successor of a finished vertex was discovered, and that vertex had
; no edge to root (otherwise the search would have returned its witness).
(assert (forall ((a Vertex) (b Vertex))
  (=> (and (closed a) (edge a b)) (and (or (closed b) (active b)) (distinct b root)))))
; Base case: no closing edge directly from a finished node.
(push)
(assert (and (closed u) (edge u root)))
(check-sat)
(pop)
; Induction: any next hop of a simple continuation avoiding the active prefix
; stays inside the finished set. Combine the two claims for every finite walk.
(push)
(assert (and (closed u) (edge u v) (not (active v)) (not (closed v))))
(check-sat)
(pop)
; Keeping an unvisited vertex is necessary: a model with an edge to root exists.
(push)
(assert (and (not (closed u)) (not (active u)) (edge u root)))
(check-sat)
(pop)