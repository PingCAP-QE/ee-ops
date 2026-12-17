"""Offline machine-only scheduling contract against the pinned cost-insight source.

Run with that release's cost-insight installed (or PYTHONPATH to its src/tests).
Cloud/Kubernetes boundaries are fakes; SQLite exercises real store transactions.
"""
import importlib.util
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import copy

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import DBAPIError, OperationalError

from cost_insight.utilization import policy, store
from cost_insight.utilization.schema import contexts, machines, metadata, tasks, workloads

SPEC = importlib.util.spec_from_file_location(
    "machine_daily", Path(__file__).parents[1] / "machine-daily.py"
)
daily = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(daily)


@pytest.fixture(autouse=True)
def restore_process_logging():
    previous = logging.root.manager.disable
    yield
    logging.disable(previous)


@pytest.fixture
def engine(tmp_path):
    db = create_engine(f"sqlite:///{tmp_path}/test.db")
    metadata.create_all(db)
    with db.begin() as conn:
        conn.execute(text("CREATE TABLE cost_job_state (job_name VARCHAR(255) PRIMARY KEY, "
                          "watermark_json JSON, last_status TEXT, updated_at DATETIME)"))
        conn.execute(text('INSERT INTO cost_job_state (job_name,watermark_json) VALUES (:key, :state)'),
                     {'key': policy.GUARD_KEY, 'state': '{}'})
        state = {"version": 3, "enabled": True, "contracts": {}, "retained_rows": 0}
        store._save(conn, state)
    yield db
    db.dispose()


def test_capacity_refresh_matches_real_maintenance_without_touching_facts(engine):
    with engine.begin() as conn:
        conn.execute(machines.insert().values(
            account_id=policy.ACCOUNT_ID, usage_date=date(2026, 12, 13),
            region='ap-beijing', cluster_id='', machine_id='ins-one', resource_class='cvm',
            cpu_percent_sum=300, cpu_sample_minutes=30, cpu_peak_percent=40,
            memory_percent_sum=0, memory_sample_minutes=30, memory_peak_percent=0,
        ))
    with engine.connect() as conn:
        before = conn.execute(select(machines)).all()
    actual = daily.refresh_machine_capacity(engine)
    expected = store.maintain(engine)
    assert actual == expected == {
        'deleted': 0, 'retained_rows': 1, 'paused': False, 'warnings': []
    }
    with engine.connect() as conn:
        assert conn.execute(select(machines)).all() == before
    assert policy.health(store.load_state(engine), datetime.now(UTC))['allowed']


def task_values(key='a', *, account=policy.ACCOUNT_ID, kind='machine', status='done', expired=True):
    clock = datetime.now(UTC).replace(tzinfo=None)
    return dict(id=key * 64, account_id=account, kind=kind, payload_json={},
                window_start=clock-timedelta(days=10), window_end=clock-timedelta(days=9),
                due_at=clock-timedelta(days=9),
                deadline_at=clock + timedelta(days=-1 if expired else 7), status=status)


def test_native_maintenance_only_prunes_expired_terminal_tencent_machines(engine):
    fixtures = [task_values('a'), task_values('b', expired=False),
                task_values('c', account=daily.aws.ACCOUNT_ID)]
    with engine.begin() as conn:
        conn.execute(tasks.insert(), fixtures)
    assert daily.refresh_machine_capacity(engine)['deleted'] == 1
    with engine.connect() as conn:
        kept = conn.execute(select(tasks).order_by(tasks.c.id)).mappings().all()
    assert [row['id'] for row in kept] == ['b'*64, 'c'*64]
    assert [dict(row) for row in kept] == [dict(row, context_id=None, lease_token=None,
        lease_until=None, dispatched_at=None) for row in fixtures[1:]]


