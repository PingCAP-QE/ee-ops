#!/usr/bin/env python3
"""Offline traffic contracts for repaired rules and the temporary allow-all layer.

Models the selectors, TCP ports and CIDRs used here, not CNI, NAT, existing
connections or authentication. Runtime positive/negative probes remain required.
Uses the same kustomize/yq tools as manifest validation; no cluster access.
"""

import ipaddress
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
COMPAT_NAMESPACES = {
    'dl', 'dl-approval', 'ee-authz', 'ee-cd', 'flux-system',
    'github-token-broker', 'kafka', 'prow', 'tibuild',
}


def render(path):
    yaml = subprocess.check_output(['kustomize', 'build', str(ROOT / path)], text=True)
    docs = json.loads(subprocess.check_output(
        ['yq', 'eval-all', '-j', '[.]', '-'], input=yaml, text=True))
    return [doc for doc in docs if doc and doc['kind'] == 'NetworkPolicy']


def endpoint(namespace, labels=None, ip='10.112.1.10'):
    return {'namespace': namespace, 'labels': labels or {}, 'ip': ip}


def matches(selector, labels):
    if any(labels.get(k) != v for k, v in selector.get('matchLabels', {}).items()):
        return False
    for expression in selector.get('matchExpressions', []):
        if expression['operator'] != 'In':
            raise ValueError('Unsupported selector in offline model')
        if labels.get(expression['key']) not in expression['values']:
            return False
    return True


def peer_matches(peer, other, namespace):
    if 'ipBlock' in peer:
        block = peer['ipBlock']
        address = ipaddress.ip_address(other['ip'])
        return (address in ipaddress.ip_network(block['cidr']) and not any(
            address in ipaddress.ip_network(cidr) for cidr in block.get('except', [])))
    if 'namespaceSelector' in peer:
        if other['namespace'] is None or not matches(peer['namespaceSelector'], {
                'kubernetes.io/metadata.name': other['namespace']}):
            return False
    elif 'podSelector' in peer and other['namespace'] != namespace:
        return False
    if 'podSelector' in peer:
        return other['namespace'] is not None and matches(peer['podSelector'], other['labels'])
    return True


def allows(policies, direction, subject, other, port):
    selected = [p for p in policies
                if p['metadata'].get('namespace') == subject['namespace']
                and direction in p['spec']['policyTypes']
                and matches(p['spec']['podSelector'], subject['labels'])]
    if not selected:
        return True
    peer_key = 'from' if direction == 'Ingress' else 'to'
    for policy in selected:
        for rule in policy['spec'].get(direction.lower(), []):
            if 'ports' in rule and not any(
                    p.get('protocol', 'TCP') == 'TCP' and p.get('port') == port
                    for p in rule['ports']):
                continue
            if peer_key not in rule or any(peer_matches(
                    peer, other, subject['namespace']) for peer in rule[peer_key]):
                return True
    return False


class GCPNetworkPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = [policy for path in (
            'apps/gcp/prow/post', 'apps/gcp/tekton/configs', 'apps/gcp/dl/delivery'
        ) for policy in render(path)]
        cls.compat = render('infrastructure/gcp/network-policy-enablement')

    def test_prow_can_forward_only_to_the_intended_tekton_peer(self):
        source = endpoint('prow')
        for namespace, listener, port, expected in (
            ('ee-cd', 'github', 8080, True),
            ('ee-cd', 'notify', 8080, False),
            ('ee-cd', 'github', 9000, False),
            ('untrusted', 'github', 8080, False),
        ):
            with self.subTest(namespace=namespace, listener=listener, port=port):
                target = endpoint(namespace, {'eventlistener': listener}, '10.112.2.10')
                self.assertEqual(allows(self.rules, 'Egress', source, target, port), expected)
                if expected:
                    self.assertTrue(allows(self.rules, 'Ingress', target, source, port))

    def test_delivery_callbacks_preserve_task_and_namespace_boundaries(self):
        for task, listener in (
            ('pingcap-deliver-images', 'notify'),
            ('pingcap-deliver-binaries', 'harbor'),
        ):
            target = endpoint('ee-cd', {'eventlistener': listener})
            for namespace, source_task, port, expected in (
                ('ee-cd', task, 8080, True),
                ('ee-cd', task, 9000, False),
                ('ee-cd', 'pingcap-build-images', 8080, False),
                ('untrusted', task, 8080, False),
            ):
                with self.subTest(task=task, namespace=namespace, port=port):
                    source = endpoint(namespace, {'tekton.dev/task': source_task})
                    self.assertEqual(allows(self.rules, 'Ingress', target, source, port), expected)
            # The same delivery Task must not open ingress to arbitrary build Pods.
            self.assertFalse(allows(self.rules, 'Ingress', endpoint('ee-cd'),
                                    endpoint('ee-cd', {'tekton.dev/task': task}), 8080))

    def test_native_lb_reaches_only_public_data_and_health_ports(self):
        labels = {'app.kubernetes.io/name': 'dl', 'app.kubernetes.io/instance': 'dl-public'}
        public = endpoint('dl', labels)
        management = endpoint('dl', {**labels, 'app.kubernetes.io/instance': 'dl-management'})
        for ip in ('35.191.1.1', '130.211.1.1'):
            source = endpoint(None, ip=ip)
            for port in (80, 8001):
                with self.subTest(ip=ip, port=port):
                    self.assertTrue(allows(self.rules, 'Ingress', public, source, port))
                    self.assertFalse(allows(self.rules, 'Ingress', management, source, port))
            self.assertFalse(allows(self.rules, 'Ingress', public, source, 8080))
        self.assertFalse(allows(self.rules, 'Ingress', public,
                                endpoint(None, ip='203.0.113.10'), 80))
        self.assertFalse(allows(self.rules, 'Ingress', public, endpoint('untrusted'), 80))
        # GA uploads call the distinct legacy Service, not management/public.
        legacy = endpoint('dl', {**labels, 'app.kubernetes.io/instance': 'dl'})
        self.assertTrue(allows(self.rules, 'Ingress', legacy, endpoint('ee-cd'), 80))

    def test_compatibility_is_explicitly_full_access_and_removable_per_namespace(self):
        self.assertEqual(len(self.compat), len(COMPAT_NAMESPACES))
        self.assertEqual({p['metadata']['namespace'] for p in self.compat}, COMPAT_NAMESPACES)
        source = endpoint('untrusted')
        for policy in self.compat:
            namespace = policy['metadata']['namespace']
            target = endpoint(namespace)
            for direction in ('Ingress', 'Egress'):
                self.assertTrue(allows([policy], direction, target, source, 12345))
        listener = endpoint('ee-cd', {'eventlistener': 'notify'})
        combined = self.rules + self.compat
        self.assertTrue(allows(combined, 'Ingress', listener, source, 8080))
        remaining = [p for p in combined if not (
            p['metadata']['name'] == 'netpol-enablement-compat'
            and p['metadata']['namespace'] == 'ee-cd')]
        self.assertFalse(allows(remaining, 'Ingress', listener, source, 8080))
        # Removing ee-cd's bypass leaves the independent prow bypass intact.
        self.assertTrue(allows(remaining, 'Egress', endpoint('prow'), source, 12345))


if __name__ == '__main__':
    unittest.main(verbosity=2)
