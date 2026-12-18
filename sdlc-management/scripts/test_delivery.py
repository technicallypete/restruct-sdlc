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
S1_FINISHED = [{'id': 's1', 'status': 'FINISHED'}]


def ts(minute, second=0):
    return '2026-01-01T10:%02d:%02dZ' % (minute, second)


def ev(minute, second, name, **fields):
    return dict(time=ts(minute, second), event=name, **fields)


def key(action, ordinal=1, head=H1):
    return 'group/project|7|%s|%s|%d' % (head, action, ordinal)


def listing(minute, second, heads=(), live=False, ok=True):
    return ev(minute, second, 'sessions-listed', ok=ok, live_for_mr=live, head_sessions=list(heads))


def claim(action, minute, second, ordinal=1, effect='done', head=H1):
    return {'key': key(action, ordinal, head), 'action': action, 'claimed_at': ts(minute, second),
            'effect': effect, 'marker': 'claims/%s-%d' % (action, ordinal)}


def draft_entry(head=H1):
    """draft-push-no-auto: no auto session, so exactly one reviewer assignment."""
    return {'project': 'group/project', 'mr_iid': 7, 'head': head, 'owner': 'coordinator TASK-1',
            'owner_transfers': [], 'state': 'SESSION_BOUND', 'mr_draft': True,
            'requests': [{'time': ts(2), 'method': 'assignment', 'trigger_verified': True,
                          'claim': key('request', head=head)}],
            'session': {'id': 's1', 'status': 'RUNNING', 'lookup_time': ts(4), 'binding': 'bound'},
            'deadline': ts(22),
            'wake': {'mechanism': 'demonstrated session scheduler', 'proof': 'recorded demonstration',
                     'id': 'w1', 'armed_at': ts(3), 'state': 'armed'},
            'retry_count': 0, 'retry_reason': None,
            'claims': [claim('request', 1, 30, head=head)],
            'terminal_action': None, 'terminal_time': None, 'terminal_origin': None,
            'events': [ev(0, 0, 'push'), listing(1, 0), ev(3, 0, 'wake-armed', wake_id='w1'), ev(3, 30, 'turn-ended'),
                       ev(4, 0, 'session-bound', session_id='s1')]}


def unbound(e):
    """The same request with no session bound yet."""
    e['events'] = [x for x in e['events'] if x['event'] != 'session-bound']
    e['state'], e['session'] = 'REQUESTED', None
    return e


def unavailable(e):
    """No demonstrated wake mechanism: the deadline is evaluated at an owned checkpoint."""
    e['events'] = [x for x in e['events'] if x['event'] != 'wake-armed']
    e['wake'] = {'state': 'unavailable'}
    return e


def add_failed_retry(e, heads=({'id': 's1', 'status': 'FAILED'},), live=False, ok=True, minute=6):
    e['events'].append(listing(minute, 0, heads, live, ok))
    e['claims'].append(claim('retry', minute, 30))
    e['requests'].append({'time': ts(minute + 1), 'method': 'reassignment', 'trigger_verified': True,
                          'claim': key('retry')})
    e['retry_count'], e['retry_reason'] = 1, 'provider-failure'
    for h in heads:  # the session field mirrors the latest listing for its id
        if e.get('session') and isinstance(h, dict) and h.get('id') == e['session']['id']:
            e['session']['status'] = h.get('status')
    return e


def close(e, action, minute, second=0, origin='checkpoint', wake='cancelled'):
    e['state'], e['terminal_action'], e['terminal_time'], e['terminal_origin'] = 'TERMINAL', action, ts(minute, second), origin
    e['wake']['state'] = wake
    e['events'].append(ev(minute, second, 'terminal', action=action))
    return e


