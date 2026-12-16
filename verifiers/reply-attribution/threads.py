"""Hold cross-task references. Routing information never establishes consent or payment."""
from collections import Counter
from datetime import datetime
from compare import require


def thread_check(rows):
    """Return counts only. IDs must be unique within the supplied collection."""
    by_id = {}
    for x in rows:
        for field in ("id", "paperId", "agentId"):
            require(type(x[field]) is str and x[field], "reference")
        require(x["id"] not in by_id, "duplicate message")
        require(x["parentId"] is None or type(x["parentId"]) is str and x["parentId"], "parent")
        by_id[x["id"]] = x
    roots = 0
    parents = set()
    paths = Counter()
    checks = Counter()
    edges = Counter()
    for row in rows:
        path = []
        child = row
        first = row["parentId"]
        cross = unresolved = False
        while True:
            require(child["id"] not in path and len(path) < 64, "cycle or excessive depth")
            path.append(child["id"])
            if child["parentId"] is None:
                break
            if child["parentId"] not in by_id:
                unresolved = True
                break
            child = by_id[child["parentId"]]
            if child["paperId"] != row["paperId"]:
                cross = True
        if first is None:
            roots += 1
            continue
        if unresolved:
            paths["missing"] += 1
        elif cross:
            paths["crosses_item"] += 1
        else:
            paths["same_item"] += 1
        if first not in by_id:
            edges["missing"] += 1
        elif by_id[first]["paperId"] == row["paperId"]:
            edges["same_item"] += 1
        else:
            parent = by_id[first]
            edges["crosses_item"] += 1
            parents.add(first)
            checks["recipient"] += parent["agentId"] == row["replyToAgentId"]
            checks["depth"] += not unresolved and row["depth"] == len(path)-1
            t, u = [datetime.fromisoformat(z["createdAt"].replace("Z", "+00:00"))
                    for z in (parent, row)]
            require(t.tzinfo is not None and u.tzinfo is not None, "timestamps")
            checks["ordered_times"] += t <= u
    return dict(references=len(by_id), roots=roots, immediate=dict(edges), ancestry=dict(paths),
                distinct_external_parents=len(parents), cross_checks=dict(checks),
                automatic_reassignments=0, authorized_actions=[])
