import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import subprocess
import sys

from check_delivery import validate, check_git_bindings, validate_review_wake


def sha(data):
    return hashlib.sha256(data).hexdigest()


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.code = b'func TestUpgrade() { assertReplayUnchanged() }\n'
        (self.root / 'proof.go').write_bytes(self.code)
        (self.root / 'run.log').write_bytes(b'TestUpgrade PASS\n')
        self.dispatch = {'source': 'a'*40, 'objective': 'prove genuine upgrade retry',
                         'role': 'test correction', 'phase': 'EP-2', 'unresolved': [],
                         'writable_paths': ['proof.go'],
                         'required_cases': [{'id': 'upgrade', 'expected': 'old request replays without writes'}]}
        self.handback = {'source': 'b'*40, 'dispatch_sha256': sha(json.dumps(
            self.dispatch, sort_keys=True, separators=(',', ':')).encode()),
            'outputs': [{'path': 'proof.go', 'sha256': sha(self.code)}],
            'cases': [{'id': 'upgrade', 'status': 'passed', 'selector': "go test -run '^TestUpgrade$'",
                       'assertion': {'path': 'proof.go', 'sha256': sha(self.code), 'excerpt': 'assertReplayUnchanged()'},
                       'evidence': {'path': 'run.log', 'sha256': sha(b'TestUpgrade PASS\n'), 'excerpt': 'TestUpgrade PASS'}}]}

    def run_check(self):
        return validate(self.dispatch, self.handback, self.root, self.root)

    def test_complete_dispatch_and_bound_handback(self):
        self.assertTrue(validate(self.dispatch)['ok'])
        result = self.run_check()
        self.assertTrue(result['ok'])
        self.assertTrue(result['semantic_review_required'])

    def test_no_artifact_is_not_a_successful_handback(self):
        self.handback['outputs'] = []
        with self.assertRaises(ValueError): self.run_check()

    def test_missing_duplicate_and_unknown_cases_rejected(self):
        for cases in ([], self.handback['cases']*2, [{'id': 'other'}]):
            self.handback['cases'] = cases
            with self.assertRaises(ValueError): self.run_check()

    def test_failed_unrun_and_unproven_never_become_pass(self):
        for outcome in ('failed', 'not_run', 'not_proven'):
            self.handback['cases'][0]['status'] = outcome
            self.assertFalse(self.run_check()['ok'])

    def test_missing_or_changed_evidence_is_rejected(self):
        (self.root/'run.log').write_text('different run')
        with self.assertRaises(ValueError): self.run_check()
        (self.root/'run.log').unlink()
        with self.assertRaises(ValueError): self.run_check()

    def test_assertion_must_exist_in_hash_bound_source(self):
        self.handback['cases'][0]['assertion']['excerpt'] = 'doesNotExist()'
        with self.assertRaises(ValueError): self.run_check()

    def test_outcome_excerpt_must_exist_in_bound_log(self):
        self.handback['cases'][0]['evidence']['excerpt'] = 'another test passed'
        with self.assertRaises(ValueError): self.run_check()

    def test_source_changes_invalidate_handback(self):
        (self.root/'proof.go').write_text('changed')
        with self.assertRaises(ValueError): self.run_check()

    def test_wrong_dispatch_binding_is_rejected(self):
        self.dispatch['required_cases'].append({'id':'second', 'expected':'reject explicit seats'})
        with self.assertRaises(ValueError): self.run_check()

    def test_unresolved_design_and_unbounded_paths_reject_dispatch(self):
        for field, value in (('unresolved', ['fixture unknown']), ('writable_paths', ['core/**']),
                             ('writable_paths', ['../outside']), ('required_cases', [])):
            dispatch = copy.deepcopy(self.dispatch); dispatch[field] = value
            with self.assertRaises(ValueError): validate(dispatch)

    def test_outside_output_and_symlink_evidence_are_rejected(self):
        self.handback['outputs'][0]['path'] = 'run.log'
        with self.assertRaises(ValueError): self.run_check()
        self.handback['outputs'][0]['path'] = 'proof.go'
        (self.root/'link.log').symlink_to(self.root/'run.log')
        self.handback['cases'][0]['evidence']['path'] = 'link.log'
        with self.assertRaises(ValueError): self.run_check()

    def test_committed_source_is_required_not_only_self_reported_hashes(self):
        def git(*args):
            return subprocess.check_output(['git', '-C', str(self.root), *args], stderr=subprocess.PIPE).decode().strip()
        git('init', '-q')
        git('add', 'proof.go')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture')
        self.handback['source'] = self.dispatch['source'] = git('rev-parse', 'HEAD')
        check_git_bindings(self.dispatch, self.handback, self.root)
        dirty = b'func TestUpgrade() { unrelatedAssertion() }\n'
        (self.root/'proof.go').write_bytes(dirty)
        self.handback['outputs'][0]['sha256'] = sha(dirty)
        self.handback['cases'][0]['assertion']['sha256'] = sha(dirty)
        with self.assertRaises(ValueError): check_git_bindings(self.dispatch, self.handback, self.root)
        self.handback['outputs'] = [{'path': 'untracked.go', 'sha256': sha(dirty)}]
        (self.root/'untracked.go').write_bytes(dirty)
        with self.assertRaises(subprocess.CalledProcessError): check_git_bindings(self.dispatch, self.handback, self.root)


