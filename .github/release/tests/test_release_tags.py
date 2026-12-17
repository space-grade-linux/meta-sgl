# SPDX-License-Identifier: MIT
"""The release tag gate with real git tags and SSH and OpenPGP keys made for
the test. Only GitHub is replaced: the key lists of the users' profiles, the
verification result GitHub reports for a tag object and the release commands."""
import contextlib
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
REPO_ROOT = HERE.parents[2]
ALICE = '- Alice ([@alice](https://github.com/alice)) — project lead\n'
BOB = '- Bob ([@bob](https://github.com/bob))\n'
MAINTAINERS = f'''# Maintainers

## Current maintainers

{ALICE}{BOB}
## Roles

- Carol ([@carol](https://github.com/carol)) is not listed above.
'''
GIT = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0',
       'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
       'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid'}


def sh(*args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


class SignedTagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        environ = patch.dict(os.environ, GIT)
        environ.start()
        cls.addClassCleanup(environ.stop)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = cls.root = Path(tmp.name)
        os.environ['GNUPGHOME'] = str(root / 'unused-gnupg')  # never the user's keyring
        # alice signs with SSH, bob with OpenPGP; mallory has a GitHub key but is not a maintainer.
        for name in ('alice', 'mallory'):
            sh('ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', '', '-f', str(root / name))
        cls.gnupg = root / 'gnupg'
        cls.gnupg.mkdir(mode=0o700)
        cls.gpg_env = {**os.environ, 'GNUPGHOME': str(cls.gnupg)}
        cls.addClassCleanup(subprocess.run, ['gpgconf', '--remove-socketdir'], env=cls.gpg_env, check=False)
        cls.addClassCleanup(subprocess.run, ['gpgconf', '--kill', 'all'], env=cls.gpg_env, check=False)
        sh('gpg', '--batch', '--passphrase', '', '--quick-gen-key', 'Bob <bob@example.invalid>', 'ed25519', 'sign', '1d', env=cls.gpg_env)
        bob = sh('gpg', '--batch', '--armor', '--export', 'bob@example.invalid', env=cls.gpg_env)
        cls.profiles = {
            'alice': {'gpg': [], 'ssh': [{'key': (root / 'alice.pub').read_text().strip()}]},
            'bob': {'gpg': [{'raw_key': bob, 'revoked': False}], 'ssh': []},
            'mallory': {'gpg': [], 'ssh': [{'key': (root / 'mallory.pub').read_text().strip()}]},
        }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.origin, self.work = base / 'origin.git', base / 'work'
        sh('git', 'init', '-q', '--bare', '-b', 'main', str(self.origin))
        sh('git', 'clone', '-q', str(self.origin), str(self.work))
        (self.work / 'MAINTAINERS.md').write_text(MAINTAINERS)
        self.git('add', 'MAINTAINERS.md')
        self.git('commit', '-q', '-m', 'release tree')
        self.git('push', '-q', 'origin', 'main')
        self.commit = self.git('rev-parse', 'HEAD')
        self.git('fetch', '-q', 'origin', 'main:refs/remotes/origin/main')
        self.verdicts = {}
        cwd = os.getcwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, cwd)

    def git(self, *args, env=None):
        return sh('git', '-C', str(self.work), *args, env=env)

    def tag(self, name, signer=None, target=None, ref=None, lightweight=False):
        """Make a tag in the work clone and push it to origin as refs/tags/<ref or name>."""
        target = target or self.commit
        if lightweight:
            self.git('tag', name, target)
        elif signer is None:
            self.git('tag', '-a', '-m', name, name, target)
        elif signer == 'bob':
            self.git('-c', 'user.signingKey=bob@example.invalid', 'tag', '-s', '-m', name, name, target, env=self.gpg_env)
        else:
            self.git('-c', 'gpg.format=ssh', '-c', f'user.signingKey={self.root / signer}', 'tag', '-s', '-m', name, name, target)
        obj = self.git('rev-parse', 'refs/tags/' + name)
        self.git('push', '-q', 'origin', f'{obj}:refs/tags/{ref or name}')
        # GitHub's verdict for a signature by a key in some GitHub profile.
        self.verdicts[obj] = 'valid' if signer else 'unsigned'
        return obj

    def api(self, path):
        parts = path.split('?')[0].split('/')
        if parts[0] == 'users':
            kind = {'gpg_keys': 'gpg', 'ssh_signing_keys': 'ssh'}[parts[2]]
            return self.profiles.get(parts[1], {'gpg': [], 'ssh': []})[kind]
        self.assertEqual(parts[:4], ['repos', *REPO.split('/'), 'git'])
        obj = parts[5]
        head = dict(line.split(' ', 1) for line in sh('git', '-C', str(self.origin), 'cat-file', 'tag', obj).split('\n\n')[0].splitlines())
        reason = self.verdicts[obj]
        return {'sha': obj, 'tag': head['tag'], 'object': {'sha': head['object'], 'type': head['type']},
                'verification': {'verified': reason == 'valid', 'reason': reason}}

    def check(self, tag, commit=None):
        with patch.object(r, 'api', self.api):
            return r.check_tag(REPO, tag, commit or self.commit)

    def on_main(self, maintainers, message):
        """Another clone changes MAINTAINERS.md on origin's main; this checkout does not fetch it."""
        other = Path(self.tmp.name, 'other')
        if not other.exists():
            sh('git', 'clone', '-q', str(self.origin), str(other))
        (other / 'MAINTAINERS.md').write_text(maintainers)
        sh('git', '-C', str(other), 'commit', '-q', '-am', message)
        sh('git', '-C', str(other), 'push', '-q', 'origin', 'main')

    def rewrite_main(self):
        """Another clone force-pushes a main that no longer has the release commit."""
        other = Path(self.tmp.name, 'rewrite')
        sh('git', 'clone', '-q', str(self.origin), str(other))
        sh('git', '-C', str(other), 'commit', '-q', '--amend', '-m', 'rewritten')
        sh('git', '-C', str(other), 'push', '-q', '-f', 'origin', 'main')

    def publish(self, name, obj, during_build=None, during_upload=None):
        """prepare's check, then publish with real git; only gh is faked.
        during_build runs between the two, during_upload once the draft is
        created. The gh commands that publish runs are kept in self.gh."""
        self.assertEqual(self.check(name)[0], obj)
        if during_build:
            during_build()
        dist = Path(self.tmp.name, 'dist-' + name)
        dist.mkdir()
        (dist / 'asset').write_bytes(b'asset')
        asset = {'name': 'asset', 'size': 5, 'digest': 'sha256:' + r.digest(dist / 'asset'), 'state': 'uploaded'}
        self.gh, real = [], r.run

        url = f'https://github.com/{REPO}/releases/tag/untagged-7'

        def run(*args, **kwargs):
            if args[0] != 'gh':
                return real(*args, **kwargs)
            self.gh.append(args[1:])
            created = any(c[:2] == ('release', 'create') for c in self.gh)
            if args[1:3] == ('release', 'create'):
                if during_upload:
                    during_upload()
                return subprocess.CompletedProcess(args, 0, url + '\n', '')
            draft = {'id': 7, 'tag_name': name, 'draft': True, 'prerelease': False, 'html_url': url}
            out = {f'repos/{REPO}/releases?per_page=100': [[draft] if created else []]}.get(args[-1], [[asset]] if '--paginate' in args else {})
            return subprocess.CompletedProcess(args, 0, json.dumps(out), '')
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/tags/' + name}), \
                patch.object(r, 'api', lambda path: self.api(path)), patch.object(r, 'run', run):
            r.publish(REPO, name, self.commit, obj, dist)

    def test_ssh_and_openpgp_signatures_of_release_signers(self):
        for name, signer in [('v1.2.3', 'alice'), ('v1.2.4', 'bob')]:
            obj = self.tag(name, signer)
            with self.subTest(signer=signer):
                self.assertEqual(self.check(name), (obj, signer))

    def test_lightweight_and_unsigned_tags(self):
        self.tag('v1.2.3', lightweight=True)
        with self.assertRaisesRegex(r.Error, 'lightweight tag'):
            self.check('v1.2.3')
        obj = self.tag('v1.2.4')
        with self.assertRaisesRegex(r.Error, 'GitHub does not verify the tag signature: unsigned'):
            self.check('v1.2.4')
        # The local check stands on its own, even if GitHub reported it valid.
        self.verdicts[obj] = 'valid'
        with self.assertRaisesRegex(r.Error, 'does not verify with the keys of any release signer'):
            self.check('v1.2.4')

    def test_valid_signature_is_not_authorization(self):
        self.tag('v1.2.3', 'mallory')
        with self.assertRaisesRegex(r.Error, 'does not verify with the keys of any release signer'):
            self.check('v1.2.3')

    def test_github_verification_is_required(self):
        obj = self.tag('v1.2.3', 'alice')
        for reason in ('bad_email', 'unknown_key', 'expired_key'):
            self.verdicts[obj] = reason
            with self.subTest(reason=reason), self.assertRaisesRegex(r.Error, 'GitHub does not verify the tag signature: ' + reason):
                self.check('v1.2.3')
        real = self.api
        def inconsistent(path):
            answer = real(path)
            return {**answer, 'verification': {'verified': True, 'reason': 'unsigned'}} if path.startswith('repos/') else answer
        with patch.object(self, 'api', inconsistent), self.assertRaisesRegex(r.Error, 'GitHub does not verify the tag signature: unsigned'):
            self.check('v1.2.3')

    def test_revoked_and_unreadable_keys_do_not_verify(self):
        self.tag('v1.2.3', 'bob')
        original = self.profiles['bob']['gpg'][0]
        for row in ({**original, 'revoked': True}, {**original, 'raw_key': None}, {**original, 'raw_key': 'not a key'}):
            with self.subTest(row={k: v for k, v in row.items() if k != 'raw_key'}), patch.dict(self.profiles['bob'], {'gpg': [row]}):
                with self.assertRaisesRegex(r.Error, 'any release signer'):
                    self.check('v1.2.3')

    def test_exact_tag_identity(self):
        signed = self.tag('v9.9.9', 'alice')
        self.git('push', '-q', 'origin', f'{signed}:refs/tags/v1.2.5')
        with self.assertRaisesRegex(r.Error, 'names another tag'):
            self.check('v1.2.5')
        self.tag('v1.2.6', 'alice', target=signed)  # a tag of a tag
        with self.assertRaisesRegex(r.Error, 'names another tag'):
            self.check('v1.2.6')
        self.git('commit', '-q', '--allow-empty', '-m', 'later')
        later = self.git('rev-parse', 'HEAD')
        self.tag('v1.2.7', 'alice', target=later)
        with self.assertRaisesRegex(r.Error, 'does not point to built commit'):
            self.check('v1.2.7')

    def test_github_must_report_the_same_tag_object(self):
        obj = self.tag('v1.2.3', 'alice')
        real = self.api
        for field, value in [('sha', 'f' * 40), ('tag', 'v1.2.4'), ('object', {'sha': 'f' * 40, 'type': 'commit'})]:
            def api(path, field=field, value=value):
                answer = real(path)
                return {**answer, field: value} if path.startswith('repos/') else answer
            with self.subTest(field=field), patch.object(self, 'api', api), self.assertRaisesRegex(r.Error, 'GitHub reports another tag object'):
                self.check('v1.2.3')
        self.assertEqual(self.check('v1.2.3'), (obj, 'alice'))

    def test_signers_are_the_current_maintainers_of_main(self):
        self.tag('v1.2.3', 'bob')
        self.on_main(MAINTAINERS.replace(BOB, ''), 'bob steps down')
        self.git('checkout', '-q', '--detach', self.commit)  # the tagged commit still lists bob
        with self.assertRaisesRegex(r.Error, 'any release signer'):
            self.check('v1.2.3')

    def test_commit_must_be_on_main(self):
        self.git('commit', '-q', '--allow-empty', '-m', 'not on main')
        side = self.git('rev-parse', 'HEAD')
        self.tag('v1.2.3', 'alice', target=side)
        with self.assertRaisesRegex(r.Error, 'the commit is not on main'):
            self.check('v1.2.3', side)

    def test_tag_moved_while_checked(self):
        self.tag('v1.2.3', 'alice')
        other = self.tag('v1.2.3-moved', 'alice')
        def move(obj, logins):
            self.git('push', '-q', '-f', 'origin', f'{other}:refs/tags/v1.2.3')
            return 'alice'
        with patch.object(r, 'signer', move), self.assertRaisesRegex(r.Error, 'tag changed while it was being checked'):
            self.check('v1.2.3')

    def test_fetched_tag_object_must_be_the_advertised_one(self):
        obj = self.tag('v1.2.3', 'alice')
        other = self.tag('v1.2.3-other', 'alice')
        with patch.object(r, 'remote_tag', return_value=(other, self.commit)), self.assertRaisesRegex(r.Error, 'tag changed while it was being checked'):
            self.check('v1.2.3')
        self.assertEqual(self.check('v1.2.3'), (obj, 'alice'))

    def test_a_key_in_two_profiles_is_ambiguous(self):
        self.tag('v1.2.3', 'alice')
        with patch.dict(self.profiles['bob'], {'ssh': self.profiles['alice']['ssh']}), self.assertRaisesRegex(r.Error, 'several release signers'):
            self.check('v1.2.3')

    def test_key_list_failures_fail_closed(self):
        self.tag('v1.2.3', 'alice')
        for rows, error in [([{'key': 'cert-authority ssh-ed25519 AAAA'}], 'SSH signing key format'),
                            ([{'key': 'ssh-ed25519 AAAA\nalice ssh-ed25519 BBBB'}], 'SSH signing key format'),
                            ({'message': 'Not Found'}, 'unexpected key list')]:
            with self.subTest(rows=rows), patch.dict(self.profiles['alice'], {'ssh': rows}), self.assertRaisesRegex(r.Error, error):
                self.check('v1.2.3')
        def unavailable(path):
            raise subprocess.CalledProcessError(1, ['gh', 'api', path])
        with patch.object(self, 'api', unavailable), self.assertRaises(subprocess.CalledProcessError):
            self.check('v1.2.3')

    def test_publication_checks_the_tag_again(self):
        obj = self.tag('v1.2.3', 'alice')
        self.publish('v1.2.3', obj)
        self.assertEqual([c[:2] for c in self.gh], [('api', '--paginate'), ('release', 'create'), ('api', '--paginate'),
                                                     ('api', '--paginate'), ('api', '-X')])
        lists = [f'repos/{REPO}/releases?per_page=100'] * 2 + [f'repos/{REPO}/releases/7/assets?per_page=100']
        self.assertEqual([c[3] for c in self.gh if c[:2] == ('api', '--paginate')], lists)
        self.assertEqual(self.gh[-1], ('api', '-X', 'PATCH', f'repos/{REPO}/releases/7', '-f', 'name=v1.2.3'))

    def test_signer_removed_from_main_during_the_build(self):
        obj = self.tag('v1.2.3', 'alice')
        with self.assertRaisesRegex(r.Error, 'any release signer'):
            self.publish('v1.2.3', obj, during_build=lambda: self.on_main(MAINTAINERS.replace(ALICE, ''), 'alice steps down'))
        self.assertEqual(self.gh, [])

    def test_signing_key_removed_or_revoked_during_the_build(self):
        revoked = {**self.profiles['bob']['gpg'][0], 'revoked': True}
        for name, login, keys in [('v1.2.3', 'alice', {'ssh': []}), ('v1.2.4', 'bob', {'gpg': []}), ('v1.2.5', 'bob', {'gpg': [revoked]})]:
            obj = self.tag(name, login)
            with self.subTest(login=login, keys=keys), contextlib.ExitStack() as later:
                with self.assertRaisesRegex(r.Error, 'any release signer'):
                    self.publish(name, obj, during_build=lambda: later.enter_context(patch.dict(self.profiles[login], keys)))
                self.assertEqual(self.gh, [])

    def test_main_moves_on_during_the_build(self):
        obj = self.tag('v1.2.3', 'alice')
        self.publish('v1.2.3', obj, during_build=lambda: self.on_main(MAINTAINERS + '\n', 'later work'))
        self.assertEqual(self.gh[-1][:3], ('api', '-X', 'PATCH'))

    def test_main_rewritten_during_the_build(self):
        obj = self.tag('v1.2.3', 'alice')
        with self.assertRaisesRegex(r.Error, 'the commit is not on main'):
            self.publish('v1.2.3', obj, during_build=self.rewrite_main)
        self.assertEqual(self.gh, [])

    def test_github_api_unavailable_at_publication(self):
        obj = self.tag('v1.2.3', 'alice')

        def unavailable(path):
            raise subprocess.CalledProcessError(1, ['gh', 'api', path])
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish('v1.2.3', obj, during_build=lambda: setattr(self, 'api', unavailable))
        self.assertEqual(self.gh, [])

    def test_authorization_lost_during_the_upload(self):
        obj = self.tag('v1.2.3', 'alice')
        with self.assertRaisesRegex(r.Error, 'any release signer'):
            self.publish('v1.2.3', obj, during_upload=lambda: self.on_main(MAINTAINERS.replace(ALICE, ''), 'alice steps down'))
        # The draft keeps its UNVERIFIED title.
        self.assertEqual([c[:2] for c in self.gh], [('api', '--paginate'), ('release', 'create'), ('api', '--paginate'), ('api', '--paginate')])

    def test_main_rewritten_during_the_upload(self):
        obj = self.tag('v1.2.3', 'alice')
        with self.assertRaisesRegex(r.Error, 'the commit is not on main'):
            self.publish('v1.2.3', obj, during_upload=self.rewrite_main)
        self.assertEqual([c[:2] for c in self.gh], [('api', '--paginate'), ('release', 'create'), ('api', '--paginate'), ('api', '--paginate')])


