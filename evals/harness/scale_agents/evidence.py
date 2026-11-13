"""Source preservation, infrastructure inventory, and verifiable read evidence."""

from __future__ import annotations

import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ipaddress
import subprocess
from datetime import datetime, timezone
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler


EXCLUDED_DIRS = {'.git', 'node_modules', '.venv', 'venv', '__pycache__', '.next',
                 'dist', 'build', '.terraform', '.scale-plan', 'system-design-from-code-workspace'}
SECRET_NAMES = {'auth.json', 'credentials.json', 'admin-credentials.json', 'service-account.json'}
INFRA_NAMES = {'dockerfile', 'procfile', 'makefile', 'firebase.json', '.firebaserc',
               'firestore.rules', 'firestore.indexes.json', 'storage.rules', 'vercel.json',
               'netlify.toml', 'fly.toml', 'render.yaml', 'serverless.yml', 'serverless.yaml',
               'pulumi.yaml', 'cloudbuild.yaml', 'gunicorn.conf.py', 'nginx.conf',
               'chart.yaml', 'values.yaml', 'kustomization.yaml', 'compose.yaml', 'cdk.json',
               'template.yaml', 'template.yml', 'samconfig.toml', '.gitlab-ci.yml', 'amplify.yml',
               'compose.yml', 'docker-compose.yml', 'docker-compose.yaml'}
INFRA_DIRS = {'infra', 'infrastructure', 'terraform', 'k8s', 'kubernetes', 'helm', 'charts',
              'deploy', 'deployment', 'migrations', 'policies', '.github', '.circleci', 'ansible'}


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text())


def git(root, *args):
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, timeout=20)
    return result.stdout if result.returncode == 0 else None


def excluded(path):
    parts = Path(path).parts
    name = Path(path).name.lower()
    if any(p in EXCLUDED_DIRS for p in parts):
        return 'generated, dependencies, VCS, or prior analysis'
    if any(p in {'.claude', '.agents', '.opencode', '.codex'} for p in parts):
        return 'agent instructions/configuration isolated from analysis source'
    if 'adminsdk' in name or 'service-account' in name or 'serviceaccount' in name:
        return 'credential file'
    if name in SECRET_NAMES or (name.startswith('.env') and not name.endswith(('.example', '.sample', '.template'))):
        return 'credential/environment data'
    if name.endswith(('.pem', '.key', '.p12', '.pfx', '.tfstate', '.tfstate.backup', '.log', '.sqlite', '.db')):
        return 'secret, state, log, or application data'
    return None


def source_paths(root, use_git=True):
    """Git inventory includes dirty tracked and nonignored untracked source.

    Frozen snapshot copies use ``use_git=False``: they may sit inside an
    unrelated, ignoring checkout whose rules must not hide snapshot files.
    """
    tracked = git(root, 'ls-files', '-z', '--cached', '--others', '--exclude-standard') if use_git else None
    if tracked is not None:
        return sorted(set(p for p in tracked.decode().split('\0') if p))
    result = []
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
        for name in files:
            result.append((Path(directory) / name).relative_to(root).as_posix())
        for name in dirs:
            link = Path(directory) / name
            if link.is_symlink():
                result.append(link.relative_to(root).as_posix())
    return sorted(set(result))


def manifest(root, use_git=True):
    root = Path(root).resolve()
    entries, exclusions = [], []
    for rel in source_paths(root, use_git):
        path = root / rel
        if Path(rel).is_absolute() or '..' in Path(rel).parts:
            raise ValueError(f'unsafe source path: {rel}')
        if not path.resolve().is_relative_to(root):
            raise ValueError(f'symlink escapes source root: {rel}')
        reason = excluded(rel)
        if reason:
            exclusions.append({'path': rel, 'reason': reason})
            continue
        if path.is_symlink():
            raise ValueError(f'symlink requires explicit source materialization: {rel}')
        if not path.is_file():
            exclusions.append({'path': rel, 'reason': 'deleted or not a regular file'})
            continue
        data = path.read_bytes()
        entries.append({'path': rel, 'sha256': digest(data), 'bytes': len(data)})
    head = git(root, 'rev-parse', 'HEAD') if use_git else None
    status = git(root, 'status', '--porcelain=v1', '-z', '--untracked-files=all', '--', '.') if use_git else None
    return {'schema_version': 1, 'source_root': str(root), 'captured_at': now(),
            'git_head': head.decode().strip() if head else None,
            'git_status_sha256': digest(status) if status is not None else None,
            'source_sha256': digest(json.dumps(entries, sort_keys=True).encode()),
            'files': entries, 'exclusions': exclusions}


