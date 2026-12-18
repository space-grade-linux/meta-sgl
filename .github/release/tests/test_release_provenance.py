# SPDX-License-Identifier: MIT
"""Provenance attestation: the attest job and the run: blocks that hand the
verified checksums from verify to attest and publish, run with bash as GitHub
runs them. actions/attest itself only runs on GitHub."""
import base64
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
GATE = ("github.event_name == 'push'", "github.repository == 'space-grade-linux/meta-sgl'", "github.ref_type == 'tag'")
SUMS = (f'{"a" * 64}  release-manifest.json\n'
        f'{"b" * 64}  sgl-v1.2.3-qemux86-64-sgl.tar.zst\n'
        f'{"c" * 64}  sgl-v1.2.3-rc1-leon-gr740-sgl.tar.zst\n')


def bash(code, cwd, **env):
    return subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', code], cwd=cwd,
                          env={'PATH': '/usr/bin:/bin', **env}, capture_output=True, text=True)


class ProvenanceWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import yaml
        cls.text = (REPO_ROOT / '.github/workflows/release.yml').read_text()
        cls.jobs = yaml.safe_load(cls.text)['jobs']

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def step(self, job, name):
        return next(s for s in self.jobs[job]['steps'] if s.get('name') == name)

    def test_attest_job(self):
        job = self.jobs['attest']
        self.assertEqual(job['needs'], 'verify')
        self.assertTrue(job['runs-on'].startswith('ubuntu-'))
        self.assertEqual(job['permissions'], {'id-token': 'write', 'attestations': 'write'})
        self.assertNotIn('environment', job)
        for condition in GATE:
            self.assertIn(condition, job['if'])
        # No checkout and no project code next to the OIDC token, and the
        # action pinned to a full commit SHA, with its version as a comment.
        self.assertEqual([s.get('uses', 'run')[:15] for s in job['steps']], ['run', 'actions/attest@'])
        self.assertRegex(job['steps'][1]['uses'], r'\Aactions/attest@[0-9a-f]{40}\Z')
        self.assertRegex(self.text, r'\n      - uses: actions/attest@[0-9a-f]{40} # v4\.[0-9]+\.[0-9]+\n')
        # Build provenance (no predicate or SBOM input) of the checksummed assets only.
        self.assertEqual(job['steps'][1]['with'], {'subject-checksums': '${{ runner.temp }}/SHA256SUMS'})

    def test_publish_waits_for_the_attestation_of_its_assets(self):
        self.assertEqual(self.jobs['publish']['needs'], ['prepare', 'verify', 'attest'])
        self.assertEqual(self.jobs['verify']['outputs']['sums'], '${{ steps.verify.outputs.sums }}')
        for job, step in [('attest', 'Write the verified release checksums'), ('publish', 'Verify downloaded release bundles')]:
            self.assertEqual(self.step(job, step)['env']['SUMS'], '${{ needs.verify.outputs.sums }}')

    def test_checksums_pass_unchanged_from_verify_to_attest_and_publish(self):
        # verify: the lines after assemble, with a dist/SHA256SUMS as assemble writes it.
        verify = self.step('verify', 'Verify all bundles')['run']
        code = verify[verify.index('SUMS=$('):verify.index('df -h')]
        (self.root / 'dist').mkdir()
        (self.root / 'dist/SHA256SUMS').write_text(SUMS)
        out = self.root / 'output'
        res = bash(code, self.root, GITHUB_OUTPUT=str(out))
        self.assertEqual(res.returncode, 0, res.stderr)
        key, _, value = out.read_text().rstrip('\n').partition('=')
        self.assertEqual((key, base64.b64decode(value).decode()), ('sums', SUMS))
        # attest: writes exactly those bytes for actions/attest.
        res = bash(self.step('attest', 'Write the verified release checksums')['run'], self.root, SUMS=value, RUNNER_TEMP=str(self.root))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((self.root / 'SHA256SUMS').read_text(), SUMS)
        # publish: the comparison line, for the attested and for other assets.
        publish = self.step('publish', 'Verify downloaded release bundles')['run'].splitlines()[-1]
        self.assertEqual(publish, 'test "$(base64 -w0 dist/SHA256SUMS)" = "$SUMS"')
        self.assertEqual(bash(publish, self.root, SUMS=value).returncode, 0)
        (self.root / 'dist/SHA256SUMS').write_text(SUMS.replace('b' * 64, 'd' * 64))
        self.assertNotEqual(bash(publish, self.root, SUMS=value).returncode, 0)

    def test_attest_refuses_anything_but_checksum_lines(self):
        code = self.step('attest', 'Write the verified release checksums')['run']
        for sums in ['', '\n', SUMS + 'extra line\n', SUMS.replace('  sgl', ' *sgl'), SUMS.replace('sgl-v1.2.3-q', '../sgl'),
                     SUMS.replace('a' * 64, 'A' * 64), SUMS.replace('a' * 64, 'a' * 63), SUMS + f'{"e" * 64}  name with space\n']:
            value = base64.b64encode(sums.encode()).decode()
            with self.subTest(sums=sums[-40:]):
                self.assertNotEqual(bash(code, self.root, SUMS=value, RUNNER_TEMP=str(self.root)).returncode, 0)
        self.assertNotEqual(bash(code, self.root, SUMS='not base64!', RUNNER_TEMP=str(self.root)).returncode, 0)


if __name__ == '__main__':
    unittest.main()
