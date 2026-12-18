# SPDX-License-Identifier: MIT
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import release as r


REGISTRY = r.catalog()
BUILD_ID = r.identity('a' * 40, '42', '1')
TAG = 'v1.2.3'
REPO_ROOT = HERE.parents[2]
# OE-Core meta/lib holding oe/spdx30 (the release test workflow fetches the
# pinned Wrynose one). Without it the SPDX 3 cases are skipped.
OE_LIB = os.environ.get('SGL_OE_LIB') or None
needs_model = unittest.skipUnless(OE_LIB, 'set SGL_OE_LIB to an OE-Core meta/lib with oe/spdx30')


def fake_ci(root, registry, preview=False):
    workflows = root / '.github/workflows'
    workflows.mkdir(parents=True)
    (root / 'kas').mkdir()
    for t in registry.values():
        if 'pending_pr' in t and not preview:
            continue
        (root / 'kas' / t['kas_config']).write_text('header:\n  version: 18\n')
        args = {'kas_config': t['kas_config'], 'hardware_arch': t['machine'], 'build_profile': t['profile']}
        if t['machine'] == 'pic64hpsc' or t['id'] == 'qemux86-64-sgl' or 'pending_pr' in t:
            args['runner_arch'] = 'x64'
        (workflows / f'{t["id"]}.yml').write_text(json.dumps({'jobs': {'build': {'uses': r.BUILD, 'with': args}}}))


def spdx2_bytes(stem, missing=False, bad_index=False, trailing_header=False, wrong_name=False,
                wrong_package=False, old_version=False, missing_ref=False, bad_refs=False,
                bad_checksum=False, bad_algorithm=False, nested_missing=False, dup_namespace=False):
    # The shape create-spdx-2.2 writes: every document an archived document
    # refers to is archived too, with the referenced file's SHA-1 in the reference.
    name = stem + '-20261211065635'
    documents = {}
    def ns(n):
        return 'https://example.invalid/' + n
    def ref(n, sha1=None):
        sha1 = sha1 or hashlib.sha1(documents.get(n + '.spdx.json', n.encode())).hexdigest()
        return {'externalDocumentId': 'DocumentRef-' + n, 'spdxDocument': ns(n),
                'checksum': {'algorithm': 'SHA1', 'checksumValue': sha1}}
    def add(n, obj):
        doc = {'spdxVersion': 'SPDX-2.2', 'SPDXID': 'SPDXRef-DOCUMENT', 'documentNamespace': ns(n), **obj}
        documents[n + '.spdx.json'] = json.dumps(doc).encode()
    add('recipe-test', {'name': 'recipe-test', **({'spdxVersion': 'SPDX-2.3'} if old_version else {})})
    add('runtime-test', {'name': 'runtime-test', 'externalDocumentRefs': [ref('recipe-test')] + ([ref('recipe-y')] if nested_missing else [])})
    if dup_namespace:
        documents['recipe-copy.spdx.json'] = json.dumps({'spdxVersion': 'SPDX-2.2', 'SPDXID': 'SPDXRef-DOCUMENT', 'name': 'recipe-copy', 'documentNamespace': ns('recipe-test')}).encode()
    if not missing:
        refs = [ref('recipe-test', '0' * 40 if bad_checksum else None), ref('runtime-test')]
        if missing_ref:
            refs.append(ref('runtime-x'))
        if bad_refs:
            refs = [{'spdxDocument': 7}]
        if bad_algorithm:
            refs[0]['checksum']['algorithm'] = 'SHA256'  # the value is still the right SHA-1
        package = 'SPDXRef-Image-' + ('other' if wrong_package else name)
        add(name, {'name': 'other' if wrong_name else name, 'packages': [{'SPDXID': package}], 'externalDocumentRefs': refs})
    index = {'documents': [{'filename': k, 'sha1': '0' * 40 if bad_index else hashlib.sha1(v).hexdigest(), 'documentNamespace': json.loads(v)['documentNamespace']} for k, v in documents.items()]}
    documents['index.json'] = json.dumps(index).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as archive:
        for k, v in documents.items():
            info = tarfile.TarInfo(k); info.size = len(v)
            archive.addfile(info, io.BytesIO(v))
    data = buf.getvalue()
    if trailing_header:
        end = len(data.rstrip(b'\0')); end += (-end) % 512
        data = data[:end] + b'not a tar header' + b'\1' * 496 + b'\0' * 1024
    return subprocess.run(['zstd', '-cq'], input=data, capture_output=True, check=True).stdout


