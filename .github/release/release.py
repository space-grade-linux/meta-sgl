# SPDX-License-Identifier: MIT
"""SGL release tooling. Format checks are not SPDX semantic validation."""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

CATALOG = Path(__file__).with_name('targets.json')
PLAIN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]*\Z')
VERSION = re.compile(r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:alpha|beta|rc)[1-9][0-9]*)?\Z')
SHA = re.compile(r'[0-9a-f]{40}\Z')
BUILD = './.github/workflows/build-sgl.yml'
LIMIT = 2 * 1024**3
LOCK = 'kas.lock.yml'
LOGIN = r'[A-Za-z0-9](?:-?[A-Za-z0-9]){0,38}'
SSH_KEY = re.compile(r'(?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com'
                     r'|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,3}\Z')


class Error(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Error(message)


def run(*args, check=True, **kwargs):
    return subprocess.run(args, check=check, **kwargs)


def tar_list(path):
    # Native tar catches malformed headers that Python tarfile may ignore.
    r = run('tar', '--zstd', '-tf', str(path), check=False, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True, errors='replace')
    detail = r.stderr.strip().splitlines()
    require(r.returncode == 0, f'GNU tar rejects {Path(path).name}: {detail[0] if detail else r.returncode}')


def unique_object(items):
    obj = dict(items)
    require(len(obj) == len(items), 'duplicate JSON key')
    return obj


def invalid_constant(value):
    raise Error(f'invalid JSON constant: {value}')


def load_json(stream):
    return json.load(stream, object_pairs_hook=unique_object, parse_constant=invalid_constant)


def read_json(path):
    with Path(path).open('rb') as f:
        return load_json(f)


def dump_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def plain(value):
    return isinstance(value, str) and PLAIN.fullmatch(value) is not None


def version(value):
    require(isinstance(value, str) and VERSION.fullmatch(value), 'expected vMAJOR.MINOR.PATCH or vMAJOR.MINOR.PATCH-(alpha|beta|rc)N')
    return value


def prerelease(tag):
    """alpha, beta and rc tags are GitHub pre-releases; vMAJOR.MINOR.PATCH is stable."""
    return '-' in version(tag)


def identity(commit, run_id, attempt):
    require(SHA.fullmatch(commit) and run_id.isdecimal() and attempt.isdecimal(), 'invalid run identity')
    return {'commit': commit, 'run_id': run_id, 'attempt': attempt}


def catalog(path=CATALOG):
    data = read_json(path)
    require(isinstance(data, dict) and data.get('schema') == 1, 'unsupported catalog schema')
    rows = data.get('targets')
    require(isinstance(rows, list) and rows, 'empty catalog')
    result, configs = {}, set()
    for t in rows:
        require(isinstance(t, dict), 'target must be object')
        require(all(plain(t.get(k)) for k in ('id', 'kas_config', 'machine', 'profile', 'yocto', 'sbom')), 'invalid target fields')
        require(t['id'] not in result and t['kas_config'] not in configs, 'duplicate target or kas config')
        require(t['kas_config'].endswith('.yml'), 'invalid kas config extension')
        require(t.get('sbom_format') in VALIDATORS, 'unsupported SBOM format')
        require(t['sbom'].endswith(SUFFIX[t['sbom_format']]), 'SBOM extension and format mismatch')
        files = t.get('artifacts')
        require(isinstance(files, list) and files and all(plain(f) for f in files), 'invalid artifact list')
        require(len(set(files + [t['sbom']])) == len(files) + 1 and not {'SHA256SUMS', LOCK} & set(files + [t['sbom']]), 'duplicate/reserved artifact')
        require('pending_pr' not in t or type(t['pending_pr']) is int and t['pending_pr'] > 0, 'invalid pending PR')
        result[t['id']] = t
        configs.add(t['kas_config'])
    return result


def plan(root, registry):
    """CI callers determine eligibility; the catalog defines deliverables.

    Unknown caller fails closed. Proposed entries stay inactive until a caller
    and config exist in this checkout. No network lookups during planning.
    """
    import yaml
    root = Path(root)
    by_config = {t['kas_config']: t for t in registry.values()}
    active = {}
    for path in sorted((root / '.github/workflows').glob('*.y*ml')):
        workflow = yaml.safe_load(path.read_text())
        if not isinstance(workflow, dict):
            continue
        for job in workflow.get('jobs', {}).values():
            if not isinstance(job, dict) or job.get('uses') != BUILD:
                continue
            # The release workflow itself is the sole dynamic caller.
            if path.name == 'release.yml':
                continue
            args = job.get('with', {})
            key = args.get('kas_config')
            require(isinstance(key, str) and key in by_config, f'{path.name}: no release contract for {key!r}')
            t = by_config[key]
            require(t['id'] not in active, f'duplicate CI caller: {key}')
            require((root / 'kas' / key).is_file(), f'missing kas config: {key}')
            require(args.get('hardware_arch') == t['machine'] and args.get('build_profile', 'sgl') == t['profile'], f'CI/catalog mismatch: {key}')
            arch, size = args.get('runner_arch', 'arm64'), args.get('runner_size', 'default')
            require(arch in ('arm64', 'x64') and size in ('default', 'xlarge'), f'unknown runner: {key}')
            active[t['id']] = {'id': t['id'], 'kas_config': key, 'hardware_arch': t['machine'], 'build_profile': t['profile'], 'runner_arch': arch, 'runner_size': size}
    for name, t in registry.items():
        if name not in active:
            require('pending_pr' in t and not (root / 'kas' / t['kas_config']).exists(), f'catalog target has no CI caller: {name}')
    require(active, 'no release targets')
    return {'include': [active[k] for k in sorted(active)]}


def regular(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size > 0, f'not a nonempty regular file: {path}')
    return path


def resolve_artifact(deploy, name):
    real = (deploy / name).resolve(strict=True)
    require(real.is_relative_to(deploy), f'artifact escapes deploy directory: {name}')
    return regular(real)


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def named_image(name, stem):
    return isinstance(name, str) and re.fullmatch(re.escape(stem) + r'(?:-[0-9]{14})?', name) is not None


def sha1_ref(ref):
    # The only form create-spdx-2.2 writes: algorithm SHA1, 40 lowercase hex digits
    return (isinstance(ref, dict) and isinstance(ref.get('spdxDocument'), str) and isinstance(ref.get('checksum'), dict)
            and ref['checksum'].get('algorithm') == 'SHA1' and isinstance(ref['checksum'].get('checksumValue'), str)
            and re.fullmatch(r'[0-9a-f]{40}', ref['checksum']['checksumValue']) is not None)


def spdx2(path, stem, oe_lib=None):
    tar_list(path)
    # OE-Core's combine_spdx (create-spdx-2.2.bbclass) adds every document that
    # an added document refers to, and each reference carries the SHA-1 of the
    # referenced file as written. The archive is closed under those references.
    documents, index, image_count, seen, refs = {}, None, 0, set(), []
    with subprocess.Popen(['zstd', '-dcq', '--', str(path)], stdout=subprocess.PIPE) as proc:
        try:
            with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                for member in archive:
                    name = member.name
                    require(member.isfile() and plain(name) and name not in seen, 'invalid or duplicate SPDX archive member')
                    seen.add(name)
                    raw = archive.extractfile(member).read()
                    doc = json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_constant)
                    require(isinstance(doc, dict), f'not a JSON object: {name}')
                    if name == 'index.json':
                        index = doc.get('documents')
                        continue
                    require(name.endswith('.spdx.json') and doc.get('spdxVersion') == 'SPDX-2.2' and doc.get('SPDXID') == 'SPDXRef-DOCUMENT', f'invalid SPDX 2.2 document: {name}')
                    ns = doc.get('documentNamespace')
                    require(isinstance(ns, str) and ns, f'missing namespace: {name}')
                    documents[name] = (hashlib.sha1(raw, usedforsecurity=False).hexdigest(), ns)
                    doc_refs = doc.get('externalDocumentRefs', [])
                    require(isinstance(doc_refs, list) and all(sha1_ref(r) for r in doc_refs), f'malformed external document references: {name}')
                    refs += [(name, r['spdxDocument'], r['checksum']['checksumValue']) for r in doc_refs]
                    basename = name.removesuffix('.spdx.json')
                    if named_image(basename, stem):
                        require(doc.get('name') == basename and isinstance(doc.get('packages'), list) and any(isinstance(p, dict) and p.get('SPDXID') == 'SPDXRef-Image-' + basename for p in doc['packages']), 'wrong image document')
                        image_count += 1
            while proc.stdout.read(1024 * 1024):
                pass
        except BaseException:
            proc.kill()
            raise
        require(proc.wait() == 0, 'zstd decompression failed')
    require(image_count == 1 and isinstance(index, list) and index, 'missing/ambiguous image document or index')
    listed = {}
    for row in index:
        require(isinstance(row, dict) and all(isinstance(row.get(k), str) for k in ('filename', 'sha1', 'documentNamespace')), 'malformed index')
        require(row['filename'] not in listed, 'duplicate index entry')
        listed[row['filename']] = (row['sha1'], row['documentNamespace'])
    require(listed == documents, 'SPDX index does not match archive')
    by_namespace = {ns: sha1 for sha1, ns in documents.values()}
    require(len(by_namespace) == len(documents), 'duplicate document namespace')
    for name, ns, sha1 in refs:
        require(ns in by_namespace, f'{name} refers to a document not in the archive: {ns}')
        require(by_namespace[ns] == sha1, f'{name} declares a SHA-1 that does not match the referenced document: {ns}')


