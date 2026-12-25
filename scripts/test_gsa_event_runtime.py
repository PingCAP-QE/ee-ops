"""Runtime contracts for the existing HMAC listener and GSA source callers."""
import json
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]

class GSAEventRuntimeTest(unittest.TestCase):
    def test_gcp_delegation_uses_one_stable_route_and_existing_gsa_authority(self):
        release = yaml.safe_load((ROOT / 'apps/gcp/github-token-broker/release.yaml').read_text())
        self.assertEqual(release['spec']['values']['gsa'], {
            'url': 'https://gsa-onboarding.tibuild.svc:8443',
            'repositoryPatterns': ['*/*'],
            'caConfigMap': 'github-token-broker-ca',
        })
        tke = yaml.safe_load((ROOT / 'apps/tencentcloud/github-token-broker/release.yaml').read_text())
        self.assertNotIn('gsa', tke['spec']['values'])

    def setUp(self):
        doc = yaml.safe_load((ROOT / 'apps/gcp/tekton/configs/triggers/event-listeners/el-tibuild.yaml').read_text())
        self.groups = {g['name']: g for g in doc['spec']['triggerGroups']}
        self.assertEqual(len(self.groups), len(doc['spec']['triggerGroups']))

    def test_all_groups_verify_hmac_before_scenario_selection(self):
        for name, group in self.groups.items():
            with self.subTest(group=name):
                signature, cel = group['interceptors']
                self.assertEqual(signature['ref']['name'], 'github')
                self.assertEqual(signature['params'], [{
                    'name': 'secretRef', 'value': {'secretName': 'el-tibuild-webhook', 'secretKey': 'secret'},
                }])
                self.assertEqual(cel['ref']['name'], 'cel')

    def test_only_unified_types_and_explicit_signed_scenarios(self):
        routes = {
            'tibuild-fake-github-pr': (
                'pull_request', "in ['dev', 'hotfix']",
                " && body.action in ['opened', 'synchronize', 'reopened']",
            ),
            'tibuild-fake-github-gsa': (
                'pull_request', "== 'gsa'",
                " && body.action in ['opened', 'synchronize', 'reopened']",
            ),
            'tibuild-fake-github-branch-push': ('push', "in ['dev', 'hotfix']", ''),
            'tibuild-fake-github-tag-create': ('create', "in ['dev', 'hotfix']", " && body.ref_type == 'tag'"),
            'tibuild-refresh': (
                'push', "== 'refresh'", " && !has(body.tibuild.builderImage) && body.ref.startsWith('refs/heads/')",
            ),
        }
        self.assertEqual(set(self.groups), set(routes))
        for name, (event, scenarios, extra) in routes.items():
            with self.subTest(group=name):
                cel = self.groups[name]['interceptors'][1]
                filters = [p['value'] for p in cel['params'] if p['name'] == 'filter']
                self.assertEqual(filters, [
                    f"header.canonical('ce-type') == 'net.pingcap.tibuild.devbuild.{event}' "
                    "&& has(body.tibuild) && has(body.tibuild.scenario) && !has(body.tibuild.registry) "
                    f"&& body.tibuild.scenario {scenarios}{extra}"
                ])

    def test_gsa_and_refresh_receivers_stay_isolated(self):
        for name, group in self.groups.items():
            selector = group['triggerSelector']['labelSelector']
            label = name if name == 'tibuild-refresh' else name.removeprefix('tibuild-')
            self.assertEqual(selector, {'matchLabels': {'type': label}})
            params = group['interceptors'][1]['params']
            overlays, = [p['value'] for p in params if p['name'] == 'overlays']
            expected = {'scenario', 'ce-context'}
            if label in ('fake-github-branch-push', 'tibuild-refresh'):
                expected.add('short-ref')
            self.assertCountEqual([o['key'] for o in overlays], expected)
            self.assertIn({'key': 'scenario', 'expression': 'body.tibuild.scenario'}, overlays)

    def test_gsa_broker_authorizes_only_checkout_and_tibuild_callers(self):
        docs = yaml.safe_load_all((ROOT / 'apps/gcp/tibuild/gsa-onboarding/credential-api.yaml').read_text())
        policy = next(d for d in docs if d['kind'] == 'ConfigMap')['data']['policy.json']
        policy = json.loads(policy)
        self.assertEqual(policy['relay'], {'namespace': 'github-token-broker', 'service_account': 'github-token-broker'})
        self.assertEqual(policy['callers'], [
            {'namespace': 'ee-cd', 'service_account': 'github-bot'},
            {'namespace': 'tibuild', 'service_account': 'v2-tibuild-v2'},
        ])

if __name__ == '__main__':
    unittest.main()