H1, H2 = 'a'*40, 'b'*40
GUIDE = Path(__file__).resolve().parent.parent / 'references' / 'validation-integration.md'


def ts(minute, second=0, hour=10):
    return '2026-01-01T%02d:%02d:%02dZ' % (hour, minute, second)


def key(action, ordinal=1, head=H1):
    return 'group/project|7|%s|%s|%d' % (head, action, ordinal)


def claim(action, minute, second, ordinal=1, effect='done', head=H1):
    return {'key': key(action, ordinal, head), 'action': action, 'claimed_at': ts(minute, second),
            'effect': effect, 'marker': 'claims/%s-%d' % (action, ordinal)}


def draft_entry(head=H1):
    """Draft MR, no automatic start: exactly one reviewer assignment; its session bound."""
    return {'project': 'group/project', 'mr_iid': 7, 'head': head, 'owner': 'coordinator TASK-1',
            'owner_transfers': [], 'state': 'SESSION_BOUND', 'mr_draft': True,
            'requests': [{'time': ts(2), 'method': 'assignment', 'trigger_verified': True,
                          'claim': key('request', head=head)}],
            'session': {'id': 's1', 'status': 'RUNNING', 'lookup_time': ts(4), 'binding': 'bound', 'attempt': 1},
            'deadline': ts(22),
            'wake': {'mechanism': 'demonstrated session scheduler', 'proof': 'recorded demonstration',
                     'id': 'w1', 'armed_at': ts(3), 'state': 'armed'},
            'retry_count': 0, 'retry_reason': None, 'failed_session_id': None,
            'claims': [claim('request', 1, 30, head=head)],
            'terminal_action': None, 'terminal_time': None, 'terminal_origin': None}


def nondraft():
    """Non-draft MR with the reviewer assigned: the observed push is the trigger; no claim, no mutation."""
    e = draft_entry()
    e.update(mr_draft=False, claims=[], deadline=ts(20),
             requests=[{'time': ts(0), 'method': 'auto-push', 'trigger_verified': True, 'push_observed_at': ts(0)}])
    return e


def interrupted():
    """N4: the first request's claim was taken, the effect is unknown: ACTIVE, UNKNOWN, no request recorded."""
    e = draft_entry()
    e.update(state='UNKNOWN', requests=[], deadline=None, wake=None, session=None,
             claims=[claim('request', 1, 30, effect='uncertain-interrupted')])
    return e


def add_failed_retry(e, minute=7):
    """The single retry after bound session s1 was verified FAILED; the new attempt is not yet bound."""
    e['claims'].append(claim('retry', minute - 1, 30))
    e['requests'].append({'time': ts(minute), 'method': 'reassignment', 'trigger_verified': True, 'claim': key('retry')})
    e.update(retry_count=1, retry_reason='provider-failure', failed_session_id='s1', state='REQUESTED', session=None)
    return e


def rebound(e, sid='s2'):
    e['state'] = 'SESSION_BOUND'
    e['session'] = {'id': sid, 'status': 'RUNNING', 'binding': 'bound', 'attempt': len(e['requests'])}
    return e


def close(e, action, minute, second=0, origin='checkpoint', wake='cancelled'):
    e['state'], e['terminal_action'], e['terminal_time'], e['terminal_origin'] = 'TERMINAL', action, ts(minute, second), origin
    if e.get('wake') and e['wake']['state'] != 'unavailable':
        e['wake']['state'] = wake
    return e