def spdx30_model(oe_lib):
    """OE-Core's own SPDX 3 model, meta/lib/oe/spdx30 (generated, stdlib only),
    from the OE-Core revision that produced the build."""
    require(oe_lib, 'SPDX 3 needs the OE-Core lib directory (--oe-lib)')
    lib = Path(oe_lib).resolve(strict=True)
    require((lib / 'oe/spdx30/model.py').is_file(), f'no oe/spdx30 model in {lib}')
    sys.path.insert(0, str(lib))
    try:
        import oe.spdx30 as model
    finally:
        sys.path.remove(str(lib))
    require(Path(model.__file__).resolve().is_relative_to(lib), f'oe.spdx30 was already loaded from {model.__file__}')
    return model


def spdx3(path, stem, oe_lib=None):
    # The checks of OE-Core's oe-selftest (spdx.py, test_core_image_minimal):
    # the model reads the document and no SPDX ID is left unresolved, apart
    # from declared imports. The generator only warns about unresolved IDs.
    # Writing the objects back checks required properties and cardinality.
    model = spdx30_model(oe_lib)
    objset = model.SHACLObjectSet()
    with Path(path).open('r') as f:
        model.JSONLDDeserializer().read(f, objset)
    docs = list(objset.foreach_type(model.SpdxDocument))
    require(len(docs) == 1, 'expected exactly one SpdxDocument')
    doc = docs[0]
    missing = objset.missing_ids - {i.externalSpdxId for i in doc.import_}
    require(not missing, f'unresolved SPDX ID: {min(missing)}' if missing else '')
    model.JSONLDSerializer().write(objset, io.BytesIO())
    versions = {ci.specVersion for ci in objset.foreach_type(model.CreationInfo)}
    require(versions and versions <= {'3.0.0', '3.0.1'}, f'unexpected SPDX 3 version: {sorted(versions)}')
    # create_sbom: the image SBOM, named IMAGE_NAME, is the document's only root.
    sboms = [o for o in objset.foreach_type(model.software_Sbom) if named_image(o.name, stem)]
    require(len(sboms) == 1, 'missing/ambiguous image SBOM')
    require([getattr(r, '_id', r) for r in doc.rootElement] == [sboms[0]._id], 'the image SBOM is not the document root')
    require(len(sboms[0].rootElement) > 0, 'empty image SBOM')


