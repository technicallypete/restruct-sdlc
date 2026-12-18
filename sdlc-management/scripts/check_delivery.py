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


# --review-wake: offline invariants C1-C10 for bounded review-request records.
# Read-only; no provider call. Exit 0 is not acceptance and never means a review passed.
REVIEW_ACTIVE = {"DEFERRED", "REQUESTED", "SESSION_BOUND", "NO_SESSION", "UNKNOWN"}
REVIEW_TERMINALS = {"REVIEW_COMPLETE", "REVIEW_UNAVAILABLE", "SUPERSEDED_HEAD", "MR_CLOSED", "OWNER_STOP"}
REQUEST_METHODS = {"auto-push", "assignment", "reassignment"}
WAKE_STATES = {"armed", "fired", "cancelled", "lost", "unavailable"}
SETTLED = {"FINISHED", "FAILED"}  # any other or malformed status is live or possibly live
FORBIDDEN_VALUES = {"pass", "passed", "approved", "duo passed", "duo-passed"}
AFTER_TERMINAL = {"ignored", "late-finding-routed"}
REVIEW_DEADLINE = timedelta(seconds=1200)


def when(value):
    need(text(value), "missing timestamp")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    need(t.tzinfo is not None, "timestamp needs a UTC offset")
    return t


def strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