@pytest.mark.parametrize('mode', ['unreliable', 'byte_limit', 'recover'])
def test_capacity_keeps_native_byte_pause_and_recovery_semantics(engine, mode):
    if mode == 'recover':
        with engine.begin() as conn:
            state = store._state(conn)
            state.update(paused=True, pause_reasons=['byte_budget'])
            store._save(conn, state)

    def byte_response(conn, cursor, statement, parameters, context, executemany):
        if 'FROM dbstat' in statement:
            if mode == 'unreliable':
                raise DBAPIError(statement, parameters, RuntimeError('statistics unavailable'))
            return ('SELECT 2147483648' if mode == 'byte_limit' else 'SELECT 1024'), ()
        return statement, parameters

    event.listen(engine, 'before_cursor_execute', byte_response, retval=True)
    try:
        actual = daily.refresh_machine_capacity(engine)
        expected = store.maintain(engine)
    finally:
        event.remove(engine, 'before_cursor_execute', byte_response)
    assert actual == expected
    state = store.load_state(engine)
    assert state['paused'] is (mode != 'recover')
    assert state['pause_reasons'] == ([] if mode == 'recover' else [
        'bytes_unreliable' if mode == 'unreliable' else 'byte_budget'])
    assert (state['bytes_observed_at'] is not None) is (mode != 'unreliable')


@pytest.mark.parametrize('kind,status', [('pod', 'done'), ('machine', 'pending'),
                                         ('machine', 'retry'), ('machine', 'running')])
def test_capacity_refuses_pod_or_nonterminal_tasks_before_any_mutation(engine, kind, status):
    with engine.begin() as conn:
        conn.execute(tasks.insert().values(**task_values(kind=kind, status=status)))
    original = store.load_state(engine)
    with pytest.raises(ValueError, match='Pod/nonterminal'):
        daily.refresh_machine_capacity(engine)
    assert store.load_state(engine) == original
    with engine.connect() as conn:
        assert conn.execute(select(tasks.c.status)).scalar_one() == status


@pytest.mark.parametrize('table', [contexts, workloads])
def test_capacity_refuses_any_tencent_pod_history_without_refreshing_health(engine, table):
    clock = datetime.now(UTC).replace(tzinfo=None)
    if table is contexts:
        value = dict(context_key='ctx', account_id=policy.ACCOUNT_ID, cluster_id='cls', namespace='ci',
                     pod_uid='pod', pod_name='pod', labels_json={}, observed_from=clock-timedelta(days=30),
                     observed_until=clock-timedelta(days=29), planned_until=clock-timedelta(days=30),
                     expires_at=clock-timedelta(days=28))
    else:
        value = dict(account_id=policy.ACCOUNT_ID, usage_date=date(2026, 1, 1), group_key='group',
                     labels_json={}, **{k: 0 for k in store.WORKLOAD_STATS})
    with engine.begin() as conn:
        conn.execute(table.insert().values(**value))
    original = store.load_state(engine)
    with pytest.raises(ValueError, match='Pod context/workload'):
        daily.refresh_machine_capacity(engine)
    assert store.load_state(engine) == original
    with engine.connect() as conn:
        assert conn.execute(select(table)).first() is not None


def configure_tencent(engine):
    profile = daily.tencent.load_profile(str(Path(__file__).parents[1] / 'tencent-machine-utilization-profile.json'))
    with engine.begin() as conn:
        conn.execute(text('DELETE FROM cost_job_state'))
    store.configure(engine, profile, start_date=daily.target_day()-timedelta(days=10), enabled=True)
    return profile


class TencentCloud:
    days = []
    fail_days = set()

    def __init__(self, profile):
        pass

    def verify_account(self):
        pass

    def billing_candidates(self, day, *, merge):
        return [dict(machine_id='ins-one', region='ap-beijing', cluster_id='', resource_class='cvm',
                     observed_from=policy.day_start(day), observed_until=policy.day_start(day+timedelta(days=1)))]

    def machine_daily(self, day, targets):
        self.days.append(day)
        if day in self.fail_days:
            raise OSError('cloud unavailable')
        return {('ap-beijing', '', 'ins-one'): {'cpu': 0, 'cpu_peak': 0, 'memory': 20, 'memory_peak': 40}}


@pytest.fixture
def tencent_cloud(monkeypatch):
    TencentCloud.days, TencentCloud.fail_days = [], set()
    monkeypatch.setattr(daily.runner, 'TencentReader', TencentCloud)
    return TencentCloud


