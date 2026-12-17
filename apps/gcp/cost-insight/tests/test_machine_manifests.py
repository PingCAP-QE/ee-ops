"""Render and check the actual CronJobs, identities and hashed script/profile mounts."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]
IMAGE = ('ghcr.io/pingcap-qe/ee-apps/cost-insight-jobs:v2026.12.13-21-gc41b4aef'
         '@sha256:db698929b146b087e3cfb08fbff9c9919c94cfff31e225ea16cd712faa50ed75')


def rendered():
    raw = subprocess.check_output(['kustomize', 'build', str(ROOT)])
    # System Ruby/Psych reads YAML; no new Python or runtime dependency.
    return json.loads(subprocess.check_output(
        ['ruby', '-ryaml', '-rjson', '-e', 'puts JSON.generate(YAML.load_stream(STDIN.read))'], input=raw))


def test_machine_crons_pin_tested_build_and_keep_phase_credentials_separate():
    docs = rendered()
    objects = {(row['kind'], row['metadata']['name']): row for row in docs}
    names = {
        'cost-insight-tencent-machine-daily': ('0 19 * * *', 'ci-dashboard', 'tencent'),
        'cost-insight-aws-ec2-daily-plan': ('0 20 * * *', 'ci-dashboard', 'aws-plan'),
        'cost-insight-aws-ec2-daily-work': ('5 20 * * *', 'cost-insight-ec2-reader', 'aws-work'),
    }
    for name, (schedule, sa, phase) in names.items():
        cron = objects['CronJob', name]
        spec = cron['spec']
        assert spec['schedule'] == schedule and spec['timeZone'] == 'Asia/Shanghai'
        assert spec['suspend'] is (phase != 'tencent')
        assert spec['concurrencyPolicy'] == 'Forbid'
        job = spec['jobTemplate']['spec']
        assert job['backoffLimit'] == 0
        assert job['activeDeadlineSeconds'] == {'tencent': 3600, 'aws-plan': 1800, 'aws-work': 14400}[phase]
        pod = job['template']['spec']
        assert pod['serviceAccountName'] == sa and pod['automountServiceAccountToken'] is False
        assert pod['restartPolicy'] == 'Never'
        container, = pod['containers']
        assert container['image'] == IMAGE
        assert container['command'] == ['python', '-u', '/run/code/machine-daily.py']
        assert container['args'] == [phase]
        assert container['securityContext']['readOnlyRootFilesystem'] is True
        env = {row['name']: row.get('value') for row in container['env']}
        assert not any('KAFKA' in key for key in env)
        sources = {row['secretRef']['name'] for row in container['envFrom']}
        assert sources == ({'ci-dashboard-eq-prd-insight-db', 'cost-insight-tencent-billing'}
                           if phase == 'tencent' else {'ci-dashboard-eq-prd-insight-db'})
        volumes = {row['name']: row for row in pod['volumes']}
        code_name = volumes['code']['configMap']['name']
        assert code_name.startswith('machine-utilization-daily-code-')
        assert objects['ConfigMap', code_name]['data']['machine-daily.py'] == (ROOT/'machine-daily.py').read_text()
        if phase == 'aws-work':
            assert env['AWS_ROLE_ARN'] == 'arn:aws:iam::946646677266:role/CostInsightEc2CpuReader'
            assert env['AWS_EC2_METADATA_DISABLED'] == 'true'
            token, = volumes['aws-identity']['projected']['sources']
            assert token['serviceAccountToken']['audience'] == 'sts.amazonaws.com'
            assert not any('BQ' in key or key.startswith('GOOGLE_') for key in env)
        else:
            assert 'aws-identity' not in volumes and not any(key.startswith('AWS_') for key in env)
        if phase == 'aws-plan':
            assert env['COST_INSIGHT_BILLING_BQ_PROJECT'] == 'pingcap-testing-account'
            assert env['COST_INSIGHT_BILLING_BQ_LOCATION'] == 'US'
        if phase == 'tencent':
            profile_name = volumes['profile']['configMap']['name']
            profile = json.loads(objects['ConfigMap', profile_name]['data']['profile.json'])
            assert profile['account_id'] == '100050658403'
            assert profile['pod_collection_enabled'] is False
            assert profile['regions'] == ['ap-beijing', 'ap-hongkong']


def test_daily_handoff_is_app_owned_and_rbac_cannot_mutate_jobs_or_read_secrets():
    docs = rendered()
    objects = {(row['kind'], row['metadata']['name']): row for row in docs}
    state = objects['ConfigMap', 'aws-ec2-utilization-daily-state']
    assert 'data' not in state and 'binaryData' not in state
    assert state['metadata']['annotations'] == {
        'kustomize.toolkit.fluxcd.io/ssa': 'Merge',
        'kustomize.toolkit.fluxcd.io/prune': 'disabled',
    }
    role = objects['Role', 'cost-insight-machine-daily-state']
    assert role['rules'] == [
        {'apiGroups': [''], 'resources': ['configmaps'],
         'resourceNames': ['aws-ec2-utilization-daily-state'], 'verbs': ['get', 'patch']},
        {'apiGroups': ['batch'], 'resources': ['jobs'], 'verbs': ['list']},
    ]
    reader = objects['ServiceAccount', 'cost-insight-ec2-reader']
    assert reader['automountServiceAccountToken'] is False
    assert not reader['metadata'].get('annotations', {}).get('iam.gke.io/gcp-service-account')
