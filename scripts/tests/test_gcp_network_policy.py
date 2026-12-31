#!/usr/bin/env python3
"""Offline traffic contracts for GCP NetworkPolicies.

The model covers selectors, protocols, ports and CIDRs. Check traffic flow,
Service NAT and application authentication separately with fresh connections.
The tests use kustomize, yq and the CI-pinned Flux CLI without cluster access.
"""

import ipaddress
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


def documents(yaml):
    # CD Test pins yq v4.6.1, which requires -j for JSON output.
    return json.loads(subprocess.check_output(
        ['yq', 'eval-all', '-j', '[.]', '-'], input=yaml, text=True))


def render_delivery(overrides=None):
    # Exercise real Flux substitution from the owning child Kustomization.
    owner = next(doc for doc in documents((ROOT / 'apps/gcp/dl/flux.yaml').read_text())
                 if doc['metadata']['name'] == 'dl-delivery')
    if overrides is not None:
        owner['spec']['postBuild']['substitute'] = overrides
    with tempfile.TemporaryDirectory() as directory:
        config = Path(directory) / 'owner.json'
        config.write_text(json.dumps(owner))
        result = subprocess.run([
            'flux', 'build', 'kustomization', 'dl-delivery', '--dry-run',
            '--strict-substitute', '--path', str(ROOT / 'apps/gcp/dl/delivery'),
            '--kustomization-file', str(config),
        ], capture_output=True, text=True, check=True)
    return documents(result.stdout)


def render(path):
    if path == 'apps/gcp/dl/delivery':
        docs = render_delivery()
        return [doc for doc in docs if doc and doc['kind'] == 'NetworkPolicy']
    yaml = subprocess.check_output(['kustomize', 'build', str(ROOT / path)], text=True)
    docs = documents(yaml)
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


def policy_types(spec):
    # Kustomize leaves Kubernetes API defaults unset on the OpenFGA rules.
    if 'policyTypes' in spec:
        return spec['policyTypes']
    return ['Ingress', 'Egress'] if spec.get('egress') else ['Ingress']