def snapshot(root, destination):
    destination = Path(destination).resolve()
    root = Path(root).resolve()
    if destination == root or root.is_relative_to(destination):
        raise ValueError('snapshot destination cannot contain original source')
    if destination.exists():
        raise ValueError(f'snapshot destination already exists: {destination}')
    before = manifest(root)
    destination.mkdir(parents=True)
    for entry in before['files']:
        src, target = root / entry['path'], destination / entry['path']
        target.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        if digest(data) != entry['sha256']:
            raise ValueError(f'source changed during snapshot: {entry["path"]}')
        target.write_bytes(data)
    after = manifest(root)
    if before['source_sha256'] != after['source_sha256'] or before['git_status_sha256'] != after['git_status_sha256']:
        raise ValueError('source changed during snapshot')
    return before


def module_sources(text):
    """``source`` matches inside module blocks; provider sources are not modules."""
    for block in re.finditer(r'\bmodule\s+"[^"]*"\s*\{', text):
        depth, end = 1, block.end()
        while end < len(text) and depth:
            depth += {'{': 1, '}': -1}.get(text[end], 0)
            end += 1
        pattern = re.compile(r'\bsource\s*=\s*["\']([^"\']+)["\']')
        match = pattern.search(text, block.end(), end)
        if match:
            yield match


def infrastructure_inventory(root, source=None, use_git=True):
    root = Path(root).resolve()
    source = source or manifest(root, use_git)
    files, refs, unknowns = [], [], []
    for entry in source['files']:
        rel = entry['path']
        p = Path(rel)
        text = (root / rel).read_text(errors='replace')
        name = p.name.lower()
        signals = []
        if name in INFRA_NAMES or name.startswith(('dockerfile.', 'docker-compose.', 'compose.')):
            signals.append('infrastructure filename')
        if p.suffix.lower() in {'.tf', '.tfvars', '.bicep', '.cfn'} or any(x.lower() in INFRA_DIRS for x in p.parts):
            signals.append('infrastructure path/type')
        if re.search(r'(timeoutSeconds|maxInstances|minInstances|new\s+(?:cdk\.)?Stack|aws_cdk|pulumi\.|max_connections|pool_size|connectionLimit)', text):
            signals.append('embedded infrastructure/runtime setting')
        if p.suffix.lower() in {'.yaml', '.yml', '.json'} and re.search(r'(apiVersion:|AWSTemplateFormatVersion|AWS::|"rewrites"|"hosting"|^services:)', text, re.M):
            signals.append('infrastructure content')
        if not signals:
            continue
        classification = 'example/test' if any(x in {'tests', 'test', 'fixtures', 'examples', 'example'} for x in p.parts) else 'configured_intent'
        envs = [x for x in p.parts if x.lower() in {'prod', 'production', 'staging', 'dev', 'development', 'test'}]
        lines = len(text.splitlines())
        files.append({**entry, 'line_count': lines, 'classification': classification,
                      'environment': envs or ['unresolved'], 'discovery_signals': signals,
                      'read_status': 'unread', 'ranges': [], 'references': []})
        for match in module_sources(text):
            target = match.group(1)
            line = text[:match.start()].count('\n') + 1
            kind = 'local' if target.startswith(('./', '../')) else 'external'
            resolved = (root / rel).parent.joinpath(target).resolve() if kind == 'local' else None
            accessible = bool(resolved and resolved.is_relative_to(root) and resolved.exists())
            ref = {'from': rel, 'line': line, 'target': target, 'kind': kind,
                   'resolved_path': str(resolved.relative_to(root)) if accessible else None,
                   'status': 'local_present' if accessible else 'unresolved'}
            refs.append(ref)
            files[-1]['references'].append(ref)
        for match in re.finditer(r'(?:\$\{(?:var\.)?([A-Z][A-Z0-9_]*|var\.[a-z_]+)\}|process\.env\.([A-Z][A-Z0-9_]*))', text):
            unknowns.append({'path': rel, 'line': text[:match.start()].count('\n') + 1,
                             'input': match.group(1) or match.group(2), 'status': 'unresolved'})
    return {'schema_version': 1, 'source_sha256': source['source_sha256'], 'files': files,
            'references': refs, 'unresolved_inputs': unknowns,
            'status': 'partial' if files else 'absent', 'deployed_state': 'unverified',
            'boundary': 'included repository source; excluded paths recorded in source manifest'}


