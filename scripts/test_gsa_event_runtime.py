"""Runtime contracts for the existing HMAC listener and GSA source callers."""
import json
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]

class GSAEventRuntimeTest(unittest.TestCase):
    def test_gcp_broker_pins_explicit_delegation_candidates(self):
        release = yaml.safe_load((ROOT / 'apps/gcp/github-token-broker/release.yaml').read_text())
        # Routing is not authorization: private caller grants and GSA registration
        # remain independent and must not be copied into this public configuration.
        self.assertEqual(release['spec']['values']['gsa'], {
            'url': 'https://gsa-onboarding.tibuild.svc:8443',
            'repositoryPatterns': ['pingcap/*-ghsa-*', 'PingCAP-QE/*-ghsa-*'],
            'caConfigMap': 'github-token-broker-ca',
        })

    def test_tencentcloud_broker_does_not_enable_delegation(self):
        release = yaml.safe_load((ROOT / 'apps/tencentcloud/github-token-broker/release.yaml').read_text())
        self.assertNotIn('gsa', release['spec']['values'])

    def test_gsa_only_pr_keeps_hmac_before_trigger_selection(self):
        doc = yaml.safe_load((ROOT / 'apps/gcp/tekton/configs/triggers/event-listeners/el-tibuild.yaml').read_text())
        groups = {g['name']: g for g in doc['spec']['triggerGroups']}
        for suffix, event in [('pr', 'pull_request')]:
            group = groups['tibuild-fake-github-' + suffix]
            signature = group['interceptors'][0]
            self.assertEqual(signature['ref']['name'], 'github')
            self.assertEqual(signature['params'][0]['value'], {'secretName': 'el-tibuild-webhook', 'secretKey': 'secret'})
            filters = [p['value'] for i in group['interceptors'] for p in i['params'] if p['name'] == 'filter']
            self.assertTrue(any('net.pingcap.tibuild.gsa.' + event in value for value in filters))
            selector = group['triggerSelector']['labelSelector']['matchExpressions']
            self.assertEqual(selector[0]['key'], 'type')
            self.assertEqual(selector[0]['operator'], 'In')
            self.assertIn('fake-github-gsa', selector[0]['values'])

    def test_gsa_push_and_create_are_not_admitted(self):
        doc = yaml.safe_load((ROOT / 'apps/gcp/tekton/configs/triggers/event-listeners/el-tibuild.yaml').read_text())
        for group in doc['spec']['triggerGroups']:
            if group['name'] == 'tibuild-fake-github-pr':
                continue
            self.assertNotIn('net.pingcap.tibuild.gsa.', json.dumps(group['interceptors']))
            self.assertNotIn('fake-github-gsa', json.dumps(group['triggerSelector']))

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
