"""Read-only aggregate parity and scale against disposable PostgreSQL16 in CI."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from app.services import throughput
from app.services.throughput import ThroughputMeter
from app.services.operation_policies import OperationPolicy, auto_upload_path_is_included, set_policy
from app.services.upload_activity import _eligibility_sql, upload_activity
from tests import test_protection_states as fixtures
from tests.fixtures import seed_vault
NOW = datetime(2026, 11, 6, 10, tzinfo=timezone.utc)


class UploadActivityPostgresTests(fixtures.ProtectionStateFixture):
    def job(self, name, status, *, total=12, transferred=0, reconcile=False, origin='manual'):
        file_id, _ = self.seed(name)
        job_id = self.connection.execute("""INSERT INTO jobs(vault_id,file_id,action,status,
            requested_at,updated_at,total_bytes,transferred_bytes,origin)
            VALUES (9,%s,'upload',%s,%s,%s,%s,%s,%s) RETURNING id""",
            (file_id, status, NOW.isoformat(), NOW.isoformat(), total, transferred, origin)).fetchone()['id']
        self.connection.execute(
            "INSERT INTO job_uploads(job_id,verification_mode,reconcile_only) VALUES (%s,'s3_checksum',%s)",
            (job_id, reconcile))
        return file_id

    def test_four_stages_progress_and_stability_uses_observed_content_not_pending_age(self):
        wait, _ = self.seed('wait')
        self.connection.execute("UPDATE files SET local_content_observed_at=%s, pending_since=%s WHERE id=%s", ('2026-11-06T09:58:00+00:00', '2026-11-01T10:00:00Z', wait))
        # An mtime later than the content observation never extends the
        # deadline (#878): this one is ready, like 'ready'.
        future, _ = self.seed('future')
        self.connection.execute("UPDATE files SET local_mtime_ns=%s WHERE id=%s", (int(NOW.timestamp() * 1e9) + 60_000_000_000, future))
        self.job('queue', 'queued')
        self.job('retry', 'retrying')
        self.job('transfer', 'uploading', transferred=5)
        self.job('verify', 'verifying', transferred=100)
        self.job('reconcile', 'uploading', reconcile=True)
        self.job('reconcile-wait', 'queued', reconcile=True)
        self.seed('ready')
        self.seed('protected', archive=True, verified=True)
        for status in ('completed', 'failed', 'cancelled'):
            self.job(status, status, origin='automatic')
        result = upload_activity(self.connection, now=NOW)
        total = result['global']
        self.assertEqual(total['stability_wait']['files'], 1)
        self.assertEqual(total['next_stable_at'], '2026-11-06T10:03:00+00:00')
        self.assertEqual(total['uploading'], {'files': 1, 'bytes': 12, 'transferred_bytes': 5})
        self.assertEqual(total['verifying'], {'files': 2, 'bytes': 24, 'transferred_bytes': 12})
        # Ready observation + completed attempt with unmatched local content;
        # failed/cancelled automatic attempts do not advertise a new admission.
        self.assertEqual(total['queued']['files'], 6)
        self.assertEqual(total['awaiting_admission_files'], 3)
        self.assertEqual(len(result['vaults']), 1)

    def test_a_future_mtime_waits_only_for_the_window_of_its_observation(self):
        """#878: the same rule as admission, with the same observation fallback."""
        future = int((NOW + timedelta(days=4)).timestamp() * 1e9)
        changed, _ = self.seed('changed')
        legacy, _ = self.seed('legacy')
        self.connection.execute("UPDATE files SET local_mtime_ns=%s WHERE id = ANY(%s)", (future, [changed, legacy]))
        self.connection.execute("UPDATE files SET local_content_observed_at=%s WHERE id=%s",
                                ('2026-11-06T09:59:00+00:00', changed))
        self.connection.execute("UPDATE files SET local_content_observed_at=NULL WHERE id=%s", (legacy,))
        total = upload_activity(self.connection, now=NOW)['global']
        self.assertEqual(total['stability_wait']['files'], 1)
        self.assertEqual(total['next_stable_at'], '2026-11-06T10:04:00+00:00')
        self.assertEqual(total['queued']['files'], 1)

    def block_gate(self, status='blocked'):
        self.connection.execute(
            "INSERT INTO cloud_preflight_state(id,status,remediation,failure_count,next_probe_at) "
            "VALUES (1,%s,'S3 access was refused',1,%s) ON CONFLICT(id) DO UPDATE SET status=EXCLUDED.status",
            (status, NOW.isoformat()))

    def test_blocked_preflight_reports_leased_jobs_without_transfer_as_waiting_not_uploading(self):
        # Leases of a stopped process keep status 'uploading' (hashing or just
        # leased) until they expire; nothing was sent and no transfer can start.
        for index in range(16):
            self.job(f'leased-{index}', 'uploading')
        self.job('moved', 'uploading', transferred=5)
        self.job('reconcile', 'uploading', reconcile=True)
        self.job('queue', 'queued')
        for gate in (None, 'ready'):
            if gate:
                self.block_gate(gate)
            with self.subTest(gate=gate):
                total = upload_activity(self.connection, now=NOW)['global']
                self.assertEqual(total['uploading']['files'], 17)
                self.assertEqual(total['queued']['files'], 1)
        self.block_gate('blocked')
        result = upload_activity(self.connection, now=NOW)
        total = result['global']
        # Bytes that really moved stay visible as uploading; zero-byte leases wait.
        self.assertEqual(total['uploading'], {'files': 1, 'bytes': 12, 'transferred_bytes': 5})
        self.assertEqual(total['queued']['files'], 17)
        self.assertEqual(total['queued']['transferred_bytes'], 0)
        self.assertEqual(total['verifying']['files'], 1)
        self.assertEqual(result['vaults'][0]['queued']['files'], 17)
        self.block_gate('ready')
        self.assertEqual(upload_activity(self.connection, now=NOW)['global']['uploading']['files'], 17)

    def test_global_vault_isolation_suspension_exclusions_and_read_only_scale(self):
        seed_vault(self.connection, id=10, name='Second', source_root='/second')
        self.seed('waiting')
        self.seed('skip')
        self.seed('protected', archive=True, verified=True)
        set_policy(self.connection, 9, OperationPolicy(exclude_globs=('skip.jpg',)))
        self.connection.execute("""INSERT INTO files(vault_id,path,path_since)
            SELECT 10,'activity-' || n,%s FROM generate_series(1,3000) n""", (NOW.isoformat(),))
        self.connection.execute("""INSERT INTO jobs(vault_id,file_id,action,status,requested_at,updated_at,total_bytes,transferred_bytes)
            SELECT 10,id,'upload','uploading',%s,%s,100,30 FROM files WHERE vault_id=10""", (NOW.isoformat(), NOW.isoformat()))
        before = self.connection.execute('SELECT count(*) AS n FROM archive_versions').fetchone()['n']
        result = upload_activity(self.connection, now=NOW)
        self.assertEqual(result['global']['uploading']['files'], 3000)
        self.assertEqual(result['global']['uploading']['bytes'], 300000)
        self.assertEqual(result['global']['queued']['files'], 1)
        by_id = {row['vault_id']: row for row in result['vaults']}
        self.assertEqual(by_id[9]['uploading']['files'], 0)
        self.assertEqual(by_id[10]['uploading']['transferred_bytes'], 90000)
        set_policy(self.connection, 9, OperationPolicy(auto_upload=False))
        self.assertEqual(upload_activity(self.connection, now=NOW)['global']['queued']['files'], 0)
        self.assertEqual(self.connection.execute('SELECT count(*) AS n FROM archive_versions').fetchone()['n'], before)
        self.assertEqual(self.connection.execute("SELECT count(*) AS n FROM archive_versions WHERE availability='available'").fetchone()['n'], before)

    def finished(self, vault_id, minutes_ago, total, *, status='completed'):
        file_id = self.connection.execute(
            "INSERT INTO files(vault_id,path,path_since) VALUES (%s,%s,%s) RETURNING id",
            (vault_id, f'done-{vault_id}-{minutes_ago}-{total}-{status}', NOW.isoformat())).fetchone()['id']
        at = NOW.timestamp() - minutes_ago * 60
        self.connection.execute("""INSERT INTO jobs(vault_id,file_id,action,status,requested_at,
            updated_at,finished_at,total_bytes) VALUES (%s,%s,'upload',%s,to_timestamp(%s),
            to_timestamp(%s),to_timestamp(%s),%s)""", (vault_id, file_id, status, at, at, at, total))

    def test_paused_vaults_stay_apart_from_the_totals(self):
        seed_vault(self.connection, id=10, name='Paused', source_root='/paused')
        self.connection.execute("UPDATE vaults SET paused=true WHERE id=10")
        for index in range(5):
            self.connection.execute("""INSERT INTO files(vault_id,path,path_since) VALUES (10,%s,%s)""",
                                    (f'paused-{index}', NOW.isoformat()))
        self.connection.execute("""INSERT INTO jobs(vault_id,file_id,action,status,requested_at,updated_at,total_bytes)
            SELECT 10,id,'upload','queued',%s,%s,100 FROM files WHERE vault_id=10 AND path LIKE 'paused-%%'""",
                                (NOW.isoformat(), NOW.isoformat()))
        result = upload_activity(self.connection, now=NOW)
        by_id = {row['vault_id']: row for row in result['vaults']}
        self.assertFalse(by_id[9]['paused'])
        self.assertTrue(by_id[10]['paused'])
        self.assertEqual(by_id[10]['queued']['files'], 5)
        self.assertEqual(result['global']['queued']['files'], 0)

    def test_speed_samples_count_sent_bytes_and_settle_each_completion_once(self):
        """#755: held Jobs' sent bytes plus completions, through bounded aggregates."""
        @contextmanager
        def connect():
            yield self.connection
        self.job('transfer', 'uploading', transferred=5)
        self.job('verify', 'verifying', transferred=100)  # clamped to its 12 bytes
        self.job('reconcile', 'uploading', transferred=12, reconcile=True)  # sends nothing
        self.job('queue', 'queued', transferred=7)
        self.finished(9, 2, 50_000_000)  # before the sampler started
        self.finished(9, 5 / 60, 1_000_000)
        self.finished(9, 3 / 60, 70_000_000, status='failed')
        meter = ThroughputMeter()
        throughput.sample(connect, meter=meter, now=NOW, mono=0.0)
        self.finished(9, -1 / 60, 2_000_000)
        throughput.sample(connect, meter=meter, now=NOW + timedelta(seconds=2), mono=2.0)
        # Both completions are now settled; the raw sum does not move.
        throughput.sample(connect, meter=meter, now=NOW + timedelta(seconds=20), mono=20.0)
        samples = list(meter._vaults[9].samples)
        self.assertEqual([sample[2] for sample in samples], [0, 2_000_000, 2_000_000])
        self.assertEqual([sample[3] for sample in samples], [0, 1, 1])
        self.assertEqual(meter._vaults[9].raw_bytes, 3_000_000 + 17)
        self.assertEqual(meter._vaults[9].settled_files, 2)

    def test_postgres_regex_path_rules_match_real_admission_rules(self):
        paths = ['a.jpg', 'photos/a.jpg', 'photos/sub/a.jpg', 'a/b/c', 'x/a/b/c/y',
                 'foo', 'x/foo/y', '.DS_Store', 'x/._foo', 'a\nb.jpg', 'a[1].jpg',
                 'foo/a/bar/x', 'x/foo/a/bar/x', 'foo.lock/a.jpg',
                 # A Linux name may contain a backslash; admission reads it as a separator.
                 'foo\\._bar', 'a\\b.jpg', ':', 'a1', ']', '[', '>x', ':x', '(x', '?x']
        for pattern in ['*.jpg', 'photos/**', '**/*.jpg', '**/a/b/**', 'a*b*c',
                        'foo*bar', 'foo', '?', '[!x]*', 'a[[]1].jpg',
                        # Sets PostgreSQL would read as classes/collations unless escaped (#498).
                        '[a-z[:digit:]]*', '[[:alpha:]]*', '[[.a.]]*', '[[=a=]]*', '[]abc]*',
                        '[ab', "it's/**", '100%*.raw',
                        # Set contents that look like regex syntax outside a set.
                        '[(?>]x', '[(?!)]x', '[(?:]x', '(?>x)*',
                        # The longest accepted glob must stay within PostgreSQL's regex limits.
                        '*a' * 512, 'a?*' * 340, '*[ab]' * 204, '*[!a]' * 204, '*?' * 512,
                        # "**/" and "/**" repeat the body in three alternatives.
                        '**/' + '*a' * 509 + '/**']:
            policy = OperationPolicy(include_globs=(pattern,))
            sql, params = _eligibility_sql(policy)
            for path in paths:
                observed = self.connection.execute(f'SELECT {sql} AS included FROM (SELECT %s::text AS path) f', [*params, path]).fetchone()['included']
                self.assertEqual(observed, auto_upload_path_is_included(path, policy), (path, pattern))
