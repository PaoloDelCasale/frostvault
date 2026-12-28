"""Fixed #425 alert contracts; database cases run on disposable PostgreSQL in CI."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import patch

from app.config import settings
from app.services import notifications as inbox
from app.services import protection_notifications as monitor
from app.services.source_layout import VaultLocalAccess
from tests.fixtures import FrostVaultTestCase, seed_job, seed_vault
from tests import catalog_probe


def monitor_vault(connection, vault, *, now):
    """Observe one Vault and write its Problems, in the caller's transaction."""
    monitor.publish_vault_problems(connection, monitor.observe_vault(connection, vault, now=now))

NOW = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)

ONLINE = VaultLocalAccess(True, True, None, 'ok')


class WeeklySummaryDateTests(unittest.TestCase):
    """#676: email dates are local date and time in the notification language."""
    SUMMARY = {'metadata_backup_verification': {
        'last_verified': {'id': 4, 'created_at': '2026-11-15T13:00:00+00:00',
                          'verified_at': '2026-11-15T13:30:00+00:00'},
        'latest': {'id': 5, 'created_at': '2026-11-15T15:05:00+00:00'},
        'next_verification_at': '2026-11-16T13:30:00+00:00'},
        'vaults': [{'vault_id': 9, 'name': 'Foto', 'last_scan': '2026-11-15T13:30:00Z', 'last_audit': None,
                    'manual_upload': False}]}

    def render(self, tz, locale, render=inbox.render_weekly_summary_details):
        env = {key: value for key, value in os.environ.items() if key != 'TZ'}
        if tz is not None:
            env['TZ'] = tz
        with patch.dict(os.environ, env, clear=True):
            return render(self.SUMMARY, locale=locale)

    def test_dates_use_the_tz_zone_in_each_language(self):
        it = self.render('Europe/Rome', 'it')
        en = self.render('Europe/Rome', 'en')
        self.assertIn('n. 4 del 15 nov 2026, 14:00, verificato il 15 nov 2026, 14:30', it)
        self.assertIn('n. 5 del 15 nov 2026, 16:05, verifica prevista 16 nov 2026, 14:30', it)
        self.assertIn('Foto: ultima scansione riuscita 15 nov 2026, 14:30, ultimo controllo del cloud —', it)
        self.assertIn('no. 4 from 15 Nov 2026, 14:00, verified 15 Nov 2026, 14:30', en)
        self.assertIn('Foto: last successful scan 15 Nov 2026, 14:30, last cloud check —', en)
        self.assertNotIn('2026-11-15T', it + en)

    def test_missing_or_invalid_tz_falls_back_to_labelled_utc(self):
        for tz in (None, '', 'Not/AZone', '../etc/passwd'):
            with self.subTest(tz=tz):
                it = self.render(tz, 'it')
                self.assertIn('n. 4 del 15 nov 2026, 13:00 UTC, verificato il 15 nov 2026, 13:30 UTC', it)
                self.assertIn('Nov 2026, 13:30 UTC', self.render(tz, 'en'))


class DelayRuleTests(unittest.TestCase):
    def row(self, hours=3, *, moving=False):
        return {'pending_since': (NOW-timedelta(hours=hours)).isoformat(),
                'content_observed_at': (NOW-timedelta(seconds=10) if moving else NOW-timedelta(hours=hours)).isoformat(),
                'mtime_ns': int((NOW-timedelta(seconds=10) if moving else NOW-timedelta(hours=hours)).timestamp()*1e9)}

    def counts(self, rows, progress=None):
        return monitor.delay_counts(rows, now=NOW, last_progress=progress, stability_seconds=300)

    def test_stall_requires_two_hours_after_stability_not_import_start(self):
        self.assertEqual(self.counts([self.row(2)])['stalled'], 0)
        self.assertEqual(self.counts([self.row(3)])['stalled'], 1)

    def test_large_import_advancing_has_no_alert_but_24_hour_ceiling_remains(self):
        progress = (NOW-timedelta(minutes=30)).isoformat()
        for age, expected in ((8, 0), (25, 1)):
            with self.subTest(age=age):
                counts = self.counts([self.row(age)], progress)
                self.assertEqual(counts['stalled'], 0)
                self.assertEqual(counts['overdue'], expected)

    def test_never_stable_is_not_an_upload_error_and_does_not_restart_24h_age(self):
        self.assertEqual(self.counts([self.row(8, moving=True)])['stalled'], 0)
        counts = self.counts([self.row(25, moving=True)])
        self.assertEqual(counts, {'pending': 1, 'overdue': 1, 'unstable': 1, 'stalled': 0})

    def test_a_future_mtime_is_not_counted_as_not_stabilizing(self):
        """#878: content unchanged since its observation is stable, whatever its mtime says."""
        row = self.row(25)
        row['mtime_ns'] = int((NOW+timedelta(days=4)).timestamp()*1e9)
        self.assertEqual(self.counts([row]), {'pending': 1, 'overdue': 1, 'unstable': 0, 'stalled': 1})
        row['content_observed_at'] = (NOW-timedelta(seconds=10)).isoformat()
        self.assertEqual(self.counts([row])['unstable'], 1)

    def test_empty_queue_and_recent_arrivals_do_not_alert(self):
        self.assertEqual(self.counts([])['stalled'], 0)
        self.assertEqual(self.counts([self.row(.5)])['stalled'], 0)

    def test_summary_renders_dates_states_and_metrics_in_both_languages(self):
        data = {'states': {'pending': 3, 'protected': 2, 'problem': 1, 'unconfirmed': 4, 'cloud_only': 5},
                'last_verified_backup': '2026-11-02', 'open_problems': 2,
                'freed_bytes': 2*1024**3, 'freed_files': 6, 'cleanup_blocked': 1,
                'monthly_cost_estimate': 1.23, 'currency': 'EUR',
                'vaults': [{'vault_id': 9, 'last_scan': 'scan-date', 'last_audit': 'audit-date', 'manual_upload': True}]}
        en = inbox.render_weekly_summary(data, locale='en')
        it = inbox.render_weekly_summary(data, locale='it')
        # #654: the same binary units and currency format as the SPA.
        self.assertIn('Estimated cost: €1.23 per month.', en)
        self.assertIn('Costo stimato: 1,23 € al mese.', it)
        self.assertIn('3 files waiting to be uploaded', en)
        self.assertIn('2 file protetti, 5 solo nel cloud.', it)
        details_en = inbox.render_weekly_summary_details(data, locale='en')
        details_it = inbox.render_weekly_summary_details(data, locale='it')
        for text in (details_en, details_it):
            for value in ('scan-date', 'audit-date', 'Vault 9'):
                self.assertIn(value, text)
        self.assertIn('Last verified backup: 2 Nov 2026', details_en)
        self.assertIn('Ultimo backup verificato: 2 nov 2026', details_it)
        self.assertIn('6 files, 2.0 GiB', details_en)
        self.assertIn('6 file, 2,0 GiB', details_it)
        self.assertIn('caricamento manuale', details_it)


