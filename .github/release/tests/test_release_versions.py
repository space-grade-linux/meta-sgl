# SPDX-License-Identifier: MIT
"""Version names: stable releases and alpha, beta and rc pre-releases."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import release as r

REPO = 'space-grade-linux/meta-sgl'


class VersionTests(unittest.TestCase):
    def test_classification(self):
        for tag, expected in [('v0.0.0', False), ('v1.2.3', False), ('v0.1.0-alpha1', True),
                              ('v0.1.0-beta2', True), ('v0.1.0-rc1', True), ('v0.1.0-rc10', True)]:
            with self.subTest(tag=tag):
                self.assertIs(r.prerelease(tag), expected)
        with self.assertRaises(r.Error):
            r.prerelease('v0.1.0-rc.1')

    def test_asset_names_do_not_collide(self):
        t = r.catalog()['qemux86-64-sgl']
        tags = ['v1.2.3', 'v1.2.3-alpha1', 'v1.2.3-beta1', 'v1.2.3-rc1', 'v1.2.3-rc10', 'v1.2.30']
        names = [r.bundle_name(tag, t) for tag in tags]
        self.assertEqual(len(set(names)), len(tags))
        self.assertTrue(all(r.plain(n) for n in names))

    def test_draft_is_marked_as_the_tag_requires(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dist = Path(tmp.name)
        asset = dist / 'asset'
        asset.write_bytes(b'asset')
        row = {'name': 'asset', 'size': 5, 'digest': 'sha256:' + r.digest(asset), 'state': 'uploaded'}
        sha, obj = 'a' * 40, 'c' * 40
        for tag, flip in [('v1.2.3', False), ('v1.2.3-rc1', False), ('v1.2.3', True), ('v1.2.3-rc1', True)]:
            calls = []

            def gh(*args, **kwargs):
                calls.append(args)
                created = [c for c in calls if c[1:3] == ('release', 'create')]
                url = f'https://github.com/{REPO}/releases/tag/untagged-7'
                if args[1:3] == ('release', 'create'):
                    return subprocess.CompletedProcess(args, 0, stdout=url + '\n')
                if args[-1] == f'repos/{REPO}/releases?per_page=100':
                    draft = {'id': 7, 'tag_name': tag, 'draft': True, 'html_url': url,
                             'prerelease': bool(created) and ('--prerelease' in created[0]) != flip}
                    return subprocess.CompletedProcess(args, 0, stdout=json.dumps([[draft] if created else []]))
                if args[1] == 'api':
                    return subprocess.CompletedProcess(args, 0, stdout=json.dumps([[row]]))
                return subprocess.CompletedProcess(args, 0, stdout='')
            env = {'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/tags/' + tag}
            with self.subTest(tag=tag, flip=flip), patch.dict(os.environ, env), \
                    patch.object(r, 'check_tag', return_value=(obj, 'alice')), patch.object(r, 'run', side_effect=gh):
                if flip:
                    with self.assertRaisesRegex(r.Error, 'not the draft this run created'):
                        r.publish(REPO, tag, sha, obj, dist)
                else:
                    r.publish(REPO, tag, sha, obj, dist)
                create = next(c for c in calls if c[1:3] == ('release', 'create'))
                self.assertEqual('--prerelease' in create, r.prerelease(tag))
                self.assertEqual(any('PATCH' in c for c in calls), not flip)


if __name__ == '__main__':
    unittest.main()
