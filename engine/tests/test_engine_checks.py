"""What the engine says when it refuses."""
import unittest

from packages import run_probe


class EngineChecks(unittest.TestCase):
    def test_a_refusing_stage_keeps_its_reason_on_the_manifest(self):
        program = """
import argparse,json,tempfile
from pathlib import Path
from metrics_agent.lib import stage
with tempfile.TemporaryDirectory() as tmp:
    args = argparse.Namespace(run=tmp, policy=None)
    try:
        with stage.run_stage('a1_parse_bi', 'a1_parse_bi.py', args):
            raise SystemExit('a1: no .tmdl under /x')
    except SystemExit:
        pass
    entry = json.loads((Path(tmp) / 'manifest.json').read_text())['stages'][-1]
    assert entry['verdict'] == 'blocked' and entry['notes'] == 'a1: no .tmdl under /x', entry
"""
        p = run_probe(program, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_a_folder_holding_a_template_names_the_file(self):
        program = """
import tempfile
from pathlib import Path
from metrics_agent.plugs.readers import powerbi
with tempfile.TemporaryDirectory() as tmp:
    (Path(tmp) / 'report.pbit').write_bytes(b'')
    (Path(tmp) / 'rowsets.json').write_text('{}')
    try:
        powerbi._find_model(Path(tmp))
    except powerbi.PowerBIError as exc:
        assert 'This folder holds report.pbit: set `bi` to that file.' in str(exc), exc
    else:
        raise AssertionError('a folder without .tmdl must be refused')
"""
        p = run_probe(program, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == '__main__':
    unittest.main()