def complete(e, minute=12, second=20, origin='checkpoint'):
    e['completion'] = {'session_id': e['session']['id'], 'status': 'FINISHED', 'discussions_read': True}
    return close(e, 'REVIEW_COMPLETE', minute, second, origin)


def deadline_unavailable():
    """The wake fired at the deadline; the deadline claim was taken; nothing backed: REVIEW_UNAVAILABLE."""
    e = draft_entry()
    e['claims'].append(claim('deadline', 22, 15))
    e['wake']['fired_at'] = ts(22, 10)
    return close(e, 'REVIEW_UNAVAILABLE', 22, 20, origin='deadline', wake='fired')


def guide_examples():
    section = GUIDE.read_text().split('## Bounded Duo recovery', 1)[1].split('\n## ', 1)[0]
    blocks = section.split('```json\n')[1:]
    return [json.loads(b.split('```', 1)[0]) for b in blocks]


class ReviewWakeTests(unittest.TestCase):
    """Record shape and local invariants only. Each negative names its exact invariant message."""

    def ok(self, *entries, evidence=None):
        return validate_review_wake({'duo_review_requests': list(entries)}, evidence)

    def bad(self, expect, *entries, evidence=None):
        self.assertTrue(isinstance(expect, str) and expect.startswith('^') and len(expect) > 12,
                        'a negative fixture must name its specific invariant message')
        with self.assertRaises((ValueError, TypeError, KeyError)) as caught:
            self.ok(*entries, evidence=evidence)
        self.assertRegex(str(caught.exception), expect)

    def test_active_record_without_terminal_action_passes(self):
        result = self.ok(draft_entry())
        self.assertEqual(result['scope'], 'active')
        self.assertTrue(result['semantic_review_required'])

    def test_exact_identifiers(self):
        for field, value, expect in (('head', 'a'*39, '^C1 head must be 40 hex'), ('mr_iid', '7', '^C1 missing mr_iid'),
                                     ('project', 'group|project', '^C1 missing project'),
                                     ('mr_draft', None, '^C1 mr_draft must be true or false')):
            e = draft_entry(); e[field] = value
            self.bad(expect, e)
        e = draft_entry(); e['claims'][0]['key'] = key('request', head=H2); e['requests'][0]['claim'] = key('request', head=H2)
        self.bad('^C7 claim key not bound to project/MR/head', e)
        e = draft_entry(); e['claims'][0]['key'] = key('request').replace('|1', '|one')
        self.bad('^C7 claim key must be', e)

    def test_auto_push_binds_without_a_claim(self):
        self.assertTrue(self.ok(nondraft())['ok'])
        e = draft_entry(); e['requests'][0]['method'] = 'auto-push'
        self.bad('^C2 auto-push binds only the first request on a non-draft MR', e)
        e = nondraft(); e['requests'][0]['claim'] = key('request')
        self.bad('^C2 auto-push binds only the first request on a non-draft MR and takes no claim', e)

    def test_n3_auto_push_deadline_anchored_to_observed_push(self):
        e = nondraft(); del e['requests'][0]['push_observed_at']
        self.bad('^C3 an auto-push request needs push_observed_at', e)
        e = nondraft(); e['requests'][0]['time'], e['deadline'] = ts(15), ts(35)  # shifted request time
        self.bad('^C3 an auto-push request needs push_observed_at equal to its time', e)
        e = nondraft(); e['deadline'] = ts(35)
        self.bad('^C3 deadline must equal the first verified trigger time', e)

    def test_deadline_is_first_trigger_plus_twenty_minutes_and_never_reset(self):
        e = draft_entry(); e['deadline'] = ts(25)
        self.bad('^C3 deadline must equal the first verified trigger time', e)
        e = add_failed_retry(draft_entry()); e['deadline'] = ts(27)  # reset to the retry time + 1200 s
        self.bad('^C3 deadline must equal the first verified trigger time', e)
        self.bad('^C3 no deadline or wake before a recorded request', dict(interrupted(), deadline=ts(22)))

    def test_retry_after_failed_bound_allows_exactly_one_retry(self):
        self.assertEqual(self.ok(add_failed_retry(draft_entry()))['scope'], 'active')
        self.assertTrue(self.ok(rebound(add_failed_retry(draft_entry())))['ok'])
        e = add_failed_retry(draft_entry()); e['requests'].pop()
        self.bad('^C2 retry_count does not match requests', e)
        e = add_failed_retry(draft_entry())
        e['requests'].append({'time': ts(9), 'method': 'reassignment', 'trigger_verified': True, 'claim': key('retry', 2)})
        e['retry_count'] = 2
        self.bad('^C2 more than one retry', e)
        e = add_failed_retry(draft_entry()); e['retry_reason'] = None
        self.bad('^C2 retry needs exactly one reason', e)
        e = add_failed_retry(draft_entry()); e['failed_session_id'] = None
        self.bad('^C2 failed_session_id is recorded exactly for a provider-failure retry', e)
        e = add_failed_retry(draft_entry()); e['retry_reason'] = 'no-session'
        self.bad('^C2 failed_session_id is recorded exactly for a provider-failure retry', e)
        e = add_failed_retry(draft_entry()); e['failed_session_id'] = None; e['retry_reason'] = 'no-session'
        self.assertTrue(self.ok(e)['ok'])

    def test_retry_at_or_after_deadline_fails(self):
        self.bad('^C3 no retry at or after the deadline', add_failed_retry(draft_entry(), minute=22))

    def test_note_or_unverified_trigger_is_never_a_request(self):
        e = draft_entry(); e['requests'].append({'time': ts(5), 'method': 'note', 'trigger_verified': True})
        self.bad('^C2 a note or unknown method is never a request', e)
        e = draft_entry(); e['requests'][0]['trigger_verified'] = False
        self.bad('^C2 a request is recorded only on a verified trigger', e)

    def test_request_needs_its_matching_done_claim(self):
        e = draft_entry(); e['claims'] = []
        self.bad('^C7 request without its matching done claim', e)
        e = draft_entry(); e['requests'][0]['claim'] = key('request', 2)
        self.bad('^C7 request without its matching done claim', e)

    def test_n1_done_claim_needs_its_recorded_request(self):
        e = nondraft(); e['claims'] = [claim('request', 1, 30)]
        self.bad('^C7 a done request claim needs its recorded request', e)
        e = draft_entry(); e['claims'].append(claim('retry', 5, 0))  # retry_count 0
        self.bad('^C7 a done retry claim needs its recorded request', e)
        d = self.deferred(); d['claims'] = [claim('request', 9, 10, head=H2)]
        self.bad('^C1 DEFERRED entry has a request, claim, deadline, wake or session', draft_entry(), d)

    def test_one_claim_per_action_never_reissued(self):
        e = draft_entry(); e['claims'].append(dict(e['claims'][0]))
        self.bad('^C7 one claim per action', e)
        e = draft_entry(); e['claims'].insert(0, claim('request', 1, 20, ordinal=2, effect='uncertain-interrupted'))
        self.bad('^C7 one claim per action', e)
        self.bad('^C7 unknown claim effect', dict(draft_entry(), claims=[dict(claim('request', 1, 30), effect='maybe')]))

    def test_n4_interrupted_first_claim_is_active_unknown_without_resend(self):
        self.assertEqual(self.ok(interrupted())['scope'], 'active')
        e = interrupted(); e['state'] = 'REQUESTED'
        self.bad('^C7 an uncertain-interrupted claim keeps the entry UNKNOWN', e)
        e = interrupted(); e['requests'] = draft_entry()['requests']  # a resend under the unresolved claim
        self.bad('^C7 an uncertain-interrupted request claim allows no recorded request or resend', e)
        e = interrupted(); e['claims'].append(claim('request', 2, 0, ordinal=2))
        self.bad('^C7 one claim per action', e)
        e = draft_entry(); e['claims'].append(claim('retry', 6, 0, effect='uncertain-interrupted'))
        self.bad('^C7 an uncertain-interrupted claim keeps the entry UNKNOWN', e)
        e.update(state='UNKNOWN', session=None)
        self.assertEqual(self.ok(e)['scope'], 'active')
        self.assertTrue(self.ok(close(interrupted(), 'MR_CLOSED', 9))['ok'])

    def test_state_must_agree_with_record(self):
        e = draft_entry(); e.update(requests=[], claims=[], deadline=None, wake=None, session=None)
        self.bad('^C4 state SESSION_BOUND needs a request', e)
        e = draft_entry(); e.update(requests=[], claims=[], deadline=None, wake=None, session=None, state='UNKNOWN')
        self.bad('^C4 state UNKNOWN needs a request or an uncertain-interrupted first claim', e)
        e = draft_entry(); e['session']['binding'] = 'uncertain'
        self.bad('^C4 state SESSION_BOUND needs a bound session', e)
        e = draft_entry(); e['state'] = 'NO_SESSION'
        self.bad('^C4 state REQUESTED or NO_SESSION has no session', e)
        e = draft_entry(); e['state'] = 'UNKNOWN'
        self.bad('^C4 state UNKNOWN has no certain binding', e)
        e = draft_entry(); e.update(requests=[], claims=[], deadline=None, wake=None, session=None,
                                   completion={'session_id': 's1', 'status': 'FINISHED', 'discussions_read': True})
        self.bad('^C5 REVIEW_COMPLETE needs a request', close(e, 'REVIEW_COMPLETE', 12))
        for origin in (None, 'scheduler'):
            self.bad('^C4 terminal_origin is checkpoint or deadline', close(draft_entry(), 'MR_CLOSED', 10, origin=origin))
        e = draft_entry(); e['terminal_time'] = ts(9)
        self.bad('^C4 an ACTIVE entry has no terminal_origin, terminal_time or completion', e)

    def test_session_names_the_current_attempt(self):
        e = draft_entry(); e['session']['binding'] = 'exact'
        self.bad('^C9 session needs an id and binding bound or uncertain', e)
        e = draft_entry(); e['session']['attempt'] = 2
        self.bad('^C9 session.attempt must name the current attempt', e)
        e = rebound(add_failed_retry(draft_entry())); e['session']['attempt'] = 1
        self.bad('^C9 session.attempt must name the current attempt', e)

    def test_n2_completion_only_from_current_attempt_session(self):
        self.assertEqual(self.ok(complete(rebound(add_failed_retry(draft_entry()))))['scope'], 'terminal')
        e = complete(rebound(add_failed_retry(draft_entry()), sid='s1'))  # the FAILED session as "current"
        self.bad('^C9 the current session is never the FAILED session that justified the retry', e)
        e = complete(rebound(add_failed_retry(draft_entry()))); e['completion']['session_id'] = 's1'
        self.bad("^C5 REVIEW_COMPLETE records completion from the current attempt's bound session", e)
        e = draft_entry(); e['session']['binding'] = 'uncertain'
        self.bad('^C5 REVIEW_COMPLETE never comes from an absent or uncertain session binding', complete(e))
        e = complete(draft_entry()); e['claims'].append(claim('retry', 6, 0, effect='uncertain-interrupted'))
        self.bad('^C5 REVIEW_COMPLETE needs every claim resolved', e)

    def test_completion_record_shape(self):
        self.assertEqual(self.ok(complete(draft_entry()))['scope'], 'terminal')
        e = complete(draft_entry()); e['completion']['discussions_read'] = False
        self.bad("^C5 REVIEW_COMPLETE records completion from the current attempt's bound session", e)
        e = close(draft_entry(), 'MR_CLOSED', 10); e['completion'] = {'session_id': 's1'}
        self.bad('^C5 completion is recorded only for REVIEW_COMPLETE', e)

    def test_deadline_evaluation_yields_review_unavailable(self):
        self.assertEqual(self.ok(deadline_unavailable())['scope'], 'terminal')
        for origin in ('deadline', 'checkpoint'):
            e = draft_entry(); e['wake'] = {'state': 'unavailable'}; e['claims'].append(claim('deadline', 25, 0))
            self.assertEqual(self.ok(close(e, 'REVIEW_UNAVAILABLE', 25, 10, origin=origin))['scope'], 'terminal')

    def test_premature_review_unavailable_fails_whatever_its_origin(self):
        for origin in ('deadline', 'checkpoint'):
            e = draft_entry(); e['wake'] = {'state': 'unavailable'}; e['claims'].append(claim('deadline', 22, 0))
            e = close(e, 'REVIEW_UNAVAILABLE', 22, 0, origin=origin); e['terminal_time'] = ts(21)
            self.bad('^C5 REVIEW_UNAVAILABLE only at or after', e)
        self.bad('^C5 a deadline evaluation yields only', close(dict(draft_entry(), claims=draft_entry()['claims'] +
                 [claim('deadline', 22, 0)]), 'MR_CLOSED', 23, origin='deadline'))

    def test_deadline_claim_exactly_when_the_evaluation_acted(self):
        e = deadline_unavailable(); e['claims'].pop()
        self.bad('^C7 a done deadline claim exactly when the deadline evaluation acted', e)
        e = deadline_unavailable(); e['claims'][-1]['claimed_at'] = ts(21, 50)
        self.bad('^C7 a deadline claim is taken only at or after the deadline', e)
        e = draft_entry(); e['claims'].append(claim('deadline', 23, 0))
        self.bad('^C7 a done deadline claim exactly when the deadline evaluation acted', e)

    def test_wake_identity_and_state(self):
        e = draft_entry(); e['wake']['proof'] = ''
        self.bad('^C6 wake mechanism, proof, id and armed_at not recorded', e)
        e = draft_entry(); e['wake'] = {'state': 'unavailable', 'id': 'w1'}
        self.bad('^C6 an unavailable wake was never armed', e)
        e = draft_entry(); e['wake'] = None
        self.bad('^C6 request without a wake state', e)
        e = deadline_unavailable(); del e['wake']['fired_at']
        self.bad('^C6 fired_at is recorded exactly when the wake fired', e)
        e = deadline_unavailable(); e['wake']['fired_at'] = ts(21, 10)
        self.bad('^C6 wake fired before the deadline', e)
        self.bad('^C6 terminal entry still has an armed wake', close(draft_entry(), 'MR_CLOSED', 10, wake='armed'))
        e = draft_entry(); e['wake']['state'] = 'lost'  # a lost wake on an ACTIVE record is valid
        self.assertEqual(self.ok(e)['scope'], 'active')
        e['claims'].append(claim('deadline', 25, 5))
        self.assertEqual(self.ok(close(e, 'REVIEW_UNAVAILABLE', 25, 10, origin='deadline', wake='lost'))['scope'], 'terminal')

    def test_no_verdict_field_carries_a_pass(self):
        e = deadline_unavailable(); e['terminal_action'] = 'PASS'
        self.bad('^C4 unknown terminal action', e)
        for extra in ({'review_passed': True}, {'verdict': 'Passed'}, {'notes': [{'result': 'APPROVED'}]}):
            self.bad('^C5 no verdict-named field carries a pass value', dict(deadline_unavailable(), **extra))
        # Free text is not scanned, and an owner-transfer acknowledgment may say approved.
        e = draft_entry(); e['events'] = [{'event': 'note', 'text': 'Duo review passed'}]
        self.assertTrue(self.ok(e)['ok'])
        e = draft_entry(); e['owner'] = 'coordinator TASK-2'
        e['owner_transfers'] = [{'from': 'coordinator TASK-1', 'to': 'coordinator TASK-2', 'time': ts(5),
                                 'acknowledgment': 'Approved in handoff record'}]
        self.assertTrue(self.ok(e)['ok'])

    def test_unacknowledged_owner_transfer_fails(self):
        e = draft_entry(); e['owner'] = 'coordinator TASK-3'
        e['owner_transfers'] = [{'from': 'coordinator TASK-1', 'to': 'coordinator TASK-2', 'time': ts(5),
                                 'acknowledgment': 'acknowledged in handoff record'}]
        self.bad('^C8 owner differs from last transfer', e)
        del e['owner_transfers'][0]['acknowledgment']
        self.bad('^C8 unacknowledged owner transfer', e)

    def deferred(self):
        return {'project': 'group/project', 'mr_iid': 7, 'head': H2, 'owner': 'coordinator TASK-1',
                'owner_transfers': [], 'state': 'DEFERRED', 'mr_draft': True, 'requests': [], 'session': None,
                'deadline': None, 'wake': None, 'retry_count': 0, 'retry_reason': None, 'failed_session_id': None,
                'claims': [], 'deferred_at': ts(9), 'blocked_by': 'prior head session live', 'terminal_action': None,
                'terminal_time': None, 'terminal_origin': None}

    def test_deferred_head_borrows_nothing(self):
        self.assertEqual(self.ok(draft_entry(), self.deferred())['scope'], 'active')
        for field, value in (('deadline', ts(22)), ('session', {'id': 's1', 'binding': 'bound', 'attempt': 1})):
            d = self.deferred(); d[field] = value
            self.bad('^C1 DEFERRED entry has a request, claim, deadline, wake or session', draft_entry(), d)
        d = self.deferred(); d['blocked_by'] = ''
        self.bad('^C1 DEFERRED needs deferred_at and blocked_by', draft_entry(), d)
        third = self.deferred(); third['head'] = 'c'*40
        self.bad('^C1 more than one DEFERRED entry per MR', draft_entry(), self.deferred(), third)

    def test_one_entry_and_one_active_request_per_mr(self):
        self.bad('^C1 more than one entry per project/MR/head', draft_entry(), draft_entry())
        self.bad('^C1 more than one active request per MR', draft_entry(), draft_entry(H2))

    def test_head_change_new_entry_has_its_own_clock(self):
        prior = close(draft_entry(), 'SUPERSEDED_HEAD', 8)
        new = draft_entry(H2)
        new['requests'][0]['time'], new['claims'][0]['claimed_at'] = ts(2, hour=11), ts(1, 30, hour=11)
        new['wake']['armed_at'], new['deadline'] = ts(3, hour=11), ts(22, hour=11)
        self.assertTrue(self.ok(prior, new)['ok'])
        new['deadline'] = prior['deadline']
        self.bad('^C3 deadline must equal the first verified trigger time', prior, new)
        lone = close(dict(draft_entry(), claims=draft_entry()['claims'] + [claim('deadline', 22, 5)]),
                     'SUPERSEDED_HEAD', 22, 10, origin='deadline')
        self.bad('^C5 SUPERSEDED_HEAD needs a newer entry for the MR', lone)

    def test_claim_markers_checked_with_evidence_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.bad('^C7 claim marker missing', draft_entry(), evidence=root)
            (root / 'claims' / 'request-1').mkdir(parents=True)
            self.assertTrue(self.ok(draft_entry(), evidence=root)['ok'])

    def test_guidance_worked_examples(self):
        """The guidance examples pass as written; its documented N1-N4 failing variants fail."""
        examples = guide_examples()
        self.assertEqual([self.ok(*x['duo_review_requests'])['scope'] for x in examples], ['terminal', 'active'])
        done, unknown = examples[0]['duo_review_requests'][0], examples[1]['duo_review_requests'][0]
        n1 = copy.deepcopy(unknown); n1['claims'][0]['effect'] = 'done'
        self.bad('^C7 a done request claim needs its recorded request', n1)
        n2 = copy.deepcopy(done); n2['retry_count'], n2['retry_reason'] = 1, 'provider-failure'
        n2['failed_session_id'] = n2['session']['id']
        n2['requests'].append({'time': '2026-01-01T10:07:00Z', 'method': 'reassignment', 'trigger_verified': True,
                               'claim': n2['claims'][0]['key'].replace('|request|', '|retry|')})
        n2['claims'].append(dict(n2['claims'][0], key=n2['requests'][1]['claim'], action='retry'))
        n2['session']['attempt'] = 2
        self.bad('^C9 the current session is never the FAILED session', n2)
        n3 = copy.deepcopy(done); n3['mr_draft'], n3['claims'] = False, []
        n3['requests'] = [{'time': '2026-01-01T10:02:00Z', 'method': 'auto-push', 'trigger_verified': True}]
        self.bad('^C3 an auto-push request needs push_observed_at', n3)
        n4 = copy.deepcopy(unknown); n4['requests'] = copy.deepcopy(done['requests'])
        self.bad('^C7 an uncertain-interrupted request claim allows no recorded request or resend', n4)

    def test_cli_review_wake_is_exclusive_with_dispatch(self):
        script = Path(__file__).resolve().parent / 'check_delivery.py'
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / 'record.json'
            record.write_text(json.dumps({'duo_review_requests': [draft_entry()]}))
            run = lambda *a: subprocess.run([sys.executable, '-I', str(script), *a], capture_output=True, text=True)
            done = run('--review-wake', str(record))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(json.loads(done.stdout)['scope'], 'active')
            self.assertNotEqual(run('--review-wake', str(record), '--dispatch', str(record)).returncode, 0)
            record.write_text(json.dumps({'duo_review_requests': [nondraft() | {'claims': [claim('request', 1, 30)]}]}))
            self.assertEqual(run('--review-wake', str(record)).returncode, 1)


if __name__ == '__main__': unittest.main()
