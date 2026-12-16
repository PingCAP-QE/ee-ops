"""Pinned machine-only daily orchestration; no Kafka, Pod collection or repair."""
import copy
import hashlib
import json
import logging
import math
import os
import sys
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import event, or_, select, text

from cost_insight.common.db import build_engine
from cost_insight.jobs.retry_failed_warehouse_jobs import KubernetesAPI
from cost_insight.utilization import aws, policy, runner, store, tencent
from cost_insight.utilization.schema import contexts, machines, tasks, workloads

STATE_PATH = '/api/v1/namespaces/apps/configmaps/aws-ec2-utilization-daily-state'
MAX_CANDIDATES = 5000
AWS_WORK_BATCH_SIZE = 10
AWS_WORK_SECONDS = 3 * 3600


class DailyError(ValueError):
    """Static, credential-free orchestration reason safe for Job output."""


def require(condition, reason):
    if not condition:
        raise DailyError(reason)


def emit(event_name, **values):
    print(json.dumps({'event': event_name, **values}, sort_keys=True), flush=True)


def target_day(now=None):
    now = now or datetime.now(UTC)
    require(now.tzinfo is not None, 'timezone-aware clock required')
    return policy.usage_date(now) - timedelta(days=3)


def yield_to_writers(api, *, finished_plan_job=None):
    """One-way avoidance, NOT a global lock; never suspend another writer."""
    own = os.environ['JOB_NAME']
    for job in api.list_jobs():
        meta, status = job['metadata'], job.get('status', {})
        if meta['name'] in (own, finished_plan_job) or job.get('spec', {}).get('suspend'):
            continue
        if any(c.get('status') == 'True' and c.get('type') in ('Complete', 'Failed')
               for c in status.get('conditions', [])):
            continue
        labels = meta.get('labels', {})
        if (labels.get('app.kubernetes.io/part-of') == 'cost-insight'
                or labels.get('managed-by') == 'gke-batched-data-rebuild'
                or meta['name'].startswith(('cost-', 'ec2-', 'azure-', 'tencent-', 'l4-', 'util-aws-', 'util-tencent-'))):
            # Includes a just-created/Pending Job with no active counter yet.
            raise ValueError('another cost Job is not terminal; yield without mutation')


def refresh_machine_capacity(engine):
    """Real maintenance, limited to expired Tencent terminal machine checkpoints.

    No timestamps/statistics/health policy are synthesized. Every transaction
    checks the permitted population under the shared guard. Pod data and
    nonterminal tasks stop the run; only native machine-checkpoint expiry is allowed.
    """
    def no_business_writes(conn, cursor, statement, parameters, context, executemany):
        normalized = ' '.join(statement.lower().replace('`', '').split())
        verb = normalized.split(' ', 1)[0]
        if verb in ('insert', 'update', 'delete', 'replace'):
            allowed = normalized.startswith(('insert into cost_job_state ', 'update cost_job_state '))
            if (normalized.startswith('delete from utilization_task where utilization_task.id in (')
                    and ' and utilization_task.account_id = ' in normalized):
                # The pinned native routine chooses expired terminal IDs while
                # holding the same guard; require its explicit account predicate.
                allowed = all(p.get('account_id_1') == policy.ACCOUNT_ID
                              for p in context.compiled_parameters)
            require(allowed, 'maintenance would mutate unauthorized business data')
        else:
            require(verb in ('select', 'show', 'set', 'begin', 'commit', 'rollback'),
                    'unexpected maintenance SQL')

    def prove_empty_under_guard(conn, cursor, statement, parameters, context, executemany):
        normalized = ' '.join(statement.lower().replace('`', '').split())
        if normalized.startswith('select watermark_json from cost_job_state '):
            # _state(lock=True) follows BEGIN PESSIMISTIC / BEGIN IMMEDIATE in
            # every real maintenance transaction. All V3 admission shares this guard.
            require(conn.dialect.name == 'sqlite' or normalized.endswith('for update'),
                    'capacity preflight must hold the utilization guard')
            for table in (contexts, workloads):
                require(conn.execute(select(table.c.account_id).where(
                    table.c.account_id == policy.ACCOUNT_ID).limit(1)).first() is None,
                    'Tencent Pod context/workload remains; no cleanup authorized')
            require(conn.execute(select(tasks.c.id).where(
                tasks.c.account_id == policy.ACCOUNT_ID,
                or_(tasks.c.kind != 'machine', tasks.c.status.not_in(store.TERMINAL)),
            ).limit(1)).first() is None, 'Tencent Pod/nonterminal task remains; no mutation authorized')

    event.listen(engine, 'before_cursor_execute', no_business_writes)
    event.listen(engine, 'after_cursor_execute', prove_empty_under_guard)
    try:
        return store.maintain(engine)
    finally:
        event.remove(engine, 'before_cursor_execute', no_business_writes)
        event.remove(engine, 'after_cursor_execute', prove_empty_under_guard)