def spdx3_bytes(stem, defect=None):
    """An image SBOM built with OE-Core's model, as create_sbom builds one."""
    s = r.spdx30_model(OE_LIB)
    image_name = stem + '-20261211065635'
    base = f'http://spdx.org/spdxdocs/{image_name}-0000/'
    ci = s.CreationInfo(_id='_:CreationInfo1')
    tool = s.Tool(_id=base + 'tool', name='OpenEmbedded Core create-spdx.bbclass', creationInfo=ci)
    org = s.Organization(_id=base + 'org', name='OpenEmbedded', creationInfo=ci)
    ci.created = datetime(2026, 12, 11, tzinfo=timezone.utc)
    ci.specVersion = '3.0.1'
    ci.createdBy = [org]
    ci.createdUsing = [tool]
    rootfs = s.software_Package(_id=base + 'rootfs', name=stem, creationInfo=ci)
    roots = [rootfs]
    if defect in ('dangling', 'imported'):
        roots.append(base + 'runtime-base-files')
    sbom = s.software_Sbom(_id=base + 'sbom', name='other-image' if defect == 'name' else image_name,
                           creationInfo=ci, software_sbomType=[s.software_SbomType.build], rootElement=roots)
    doc = s.SpdxDocument(_id=base + 'document', name=image_name, creationInfo=ci,
                         rootElement=[rootfs if defect == 'root' else sbom], element=[tool, org, rootfs, sbom])
    if defect == 'imported':
        doc.import_.append(s.ExternalMap(externalSpdxId=base + 'runtime-base-files'))
    objset = s.SHACLObjectSet()
    for o in (tool, org, rootfs, sbom, doc):
        objset.add(o)
    out = io.BytesIO()
    s.JSONLDSerializer().write(objset, out)
    data = json.loads(out.getvalue())
    graph = data['@graph']
    if defect == 'vocabulary':
        next(o for o in graph if o['type'] == 'software_Sbom')['software_sbomType'] = ['not-a-type']
    if defect == 'required':
        del next(o for o in graph if o['type'] == 'CreationInfo')['created']
    if defect == 'version':
        next(o for o in graph if o['type'] == 'CreationInfo')['specVersion'] = '3.1.0'
    return json.dumps(data).encode()


LOCK_TEXT = 'header:\n  version: 14\noverrides:\n  repos:\n    openembedded-core:\n      commit: ' + 'c' * 40 + '\n'