VALIDATORS = {'spdx-2.2': spdx2, 'spdx-3.0': spdx3}
SUFFIX = {'spdx-2.2': '.spdx.tar.zst', 'spdx-3.0': '.spdx.json'}


def validate_sbom(path, target, oe_lib=None):
    fmt = target['sbom_format']
    VALIDATORS[fmt](regular(path), target['sbom'].removesuffix(SUFFIX[fmt]), oe_lib)


def kas_lock(path):
    """kas dump --lock after the build: the commit of every layer repository.

    Only the form is checked. The list is complete because kas writes it in
    the same job, from the configuration it built.
    """
    import yaml
    try:
        data = yaml.safe_load(regular(path).read_text())
    except yaml.YAMLError as e:
        raise Error(f'unreadable kas lock file: {e}')
    overrides = data.get('overrides') if isinstance(data, dict) else None
    repos = overrides.get('repos') if isinstance(overrides, dict) else None
    require(isinstance(repos, dict) and repos and all(isinstance(v, dict) and list(v) == ['commit'] and isinstance(v['commit'], str) and SHA.fullmatch(v['commit']) for v in repos.values()),
            'not a kas lock file with one commit per repository')


def bundle_name(tag, target):
    return f'sgl-{version(tag)}-{target["id"]}.tar.zst'


