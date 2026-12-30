"""Pin the externally reachable callbacks to the reviewed TiRelease handlers."""

import json
from pathlib import Path
import subprocess
import unittest


class TiReleaseWebhookTest(unittest.TestCase):
    def test_public_callbacks(self):
        path = Path(__file__).resolve().parents[2] / 'apps/prod2/tirelease'
        yaml = subprocess.check_output(['kustomize', 'build', str(path)], text=True)
        routes = json.loads(subprocess.check_output(
            ['yq', 'eval-all', '-j', '[select(.kind == "HTTPRoute")]', '-'],
            input=yaml, text=True))
        host = 'webhook-tirelease.pingcap.net'
        public = [route for route in routes if host in route['spec'].get('hostnames', [])]
        self.assertEqual([r['metadata']['name'] for r in public], ['tirelease-webhook-external'])
        spec = public[0]['spec']
        self.assertEqual(spec['hostnames'], [host])
        self.assertEqual(spec['parentRefs'], [
            {'kind': 'Gateway', 'name': 'external-https', 'namespace': 'infra'}])
        rules = spec['rules']
        self.assertEqual(len(rules), 3)
        for rule in rules:
            self.assertEqual(rule['backendRefs'], [{'name': 'tirelease-webhook', 'port': 80}])
            self.assertNotIn('filters', rule)

        github = {'X-Hub-Signature-256': '^sha256=[0-9a-fA-F]+$'}
        jira = {'Authorization': '(?i)^Bearer +[^[:space:],]+$'}
        connector = {'X-Base-Signature': '^[0-9a-fA-F]{40}$',
                     'X-Base-Request-Timestamp': '.+', 'X-Base-Request-Nonce': '.+'}
        # Feishu checks its envelope in the backend. Only the static
        # descriptor is public. Table enumeration stays internal.
        expected = {
            ('POST', ''): github,
            ('POST', '/jira/cb/create'): jira,
            ('POST', '/jira/tidbx/branch/create'): jira,
            ('GET', '/jira/tidbx/git/tag'): jira,
            ('GET', '/jira/cb/customers'): jira,
            ('POST', '/feishu'): {},
            ('POST', '/feishu/v2'): {},
            ('POST', '/feishu/connector/table/meta'): connector,
            ('POST', '/feishu/connector/table/records'): connector,
            ('GET', '/feishu/connector/meta.json'): {},
        }
        timeouts = {
            '/webhook/feishu/connector/table/meta': '120s',
            '/webhook/feishu/connector/table/records': '300s',
        }
        self.assertCountEqual(
            [(rule['timeouts'], match['path']['value'])
             for rule in rules for match in rule['matches']],
            [({'request': timeouts.get('/webhook' + suffix, '60s')}, '/webhook' + suffix)
             for _, suffix in expected])
        matches = [match for rule in rules for match in rule['matches']]
        self.assertCountEqual(matches, [
            {'method': method, 'path': {'type': 'Exact', 'value': '/webhook' + suffix},
             **({'headers': [{'name': k, 'type': 'RegularExpression', 'value': v}
                             for k, v in headers.items()]} if headers else {})}
            for (method, suffix), headers in expected.items()])


if __name__ == '__main__':
    unittest.main()