def test_tencent_successful_days_are_never_reread_or_replaced(engine, tencent_cloud):
    profile = configure_tencent(engine)
    day = daily.target_day()
    assert daily.run_tencent(engine, profile, day) == 0
    assert tencent_cloud.days == [day, day-timedelta(days=1)]
    with engine.connect() as conn:
        before = conn.execute(select(machines).order_by(machines.c.usage_date)).all()
    tencent_cloud.fail_days = {day, day-timedelta(days=1)}
    assert daily.run_tencent(engine, profile, day) == 0
    assert len(tencent_cloud.days) == 2
    with engine.connect() as conn:
        assert conn.execute(select(machines).order_by(machines.c.usage_date)).all() == before


def test_tencent_next_day_only_retries_failed_empty_d4(engine, tencent_cloud):
    profile = configure_tencent(engine)
    day = daily.target_day()
    tencent_cloud.fail_days = {day}
    assert daily.run_tencent(engine, profile, day) == 2
    with engine.connect() as conn:
        assert conn.execute(select(machines.c.usage_date)).scalars().all() == [day-timedelta(days=1)]
    tencent_cloud.fail_days = set()
    assert daily.run_tencent(engine, profile, day+timedelta(days=1)) == 0
    assert tencent_cloud.days == [day, day-timedelta(days=1), day+timedelta(days=1), day]


def test_unmarked_tencent_facts_are_not_overwritten(engine, tencent_cloud):
    profile = configure_tencent(engine)
    day = daily.target_day()
    daily.refresh_machine_capacity(engine)
    daily.runner.sync_machine_daily(engine, profile, usage_day=day)
    with engine.begin() as conn:
        state = store._state(conn)
        state['imported_days'] = []
        store._save(conn, state)
    assert daily.run_tencent(engine, profile, day) == 2
    assert tencent_cloud.days.count(day) == 1


def test_tencent_adapter_denies_dml_without_native_locked_day_gate(engine):
    with daily.InsertOnlyTencentDay(engine, daily.target_day()).connect() as conn:
        with pytest.raises(ValueError, match='no locked empty-day check'):
            conn.execute(text('UPDATE cost_job_state SET last_status=:status'), {'status': 'unexpected'})
    with engine.connect() as conn:
        assert conn.execute(text('SELECT last_status FROM cost_job_state')).scalar_one() is None


@pytest.mark.parametrize('lag', [0, 1])
def test_overlapping_successful_import_cannot_be_replaced_after_source_read(engine, monkeypatch, lag):
    profile = configure_tencent(engine)
    day = daily.target_day()
    raced_day = day - timedelta(days=lag)
    committed = []

    class Good(TencentCloud):
        def machine_daily(self, usage_day, targets):
            return {('ap-beijing', '', 'ins-one'): {
                'cpu': 75, 'cpu_peak': 90, 'memory': 20, 'memory_peak': 40}}

    class Overlapping(TencentCloud):
        entered = False

        def machine_daily(self, usage_day, targets):
            if usage_day == raced_day and not self.entered:
                self.entered = True
                # A fully commits while B waits for Monitor, using the real
                # runner/store/guard transaction, not a mocked replacement.
                monkeypatch.setattr(daily.runner, 'TencentReader', Good)
                assert daily.run_tencent(engine, profile, day) == 0
                committed.extend(daily.machine_rows(engine, policy.ACCOUNT_ID, raced_day))
                assert committed[0]['cpu_peak_percent'] == 90
            return {('ap-beijing', '', 'ins-one'): {
                'cpu': None, 'cpu_peak': None, 'memory': 20, 'memory_peak': 40}}

    monkeypatch.setattr(daily.runner, 'TencentReader', Overlapping)
    assert daily.run_tencent(engine, profile, day) == 2
    assert daily.machine_rows(engine, policy.ACCOUNT_ID, raced_day) == committed
    assert str(raced_day) in store.load_state(engine)['imported_days']


