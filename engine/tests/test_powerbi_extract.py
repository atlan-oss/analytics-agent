"""What is fetched from Power BI for one report, and how the person signs in. No network."""
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
POWERBI = ROOT / 'src'

DEPENDENCIES = all(importlib.util.find_spec(n) for n in ('sqlglot', 'yaml', 'jsonschema'))
WS = '08E85E27-0000-4000-8000-00000000000A'
REPORT = '3013059b-0000-4000-8000-00000000000b'
CANONICAL = f'https://app.powerbi.com/groups/{WS.lower()}/reports/{REPORT}'


class ExtractionScope(unittest.TestCase):
    """Exercise the extractor with a synthetic provider and no network client."""

    def setUp(self):
        with mock.patch.object(sys, 'path', [str(POWERBI), *sys.path]):
            from metrics_agent_powerbi import credentials, pbi_definition_extract
        self.x = pbi_definition_extract
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(self.x, 'load_env_file'))
        self.provider = self.enterContext(mock.patch.object(credentials, 'TokenProvider'))
        self.client = self.enterContext(mock.patch.object(self.x, 'FabricClient')).return_value
        self.client.limiter = None
        self.client._request.return_value = (200, {}, {'type': 'Report', 'displayName': 'Example'})
        self.client.post_lro.return_value = {'definition': {'parts': []}}
        self.client.get_paged.return_value = []
        self.scan = self.enterContext(mock.patch.object(self.x, 'run_scan', return_value=[]))
        self.probe = self.enterContext(mock.patch.object(self.x, 'probe', return_value={}))
        self.chain = self.enterContext(mock.patch.object(self.x, 'follow_chain', return_value=[]))
        self.export = self.enterContext(mock.patch.object(
            self.x, 'export_report', return_value={'outcome': 'fetched', 'parts': 1, 'file': 'report.pbix'}))

    def extract(self, *args):
        argv = ['extract', *args, '--auth', 'token', '--client-id', 'test', '--out', str(self.out)]
        with mock.patch.object(sys, 'argv', argv), mock.patch.object(sys, 'stdout', io.StringIO()), \
                mock.patch.object(sys, 'stderr', io.StringIO()):
            return self.x.main()

    def test_report_and_bound_model_do_not_list_or_scan_any_workspace(self):
        model = '00000000-0000-4000-8000-000000000003'
        with mock.patch.object(self.x, 'model_for_report', return_value=model):
            self.assertEqual(self.extract(CANONICAL, '--with-model'), 0)
        self.client.get_paged.assert_not_called()
        self.assertEqual(self.client._request.call_args_list, [
            mock.call('GET', f'{self.x.FABRIC_API}/workspaces/{WS.lower()}/items/{item}')
            for item in (REPORT, model)])
        self.assertEqual(self.client.post_lro.call_args_list, [
            mock.call(f'/workspaces/{WS.lower()}/reports/{REPORT}/getDefinition'),
            mock.call(f'/workspaces/{WS.lower()}/semanticModels/{model}/getDefinition')])
        self.probe.assert_not_called()
        self.scan.assert_not_called()
        self.chain.assert_not_called()
        self.export.assert_not_called()

    def test_report_refusal_does_not_download_a_file_without_opt_in(self):
        self.client.post_lro.side_effect = self.x.ApiError(403, 'Forbidden', 'not allowed')
        self.assertEqual(self.extract(CANONICAL), 3)
        self.export.assert_not_called()
        self.assertEqual(self.extract(CANONICAL, '--allow-report-export'), 0)
        self.export.assert_called_once()
        self.scan.assert_not_called()

    def test_explicit_diagnostic_does_not_fetch_or_scan(self):
        self.assertEqual(self.extract(CANONICAL, '--probe'), 0)
        self.probe.assert_called_once_with(self.client, [WS.lower()])
        self.client.post_lro.assert_not_called()
        self.scan.assert_not_called()

    def test_only_whole_workspace_opt_in_scans(self):
        self.assertEqual(self.extract('--workspace', WS), 0)
        self.assertTrue(self.client.get_paged.called)
        self.scan.assert_not_called()
        self.assertEqual(self.extract('--workspace', WS, '--admin-scan'), 0)
        self.scan.assert_called_once_with(self.client, str(self.out), [WS])
        self.probe.assert_not_called()

    def test_explicit_upstream_discovery_still_works(self):
        self.assertEqual(self.extract(CANONICAL, '--with-model', '--follow-upstream'), 0)
        self.chain.assert_called_once()
        self.scan.assert_not_called()

    def test_a_link_is_read_with_and_without_https(self):
        for link in (CANONICAL, CANONICAL.removeprefix('https://'), CANONICAL.removeprefix('https://').replace('app', 'App', 1)):
            with self.subTest(link):
                target = self.x.parse_target(link, None)
                self.assertEqual((WS.lower(), self.x.KIND_REPORT, REPORT), (target.workspace.lower(), target.kind, target.item))
        target = self.x.parse_target(f'app.powerbi.com/reports/{REPORT}', WS)
        self.assertEqual((WS, self.x.KIND_REPORT, REPORT), (target.workspace, target.kind, target.item))

    def test_invalid_item_cannot_expand_to_a_workspace(self):
        for args in ((CANONICAL, '--admin-scan'), (CANONICAL.replace(REPORT, 'missing'),),
                     ('--workspace', CANONICAL), (CANONICAL, '--follow-upstream')):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.extract(*args)
        self.provider.assert_not_called()


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies (sqlglot, PyYAML, jsonschema)')
class ConnectorSignIn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(POWERBI))
        from metrics_agent_powerbi import pbi_definition_extract as x
        from metrics_agent_powerbi import plug
        cls.x, cls.plug = x, plug

    def test_the_sign_in_address_never_waits_for_this_computers_name(self):
        # Python's HTTPServer asks the network for it, which takes many seconds behind some VPNs.
        opened = []
        with mock.patch('socket.getfqdn', side_effect=AssertionError('it asked')), mock.patch.object(self.x, 'log'), \
                self.assertRaisesRegex(self.x.AuthError, 'timed out'):
            self.x.token_auth_code('common', 'client', 'scope', open_url=opened.append, timeout=1)
        self.assertRegex(opened[0], r'redirect_uri=http%3A%2F%2Flocalhost%3A\d+%2F')

    def test_automatic_preparation_does_not_probe_with_existing_access(self):
        settings = {'targets': [CANONICAL], 'with_model': True}
        plug = self.plug.PowerBIFabric(settings)
        with mock.patch.object(self.x, 'probe') as probe, \
                mock.patch.object(self.x, 'token_client_credentials') as login, \
                mock.patch.object(self.x, 'FabricClient') as client:
            for mode in ('spn', 'cached', 'browser', 'certificate', 'managed-identity'):
                with self.subTest(mode=mode), mock.patch.object(self.plug, 'sign_in', return_value=mode):
                    result = plug.check(settings)
                    self.assertTrue(result.ok)
                    self.assertEqual(result.coverage, 'access not checked')
                    self.assertFalse(plug.check({'targets': ['invalid']}).ok)
            login.assert_not_called()
            probe.assert_not_called()
            client.assert_not_called()

    def test_an_attended_command_signs_the_person_in_without_a_terminal(self):
        with tempfile.TemporaryDirectory() as cache, \
                mock.patch.dict(os.environ, {'PATH': '/usr/bin', 'XDG_CACHE_HOME': cache,
                                             self.plug.ATTENDED_ENV: '1'}, clear=True), \
                mock.patch.object(self.plug, 'at_terminal', return_value=False), \
                mock.patch.object(self.x, 'person_sign_in', return_value='browser'):
            self.assertEqual(self.plug.sign_in({}), 'browser')
            self.assertEqual(self.plug.sign_in({'sign_in': 'device'}), 'device')


if __name__ == '__main__':
    unittest.main()