def deploy(root, t):
    root.mkdir(parents=True)
    for name in t['artifacts']:
        (root / name).write_bytes((name + '\n').encode())
    stem = t['sbom'].removesuffix(r.SUFFIX[t['sbom_format']])
    path = root / t['sbom']
    path.write_bytes(spdx2_bytes(stem) if t['sbom_format'] == 'spdx-2.2' else spdx3_bytes(stem))
    return root


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.t = REGISTRY['qemux86-64-sgl']
        self.w = REGISTRY['leon-gr740-sgl']
        self.lock = self.root / 'kas-dump-lock.yml'
        self.lock.write_text(LOCK_TEXT)

    def test_catalog(self):
        self.assertEqual(len(REGISTRY), 10)
        self.assertEqual(sum('pending_pr' in t for t in REGISTRY.values()), 3)

    def test_catalog_reserves_the_bundle_names(self):
        data = r.read_json(r.CATALOG)
        for name in ('SHA256SUMS', r.LOCK):
            bad = json.loads(json.dumps(data))
            bad['targets'][0]['artifacts'].append(name)
            path = self.root / 'catalog.json'; path.write_text(json.dumps(bad))
            with self.subTest(name=name), self.assertRaisesRegex(r.Error, 'reserved'):
                r.catalog(path)

    def test_current_and_preview_matrix(self):
        for preview, expected in [(False, 7), (True, 10)]:
            with self.subTest(preview=preview):
                p = self.root / str(preview)
                fake_ci(p, REGISTRY, preview)
                m = r.plan(p, REGISTRY)['include']
                self.assertEqual(len(m), expected)
                self.assertEqual(next(row for row in m if row['id'] == 'qemux86-64-spaceros')['runner_arch'], 'arm64')

    def test_unknown_ci_target_fails(self):
        fake_ci(self.root, REGISTRY)
        p = self.root / '.github/workflows/new.yml'
        p.write_text(json.dumps({'jobs': {'build': {'uses': r.BUILD, 'with': {'kas_config': 'new.yml'}}}}))
        with self.assertRaisesRegex(r.Error, 'no release contract'):
            r.plan(self.root, REGISTRY)

    def test_remove_target_requires_catalog_update(self):
        fake_ci(self.root, REGISTRY)
        (self.root / '.github/workflows/qemux86-64-sgl.yml').unlink()
        with self.assertRaisesRegex(r.Error, 'no CI caller'):
            r.plan(self.root, REGISTRY)
        updated = {k:v for k,v in REGISTRY.items() if k != self.t['id']}
        self.assertEqual(len(r.plan(self.root, updated)['include']), 6)

    def test_pending_requires_both_config_and_caller(self):
        fake_ci(self.root, REGISTRY)
        (self.root / 'kas' / self.w['kas_config']).touch()
        with self.assertRaisesRegex(r.Error, 'no CI caller'):
            r.plan(self.root, REGISTRY)

    def test_caller_without_config_or_with_other_machine(self):
        fake_ci(self.root, REGISTRY)
        (self.root / 'kas' / self.t['kas_config']).unlink()
        with self.assertRaisesRegex(r.Error, 'missing kas config'):
            r.plan(self.root, REGISTRY)
        (self.root / 'kas' / self.t['kas_config']).touch()
        caller = self.root / '.github/workflows/qemux86-64-sgl.yml'
        job = json.loads(caller.read_text())
        job['jobs']['build']['with']['hardware_arch'] = 'qemuarm64'
        caller.write_text(json.dumps(job))
        with self.assertRaisesRegex(r.Error, 'CI/catalog mismatch'):
            r.plan(self.root, REGISTRY)

    def test_versions(self):
        for v in ['v0.0.0','v1.23.456','v1.2.3-alpha1','v1.2.3-beta2','v1.2.3-rc10']:
            self.assertEqual(r.version(v),v)
        for v in ['v01.0.0','1.2.3','v1.2','v1.2.3$(id)','v1.2.3\n','v1.2.3/extra','v1.2.3-rc0','v1.2.3-rc01','v1.2.3-rc',
                  'v1.2.3-RC1','v1.2.3-rc.1','v1.2.3-pre1','v1.2.3+build1','v1.2.3-rc1-rc2','v1.2.3-rc1\n']:
            with self.subTest(v=v), self.assertRaises(r.Error):
                r.version(v)

    def test_spdx2_valid_and_defects(self):
        stem = self.t['sbom'].removesuffix('.spdx.tar.zst')
        p = self.root / self.t['sbom']
        p.write_bytes(spdx2_bytes(stem))
        r.validate_sbom(p, self.t)
        for defect, error in [('missing', 'image document'), ('bad_index', 'index does not match'),
                              ('trailing_header', 'GNU tar rejects'), ('wrong_name', 'wrong image document'),
                              ('wrong_package', 'wrong image document'), ('old_version', 'invalid SPDX 2.2 document'),
                              ('missing_ref', 'not in the archive'), ('bad_refs', 'malformed external'),
                              ('bad_checksum', 'SHA-1 that does not match'), ('bad_algorithm', 'malformed external'),
                              ('nested_missing', 'runtime-test.spdx.json refers to a document not in the archive'),
                              ('dup_namespace', 'duplicate document namespace')]:
            p.write_bytes(spdx2_bytes(stem, **{defect: True}))
            with self.subTest(defect=defect), self.assertRaisesRegex(r.Error, error):
                r.validate_sbom(p, self.t)

    @needs_model
    def test_spdx3_valid_and_defects(self):
        stem = self.w['sbom'].removesuffix('.spdx.json')
        p = self.root / self.w['sbom']
        for defect in [None, 'imported']:
            p.write_bytes(spdx3_bytes(stem, defect))
            with self.subTest(defect=defect):
                r.validate_sbom(p, self.w, OE_LIB)
        for defect, error in [('dangling', 'unresolved SPDX ID'), ('vocabulary', 'not a valid value'),
                              ('required', 'is required'), ('version', 'unexpected SPDX 3 version'),
                              ('name', 'missing/ambiguous image SBOM'), ('root', 'not the document root')]:
            p.write_bytes(spdx3_bytes(stem, defect))
            with self.subTest(defect=defect), self.assertRaisesRegex(ValueError, error):
                r.validate_sbom(p, self.w, OE_LIB)

    def test_spdx3_needs_the_oe_core_model(self):
        p = self.root / self.w['sbom']
        p.write_text('{}')
        with self.assertRaisesRegex(r.Error, 'OE-Core lib directory'):
            r.validate_sbom(p, self.w)
        with self.assertRaisesRegex(r.Error, 'no oe/spdx30 model'):
            r.validate_sbom(p, self.w, self.root)

    def test_all_bundles_and_assemble(self):
        # All ten with the SPDX 3 model, the seven Scarthgap ones without it.
        registry = {k: t for k, t in REGISTRY.items() if OE_LIB or t['sbom_format'] == 'spdx-2.2'}
        repo = self.root / 'repo'; fake_ci(repo, REGISTRY, preview=bool(OE_LIB))
        downloaded = self.root / 'downloaded'; downloaded.mkdir()
        for t in registry.values():
            d = deploy(self.root / t['id'], t)
            # Keep stable aliases but not duplicated timestamped files.
            f = d / t['artifacts'][0]; original = f.with_name(f.name + '-timestamp'); f.rename(original); f.symlink_to(original.name)
            r.bundle(t, d, downloaded / ('release-1-' + t['id']), TAG, BUILD_ID, self.lock, OE_LIB)
        out = self.root / 'dist'
        r.assemble(REGISTRY, r.plan(repo, REGISTRY), downloaded, out, TAG, BUILD_ID)
        self.assertEqual(len(list(out.glob('*.tar.zst'))), len(registry))
        self.assertEqual(len(r.read_json(out / 'release-manifest.json')['assets']), len(registry))
        subprocess.run(['sha256sum', '-c', 'SHA256SUMS'], cwd=out, check=True, stdout=subprocess.DEVNULL)

    def test_bundle_checks_the_sbom(self):
        d = deploy(self.root / 'deploy', self.t)
        (d / self.t['sbom']).write_bytes(spdx2_bytes(self.t['sbom'].removesuffix('.spdx.tar.zst'), missing=True))
        with self.assertRaisesRegex(r.Error, 'image document'):
            r.bundle(self.t, d, self.root / 'out', TAG, BUILD_ID, self.lock)
        self.assertFalse((self.root / 'out').exists())

    def test_same_deploy_same_bundle(self):
        # Neither the dates of the copies nor the umask reach the archive.
        d = deploy(self.root / 'deploy', self.t)
        r.bundle(self.t, d, self.root / 'one', TAG, BUILD_ID, self.lock)
        for f in d.iterdir():
            os.utime(f, (1, 1))
        old = os.umask(0o077)
        try:
            r.bundle(self.t, d, self.root / 'two', TAG, BUILD_ID, self.lock)
        finally:
            os.umask(old)
        one, two = (self.root / x / r.bundle_name(TAG, self.t) for x in ('one', 'two'))
        self.assertEqual(one.read_bytes(), two.read_bytes())
        with subprocess.Popen(['zstd', '-dcq', str(one)], stdout=subprocess.PIPE) as p, tarfile.open(fileobj=p.stdout, mode='r|') as tar:
            members = [(m.name, m.uid, m.gid, m.uname, m.gname, m.mode, m.mtime) for m in tar]
        names = [m[0] for m in members]
        self.assertEqual(names, sorted(names))
        self.assertEqual({m[1:] for m in members}, {(0, 0, '', '', 0o644, 0)})

    def test_bundle_holds_the_kas_lock(self):
        d = deploy(self.root / 'deploy', self.t)
        r.bundle(self.t, d, self.root / 'out', TAG, BUILD_ID, self.lock)
        user = self.root / 'user'; user.mkdir()
        subprocess.run(['tar', '--zstd', '-xf', str(self.root / 'out' / r.bundle_name(TAG, self.t)), '-C', str(user)], check=True)
        self.assertEqual((user / r.LOCK).read_text(), LOCK_TEXT)
        subprocess.run(['sha256sum', '--strict', '-c', 'SHA256SUMS'], cwd=user, check=True, stdout=subprocess.DEVNULL)
        self.assertIn('  kas.lock.yml\n', (user / 'SHA256SUMS').read_text())

    def test_bundle_checks_the_kas_lock(self):
        d = deploy(self.root / 'deploy', self.t)
        sha = 'c' * 40
        for text in ['', 'header: {version: 14}\n', 'overrides:\n  repos: {}\n', 'overrides: [1]\n', '- a\n',
                     'overrides:\n  repos:\n    oe:\n      branch: scarthgap\n',
                     f'overrides:\n  repos:\n    oe:\n      commit: {sha[:39]}\n',
                     f'overrides:\n  repos:\n    oe:\n      commit: {sha}\n      branch: scarthgap\n',
                     'overrides: [unclosed\n']:
            self.lock.write_text(text)
            with self.subTest(text=text), self.assertRaisesRegex(r.Error, 'nonempty|kas lock'):
                r.bundle(self.t, d, self.root / 'out', TAG, BUILD_ID, self.lock)
            self.assertFalse((self.root / 'out').exists())

    def test_missing_empty_and_outside_artifact(self):
        d = deploy(self.root/'deploy',self.t)
        f = d/self.t['artifacts'][0]; f.unlink()
        with self.assertRaises(FileNotFoundError): r.bundle(self.t,d,self.root/'out',TAG,BUILD_ID,self.lock)
        f.touch()
        with self.assertRaisesRegex(r.Error,'nonempty'): r.bundle(self.t,d,self.root/'out',TAG,BUILD_ID,self.lock)
        f.unlink(); outside=self.root/'outside'; outside.write_bytes(b'outside'); f.symlink_to(outside)
        with self.assertRaisesRegex(r.Error,'escapes'): r.bundle(self.t,d,self.root/'out',TAG,BUILD_ID,self.lock)

    def test_missing_extra_and_tampered_bundles(self):
        d = deploy(self.root/'deploy', self.t); downloaded=self.root/'downloaded'; downloaded.mkdir()
        m={'include':[{'id':self.t['id']}]}; folder=downloaded/('release-1-'+self.t['id'])
        with self.assertRaisesRegex(r.Error,'missing/unexpected target'): r.assemble(REGISTRY,m,downloaded,self.root/'out',TAG,BUILD_ID)
        r.bundle(self.t,d,folder,TAG,BUILD_ID,self.lock)
        extra=downloaded/'release-2-unexpected'; extra.mkdir()
        with self.assertRaisesRegex(r.Error,'missing/unexpected target'): r.assemble(REGISTRY,m,downloaded,self.root/'out',TAG,BUILD_ID)
        extra.rmdir()
        receipt=r.read_json(folder/'receipt.json'); receipt['commit']='b'*40; r.dump_json(folder/'receipt.json',receipt)
        with self.assertRaisesRegex(r.Error,'receipt mismatch'): r.assemble(REGISTRY,m,downloaded,self.root/'out',TAG,BUILD_ID)
        receipt['commit']=BUILD_ID['commit']; r.dump_json(folder/'receipt.json',receipt)
        with (folder/r.bundle_name(TAG,self.t)).open('ab') as f: f.write(b'tamper')
        with self.assertRaisesRegex(r.Error,'receipt mismatch'): r.assemble(REGISTRY,m,downloaded,self.root/'out',TAG,BUILD_ID)

    def repack(self, asset, change):
        stage = self.root / 'stage'; stage.mkdir()
        subprocess.run(['tar', '--zstd', '-xf', str(asset), '-C', str(stage)], check=True)
        change(stage)
        subprocess.run(['tar', '--zstd', '-cf', str(asset), '-C', str(stage), '--', *sorted(p.name for p in stage.iterdir())], check=True)

    def test_internal_manifest_mismatch(self):
        d = deploy(self.root/'deploy', self.t)
        folder=self.root/'out'; r.bundle(self.t,d,folder,TAG,BUILD_ID,self.lock)
        asset=folder/r.bundle_name(TAG,self.t)
        self.repack(asset, lambda stage: (stage / self.t['artifacts'][0]).write_bytes(b'changed'))
        with self.assertRaisesRegex(r.Error,'inner checksums'):
            r.verify_bundle(asset,self.t)

    def test_member_missing_with_consistent_manifest(self):
        for gone in (self.t['artifacts'][0], r.LOCK):
            d = deploy(self.root / gone / 'deploy', self.t)
            folder = self.root / gone / 'out'; r.bundle(self.t, d, folder, TAG, BUILD_ID, self.lock)
            asset = folder / r.bundle_name(TAG, self.t)
            def drop(stage, gone=gone):
                (stage / gone).unlink()
                sums = (stage / 'SHA256SUMS').read_text().splitlines(keepends=True)
                (stage / 'SHA256SUMS').write_text(''.join(line for line in sums if not line.endswith('  ' + gone + '\n')))
            shutil.rmtree(self.root / 'stage', ignore_errors=True)
            self.repack(asset, drop)
            with self.subTest(gone=gone), self.assertRaisesRegex(r.Error, 'contract mismatch'):
                r.verify_bundle(asset, self.t)

    def test_remote_tag_must_be_annotated(self):
        ref='refs/tags/'+TAG
        with patch.object(r,'run',return_value=subprocess.CompletedProcess([],0,stdout=f'{"b"*40}\t{ref}\n{"a"*40}\t{ref}^{{}}\n')):
            self.assertEqual(r.remote_tag(TAG),('b'*40,'a'*40))
        for result, error in [(f'{"a"*40}\t{ref}\n','lightweight tag'),('','missing')]:
            with patch.object(r,'run',return_value=subprocess.CompletedProcess([],0,stdout=result)):
                with self.subTest(error=error), self.assertRaisesRegex(r.Error,error): r.remote_tag(TAG)

    def test_remote_digests(self):
        expected={'a':(1,'sha256:abc','uploaded')}
        valid={'name':'a','size':1,'digest':'sha256:abc','state':'uploaded'}
        r.verify_remote(expected,[valid])
        for remote in [[],[valid,valid],[{**valid,'digest':None}],[{**valid,'size':2}],[{**valid,'state':'starter'}]]:
            with self.subTest(remote=remote), self.assertRaises(r.Error): r.verify_remote(expected,remote)

    def test_publish_gate_and_tag_check(self):
        d=self.root/'dist'; d.mkdir(); (d/'asset').write_bytes(b'asset')
        with patch.dict(os.environ,{'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_REF':'refs/heads/main'}), patch.object(r,'run') as command:
            with self.assertRaisesRegex(r.Error,'tag event'): r.publish('space-grade-linux/meta-sgl',TAG,'a'*40,'c'*40,d)
            command.assert_not_called()
        # The tag check of prepare, run again first: another object, or no longer authorized.
        for result in [('d'*40,'alice'), r.Error('the tag signature does not verify with the keys of any release signer')]:
            with patch.dict(os.environ,{'GITHUB_EVENT_NAME':'push','GITHUB_REF':'refs/tags/'+TAG}), patch.object(r,'check_tag',side_effect=[result]) as check, patch.object(r,'run') as command:
                with self.subTest(result=result), self.assertRaisesRegex(r.Error,'tag changed|any release signer'): r.publish('space-grade-linux/meta-sgl',TAG,'a'*40,'c'*40,d)
                check.assert_called_once_with('space-grade-linux/meta-sgl',TAG,'a'*40)
                command.assert_not_called()

    def test_publish_success_and_failures(self):
        d=self.root/'dist'; d.mkdir(); asset=d/'asset'; asset.write_bytes(b'asset')
        repo='space-grade-linux/meta-sgl'; sha='a'*40; obj='c'*40
        base_asset={'name':'asset','size':asset.stat().st_size,'digest':'sha256:'+r.digest(asset),'state':'uploaded'}
        DRAFT={'id':123,'tag_name':TAG,'draft':True,'prerelease':False,'html_url':f'https://github.com/{repo}/releases/tag/untagged-1'}
        for mode in ('success','bad_digest','moved_tag','unauthorized','existing_draft'):
            with self.subTest(mode=mode):
                calls=[]
                def fake_run(*args, **kwargs):
                    calls.append(args)
                    created = any(c[1:3] == ('release', 'create') for c in calls)
                    if args[1:3] == ('release','view'):
                        raise AssertionError('publish must not look a release up by tag name')
                    if args[-1] == f'repos/{repo}/releases?per_page=100':
                        out=json.dumps([[DRAFT] if created else [{**DRAFT,'id':1}] if mode == 'existing_draft' else []])
                    elif args[1:3] == ('release','create'):
                        out=DRAFT['html_url']+'\n'
                    elif args[1]=='api':
                        row=dict(base_asset)
                        if mode=='bad_digest': row['digest']=None
                        out=json.dumps([[row]])
                    else: out=''
                    return subprocess.CompletedProcess(args,0,stdout=out)
                with patch.dict(os.environ,{'GITHUB_EVENT_NAME':'push','GITHUB_REF':'refs/tags/'+TAG}), patch.object(r,'check_tag',side_effect=[(obj,'alice'), {'moved_tag':('d'*40,'alice'),'unauthorized':r.Error('not a release signer')}.get(mode,(obj,'alice'))]) as check, patch.object(r,'run',side_effect=fake_run):
                    if mode=='success':
                        r.publish(repo,TAG,sha,obj,d)
                        # The draft whose assets were verified, by its ID, not a draft found by tag name.
                        self.assertEqual(calls[-1],('gh','api','-X','PATCH',f'repos/{repo}/releases/123','-f','name='+TAG))
                    else:
                        with self.assertRaises(r.Error): r.publish(repo,TAG,sha,obj,d)
                        self.assertFalse(any('PATCH' in c or c[1:3]==('release','edit') for c in calls))
                    self.assertEqual(check.call_count, 1 if mode in ('existing_draft','bad_digest') else 2)
                    create = [c for c in calls if c[1:3] == ('release', 'create')]
                    if mode == 'existing_draft':
                        self.assertEqual(create, [])
                        continue
                    self.assertIn('--draft',create[0]); self.assertIn('--verify-tag',create[0]); self.assertTrue(any('UNVERIFIED:' in a for a in create[0]))

    def test_publish_trusts_only_the_whole_release_list(self):
        """Absence of a release for the tag is what the complete list shows, and
        the draft to verify and rename is the one gh created (cli/cli#15101:
        gh release view answers "release not found" when a lookup fails)."""
        d=self.root/'dist'; d.mkdir(); asset=d/'asset'; asset.write_bytes(b'asset')
        repo='space-grade-linux/meta-sgl'; sha='a'*40; obj='c'*40; url=f'https://github.com/{repo}/releases/tag/untagged-1'
        row={'name':'asset','size':5,'digest':'sha256:'+r.digest(asset),'state':'uploaded'}
        draft={'id':123,'tag_name':TAG,'draft':True,'prerelease':False,'html_url':url}
        other={'id':9,'tag_name':'v1.0.0','draft':False,'prerelease':False,'html_url':f'https://github.com/{repo}/releases/tag/v1.0.0'}
        published={**other,'id':8,'tag_name':TAG,'html_url':f'https://github.com/{repo}/releases/tag/{TAG}'}
        failed=subprocess.CalledProcessError(1,['gh','api'])
        cases=[  # (name, list before, list after the create, expected error)
            ('published release, not a draft', [[other],[published]], None, 'already exists'),
            ('leftover draft on page 3', [[other],[{**other,'id':10}],[{**draft,'id':7}]], None, 'already exists'),
            ('list fails', failed, None, subprocess.CalledProcessError),
            ('not a list', {}, None, 'unexpected release list'),
            ('no page', [], None, 'unexpected release list'),
            ('page not a list', [{}], None, 'unexpected release list'),
            ('id not an int', [[{**other,'id':'9'}]], None, 'unexpected release list'),
            ('draft not a bool', [[{**other,'draft':'false'}]], None, 'unexpected release list'),
            ('no html_url', [[{k:v for k,v in other.items() if k!='html_url'}]], None, 'unexpected release list'),
            ('a release listed twice', [[other],[other]], None, 'listed twice'),
            ('list fails after the create', [[other]], failed, subprocess.CalledProcessError),
            ('draft missing after the create', [[other]], [[other]], 'not the draft this run created'),
            ('another draft made meanwhile', [[other]], [[{**draft,'id':124,'html_url':url+'0'},draft,other]], 'not the draft this run created'),
            ('another draft, listed after ours', [[other]], [[draft,{**draft,'id':124,'html_url':url+'0'}]], 'not the draft this run created'),
            ('another url', [[other]], [[{**draft,'html_url':url+'0'}]], 'not the draft this run created'),
            ('not a draft', [[other]], [[{**draft,'draft':False}]], 'not the draft this run created'),
            ('pre-release flag', [[other]], [[{**draft,'prerelease':True}]], 'not the draft this run created'),
            ('success', [[other]], [[draft,other]], None),
        ]
        for name, before, after, error in cases:
            calls=[]
            def gh(*args, **kwargs):
                calls.append(args)
                if args[1:3] == ('release','view'):
                    return subprocess.CompletedProcess(args, 1, '', 'release not found\n')
                if args[1:3] == ('release','create'):
                    return subprocess.CompletedProcess(args, 0, url+'\n')
                if args[-1] == f'repos/{repo}/releases?per_page=100':
                    answer = after if any(c[1:3] == ('release','create') for c in calls) else before
                    if isinstance(answer, Exception):  # gh api: exit 1, and --slurp still closes its array
                        if kwargs.get('check', True):
                            raise answer
                        return subprocess.CompletedProcess(args, 1, '[[]]')
                    return subprocess.CompletedProcess(args, 0, json.dumps(answer))
                return subprocess.CompletedProcess(args, 0, json.dumps([[row]]) if '--paginate' in args else '{}')
            with self.subTest(case=name), patch.dict(os.environ,{'GITHUB_EVENT_NAME':'push','GITHUB_REF':'refs/tags/'+TAG}), \
                    patch.object(r,'check_tag',return_value=(obj,'alice')), patch.object(r,'run',side_effect=gh):
                if error is None:
                    r.publish(repo,TAG,sha,obj,d)
                    self.assertEqual(calls[-1],('gh','api','-X','PATCH',f'repos/{repo}/releases/123','-f','name='+TAG))
                    continue
                with self.assertRaisesRegex(error, '') if isinstance(error, type) else self.assertRaisesRegex(r.Error, error):
                    r.publish(repo,TAG,sha,obj,d)
                self.assertEqual(any(c[1:3] == ('release','create') for c in calls), after is not None)
                self.assertFalse(any('PATCH' in c for c in calls))
                self.assertFalse(any(c[1:3] == ('release','view') for c in calls))