def machine_rows(engine, account, day):
    with engine.connect() as conn:
        rows = [dict(row) for row in conn.execute(select(machines).where(
            machines.c.account_id == account, machines.c.usage_date == day
        ).limit(MAX_CANDIDATES + 1)).mappings()]
    require(len(rows) <= MAX_CANDIDATES, 'machine day exceeds bounded inventory')
    return rows


class InsertOnlyTencentDay:
    """Keep the native write transaction, but forbid replacing a committed day.

    Hooks belong to each borrowed Connection, not the shared Engine: another
    importer can commit during Monitor reads without inheriting this day's fence.
    The gate runs only after native BEGIN + guard lock, never over network I/O.
    """
    def __init__(self, engine, day):
        self.engine, self.day = engine, day

    @contextmanager
    def connect(self):
        explicit, checked = False, False

        def before(conn, cursor, statement, parameters, context, executemany):
            nonlocal explicit
            sql = ' '.join(statement.lower().replace('`', '').split())
            if sql in ('begin immediate', 'begin pessimistic'):
                explicit = True
            if sql.split(' ', 1)[0] in ('insert', 'update', 'delete', 'replace'):
                require(checked, 'Tencent write has no locked empty-day check')
                require(sql.startswith(('insert into machine_utilization_daily ',
                                        'update cost_job_state ')), 'unexpected Tencent day mutation')

        def after(conn, cursor, statement, parameters, context, executemany):
            nonlocal checked
            sql = ' '.join(statement.lower().replace('`', '').split())
            if not explicit or not sql.startswith('select watermark_json from cost_job_state '):
                return  # Ordinary _ready reads do not acquire the write gate.
            require(conn.dialect.name == 'sqlite' or sql.endswith('for update'),
                    'Tencent empty-day check must hold the native guard')
            # A separate alias avoids consuming the native _state result cursor
            # or recursively triggering this callback. The row lock is still held.
            value = conn.execute(text('SELECT watermark_json AS empty_day_state FROM cost_job_state '
                                      'WHERE job_name=:key'), {'key': policy.GUARD_KEY}).scalar_one()
            state = value if isinstance(value, dict) else json.loads(value)
            require(str(self.day) not in state.get('imported_days', []),
                    'Tencent day committed during source read; refusing replacement')
            require(conn.execute(select(machines.c.id).where(
                machines.c.account_id == policy.ACCOUNT_ID, machines.c.usage_date == self.day,
            ).limit(1)).first() is None, 'Tencent facts appeared during source read; refusing replacement')
            checked = True

        with self.engine.connect() as conn:
            event.listen(conn, 'before_cursor_execute', before)
            event.listen(conn, 'after_cursor_execute', after)
            try:
                yield conn
            finally:
                event.remove(conn, 'before_cursor_execute', before)
                event.remove(conn, 'after_cursor_execute', after)


