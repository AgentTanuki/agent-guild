"""Join authenticated observations to a separately authenticated order book.

The caller checks scope, provenance, event identity, finality and consistency
of both sources before use. Keys here are synthetic integer aliases in *one*
ledger, asset, minor unit and payee. No network, wallet or external effect.
"""
from closeout import check, compare, fields, positive, version


def _rows(rows):
    check(type(rows) is list and len(rows) <= 256)
    return rows


def _events(book, payments):
    events = {}
    for r in _rows(payments):
        fields(r, "event amount earliest latest learned")
        check(all(positive(x) for x in r.values()))
        check(r["earliest"] <= r["latest"] <= r["learned"] <= book["as_of"])
        check(events.setdefault(r["event"], r) == r)
    return events


def _pairs(rows, orders):
    bindings = {}
    for r in _rows(rows):
        fields(r, "event order")
        check(positive(r["event"]) and positive(r["order"]) and r["order"] in orders)
        bindings.setdefault(r["event"], set()).add(r["order"])
    return bindings


def reconcile(book, payments, export, expected_revision):
    """Do not take the revision or order assignments from the export.

    One whole event per order. A prior close must appear in the retained
    order book, even if the new export covers only one additional order.
    """
    fields(book, "case as_of terms assignments")
    check(positive(book["case"]) and positive(book["as_of"]))
    orders, closed = {}, set()
    for r in _rows(book["terms"]):
        fields(r, "order amount closed")
        check(positive(r["order"]) and positive(r["amount"]) and type(r["closed"]) is bool)
        check(r["order"] not in orders)
        orders[r["order"]] = r["amount"]
        if r["closed"]:
            closed.add(r["order"])
    check(orders)
    assignment = _pairs(book["assignments"], orders)
    check(all(len(v) == 1 for v in assignment.values()))
    assigned = {e: next(iter(v)) for e, v in assignment.items()}
    check(len(set(assigned.values())) == len(assigned))
    check(closed <= set(assigned.values()))
    # Commit to the exact, canonical document supplied by the trusted source.
    check(type(expected_revision) is str and version(book) == expected_revision)
    events = _events(book, payments)
    for event, order in assigned.items():
        if event in events:
            check(events[event]["amount"] == orders[order])
        else:
            check(order not in closed)
    claims = _pairs(export, orders)
    mentioned = {}
    for event, targets in claims.items():
        for target in targets:
            mentioned.setdefault(target, set()).add(event)
    result = []
    for event in sorted(set(events) | set(claims) | set(assigned)):
        owner = assigned.get(event)
        targets = claims.get(event, set())
        if event not in events:
            state = "no_receipt"
        elif owner is None:
            state = "missing_assignment"
        elif owner in closed:
            state = "already_closed" if targets <= {owner} else "closed_overlap"
        elif not targets:
            state = "no_export"
        elif targets != {owner} or len(mentioned[owner]) != 1:
            state = "claim_conflict"
        else:
            state = "matched"
        result.append(dict(event=event, transfer_seen=event in events, assigned_to=owner,
                           claimants=sorted(targets), state=state,
                           new_attributable=events[event]["amount"] if state == "matched" else 0))
    evidence = version([events[n] for n in sorted(events)])
    return dict(events=result, revision=expected_revision, evidence=evidence, previous=sorted(closed),
                additional=sum(r["new_attributable"] for r in result),
                authorizes_payment=False, changes_closed_orders=False)


def booking(close, book, payments, expected_revision):
    """Project only evidence assigned to the first booking onto its old notice.

    No credit is inferred from a payment's timing or from export claims.
    A transfer for any other booking is kept in the comparison for review.
    """
    status = reconcile(book, payments, [], expected_revision)
    check(book["case"] == close["case"])
    ids = {r["order"] for r in book["terms"]}
    check({close["first"], close["successor"]} <= ids)
    first = close["first"]
    check(first not in status["previous"])
    selected = {e["event"] for e in status["events"]
                if e["assigned_to"] == first and e["transfer_seen"]}
    records = [dict(kind="payment", case=close["case"], order=first, event=event,
                    earliest=r["earliest"], latest=r["latest"], learned=r["learned"])
               for event, r in _events(book, payments).items() if event in selected]
    verdict = compare(close, records, book["as_of"])
    # This outer binding also changes when the source revision changes but
    # the original notice itself has no correction.
    return dict(notice=verdict, comparison=status,
                handoff=version(dict(scope="order_binding_v1", notice=verdict,
                                     comparison=status, record=records)))