def test_unmarked_facts_inserted_during_monitor_read_are_not_overwritten(engine, monkeypatch):
    profile = configure_tencent(engine)
    day = daily.target_day()
    committed = []

    class Overlapping(TencentCloud):
        def machine_daily(self, usage_day, targets):
            if usage_day == day:
                with engine.begin() as conn:
                    conn.execute(machines.insert().values(
                        account_id=policy.ACCOUNT_ID, usage_date=day, region='ap-beijing',
                        cluster_id='', machine_id='ins-one', resource_class='cvm',
                        cpu_percent_sum=108000, cpu_sample_minutes=1440, cpu_peak_percent=90,
                        memory_percent_sum=28800, memory_sample_minutes=1440, memory_peak_percent=40,
                    ))
                committed.extend(daily.machine_rows(engine, policy.ACCOUNT_ID, day))
            return {('ap-beijing', '', 'ins-one'): {
                'cpu': None, 'cpu_peak': None, 'memory': 20, 'memory_peak': 40}}

    monkeypatch.setattr(daily.runner, 'TencentReader', Overlapping)
    assert daily.run_tencent(engine, profile, day) == 2
    assert daily.machine_rows(engine, policy.ACCOUNT_ID, day) == committed
    assert str(day) not in store.load_state(engine).get('imported_days', [])
    assert str(day-timedelta(days=1)) in store.load_state(engine)['imported_days']


def test_tencent_daily_shares_one_reader_budget_across_both_days(engine, monkeypatch):
    profile = configure_tencent(engine)
    readers = []

    class BudgetReader(TencentCloud):
        def __init__(self, profile):
            readers.append(self)

    monkeypatch.setattr(daily.runner, 'TencentReader', BudgetReader)
    assert daily.run_tencent(engine, profile, daily.target_day()) == 0
    assert len(readers) == 1


def test_d4_cannot_reset_the_native_request_budget_consumed_by_d3(engine, monkeypatch):
    profile = configure_tencent(engine)
    day = daily.target_day()
    service_reads = []
    readers = []

    class CappedReader(daily.tencent.TencentReader):
        def __init__(self, profile):
            super().__init__(profile, call=lambda *args: service_reads.append(args) or {}, sleep=lambda _: None)
            self.stats['calls'] = 1999  # Last permitted native read belongs to D-3.
            readers.append(self)

        verify_account = TencentCloud.verify_account
        billing_candidates = TencentCloud.billing_candidates

        def machine_daily(self, usage_day, targets):
            self.call('monitor', 'GetMonitorData', 'ap-beijing')
            return {('ap-beijing', '', 'ins-one'): {
                'cpu': 75, 'cpu_peak': 90, 'memory': 20, 'memory_peak': 40}}

    monkeypatch.setattr(daily.runner, 'TencentReader', CappedReader)
    assert daily.run_tencent(engine, profile, day) == 2
    assert len(readers) == 1 and readers[0].stats['calls'] == 2000
    assert len(service_reads) == 1  # D-4 was denied before contacting the provider.
    assert len(daily.machine_rows(engine, policy.ACCOUNT_ID, day)) == 1
    assert daily.machine_rows(engine, policy.ACCOUNT_ID, day-timedelta(days=1)) == []


class Kube:
    namespace = 'apps'

    def __init__(self):
        self.obj = {'metadata': {'name': 'aws-ec2-utilization-daily-state', 'uid': 'state-id',
                                 'resourceVersion': '1'}}
        self.jobs = []
        self.conflict = False

    def _request(self, method, path, payload=None, **kwargs):
        assert path == daily.STATE_PATH
        if method == 'PATCH':
            if self.conflict or payload['metadata']['resourceVersion'] != self.obj['metadata']['resourceVersion']:
                raise ValueError('Kubernetes PATCH failed: HTTP 409')
            self.obj['data'] = payload['data'].copy()
            self.obj['metadata']['resourceVersion'] = str(int(self.obj['metadata']['resourceVersion']) + 1)
        return copy.deepcopy(self.obj)

    def list_jobs(self):
        return self.jobs