def run_tencent(engine, profile, day):
    require(profile['account_id'] == policy.ACCOUNT_ID and not profile['pod_collection_enabled'],
            'machine-only Tencent profile required')
    results = []
    refreshed = False
    reader = None  # One native request/byte budget shared by D-3 and D-4.
    # Explicit days avoid the upstream default's unconditional D-4 replacement.
    for usage_day in (day, day - timedelta(days=1)):
        try:
            state = store.load_state(engine)
            if usage_day < date.fromisoformat(state['start_date']):
                results.append({'day': str(usage_day), 'status': 'before_start'})
                continue
            rows = machine_rows(engine, policy.ACCOUNT_ID, usage_day)
            if str(usage_day) in state.get('imported_days', []):
                require(bool(rows), 'imported day has no facts; explicit investigation required')
                results.append({'day': str(usage_day), 'status': 'already_imported', 'rows': len(rows)})
                continue
            require(not rows, 'unmarked existing facts; automatic replacement is not authorized')
            if not refreshed:
                refresh_machine_capacity(engine)
                refreshed = True
            if reader is None:
                reader = runner.TencentReader(profile)
            result = runner.sync_machine_daily(
                InsertOnlyTencentDay(engine, usage_day), profile, usage_day=usage_day, reader=reader,
            )
            require(result['verified_rows'] == result['billed_machines'] > 0,
                    'Tencent inventory/readback count mismatch')
            require(len(machine_rows(engine, policy.ACCOUNT_ID, usage_day)) == result['verified_rows'],
                    'Tencent committed fact count mismatch')
            results.append({'day': str(usage_day), 'status': 'imported', **result})
        except Exception as exc:  # noqa: BLE001 -- isolate dates; never log SDK/DB details.
            results.append({'day': str(usage_day), 'status': 'failed', 'error_type': type(exc).__name__,
                            'reason': str(exc) if isinstance(exc, DailyError) else None})
    emit('tencent_machine_daily', days=results)
    return 2 if any(row['status'] == 'failed' for row in results) else 0


def identity_hash(keys):
    return hashlib.sha256(json.dumps(sorted(keys), separators=(',', ':')).encode()).hexdigest()


class State:
    """Single named ConfigMap CAS; uncertain attempts are never taken over."""
    def __init__(self, api):
        require(api.namespace == 'apps', 'apps namespace required')
        self.api, self.uid = api, None
        self.owner = os.environ['POD_UID']
        require(bool(self.owner), 'POD_UID required')

    def read(self):
        obj = self.api._request('GET', STATE_PATH)
        require(isinstance(obj, dict), 'daily state must be pre-provisioned')
        meta = obj.get('metadata', {})
        require(meta.get('name') == STATE_PATH.rsplit('/', 1)[1] and meta.get('uid')
                and meta.get('resourceVersion') and not meta.get('deletionTimestamp'),
                'invalid daily state metadata')
        require(self.uid is None or self.uid == meta['uid'], 'daily state identity changed')
        self.uid = meta['uid']
        data = obj.get('data', {})
        require(isinstance(data, dict) and set(data) <= {'current.json'}, 'unknown state data')
        record = json.loads(data.get('current.json', 'null'))
        require(record is None or isinstance(record, dict), 'invalid current state')
        return obj, record

    def replace(self, expected, record):
        obj, current = self.read()
        require(current == expected, 'daily state changed; no takeover')
        encoded = json.dumps(record, sort_keys=True)
        require(len(encoded.encode()) < 16384, 'daily summary exceeds bound')
        self.api._request('PATCH', STATE_PATH, {
            'metadata': {'resourceVersion': obj['metadata']['resourceVersion']},
            'data': {'current.json': encoded},
        }, content_type='application/merge-patch+json')
        require(self.read()[1] == record, 'daily state write not confirmed; stop')
        return record