def read_source(root, relative, start=1, end=None):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or Path(relative).is_absolute() or excluded(relative):
        raise ValueError(f'read outside included source: {relative}')
    data = path.read_bytes()
    lines = data.decode('utf-8').splitlines(keepends=True)
    end = len(lines) if end is None else end
    if isinstance(start, bool) or not isinstance(start, int) or start < 1 or not isinstance(end, int) or end < 0 or end > len(lines) or (end and start > end):
        raise ValueError('invalid source line range')
    content = ''.join(lines[start - 1:end])
    receipt = {'schema_version': 1, 'path': Path(relative).as_posix(), 'sha256': digest(data),
               'start': start, 'end': end, 'total_lines': len(lines), 'truncated': False,
               'content_sha256': digest(content.encode()), 'kind': 'tool_source_read'}
    return {'receipt': receipt, 'content': content}


def coverage(inventory, delivered_reads, root):
    """Only retained source-read content matching the frozen file proves ranges."""
    result = json.loads(json.dumps(inventory))
    for entry in result['files']:
        covered = set()
        observed = False
        for observation in delivered_reads:
            if not isinstance(observation, dict) or not isinstance(observation.get('receipt'), dict):
                continue
            receipt = observation['receipt']
            if receipt.get('path') != entry['path'] or receipt.get('sha256') != entry['sha256'] or receipt.get('truncated') is not False:
                continue
            try:
                expected = read_source(root, entry['path'], receipt['start'], receipt['end'])
            except (KeyError, ValueError, OSError):
                continue
            if expected['receipt'] != receipt or expected['content'] != observation.get('content'):
                continue
            if not observation.get('event_ref') and receipt.get('kind') == 'tool_source_read':
                # Artifact alone proves coordinator read, not worker tool delivery.
                continue
            observed = True
            covered.update(range(receipt['start'], receipt['end'] + 1))
        all_lines = set(range(1, entry['line_count'] + 1))
        entry['read_status'] = 'complete' if observed and covered >= all_lines else ('partial' if covered else 'unverified')
        entry['ranges'] = sorted(covered)
    unresolved = [r for r in result['references'] if r['status'] == 'unresolved'] + result['unresolved_inputs']
    result['status'] = ('absent' if not result['files'] else
                        'complete' if all(e['read_status'] == 'complete' for e in result['files']) and not unresolved else 'partial')
    result['complete_files'] = sum(e['read_status'] == 'complete' for e in result['files'])
    result['total_files'] = len(result['files'])
    return result


def source_packet(root, source, max_bytes=100_000):
    """Deterministic packet delivery is not falsely labeled native tool reading."""
    parts, total, omitted = [], 0, []
    for entry in source['files']:
        data = (Path(root) / entry['path']).read_bytes()
        try:
            content = data.decode('utf-8')
        except UnicodeDecodeError:
            omitted.append(entry['path'])
            continue
        if total + len(data) > max_bytes:
            omitted.append(entry['path'])
            continue
        parts.append({'path': entry['path'], 'sha256': entry['sha256'], 'content': content})
        total += len(data)
    return {'source_sha256': source['source_sha256'], 'files': parts, 'omitted': omitted,
            'delivery': 'prompt_packet', 'native_read_coverage': 'unverified'}