def bundle(target, deploy, out, tag, build_id, lock, oe_lib=None):
    deploy = Path(deploy).resolve(strict=True)
    out = Path(out)
    require(deploy.is_dir() and not out.exists(), 'invalid deploy or existing output')
    files = target['artifacts'] + [target['sbom']]
    sources = {f: resolve_artifact(deploy, f) for f in files}
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        tmp = Path(tmp)
        stage = tmp / 'stage'
        stage.mkdir()
        for name, source in sources.items():
            shutil.copyfile(source, stage / name)
        shutil.copyfile(lock, stage / LOCK)
        kas_lock(stage / LOCK)
        validate_sbom(stage / target['sbom'], target, oe_lib)
        files.append(LOCK)
        (stage / 'SHA256SUMS').write_text(''.join(f'{digest(stage / f)}  {f}\n' for f in sorted(files)))
        result = tmp / 'result'
        result.mkdir()
        asset = result / bundle_name(tag, target)
        # Same deploy, same bytes: fixed owner, mode and date, names in order.
        run('tar', '--zstd', '--format=gnu', '--owner=0', '--group=0', '--numeric-owner', '--mode=0644', '--mtime=@0',
            '-cf', str(asset.resolve()), '-C', str(stage), '--', *sorted(files + ['SHA256SUMS']))
        require(0 < asset.stat().st_size < LIMIT, 'asset exceeds GitHub size limit')
        tar_list(asset)
        dump_json(result / 'receipt.json', {**build_id, 'version': tag, 'target': target['id'], 'asset': asset.name, 'bytes': asset.stat().st_size, 'sha256': digest(asset)})
        result.rename(out)


def verify_bundle(asset, target):
    """Check every packaged byte against the inner manifest without extracting."""
    expected = set(target['artifacts'] + [target['sbom'], LOCK])
    tar_list(asset)
    actual, sums, seen = {}, None, set()
    with subprocess.Popen(['zstd', '-dcq', '--', str(asset)], stdout=subprocess.PIPE) as proc:
        try:
            with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                for member in archive:
                    name = member.name
                    require(member.isfile() and member.size > 0 and name not in seen and name in expected | {'SHA256SUMS'}, 'invalid, empty or unexpected bundle member')
                    seen.add(name)
                    with archive.extractfile(member) as f:
                        if name == 'SHA256SUMS':
                            require(member.size < 1024**2, 'oversized checksum manifest')
                            sums = f.read().decode('ascii')
                        else:
                            h = hashlib.sha256()
                            for block in iter(lambda: f.read(1024 * 1024), b''):
                                h.update(block)
                            actual[name] = h.hexdigest()
            while proc.stdout.read(1024 * 1024):
                pass
        except BaseException:
            proc.kill()
            raise
        require(proc.wait() == 0, 'bundle decompression failed')
    require(set(actual) == expected, 'archive member contract mismatch')
    require(sums == ''.join(f'{actual[f]}  {f}\n' for f in sorted(actual)), 'inner checksums differ')


def assemble(registry, matrix, downloaded, out, tag, build_id):
    """Only exact current-attempt target artifacts; no partial publication."""
    downloaded, out = Path(downloaded), Path(out)
    require(not out.exists(), 'output already exists')
    ids = [row['id'] for row in matrix['include']]
    require(ids and len(ids) == len(set(ids)) and set(ids) <= registry.keys(), 'invalid matrix')
    dirs = {f'release-{build_id["attempt"]}-{name}': name for name in ids}
    require({p.name for p in downloaded.iterdir()} == dirs.keys(), 'missing/unexpected target artifacts')
    assets = []
    for dirname, name in sorted(dirs.items()):
        folder = downloaded / dirname
        require(folder.is_dir() and not folder.is_symlink(), 'invalid target directory')
        expected = bundle_name(tag, registry[name])
        require({p.name for p in folder.iterdir()} == {expected, 'receipt.json'}, 'missing/unexpected target files')
        asset = regular(folder / expected)
        receipt = read_json(regular(folder / 'receipt.json'))
        actual = {**build_id, 'version': tag, 'target': name, 'asset': expected, 'bytes': asset.stat().st_size, 'sha256': digest(asset)}
        require(receipt == actual and 0 < actual['bytes'] < LIMIT, 'receipt mismatch or oversized asset')
        verify_bundle(asset, registry[name])
        assets.append((asset, actual))
    out.mkdir()
    for asset, _ in assets:
        # Same runner/filesystem; avoid copying all the downloaded bundles.
        os.link(asset, out / asset.name)
    dump_json(out / 'release-manifest.json', {'version': tag, **build_id, 'assets': [receipt for _, receipt in assets]})
    (out / 'SHA256SUMS').write_text(''.join(f'{digest(p)}  {p.name}\n' for p in sorted(out.iterdir())))


