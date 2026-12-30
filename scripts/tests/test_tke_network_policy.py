"""Exercise both sides of IPVS translation for the TKE token broker."""
import unittest

from test_gcp_network_policy import ROOT, allows, documents, endpoint, render


class TKEBrokerPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = 'apps/tencentcloud/github-token-broker'
        values = documents((ROOT / path / 'release.yaml').read_text())[0]['spec']['values']
        policy = values['networkPolicy']
        cls.broker = endpoint('github-token-broker', {
            'app.kubernetes.io/name': 'github-token-broker',
            'app.kubernetes.io/instance': 'github-token-broker',
        })
        cls.values = values
        cls.rules = render(path)
        # Model the chart-owned egress rules from the Helm values.
        cls.rules.append({
            'metadata': {'namespace': cls.broker['namespace']},
            'spec': {'podSelector': {'matchLabels': cls.broker['labels']},
                     'policyTypes': ['Egress'], 'egress': policy['egress']},
        })

    def test_gateway_only(self):
        self.assertEqual(self.values['server']['address'], '127.0.0.1:8080')
        self.assertEqual(self.values['server']['tls']['port'], 8443)
        for key in ('ingressNamespaces', 'tlsIngressNamespaces'):
            self.assertEqual(self.values['networkPolicy'][key], [])
        envoy = {'app.kubernetes.io/name': 'envoy',
                 'gateway.envoyproxy.io/owning-gateway-name': 'internal-https',
                 'gateway.envoyproxy.io/owning-gateway-namespace': 'infra'}
        for namespace, labels, port, expected in (
            ('infra', envoy, 8443, True),
            ('infra', envoy, 8080, False),
            ('infra', {}, 8443, False),
            ('infra', {**envoy, 'gateway.envoyproxy.io/owning-gateway-name': 'other'}, 8443, False),
            ('default', envoy, 8443, False),
            ('prow-test-pods', {}, 8443, False),
        ):
            with self.subTest(ns=namespace, labels=labels, port=port):
                self.assertEqual(allows(self.rules, 'Ingress', self.broker,
                                        endpoint(namespace, labels), port), expected)

    def test_dns_tokenreview_and_github(self):
        for ip, port, expected in (
            ('10.32.0.1', 443, True), ('169.254.128.15', 60002, True),
            ('10.0.20.2', 443, True), ('140.82.112.1', 443, True),
            ('10.32.0.2', 443, False), ('169.254.128.15', 443, False),
            ('10.0.20.2', 80, False), ('10.0.20.3', 443, False),
        ):
            with self.subTest(ip=ip, port=port):
                self.assertEqual(allows(self.rules, 'Egress', self.broker,
                                        endpoint(None, ip=ip), port), expected)
        for protocol in ('TCP', 'UDP'):
            for peer in (endpoint('kube-system', {'k8s-app': 'kube-dns'}),
                         endpoint(None, ip='169.254.20.10'), endpoint(None, ip='10.32.0.207')):
                self.assertTrue(allows(self.rules, 'Egress', self.broker, peer, 53, protocol))
            self.assertFalse(allows(self.rules, 'Egress', self.broker,
                                    endpoint('default', {'k8s-app': 'kube-dns'}), 53, protocol))


if __name__ == '__main__':
    unittest.main()