@pytest.fixture
def state(monkeypatch):
    monkeypatch.setenv('POD_UID', 'planner-pod')
    monkeypatch.setenv('JOB_NAME', 'cost-insight-aws-ec2-daily-plan-123')
    return daily.State(Kube())


class BigQuery:
    def __init__(self, day, count=2, estimate=1024):
        self.day, self.count, self.estimate = day, count, estimate
        self.calls = []

    def close(self):
        pass

    def query(self, query, *, job_config):
        self.calls.append(job_config)
        if job_config.dry_run:
            return SimpleNamespace(total_bytes_processed=self.estimate)
        through = policy.day_start(self.day+timedelta(days=2)).replace(tzinfo=UTC)
        rows = [dict(region='us-east-1', instance_id=f'i-{n:017x}', usage_end=through,
                     cpu_sample_minutes=1440 if n % 2 else None) for n in range(self.count)]
        return SimpleNamespace(result=lambda **kwargs: rows)


class CloudWatch:
    missing = False
    measured = []

    def daily(self, day, region, ids):
        self.measured.extend(ids)
        return {} if self.missing else {key: {'cpu_avg_percent': 0, 'cpu_peak_percent': 0} for key in ids}


@pytest.fixture
def cloudwatch(monkeypatch):
    CloudWatch.missing, CloudWatch.measured = False, []
    monkeypatch.setattr(daily.aws, 'EC2Reader', CloudWatch)
    return CloudWatch


def test_aws_plan_and_worker_reconcile_exact_identity_and_zero_cpu(engine, state, cloudwatch):
    day = daily.target_day()
    bq = BigQuery(day)
    daily.plan_aws(engine, state, day, bq)
    record = daily.wait_for_plan(state, day, timeout=0)
    assert record['status'] == 'ready' and record['candidates'] == 2
    assert len(bq.calls) == 2 and bq.calls[0].dry_run and not bq.calls[1].use_query_cache
    state.owner = 'worker-pod'
    daily.work_aws(engine, state, day, record)
    assert state.read()[1]['status'] == 'done'
    rows = daily.machine_rows(engine, daily.aws.ACCOUNT_ID, day)
    assert [(r['cpu_percent_sum'], r['cpu_peak_percent']) for r in rows] == [(0, 0), (0, 0)]
    assert [r['cpu_sample_minutes'] for r in rows] == [0, 1440]
    with pytest.raises(ValueError, match='duplicate'):
        daily.plan_aws(engine, state, day, bq)
    assert len(cloudwatch.measured) == 2


@pytest.mark.parametrize('count', [21, 5000])
def test_aws_ten_task_batches_recycle_idle_connections_and_finish_the_whole_day(engine, state, cloudwatch, count):
    day = daily.target_day()
    daily.plan_aws(engine, state, day, BigQuery(day, count=count))
    recycled_after = []
    event.listen(engine, 'engine_disposed', lambda _: recycled_after.append(len(cloudwatch.measured)))
    daily.work_aws(engine, state, day, state.read()[1])
    assert state.read()[1]['status'] == 'done'
    assert len(cloudwatch.measured) == len(set(cloudwatch.measured)) == count
    # Real native SQLite task claims/results, with a fresh pool before the first
    # ten tasks and after every acknowledged batch, including the final partial.
    assert recycled_after == [*range(0, count, 10), count]


def test_aws_db_disconnect_after_one_committed_batch_is_not_replayed(engine, state, cloudwatch):
    day = daily.target_day()
    daily.plan_aws(engine, state, day, BigQuery(day, count=21))
    publication = state.read()[1]
    disposals = []
    event.listen(engine, 'engine_disposed', lambda _: disposals.append(1))

    def disconnect(conn, cursor, statement, parameters, context, executemany):
        if len(disposals) >= 2 and statement.lstrip().upper().startswith('SELECT'):
            raise OperationalError(statement, parameters, RuntimeError(2013, 'lost connection'))

    event.listen(engine, 'before_cursor_execute', disconnect)
    try:
        with pytest.raises(OperationalError):
            daily.work_aws(engine, state, day, publication)
    finally:
        event.remove(engine, 'before_cursor_execute', disconnect)
    assert len(cloudwatch.measured) == 10 and len(disposals) == 2
    assert state.read()[1]['status'] == 'working'
    with engine.connect() as conn:
        statuses = conn.execute(select(tasks.c.status)).scalars().all()
    assert statuses.count('done') == 10 and statuses.count('pending') == 11
    # A second invocation cannot take over the uncertain state or re-read CPU.
    with pytest.raises(ValueError, match='state changed'):
        daily.work_aws(engine, state, day, publication)
    assert len(cloudwatch.measured) == 10


