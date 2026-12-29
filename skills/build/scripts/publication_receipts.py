"""Validate captured MCP results and record a resumable publication without model copying.

No network or Atlan Trident writes. New runs still discover live definitions and reconcile them.
"""
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat

import context_contracts
import progress
from project import Project
from retrieval import releases

MAX_BYTES = 256 * 1024
MAX_FILES_PER_SEGMENT = 128
READ_BATCH_SIZE = 8
# The runner shares about 80 KB across the batch. Leave room for its envelope and
# estimate from the checked bodies, which the native response quotes as JSON text.
READ_BATCH_BYTES = 64 * 1024
READ_REPLY_OVERHEAD = 2048


def read(path):
    path = Path(path).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)) or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError('Result files must be bounded ordinary files inside this run.')
    # Windows lacks both flags; the symlink and regular-file checks still hold there.
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
                 | getattr(os, 'O_BINARY', 0))
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('Result is not an ordinary file.')
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('Result exceeds the size limit.')
    return data


def documents(directory):
    segments = sorted(islice(directory.glob('part-*'), 257))
    if len(segments) > 256:
        raise ValueError('Too many result segments.')
    for segment in segments:
        if (not re.fullmatch(r'part-[0-9a-f]{2}', segment.name)
                or segment.is_symlink() or not segment.is_dir()):
            raise ValueError('Invalid result segment.')
    for segment in segments:
        paths = sorted(islice(segment.glob('*.json'), MAX_FILES_PER_SEGMENT + 1))
        if len(paths) > MAX_FILES_PER_SEGMENT:
            raise ValueError('Too many files in a result segment.')
        for path in paths:
            data = read(path)
            digest = hashlib.sha256(data).hexdigest()
            if path.name != digest + '.json' or segment.name != 'part-' + digest[:2]:
                raise ValueError('A result is incomplete or changed; read it back again, without repeating writes.')
            value = json.loads(data)
            if (set(value) != {'format', 'request', 'response'} or value['format'] != 1
                    or not isinstance(value['request'], dict) or not isinstance(value['response'], dict)):
                raise ValueError('Unsupported result format.')
            yield value


def readback_batches(calls, estimates=None):
    estimates = estimates or {}
    batches, pending, size = [], [], 0
    for call in calls:
        args = call['arguments']
        estimated = estimates.get(args.get('artifact_id'), READ_REPLY_OVERHEAD)
        if pending and (len(pending) == READ_BATCH_SIZE or size + estimated > READ_BATCH_BYTES):
            batches.append({'calls': pending})
            pending, size = [], 0
        pending.append({'name': call['name'], 'arguments': args})
        size += estimated
    if pending:
        batches.append({'calls': pending})
    return batches


def slot_matches(kind, item, artifact):
    """Match the artifact handle and any identity fields returned with it."""
    if not isinstance(artifact, dict) or not isinstance(artifact.get('id'), str):
        return False
    expected = {'kind': kind, **item}
    return (artifact['id'].startswith(kind + '_') and artifact.get('name') == item.get('name')
            and all(artifact[k] == v for k, v in expected.items() if k in artifact))