class ShortSummaryTests(unittest.TestCase):
    """#904: the summary says whether all is well, then names only what is not."""

    def summary(self, **changes):
        return {'states': {'protected': 1234}, 'last_verified_backup': '2026-11-02', 'open_problems': 0,
                'problems': [], 'cleanup_blocked': 0, 'monthly_cost_estimate': 1.23, 'currency': 'EUR',
                'vaults': [{'vault_id': 9, 'name': 'Foto', 'last_scan': None, 'last_audit': None}], **changes}

    def problem(self, **changes):
        return {'event': 'file_unreadable', 'vault_id': 9, 'vault_name': 'Foto',
                'body_key': 'notification.file_unreadable.body',
                'message_params': {'path': 'a.txt', 'component': ''}, **changes}

    def test_a_good_week_is_three_short_lines(self):
        self.assertEqual(inbox.render_weekly_summary(self.summary(), locale='it'),
                         'Tutto in ordine.\n1.234 file protetti.\nCosto stimato: 1,23 € al mese.')
        self.assertEqual(inbox.render_weekly_summary(self.summary(), locale='en'),
                         'All is well.\n1,234 files protected.\nEstimated cost: €1.23 per month.')

    def test_files_waiting_for_upload_are_not_an_anomaly(self):
        text = inbox.render_weekly_summary(self.summary(states={'protected': 1, 'pending': 1}), locale='en')
        self.assertTrue(text.startswith('All is well.\n1 file protected.\n1 file waiting to be uploaded.'))

    def test_a_problem_is_named_with_its_vault(self):
        data = self.summary(open_problems=1, problems=[self.problem()])
        lines = inbox.render_weekly_summary(data, locale='it').splitlines()
        self.assertEqual(lines[0], 'C’è qualcosa da controllare.')
        self.assertEqual(lines[1], '• Foto: percorso non leggibile')
        # What to do and why are in the details.
        self.assertIn('a.txt', inbox.render_weekly_summary_details(data, locale='it'))

    def test_a_summary_stored_before_names_shows_the_vault_number(self):
        stored = self.problem()
        del stored['vault_name']
        data = self.summary(open_problems=1, problems=[stored],
                            vaults=[{'vault_id': 9, 'last_scan': None, 'last_audit': None, 'suspended': True}])
        self.assertIn('• Vault 9: ', inbox.render_weekly_summary(data, locale='en'))
        self.assertIn('Vault 9: last successful scan', inbox.render_weekly_summary_details(data, locale='en'))

    def test_many_problems_are_counted_after_the_first_five(self):
        data = self.summary(open_problems=8, problems=[self.problem() for _ in range(8)])
        lines = inbox.render_weekly_summary(data, locale='en').splitlines()
        self.assertEqual(sum(line.startswith('• Foto: ') for line in lines), 5)
        self.assertIn('• 3 more Problems', lines)

    def test_every_other_anomaly_has_its_line(self):
        for changes, line in (
            ({'states': {'problem': 1}}, '• 1 file with a problem'),
            ({'states': {'unconfirmed': 2}}, '• 2 files whose protection is not confirmed'),
            ({'cleanup_blocked': 1}, '• Local space not freed for 1 file'),
            ({'last_verified_backup': None}, '• No metadata backup has been verified yet'),
            ({'backup_verification_late': True}, '• The last verified metadata backup is old: 2 Nov 2026'),
        ):
            with self.subTest(line=line):
                lines = inbox.render_weekly_summary(self.summary(**changes), locale='en').splitlines()
                self.assertEqual(lines[0], 'Something needs your attention.')
                self.assertIn(line, lines)


