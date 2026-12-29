"""Read prepared native MCP requests and capture tool results. No network or credentials."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

from context_contracts import Blocked, without_data
from publication_batches import INLINE_BYTES, checked_documents, encode, publication_identity, write_once
from publication_receipts import MAX_BYTES as RESULT_MAX_BYTES, assemble, read, slot_matches
from retrieval import releases

CREATE_SELECT = ['items[].index', 'items[].ok', 'items[].code', 'items[].error',
                 'items[].artifact.id', 'items[].artifact.name']
REFUSALS = {'conflict', 'invalid_arguments', 'forbidden', 'not_found', 'unknown_kind'}
PERMISSION_REFUSAL = 'You do not have permission to perform this action'

READS = {'registry__get_artifact', 'registry__get_related_artifacts', 'registry__list_artifacts'}


def manifest_data(path, run, workspace):
    if path.parent != run / 'context' / 'publish-batches':
        raise ValueError('Use the prepared manifest inside this run.')
    data = json.loads(read(path))
    if (data['workspace_id'] != workspace or path.name != f"plan-{data['plan_id']}.json"
            or Path(data['record_dir']) != run / 'publish-results' / data['plan_id']):
        raise ValueError('The manifest does not match this run and workspace.')
    current, _ = publication_identity(workspace_id=workspace, sources=data['sources'],
                                      documents=checked_documents(run / 'context'))
    if current != data['plan_id']:
        raise ValueError('The checked plan changed after approval.')
    return data


def batch_request(manifest_path, manifest, index):
    if type(index) is not int or not 0 <= index < len(manifest['calls']):
        raise ValueError('Choose a batch index from the prepared manifest.')
    batch = manifest['calls'][index]
    kind = batch['arguments']['kind']
    expected_name = f"{kind}-{batch['sha256']}.json"
    if kind not in ('metric', 'sql_query') or batch['items_file'] != expected_name:
        raise ValueError('The prepared batch file has an unexpected name.')
    path = manifest_path.parent / expected_name
    data = read(path)
    if hashlib.sha256(data).hexdigest() != batch['sha256']:
        raise ValueError('The prepared batch changed.')
    items = json.loads(data)['items']
    for item in items:
        without_data(kind, item)
    lane = 'metrics' if kind == 'metric' else 'queries'
    context = manifest_path.parent.parent
    plan = json.loads(read(context / 'plan.json'))
    approved = {row['source_id'] for row in plan[lane] if row['ok'] and row['action'] == 'create'}
    wanted = {row['source_id']: {**row, 'workspace_id': manifest['workspace_id']}
              for row in json.loads((context / f'{lane}.json').read_text(encoding='utf-8')) if row['source_id'] in approved}
    if (len(items) != batch['count'] or [i['source_id'] for i in items] != batch['source_ids']
            or any(i != wanted.get(i['source_id']) for i in items)):
        raise ValueError('The prepared call differs from the approved create items.')
    return {'name': 'registry__create_artifacts', 'arguments': {'kind': kind, 'items': items, 'select': CREATE_SELECT}}


def reserve(directory, index):
    # Reserve before exposing a write descriptor. A lost command result is uncertain too.
    try:
        (directory / f'dispatch-{index}.pending').touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        raise ValueError('This batch may have run. Reconcile its items and never replay it.') from None


def prepare_file(manifest_path, manifest, index):
    request = batch_request(manifest_path, manifest, index)
    upload_body = json.dumps({'items': request['arguments']['items']}, ensure_ascii=False).encode('utf-8')
    return {'file': str(manifest_path.parent / manifest['calls'][index]['items_file']),
            'workspace_id': manifest['workspace_id'], 'sha256': hashlib.sha256(upload_body).hexdigest()}


def claim(manifest_path, manifest, directory, index, *, inline=False, upload_key=None):
    request = batch_request(manifest_path, manifest, index)
    if inline:
        if upload_key or len(encode(request)) > INLINE_BYTES:
            raise ValueError('This batch is too large for an inline call. Use the checked file.')
    elif isinstance(upload_key, str) and upload_key:
        del request['arguments']['items']
        request['arguments']['items_upload_key'] = upload_key
    else:
        raise ValueError('Use the successful upload key or choose inline items.')
    reserve(directory, index)
    return request


def claim_group(manifest_path, manifest, directory, indices):
    if len(set(indices)) != len(indices):
        raise ValueError('Select each batch only once.')
    requests = [batch_request(manifest_path, manifest, index) for index in indices]
    if sum(len(encode(request)) for request in requests) > INLINE_BYTES:
        raise ValueError('Claim fewer batches at a time.')
    if any((directory / f'dispatch-{index}.pending').exists() for index in indices):
        raise ValueError('A selected batch may have run. Reconcile its items and never replay it.')
    for index in indices:
        reserve(directory, index)
    return {'requests': [{'index': index, **request} for index, request in zip(indices, requests)]}


def body(value, *, create=False):
    """Unwrap a native result. A transport failure cannot establish a registry outcome."""
    if isinstance(value, list):
        value = {'content': value}
    if not isinstance(value, dict):
        raise ValueError('The tool did not return a native result.')
    meta = value.get('_meta') or {}
    if 'com.atlan/truncated' in meta or value.get('resultType') not in (None, 'complete'):
        raise ValueError('The tool result is incomplete.')
    blocks = value.get('content')
    text = (blocks[0].get('text') if isinstance(blocks, list) and len(blocks) == 1
            and isinstance(blocks[0], dict) and blocks[0].get('type') == 'text' else None)
    if value.get('isError'):
        if create and PERMISSION_REFUSAL in (value.get('error'), value.get('message'), text):
            return {'code': 'forbidden', 'error': PERMISSION_REFUSAL}
        raise ValueError('The tool did not return a successful native result.')
    if isinstance(value.get('structuredContent'), dict):
        return body(value['structuredContent'], create=create)
    if 'content' in value:
        if not isinstance(text, str):
            raise ValueError('Expected one native JSON result.')
        return body(json.loads(text), create=create)
    return value


def record(directory, request, response):
    data = encode({'format': 1, 'request': request, 'response': response})
    if len(data) > RESULT_MAX_BYTES:
        raise ValueError('The recorded result is too large.')
    sha = hashlib.sha256(data).hexdigest()
    part = directory / ('part-' + sha[:2])
    part.mkdir(mode=0o700, exist_ok=True)
    if part.is_symlink():
        raise ValueError('The result segment must be an ordinary directory.')
    write_once(part / (sha + '.json'), data)


def capture_one(directory, request, response, workspace):
    name, args = request['name'], request['arguments']
    if name == 'registry__create_artifacts':
        kind, items = args['kind'], args['items']
        slots = response.get('items')
        if slots is None and (response.get('code') in REFUSALS or response.get('error') == PERMISSION_REFUSAL):
            slots = [{'index': i, 'ok': False, 'code': response.get('code') or 'forbidden',
                      'error': response.get('error')} for i in range(len(items))]
        if not isinstance(slots, list):
            raise ValueError('The create outcome has no result slots.')
        indices = set()
        for slot in slots:
            index = slot.get('index')
            if type(index) is not int or not 0 <= index < len(items) or index in indices:
                raise ValueError('Invalid or duplicate result index.')
            indices.add(index)
            if slot.get('ok') is True and not slot_matches(kind, items[index], slot.get('artifact')):
                raise ValueError('A successful slot differs from its request.')
        # Keep slot identities and refusals. A workspace read proves the definition and release.
        slots = [{**{key: slot[key] for key in ('index', 'ok', 'code', 'error') if key in slot},
                  **({'artifact': {key: slot['artifact'][key] for key in ('id', 'name')}} if slot.get('ok') is True else {})}
                 for slot in slots if type(slot.get('ok')) is bool]
        request = {'name': name, 'arguments': {
            'kind': kind, 'items': [{k: row[k] for k in ('workspace_id', 'source_id', 'name')}
                                    for row in items]}}
        response = {'items': slots}
    elif name == 'registry__get_artifact':
        if (set(args) - {'artifact_id', 'channel', 'release_id'} or response.get('id') != args.get('artifact_id')
                or response.get('workspace_id') != workspace or type(response.get('is_released')) is not bool):
            raise ValueError('The readback must prove an artifact in this workspace.')
        if args.get('channel') == 'latest' or args.get('release_id'):
            releases({'workspace_id': workspace, 'artifacts': [response]})
        elif not isinstance((response.get('metadata') or {}).get('definition'), dict):
            raise ValueError('The head read must include its complete definition.')
    elif name == 'registry__get_related_artifacts':
        if set(args) != {'artifact_id'} or not all(isinstance(response.get(k), list) for k in ('incoming', 'outgoing')):
            raise ValueError('The relationship readback is incomplete.')
    elif name == 'registry__list_artifacts':
        if (set(args) - {'workspace_id', 'kind', 'name', 'limit', 'select'} or args.get('workspace_id') != workspace
                or args.get('kind') not in ('metric', 'sql_query') or args.get('limit') != 2
                or not isinstance(response.get('items'), list)):
            raise ValueError('The lookup must target one approved name in this workspace.')
        response = {'items': [{k: row[k] for k in ('id', 'name', 'kind', 'workspace_id', 'source_id') if k in row}
                              for row in response['items']]}
    else:
        raise ValueError('Unsupported publication result.')
    record(directory, request, response)


def capture(directory, request, reply, workspace):
    response = body(reply, create=request['name'] == 'registry__create_artifacts')
    if request['name'] != 'mcp__call_read_tools':
        capture_one(directory, request, response, workspace)
        return {'captured': 1, 'pending': 0}
    calls, slots = request['arguments']['calls'], response.get('results')
    if (not isinstance(slots, list) or not 1 <= len(calls) <= 8 or len(slots) != len(calls)
            or any(call['name'] not in READS or call['name'] != slot.get('name')
                   for call, slot in zip(calls, slots))):
        raise ValueError('The read batch response does not match its requests.')
    captured = 0
    for call, slot in zip(calls, slots):
        try:
            if slot.get('isError') is not False or slot.get('resultType') != 'complete':
                raise ValueError('The read slot is incomplete.')
            capture_one(directory, call, body(slot), workspace)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        captured += 1
    return {'captured': captured, 'pending': len(calls) - captured}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--run-dir', type=Path, required=True)
    parser.add_argument('--workspace', required=True)
    action = parser.add_subparsers(dest='action', required=True)
    file = action.add_parser('file')
    file.add_argument('index', type=int)
    take = action.add_parser('claim')
    take.add_argument('indices', type=int, nargs='+')
    transport = take.add_mutually_exclusive_group(required=True)
    transport.add_argument('--inline', action='store_true')
    transport.add_argument('--upload-key')
    save = action.add_parser('capture')
    save.add_argument('--batch', type=int)
    save.add_argument('--input', type=Path, help='read native result JSON from this file instead of stdin')
    advance = action.add_parser('advance')
    advance.add_argument('--input', type=Path)
    status = action.add_parser('status')
    status.add_argument('--finalize', action='store_true')
    args = parser.parse_args()
    try:
        run, path = args.run_dir.absolute(), args.manifest.absolute()
        manifest = manifest_data(path, run, args.workspace)
        directory = Path(manifest['record_dir'])
        if any(p.is_symlink() for p in (directory, *directory.parents)):
            raise ValueError('Use a result directory inside the run without symlinks.')
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        def record_one(data, batch=None):
            if batch is None:
                request, reply = data['request'], data['reply']
                if request['name'] not in READS | {'mcp__call_read_tools'}:
                    raise ValueError('Use the prepared batch index for a create result.')
            else:
                request, reply = batch_request(path, manifest, batch), data
                if not (directory / f'dispatch-{batch}.pending').is_file():
                    raise ValueError('The batch was not reserved.')
            return capture(directory, request, reply, args.workspace)

        def current(finalize=False):
            return assemble(run, directory, args.workspace, finalize)

        if args.action in ('file', 'claim'):
            state = current()
            if any(row['error'] == PERMISSION_REFUSAL for row in state['held']):
                raise ValueError('Trident refused permission in this workspace. The remaining batches are still local.')
            if state['lookup_calls']:
                raise ValueError('Look up unknown outcomes before sending the next batch.')

        if args.action == 'file':
            if (directory / f'dispatch-{args.index}.pending').exists():
                raise ValueError('This batch may have run. Reconcile its items and never replay it.')
            result = prepare_file(path, manifest, args.index)
        elif args.action == 'claim':
            if len(args.indices) == 1:
                result = claim(path, manifest, directory, args.indices[0], inline=args.inline,
                               upload_key=args.upload_key)
            elif args.inline:
                result = claim_group(path, manifest, directory, args.indices)
            else:
                raise ValueError('Use one upload key per batch.')
        elif args.action in ('capture', 'advance'):
            raw = read(args.input) if args.input else sys.stdin.buffer.read(RESULT_MAX_BYTES + 1)
            if len(raw) > RESULT_MAX_BYTES:
                raise ValueError('Record a smaller group of tool results.')
            data = json.loads(raw)
            if args.action == 'capture':
                result = record_one(data, args.batch)
            else:
                entries = data['results']
                if not isinstance(entries, list) or not 1 <= len(entries) <= 25:
                    raise ValueError('Record one to 25 results at a time.')
                recorded, refused = [], []
                for index, entry in enumerate(entries):
                    try:
                        recorded.append(record_one(entry['reply'] if 'batch' in entry else entry, entry.get('batch')))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        refused.append(index)
                result = {**current(), 'captured': sum(x['captured'] for x in recorded),
                          'pending_slots': sum(x['pending'] for x in recorded), 'refused_inputs': refused}
        else:
            result = current(args.finalize)
            if args.finalize and result['released_readbacks']:
                import usage_events
                usage_events.metrics_shared()
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, Blocked) as error:
        print(json.dumps({'status': 'pending', 'reason': str(error) if isinstance(error, ValueError)
                          and not isinstance(error, json.JSONDecodeError) else 'The local input or tool result is incomplete.'}))
        return 2


if __name__ == '__main__':
    for stream in (sys.stdin, sys.stdout):   # Windows would use its own code page
        stream.reconfigure(encoding='utf-8')
    raise SystemExit(main())