def assemble(run_dir, record_dir, workspace, finalize=False):
    run = Path(run_dir).absolute()
    directory = Path(record_dir).absolute()
    if not directory.is_relative_to(run) or any(p.is_symlink() for p in (directory, *directory.parents)):
        raise ValueError('Select recorded results inside the existing run, without symbolic links.')
    project = Project(run)
    context = project.context
    manifest = json.loads(read(context / 'publish-batches' / f'plan-{directory.name}.json'))
    if manifest['workspace_id'] != workspace or str(directory) != manifest['record_dir']:
        raise ValueError('The recorded results do not belong to this plan and workspace.')
    unsent = [i for i in range(len(manifest['calls'])) if not (directory / f'dispatch-{i}.pending').is_file()]
    skipped = {(manifest['calls'][i]['arguments']['kind'], source) for i in unsent
               for source in manifest['calls'][i]['source_ids']}
    plan = json.loads((context / 'plan.json').read_text(encoding='utf-8'))
    bodies = {lane: json.loads((context / (lane + '.json')).read_text(encoding='utf-8'))
              for lane in ('metrics', 'queries', 'links')}
    context_contracts.check_publication_holds(context, bodies['metrics'], bodies['queries'], bodies['links'])
    expected = {}
    for lane, kind in (('metrics', 'metric'), ('queries', 'sql_query')):
        by_source = {b['source_id']: b for b in bodies[lane]}
        for item in plan[lane]:
            if item['ok']:
                body = by_source[item['source_id']]
                expected[(kind, body['source_id'])] = (body, item.get('match_id'))
    artifacts, heads, creates, edge_reads = {}, {}, {}, {}
    failures, uncertain, recovered, inventory = {}, {}, {}, []
    for entry in documents(directory):
        request, response = entry['request'], entry['response']
        name, args = request.get('name'), request.get('arguments', {})
        if name == 'registry__create_artifacts':
            slots = response.get('items')
            items = args.get('items', [])
            if not isinstance(slots, list):
                raise ValueError('An incomplete bulk response requires live reconciliation.')
            indices = set()
            for slot in slots:
                index = slot.get('index')
                if type(index) is not int or not 0 <= index < len(items) or index in indices:
                    raise ValueError('Invalid bulk result index.')
                indices.add(index)
                sent = items[index]
                key = (args['kind'], sent.get('source_id'))
                if (key not in expected or key in skipped or sent.get('workspace_id') != workspace
                        or sent.get('name') != expected[key][0].get('name')):
                    raise ValueError('A create result is outside the dispatched plan.')
                if slot.get('ok') is False:
                    code = slot.get('code') or 'unknown'
                    error = slot.get('error') or code
                    target = uncertain if code in {'unknown', 'internal', 'timeout', 'unavailable'} else failures
                    failure = {'code': code, 'error': error}
                    if key in target and target[key] != failure:
                        raise ValueError('Conflicting create outcomes require reconciliation.')
                    target[key] = failure
                if slot.get('ok') is True:
                    actual = slot.get('artifact')
                    if not slot_matches(args['kind'], sent, actual):
                        raise ValueError('A create result differs from its request.')
                    # A slot is the artifact's handle, so its kind, source and workspace are the
                    # request's: slot_matches held any the slot carries to them.
                    key = (args['kind'], sent.get('source_id'))
                    if key in expected and sent.get('workspace_id') == workspace:
                        if key in creates and creates[key] != actual['id']:
                            raise ValueError('Conflicting create identities; reconcile live state.')
                        creates[key] = actual['id']
        elif name == 'registry__list_artifacts':
            inventory.append((args, response['items']))
        elif name == 'registry__get_artifact':
            key = (response.get('kind'), response.get('source_id'))
            if key not in expected or key in skipped:
                continue
            body, match = expected[key]
            if (response.get('id') != args.get('artifact_id') or response.get('workspace_id') != workspace
                    or match and response['id'] != match
                    or any(response.get(k) != body.get(k) for k in ('name', 'display_name', 'description'))
                    or (response.get('metadata') or {}).get('definition') != body['definition']):
                continue
            if not (args.get('channel') or args.get('release_id')):
                heads[key] = response
                continue
            releases({'workspace_id': workspace, 'artifacts': [response]})
            release = response['release']
            if (args.get('channel') and release.get('channel') != args['channel']
                    or args.get('release_id') and release.get('release_id') != args['release_id']):
                continue
            if key in artifacts:
                old = artifacts[key]
                if old['id'] != response['id'] or old['release']['release_id'] != release['release_id']:
                    raise ValueError('Conflicting released revisions; reconcile before resuming.')
            artifacts[key] = response
        elif name == 'registry__get_related_artifacts':
            if not isinstance(response.get('outgoing'), list) or not isinstance(response.get('incoming'), list):
                raise ValueError('Incomplete relationship result.')
            edge_reads.setdefault(args['artifact_id'], []).append(response)
        else:
            raise ValueError('Unsupported publication result.')
    expected_names = {(key[0], entry['name']): key for key, (entry, _) in expected.items()}
    attempted_lookups = set()
    for args, rows in inventory:
        key = expected_names.get((args.get('kind'), args.get('name')))
        if key is None or args.get('workspace_id') != workspace or args.get('limit') != 2:
            raise ValueError('An inventory result is outside the checked plan.')
        attempted_lookups.add(key)
        matching = [row['id'] for row in rows if row.get('name') == args['name']
                    and row.get('workspace_id') == workspace
                    and row.get('source_id') == key[1]
                    and row.get('id', '').startswith(key[0] + '_')]
        if len(matching) == 1:
            if key in recovered and recovered[key] != matching[0]:
                raise ValueError('Several artifact identities match a recovered item.')
            recovered[key] = matching[0]
    proven = {**heads, **artifacts}
    if set(failures) & (set(creates) | set(proven)):
        raise ValueError('Conflicting create outcomes require reconciliation.')
    for key, row in proven.items():
        ident = creates.get(key) or recovered.get(key)
        if ident and row['id'] != ident:
            raise ValueError('The artifact readback does not belong to the recorded create.')
    recorded = {**{key: row['id'] for key, row in proven.items()}, **creates}
    unreleased = {key for key, row in heads.items() if not row['is_released'] and key not in artifacts}
    missing = [body['name'] for key, (body, _) in expected.items() if key not in artifacts
               and key not in failures and key not in unreleased]
    by_name = {(row['kind'], row['name']): row['id'] for row in proven.values()}
    missing_links, held_links, link_writes = [], [], []
    for link in plan['links']:
        if not link['ok']:
            continue
        source_name = (link['from']['kind'], link['from']['name'])
        target_name = (link['to']['kind'], link['to']['name'])
        source = by_name.get(source_name)
        target = by_name.get(target_name)
        edge_key = {'from': link['from'], 'to': link['to'], 'rel_type': link['rel_type']}
        if expected_names.get(source_name) in failures or expected_names.get(target_name) in failures:
            held_links.append({**edge_key, 'reason': 'An endpoint was held after a create refusal.'})
            continue
        def proves(snapshot):
            return any(e.get('rel_type') == link['rel_type'] and e.get('to', {}).get('id') == target
                       and all(e.get('attributes', {}).get(k) == v for k, v in link.get('attributes', {}).items())
                       for e in snapshot['outgoing'])
        snapshots = edge_reads.get(source, [])
        if not source or not target or not any(proves(s) for s in snapshots):
            if source and target and snapshots and link['rel_type'] in ('source_of', 'uses_metric'):
                if any(e.get('rel_type') == link['rel_type'] and e.get('to', {}).get('id') == target
                       for snapshot in snapshots for e in snapshot['outgoing']):
                    held_links.append({**edge_key, 'reason': 'An existing relationship has different attributes.'})
                    continue
                link_writes.append({'artifact_id': source, 'subject_id': target, 'rel_type': link['rel_type'],
                                    'attributes': link.get('attributes', {})})
            missing_links.append(edge_key)
    known = {key: (creates.get(key) or match or recovered.get(key))
             for key, (_, match) in expected.items() if key not in failures and key not in skipped}
    readbacks = [{'name': 'registry__get_artifact', 'arguments': {'artifact_id': ident, 'channel': 'latest'}}
                 for key, ident in known.items() if ident and key not in artifacts and key not in unreleased]
    link_reads = [{'name': 'registry__get_related_artifacts', 'arguments': {'artifact_id': source}}
                  for source in sorted({by_name.get((link['from']['kind'], link['from']['name']))
                                        for link in missing_links} - {None})]
    sources = {known.get(expected_names.get((link['from']['kind'], link['from']['name'])))
               for link in plan['links'] if link['ok']
               and expected_names.get((link['to']['kind'], link['to']['name'])) not in failures}
    early_edges = [{'name': 'registry__get_related_artifacts', 'arguments': {'artifact_id': ident}}
                   for ident in sorted(sources - {None}) if ident not in edge_reads]
    estimates = {ident: len(json.dumps(json.dumps(expected[key][0]))) + READ_REPLY_OVERHEAD
                 for key, ident in known.items() if ident}
    heads_needed = [{'name': 'registry__get_artifact', 'arguments': {'artifact_id': ident}}
                    for key, ident in known.items() if ident and key not in artifacts and key not in heads]
    lookups = [{'name': 'registry__list_artifacts', 'arguments': {
        'kind': key[0], 'name': body['name'], 'workspace_id': workspace, 'limit': 2,
        'select': ['items[].id', 'items[].name', 'items[].kind', 'items[].workspace_id', 'items[].source_id']}}
        for key, (body, match) in expected.items() if not match and key not in recorded
        and key not in failures and key not in attempted_lookups and key not in skipped]
    held = [{'kind': key[0], 'name': expected[key][0]['name'], **failure} for key, failure in failures.items()]
    outcomes = []
    for key, (body, match) in expected.items():
        item = {'kind': key[0], 'name': body['name']}
        if key in recorded:
            item.update(status='saved', id=recorded[key],
                        is_released=True if key in artifacts else False if key in unreleased else None)
        elif key in failures:
            item.update(status='refused', **failures[key])
        else:
            reason = ('Batch was not sent.' if key in skipped else
                      'The workspace has no confirmed matching definition.' if key in attempted_lookups else
                      'The revision has no confirmed readback.' if match else 'Trident did not confirm the save.')
            item.update(status='unknown', **uncertain.get(key, {'error': reason}))
        outcomes.append(item)
    status = 'pending'
    if not missing and not missing_links:
        status = 'partial' if held or held_links or unreleased else 'ready'
    result = {'status': status, 'captured_creates': len(creates), 'released_readbacks': len(artifacts),
              'unsent_batches': unsent, 'outcomes': outcomes, 'held': held, 'held_links': held_links,
              'unreleased': [body['name'] for key, (body, _) in expected.items() if key in unreleased],
              'missing_readbacks': missing, 'missing_links': missing_links,
              'readback_calls': readbacks, 'readback_batches': readback_batches(readbacks, estimates),
              'head_readback_batches': readback_batches(heads_needed, estimates),
              'verification_batches': readback_batches([*readbacks, *early_edges], estimates),
              'link_readback_calls': link_reads, 'link_readback_batches': readback_batches(link_reads),
              'lookup_calls': lookups, 'lookup_batches': readback_batches(lookups),
              'link_calls': [{'name': 'registry__relate_artifacts', 'arguments': {'links': link_writes[i:i + 100]}}
                             for i in range(0, len(link_writes), 100)]}
    if finalize:
        if status not in ('ready', 'partial'):
            raise ValueError('Publication is incomplete. Complete readbacks or reconcile; never replay writes.')
        if artifacts:
            payload = {'workspace_id': workspace, 'artifacts': list(artifacts.values())}
            project.write(run / 'captured-readbacks.json', payload)
            project.publication(payload)
        if status == 'partial':
            progress.update(project, 'publish', 'complete-with-held-items')
        project.write(context / 'published.json', [
            {'id': row['id'], 'kind': row['kind'], 'name': row['name'], 'source_id': row['source_id'],
             **({'release_id': row['release']['release_id'], 'version_id': row['release']['version_id']}
                if key in artifacts else {})}
            for key, row in proven.items()])
        result.update(recorded=True, artifacts=len(proven))
    return result