def remote_tag(tag, remote='origin'):
    """(tag object, commit) of the remote tag, which must be annotated."""
    ref = 'refs/tags/' + version(tag)
    lines = run('git', 'ls-remote', remote, ref, ref + '^{}', capture_output=True, text=True).stdout.splitlines()
    refs = {r: sha for sha, r in (line.split('\t') for line in lines)}
    require(ref in refs, 'remote tag missing')
    require(ref + '^{}' in refs, 'lightweight tag: a release needs an annotated, signed tag')
    obj, commit = refs[ref], refs[ref + '^{}']
    require(SHA.fullmatch(obj) and SHA.fullmatch(commit), 'invalid remote tag object')
    return obj, commit


def api(path):
    """GET from the GitHub REST API through gh (GH_TOKEN, read-only)."""
    return load_json(io.StringIO(run('gh', 'api', path, capture_output=True, text=True).stdout))


def releases(repo, tag):
    """The releases and drafts for this tag, from the whole release list
    (drafts are listed with push access). A page that fails makes gh api fail,
    so an incomplete list raises; it is never taken as absence."""
    pages = load_json(io.StringIO(run('gh', 'api', '--paginate', '--slurp', f'repos/{repo}/releases?per_page=100',
                                      stdout=subprocess.PIPE, text=True).stdout))
    require(isinstance(pages, list) and pages and all(isinstance(page, list) for page in pages), 'unexpected release list')
    rows = [row for page in pages for row in page]
    require(all(isinstance(row, dict) and type(row.get('id')) is int and isinstance(row.get('tag_name'), str) and
                type(row.get('draft')) is bool and type(row.get('prerelease')) is bool and isinstance(row.get('html_url'), str)
                for row in rows), 'unexpected release list')
    require(len({row['id'] for row in rows}) == len(rows), 'a release listed twice: the list changed while it was read')
    return [row for row in rows if row['tag_name'] == tag]


def signers(text):
    """Proposal: the release signers are the current maintainers of MAINTAINERS.md."""
    head = '\n## Current maintainers\n'
    require(head in text, 'MAINTAINERS.md has no "Current maintainers" section')
    section = text.split(head, 1)[1].split('\n## ', 1)[0]
    logins = re.findall(rf'^- .*\(\[@({LOGIN})\]\(https://github\.com/\1\)\)', section, re.M)
    require(logins and len(logins) == len(set(logins)), 'no or duplicate release signers in MAINTAINERS.md')
    return logins


def signing_keys(login):
    """The public signing keys in the signer's GitHub profile (PR #45)."""
    require(re.fullmatch(LOGIN, login), 'invalid login')
    rows = api(f'users/{login}/gpg_keys?per_page=100'), api(f'users/{login}/ssh_signing_keys?per_page=100')
    require(all(isinstance(r, list) and all(isinstance(k, dict) for k in r) for r in rows), 'unexpected key list')
    gpg = [k['raw_key'] for k in rows[0] if isinstance(k.get('raw_key'), str) and k.get('revoked') is False]
    ssh = [k.get('key') for k in rows[1]]
    require(all(isinstance(key, str) and SSH_KEY.fullmatch(key) for key in ssh), f'unexpected SSH signing key format for {login}')
    return gpg, ssh