def allows(policies, direction, subject, other, port, protocol='TCP'):
    selected = [p for p in policies
                if p['metadata'].get('namespace') == subject['namespace']
                and direction in policy_types(p['spec'])
                and matches(p['spec']['podSelector'], subject['labels'])]
    if not selected:
        return True
    peer_key = 'from' if direction == 'Ingress' else 'to'
    for policy in selected:
        for rule in policy['spec'].get(direction.lower(), []):
            if 'ports' in rule and not any(
                    p.get('protocol', 'TCP') == protocol and p.get('port') == port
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
            'apps/gcp/prow/post', 'apps/gcp/tekton/configs', 'apps/gcp/dl/delivery',
            'apps/gcp/dl/app',
            'apps/gcp/dl-approval/prereq', 'apps/gcp/tibuild/v2', 'apps/gcp/tibuild/gsa-onboarding',
            'apps/gcp/authzd', 'apps/gcp/openfga', 'apps/gcp/github-token-broker',
            'apps/gcp/mac-builder-operator', 'apps/gcp/cloudevents-server',
            'clusters/gcp/flux-system'
        ) for policy in render(path)]
        # The chart-owned broker policy consumes these exact egress values.
        # Chart rendering is outside this selector/port model.
        broker = documents((ROOT / 'apps/gcp/github-token-broker/release.yaml').read_text())[0]
        cls.broker_values = broker['spec']['values']
        cls.broker = endpoint('github-token-broker', {
            'app.kubernetes.io/name': 'github-token-broker',
            'app.kubernetes.io/instance': 'github-token-broker',
        })
        cls.rules.append({
            'metadata': {'name': 'github-token-broker', 'namespace': 'github-token-broker'},
            'spec': {'podSelector': {'matchLabels': cls.broker['labels']},
                     'policyTypes': ['Ingress', 'Egress'],
                     'egress': cls.broker_values['networkPolicy']['egress']},
        })

    def test_dashboard_ingress(self):
        # Keep this test offline. The setup overlay also fetches upstream releases.
        setup = ROOT / 'apps/gcp/tekton/setup'
        name = 'dashboard-networkpolicy.yaml'
        self.assertIn(name, documents((setup / 'kustomization.yaml').read_text())[0]['resources'])
        policy, = documents((setup / name).read_text())
        self.assertEqual(policy['kind'], 'NetworkPolicy')
        target = endpoint('tekton-pipelines', {
            'app.kubernetes.io/name': 'dashboard',
            'app.kubernetes.io/part-of': 'tekton-dashboard',
        })
        envoy = {'app.kubernetes.io/name': 'envoy',
                 'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                 'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'}
        api = {'app.kubernetes.io/name': 'tibuild-v2', 'app.kubernetes.io/instance': 'v2'}
        worker = {**api, 'app.kubernetes.io/name': 'tibuild-v2-worker'}
        for ns, labels, expected in (
            ('infra', envoy, True), ('tibuild', api, True),
            ('infra', {}, False), ('tibuild', worker, False),
            ('ee-cd', api, False), ('ee-authz', {}, False),
            ('tekton-pipelines', {}, False), ('default', envoy, False),
        ):
            with self.subTest(namespace=ns, labels=labels):
                peer = endpoint(ns, labels)
                self.assertEqual(allows([policy], 'Ingress', target, peer, 9097), expected)
                self.assertFalse(allows([policy], 'Ingress', target, peer, 8080))

    def test_mac_builder_logs_ingress_only_allows_the_gke_api_proxy(self):
        operator = endpoint('mac-builder-operator', {
            'app.kubernetes.io/instance': 'mac-builder-operator',
            'app.kubernetes.io/name': 'mac-builder-operator',
            'control-plane': 'controller-manager',
        })
        agent = {'k8s-app': 'konnectivity-agent'}
        for namespace, labels, port, expected in (
            ('kube-system', agent, 8080, True),
            ('kube-system', agent, 8443, False),
            ('kube-system', {}, 8080, False),
            ('ee-cd', {}, 8080, False),
            ('default', agent, 8080, False),
            ('mac-builder-operator', {}, 8080, False),
        ):
            with self.subTest(namespace=namespace, labels=labels, port=port):
                self.assertEqual(allows(self.rules, 'Ingress', operator,
                                        endpoint(namespace, labels), port), expected)

    def test_policy_diagnostic_isolation(self):
        edge = endpoint('github-token-broker', {'app': 'github-policy'})
        envoy = endpoint('infra', {'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                                   'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'})
        for peer in (edge, envoy, self.broker, endpoint('apps'), endpoint('ee-portal'),
                     endpoint('infra'), endpoint('default', edge['labels']), endpoint('arc-runners')):
            with self.subTest(peer=peer):
                self.assertEqual(allows(self.rules, 'Ingress', self.broker, peer, 9443), peer is edge)
                self.assertEqual(allows(self.rules, 'Ingress', edge, peer, 9443), peer is envoy)
        self.assertTrue(allows(self.rules, 'Egress', edge, self.broker, 9443))
        self.assertFalse(allows(self.rules, 'Egress', edge, self.broker, 8443))

    def test_gsa_ingress_separates_relay_and_gateway(self):
        worker = endpoint('tibuild', {'app.kubernetes.io/name': 'gsa-onboarding'})
        proxy = {'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                 'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'}
        for namespace, labels, expected in (
            ('infra', proxy, True), ('infra', {}, False), ('tibuild', proxy, False),
            ('ee-portal', {}, False), ('github-token-broker', {}, False),
            ('ee-cd', {}, False), ('default', {}, False),
        ):
            peer = endpoint(namespace, labels)
            with self.subTest(namespace=namespace, labels=labels):
                self.assertEqual(allows(self.rules, 'Ingress', worker, peer, 9443), expected)
                self.assertEqual(allows(self.rules, 'Ingress', worker, peer, 8444), expected)
                self.assertFalse(allows(self.rules, 'Ingress', worker, peer, 8443))
                self.assertFalse(allows(self.rules, 'Ingress', worker, peer, 8080))

        for port in (8443, 8444, 9443):
            self.assertEqual(allows(self.rules, 'Ingress', worker, self.broker, port), port == 8443)
        for peer in (endpoint('default', self.broker['labels']),
                     endpoint('github-token-broker', {'app.kubernetes.io/name': 'github-token-broker'}),
                     endpoint('github-token-broker', {'app.kubernetes.io/instance': 'github-token-broker'})):
            self.assertFalse(allows(self.rules, 'Ingress', worker, peer, 8443))

    def test_tibuild_api_ingress(self):
        target = endpoint('tibuild', {'app.kubernetes.io/name': 'tibuild-v2',
                                      'app.kubernetes.io/instance': 'v2'})
        envoy = endpoint('infra', {'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                                   'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'})
        sources = [
            envoy, target,
            endpoint('tibuild', {'app.kubernetes.io/name': 'tibuild-v2-worker',
                                 'app.kubernetes.io/instance': 'v2'}),
            endpoint('chatops-lark', {'app.kubernetes.io/name': 'chatops-lark',
                                      'app.kubernetes.io/instance': 'chatops-lark'}),
        ]
        sources.extend(endpoint('ee-cd', {'tekton.dev/task': task}) for task in (
            'pingcap-deliver-binaries', 'pingcap-deliver-images',
            'pingcap-notify-to-deliver-images-to-cloud-tidbx',
            'pingcap-notify-to-update-tcms-tidbx', 'tag-and-deliver-rc2ga-on-oci-artifacts',
        ))
        for source in sources:
            with self.subTest(source=source):
                self.assertEqual(allows(self.rules, 'Ingress', target, source, 80), source is not envoy)
                self.assertEqual(allows(self.rules, 'Ingress', target, source, 8081), source is envoy)
                for port in (80, 8081):
                    for label in source['labels']:
                        labels = source['labels'].copy()
                        del labels[label]
                        self.assertFalse(allows(self.rules, 'Ingress', target,
                                                endpoint(source['namespace'], labels), port))
                    for ns in ('untrusted', 'ee-portal'):
                        self.assertFalse(allows(self.rules, 'Ingress', target,
                                                endpoint(ns, source['labels']), port))
        build = endpoint('ee-cd', {'tekton.dev/task': 'pingcap-build-images'})
        self.assertFalse(allows(self.rules, 'Ingress', target, build, 80))

    def test_prow_gateway_and_internal_ingress(self):
        rules = self.rules
        for port in (80, 8080, 8888):
            with self.subTest(port=port):
                self.assertTrue(allows(rules, 'Ingress', endpoint('prow'), endpoint('infra'), port))
                self.assertFalse(allows(rules, 'Ingress', endpoint('prow'), endpoint('ee-cd'), port))
        for direction in ('Ingress', 'Egress'):
            self.assertTrue(allows(rules, direction, endpoint('prow'), endpoint('prow'), 9090))
        self.assertFalse(allows(rules, 'Ingress', endpoint('prow'), endpoint('infra'), 9090))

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

    def test_tichi_listener_is_only_exposed_to_the_internal_gateway_outside_prow(self):
        release = documents((ROOT / 'apps/gcp/prow/release/release.yaml').read_text())[0]
        port = release['spec']['values']['thirdPlugins']['tichi-web']['ports']['http']
        gateway = {'app.kubernetes.io/name': 'envoy',
                   'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal'}
        web = endpoint('prow', {'app.kubernetes.io/app': 'tichi-web',
                                'app.kubernetes.io/instance': 'prow'})
        other = endpoint('prow', {**web['labels'], 'app.kubernetes.io/app': 'hook'})
        for target, ns, labels, expected in (
            (web, 'infra', gateway, True),
            (other, 'infra', gateway, False),
            (web, 'infra', {}, False),
            (web, 'infra', {**gateway, 'gateway.envoyproxy.io/owning-gateway-name': 'other'}, False),
            (web, 'untrusted', gateway, False),
        ):
            with self.subTest(target=target, namespace=ns, labels=labels):
                self.assertEqual(allows(self.rules, 'Ingress', target, endpoint(ns, labels), port),
                                 expected)

    def test_tekton_listener_ingress(self):
        rules = self.rules
        for namespace, listener in (('prow', 'github'), ('tibuild', 'tibuild')):
            source = endpoint(namespace)
            target = endpoint('ee-cd', {'eventlistener': listener})
            with self.subTest(source=namespace, listener=listener):
                self.assertTrue(allows(rules, 'Ingress', target, source, 8080))
                self.assertFalse(allows(rules, 'Ingress', target, source, 9000))
                self.assertFalse(allows(rules, 'Ingress', target, endpoint('untrusted'), 8080))
                self.assertFalse(allows(rules, 'Ingress', endpoint('ee-cd'), source, 8080))

    def test_cloudevents_ingress(self):
        server = endpoint('cs', {'app.kubernetes.io/name': 'cloudevents-server',
                                 'app.kubernetes.io/instance': 'cloudevents-server'})
        sources = [
            ('tekton-pipelines', {'app': 'tekton-pipelines-controller',
                                  'app.kubernetes.io/part-of': 'tekton-pipelines'}),
            ('prow-test-pods', {'created-by-prow': 'true', 'prow.k8s.io/type': 'periodic',
                                'prow.k8s.io/job': 'periodic-collect-case-runs-cse'}),
        ]
        for shard in range(1, 4):
            sources.append(('prow-test-pods', {
                'created-by-prow': 'true', 'prow.k8s.io/type': 'presubmit',
                'prow.k8s.io/refs.org': 'tikv', 'prow.k8s.io/refs.repo': 'pd',
                'prow.k8s.io/job': f'pull-unit-test-next-gen-{shard}'}))
            sources.append(('prow-test-pods', {**sources[-1][1], 'prow.k8s.io/type': 'batch'}))
        for ns, labels in sources:
            with self.subTest(ns=ns, labels=labels):
                self.assertTrue(allows(self.rules, 'Ingress', server, endpoint(ns, labels), 80))
                self.assertFalse(allows(self.rules, 'Ingress', server, endpoint(ns, labels), 81))
                self.assertFalse(allows(self.rules, 'Ingress', server, endpoint('other', labels), 80))
                for key in labels:
                    changed = endpoint(ns, {**labels, key: 'other'})
                    self.assertFalse(allows(self.rules, 'Ingress', server, changed, 80))

    def test_delivery_callbacks_preserve_task_and_namespace_boundaries(self):
        for task, listener in (
            ('pingcap-deliver-images', 'notify'),
            ('pingcap-deliver-binaries', 'harbor'),
        ):
            target = endpoint('ee-cd', {'eventlistener': listener})
            for namespace, source_task, port, expected in (
                ('ee-cd', task, 8080, True),
                ('ee-cd', task, 9000, False),
                ('prow', task, 8080, False),
                ('infra', task, 8080, False),
                ('tibuild', task, 8080, False),
                ('ee-cd', 'pingcap-deliver-images' if listener == 'harbor' else 'pingcap-deliver-binaries', 8080, False),
                ('ee-cd', 'pingcap-build-images', 8080, False),
                ('untrusted', task, 8080, False),
            ):
                with self.subTest(task=task, namespace=namespace, port=port):
                    source = endpoint(namespace, {'tekton.dev/task': source_task})
                    self.assertEqual(allows(self.rules, 'Ingress', target, source, port), expected)
            # The same delivery Task must not open ingress to arbitrary build Pods.
            self.assertFalse(allows(self.rules, 'Ingress', endpoint('ee-cd'),
                                    endpoint('ee-cd', {'tekton.dev/task': task}), 8080))

    def test_legacy_dl_ingress_only_allows_the_internal_gateway(self):
        legacy = endpoint('dl', {'app.kubernetes.io/name': 'dl',
                                 'app.kubernetes.io/instance': 'dl'})
        gateway = {'app.kubernetes.io/name': 'envoy',
                   'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                   'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'}
        release_task = {'tekton.dev/task': 'pingcap-upload-offline-package'}
        for namespace, labels, port, expected in (
            ('infra', gateway, 80, True),
            ('infra', gateway, 8001, False),
            ('infra', {}, 80, False),
            ('infra', {**gateway, 'gateway.envoyproxy.io/owning-gateway-name': 'other'}, 80, False),
            ('infra', {**gateway, 'gateway.envoyproxy.io/owning-gateway-namespace': 'other'}, 80, False),
            ('ee-cd', release_task, 80, False),
            ('ee-cd', release_task, 8001, False),
            ('ee-cd', {'tekton.dev/task': 'pingcap-build-binaries-linux'}, 80, False),
            ('prow-test-pods', release_task, 80, False),
            ('prow-test-pods', gateway, 80, False),
            ('dl', {}, 80, False),
        ):
            with self.subTest(namespace=namespace, labels=labels, port=port):
                self.assertEqual(allows(self.rules, 'Ingress', legacy,
                                        endpoint(namespace, labels), port), expected)
        self.assertFalse(allows(self.rules, 'Ingress', legacy, endpoint('infra', gateway), 80, 'UDP'))

    def test_native_lb_reaches_only_public_data_and_health_ports(self):
        rules = self.rules
        labels = {'app.kubernetes.io/name': 'dl', 'app.kubernetes.io/instance': 'dl-public'}
        public = endpoint('dl', labels)
        management = endpoint('dl', {**labels, 'app.kubernetes.io/instance': 'dl-management'})
        for ip in ('35.191.1.1', '130.211.1.1'):
            source = endpoint(None, ip=ip)
            for port in (80, 8001):
                with self.subTest(ip=ip, port=port):
                    expected = port == 80 or ip == '35.191.1.1'
                    self.assertEqual(allows(rules, 'Ingress', public, source, port), expected)
                    self.assertFalse(allows(rules, 'Ingress', management, source, port))
            self.assertFalse(allows(rules, 'Ingress', public, source, 8080))
        self.assertFalse(allows(rules, 'Ingress', public,
                                endpoint(None, ip='203.0.113.10'), 80))
        self.assertFalse(allows(rules, 'Ingress', public, endpoint('untrusted'), 80))
        # infra is an existing application-path peer on 80, not a health prober.
        self.assertTrue(allows(rules, 'Ingress', public, endpoint('infra'), 80))
        self.assertFalse(allows(rules, 'Ingress', public, endpoint('infra'), 8001))
        self.assertFalse(allows(rules, 'Ingress', public, endpoint('untrusted'), 8001))
        approval = endpoint('dl-approval', {'app.kubernetes.io/name': 'delivery-approval',
                                           'app.kubernetes.io/instance': 'dl-approval'})
        self.assertTrue(allows(rules, 'Egress', approval, management, 80))
        self.assertTrue(allows(rules, 'Ingress', management, approval, 80))
        self.assertFalse(allows(rules, 'Ingress', management, approval, 8001))
        self.assertFalse(allows(rules, 'Ingress', management, endpoint('ee-cd'), 80))
        self.assertFalse(allows(rules, 'Ingress', public, approval, 80))
        # GA uploads read directly from GAR and need neither delivery endpoint.
        upload = endpoint('ee-cd', {'tekton.dev/task': 'pingcap-upload-offline-package'})
        self.assertFalse(allows(rules, 'Ingress', management, upload, 80))
        self.assertFalse(allows(rules, 'Ingress', public, upload, 80))

    def test_lb_variables_are_applied_by_the_actual_flux_owner(self):
        values = {'GKE_GLOBAL_LB_HEALTH_CHECK_IPV4_CIDR': '198.51.100.0/24',
                  'GKE_GLOBAL_LB_ADDITIONAL_PROXY_IPV4_CIDR': '203.0.113.0/24'}
        policies = [d for d in render_delivery(values) if d and d['kind'] == 'NetworkPolicy']
        public = next(p for p in policies if p['metadata']['name'] == 'dl-public-delivery')
        for rule in public['spec']['ingress']:
            expected = set(values.values()) if rule['ports'][0]['port'] == 80 else {
                values['GKE_GLOBAL_LB_HEALTH_CHECK_IPV4_CIDR']}
            self.assertEqual({p['ipBlock']['cidr'] for p in rule['from'] if 'ipBlock' in p},
                             expected)
        with self.assertRaises(subprocess.CalledProcessError):
            render_delivery({'GKE_GLOBAL_LB_HEALTH_CHECK_IPV4_CIDR': '198.51.100.0/24'})

    def test_dl_approval_gateway_reaches_only_the_pod_http_listener(self):
        release = documents((ROOT / 'apps/gcp/dl-approval/app/release.yaml').read_text())[0]
        config = release['spec']['values']['server']['config']
        http = int(config['listen'].rsplit(':', 1)[1])
        health = int(config['health_address'].rsplit(':', 1)[1])
        target = endpoint('dl-approval', {'app.kubernetes.io/name': 'delivery-approval',
                                          'app.kubernetes.io/instance': 'dl-approval'})
        for namespace, port, expected in (
            ('infra', http, True),
            ('infra', 80, False),  # Service frontend, not the Pod listener.
            ('infra', health, False),
            ('untrusted', http, False),
        ):
            with self.subTest(namespace=namespace, port=port):
                self.assertEqual(allows(self.rules, 'Ingress', target,
                                        endpoint(namespace), port), expected)

    def test_dl_approval_egress(self):
        sender = endpoint('dl-approval', {'app.kubernetes.io/name': 'delivery-approval',
                                         'app.kubernetes.io/instance': 'dl-approval'})
        for namespace, ip, port, expected in (
            ('dl', '10.112.1.10', 80, True),
            ('dl', '10.112.1.10', 8001, False),
            ('untrusted', '10.112.1.20', 80, False),
            (None, '203.0.113.10', 443, True),
            (None, '203.0.113.10', 4000, True),
            (None, '203.0.113.10', 80, False),
            (None, '10.116.0.1', 443, False),
            (None, '172.16.0.5', 4000, False),
            (None, '192.168.0.5', 443, False),
        ):
            with self.subTest(namespace=namespace, ip=ip, port=port):
                self.assertEqual(allows(self.rules, 'Egress', sender,
                                        endpoint(namespace, ip=ip), port), expected)

    def test_authzd_mtls_only_service(self):
        docs = documents(subprocess.check_output(
            ['kustomize', 'build', str(ROOT / 'apps/gcp/authzd')], text=True))
        pod, = [d['spec']['template'] for d in docs if d and d['kind'] == 'Deployment']
        container, = pod['spec']['containers']
        ports = {p['name']: p['containerPort'] for p in container['ports']}
        self.assertNotIn(9002, ports.values())
        services = {d['metadata']['name']: d['spec'] for d in docs if d and d['kind'] == 'Service'}
        self.assertEqual(set(services), {'authzd-mtls'})
        service = services['authzd-mtls']
        self.assertEqual(service['selector'], pod['metadata']['labels'])
        port, = service['ports']
        self.assertEqual((port['port'], ports[port['targetPort']]), (9002, 9004))

        env = {e['name']: e.get('value') for e in container['env']}
        self.assertEqual(env['AUTHZD_GRPC_MTLS_ADDR'], ':9004')
        self.assertEqual(env['AUTHZD_GRPC_MTLS_CLIENT_DNS'], 'eg-internal-authzd-client.infra.svc')
        volumes = {v['name']: v for v in pod['spec']['volumes']}
        self.assertNotIn('eg-internal-authzd-client', json.dumps(pod['spec']['volumes']))
        for key, volume, kind, field, source, filename in [
            ('CERT_FILE', 'server-tls', 'secret', 'secretName', 'authzd-server-tls', 'tls.crt'),
            ('KEY_FILE', 'server-tls', 'secret', 'secretName', 'authzd-server-tls', 'tls.key'),
            ('CLIENT_CA_FILE', 'client-ca', 'configMap', 'name', 'authzd-ca', 'ca.crt'),
        ]:
            mount, = [m for m in container['volumeMounts'] if m['name'] == volume]
            self.assertTrue(mount['readOnly'])
            self.assertNotIn('subPath', mount)
            self.assertEqual(volumes[volume][kind][field], source)
            self.assertIn({'key': filename, 'path': filename}, volumes[volume][kind]['items'])
            self.assertEqual(env['AUTHZD_GRPC_MTLS_' + key], mount['mountPath'] + '/' + filename)

    def test_authzd_mtls_consumers(self):
        docs = documents(subprocess.check_output(
            ['kustomize', 'build', str(ROOT / 'apps/gcp')], text=True))
        backend, = [o for o in docs if o and o['kind'] == 'Backend']
        self.assertEqual(backend['metadata']['namespace'], 'ee-authz')
        self.assertEqual(backend['metadata']['name'], 'authzd-mtls')
        group = 'gateway.envoyproxy.io'
        self.assertEqual(backend['spec'], {
            'type': 'KubernetesService',
            'kubernetesService': {'name': 'authzd-mtls', 'port': 9002},
            'tls': {
                'sni': 'authzd-mtls.ee-authz.svc', 'alpnProtocols': ['h2'],
                'caCertificateRefs': [{'group': '', 'kind': 'ConfigMap', 'name': 'authzd-ca'}],
                'clientCertificateRef': {'group': '', 'kind': 'Secret', 'name': 'eg-internal-authzd-client'},
            },
        })
        grants = {o['metadata']['name']: o['spec'] for o in docs if o and
                  o['kind'] == 'ReferenceGrant' and o['metadata']['namespace'] == 'ee-authz'}
        ref = {'group': group, 'kind': 'Backend', 'name': 'authzd-mtls'}
        for namespace in ('apps', 'github-token-broker', 'tibuild'):
            with self.subTest(namespace=namespace):
                self.assertEqual(grants.pop('authzd-mtls-' + namespace), {
                    'from': [{'group': group, 'kind': 'SecurityPolicy', 'namespace': namespace}],
                    'to': [ref],
                })
        self.assertEqual(grants, {})

        # A ReferenceGrant cannot select a source policy by name.
        consumers = {(o['metadata']['namespace'], o['metadata']['name']): o['spec']['extAuth']
                     for o in docs if o and o['kind'] == 'SecurityPolicy' and
                     any(r.get('namespace') == 'ee-authz' for r in
                         o['spec'].get('extAuth', {}).get('grpc', {}).get('backendRefs', []))}
        self.assertEqual(set(consumers), {
            ('apps', 'gsa-advisory-forks'), ('apps', 'github-policy'),
            ('github-token-broker', 'github-token-broker-authz'),
            ('tibuild', 'tibuild-v2-oidc'), ('tibuild', 'tibuild-v2-machine-jwt'),
        })
        for key, policy in consumers.items():
            with self.subTest(policy=key):
                self.assertEqual(policy['grpc']['backendRefs'], [{**ref, 'namespace': 'ee-authz'}])
                self.assertIs(policy['failOpen'], False)

    def test_ee_authz_ingress(self):
        authzd = endpoint('ee-authz', {'app': 'authzd'})
        proxy = endpoint('ee-authz', {'app': 'openfga-check'})
        server = endpoint('ee-authz', {'app.kubernetes.io/name': 'openfga',
                                       'app.kubernetes.io/instance': 'openfga'})
        mysql = endpoint('ee-authz', {'app': 'openfga-mysql'})
        gateway = endpoint('infra', {'app.kubernetes.io/name': 'envoy',
                                     'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                                     'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'})
        wrong_owner = endpoint('infra', {**gateway['labels'],
                                         'gateway.envoyproxy.io/owning-gateway-namespace': 'other'})
        collector = endpoint('gmp-system', {'app.kubernetes.io/name': 'collector'})
        rules = self.rules
        for source, target, port in (
            (gateway, authzd, 9004),
            (collector, authzd, 9003),
            (authzd, proxy, 8080),
            (proxy, server, 8080),
            (endpoint('ee-authz', {'app': 'openfga-admin'}), server, 8080),
            (server, mysql, 3306),
            (endpoint('ee-authz', {'app': 'openfga-mysql-reload'}), mysql, 3306),
        ):
            with self.subTest(source=source, target=target, port=port):
                self.assertTrue(allows(rules, 'Ingress', target, source, port))
                for peer in (endpoint(source['namespace']), endpoint('untrusted', source['labels'])):
                    self.assertFalse(allows(rules, 'Ingress', target, peer, port))
        for source, target, port in (
            (gateway, authzd, 9002),
            (gateway, authzd, 9003),
            (collector, authzd, 9002),
            (collector, authzd, 9004),
            (wrong_owner, authzd, 9002),
            (wrong_owner, authzd, 9004),
            (authzd, server, 8080),
            (proxy, server, 8081),
            (proxy, mysql, 3306),
            (authzd, endpoint('ee-authz'), 8080),
        ):
            with self.subTest(source=source, target=target, port=port):
                self.assertFalse(allows(rules, 'Ingress', target, source, port))

    def test_broker_tls_and_delegation(self):
        rules = self.rules
        tls = self.broker_values['server']['tls']
        self.assertTrue(tls['enabled'])
        # Only the internal gateway may reach the token listener.
        for field in ('ingressNamespaces', 'tlsIngressNamespaces'):
            self.assertEqual(self.broker_values['networkPolicy'][field], [])
        proxy = {'app.kubernetes.io/name': 'envoy',
                 'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                 'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'}
        for ns, labels, allowed in (
            ('infra', proxy, True),
            ('infra', {}, False),
            ('infra', {**proxy, 'gateway.envoyproxy.io/owning-gateway-name': 'other'}, False),
            ('arc-runners', {}, False),
            ('arc-runners', proxy, False),
            ('ee-cd', {}, False),
            ('untrusted', proxy, False),
        ):
            with self.subTest(namespace=ns, labels=labels):
                source = endpoint(ns, labels)
                self.assertEqual(allows(rules, 'Ingress', self.broker, source, tls['port']), allowed)
                self.assertFalse(allows(rules, 'Ingress', self.broker, source, 8080))
        provider = {'app.kubernetes.io/name': 'gsa-onboarding'}
        for ns, labels, port, expected in (
            ('tibuild', provider, 8443, True),
            ('tibuild', provider, 443, False),
            ('tibuild', {}, 8443, False),
            ('untrusted', provider, 8443, False),
        ):
            with self.subTest(namespace=ns, labels=labels, port=port):
                self.assertEqual(allows(rules, 'Egress', self.broker, endpoint(ns, labels), port),
                                 expected)
        onboarding = endpoint('tibuild', provider)
        envoy = endpoint('infra', {'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                                   'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'})
        for source, port, expected in (
            (envoy, 8444, True),
            (self.broker, 8443, True),
            (self.broker, 8444, False),
            (endpoint('infra'), 8444, False),
            (endpoint('ee-portal'), 8444, False),
            (endpoint('tibuild'), 8444, False),
        ):
            with self.subTest(source=source, port=port):
                self.assertEqual(allows(rules, 'Ingress', onboarding, source, port), expected)

    def test_dns_follows_backend_identity_without_fixed_service_or_pod_ips(self):
        callers = (
            endpoint('prow'),
            endpoint('dl-approval', {'app.kubernetes.io/name': 'delivery-approval',
                                     'app.kubernetes.io/instance': 'dl-approval'}),
            self.broker,
        )
        for caller in callers:
            for protocol in ('TCP', 'UDP'):
                # A replacement DNS backend with a different IP needs no rule edit.
                for ip in ('10.112.4.39', '10.112.99.10'):
                    dns = endpoint('kube-system', {'k8s-app': 'kube-dns'}, ip)
                    self.assertTrue(allows(self.rules, 'Egress', caller, dns, 53, protocol))
                for peer in (endpoint('kube-system', {'k8s-app': 'unrelated'}),
                             endpoint('untrusted', {'k8s-app': 'kube-dns'})):
                    self.assertFalse(allows(self.rules, 'Egress', caller, peer, 53, protocol))
            self.assertFalse(allows(self.rules, 'Egress', caller,
                                    endpoint('kube-system', {'k8s-app': 'kube-dns'}), 54))

    def test_api_exception_does_not_open_the_service_cidr(self):
        for caller in (endpoint('prow'), self.broker):
            for ip, allowed in (('10.116.0.1', True), ('10.128.0.37', True),
                                ('10.116.0.2', False), ('10.128.0.38', False)):
                with self.subTest(caller=caller['namespace'], ip=ip):
                    self.assertEqual(allows(self.rules, 'Egress', caller,
                                            endpoint(None, ip=ip), 443), allowed)
                    if allowed:
                        self.assertFalse(allows(self.rules, 'Egress', caller,
                                                endpoint(None, ip=ip), 8443))

    def test_flux_controllers_are_private_except_for_metrics_and_webhooks(self):
        rules = self.rules
        source = endpoint('flux-system', {'app': 'source-controller'})
        notification = endpoint('flux-system', {'app': 'notification-controller'})
        external = endpoint('untrusted')
        self.assertTrue(allows(rules, 'Ingress', source, notification, 9090))
        self.assertFalse(allows(rules, 'Ingress', source, external, 9090))
        self.assertTrue(allows(rules, 'Ingress', source, external, 8080))
        self.assertTrue(allows(rules, 'Ingress', notification, external, 9292))
        self.assertFalse(allows(rules, 'Ingress', source, external, 9292))
        self.assertTrue(allows(rules, 'Egress', source, endpoint(None, ip='10.116.0.1'), 443))


if __name__ == '__main__':
    unittest.main(verbosity=2)