def test_aws_time_budget_stops_before_starting_another_batch(engine, state, cloudwatch, monkeypatch):
    day = daily.target_day()
    daily.plan_aws(engine, state, day, BigQuery(day, count=21))
    clock = iter([0, 0, daily.AWS_WORK_SECONDS])
    monkeypatch.setattr(daily, 'time', SimpleNamespace(monotonic=lambda: next(clock)))
    with pytest.raises(ValueError, match='time budget exhausted'):
        daily.work_aws(engine, state, day, state.read()[1])
    assert len(cloudwatch.measured) == 10
    assert state.read()[1]['status'] == 'working'
    assert sum(row['cpu_peak_percent'] is not None
               for row in daily.machine_rows(engine, daily.aws.ACCOUNT_ID, day)) == 10


def test_aws_not_due_pending_tasks_fail_without_spinning_or_cloud_reads(engine, state, cloudwatch):
    day = daily.target_day()
    daily.plan_aws(engine, state, day, BigQuery(day, count=21))
    with engine.begin() as conn:
        conn.execute(tasks.update().values(due_at=datetime.now(UTC).replace(tzinfo=None)+timedelta(days=1)))
    with pytest.raises(ValueError, match='no progress'):
        daily.work_aws(engine, state, day, state.read()[1])
    assert cloudwatch.measured == [] and state.read()[1]['status'] == 'working'


def test_aws_missing_cpu_stops_without_requery_or_false_completion(engine, state, cloudwatch):
    day = daily.target_day()
    daily.plan_aws(engine, state, day, BigQuery(day))
    cloudwatch.missing = True
    with pytest.raises(ValueError, match='source/lease/checkpoint'):
        daily.work_aws(engine, state, day, state.read()[1])
    assert state.read()[1]['status'] == 'working'
    assert len(cloudwatch.measured) == 2
    with pytest.raises(ValueError, match='not settled'):
        daily.plan_aws(engine, state, day+timedelta(days=1), BigQuery(day))


@pytest.mark.parametrize('estimate', [daily.aws.MAX_BILLING_BYTES + 1, None])
def test_bq_cap_failure_does_not_claim_state_or_write_tasks(engine, state, estimate):
    bq = BigQuery(daily.target_day(), estimate=estimate)
    with pytest.raises(ValueError, match='estimate'):
        daily.plan_aws(engine, state, daily.target_day(), bq)
    assert state.read()[1] is None and len(bq.calls) == 1
    assert daily.machine_rows(engine, daily.aws.ACCOUNT_ID, daily.target_day()) == []


def test_worker_rejects_missing_planner_and_state_cas_conflict(state):
    with pytest.raises(ValueError, match='absent/not ready'):
        daily.wait_for_plan(state, daily.target_day(), timeout=0)
    state.api.conflict = True
    with pytest.raises(ValueError, match='409'):
        state.replace(None, {'status': 'planning'})
    assert state.read()[1] is None


def test_beijing_target_changes_at_utc_1600_not_utc_midnight():
    assert daily.target_day(datetime(2026, 12, 16, 15, 59, tzinfo=UTC)) == date(2026, 12, 13)
    assert daily.target_day(datetime(2026, 12, 16, 16, 0, tzinfo=UTC)) == date(2026, 12, 14)
    with pytest.raises(ValueError, match='timezone-aware'):
        daily.target_day(datetime(2026, 12, 16))