class InventoryClient:
    """Native BQ dry-run before the one uncached, capped CUR query."""
    def __init__(self, client):
        self.client = client

    def query(self, query, *, job_config):
        config = copy.deepcopy(job_config)
        require(config.maximum_bytes_billed == aws.MAX_BILLING_BYTES, 'BQ cap changed')
        config.dry_run, config.use_query_cache = True, False
        dry = self.client.query(query, job_config=config)
        require(type(dry.total_bytes_processed) is int
                and 0 <= dry.total_bytes_processed <= aws.MAX_BILLING_BYTES, 'BQ estimate exceeds cap')
        actual = copy.deepcopy(job_config)
        actual.use_query_cache = False
        return self.client.query(query, job_config=actual)


def ec2_evidence(engine, day):
    rows = machine_rows(engine, aws.ACCOUNT_ID, day)
    keys = {(row['region'], row['machine_id']) for row in rows}
    require(len(keys) == len(rows) and all(row['resource_class'] == 'ec2'
            and row['cluster_id'] == '' for row in rows), 'unexpected EC2 fact identity')
    with engine.connect() as conn:
        checkpoints = [dict(row) for row in conn.execute(select(tasks).where(
            tasks.c.account_id == aws.ACCOUNT_ID, tasks.c.kind == 'machine',
            tasks.c.window_start == policy.day_start(day)
        ).limit(MAX_CANDIDATES + 1)).mappings()]
    require(len(checkpoints) == len(rows), 'EC2 task/fact count mismatch')
    task_keys = set()
    for task in checkpoints:
        payload = task['payload_json']
        require(payload['resource_class'] == 'ec2' and payload['cluster_id'] == ''
                and payload['contract_version'] == store.EC2_CONTRACT
                and task['window_end'] == policy.day_start(day + timedelta(days=1)),
                'EC2 task contract/window mismatch')
        task_keys.add((payload['region'], payload['machine_id']))
    require(task_keys == keys and len(task_keys) == len(checkpoints), 'EC2 task/fact identity mismatch')
    return rows, checkpoints, keys


def verify_plan(engine, day, publication, *, complete=False):
    require(publication.get('day') == str(day) and type(publication.get('candidates')) is int
            and 1 <= publication['candidates'] <= MAX_CANDIDATES, 'invalid same-day EC2 publication')
    rows, checkpoints, keys = ec2_evidence(engine, day)
    require(len(keys) == publication['candidates'] and identity_hash(keys) == publication['identity_sha256'],
            'EC2 facts differ from fresh CUR plan')
    if complete:
        require(all(task['status'] == 'done' for task in checkpoints), 'EC2 day has unsettled tasks')
        for row in rows:
            avg, peak = row['cpu_percent_sum'], row['cpu_peak_percent']
            require(peak is not None and math.isfinite(avg) and math.isfinite(peak)
                    and 0 <= avg <= 100 and 0 <= peak <= 100 and avg <= peak + 1e-9,
                    'EC2 CPU missing or invalid')
            require(row['memory_percent_sum'] == row['memory_sample_minutes'] == 0
                    and row['memory_peak_percent'] is None, 'EC2 memory must remain absent')
    return len(keys)


def plan_aws(engine, state, day, client):
    previous = state.read()[1]
    require(previous is None or (previous.get('status') == 'done'
            and date.fromisoformat(previous['day']) < day), 'previous EC2 execution not settled or duplicate')
    snapshot = aws.fetch_inventory(day, client=InventoryClient(client))
    keys = {(row['region'], row['instance_id']) for row in snapshot['instances']}
    record = {'day': str(day), 'status': 'planning', 'owner': state.owner,
              'plan_job': os.environ['JOB_NAME'],
              'candidates': len(keys), 'identity_sha256': identity_hash(keys)}
    require(1 <= len(keys) <= MAX_CANDIDATES, 'invalid EC2 candidate count')
    claimed = state.replace(previous, record)
    store.plan_ec2_day(engine, day, snapshot)
    verify_plan(engine, day, record)
    state.replace(claimed, {**record, 'status': 'ready'})
    emit('aws_ec2_plan_ready', day=str(day), candidates=len(keys), identity_sha256=record['identity_sha256'])


