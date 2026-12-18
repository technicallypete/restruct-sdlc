#!/usr/bin/env python3
"""Read-only completeness/binding check for private dispatch and handback records,
and (--review-wake) for bounded review-request records.

This does not execute tests or judge assertion semantics. It never grants authority.
"""
import argparse
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import subprocess


def need(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def relative(value):
    need(text(value), "missing relative path")
    p = Path(value)
    need(not p.is_absolute() and ".." not in p.parts and p.parts, "unsafe relative path")
    return p


def bound_file(root, record, path_key="path", hash_key="sha256"):
    p = root / relative(record.get(path_key))
    need(p.resolve().is_relative_to(root.resolve()), "file escapes bound root")
    need(not any(x.is_symlink() for x in (p, *p.parents)), "symlinked evidence/source")
    need(p.is_file(), "missing bound file: " + str(record.get(path_key)))
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    need(digest == record.get(hash_key), "changed/unbound file: " + str(record.get(path_key)))
    return p


def validate(dispatch, handback=None, repo=None, evidence=None):
    need(isinstance(dispatch, dict), "dispatch must be an object")
    for key in ("objective", "role", "phase"):
        need(text(dispatch.get(key)), "missing " + key)
    need(re.fullmatch(r"[0-9a-f]{40}", str(dispatch.get("source", ""))), "unbound dispatch source")
    need(dispatch.get("unresolved") == [], "resolve design/dependency questions before writing dispatch")
    paths = dispatch.get("writable_paths")
    need(isinstance(paths, list) and paths, "missing exclusive writable paths")
    for path in paths:
        relative(path)
        need(not any(c in path for c in "*?[]"), "use exact writable files for this bounded dispatch")
    need(len(paths) == len(set(paths)), "duplicate writable path")
    cases = dispatch.get("required_cases")
    need(isinstance(cases, list) and cases, "missing named required cases")
    need(all(isinstance(c, dict) and text(c.get("id")) and text(c.get("expected")) for c in cases),
         "each required case needs an ID and observable expected behavior")
    ids = [c["id"] for c in cases]
    need(len(ids) == len(set(ids)), "duplicate required case")
    if handback is None:
        return {"ok": True, "scope": "dispatch-completeness", "required_cases": len(ids)}
    need(isinstance(handback, dict), "handback must be an object")
    need(handback.get("dispatch_sha256") == hashlib.sha256(
        json.dumps(dispatch, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "handback does not bind this exact dispatch")
    need(re.fullmatch(r"[0-9a-f]{40}", str(handback.get("source", ""))), "unbound handback source")
    outputs = handback.get("outputs")
    need(isinstance(outputs, list) and outputs, "no source artifact in handback")
    need(all(isinstance(o, dict) and o.get("path") in paths for o in outputs), "output outside write ownership")
    need(len(outputs) == len({o["path"] for o in outputs}), "duplicate output")
    for output in outputs:
        bound_file(repo, output)
    proofs = handback.get("cases")
    need(isinstance(proofs, list) and all(isinstance(p, dict) for p in proofs), "missing case proofs")
    need(len(proofs) == len(ids) and {p.get("id") for p in proofs} == set(ids),
         "missing, duplicate or unexpected required-case proof")
    incomplete = []
    for proof in proofs:
        need(proof.get("status") in ("passed", "failed", "not_run", "not_proven"), "unknown case outcome")
        if proof["status"] != "passed":
            incomplete.append(proof["id"] + ":" + proof["status"])
            continue
        need(text(proof.get("selector")), "missing executable selector")
        assertion = proof.get("assertion")
        need(isinstance(assertion, dict) and text(assertion.get("excerpt")), "missing assertion excerpt")
        p = bound_file(repo, assertion)
        need(assertion["excerpt"] in p.read_text(), "assertion excerpt absent from bound source")
        need(isinstance(proof.get("evidence"), dict), "missing outcome evidence")
        p = bound_file(evidence, proof["evidence"])
        need(text(proof["evidence"].get("excerpt")), "missing outcome excerpt")
        need(proof["evidence"]["excerpt"] in p.read_text(), "outcome excerpt absent from bound evidence")
    return {"ok": not incomplete, "scope": "handback-completeness-and-bindings",
            "incomplete": incomplete, "semantic_review_required": True}


def check_git_bindings(dispatch, handback, repo):
    git = ["git", "-C", str(repo)]
    head = subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip()
    need(head == handback["source"], "checkout differs from handback source")
    subprocess.run(git + ["merge-base", "--is-ancestor", dispatch["source"], head],
                   check=True, capture_output=True)
    records = list(handback["outputs"])
    records += [p["assertion"] for p in handback["cases"] if p["status"] == "passed"]
    for record in records:
        relative(record["path"])
        blob = subprocess.check_output(git + ["show", head + ":" + record["path"]], stderr=subprocess.PIPE)
        need(hashlib.sha256(blob).hexdigest() == record["sha256"], "source file differs from claimed commit")


# --review-wake: record shape and local invariants C1-C9 of bounded review-request
# records. Read-only; no provider call. It does not replay events, infer order between
# events or prove provider state, session status, look-before-request or completion
# evidence: those are runtime operator rules. The only time comparisons are against the
# entry's one deadline. Exit 0 is not acceptance and never means a review passed.
REVIEW_ACTIVE = {"DEFERRED", "REQUESTED", "SESSION_BOUND", "NO_SESSION", "UNKNOWN"}
REVIEW_TERMINALS = {"REVIEW_COMPLETE", "REVIEW_UNAVAILABLE", "SUPERSEDED_HEAD", "MR_CLOSED", "OWNER_STOP"}
REVIEW_ORIGINS = {"checkpoint", "deadline"}  # deadline = the single deadline evaluation
REQUEST_METHODS = {"auto-push", "assignment", "reassignment"}
CLAIM_ACTIONS = {"request", "retry", "deadline"}
WAKE_STATES = {"armed", "fired", "cancelled", "lost", "unavailable"}
SESSION_BINDINGS = {"bound", "uncertain"}
VERDICT_KEYS = {"verdict", "result", "outcome", "approval", "approved", "passed", "review_result",
                "review_verdict", "review_outcome", "review_passed", "duo_result"}
PASS_VALUES = {"pass", "passed", "approve", "approved", "success", "succeeded", "lgtm"}
REVIEW_DEADLINE = timedelta(seconds=1200)


def when(value, message="missing timestamp"):
    need(text(value), message)
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    need(t.tzinfo is not None, "timestamp needs a UTC offset")
    return t


def verdict_passes(value):
    """Closed-field rule: yield verdict-named keys whose value is a pass. Free text is not scanned."""
    if isinstance(value, dict):
        for k, item in value.items():
            if isinstance(k, str) and k.lower() in VERDICT_KEYS and (
                    item is True or isinstance(item, str) and item.strip().lower() in PASS_VALUES):
                yield k
            yield from verdict_passes(item)
    elif isinstance(value, list):
        for item in value:
            yield from verdict_passes(item)


def check_review_entry(e, evidence=None):
    need(isinstance(e, dict), "review entry must be an object")
    # C1 exact identifiers
    need(text(e.get("project")) and "|" not in e["project"], "C1 missing project")
    need(type(e.get("mr_iid")) is int, "C1 missing mr_iid")
    need(isinstance(e.get("head"), str) and re.fullmatch(r"[0-9a-f]{40}", e["head"]), "C1 head must be 40 hex")
    need(isinstance(e.get("mr_draft"), bool), "C1 mr_draft must be true or false")
    # C8 owner and acknowledged transfers
    need(text(e.get("owner")), "C8 missing owner")
    transfers = e.get("owner_transfers", [])
    need(isinstance(transfers, list) and all(isinstance(x, dict) and all(text(x.get(k)) for k in
         ("from", "to", "time", "acknowledgment")) for x in transfers), "C8 unacknowledged owner transfer")
    need(not transfers or transfers[-1]["to"] == e["owner"], "C8 owner differs from last transfer")
    # C4 state and terminal shape
    state, terminal, origin = e.get("state"), e.get("terminal_action"), e.get("terminal_origin")
    need(state in REVIEW_ACTIVE or state == "TERMINAL", "C4 unknown state")
    need((state == "TERMINAL") == (terminal is not None), "C4 terminal state/action mismatch")
    need(terminal is None or terminal in REVIEW_TERMINALS, "C4 unknown terminal action")
    tt = None
    if terminal is None:
        need(origin is None and e.get("terminal_time") is None and e.get("completion") is None,
             "C4 an ACTIVE entry has no terminal_origin, terminal_time or completion")
    else:
        need(origin in REVIEW_ORIGINS, "C4 terminal_origin is checkpoint or deadline")
        tt = when(e.get("terminal_time"), "C4 terminal entry needs terminal_time")
    requests, claims = e.get("requests"), e.get("claims")
    need(isinstance(requests, list) and isinstance(claims, list), "C2 requests and claims must be lists")
    if state == "DEFERRED":
        need(not requests and not claims and all(e.get(k) is None for k in ("deadline", "wake", "session")),
             "C1 DEFERRED entry has a request, claim, deadline, wake or session")
        need(text(e.get("deferred_at")) and text(e.get("blocked_by")), "C1 DEFERRED needs deferred_at and blocked_by")

    # C7 claims: bound key, one claim per action (never re-issued), known effect
    prefix = "|".join((e["project"], str(e["mr_iid"]), e["head"])) + "|"
    by_action = {}
    for c in claims:
        need(isinstance(c, dict) and isinstance(c.get("key"), str) and c["key"].startswith(prefix),
             "C7 claim key not bound to project/MR/head")
        parts = c["key"][len(prefix):].split("|")
        need(len(parts) == 2 and parts[0] == c.get("action") in CLAIM_ACTIONS and re.fullmatch(r"[1-9][0-9]*", parts[1]),
             "C7 claim key must be <project>|<mr>|<head>|<action>|<ordinal>")
        need(c.get("effect") in ("done", "uncertain-interrupted"), "C7 unknown claim effect")
        when(c.get("claimed_at"), "C7 claim needs claimed_at")
        need(c["action"] not in by_action, "C7 one claim per action: a claim is never duplicated or re-issued")
        by_action[c["action"]] = c
        if evidence is not None:
            need((evidence / relative(c.get("marker"))).exists(), "C7 claim marker missing: " + c["key"])
    uncertain = {a for a, c in by_action.items() if c["effect"] == "uncertain-interrupted"}
    need("request" not in uncertain or not requests,
         "C7 an uncertain-interrupted request claim allows no recorded request or resend")
    need("retry" not in uncertain or len(requests) == 1,
         "C7 an uncertain-interrupted retry claim allows no recorded retry or resend")
    need(not uncertain or terminal is not None or state == "UNKNOWN",
         "C7 an uncertain-interrupted claim keeps the entry UNKNOWN")

    # C2 requests, retry count and reason
    need(len(requests) <= 2, "C2 more than one retry")
    need(all(isinstance(r, dict) and r.get("method") in REQUEST_METHODS for r in requests),
         "C2 a note or unknown method is never a request")
    need(all(r.get("trigger_verified") is True for r in requests), "C2 a request is recorded only on a verified trigger")
    rtimes = [when(r.get("time"), "C2 request needs a time") for r in requests]
    need(e.get("retry_count") == max(len(requests) - 1, 0), "C2 retry_count does not match requests")
    reason, failed = e.get("retry_reason"), e.get("failed_session_id")
    need((len(requests) < 2) == (reason is None) and reason in (None, "provider-failure", "no-session"),
         "C2 retry needs exactly one reason: provider-failure or no-session")
    need(text(failed) if reason == "provider-failure" else failed is None,
         "C2 failed_session_id is recorded exactly for a provider-failure retry")
    for i, r in enumerate(requests):
        if r["method"] == "auto-push":
            need(i == 0 and e["mr_draft"] is False and r.get("claim") is None,
                 "C2 auto-push binds only the first request on a non-draft MR and takes no claim")
        else:
            c = by_action.get("request" if i == 0 else "retry")
            need(c is not None and c["effect"] == "done" and r.get("claim") == c["key"],
                 "C7 request without its matching done claim")
    # N1: every done request/retry claim has its recorded request (retry claims == retry_count)
    recorded = {"request": bool(requests) and requests[0]["method"] != "auto-push", "retry": len(requests) == 2}
    for action, present in recorded.items():
        need(by_action.get(action, {}).get("effect") != "done" or present,
             "C7 a done " + action + " claim needs its recorded request")

    # C3 one deadline from the first verified trigger (an auto-push's observed push)
    deadline = None
    if requests:
        anchor = rtimes[0]
        if requests[0]["method"] == "auto-push":
            observed = requests[0].get("push_observed_at")
            need(text(observed) and when(observed) == rtimes[0],
                 "C3 an auto-push request needs push_observed_at equal to its time")
            anchor = when(observed)
        need(text(e.get("deadline")) and when(e["deadline"]) == anchor + REVIEW_DEADLINE,
             "C3 deadline must equal the first verified trigger time + 1200 s")
        deadline = when(e["deadline"])
        need(all(t < deadline for t in rtimes[1:]), "C3 no retry at or after the deadline")
    else:
        need(e.get("deadline") is None and e.get("wake") is None, "C3 no deadline or wake before a recorded request")
    dc = by_action.get("deadline")
    if dc is not None:
        need(deadline is not None and when(dc["claimed_at"]) >= deadline,
             "C7 a deadline claim is taken only at or after the deadline")
    acted = origin == "deadline" or terminal == "REVIEW_UNAVAILABLE"
    need(acted == (dc is not None and dc["effect"] == "done"),
         "C7 a done deadline claim exactly when the deadline evaluation acted")

    # C6 one wake: identity and state
    wake = e.get("wake")
    if requests:
        need(isinstance(wake, dict) and wake.get("state") in WAKE_STATES, "C6 request without a wake state")
        if wake["state"] == "unavailable":
            need(all(wake.get(k) is None for k in ("id", "armed_at", "fired_at")), "C6 an unavailable wake was never armed")
        else:
            need(all(text(wake.get(k)) for k in ("mechanism", "proof", "id", "armed_at")),
                 "C6 wake mechanism, proof, id and armed_at not recorded")
            when(wake["armed_at"])
        need((wake["state"] == "fired") == (wake.get("fired_at") is not None),
             "C6 fired_at is recorded exactly when the wake fired")
        need(wake["state"] != "fired" or when(wake["fired_at"]) >= deadline, "C6 wake fired before the deadline")
        need(terminal is None or wake["state"] != "armed", "C6 terminal entry still has an armed wake")

    # C9 session: the current attempt's binding, never the FAILED prior session
    s = e.get("session")
    if s is not None:
        need(isinstance(s, dict) and text(s.get("id")) and s.get("binding") in SESSION_BINDINGS,
             "C9 session needs an id and binding bound or uncertain")
        need(requests and s.get("attempt") == len(requests), "C9 session.attempt must name the current attempt")
        need(s["id"] != failed, "C9 the current session is never the FAILED session that justified the retry")
    need(state not in ("REQUESTED", "SESSION_BOUND", "NO_SESSION") or requests, "C4 state " + str(state) + " needs a request")
    need(state != "UNKNOWN" or requests or "request" in uncertain,
         "C4 state UNKNOWN needs a request or an uncertain-interrupted first claim")
    need(state != "SESSION_BOUND" or (s is not None and s["binding"] == "bound"), "C4 state SESSION_BOUND needs a bound session")
    need(state not in ("REQUESTED", "NO_SESSION") or s is None, "C4 state REQUESTED or NO_SESSION has no session")
    need(state != "UNKNOWN" or s is None or s["binding"] == "uncertain", "C4 state UNKNOWN has no certain binding")

    # C5 terminal outcomes; reaching the deadline never implies a pass
    if terminal is None:
        return "active"
    if terminal == "REVIEW_UNAVAILABLE":
        need(deadline is not None and tt >= deadline,
             "C5 REVIEW_UNAVAILABLE only at or after this entry's deadline, whatever its origin")
    if origin == "deadline":
        need(terminal in ("REVIEW_UNAVAILABLE", "REVIEW_COMPLETE", "SUPERSEDED_HEAD"),
             "C5 a deadline evaluation yields only REVIEW_COMPLETE, SUPERSEDED_HEAD or REVIEW_UNAVAILABLE")
    completion = e.get("completion")
    if terminal == "REVIEW_COMPLETE":
        need(requests, "C5 REVIEW_COMPLETE needs a request")
        need(not uncertain, "C5 REVIEW_COMPLETE needs every claim resolved: an uncertain-interrupted claim is resolved only by a later lookup")
        need(s is not None and s["binding"] == "bound",
             "C5 REVIEW_COMPLETE never comes from an absent or uncertain session binding")
        need(isinstance(completion, dict) and completion.get("session_id") == s["id"]
             and completion.get("status") == "FINISHED" and completion.get("discussions_read") is True,
             "C5 REVIEW_COMPLETE records completion from the current attempt's bound session")
    else:
        need(completion is None, "C5 completion is recorded only for REVIEW_COMPLETE")
    return "terminal"


def validate_review_wake(record, evidence=None):
    entries = record.get("duo_review_requests") if isinstance(record, dict) else record
    need(isinstance(entries, list) and entries, "missing duo_review_requests entries")
    need(not any(True for _ in verdict_passes(entries)), "C5 no verdict-named field carries a pass value")
    scopes = [check_review_entry(x, evidence) for x in entries]
    identities = [(x["project"], x["mr_iid"], x["head"]) for x in entries]
    need(len(identities) == len(set(identities)), "C1 more than one entry per project/MR/head")
    for project, mr in {(p, m) for p, m, _ in identities}:
        same = [x for x in entries if (x["project"], x["mr_iid"]) == (project, mr)]
        need(sum(x["state"] == "DEFERRED" for x in same) <= 1, "C1 more than one DEFERRED entry per MR")
        need(sum(x["state"] not in ("DEFERRED", "TERMINAL") for x in same) <= 1,
             "C1 more than one active request per MR")
        need(all(not (x.get("terminal_origin") == "deadline" and x["terminal_action"] == "SUPERSEDED_HEAD")
                 or len(same) > 1 for x in same), "C5 SUPERSEDED_HEAD needs a newer entry for the MR")
    return {"ok": True, "scope": "active" if "active" in scopes else "terminal",
            "entries": len(entries), "semantic_review_required": True}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--dispatch", type=Path)
    group.add_argument("--review-wake", type=Path, help="JSON record with duo_review_requests entries")
    p.add_argument("--handback", type=Path)
    p.add_argument("--repo", type=Path)
    p.add_argument("--evidence-root", type=Path)
    args = p.parse_args()
    try:
        if args.review_wake is not None:
            need(args.handback is None, "--handback applies only to --dispatch")
            result = validate_review_wake(json.loads(args.review_wake.read_text()), args.evidence_root)
            print(json.dumps(result, sort_keys=True))
            return 0
        dispatch = json.loads(args.dispatch.read_text())
        handback = json.loads(args.handback.read_text()) if args.handback else None
        need(handback is None or (args.repo is not None and args.evidence_root is not None),
             "handback verification requires repo and evidence roots")
        result = validate(dispatch, handback, args.repo, args.evidence_root)
        if handback is not None:
            check_git_bindings(dispatch, handback, args.repo)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "scope": "unverified", "errors": [str(exc)]}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