@pytest.mark.parametrize('status', [{}, {'active': 1}, {'failed': 1}])
def test_one_way_avoidance_rejects_pending_running_or_retrying_cost_jobs(monkeypatch, status):
    monkeypatch.setenv('JOB_NAME', 'own-job')
    api = Kube()
    api.jobs = [{'metadata': {'name': 'l4-manual-publish'}, 'status': status}]
    with pytest.raises(ValueError, match='yield'):
        daily.yield_to_writers(api)
    assert api.obj.get('data') is None


def test_one_way_avoidance_ignores_self_terminal_and_unrelated_jobs(monkeypatch):
    monkeypatch.setenv('JOB_NAME', 'cost-own')
    api = Kube()
    api.jobs = [{'metadata': {'name': 'cost-own'}}, {'metadata': {'name': 'cost-old'},
                'status': {'conditions': [{'type': 'Failed', 'status': 'True'}]}},
                {'metadata': {'name': 'ci-derived'}}]
    daily.yield_to_writers(api)


def test_reader_may_pass_the_same_plan_pod_tail_only_after_ready_evidence(monkeypatch):
    monkeypatch.setenv('JOB_NAME', 'worker')
    api = Kube()
    api.jobs = [{'metadata': {'name': 'cost-plan'}, 'status': {'active': 1}}]
    with pytest.raises(ValueError, match='yield'):
        daily.yield_to_writers(api)
    daily.yield_to_writers(api, finished_plan_job='cost-plan')


def test_aws_missing_or_extra_fact_identity_blocks_worker_before_cloud_read(engine, state, cloudwatch):
    day = daily.target_day()
    daily.plan_aws(engine, state, day, BigQuery(day))
    with engine.begin() as conn:
        conn.execute(machines.update().where(machines.c.machine_id == 'i-00000000000000001')
                     .values(machine_id='i-00000000000000009'))
    with pytest.raises(ValueError, match='identity mismatch'):
        daily.work_aws(engine, state, day, state.read()[1])
    assert cloudwatch.measured == [] and state.read()[1]['status'] == 'ready'


def test_bq_query_failure_leaves_no_claim_or_business_writes(engine, state):
    class UnavailableBQ:
        def query(self, *args, **kwargs):
            raise OSError('source unavailable')
    with pytest.raises(OSError):
        daily.plan_aws(engine, state, daily.target_day(), UnavailableBQ())
    assert state.read()[1] is None
    assert daily.machine_rows(engine, daily.aws.ACCOUNT_ID, daily.target_day()) == []


def test_main_wires_isolated_aws_phases_and_allows_only_finished_plan_tail(engine, state, cloudwatch, monkeypatch):
    from cost_insight.common import bigquery
    monkeypatch.setattr(daily, 'KubernetesAPI', lambda: state.api)
    monkeypatch.setattr(daily, 'build_engine', lambda: engine)
    monkeypatch.setattr(bigquery, 'build_billing_bigquery_client', lambda: BigQuery(daily.target_day()))
    assert daily.main('aws-plan') == 0
    record = state.read()[1]
    state.api.jobs = [{'metadata': {'name': record['plan_job']}, 'status': {'active': 1}}]
    monkeypatch.setenv('POD_UID', 'reader-pod')
    monkeypatch.setenv('JOB_NAME', 'cost-reader')
    assert daily.main('aws-work') == 0
    assert state.read()[1]['status'] == 'done'
    assert state.read()[1]['owner'] == 'reader-pod'


def test_main_yields_before_database_engine_is_created(state, monkeypatch):
    state.api.jobs = [{'metadata': {'name': 'cost-heavy'}}]
    monkeypatch.setattr(daily, 'KubernetesAPI', lambda: state.api)
    def forbidden_database():
        raise AssertionError('DB must not be opened')
    monkeypatch.setattr(daily, 'build_engine', forbidden_database)
    with pytest.raises(ValueError, match='yield'):
        daily.main('tencent')


@pytest.mark.parametrize('count', [0, 5001])
def test_empty_or_excessive_cur_inventory_never_plans(engine, state, count):
    with pytest.raises(ValueError, match='1..5000|billing evidence'):
        daily.plan_aws(engine, state, daily.target_day(), BigQuery(daily.target_day(), count=count))
    assert state.read()[1] is None