class WorkflowTests(unittest.TestCase):
    """The parts of the workflows the release tooling depends on."""

    @classmethod
    def setUpClass(cls):
        import yaml
        wf = REPO_ROOT / '.github/workflows'
        cls.release = yaml.safe_load((wf / 'release.yml').read_text())
        cls.build = yaml.safe_load((wf / 'build-sgl.yml').read_text())

    def steps(self, job):
        return self.build['jobs'][job]['steps'] if job == 'build' else self.release['jobs'][job]['steps']

    def test_release_passes_every_build_input(self):
        inputs = set(self.build[True]['workflow_call']['inputs'])
        passed = self.release['jobs']['build']['with']
        self.assertEqual(set(passed), inputs)
        row = {'id', 'kas_config', 'hardware_arch', 'runner_arch', 'runner_size', 'build_profile'}
        for key, value in passed.items():
            if value.startswith('${{ matrix.'):
                self.assertIn(value.removeprefix('${{ matrix.').removesuffix(' }}'), row)

    def test_release_builds_restore_no_shared_cache(self):
        uses = [s for s in self.steps('build') if s.get('uses', '').startswith(('runs-on/cache', 'actions/cache'))]
        self.assertTrue(uses)
        for s in uses:
            self.assertEqual(s.get('if'), "${{ inputs.release_id == '' }}", s.get('name'))
        checkout = next(s for s in self.steps('build') if s.get('uses', '').startswith('actions/checkout'))
        self.assertEqual(checkout['with']['ref'], '${{ inputs.release_commit }}')

    def test_bundle_records_the_layers_of_the_build(self):
        build = next(s for s in self.steps('build') if s.get('name') == 'Build SGL')
        package = next(s for s in self.steps('build') if s.get('name') == 'Package release target')
        config = next(line.split(' ', 2)[2] for line in build['run'].splitlines() if line.strip().startswith('kas build '))
        self.assertIn(f'kas dump --lock {config} > "$RUNNER_TEMP/kas.lock.yml"', package['run'])
        self.assertIn('--kas-lock "$RUNNER_TEMP/kas.lock.yml"', package['run'])
        self.assertEqual(package['env']['KAS_CONFIG'], build['env']['KAS_CONFIG'])

    def test_artifact_names_match_assemble(self):
        upload = next(s for s in self.steps('build') if s.get('name') == 'Upload release bundle')
        self.assertEqual(upload['with']['name'], 'release-${{ github.run_attempt }}-${{ inputs.release_id }}')
        for job in ('verify', 'publish'):
            download = next(s for s in self.steps(job) if s.get('uses', '').startswith('actions/download-artifact'))
            self.assertEqual(download['with']['pattern'], 'release-${{ github.run_attempt }}-*')
            self.assertNotIn('merge-multiple', download['with'])
        package = next(s for s in self.steps('build') if s.get('name') == 'Package release target')
        self.assertIn('--oe-lib "$KAS_WORK_DIR/layers/openembedded-core/meta/lib"', package['run'])

    def test_only_the_gated_publish_and_attest_jobs_can_write(self):
        self.assertEqual(self.release['permissions'], {'contents': 'read'})
        writers = {'publish': {'contents': 'write'}, 'attest': {'id-token': 'write', 'attestations': 'write'}}
        for name, job in self.release['jobs'].items():
            if name in writers:
                self.assertEqual(job['permissions'], writers[name])
                for condition in ("github.event_name == 'push'", "github.repository == 'space-grade-linux/meta-sgl'", "github.ref_type == 'tag'"):
                    self.assertIn(condition, job['if'])
            else:
                self.assertNotIn('permissions', job, name)
        self.assertEqual(self.release['jobs']['publish']['environment'], 'release')


if __name__ == '__main__':
    unittest.main()