def check_review_entry(e, evidence=None):
    need(isinstance(e, dict), "review entry must be an object")
    need(text(e.get("project")) and "|" not in e["project"], "missing project")
    need(isinstance(e.get("mr_iid"), int), "missing mr_iid")
    need(re.fullmatch(r"[0-9a-f]{40}", str(e.get("head", ""))), "head must be 40 hex")
    state, terminal = e.get("state"), e.get("terminal_action")
    need(state in REVIEW_ACTIVE or state == "TERMINAL", "unknown state")
    need((state == "TERMINAL") == (terminal is not None), "C4 terminal state/action mismatch")
    need(terminal is None or terminal in REVIEW_TERMINALS, "C4 unknown terminal action")
    events, requests, claims = e.get("events"), e.get("requests"), e.get("claims")
    need(all(isinstance(x, list) for x in (events, requests, claims)), "events, requests and claims must be lists")
    need(all(isinstance(x, dict) and text(x.get("event")) for x in events), "malformed event")
    times = [when(x.get("time")) for x in events]
    need(times == sorted(times), "events must be append-only in time order")
    log = list(zip(events, times))

    def named(name, before=None, after=None):
        return [(x, t) for x, t in log if x["event"] == name
                and (before is None or t <= before) and (after is None or t > after)]

    # C9 owner and acknowledged transfers
    need(text(e.get("owner")), "C9 missing owner")
    transfers = e.get("owner_transfers", [])
    need(isinstance(transfers, list) and all(isinstance(x, dict) and all(text(x.get(k)) for k in
         ("from", "to", "time", "acknowledgment")) for x in transfers), "C9 unacknowledged owner transfer")
    need(len(named("owner-changed")) == len(transfers), "C9 owner change without an acknowledged transfer")
    need(not transfers or transfers[-1]["to"] == e["owner"], "C9 owner differs from last transfer")

    # C1 DEFERRED borrows nothing
    if state == "DEFERRED":
        need(not requests and all(e.get(k) is None for k in ("deadline", "wake", "session")),
             "C1 DEFERRED entry has a request, deadline, wake or session")
        need(text(e.get("deferred_at")) and text(e.get("blocked_by")), "C1 DEFERRED needs deferred_at and blocked_by")

    # C2/C3 requests, retry and own deadline
    need(len(requests) <= 2, "C2 more than one retry")
    need(all(isinstance(r, dict) and r.get("method") in REQUEST_METHODS for r in requests),
         "C2 a note or unknown method is never a request")
    rtimes = [when(r.get("time")) for r in requests]
    need(rtimes == sorted(rtimes), "requests out of order")
    need(e.get("retry_count") == max(len(requests) - 1, 0), "C2 retry_count does not match requests")
    reason = e.get("retry_reason")
    need((len(requests) < 2) == (reason is None) and reason in (None, "provider-failure", "no-session"),
         "C2 retry needs exactly one reason: provider-failure or no-session")
    if requests:
        need(e.get("deadline") is not None and when(e["deadline"]) == rtimes[0] + REVIEW_DEADLINE,
             "C3 deadline must equal this entry's own first request time + 1200 s")
    else:
        need(e.get("deadline") is None and e.get("wake") is None, "C3 no deadline or wake before a request")
    need(not named("deadline-changed") and not named("deadline-reset"), "C3 deadline never changes")
    need(all(r["method"] != "auto-push" or (i == 0 and e.get("mr_draft") is False) for i, r in enumerate(requests)),
         "auto-push binds only the first request on a non-draft MR")

    # C8 claims: unique keys, intent before effect, no automatic re-issue
    prefix = "|".join((e["project"], str(e["mr_iid"]), e["head"])) + "|"
    keys = [c.get("key") if isinstance(c, dict) else None for c in claims]
    need(len(keys) == len(set(keys)), "C8 duplicate claim key")
    by_key = {}
    for c in claims:
        need(isinstance(c, dict) and text(c.get("key")) and c["key"].startswith(prefix), "C8 claim key not bound to project/MR/head")
        parts = c["key"][len(prefix):].split("|")
        need(len(parts) == 2 and parts[0] == c.get("action") in ("request", "retry", "deadline"),
             "C8 claim key must be <project>|<mr>|<head>|<action>|<ordinal>")
        need(c.get("effect") in ("done", "uncertain-interrupted"), "C8 unknown claim effect")
        when(c.get("claimed_at"))
        if evidence is not None:
            need((evidence / relative(c.get("marker"))).exists(), "C8 claim marker missing: " + c["key"])
        by_key[c["key"]] = c
    for c in claims:
        same = [d for d in claims if d is not c and d["action"] == c["action"]]
        need(c["effect"] != "uncertain-interrupted" or
             all(when(d["claimed_at"]) < when(c["claimed_at"]) for d in same),
             "C8 uncertain-interrupted claim was re-issued")
        need(c["effect"] != "done" or not any(d["effect"] == "done" for d in same),
             "C8 duplicate claim for one side effect")

    def claimed(key, action, at):
        c = by_key.get(key)
        need(c is not None and c["action"] == action and c["effect"] == "done" and when(c["claimed_at"]) <= at,
             "C8 side effect without an earlier matching claim: " + action)

    # C10 look first; exactly two cases allow a mutation. At most the initial session
    # plus one session first seen after the single retry; a session without an ID is
    # UNCERTAIN, never absence.
    first_seen = {}
    for x, t in log:
        if x["event"] == "session-bound":
            ids = [x.get("session_id")]
        elif x["event"] == "sessions-listed":
            listed = x.get("head_sessions") or []
            need(isinstance(listed, list), "C10 malformed head_sessions is UNCERTAIN")
            ids = [s.get("id") if isinstance(s, dict) else None for s in listed]
        else:
            continue
        for sid in ids:
            need(text(sid), "C10 a session without an ID is UNCERTAIN, never absence")
            first_seen.setdefault(sid, t)
    order = sorted(first_seen, key=first_seen.get)
    need(len(order) <= 2, "C10 an unrelated third session on one head is refused")
    need(len(order) < 2 or (len(requests) == 2 and first_seen[order[1]] >= rtimes[1]),
         "C10 two sessions on one head without an attributable retry")
    for i, (r, rt) in enumerate(zip(requests, rtimes)):
        if r["method"] == "auto-push":
            continue
        claimed(r.get("claim"), "request" if i == 0 else "retry", rt)
        pushes = [t for x, t in log if x["event"] in ("push", "head-change") and t <= rt]
        listings = named("sessions-listed", before=rt, after=max(pushes) if pushes else None)
        need(listings, "C10 mutation without a session listing later than the latest push/head change")
        listing, lt = listings[-1]
        need(listing.get("ok") is True, "C10 listing failed or uncertain: UNKNOWN, no mutation")
        heads = listing.get("head_sessions")
        need(isinstance(heads, list) and all(isinstance(s, dict) for s in heads), "C10 listing lacks head_sessions")
        need(listing.get("live_for_mr") is False and all(s.get("status") in SETTLED for s in heads),
             "C10 live or possibly-live (unknown, malformed or uncertain status) session forbids any request")
        if i == 0 or reason == "no-session":
            need(heads == [], "C10 a session exists for this head: bind it, do not request again")
        if i == 1 and reason == "no-session":
            need(not named("session-bound", before=rt),
                 "C2 no-session retry on an entry with a bound session")
            need(requests[0].get("trigger_verified") is True and lt > rtimes[0],
                 "C2 no-session retry needs verified negative evidence at a later checkpoint, never elapsed time")
        if i == 1 and reason == "provider-failure":
            bound = {x.get("session_id") for x, _ in named("session-bound", before=lt)}
            need(len(heads) == 1 and heads[0].get("status") == "FAILED" and heads[0].get("id") in bound,
                 "C10 retry only after the bound session is verified terminal FAILED")

    # C6/C7 one wake, recorded mechanism, fired after the turn ended and at/after the deadline
    wake = e.get("wake")
    arms, fires = named("wake-armed"), named("wake-fired")
    need(len(arms) <= 1, "C6 more than one wake armed")
    need(len(fires) <= 1, "C6 more than one wake firing")
    if not requests:
        need(not arms and not fires, "C6 wake armed or fired without a request")
    else:
        need(isinstance(wake, dict) and wake.get("state") in WAKE_STATES, "C6 request without a wake state")
        if wake["state"] == "unavailable":
            need(not arms and not fires, "C6 unavailable wake was armed or fired")
        else:
            need(text(wake.get("mechanism")) and text(wake.get("proof")) and text(wake.get("id")),
                 "C6 wake mechanism, proof and id not recorded")
            need(len(arms) == 1 and arms[0][0].get("wake_id") == wake["id"] and arms[0][1] == when(wake.get("armed_at")),
                 "C6 exactly one arm matching the recorded wake id and time")
            need(all(x.get("wake_id") == wake["id"] for x, _ in fires), "C6 firing id differs from the armed wake id")
        need(bool(fires) == (wake["state"] == "fired"), "C6 wake state and firing events disagree")
        need(terminal is None or wake["state"] != "armed", "C6 terminal entry still has an armed wake")
        if wake["state"] == "lost":
            lost = named("wake-lost")
            need(lost, "C6 lost wake not recorded")
            need(named("checkpoint-evaluation", after=lost[0][1]) and not named("wake-armed", after=lost[0][1]),
                 "C6 lost wake is followed only by a checkpoint evaluation, never a re-arm")
        if wake["state"] == "fired":
            ft, at = fires[0][1], when(wake["armed_at"])
            need(any(at < t < ft for _, t in named("turn-ended")), "C7 no turn-ended between arming and firing")
            need(ft >= when(e["deadline"]), "C7 wake fired before the deadline")

    # C4/C5 one terminal action, never PASS
    terminals = named("terminal")
    if terminal is None:
        need(not terminals, "C4 terminal event on an active entry")
        return "active"
    tt = when(e.get("terminal_time"))
    need(len(terminals) == 1 and terminals[0][0].get("action") == terminal and terminals[0][1] == tt,
         "C4 exactly one terminal event matching terminal_action")
    need(all(x["event"] in AFTER_TERMINAL for x, t in log if t > tt),
         "C4 only ignored or late-finding-routed events after the terminal action")
    if terminal == "REVIEW_COMPLETE":
        binds = named("session-bound", before=tt)
        need(binds, "C5 REVIEW_COMPLETE needs an earlier exact-head session binding")
        bound_id, bt = binds[-1][0].get("session_id"), binds[-1][1]
        finished = [t for x, t in named("sessions-listed", before=tt, after=bt) if x.get("ok") is True and any(
                    s.get("id") == bound_id and s.get("status") == "FINISHED" for s in x.get("head_sessions") or [])]
        need(finished and named("discussions-read", before=tt, after=finished[0]),
             "C5 REVIEW_COMPLETE needs FINISHED evidence for the bound session after its binding, then discussions read")
    if e.get("terminal_origin") == "deadline":
        need(terminal in ("REVIEW_UNAVAILABLE", "REVIEW_COMPLETE", "SUPERSEDED_HEAD") and
             isinstance(wake, dict) and wake.get("state") == "fired",
             "C5 a deadline evaluation yields only a backed REVIEW_COMPLETE, SUPERSEDED_HEAD or REVIEW_UNAVAILABLE")
        need(any(c["action"] == "deadline" and c["effect"] == "done" and when(c["claimed_at"]) <= tt
                 for c in claims), "C8 deadline action without a claim")
    return "terminal"


def validate_review_wake(record, evidence=None):
    entries = record.get("duo_review_requests") if isinstance(record, dict) else record
    need(isinstance(entries, list) and entries, "missing duo_review_requests entries")
    need(not any(s.strip().lower() in FORBIDDEN_VALUES for s in strings(entries)),
         "C5 a review-request record never holds a PASS/approved value")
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