def extract_json(text):
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{', text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError('agent response contains no JSON object')


def _amounts(text):
    return {float(m.replace(',', '')) for m in re.findall(r'\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)', text or '')}


LEGACY_PRICE_KEYS = {'capture_path': 'page_path', 'capture_sha256': 'page_sha256', 'capture_bytes': 'page_bytes'}


def normalise_price_keys(record):
    """Copy of a price entry or page record with legacy ``capture_*`` keys renamed to ``page_*``.

    Campaigns before the rename stored ``capture_path``/``capture_sha256``; both spellings are
    accepted so old campaigns still rebuild. An explicit ``page_*`` value wins over a legacy one.
    """
    if not isinstance(record, dict):
        return record
    result = {k: v for k, v in record.items() if k not in LEGACY_PRICE_KEYS}
    for old, new in LEGACY_PRICE_KEYS.items():
        if old in record and new not in record:
            result[new] = record[old]
    return result


def price_coverage(prices, campaign_start, evidence_root, capture_index=None):
    """Verify each entry against a fetched page; with ``capture_index`` (the coordinator's
    page records) the entry must also name that page's URL and quote its stated price."""
    entries = prices.get('entries', []) if isinstance(prices, dict) else []
    index = [normalise_price_keys(r) for r in (capture_index or []) if isinstance(r, dict)]
    records = {r.get('page_path'): r for r in index}
    checked = []
    for price in entries:
        if not isinstance(price, dict):
            continue
        price = normalise_price_keys(price)
        errors = []
        synthetic = price.get('status') == 'synthetic'
        for key in ('source_url', 'fetched_at', 'region', 'sku', 'unit', 'currency'):
            if not price.get(key):
                errors.append(f'missing {key}')
        try:
            fetched = datetime.fromisoformat(price.get('fetched_at', '').replace('Z', '+00:00'))
            cutoff = datetime.fromisoformat(campaign_start.replace('Z', '+00:00'))
            if fetched < cutoff or fetched > datetime.now(timezone.utc):
                errors.append('price not fetched during this campaign')
        except (ValueError, TypeError):
            errors.append('invalid fetch time')
        page = price.get('page_path')
        try:
            path = (Path(evidence_root) / page).resolve()
            if not path.is_relative_to(Path(evidence_root).resolve()):
                raise ValueError('page outside evidence root')
            data = path.read_bytes()
            if digest(data) != price.get('page_sha256'):
                errors.append('page hash mismatch')
            quote = price.get('price_excerpt', '')
            if not quote or (quote.encode() not in data and quote not in capture_text(data)):
                errors.append('price excerpt absent from page')
        except (OSError, TypeError, ValueError):
            errors.append('missing fetched pricing page')
        if capture_index is not None:
            record = records.get(page)
            if record is None:
                errors.append('page is not a coordinator page record')
            elif record.get('source_url') != price.get('source_url'):
                errors.append('source_url differs from the fetched page')
            unit_price = price.get('unit_price')
            if isinstance(unit_price, bool) or not isinstance(unit_price, (int, float)) or unit_price < 0:
                errors.append('unit_price must be a nonnegative number')
            elif not any(abs(unit_price - amount) <= 1e-12 + abs(amount) * 1e-9
                         for amount in _amounts(price.get('price_excerpt', ''))):
                errors.append('unit_price does not appear in the quoted excerpt')
        checked.append({**price, 'verified_live': not errors and not synthetic,
                        'evidence_errors': errors, 'status': 'synthetic' if synthetic else ('verified_live' if not errors else 'unverified')})
    return {'entries': checked, 'status': 'complete' if checked and all(p['verified_live'] for p in checked) else 'partial'}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('pricing redirect requires explicit public URL')


def capture_text(data):
    """Visible text of a captured page: tags removed, entities decoded, spaces collapsed."""
    text = data.decode('utf-8', errors='replace')
    text = re.sub(r'(?is)<(script|style)\b.*?</\1>', ' ', text)
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', text))).strip()


def fetch_price(spec, directory, max_bytes=10_000_000):
    """Capture supplied public HTTPS pricing evidence, never infer a price.

    ``excerpt_patterns`` (regexes) select verbatim excerpts of the page's
    visible text; an excerpt is evidence for a later price, not a parsed price.
    """
    directory = Path(directory)
    parsed = urlparse(spec.get('source_url', ''))
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('pricing source must be a public HTTPS URL without credentials')
    addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError('pricing source resolved to a nonpublic address')
    request = Request(spec['source_url'], headers={'User-Agent': 'system-design-from-code/1.0'})
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        data = response.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(f'pricing capture exceeds {max_bytes} bytes; use a scoped pricing endpoint')
    directory.mkdir(parents=True, exist_ok=True)
    key = digest(spec['source_url'].encode())[:16]
    capture = directory / f'{key}.source'
    capture.write_bytes(data)
    text = capture_text(data)
    excerpts, missing = [], []
    for pattern in spec.get('excerpt_patterns', []):
        match = re.search(pattern, text)
        (excerpts.append(match.group(0)) if match else missing.append(pattern))
    record = {**spec, 'fetched_at': now(), 'page_path': capture.name,
              'page_sha256': digest(data), 'page_bytes': len(data),
              'excerpts': excerpts, 'missing_patterns': missing,
              'status': 'fetched' if not missing else 'fetched_partial'}
    write_json(directory / f'{key}.json', record)
    return record