class SignersTests(unittest.TestCase):
    def test_maintainers_file_of_this_repository(self):
        logins = r.signers((REPO_ROOT / 'MAINTAINERS.md').read_text())
        self.assertTrue(logins)

    def test_format(self):
        self.assertEqual(r.signers(MAINTAINERS), ['alice', 'bob'])
        for text, error in [(MAINTAINERS.replace('## Current maintainers', '## Maintainers'), 'no "Current maintainers"'),
                            (MAINTAINERS.replace('@bob](https://github.com/bob)', '@bob](https://github.com/alice)'), None),
                            (MAINTAINERS.replace('@bob](https://github.com/bob)', '@alice](https://github.com/alice)'), 'duplicate'),
                            (MAINTAINERS.replace('- Alice', 'Alice').replace('- Bob', 'Bob'), 'no or duplicate')]:
            with self.subTest(error=error):
                if error:
                    with self.assertRaisesRegex(r.Error, error):
                        r.signers(text)
                else:
                    self.assertEqual(r.signers(text), ['alice'])


class TagWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import yaml
        cls.release = yaml.safe_load((REPO_ROOT / '.github/workflows/release.yml').read_text())

    def test_tag_object_is_checked_and_pinned(self):
        prepare = self.release['jobs']['prepare']
        self.assertEqual(prepare['outputs']['tag_object'], '${{ steps.plan.outputs.tag_object }}')
        plan = next(s for s in prepare['steps'] if s.get('id') == 'plan')
        lines = [line.strip() for line in plan['run'].splitlines()]
        self.assertIn('python .github/release/release.py check-tag "$GITHUB_REPOSITORY" "$TAG" "$COMMIT" >> "$GITHUB_OUTPUT"', lines)
        self.assertEqual(plan['env']['GH_TOKEN'], '${{ github.token }}')
        publish = next(s for s in self.release['jobs']['publish']['steps'] if s.get('name') == 'Create and verify draft release')
        self.assertEqual(publish['env']['TAG_OBJECT'], '${{ needs.prepare.outputs.tag_object }}')
        self.assertIn('"$COMMIT" "$TAG_OBJECT" dist', publish['run'])


if __name__ == '__main__':
    unittest.main()
