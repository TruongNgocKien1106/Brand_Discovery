"""Offline regression for human-approved BKB handoff preview/export, not publication."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from brand_discovery.bkb_handoff import BkbHandoffDrafts
from brand_discovery.review_queue import PendingBrandReviews

CSV = ('brand_id,name,logo_count,logo_files\n'
       'lookup:Q364,GitHub,0,"[]"\n'
       'lookup:Q169925,Mozilla Corporation,0,"[]"\n').encode()


def observed(snapshot_sha):
    return {
        'retrieved_url': 'https://www.python.org/',
        'retrieved_at_utc': '2026-11-20T01:54:59Z',
        'website_html_sha256': 'a'*64,
        'reference_bkb': {'csv_sha256': snapshot_sha},
        'precheck': {'status': 'NOT_FOUND'},
        'recognition': {'identity_verified': False},
        'handoff': {'ready_for_staging': False},
        'discovery': {'status': 'EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION',
                      'candidate_profile': {'name_hint': 'Python.org', 'description_hint': 'Untrusted claim'}},
        'online_search': {'status': 'SEARCHED',
                          'entity_resolution': {'primary_entity_qid': 'Q28865'},
                          'entities': [{'wikidata_id': 'Q28865', 'label': 'Python',
                                        'official_website_claims': ['https://www.python.org/']}]},
    }


def proposed(**extras):
    default = {'action': 'CREATE_BRAND', 'name': 'Python.org', 'kind': 'OTHER',
               'website': 'https://www.python.org/', 'qid': 'Q28865',
               'aliases': 'Python, PyLang', 'logo': '', 'brand_id': '',
               'note': 'Human proposal; additional independent verification required',
               'ack': 'yes'}
    default.update(extras)
    return default


class HandoffTests(unittest.TestCase):
    def setUp(self):
        context = tempfile.TemporaryDirectory()
        self.addCleanup(context.cleanup)
        self.root = Path(context.name)
        self.bkb = self.root/'Input_BIR'/'BKB'/'brands_summary.csv'
        self.bkb.parent.mkdir(parents=True)
        self.bkb.write_bytes(CSV)
        self.queue = PendingBrandReviews(self.root)
        self.queue.collect(observed(hashlib.sha256(CSV).hexdigest()))
        self.ident = self.queue.pending()['candidates'][0]['candidate_id']
        self.handoff = BkbHandoffDrafts(self.queue)

    def approve(self):
        self.queue.decide(self.ident, 'approve', 'Review only, further verification required')

    def test_unapproved_or_rejected_cannot_prepare(self):
        """TestId=TC-UC-005-S02-001: unverified pending or rejected never enters handoff."""
        with self.assertRaisesRegex(ValueError, 'REQUIRES_APPROVED'):
            self.handoff.preview(self.ident, proposed())
        self.queue.decide(self.ident, 'reject', 'Not an eligible brand')
        with self.assertRaisesRegex(ValueError, 'REQUIRES_APPROVED'):
            self.handoff.preview(self.ident, proposed())
        self.assertFalse(self.handoff.directory.exists())
        self.assertEqual(self.bkb.read_bytes(), CSV)

    def test_new_brand_draft_immutable_and_idempotent(self):
        """TestId=TC-UC-005-S02-002: explicit export produces only an unverified JSON request."""
        self.approve()
        fields = proposed()
        p = self.handoff.preview(self.ident, fields)
        self.assertFalse(self.handoff.directory.exists())
        self.assertFalse(p['request']['controls']['publication_authorized'])
        self.assertEqual(p['request']['proposal']['aliases_operator_claim'], ['Python', 'PyLang'])
        result = self.handoff.export(self.ident, fields, p['preview_sha256'])
        self.assertEqual(result['status'], 'EXPORTED_UNVERIFIED_DRAFT')
        exported = self.handoff.existing(self.ident)
        self.assertEqual(exported, p['request'])
        self.assertEqual(self.handoff.export(self.ident, fields, p['preview_sha256'])['status'], 'ALREADY_EXPORTED')
        self.assertEqual(self.bkb.read_bytes(), CSV)
        self.assertEqual(self.queue.load()['candidates'][0]['review_status'], 'APPROVED_FOR_FURTHER_VERIFICATION')
        self.assertFalse(exported['controls']['identity_verified'])
        self.assertFalse(exported['controls']['bkb_mutated'])

    def test_link_requires_real_bkb_target_and_is_not_merger(self):
        """TestId=TC-UC-005-S02-003: link must target a real Brand ID and remains advisory."""
        self.approve()
        with self.assertRaisesRegex(ValueError, 'REQUIRES_BRAND_ID'):
            self.handoff.preview(self.ident, proposed(action='LINK_EXISTING'))
        with self.assertRaisesRegex(ValueError, 'TARGET_BRAND_NOT_IN_BKB'):
            self.handoff.preview(self.ident, proposed(action='LINK_EXISTING',brand_id='lookup:Q1234567'))
        p = self.handoff.preview(self.ident, proposed(action='LINK_EXISTING',brand_id='lookup:Q364'))
        self.assertEqual(p['request']['proposal']['existing_brand_name'], 'GitHub')
        self.assertFalse(p['request']['controls']['publication_authorized'])
        self.assertEqual(self.bkb.read_bytes(), CSV)

    def test_duplicate_qid_or_changed_bkb_denies_new_request(self):
        """TestId=TC-UC-005-S02-004: QID collisions and stale snapshot fail closed."""
        self.approve()
        with self.assertRaisesRegex(ValueError, 'QID_ALREADY_IN_BKB'):
            self.handoff.preview(self.ident, proposed(qid='Q364'))
        original = self.handoff.preview(self.ident, proposed())
        self.bkb.write_bytes(CSV + b'lookup:Q33,Another,0,"[]"\n')
        with self.assertRaisesRegex(ValueError, 'STALE_BKB_SNAPSHOT'):
            self.handoff.export(self.ident, proposed(), original['preview_sha256'])
        self.assertFalse(self.handoff.directory.exists())

    def test_preview_tampering_and_conflicting_exports_denied(self):
        """TestId=TC-UC-005-S02-005: confirm is bound to preview and cannot overwrite export."""
        self.approve()
        fields = proposed()
        p = self.handoff.preview(self.ident, fields)
        with self.assertRaisesRegex(ValueError, 'PREVIEW_STALE'):
            self.handoff.export(self.ident, proposed(name='Python Software'), p['preview_sha256'])
        self.handoff.export(self.ident, fields, p['preview_sha256'])
        altered = proposed(name='Python.org Community')
        other = self.handoff.preview(self.ident, altered)
        with self.assertRaisesRegex(ValueError, 'DIFFERENT_PROPOSAL'):
            self.handoff.export(self.ident, altered, other['preview_sha256'])
        self.assertEqual(self.handoff.existing(self.ident), p['request'])

    def test_symlinked_output_destination_denied(self):
        """TestId=TC-UC-005-S02-006: no redirected output or write into frozen sources."""
        self.approve()
        target = self.root/'Input_BIR'/'BKB'
        (self.root/'output'/'bkb_change_requests').symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'REDIRECT_DENIED'):
            self.handoff.preview(self.ident, proposed())
        self.assertEqual(self.bkb.read_bytes(), CSV)
        self.assertEqual(list(target.iterdir()), [self.bkb])

    def test_validation_rejects_unsafe_url_and_missing_ack(self):
        """TestId=TC-UC-005-S02-007: bounded, explicit inputs, no user claim equals verification."""
        self.approve()
        with self.assertRaisesRegex(ValueError, 'ACK_REQUIRED'):
            self.handoff.preview(self.ident, proposed(ack=''))
        with self.assertRaises(ValueError):
            self.handoff.preview(self.ident, proposed(website='http://localhost/'))
        with self.assertRaisesRegex(ValueError, 'INVALID_ENTITY_KIND'):
            self.handoff.preview(self.ident, proposed(kind='PROGRAMMING_LANGUAGE'))
        with self.assertRaisesRegex(ValueError, 'NEW_BRAND_MUST_NOT_CLAIM_ID'):
            self.handoff.preview(self.ident, proposed(brand_id='lookup:Q4'))

if __name__ == '__main__':
    unittest.main()
