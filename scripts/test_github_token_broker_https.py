#!/usr/bin/env python3
"""Offline assertions for the broker/ARC native HTTPS listener and its activation."""

import os
from pathlib import Path
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]

BROKER_HOST = 'github-token-broker.github-token-broker.svc.cluster.local'


def load(path):
    return yaml.safe_load((ROOT / path).read_text())


def load_all(path):
    return [doc for doc in yaml.safe_load_all((ROOT / path).read_text()) if doc]


def by_kind(documents, kind):
    matches = [doc for doc in documents if doc['kind'] == kind]
    assert len(matches) == 1, (kind, matches)
    return matches[0]


class BrokerHTTPSRolloutTest(unittest.TestCase):
    def test_leaf_certificate_is_issued_from_the_internal_ca(self):
        cert = load('apps/gcp/github-token-broker/tls.yaml')
        self.assertEqual(cert['kind'], 'Certificate')
        spec = cert['spec']
        self.assertEqual(spec['secretName'], 'github-token-broker-tls')
        self.assertEqual(spec['issuerRef'], {
            'name': 'internal-ca',
            'kind': 'ClusterIssuer',
            'group': 'cert-manager.io',
        })
        # The client verifies this exact origin, so it must stay the first SAN.
        self.assertEqual(spec['dnsNames'][0], BROKER_HOST)
        self.assertEqual(spec['commonName'], BROKER_HOST)
        hours = lambda value: int(str(value).rstrip('h'))
        self.assertLess(hours(spec['renewBefore']), hours(spec['duration']))
        # Re-keying on renewal is safe: the projected volume is swapped atomically.
        self.assertEqual(spec['privateKey']['rotationPolicy'], 'Always')

    def test_internal_ca_and_bundle_are_declarative(self):
        documents = load_all('infrastructure/gcp/cert-manager/post/internal-ca.yaml')
        ca = by_kind(documents, 'Certificate')
        self.assertTrue(ca['spec']['isCA'])
        self.assertEqual(ca['spec']['secretName'], 'internal-ca')
        # The CA Secret must live in the trust namespace trust-manager reads from.
        self.assertEqual(ca['metadata']['namespace'], 'cert-manager')
        # A CA key rotation changes every trust anchor, so it must never be implicit.
        self.assertEqual(ca['spec']['privateKey']['rotationPolicy'], 'Never')

        issuers = {issuer['metadata']['name']: issuer['spec']
                   for issuer in load_all('infrastructure/gcp/cert-manager/post/cluster-issuers.yaml')}
        self.assertEqual(issuers['internal-ca-selfsigned'], {'selfSigned': {}})
        self.assertEqual(issuers['internal-ca'], {'ca': {'secretName': 'internal-ca'}})

        bundle = by_kind(documents, 'Bundle')
        self.assertEqual(bundle['metadata']['namespace'], 'cert-manager')
        self.assertEqual(bundle['spec']['sources'], [
            {'secret': {'name': 'internal-ca', 'key': 'ca.crt'}},
        ])
        self.assertEqual(bundle['spec']['target']['configMap'], {'key': 'ca.crt'})
        self.assertEqual(bundle['spec']['target']['namespaceSelector'], {
            'matchExpressions': [{
                'key': 'kubernetes.io/metadata.name',
                'operator': 'In',
                'values': ['github-token-broker'],
            }],
        })

    def test_trust_manager_is_scoped_to_declared_consumers(self):
        values = load('infrastructure/gcp/cert-manager/release/trust-manager-release.yaml')['spec']['values']
        self.assertEqual(values['app']['targetNamespaces'],
                         ['github-token-broker', 'infra', 'ee-authz'])
        self.assertEqual(values['app']['trust']['namespace'], 'cert-manager')
        self.assertEqual(values['secretTargets'], {'enabled': False})
        # The system trust package is unrelated to this private CA.
        self.assertFalse(values['defaultPackage']['enabled'])

    def test_authzd_bundle_only_publishes_the_public_ca_in_ee_authz(self):
        base = 'infrastructure/gcp/cert-manager'
        self.assertIn('authzd-ca.yaml', load(f'{base}/post/kustomization.yaml')['resources'])
        bundle = load(f'{base}/post/authzd-ca.yaml')
        self.assertEqual(bundle['kind'], 'Bundle')
        self.assertEqual(bundle['metadata'], {'name': 'authzd-ca'})
        self.assertEqual(bundle['spec'], {
            'sources': [{'secret': {'name': 'internal-ca', 'key': 'ca.crt'}}],
            'target': {
                'configMap': {'key': 'ca.crt'},
                'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'ee-authz'}},
            },
        })
        self.assertIn({'apiVersion': bundle['apiVersion'], 'kind': 'Bundle', 'name': 'authzd-ca'},
                      load(f'{base}/post.yaml')['spec']['healthChecks'])

    def test_cert_manager_addons_are_pinned_and_ordered(self):
        cert_manager = load('infrastructure/gcp/cert-manager/release/release.yaml')['spec']
        trust_manager = load('infrastructure/gcp/cert-manager/release/trust-manager-release.yaml')['spec']
        for release in (cert_manager, trust_manager):
            self.assertEqual(release['chart']['spec']['sourceRef'], {
                'kind': 'HelmRepository',
                'name': 'jetstack',
                'namespace': 'flux-system',
            })
        self.assertTrue(cert_manager['chart']['spec']['version'].startswith('v1.'))
        self.assertTrue(trust_manager['chart']['spec']['version'].startswith('v0.'))
        self.assertEqual(trust_manager['dependsOn'], [{'name': 'cert-manager'}])
        # trust-manager only works once cert-manager's CRDs exist.
        self.assertNotIn('dependsOn', cert_manager)
        self.assertTrue(cert_manager['values']['crds']['enabled'])

    def test_tencent_cloud_deploys_the_same_internal_ca(self):
        release = load('infrastructure/tencentcloud/cert-manager/release/release.yaml')['spec']
        self.assertEqual(release['chart']['spec']['version'],
                         load('infrastructure/gcp/cert-manager/release/release.yaml')['spec']['chart']['spec']['version'])
        self.assertEqual(release['chart']['spec']['sourceRef']['name'], 'jetstack')
        self.assertTrue(release['values']['crds']['enabled'])

        ca = by_kind(load_all('infrastructure/tencentcloud/cert-manager/post/internal-ca.yaml'), 'Certificate')
        self.assertEqual(ca['kind'], 'Certificate')
        self.assertTrue(ca['spec']['isCA'])
        self.assertEqual(ca['spec']['secretName'], 'internal-ca')
        self.assertEqual(ca['metadata']['namespace'], 'cert-manager')
        self.assertEqual(ca['spec']['privateKey']['rotationPolicy'], 'Never')

        issuers = {issuer['metadata']['name'] for issuer
                   in load_all('infrastructure/tencentcloud/cert-manager/post/cluster-issuers.yaml')}
        self.assertEqual(issuers, {'internal-ca', 'internal-ca-selfsigned'})

        # Same Secret name as the GCP cluster so one activation recipe covers both.
        leaf = load('apps/tencentcloud/github-token-broker/tls.yaml')['spec']
        gcp_leaf = load('apps/gcp/github-token-broker/tls.yaml')['spec']
        self.assertEqual(leaf['secretName'], gcp_leaf['secretName'])
        self.assertEqual(leaf['dnsNames'], gcp_leaf['dnsNames'])
        self.assertEqual(leaf['issuerRef'], gcp_leaf['issuerRef'])

        # Gateway backends now verify the private CA on Tencent as well.
        trust = load('infrastructure/tencentcloud/cert-manager/release/trust-manager-release.yaml')['spec']['values']
        self.assertEqual(trust['secretTargets']['authorizedSecrets'], ['internal-ca'])
        self.assertEqual(trust['app']['trust']['namespace'], 'cert-manager')
        self.assertEqual(trust['app']['targetNamespaces'], ['cache', 'github-token-broker'])
        self.assertFalse(trust['defaultPackage']['enabled'])
        self.assertEqual(
            [doc['kind'] for doc in load_all('infrastructure/tencentcloud/cert-manager/post/internal-ca.yaml')],
            ['Certificate'])

        resources = load('apps/tencentcloud/github-token-broker/kustomization.yaml')['resources']
        self.assertIn('tls.yaml', resources)

    def test_both_clusters_keep_native_https_across_independent_rollouts(self):
        """GCP enables diagnostics while Tencent retains its current pins."""
        gcp = load('apps/gcp/github-token-broker/release.yaml')['spec']
        tke = load('apps/tencentcloud/github-token-broker/release.yaml')['spec']
        self.assertEqual(gcp['chart']['spec']['version'], '0.2.7')
        self.assertEqual(tke['chart']['spec']['version'], '0.2.6')
        self.assertEqual(tke['values']['image'], {
            'repository': 'ghcr.io/pingcap-qe/ee-apps/github-token-broker',
            'tag': 'v2026.12.13-20-gb94acbab',
        })
        for release in (gcp, tke):
            self.assertIs(release['values']['server']['tls']['enabled'], True)
            self.assertEqual(release['values']['server']['tls']['port'], 8443)
            self.assertEqual(release['values']['service'], {'httpsPort': 443})
            # Cache entries are shared by every caller asking for the same
            # repository set, so the lifetime floor has to stay explicit.
            self.assertEqual(release['values']['cache'], {'minRemaining': '15m'})

        # Gateway access has its own TLS policy; no namespace gets plaintext.
        self.assertEqual(tke['values']['networkPolicy']['tlsIngressNamespaces'], [])
        self.assertEqual(tke['values']['networkPolicy']['ingressNamespaces'], [])
        self.assertFalse((ROOT / 'apps/tencentcloud/github-token-broker/networkpolicy-arc-https.yaml').exists())
        # The mounted Secret is the leaf that cluster's internal CA signs.
        certificate = load('apps/tencentcloud/github-token-broker/tls.yaml')['spec']
        self.assertEqual(tke['values']['server']['tls']['existingSecret'], certificate['secretName'])

    def test_helm_release_custom_resources_are_applied_after_the_crds(self):
        """The CRs a chart owns must not share a kustomization with its HelmRelease.

        kustomize-controller server-side dry-runs the whole set before applying
        anything, so a Certificate in the same set as the HelmRelease that
        installs cert-manager's CRDs deadlocks with
        `no matches for kind "Certificate" in version "cert-manager.io/v1"`.
        """
        for cloud in ('gcp', 'tencentcloud'):
            base = f'infrastructure/{cloud}/cert-manager'
            parent = load(f'{base}/kustomization.yaml')
            expected = ['namespace.yaml', 'release.yaml', 'post.yaml']
            if cloud == 'gcp':
                expected.append('internal-ca-admission.yaml')
            self.assertEqual(parent['resources'], expected)
            # A kustomize namespace would rename Namespace/cert-manager and stamp
            # cluster-scoped custom resources.
            self.assertNotIn('namespace', parent)

            release = load(f'{base}/release.yaml')
            post = load(f'{base}/post.yaml')
            self.assertEqual(release['kind'], 'Kustomization')
            self.assertEqual(release['metadata']['name'], 'cert-manager-release')
            self.assertEqual(post['spec']['dependsOn'], [{'name': 'cert-manager-release'}])
            checked = {check['name'] for check in release['spec']['healthChecks']}
            if cloud == 'gcp':
                # The GCP post stage applies a Bundle, so trust-manager's CRDs
                # must be ready before it runs.
                self.assertEqual(checked, {'cert-manager', 'trust-manager'})
            else:
                # No Bundle there, so only cert-manager has to be ready.
                self.assertEqual(checked, {'cert-manager'})

            release_kinds = set()
            for name in load(f'{base}/release/kustomization.yaml')['resources']:
                release_kinds |= {doc['kind'] for doc in load_all(f'{base}/release/{name}')}
            self.assertEqual(release_kinds, {'HelmRelease'})

            # `apps` owns a cert-manager CR too, so the infrastructure stage must
            # not report Ready before cert-manager is actually installed.
            root = load(f'clusters/{cloud}/01-infrastructure.yaml')['spec']
            self.assertEqual(root['healthChecks'], [{
                'apiVersion': 'kustomize.toolkit.fluxcd.io/v1',
                'kind': 'Kustomization',
                'name': 'cert-manager-post',
                'namespace': 'infra',
            }])
            post_kinds = set()
            for name in load(f'{base}/post/kustomization.yaml')['resources']:
                post_kinds |= {doc['kind'] for doc in load_all(f'{base}/post/{name}')}
            self.assertLessEqual(post_kinds, {'Certificate', 'ClusterIssuer', 'Bundle'})

    def test_root_kustomization_reconciles_the_stage_manifests(self):
        """The health-check wiring above only works if these files come from Git."""
        for cloud in ('gcp', 'tencentcloud'):
            root = next(doc for doc in load_all(f'clusters/{cloud}/flux-system/gotk-sync.yaml')
                        if doc['kind'] == 'Kustomization')
            self.assertEqual(root['spec']['path'], f'./clusters/{cloud}')

    def test_only_gateway_can_reach_issuer(self):
        policy = load('apps/gcp/github-token-broker/networkpolicy-gateway-https.yaml')['spec']
        self.assertEqual(policy['podSelector']['matchLabels'], {
            'app.kubernetes.io/name': 'github-token-broker',
            'app.kubernetes.io/instance': 'github-token-broker',
        })
        release = load('apps/gcp/github-token-broker/release.yaml')['spec']
        self.assertEqual(release['releaseName'], policy['podSelector']['matchLabels']['app.kubernetes.io/instance'])
        for override in ('nameOverride', 'fullnameOverride'):
            self.assertFalse(release['values'].get(override))
        self.assertEqual(policy['ingress'], [{
            'from': [{
                'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'infra'}},
                'podSelector': {'matchLabels': {
                    'app.kubernetes.io/name': 'envoy',
                    'gateway.envoyproxy.io/owning-gateway-name': 'eg-internal',
                    'gateway.envoyproxy.io/owning-gateway-namespace': 'infra',
                }},
            }],
            'ports': [{'protocol': 'TCP', 'port': 8443}],
        }])

    def test_gateway_network_port_matches_activation_template(self):
        runbook = (ROOT / 'docs/github-token-broker-https.md').read_text()
        activation = yaml.safe_load(runbook.split('```yaml\n', 1)[1].split('```', 1)[0])
        tls_port = activation['spec']['values']['server']['tls']['port']
        policy = load('apps/gcp/github-token-broker/networkpolicy-gateway-https.yaml')['spec']
        self.assertEqual(policy['ingress'][0]['ports'][0]['port'], tls_port)

    def test_only_dedicated_crawl_runner_projects_a_token(self):
        root = 'apps/gcp/acr-runners/'
        self.assertIn('release-gitinsight.yaml', load(root + 'kustomization.yaml')['resources'])
        shared = load(root + 'release-2-runners-pingcap-qe.yaml')['spec']['values']
        dedicated = load(root + 'release-gitinsight.yaml')
        self.assertEqual(dedicated['metadata']['name'], 'arc-gitinsight')
        crawl = dedicated['spec']['values']
        self.assertEqual(crawl['runnerGroup'], 'EE-GitInsight')
        self.assertNotEqual(shared['runnerGroup'], crawl['runnerGroup'])
        for values in (shared, crawl):
            pod = values['template']['spec']
            self.assertIs(pod['automountServiceAccountToken'], False)
            self.assertNotIn('serviceAccountName', pod)  # Separate chart-generated SAs.
        self.assertFalse(shared['template']['spec'].get('volumes'))
        template = crawl['template']['spec']
        self.assertEqual(template['volumes'], [{
            'name': 'broker-token', 'projected': {'sources': [
                {'serviceAccountToken': {'path': 'token', 'expirationSeconds': 600}},
            ]},
        }])
        runner, = template['containers']
        self.assertEqual(runner['volumeMounts'], [{
            'name': 'broker-token', 'readOnly': True,
            'mountPath': '/var/run/secrets/kubernetes.io/serviceaccount',
        }])
        self.assertEqual(runner['env'], [{
            'name': 'GITINSIGHT_BROKER_CA_FILE', 'value': '/etc/ssl/certs/ca-certificates.crt',
        }])

    def test_operator_commands_reject_missing_or_empty_inputs(self):
        runbook = (ROOT / 'docs/github-token-broker-https.md').read_text()
        blocks = [part.split('```', 1)[0] for part in runbook.split('```bash\n')[1:]]
        commands = [block for block in blocks if 'kubectl --context' in block]
        self.assertEqual(len(commands), 2)
        inputs = {'CONTEXT': 'test-gcp', 'RUNNER_POD': 'test-runner'}
        for index, command in enumerate(commands):
            for variable in inputs:
                if variable not in command:
                    continue
                for value in (None, ''):
                    with self.subTest(block=index, variable=variable, value=value):
                        env = {**os.environ, **inputs}
                        if value is None:
                            env.pop(variable)
                        else:
                            env[variable] = value
                        result = subprocess.run(
                            ['bash', '-c', 'kubectl() { echo unexpected-kubectl >&2; return 99; }\n' + command],
                            env=env, capture_output=True, text=True,
                        )
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(variable, result.stderr)
                        self.assertNotIn('unexpected-kubectl', result.stderr)

    def test_readers_and_diagnostics_are_isolated_in_gcp(self):
        root = 'apps/gcp/github-token-broker/'
        release = load(root + 'release.yaml')['spec']['values']
        self.assertEqual(release['management'], {'enabled': True, 'proofSecret': 'github-policy-proof'})
        self.assertNotIn('management', load('apps/tencentcloud/github-token-broker/release.yaml')['spec']['values'])
        self.assertIn('management-api.yaml', load(root + 'kustomization.yaml')['resources'])
        docs = load_all(root + 'management-api.yaml')
        deployment = by_kind(docs, 'Deployment')['spec']
        labels = {'app': 'github-policy'}
        self.assertEqual(deployment['template']['metadata']['labels'], labels)
        pod = deployment['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(len(pod['containers']), 1)
        container, = pod['containers']
        self.assertEqual(container['args'], ['-diagnostics'])
        self.assertRegex(container['image'], '^' + release['image']['repository'] + '@sha256:[a-f0-9]{64}$')
        env = {e['name']: e for e in container['env']}
        self.assertEqual(set(env), {'EXPECTED_REPLICAS', 'GOOGLE_AUDIENCE', 'BROKER_READ_PROOF'})
        self.assertEqual(env['GOOGLE_AUDIENCE']['value'], load('apps/gcp/authzd/credential-modes.json')['browser']['audience'])
        self.assertEqual(env['EXPECTED_REPLICAS']['value'], str(release['replicaCount']))
        self.assertEqual(env['BROKER_READ_PROOF']['valueFrom']['secretKeyRef'],
                         {'name': 'github-policy-proof', 'key': 'proof'})
        self.assertNotIn('envFrom', container)
        self.assertEqual(pod['volumes'], [
            {'name': 'ca', 'configMap': {'name': 'github-token-broker-ca'}},
            {'name': 'tls', 'secret': {'secretName': 'github-policy-tls'}},
        ])
        service = by_kind(docs, 'Service')['spec']
        self.assertEqual(service['selector'], labels)
        self.assertEqual(service['ports'], [{'name': 'https', 'port': 9443, 'targetPort': 'https'}])
        tls = by_kind(docs, 'BackendTLSPolicy')['spec']
        self.assertEqual(tls['targetRefs'][0]['name'], 'github-policy')
        self.assertEqual(tls['validation']['hostname'], 'github-policy.github-token-broker.svc')

    def test_gcp_release_pins_published_diagnostic_artifacts(self):
        release = load('apps/gcp/github-token-broker/release.yaml')['spec']
        self.assertEqual(release['chart']['spec']['version'], '0.2.7')
        self.assertEqual(release['values']['image'], {
            'repository': 'ghcr.io/pingcap-qe/ee-apps/github-token-broker',
            'tag': 'v2026.12.20-25-g06417186',
        })

    def test_native_https_is_activated_with_the_internal_ca_leaf(self):
        resources = load('apps/gcp/github-token-broker/kustomization.yaml')['resources']
        self.assertIn('tls.yaml', resources)
        self.assertNotIn('external-secret-tls.yaml', resources)
        self.assertNotIn('networkpolicy-arc-https.yaml', resources)
        self.assertIn('networkpolicy-gateway-https.yaml', resources)

        values = load('apps/gcp/github-token-broker/release.yaml')['spec']['values']
        tls = values['server']['tls']
        self.assertIs(tls['enabled'], True)
        self.assertEqual(tls['port'], 8443)
        # The chart mounts server.tls.existingSecret, so it must name the
        # certificate cert-manager signs for this host -- not a hand-made Secret.
        certificate = load('apps/gcp/github-token-broker/tls.yaml')['spec']
        self.assertEqual(tls['existingSecret'], certificate['secretName'])
        self.assertEqual((tls['certKey'], tls['keyKey']), ('tls.crt', 'tls.key'))
        # Service 443 fronts the listener; the legacy HTTP port keeps its default.
        self.assertEqual(values['service'], {'httpsPort': 443})

        # The chart must never add a second path to the issuer.
        network_policy = values['networkPolicy']
        self.assertEqual(network_policy['tlsIngressNamespaces'], [])
        self.assertNotIn('arc-runners', network_policy['ingressNamespaces'])
        policy = load('apps/gcp/github-token-broker/networkpolicy-gateway-https.yaml')['spec']
        self.assertEqual(policy['ingress'][0]['ports'], [{'protocol': 'TCP', 'port': tls['port']}])

    def test_no_manual_secret_manager_provisioning_remains(self):
        """The TLS leaf must not depend on a hand-created Secret Manager object."""
        self.assertFalse((ROOT / 'apps/gcp/github-token-broker/external-secret-tls.yaml').exists())
        for directory in ('apps/gcp', 'apps/tencentcloud', 'infrastructure/gcp', 'infrastructure/tencentcloud'):
            for manifest in (ROOT / directory).rglob('*.yaml'):
                self.assertNotIn('github_token_broker_tls_json', manifest.read_text(), manifest)
        for cluster in ('gcp', 'tencentcloud'):
            cluster_sources = load(f'clusters/{cluster}/sources/kustomization.yaml')['resources']
            self.assertIn('helm-repo-jetstack.yaml', cluster_sources)
            repository = load(f'clusters/{cluster}/sources/helm-repo-jetstack.yaml')
            self.assertEqual(repository['spec']['url'], 'https://charts.jetstack.io')


if __name__ == '__main__':
    unittest.main()