class FixedNotificationPostgresTests(FrostVaultTestCase):
    settings_overrides = {'smtp_host': 'smtp.example.test', 'smtp_from_address': 'alerts@example.com',
                          'smtp_to_address': 'owner@example.com'}

    def setUp(self):
        super().setUp()
        with self.database.connect() as connection:
            self.vault_id = seed_vault(connection)["id"]
            self.job_id = seed_job(connection, vault_id=self.vault_id)

    def connect(self):
        return self.database.connect()

    def test_every_terminal_event_fixed_routing_and_no_routine_events(self):
        with self.connect() as c:
            for action, status, origin, event in (
                ('upload','completed','manual',None), ('free-space','completed','automatic',None),
                ('free-space','failed','automatic',None), ('rename','completed','automatic',None),
                ('upload','retrying','manual',None), ('upload','failed','manual','job_failed'),
                ('recover','completed','manual','recovery_completed'), ('recover','failed','manual','recovery_failed'),
                ('recover','completed','automatic',None),
            ):
                with self.subTest(action=action, status=status, origin=origin):
                    # A Job keeps its action and origin for life: one Job per case.
                    job_id = seed_job(c, vault_id=self.vault_id, path=f'{action}-{status}-{origin}.txt',
                                        action=action, status=status, origin=origin)
                    count = inbox.enqueue_job_terminal_notification(c, job_id=job_id)
                    self.assertEqual(count, int(event is not None))
                    self.assertEqual(inbox.enqueue_job_terminal_notification(c, job_id=job_id), 0)
            self.assertEqual({row['event'] for row in c.execute('SELECT event FROM notifications').fetchall()},
                             {'job_failed','recovery_completed','recovery_failed'})
            self.assertEqual(c.execute('SELECT count(*) AS n FROM notification_deliveries').fetchone()['n'], 3)

    def test_episode_dedup_read_resolve_recur_and_independent_counters(self):
        with self.connect() as c:
            for event in ('protection_delayed','protection_blocked'):
                args = dict(key=event,event=event,vault_id=self.vault_id,
                            params={'component':'cloud','pending':1,'stalled':1,'overdue':0,'unstable':0})
                inbox.set_problem(c, active=True, **args)
                inbox.set_problem(c, active=True, **args)
            self.assertEqual(inbox.count_open_problems(c),2)
            self.assertEqual(inbox.count_unread_notifications(c),2)
            inbox.mark_all_notifications_read(c)
            self.assertEqual(inbox.count_open_problems(c),2)
            self.assertEqual(inbox.count_unread_notifications(c),0)
            inbox.set_problem(c, active=False, **args)
            self.assertEqual(inbox.count_open_problems(c),1)
            inbox.set_problem(c, active=True, **args)
            self.assertEqual(inbox.count_unread_notifications(c),1)
            self.assertEqual(c.execute('SELECT count(*) AS n FROM notifications').fetchone()['n'],2)
            self.assertEqual(c.execute('SELECT count(*) AS n FROM notification_deliveries').fetchone()['n'],2)
            inbox.set_problem(c, active=False, **args)
            self.assertEqual(inbox.count_unread_notifications(c),0)
            resolved = inbox.list_in_app_notifications(c,status='read')
            self.assertIn('resolved', {row['problem_status'] for row in resolved})

    def test_retry_status_alone_does_not_resolve_historical_failure(self):
        with self.connect() as c:
            failed = seed_job(c, vault_id=self.vault_id, status='failed')
            inbox.enqueue_job_terminal_notification(c,job_id=failed)
            # A terminal Job never runs again: the retry is another Job.
            seed_job(c, vault_id=self.vault_id, status='retrying')
            # #459 requires demonstrable exact completion+cleanup linkage,
            # not merely queueing another attempt.
            self.assertEqual(inbox.count_open_problems(c),1)
            self.assertEqual(inbox.count_unread_notifications(c),1)
            inbox.mark_all_notifications_read(c)
            self.assertEqual(inbox.count_unread_notifications(c),0)
            self.assertEqual(inbox.count_open_problems(c),1)

    def test_delay_is_aggregated_deduplicated_and_never_stable_age_survives_writes(self):
        from app.services.local_copies import LocalCopies
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            local_copies = LocalCopies(c)
            for name in ('one.jpg','two.jpg','live.lrcat'):
                local_copies.observe_local_copy(vault_id=self.vault_id,path=name,file_type='regular',size=1,
                    mtime_ns=1,observed_at=(NOW-timedelta(hours=25)).isoformat())
            vault = c.execute('SELECT * FROM vaults WHERE id=%s',(self.vault_id,)).fetchone()
            monitor_vault(c,vault,now=NOW)
            # Keep changing the live file; timer must remain continuous.
            local_copies.observe_local_copy(vault_id=self.vault_id,path='live.lrcat',file_type='regular',size=2,
                    mtime_ns=int(NOW.timestamp()*1e9),observed_at=NOW.isoformat())
            monitor_vault(c,vault,now=NOW+timedelta(seconds=30))
            notes = c.execute("SELECT * FROM notifications WHERE event='protection_delayed'").fetchall()
            self.assertEqual(len(notes),1)
            self.assertEqual(notes[0]['message_params']['unstable'],1)
            self.assertEqual(c.execute('SELECT count(*) AS n FROM notification_deliveries').fetchone()['n'],1)
            self.assertEqual(c.execute('SELECT count(*) AS n FROM archive_versions').fetchone()['n'],0)
            for row in c.execute('SELECT id FROM files WHERE vault_id=%s',(self.vault_id,)).fetchall():
                local_copies.mark_local_copy_missing(str(row['id']),observed_at=NOW+timedelta(minutes=1))
            monitor_vault(c,vault,now=NOW+timedelta(minutes=1))
            self.assertEqual(inbox.count_open_problems(c),0)
            self.assertEqual(inbox.count_unread_notifications(c),0)

    def test_a_future_mtime_is_not_counted_as_not_stabilizing(self):
        """#878: the counts read the same observation as admission, with its fallback."""
        from app.services.local_copies import LocalCopies
        future = int((NOW+timedelta(days=4)).timestamp()*1e9)
        observed = (NOW-timedelta(hours=25)).isoformat()
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            local_copies = LocalCopies(c)
            for name in ('immich.png', 'legacy.png'):
                local_copies.observe_local_copy(vault_id=self.vault_id,path=name,file_type='regular',size=1,
                    mtime_ns=future,observed_at=observed)
            # A row without a content observation falls back to its observation.
            c.execute("UPDATE files SET local_content_observed_at=NULL WHERE vault_id=%s AND path='legacy.png'",
                      (self.vault_id,))
            vault = c.execute('SELECT * FROM vaults WHERE id=%s',(self.vault_id,)).fetchone()
            counts = monitor.observe_vault(c, vault, now=NOW).counts
            self.assertEqual((counts['pending'], counts['overdue'], counts['unstable']), (2, 2, 0))

    def test_a_stopped_upload_is_not_a_delay_but_a_failed_one_still_is(self):
        # #630: the Owner stopped it; nothing will start it, so it is not overdue work.
        from app.services.local_copies import LocalCopies
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            local_copies = LocalCopies(c)
            observed = (NOW-timedelta(hours=25)).isoformat()
            ids = {name: local_copies.observe_local_copy(vault_id=self.vault_id,path=name,file_type='regular',size=1,
                                                    mtime_ns=1,observed_at=observed)
                   for name in ('stopped.jpg','failed.jpg')}
            for name, status, origin, key in (('stopped.jpg','cancelled','manual','job.upload_stopped'),
                                              ('failed.jpg','failed','automatic',None)):
                c.execute("INSERT INTO jobs(vault_id,file_id,action,status,origin,message_key,requested_at,"
                          "updated_at,finished_at) VALUES (%s,%s,'upload',%s,%s,%s,%s,%s,%s)",
                          (self.vault_id,ids[name],status,origin,key,observed,observed,observed))
            vault = c.execute('SELECT * FROM vaults WHERE id=%s',(self.vault_id,)).fetchone()
            monitor_vault(c,vault,now=NOW)
            note = c.execute("SELECT * FROM notifications WHERE event='protection_delayed'").fetchone()
            self.assertEqual((note['message_params']['pending'],note['message_params']['overdue']),(1,1))
            timers = {row['path']: row['pending_since'] for row in c.execute(
                'SELECT path, pending_since FROM files WHERE vault_id=%s',(self.vault_id,)).fetchall()}
            self.assertIsNone(timers['stopped.jpg'])
            self.assertIsNotNone(timers['failed.jpg'])

    def test_source_is_blocked_with_no_secret_details(self):
        with self.connect() as c:
            vault = c.execute('SELECT * FROM vaults WHERE id=%s',(self.vault_id,)).fetchone()
            with patch('app.services.source_layout.vault_local_access',return_value=VaultLocalAccess(False,True,None,'absent')):
                monitor_vault(c,vault,now=NOW)
                monitor_vault(c,vault,now=NOW)
            self.assertEqual(inbox.count_open_problems(c),1)
            with patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
                monitor_vault(c,vault,now=NOW)
            self.assertEqual(inbox.count_open_problems(c),0)

    def test_manual_upload_is_never_a_problem_and_an_old_one_is_resolved(self):
        # Manual Upload is the Owner's choice (#647), however long it lasts.
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            c.execute("INSERT INTO vault_operation_policies(vault_id,auto_upload,suspended_at) VALUES (%s,FALSE,%s)",
                      (self.vault_id,(NOW-timedelta(days=30)).isoformat()))
            # An episode opened by an earlier release must not stay dangling.
            inbox.set_problem(c,key=f'blocked:{self.vault_id}:suspended',event='protection_blocked',
                              vault_id=self.vault_id,active=True,params={'component':'suspended'})
            self.assertEqual(inbox.count_open_problems(c),1)
            vault = c.execute('SELECT * FROM vaults WHERE id=%s',(self.vault_id,)).fetchone()
            monitor_vault(c,vault,now=NOW)
            monitor_vault(c,vault,now=NOW+timedelta(days=2))
            self.assertEqual(inbox.count_open_problems(c),0)
            row = c.execute("SELECT problem_status FROM notifications WHERE dedupe_key=%s",
                            (f'blocked:{self.vault_id}:suspended',)).fetchone()
            self.assertEqual(row['problem_status'],'resolved')

    def test_partial_unreadable_scan_does_not_invent_global_source_blockage(self):
        from app.services.component_health import record_component_health
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            record_component_health(c,vault_id=self.vault_id,component='source',ok=False,error='Incomplete: unreadable path')
            vault = c.execute('SELECT * FROM vaults WHERE id=%s',(self.vault_id,)).fetchone()
            monitor_vault(c,vault,now=NOW)
            self.assertEqual(inbox.count_open_problems(c),0)
            # But a real root blockage cannot be cleared by a mount-only check.
            inbox.set_problem(c,key=f'blocked:{self.vault_id}:source',event='protection_blocked',
                              vault_id=self.vault_id,active=True,params={'component':'source'})
            monitor_vault(c,vault,now=NOW)
            self.assertEqual(inbox.count_open_problems(c),1)
            record_component_health(c,vault_id=self.vault_id,component='source',ok=True)
            monitor_vault(c,vault,now=NOW)
            self.assertEqual(inbox.count_open_problems(c),0)

    def test_summary_is_weekly_and_contains_required_persisted_evidence(self):
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE), patch.object(inbox,'now_iso',return_value=NOW.isoformat()):
            monitor.maintain_notifications(c,now=NOW)
            monitor.maintain_notifications(c,now=NOW+timedelta(days=6))
            rows = c.execute("SELECT * FROM notifications WHERE event='weekly_summary'").fetchall()
            self.assertEqual(len(rows),1)
            data = rows[0]['message_params']
            self.assertEqual(set(data['states']),set(monitor.STATES))
            self.assertIsNone(data['last_verified_backup'])
            for key in ('last_scan','last_audit','manual_upload'):
                self.assertIn(key,data['vaults'][0])
            for key in ('open_problems','freed_bytes','monthly_cost_estimate','cleanup_blocked'):
                self.assertIn(key,data)
            monitor.maintain_notifications(c,now=NOW+timedelta(days=7))
            self.assertEqual(c.execute("SELECT count(*) AS n FROM notifications WHERE event='weekly_summary'").fetchone()['n'],2)

    def test_large_adoption_cycle_is_fast_and_holds_the_owner_lock_briefly(self):
        """#767: 100k pending files with globs, Owner lock only for Problem writes."""
        import psycopg
        import time
        total = 100_000
        observed = NOW - timedelta(hours=25)
        with self.connect() as c:
            c.execute("INSERT INTO vault_operation_policies(vault_id,auto_upload,include_globs_json,exclude_globs_json) "
                      "VALUES (%s,TRUE,%s,%s)",
                      (self.vault_id, json.dumps(['photos/**', '**/*.jpg', '*.mp4']),
                       json.dumps(['**/cache/**', '*.tmp', 'photos/2026/0?/skip*'])))
            # Every 10th file is excluded by a glob; the rest are pending uploads.
            c.execute("""
                INSERT INTO files(vault_id,path,path_since,local_presence,local_file_type,local_size,
                                  local_mtime_ns,local_seen_at,local_observed_at,local_content_observed_at)
                SELECT %s, CASE WHEN i %% 10 = 0 THEN 'photos/cache/' || i || '.jpg'
                                ELSE 'photos/2026/' || lpad((i %% 12 + 1)::text, 2, '0') || '/IMG_' || i || '.jpg' END,
                       %s, 'present', 'regular', 1, 1, %s, %s, %s
                FROM generate_series(1, %s) AS i
            """, (self.vault_id, observed, observed, observed, observed, total))
        held: list[float] = []
        acquired: list[float] = []
        lock_owner = inbox.lock_owner_inbox
        commit, rollback = psycopg.Connection.commit, psycopg.Connection.rollback

        def lock(connection):
            lock_owner(connection)
            if not acquired:
                acquired.append(time.perf_counter())

        def end(original):
            def wrapped(connection):
                original(connection)
                if acquired:
                    held.append(time.perf_counter() - acquired.pop())
            return wrapped
        cycles = []
        with self.connect() as c, patch('app.services.source_layout.vault_local_access', return_value=ONLINE), \
                patch.object(inbox, 'lock_owner_inbox', side_effect=lock), \
                patch.object(psycopg.Connection, 'commit', end(commit)), \
                patch.object(psycopg.Connection, 'rollback', end(rollback)):
            # The first cycle starts every timer; later ones find them unchanged.
            for minute in range(3):
                held.clear()
                start = time.perf_counter()
                monitor.maintain_notifications(c, now=NOW + timedelta(minutes=minute))
                cycles.append((time.perf_counter() - start, max(held)))
            note = c.execute("SELECT * FROM notifications WHERE event='protection_delayed'").fetchone()
            self.assertEqual(note['message_params']['pending'], total - total // 10)
            self.assertEqual(note['message_params']['overdue'], total - total // 10)
            self.assertEqual(note['problem_status'], 'open')
            self.assertEqual(c.execute("SELECT count(*) AS n FROM files WHERE pending_since IS NOT NULL").fetchone()['n'],
                             total - total // 10)
        print(f"\n#767 cycles (seconds, longest Owner lock hold): {cycles}")
        for duration, longest_hold in cycles[1:]:
            # The issue's target is under 2 s per cycle (about 0.9 s locally);
            # shared CI runners are 2-3x slower, so the bound has headroom. The
            # Owner lock hold, what blocked uploads, keeps the strict 100 ms.
            self.assertLess(duration, 6.0, cycles)
            self.assertLess(longest_hold, 0.1, cycles)
        # Starting 100k timers is a one-time write, still without the Owner lock.
        self.assertLess(cycles[0][1], 0.1, cycles)

    def test_reading_leaves_the_owner_free_and_a_second_worker_waits_its_turn(self):
        """#767: Problems can be written mid-cycle; two cycles never interleave."""
        import threading
        from concurrent.futures import ThreadPoolExecutor
        observing, release = threading.Event(), threading.Event()
        observe = monitor.observe_vault

        def blocking(connection, vault, *, now):
            if not observing.is_set():
                observing.set()
                self.assertTrue(release.wait(10))
            return observe(connection, vault, now=now)

        def cycle():
            with self.connect() as c:
                monitor.maintain_notifications(c, now=NOW)

        with patch('app.services.source_layout.vault_local_access', return_value=ONLINE), \
                patch.object(monitor, 'observe_vault', side_effect=blocking), \
                ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(cycle)
            self.assertTrue(observing.wait(10))
            second = pool.submit(cycle)
            # An upload publishing a Problem does not wait for the reading cycle.
            with self.connect() as c:
                c.execute("SET LOCAL lock_timeout = '2s'")
                inbox.set_problem(c, key='blocked:docs:preflight', event='cloud_preflight_blocked',
                                  vault_id=self.vault_id, active=True, params={'remediation': 'Check permissions'})
            # The other worker's cycle waits for the whole first one.
            with self.assertRaises(TimeoutError):
                second.result(timeout=0.5)
            release.set()
            first.result(timeout=30)
            second.result(timeout=30)
        with self.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) AS n FROM notifications WHERE event='weekly_summary'")
                             .fetchone()['n'], 1)
            self.assertEqual(c.execute("SELECT problem_status FROM notifications WHERE dedupe_key='blocked:docs:preflight'")
                             .fetchone()['problem_status'], 'open')

    def test_summary_shows_verified_backup_older_than_unverified_manual_one(self):
        """#648: a newer manual backup does not hide the verified one."""
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            insert = ("INSERT INTO metadata_backup_runs(created_at,finished_at,reason,backend,status,verified_at) "
                      "VALUES (%s,%s,%s,'postgresql',%s,%s) RETURNING id")
            verified = c.execute(insert,(NOW-timedelta(hours=4),NOW-timedelta(hours=4),'scheduled','verified',
                                         NOW-timedelta(hours=3))).fetchone()['id']
            manual = c.execute(insert,(NOW-timedelta(hours=1),NOW-timedelta(hours=1),'manual','succeeded',
                                       None)).fetchone()['id']
            with patch('app.services.metadata_backups._last_verification_attempt_at',None):
                summary = monitor.weekly_summary(c,now=NOW)
                from app.services import essential_interface
                overview = essential_interface.overview(c)
        # /api/general exposes the same verified backup, not null.
        self.assertEqual(overview['last_verified_backup'],(NOW-timedelta(hours=3)).isoformat())
        self.assertEqual(overview['metadata_backup_verification']['last_verified']['id'],verified)
        backup = summary['metadata_backup_verification']
        self.assertEqual(summary['last_verified_backup'],(NOW-timedelta(hours=3)).isoformat())
        self.assertEqual(backup['last_verified']['id'],verified)
        self.assertEqual(backup['latest']['id'],manual)
        self.assertEqual(backup['pending_run_id'],manual)
        expected = NOW-timedelta(hours=3)+timedelta(seconds=settings.metadata_backup_verify_interval_seconds)
        self.assertEqual(backup['next_verification_at'],expected.isoformat())
        json.dumps(summary)  # stored as notification params
        it = inbox.render_weekly_summary_details(summary,locale='it')
        self.assertIn(f'Ultimo backup verificato: n. {verified} del ',it)
        self.assertIn(f'Backup dei metadati più recente: n. {manual} del ',it)
        from app.i18n import format_datetime
        self.assertIn(f'verifica prevista {format_datetime(expected.isoformat(), "it")}',it)
        en = inbox.render_weekly_summary_details(summary,locale='en')
        self.assertIn(f'Last verified backup: no. {verified} from ',en)

    def test_a_verified_backup_is_late_after_two_missed_verifications(self):
        interval = timedelta(seconds=settings.metadata_backup_verify_interval_seconds)
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            c.execute("INSERT INTO metadata_backup_runs(created_at,finished_at,reason,backend,status,verified_at) "
                      "VALUES (%s,%s,'scheduled','postgresql','verified',%s)",(NOW,NOW,NOW))
            for later, late in ((2*interval,False),(2*interval+timedelta(seconds=1),True)):
                with self.subTest(late=late):
                    self.assertIs(monitor.weekly_summary(c,now=NOW+later)['backup_verification_late'],late)

    def test_the_summary_names_the_vault_of_each_problem(self):
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            name = c.execute('SELECT name FROM vaults WHERE id=%s',(self.vault_id,)).fetchone()['name']
            inbox.set_problem(c,key='unreadable',event='file_unreadable',vault_id=self.vault_id,active=True,
                              params={'path':'a.txt','component':''})
            summary = monitor.weekly_summary(c,now=NOW)
        self.assertEqual([problem['vault_name'] for problem in summary['problems']],[name])
        self.assertEqual([vault['name'] for vault in summary['vaults']],[name])

    def test_the_email_puts_the_details_after_the_message(self):
        with self.connect() as c:
            inbox.set_problem(c,key='unreadable',event='file_unreadable',vault_id=self.vault_id,active=True,
                              params={'path':'a.txt','component':''})
            smtp = unittest.mock.Mock()
            inbox.deliver_pending_notifications(c,smtp_client=smtp)
            listed = inbox.list_in_app_notifications(c,locale='it')
        sent = str(smtp.send.call_args)
        self.assertLess(sent.index('FrostVault cannot read a.txt'),sent.index('More details:'))
        self.assertLess(sent.index('More details:'),sent.index('Until it can be read'))
        self.assertTrue(listed[0]['details'].startswith('Finché non si può leggere'))
        self.assertNotIn('Finché',listed[0]['body'])

    def test_resolved_catalog_incident_is_read_without_dismissing_open_problems(self):
        from app.services.local_copies import LocalCopies
        from app.services.catalog_incidents import remember_missing_archives, resolve_archive_version_incidents
        from tests.catalog_support import fingerprint, protect, sha256_hex
        with self.connect() as c:
            local_copies = LocalCopies(c)
            local_copies.observe_local_copy(vault_id=self.vault_id,path='lost.jpg',file_type='regular',size=2,
                                       mtime_ns=1,observed_at=NOW)
            digest = sha256_hex(b'lost')
            fingerprint(c,self.vault_id,'lost.jpg',digest)
            version = protect(c,self.vault_id,'lost.jpg',digest)
            row = c.execute('SELECT av.id, f.vault_id, f.path, av.provider_version_id FROM archive_versions av '
                            'JOIN files f ON f.id=av.file_id WHERE av.id=%s',(version,)).fetchone()
            # The problem is derived from the version's availability, never stored apart.
            c.execute("UPDATE archive_versions SET availability='missing' WHERE id=%s",(version,))
            remember_missing_archives(c,[row],reason='missing_in_cloud',observed_at=NOW)
            remember_missing_archives(c,[row],reason='missing_in_cloud',observed_at=NOW)
            self.assertEqual(inbox.count_open_problems(c),1)
            self.assertEqual(c.execute("SELECT count(*) AS n FROM notifications").fetchone()['n'],1)
            c.execute("UPDATE archive_versions SET availability='available' WHERE id=%s",(version,))
            resolve_archive_version_incidents(c,[version],observed_at=NOW)
            self.assertEqual(inbox.count_unread_notifications(c),0)
            self.assertEqual(inbox.list_in_app_notifications(c)[0]['problem_status'],'resolved')
            # Notification resolution never changes or removes the sole cloud copy.
            self.assertEqual(c.execute('SELECT count(*) AS n FROM archive_versions WHERE id=%s',(version,)).fetchone()['n'],1)

    def test_summary_reads_success_dates_freed_space_cost_and_every_state(self):
        from app.services.local_copies import LocalCopies
        from app.services.component_health import record_component_health
        from tests.catalog_support import fingerprint, protect, sha256_hex
        with self.connect() as c, patch('app.services.source_layout.vault_local_access',return_value=ONLINE):
            local_copies = LocalCopies(c)
            digest = sha256_hex(b'content')
            for state in monitor.STATES:
                name = '._excluded.jpg' if state == 'excluded' else state + '.jpg'
                local_copies.observe_local_copy(vault_id=self.vault_id,path=name,
                                           file_type='symlink' if state == 'unsupported' else 'regular',
                                           size=1024**3,mtime_ns=1,observed_at=NOW)
                if state == 'stopped':
                    # #630: an upload the Owner stopped after this observation.
                    c.execute("INSERT INTO jobs(vault_id,file_id,action,status,origin,message_key,requested_at,"
                              "updated_at,finished_at) VALUES (%s,%s,'upload','cancelled','manual',"
                              "'job.upload_stopped',%s,%s,%s)",
                              (self.vault_id,catalog_probe.get_file_by_path(c, self.vault_id,name)['id'],NOW,NOW,NOW))
                if state in ('pending', 'stopped', 'excluded', 'unsupported'):
                    continue
                fingerprint(c,self.vault_id,name,digest)
                version = protect(c,self.vault_id,name,digest,provider_version_id=state)
                availability = {'problem':'missing','unconfirmed':'unknown'}.get(state,'available')
                c.execute("UPDATE archive_versions SET availability=%s WHERE id=%s",(availability,version))
                if state == 'cloud_only':
                    local_copies.mark_local_copy_missing(catalog_probe.get_file_by_path(c, self.vault_id,name)['id'],observed_at=NOW)
            record_component_health(c,vault_id=self.vault_id,component='source',ok=True,at='2026-11-02T10:00:00+00:00')
            record_component_health(c,vault_id=self.vault_id,component='audit',ok=True,at='2026-11-01T10:00:00+00:00')
            protected = catalog_probe.get_file_by_path(c, self.vault_id,'protected.jpg')['id']
            for status, age in (('completed',1),('completed',9),('failed',1)):
                c.execute("INSERT INTO jobs(vault_id,file_id,action,status,origin,requested_at,updated_at,total_bytes) "
                          "VALUES (%s,%s,'free-space',%s,'manual',%s,%s,1048576)",
                          (self.vault_id,protected,status,NOW,NOW-timedelta(days=age)))
            inbox.set_problem(c,key='safe-worker',event='internal_error',active=True,params={'component':'worker'})
            summary = monitor.weekly_summary(c,now=NOW)
            self.assertEqual(summary['states'],dict.fromkeys(monitor.STATES,1))
            # Metadata backups are rebuilt by #598: no verified backup is known yet.
            self.assertIsNone(summary['last_verified_backup'])
            self.assertEqual(summary['vaults'][0]['last_scan'],'2026-11-02T10:00:00+00:00')
            self.assertEqual(summary['vaults'][0]['last_audit'],'2026-11-01T10:00:00+00:00')
            self.assertEqual(summary['open_problems'],1)
            self.assertEqual(summary['freed_files'],1)
            self.assertEqual(summary['freed_bytes'],1048576)
            self.assertEqual(summary['cleanup_blocked'],1)
            self.assertGreater(summary['monthly_cost_estimate'],0)
            self.assertIn('not an AWS',summary['cost_disclaimer'])
            with patch('app.services.source_layout.vault_local_access',return_value=VaultLocalAccess(False,True,None,'absent')):
                # Excluded and Unsupported keep their state (#711).
                self.assertEqual(monitor.weekly_summary(c,now=NOW)['states'],
                                 {**dict.fromkeys(monitor.STATES,0),'unconfirmed':len(monitor.STATES)-2,
                                  'excluded':1,'unsupported':1})

    def test_cloud_preflight_failure_and_recovery_only_persist_safe_context(self):
        from app import storage
        vault = {'id':self.vault_id,'s3_bucket':'bucket'}
        with patch('app.storage.db',side_effect=self.connect), patch('app.storage._validate_cloud_vault',side_effect=RuntimeError('SECRET credentials')):
            with self.assertRaises(RuntimeError):
                storage.validate_cloud_vault(vault)
        with self.connect() as c:
            rows = inbox.list_in_app_notifications(c)
            self.assertEqual(rows[0]['problem_status'],'open')
            self.assertNotIn('SECRET',str(rows))
        with self.connect() as c:
            c.execute("UPDATE cloud_preflight_state SET next_probe_at='2000-01-01T00:00:00+00:00'")
        with patch('app.storage.db',side_effect=self.connect), patch('app.storage._validate_cloud_vault'):
            storage.validate_cloud_vault(vault)
        with self.connect() as c:
            self.assertEqual(inbox.count_open_problems(c),0)
            self.assertEqual(inbox.count_unread_notifications(c),0)

    def test_monitor_fault_does_not_suppress_durable_email_and_next_success_resolves_it(self):
        from app import storage
        with self.connect() as c:
            failed = seed_job(c, vault_id=self.vault_id, status='failed')
            inbox.enqueue_job_terminal_notification(c,job_id=failed)
        smtp = unittest.mock.Mock()
        with patch('app.storage.db',side_effect=self.connect), patch.object(inbox,'production_smtp_client',return_value=smtp), patch.object(monitor,'maintain_notifications',side_effect=RuntimeError('SECRET monitor context')):
            storage._deliver_notifications_once()
        smtp.send.assert_called_once()
        with self.connect() as c:
            rows = inbox.list_in_app_notifications(c)
            self.assertNotIn('SECRET',str(rows))
            self.assertEqual(inbox.count_open_problems(c),2)
        with patch('app.storage.db',side_effect=self.connect), patch.object(inbox,'production_smtp_client',return_value=smtp), patch.object(monitor,'maintain_notifications'):
            storage._deliver_notifications_once()
        with self.connect() as c:
            self.assertEqual(inbox.count_open_problems(c),1)
            note = next(row for row in inbox.list_in_app_notifications(c) if row['event']=='internal_error')
            self.assertEqual(note['problem_status'],'resolved')
            self.assertTrue(note['read'])

    def test_delivery_failure_is_redacted_bounded_and_does_not_change_open_problem(self):
        with self.connect() as c:
            inbox.set_problem(c,key='blocked',event='protection_blocked',vault_id=self.vault_id,
                              active=True,params={'component':'cloud'})
            smtp = unittest.mock.Mock()
            smtp.send.side_effect=RuntimeError('SECRET smtp://credentials')
            for _ in range(3):
                c.execute('UPDATE notification_deliveries SET next_attempt_at=NULL')
                inbox.deliver_pending_notifications(c,smtp_client=smtp)
            delivery = c.execute('SELECT * FROM notification_deliveries').fetchone()
            self.assertEqual(delivery['status'],'failed')
            self.assertEqual(delivery['attempt_count'],3)
            self.assertNotIn('SECRET',str(delivery))
            self.assertEqual(inbox.count_open_problems(c),1)