def wait_for_plan(state, day, *, timeout=1200):
    deadline = time.monotonic() + timeout
    while True:
        record = state.read()[1]
        if record is not None and record.get('day') == str(day):
            if record.get('status') == 'ready':
                return record
            require(record.get('status') == 'planning', 'EC2 worker duplicate or invalid same-day state')
        elif record is not None:
            require(record.get('status') == 'done' and date.fromisoformat(record['day']) < day,
                    'EC2 previous execution is unsettled or future')
        require(time.monotonic() < deadline, 'EC2 expected planner absent/not ready before wait deadline')
        time.sleep(10)


def work_aws(engine, state, day, publication):
    verify_plan(engine, day, publication)
    claimed = state.replace(publication, {**publication, 'status': 'working', 'owner': state.owner})
    done = 0
    deadline = time.monotonic() + AWS_WORK_SECONDS
    # Production backfill verified ten-task batches plus idle-pool recycling.
    # At most 500 batches cover 5,000 machines; never retry an uncertain call.
    engine.dispose()
    for _ in range((MAX_CANDIDATES + AWS_WORK_BATCH_SIZE - 1) // AWS_WORK_BATCH_SIZE):
        require(time.monotonic() < deadline, 'EC2 collection time budget exhausted; no next batch')
        result = runner.collect_machine_backfill(
            engine, None, [day], account_id=aws.ACCOUNT_ID, limit=AWS_WORK_BATCH_SIZE,
        )
        statuses = result['checkpoint_counts']
        require(not any(result.get(k, 0) for k in ('retry', 'fenced', 'ignored'))
                and set(statuses) <= {'done', 'pending'}
                and sum(statuses.values()) == publication['candidates'], 'EC2 source/lease/checkpoint failure')
        current = statuses.get('done', 0)
        require(current == publication['candidates']
                or (current > done and result['selected_ready_tasks'] > 0), 'EC2 drain made no progress')
        # Native reads/transactions have returned; only this Job's idle pool is
        # closed. This does not interrupt checked-out connections or replay SQL.
        engine.dispose()
        emit('aws_ec2_batch', day=str(day), done=current, candidates=publication['candidates'])
        if current == publication['candidates']:
            break
        done = current
    verify_plan(engine, day, publication, complete=True)
    state.replace(claimed, {**claimed, 'status': 'done'})
    emit('aws_ec2_daily_complete', day=str(day), candidates=publication['candidates'],
         identity_sha256=publication['identity_sha256'])


def main(phase):
    # Never log DB/SDK exceptions, token paths, raw billing or instance payloads.
    logging.disable(logging.CRITICAL)
    api = KubernetesAPI()
    day = target_day()
    state = State(api) if phase.startswith('aws-') else None
    publication = wait_for_plan(state, day) if phase == 'aws-work' else None
    # The ready CAS is the planner's last mutation. Its Pod can still be exiting
    # when the reader observes ready; do not mistake that tail for another writer.
    yield_to_writers(api, finished_plan_job=publication['plan_job'] if publication else None)
    require(target_day() == day, 'Beijing date changed while waiting; no rollover')
    engine = build_engine()
    try:
        if phase == 'tencent':
            return run_tencent(engine, tencent.load_profile('/run/profile/profile.json'), day)
        if phase == 'aws-plan':
            from cost_insight.common.bigquery import build_billing_bigquery_client
            client = build_billing_bigquery_client()
            try:
                plan_aws(engine, state, day, client)
            finally:
                client.close()
        elif phase == 'aws-work':
            work_aws(engine, state, day, publication)
        else:
            raise ValueError('unknown machine daily phase')
        return 0
    finally:
        engine.dispose()


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 2, 'one phase required')
        sys.exit(main(sys.argv[1]))
    except Exception as exc:  # noqa: BLE001 -- suppress credentials and SDK/SQL payloads.
        emit('machine_daily_stopped', error_type=type(exc).__name__,
             reason=str(exc) if isinstance(exc, DailyError) else None)
        sys.exit(2)
