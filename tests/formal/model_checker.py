"""Finite models with immutable, hashable states and deterministic action labels."""

from collections import deque


def check_state_machine(name, initial_states, actions, invariant, max_states=100_000):
    """actions(state) yields (label, successor). Search all starts at depth zero."""
    if max_states < 1:
        raise ValueError("max_states must be positive")
    parents = {}
    queue = deque()
    report = dict(
        name=name,
        method="BFS",
        complete=False,
        states_explored=0,
        transitions_explored=0,
        max_depth=0,
        counterexamples=0,
        trace=None,
    )
    truncated = False

    def discover(state, parent, depth):
        nonlocal truncated
        if state in parents:
            return
        if len(parents) == max_states:
            truncated = True
            return
        parents[state] = parent
        queue.append((state, depth))

    for state in initial_states:
        discover(state, None, 0)
    if not queue:
        raise ValueError("empty initial states")
    while queue:
        state, depth = queue.popleft()
        report["states_explored"] += 1
        report["max_depth"] = depth
        if not invariant(state):
            trace = []
            node = state
            while parents[node] is not None:
                previous, action = parents[node]
                trace.append(dict(action=action, state=node))
                node = previous
            trace.append(dict(state=node))
            report.update(counterexamples=1, trace=trace[::-1], verdict="COUNTEREXAMPLE")
            return report
        for action, successor in actions(state):
            report["transitions_explored"] += 1
            discover(successor, (state, action), depth + 1)
    report.update(complete=not truncated, verdict="INCOMPLETE" if truncated else "PROVED")
    return report


def check_exhaustive_domain(name, domain_iter, predicate):
    """Evaluate every case, retaining the first failure in the caller's simplicity order."""
    count = failures = 0
    trace = None
    for case in domain_iter:
        count += 1
        if not predicate(case):
            if not failures:
                trace = [dict(input=case)]
            failures += 1
    if not count:
        raise ValueError("empty domain")
    return dict(
        name=name,
        method="domain",
        inputs_checked=count,
        complete=True,
        counterexamples=failures,
        trace=trace,
        verdict="COUNTEREXAMPLE" if failures else "PROVED",
    )


def seeded_defect():
    edges = {"start": [("detour", "middle"), ("shortcut", "bad")], "middle": [("finish", "bad")], "bad": []}
    return check_state_machine("seed", ["start"], edges.__getitem__, lambda state: state != "bad")
