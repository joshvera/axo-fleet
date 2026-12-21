"""Pure, local decisions over operator-supplied review and CI evidence."""
from .inputs import fields, lane, sha, token


def count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")
    return value


def names(value: object) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("expected a list of identifiers")
    result = [token(item) for item in value]
    if len(set(result)) != len(result):
        raise ValueError("duplicate identifier")
    return result


def decide(name: str, head: str, policy: object, state: object) -> dict:
    config = fields(policy, "routes slots budget reserve required")
    evidence = fields(state, "head author active spent cost review checks")
    if not isinstance(config["routes"], dict):
        raise ValueError("expected routes by lane")
    routes = {lane(key): names(value) for key, value in config["routes"].items()}
    required = names(config["required"])
    active = names(evidence["active"])
    slots, budget, reserve = (count(config[k]) for k in ("slots", "budget", "reserve"))
    spent, cost = count(evidence["spent"]), count(evidence["cost"])
    author = token(evidence["author"])
    reviewers = [r for r in routes.get(name, []) if r.casefold() != author.casefold()]
    result = {"lane": name, "head": sha(head)}

    def hold(reason: str) -> dict:
        return dict(result, action="hold", reason=reason)

    if sha(evidence["head"]) != head:
        return hold("stale status")
    if not required or not reviewers:
        return hold("need required checks and an independent route")
    checks = evidence["checks"]
    if not isinstance(checks, dict):
        raise ValueError("expected checks by name")
    for key in required:
        if key not in checks:
            return hold(f"missing check {key}")
        check = fields(checks[key], "head result")
        if sha(check["head"]) != head or check["result"] != "success":
            return hold(f"check {key} needs success on this head")

    if evidence["review"] is None:
        if len(active) >= slots:
            return hold("no review slot")
        if spent + cost + reserve > budget:
            return hold("insufficient budget after reserve")
        busy = {actor.casefold() for actor in active}
        for reviewer in reviewers:
            if reviewer.casefold() not in busy:
                return dict(result, action="request-review", reviewer=reviewer)
        return hold("all independent reviewers busy")

    review = fields(evidence["review"], "reviewer head verdict")
    if token(review["reviewer"]) not in reviewers:
        return hold("reviewer is not independent and routed")
    if sha(review["head"]) != head or review["verdict"] != "READY":
        return hold("need READY on this head")
    return dict(result, action="operator-decision", reviewer=review["reviewer"])