def verifies(obj, login, gpg, ssh):
    """git verify-tag with only this signer's keys: a scratch GnuPG home and an
    SSH allowed-signers file. GnuPG reports a revoked or expired key as failure."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp, 'gnupg')
        home.mkdir(mode=0o700)
        env = {**os.environ, 'GNUPGHOME': str(home)}
        allowed = Path(tmp, 'allowed_signers')
        allowed.write_text(''.join(f'{login} namespaces="git" {key}\n' for key in ssh))
        try:
            for key in gpg:
                # A key gpg cannot read just cannot verify; the result decides.
                run('gpg', '--batch', '--quiet', '--import', input=key, text=True, env=env, check=False, capture_output=True)
            r = run('git', '-c', 'gpg.program=gpg', '-c', 'gpg.ssh.program=ssh-keygen', '-c', f'gpg.ssh.allowedSignersFile={allowed}',
                    'verify-tag', '--raw', obj, env=env, check=False, capture_output=True)
            return r.returncode == 0
        finally:
            if gpg:
                run('gpgconf', '--kill', 'all', env=env, check=False, capture_output=True)
                run('gpgconf', '--remove-socketdir', env=env, check=False, capture_output=True)


def signer(obj, logins):
    """Authorization, separate from validity: the release signer whose own keys verify the tag."""
    found = [login for login in logins if verifies(obj, login, *signing_keys(login))]
    require(found, 'the tag signature does not verify with the keys of any release signer')
    require(len(found) == 1, f'the tag verifies with the keys of several release signers: {found}')
    return found[0]


def tag_header(obj):
    raw = run('git', 'cat-file', 'tag', obj, capture_output=True).stdout
    fields = {}
    for line in raw.split(b'\n\n', 1)[0].decode().splitlines():
        key, _, value = line.partition(' ')
        require(key not in fields, 'duplicate tag header')
        fields[key] = value
    return fields


def check_tag(repo, tag, commit, remote='origin'):
    """Release gate: an annotated tag object that names this tag and a commit
    on main, signed with a key GitHub verifies (validity) and with the GitHub
    key of a release signer (authorization). Returns the pinned tag object and
    signer. main, the signers and their keys are those of now: publish runs it
    again."""
    obj, peeled = remote_tag(tag, remote)
    require(peeled == commit, 'tag does not point to built commit')
    run('git', 'fetch', '-q', '--no-tags', remote, f'+refs/tags/{tag}:refs/sgl-release/tag', f'+refs/heads/main:refs/remotes/{remote}/main')
    fetched = run('git', 'rev-parse', '--verify', 'refs/sgl-release/tag', capture_output=True, text=True).stdout.strip()
    require(fetched == obj, 'tag changed while it was being checked')
    # On main now, not only when prepare ran: main may be rewritten meanwhile.
    on_main = run('git', 'merge-base', '--is-ancestor', commit, f'refs/remotes/{remote}/main', check=False)
    require(on_main.returncode == 0, 'the commit is not on main')
    head = tag_header(obj)
    require((head.get('object'), head.get('type'), head.get('tag')) == (commit, 'commit', tag), 'the tag object names another tag or object')
    gh = api(f'repos/{repo}/git/tags/{obj}')
    target, check = gh.get('object') or {}, gh.get('verification') or {}
    require((gh.get('sha'), gh.get('tag'), target.get('sha'), target.get('type')) == (obj, tag, commit, 'commit'), 'GitHub reports another tag object')
    require(check.get('verified') is True and check.get('reason') == 'valid', f'GitHub does not verify the tag signature: {check.get("reason")}')
    text = run('git', 'show', f'refs/remotes/{remote}/main:MAINTAINERS.md', capture_output=True, text=True).stdout
    who = signer(obj, signers(text))
    require(remote_tag(tag, remote) == (obj, commit), 'tag changed while it was being checked')
    return obj, who


def verify_remote(expected, remote_assets):
    remote = {a['name']: (a['size'], a['digest'], a['state']) for a in remote_assets}
    require(len(remote) == len(remote_assets) and remote == expected, 'remote asset names/sizes/digests/states differ')


def publish(repo, tag, commit, tag_object, dist):
    require(repo == 'space-grade-linux/meta-sgl', 'publication restricted to upstream')
    require(os.environ.get('GITHUB_EVENT_NAME') == 'push' and os.environ.get('GITHUB_REF') == 'refs/tags/' + version(tag), 'publication requires tag event')
    # The whole tag check again, after the release environment approval and
    # before the draft loses UNVERIFIED: signers and keys may change meanwhile.
    require(check_tag(repo, tag, commit)[0] == tag_object, 'tag changed before upload')
    dist = Path(dist).resolve()
    files = [regular(p) for p in sorted(dist.iterdir())]
    require(files, 'no assets')
    expected = {p.name: (p.stat().st_size, 'sha256:' + digest(p), 'uploaded') for p in files}
    # GitHub accepts several drafts for one tag; a leftover draft must be
    # inspected and removed by a maintainer first. The whole list decides:
    # gh release view can answer "release not found" when a lookup fails
    # (cli/cli#15101).
    require(not releases(repo, tag), 'a release or draft already exists for this tag')
    # No --clobber, no overwrite of a previous draft/release. On failure it
    # remains explicitly UNVERIFIED, requiring maintainer recovery.
    url = run('gh', 'release', 'create', tag, '--repo', repo, '--verify-tag', '--draft', *(['--prerelease'] if prerelease(tag) else []), '--title', f'UNVERIFIED: {tag} (do not publish)', '--notes', f'Built commit: {commit}\nVerify assets before publishing.', *map(str, files), stdout=subprocess.PIPE, text=True).stdout.strip()
    # The draft gh created and uploaded to, by the html_url it printed: the
    # only release for the tag. Another one, made meanwhile, stops here.
    found = releases(repo, tag)
    require(len(found) == 1 and found[0]['html_url'] == url and found[0]['draft'] is True and
            found[0]['prerelease'] is prerelease(tag), 'not the draft this run created')
    release_id = found[0]['id']
    endpoint = f'repos/{repo}/releases/{release_id}/assets?per_page=100'
    pages = json.loads(run('gh', 'api', '--paginate', '--slurp', endpoint, capture_output=True, text=True).stdout)
    verify_remote(expected, [asset for page in pages for asset in page])
    require(check_tag(repo, tag, commit)[0] == tag_object, 'tag changed during upload')
    # The verified draft by its ID: gh finds a draft by tag name, and several
    # drafts can share one.
    run('gh', 'api', '-X', 'PATCH', f'repos/{repo}/releases/{release_id}', '-f', f'name={tag}', stdout=subprocess.DEVNULL)
    # Leave the verified release as a draft. Human authorization is required.


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('plan'); q.add_argument('root', type=Path)
    q = sub.add_parser('version'); q.add_argument('tag')
    q = sub.add_parser('check-tag'); q.add_argument('repo'); q.add_argument('tag'); q.add_argument('commit')
    for cmd in ('bundle', 'assemble'):
        q = sub.add_parser(cmd)
        if cmd == 'bundle':
            q.add_argument('target'); q.add_argument('deploy', type=Path)
            q.add_argument('--oe-lib', type=Path, help='OE-Core meta/lib of the build, for SPDX 3')
            q.add_argument('--kas-lock', type=Path, required=True, help='kas dump --lock of the build')
        else:
            q.add_argument('root', type=Path); q.add_argument('downloaded', type=Path)
        q.add_argument('out', type=Path); q.add_argument('tag'); q.add_argument('commit'); q.add_argument('run_id'); q.add_argument('attempt')
    q = sub.add_parser('publish'); q.add_argument('repo'); q.add_argument('tag'); q.add_argument('commit'); q.add_argument('tag_object')
    q.add_argument('dist', type=Path)
    a = p.parse_args()
    try:
        if a.command == 'version':
            print(version(a.tag))
        elif a.command == 'check-tag':
            obj, who = check_tag(a.repo, a.tag, a.commit)
            print(f'release tag {a.tag} ({obj}) signed by release signer {who}', file=sys.stderr)
            print(f'tag_object={obj}\nsigner={who}')
        elif a.command == 'publish':
            publish(a.repo, a.tag, a.commit, a.tag_object, a.dist)
        else:
            registry = catalog()
            if a.command == 'plan':
                print(json.dumps(plan(a.root, registry), separators=(',', ':')))
            else:
                version(a.tag)
                build_id = identity(a.commit, a.run_id, a.attempt)
                if a.command == 'bundle':
                    bundle(registry[a.target], a.deploy, a.out, a.tag, build_id, a.kas_lock, a.oe_lib)
                else:
                    assemble(registry, plan(a.root, registry), a.downloaded, a.out, a.tag, build_id)
    except (ValueError, KeyError, TypeError, OSError, RecursionError, tarfile.TarError, subprocess.SubprocessError) as e:
        print(f'release: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