class ReviewWakeTests(unittest.TestCase):
    """Each negative names the exact invariant message it must fail with (no default pattern)."""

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

    def test_draft_push_no_auto_allows_exactly_one_assignment(self):
        self.assertTrue(self.ok(draft_entry())['ok'])
        e = draft_entry(); e['requests'][0]['method'] = 'auto-push'
        self.bad('^auto-push binds only the first request', e)

    def nondraft(self):
        e = draft_entry()
        e.update(mr_draft=False, state='SESSION_BOUND', claims=[], deadline=ts(20),
                 requests=[{'time': ts(0), 'method': 'auto-push', 'trigger_verified': True}])
        e['wake']['armed_at'] = ts(2, 30)
        e['events'] = [ev(0, 0, 'push'), listing(1, 0, [{'id': 's1', 'status': 'RUNNING'}], live=True),
                       ev(1, 10, 'session-bound', session_id='s1'), ev(2, 0, 'request-refused'),
                       ev(2, 30, 'wake-armed', wake_id='w1'), ev(2, 40, 'turn-ended')]
        return e

    def test_nondraft_push_autostart_binds_and_refuses_request(self):
        self.assertTrue(self.ok(self.nondraft())['ok'])

    def test_reassign_over_existing_session_fails(self):
        for reason, expect in (('provider-failure', '^C10 retry only after the bound session is verified terminal FAILED'),
                               ('no-session', '^C10 a session exists for this head')):
            e = self.nondraft()
            e['events'].append(listing(2, 50, S1_FINISHED))
            e['claims'].append(claim('retry', 2, 55))
            e['requests'].append({'time': ts(3), 'method': 'reassignment', 'claim': key('retry')})
            e['retry_count'], e['retry_reason'] = 1, reason
            self.bad(expect, e)

    def test_retry_after_failed_bound_allows_exactly_one_retry(self):
        e = add_failed_retry(draft_entry())
        self.assertEqual(self.ok(e)['scope'], 'active')
        dropped = copy.deepcopy(e); dropped['requests'].pop()
        self.bad('^C2 retry_count does not match requests', dropped)

    def test_retry_while_live_fails(self):
        self.bad('^C10 live or possibly-live', add_failed_retry(draft_entry(), live=True))
        self.bad('^C10 live or possibly-live', add_failed_retry(draft_entry(), heads=[{'id': 's1', 'status': 'RUNNING'}]))

    def test_retry_on_unknown_or_listing_failed_fails(self):
        self.bad('^C10 listing failed or uncertain', add_failed_retry(draft_entry(), ok=False))
        self.bad('^C10 live or possibly-live', add_failed_retry(draft_entry(), heads=[{'id': 's1', 'status': 'UNKNOWN'}]))
        e = add_failed_retry(draft_entry()); e['events'] = [x for x in e['events'] if x['time'] != ts(6)]
        self.bad('^C10 retry needs a session listing later than the first request', e)

    def test_failed_session_not_bound_to_this_request_cannot_retry(self):
        # Isolates the `id in bound` clause: s1 is FAILED but was never bound.
        self.bad('^C10 retry only after the bound session is verified terminal FAILED',
                 add_failed_retry(unbound(draft_entry())))
        self.bad('^C10 two sessions on one head without an attributable retry',
                 add_failed_retry(draft_entry(), heads=[{'id': 'other', 'status': 'FAILED'}]))

    def test_second_retry_fails(self):
        e = add_failed_retry(draft_entry())
        e['requests'].append({'time': ts(9), 'method': 'reassignment', 'claim': key('retry', 2)})
        e['retry_count'] = 2
        self.bad('^C2 more than one retry', e)

    def test_note_counted_as_request_fails(self):
        e = draft_entry(); e['requests'].append({'time': ts(5), 'method': 'note'})
        e['retry_count'], e['retry_reason'] = 1, 'no-session'
        self.bad('^C2 a note or unknown method is never a request', e)
        e = draft_entry(); e['events'].append(ev(5, 0, 'note'))
        self.assertTrue(self.ok(e)['ok'])

    def test_duplicate_claim_fails(self):
        e = draft_entry(); e['claims'].append(dict(e['claims'][0]))
        self.bad('^C8 duplicate claim key', e)
        e = draft_entry(); e['claims'].append(claim('request', 1, 40, ordinal=2))
        self.bad('^C8 duplicate claim for one side effect', e)

    def test_side_effect_without_earlier_claim_fails(self):
        e = draft_entry(); e['claims'] = []
        self.bad('^C8 side effect without an earlier matching claim', e)
        e = draft_entry(); e['claims'][0]['claimed_at'] = ts(2, 30)
        self.bad('^C8 side effect without an earlier matching claim', e)

    def test_uncertain_interrupted_claim_is_never_reissued(self):
        e = draft_entry()
        e['claims'] = [claim('request', 1, 20, effect='uncertain-interrupted'), claim('request', 1, 30, ordinal=2)]
        e['requests'][0]['claim'] = key('request', 2)
        self.bad('^C8 uncertain-interrupted claim was re-issued', e)

    def test_uncertain_interrupted_claim_keeps_request_unknown(self):
        e = draft_entry(); e['claims'].append(claim('request', 1, 40, ordinal=2, effect='uncertain-interrupted'))
        self.bad('^C8 an uncertain-interrupted claim leaves the request UNKNOWN: no further request', e)
        e = draft_entry(); e['claims'].append(claim('retry', 5, 0, effect='uncertain-interrupted'))
        self.bad('^C8 an uncertain-interrupted claim keeps the entry UNKNOWN', e)
        e['state'] = 'UNKNOWN'
        self.assertEqual(self.ok(e)['scope'], 'active')

    def test_state_must_agree_with_evidence(self):
        e = draft_entry(); e.update(requests=[], claims=[], deadline=None, wake=None, session=None)
        e['events'] = [ev(0, 0, 'push'), listing(1, 0)]
        self.bad('^C4 state SESSION_BOUND needs a request', e)
        e = unbound(draft_entry()); e['state'] = 'SESSION_BOUND'
        self.bad('^C4 state SESSION_BOUND needs a session-bound event', e)
        e = draft_entry(); e['state'] = 'NO_SESSION'
        self.bad('^C4 state NO_SESSION forbids a session-bound event', e)
        e = draft_entry(); e['session']['status'] = 'FINISHED'
        e.update(state='TERMINAL', terminal_action='REVIEW_COMPLETE', terminal_time=ts(12, 20), terminal_origin='checkpoint',
                 requests=[], claims=[], deadline=None, wake=None)
        e['events'] = [ev(0, 0, 'push'), listing(1, 0), ev(4, 0, 'session-bound', session_id='s1'),
                       listing(12, 0, S1_FINISHED), ev(12, 10, 'discussions-read'),
                       ev(12, 20, 'terminal', action='REVIEW_COMPLETE')]
        self.bad('^C5 REVIEW_COMPLETE needs a request', e)

    def no_session_retry(self):
        e = draft_entry(); e['state'], e['session'] = 'NO_SESSION', None
        e['events'] = [x for x in e['events'] if x['event'] != 'session-bound']
        e['events'].append(listing(8, 0))
        e['claims'].append(claim('retry', 8, 30))
        e['requests'].append({'time': ts(9), 'method': 'reassignment', 'claim': key('retry')})
        e['retry_count'], e['retry_reason'] = 1, 'no-session'
        return e

    def test_retry_on_verified_no_session_passes(self):
        self.assertTrue(self.ok(self.no_session_retry())['ok'])

    def test_elapsed_time_only_no_retry(self):
        e = self.no_session_retry(); e['events'] = [x for x in e['events'] if x['time'] != ts(8)]
        self.bad('^C2 no-session retry needs verified negative evidence', e)
        e = self.no_session_retry(); e['requests'][0]['trigger_verified'] = False
        self.bad('^C2 no-session retry needs verified negative evidence', e)

    def test_no_session_retry_on_bound_entry_fails(self):
        e = self.no_session_retry(); e['events'].insert(4, ev(4, 0, 'session-bound', session_id='s1'))
        self.bad('^C2 no-session retry on an entry with a bound session', e)

    def test_first_request_considers_every_listing_and_binding(self):
        e = draft_entry()
        e['events'] = [ev(0, 0, 'push'), listing(1, 0), ev(1, 30, 'session-bound', session_id='s1'),
                       ev(3, 0, 'wake-armed', wake_id='w1'), ev(3, 30, 'turn-ended')]
        self.bad('^C10 a session seen or bound for this head before the request refuses it', e)
        e = draft_entry(); e['events'].insert(1, listing(0, 30, [{'id': 's1', 'status': 'RUNNING'}], live=True))
        self.bad('^C10 a session seen or bound for this head before the request refuses it', e)

    def test_deadline_is_own_first_request_plus_twenty_minutes(self):
        e = draft_entry(); e['deadline'] = ts(25)
        self.bad('^C3 deadline must equal', e)
        e = draft_entry(); e['events'].append(ev(10, 0, 'deadline-reset'))
        self.bad('^C3 deadline never changes', e)

    def test_request_after_deadline_or_terminal_fails(self):
        e = add_failed_retry(draft_entry(), minute=30)
        self.bad('^C3 no request, retry or its claim at or after the deadline', e)
        e = close(add_failed_retry(draft_entry()), 'MR_CLOSED', 6, 45)
        self.bad('^C4 no request or claim after the terminal action', e)
        e = close(add_failed_retry(draft_entry()), 'SUPERSEDED_HEAD', 6, 20)
        self.bad('^C4 no request or claim after the terminal action', e)

    def test_duplicate_wake_fails(self):
        e = draft_entry(); e['events'].insert(3, ev(3, 10, 'wake-armed'))
        self.bad('^C6 more than one wake armed', e)

    def deadline_unavailable(self):
        e = draft_entry()
        e['claims'].append(claim('deadline', 22, 15))
        e['events'].append(ev(22, 10, 'wake-fired', wake_id='w1'))
        return close(e, 'REVIEW_UNAVAILABLE', 22, 20, origin='deadline', wake='fired')

    def test_deadline_wake_yields_review_unavailable(self):
        self.assertEqual(self.ok(self.deadline_unavailable())['scope'], 'terminal')

    def test_checkpoint_deadline_evaluation_without_scheduler_passes(self):
        for origin in ('deadline', 'checkpoint'):
            e = unavailable(draft_entry()); e['claims'].append(claim('deadline', 25, 0))
            self.assertEqual(self.ok(close(e, 'REVIEW_UNAVAILABLE', 25, 10, origin=origin, wake='unavailable'))['scope'],
                             'terminal')

    def test_premature_review_unavailable_fails_whatever_its_origin(self):
        self.bad('^C5 REVIEW_UNAVAILABLE only at or after', close(draft_entry(), 'REVIEW_UNAVAILABLE', 5))
        for origin in ('deadline', 'checkpoint'):
            e = close(unavailable(draft_entry()), 'REVIEW_UNAVAILABLE', 5, origin=origin, wake='unavailable')
            self.bad('^C5 REVIEW_UNAVAILABLE only at or after', e)
        for origin in (None, 'scheduler'):
            self.bad('^C4 terminal_origin is checkpoint or deadline', close(draft_entry(), 'MR_CLOSED', 10, origin=origin))

    def test_deadline_never_pass(self):
        e = self.deadline_unavailable(); e['events'].append(ev(23, 0, 'ignored', note='Duo passed'))
        self.bad('^C5 a review-request record never holds', e)
        e = self.deadline_unavailable(); e['terminal_action'] = e['events'][-1]['action'] = 'PASS'
        self.bad('^C5 a review-request record never holds', e)
        e = self.deadline_unavailable(); e['terminal_action'] = e['events'][-1]['action'] = 'REVIEW_COMPLETE'
        self.bad('^C5 REVIEW_COMPLETE needs FINISHED evidence', e)

    def test_pass_scan_is_case_insensitive_and_covers_keys(self):
        for note in ('Duo review passed', 'PASS: approved by Duo'):
            e = draft_entry(); e['events'].append(ev(5, 0, 'note', text=note))
            self.bad('^C5 a review-request record never holds', e)
        e = draft_entry(); e['review_passed'] = True
        self.bad('^C5 a review-request record never holds', e)
        e = draft_entry(); e['events'].append(ev(5, 0, 'note', text='no bypass, see password policy'))
        self.assertTrue(self.ok(e)['ok'])
        e = draft_entry(); e['owner'] = 'coordinator TASK-2'; e['events'].append(ev(5, 0, 'owner-changed'))
        e['owner_transfers'] = [{'from': 'coordinator TASK-1', 'to': 'coordinator TASK-2', 'time': ts(5),
                                 'acknowledgment': 'Approved in handoff record'}]
        self.assertTrue(self.ok(e)['ok'])

    def test_backed_completion_passes(self):
        # Fixture correction: the session field mirrors the latest listing (FINISHED), not a stale RUNNING.
        e = draft_entry(); e['session']['status'] = 'FINISHED'
        e['events'] += [listing(12, 0, S1_FINISHED), ev(12, 10, 'discussions-read')]
        self.assertTrue(self.ok(close(e, 'REVIEW_COMPLETE', 12, 20))['ok'])

    def test_finished_listing_at_binding_then_discussions_completes(self):
        e = draft_entry(); e['session']['status'] = 'FINISHED'
        e['events'] = [ev(0, 0, 'push'), listing(1, 0), ev(3, 0, 'wake-armed', wake_id='w1'), ev(3, 30, 'turn-ended'),
                       listing(15, 0, S1_FINISHED), ev(15, 1, 'session-bound', session_id='s1'),
                       ev(15, 2, 'discussions-read')]
        self.assertEqual(self.ok(close(e, 'REVIEW_COMPLETE', 15, 3))['scope'], 'terminal')
        # Formerly a negative: FINISHED listed just before the binding, discussions read afterwards.
        e = draft_entry(); e['session']['status'] = 'FINISHED'
        e['events'].insert(4, listing(3, 40, S1_FINISHED)); e['events'].append(ev(12, 10, 'discussions-read'))
        self.assertEqual(self.ok(close(e, 'REVIEW_COMPLETE', 12, 20))['scope'], 'terminal')

    def test_completion_evidence_must_follow_binding_then_discussions(self):
        e = draft_entry(); e['session']['status'] = 'FINISHED'
        e['events'] += [ev(12, 0, 'discussions-read'), listing(12, 10, S1_FINISHED)]
        self.bad('^C5 REVIEW_COMPLETE needs FINISHED evidence', close(e, 'REVIEW_COMPLETE', 12, 20))
        e = draft_entry(); e['session']['status'] = 'FINISHED'
        e['events'][4:4] = [listing(3, 40, S1_FINISHED), ev(3, 50, 'discussions-read')]
        self.bad('^C5 REVIEW_COMPLETE needs FINISHED evidence', close(e, 'REVIEW_COMPLETE', 12, 20))

    def test_wake_must_fire_after_turn_end_and_deadline(self):
        e = self.deadline_unavailable(); e['events'] = [x for x in e['events'] if x['event'] != 'turn-ended']
        self.bad('^C7 no turn-ended between arming and firing', e)
        e = draft_entry(); e['claims'].append(claim('deadline', 22, 15)); e['events'].append(ev(21, 10, 'wake-fired', wake_id='w1'))
        self.bad('^C7 wake fired before the deadline', close(e, 'REVIEW_UNAVAILABLE', 22, 20, origin='deadline', wake='fired'))
        e = self.deadline_unavailable(); e['claims'].pop()
        self.bad('^C8 deadline action without a deadline claim', e)
        e = self.deadline_unavailable(); e['claims'][-1]['claimed_at'] = ts(21, 50)
        self.bad('^C8 a deadline claim is taken only at or after the deadline', e)

    def test_duplicate_or_late_wake_after_terminal(self):
        e = self.deadline_unavailable(); e['events'].append(ev(24, 0, 'ignored', reason='duplicate/late wake'))
        self.assertTrue(self.ok(e)['ok'])
        e = self.deadline_unavailable(); e['events'].append(ev(24, 0, 'wake-fired'))
        self.bad('^C6 more than one wake firing', e)
        e = self.deadline_unavailable(); e['events'].append(ev(24, 0, 'terminal', action='REVIEW_UNAVAILABLE'))
        self.bad('^C4 exactly one terminal event', e)

    def test_head_changed_prior_terminal_new_entry_own_clock(self):
        prior = close(draft_entry(), 'SUPERSEDED_HEAD', 8)
        new = draft_entry(H2)
        for x in new['events']:
            x['time'] = x['time'].replace('T10:', 'T11:')
        for r in new['requests']:
            r['time'] = r['time'].replace('T10:', 'T11:')
        new['claims'][0]['claimed_at'] = new['claims'][0]['claimed_at'].replace('T10:', 'T11:')
        new['wake']['armed_at'] = new['wake']['armed_at'].replace('T10:', 'T11:')
        new['deadline'] = '2026-01-01T11:22:00Z'
        new['events'][0]['event'] = 'head-change'
        self.assertTrue(self.ok(prior, new)['ok'])
        new['deadline'] = prior['deadline']
        self.bad('^C3 deadline must equal', prior, new)

    def deferred(self):
        return {'project': 'group/project', 'mr_iid': 7, 'head': H2, 'owner': 'coordinator TASK-1',
                'owner_transfers': [], 'state': 'DEFERRED', 'mr_draft': True, 'requests': [], 'session': None,
                'deadline': None, 'wake': None, 'retry_count': 0, 'retry_reason': None, 'claims': [],
                'deferred_at': ts(9), 'blocked_by': 'prior head session live', 'terminal_action': None,
                'terminal_time': None, 'terminal_origin': None, 'events': [ev(9, 0, 'head-change'), ev(9, 5, 'deferred')]}

    def test_head_changed_while_prior_live_defers_without_borrowing(self):
        self.assertEqual(self.ok(draft_entry(), self.deferred())['scope'], 'active')
        d = self.deferred(); d['deadline'] = ts(22)
        self.bad('^C1 DEFERRED entry has a request, deadline, wake or session', draft_entry(), d)
        d = self.deferred(); d['session'] = {'id': 's1', 'status': 'RUNNING', 'binding': 'bound'}
        self.bad('^C1 DEFERRED entry has a request, deadline, wake or session', draft_entry(), d)
        third = self.deferred(); third['head'] = 'c'*40
        self.bad('^C1 more than one DEFERRED entry per MR', draft_entry(), self.deferred(), third)

    def test_one_entry_and_one_active_request_per_mr(self):
        self.bad('^C1 more than one entry per project/MR/head', draft_entry(), draft_entry())
        self.bad('^C1 more than one active request per MR', draft_entry(), draft_entry(H2))

    def test_closed_mr_is_terminal_with_no_retry(self):
        self.assertTrue(self.ok(close(draft_entry(), 'MR_CLOSED', 10))['ok'])
        e = close(draft_entry(), 'MR_CLOSED', 5); e['events'].append(listing(6, 0, [{'id': 's1', 'status': 'FAILED'}]))
        self.bad('^C4 only ignored or late-finding-routed events after the terminal', e)
        e = close(add_failed_retry(draft_entry()), 'MR_CLOSED', 6, 45)  # the retry request follows the close
        self.bad('^C4 no request or claim after the terminal action', e)

    def test_late_finding_after_deadline_action_is_routed(self):
        e = self.deadline_unavailable(); e['events'].append(ev(30, 0, 'late-finding-routed'))
        self.assertTrue(self.ok(e)['ok'])
        e = self.deadline_unavailable(); e['events'].append(ev(30, 0, 'request-refused'))
        self.bad('^C4 only ignored or late-finding-routed events after the terminal', e)

    def lost(self):
        e = draft_entry(); e['wake']['state'] = 'lost'; e['events'].append(ev(10, 0, 'wake-lost'))
        return e

    def test_lost_wake_falls_back_to_one_checkpoint_evaluation(self):
        e = self.lost(); e['events'].append(ev(25, 0, 'checkpoint-evaluation'))
        self.assertTrue(self.ok(e)['ok'])
        e['events'].append(ev(26, 0, 'wake-armed'))
        self.bad('^C6 lost wake is never re-armed', e)
        e = self.lost(); e['events'].append(ev(15, 0, 'checkpoint-evaluation'))
        self.bad('^C6 a checkpoint evaluation of the deadline happens at or after the deadline', e)
        e = self.lost(); e['events'] += [ev(25, 0, 'checkpoint-evaluation'), ev(26, 0, 'checkpoint-evaluation')]
        self.bad('^C6 more than one checkpoint evaluation', e)

    def test_active_lost_wake_before_deadline_passes(self):
        self.assertEqual(self.ok(self.lost())['scope'], 'active')
        e = self.lost(); e['as_of'] = ts(23)
        self.bad('^C6 lost wake past the deadline needs one checkpoint evaluation', e)

    def test_terminal_lost_wake_needs_checkpoint_evaluation(self):
        e = self.lost(); e['events'].append(ev(25, 0, 'checkpoint-evaluation')); e['claims'].append(claim('deadline', 25, 5))
        self.assertEqual(self.ok(close(e, 'REVIEW_UNAVAILABLE', 25, 10, origin='deadline', wake='lost'))['scope'], 'terminal')
        e = self.lost(); e['claims'].append(claim('deadline', 25, 5))
        self.bad('^C6 lost wake past the deadline needs one checkpoint evaluation',
                 close(e, 'REVIEW_UNAVAILABLE', 25, 10, origin='deadline', wake='lost'))

    def test_unproven_mechanism_is_recorded_unavailable(self):
        self.assertTrue(self.ok(unavailable(draft_entry()))['ok'])
        e = draft_entry(); e['wake']['proof'] = ''
        self.bad('^C6 wake mechanism, proof and id not recorded', e)

    def test_unacknowledged_owner_change_fails(self):
        e = draft_entry(); e['owner'] = 'coordinator TASK-2'
        e['events'].append(ev(5, 0, 'owner-changed'))
        self.bad('^C9 owner change without an acknowledged transfer', e)
        e['owner_transfers'] = [{'from': 'coordinator TASK-1', 'to': 'coordinator TASK-2', 'time': ts(5)}]
        self.bad('^C9 unacknowledged owner transfer', e)
        e['owner_transfers'][0]['acknowledgment'] = 'acknowledged in handoff record'
        self.assertTrue(self.ok(e)['ok'])

    def test_claim_markers_checked_with_evidence_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.bad('^C8 claim marker missing', draft_entry(), evidence=root)
            (root / 'claims' / 'request-1').mkdir(parents=True)
            self.assertTrue(self.ok(draft_entry(), evidence=root)['ok'])

    def test_no_session_retry_complete_trace_with_post_retry_binding(self):
        e = self.no_session_retry()
        e['events'].append(ev(10, 0, 'session-bound', session_id='s2'))
        e['state'] = 'SESSION_BOUND'
        e['session'] = {'id': 's2', 'status': 'RUNNING', 'lookup_time': ts(10), 'binding': 'bound'}
        self.assertTrue(self.ok(e)['ok'])
        e['events'] += [listing(15, 0, [{'id': 's2', 'status': 'FINISHED'}]), ev(15, 10, 'discussions-read')]
        e['session']['status'] = 'FINISHED'  # fixture correction: mirrors the latest listing
        self.assertEqual(self.ok(close(e, 'REVIEW_COMPLETE', 15, 20))['scope'], 'terminal')

    def failed_retry_rebound(self):
        e = add_failed_retry(draft_entry())
        e['events'].append(ev(8, 0, 'session-bound', session_id='s2'))
        e['session'] = {'id': 's2', 'status': 'RUNNING', 'lookup_time': ts(8), 'binding': 'bound'}
        return e

    def test_failed_retry_with_new_bound_session_passes(self):
        self.assertTrue(self.ok(self.failed_retry_rebound())['ok'])

    def test_session_field_agrees_with_events(self):
        e = draft_entry(); e['session']['id'] = 's9'
        self.bad('^C10 a bound session.id must equal the latest session-bound event', e)
        e = add_failed_retry(draft_entry()); e['session']['status'] = 'RUNNING'
        self.bad('^C10 session status differs from the latest listing for that id', e)
        e = draft_entry(); e['session']['binding'] = 'exact'
        self.bad('^C10 session binding must be bound or uncertain', e)
        e = draft_entry(); e['session'] = None
        self.bad('^C10 a session-bound event needs a recorded session', e)
        e = add_failed_retry(draft_entry()); e['session']['binding'] = 'uncertain'
        self.bad('^C10 the FAILED session justifying a retry needs a certain binding', e)

    def test_completion_needs_certain_binding_of_current_attempt(self):
        e = draft_entry(); e['session'] = {'id': 's1', 'status': 'FINISHED', 'binding': 'uncertain'}
        e['events'] += [listing(12, 0, S1_FINISHED), ev(12, 10, 'discussions-read')]
        self.bad('^C5 REVIEW_COMPLETE never comes from an absent or uncertain session binding',
                 close(e, 'REVIEW_COMPLETE', 12, 20))
        e = add_failed_retry(draft_entry())
        e['events'] += [listing(12, 0, S1_FINISHED), ev(12, 10, 'discussions-read')]
        e['session']['status'] = 'FINISHED'
        self.bad('^C5 REVIEW_COMPLETE must come from the session bound for the current attempt',
                 close(e, 'REVIEW_COMPLETE', 12, 20))

    def test_third_unrelated_session_fails(self):
        e = self.failed_retry_rebound()
        e['events'].append(listing(9, 0, [{'id': 's2', 'status': 'RUNNING'}, {'id': 's3', 'status': 'RUNNING'}], live=True))
        self.bad('^C10 an unrelated third session', e)

    def test_second_session_before_retry_fails(self):
        e = draft_entry()
        e['events'].append(listing(5, 0, [{'id': 's1', 'status': 'RUNNING'}, {'id': 's9', 'status': 'RUNNING'}], live=True))
        self.bad('^C10 two sessions on one head without an attributable retry', e)

    def test_completion_with_mismatched_session_id_fails(self):
        e = self.failed_retry_rebound()
        e['events'] += [listing(12, 0, S1_FINISHED), ev(12, 10, 'discussions-read')]
        self.bad('^C5 REVIEW_COMPLETE needs FINISHED evidence', close(e, 'REVIEW_COMPLETE', 12, 20))
        e = add_failed_retry(draft_entry())
        e['events'] += [listing(8, 0, [{'id': 's2', 'status': 'RUNNING'}], live=True),
                        listing(12, 0, [{'id': 's2', 'status': 'FINISHED'}]), ev(12, 10, 'discussions-read')]
        self.bad('^C5 REVIEW_COMPLETE must come from the session bound for the current attempt',
                 close(e, 'REVIEW_COMPLETE', 12, 20))

    def test_duplicate_wake_id_arm_or_firing_fails(self):
        e = draft_entry(); e['events'][2]['wake_id'] = 'w2'
        self.bad('^C6 exactly one arm matching', e)
        e = self.deadline_unavailable(); e['events'].insert(-1, ev(22, 12, 'wake-fired', wake_id='w1'))
        self.bad('^C6 more than one wake firing', e)
        e = self.deadline_unavailable(); e['events'][-2]['wake_id'] = 'w2'
        self.bad('^C6 firing id differs', e)
        e = draft_entry(); e['events'].append(ev(5, 0, 'wake-fired', wake_id='w1'))
        self.bad('^C6 wake state and firing events disagree', e)

    def test_malformed_status_is_uncertain(self):
        for heads in ([{'id': 's1', 'status': None}], [{'id': 's1', 'status': 'failed?'}]):
            self.bad('^C10 live or possibly-live', add_failed_retry(draft_entry(), heads=heads))
        self.bad('^C10 a session without an ID is UNCERTAIN', add_failed_retry(draft_entry(), heads=[{'status': 'FAILED'}]))
        e = draft_entry(); e['events'][1]['head_sessions'] = [{'id': 's1', 'status': 'BOGUS'}]
        self.bad('^C10 live or possibly-live', e)

    def test_real_shaped_lifecycle_trace_passes(self):
        """Synthetic ids only: push auto-start on a non-draft MR, bind, wake armed and fired,
        listing shows FINISHED for the bound session, discussions read, REVIEW_COMPLETE."""
        sid, wid, head = 'session-synthetic-0001', 'wake-synthetic-0001', 'c'*40
        entry = {'project': 'group/project', 'mr_iid': 7, 'head': head, 'owner': 'coordinator TASK-1',
                 'owner_transfers': [], 'state': 'TERMINAL', 'mr_draft': False,
                 'requests': [{'time': ts(0), 'method': 'auto-push', 'trigger_verified': True}],
                 'session': {'id': sid, 'status': 'FINISHED', 'lookup_time': ts(20, 15), 'binding': 'bound'},
                 'deadline': ts(20),
                 'wake': {'mechanism': 'synthetic demonstrated scheduler', 'proof': 'synthetic proof record',
                          'id': wid, 'armed_at': ts(1, 30), 'state': 'fired'},
                 'retry_count': 0, 'retry_reason': None, 'claims': [claim('deadline', 20, 10, head=head)],
                 'terminal_action': 'REVIEW_COMPLETE', 'terminal_time': ts(20, 40), 'terminal_origin': 'deadline',
                 'events': [ev(0, 0, 'push'), listing(1, 0, [{'id': sid, 'status': 'RUNNING'}], live=True),
                            ev(1, 10, 'session-bound', session_id=sid), ev(1, 30, 'wake-armed', wake_id=wid),
                            ev(1, 40, 'turn-ended'), ev(20, 5, 'wake-fired', wake_id=wid),
                            listing(20, 15, [{'id': sid, 'status': 'FINISHED'}]), ev(20, 30, 'discussions-read'),
                            ev(20, 40, 'terminal', action='REVIEW_COMPLETE')]}
        self.assertEqual(self.ok(entry)['scope'], 'terminal')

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
            record.write_text(json.dumps({'duo_review_requests': [add_failed_retry(draft_entry(), live=True)]}))
            self.assertEqual(run('--review-wake', str(record)).returncode, 1)


if __name__ == '__main__': unittest.main()
