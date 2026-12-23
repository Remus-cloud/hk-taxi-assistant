"""Bounded second-stage place resolution; never changes road candidate settings."""
import hashlib,json
from pathlib import Path
from urllib.parse import urlencode


class AccessChoiceRequired(ValueError):
    def __init__(self, message, options=None):
        super().__init__(message)
        self.place_options = options or []
        self.failure_stage = 'vehicle_access'


def ask_resolver(client, query, kind, rows, context, purpose='identify_place'):
    resolver = getattr(client, 'place_resolver', None)
    limit = client.config.get('place_resolution', {}).get('max_semantic_calls_per_endpoint', 1)
    if resolver is None or context.get('model_calls', 0) >= limit:
        return None
    previous = getattr(client, 'resolution_purpose', None)
    client.resolution_purpose = purpose
    context['model_calls'] = context.get('model_calls', 0) + 1
    try:
        proposal = resolver(query, kind, rows)
        context['last_proposal'] = proposal
        return proposal
    finally:
        client.resolution_purpose = previous


def recover_access(client, query, kind, anchor, rows, stands, context):
    from .place_resolution import position, anchor_from, select_anchor, useful
    from .multi_journey import candidates_for, metres
    relations = verified_relations(client, query, anchor['name'])
    if relations:
        proposal = {'reference_index': None, 'queries': [r['facility_query'] for r in relations][:2]}
    else:
        proposal = ask_resolver(client, query, kind, rows, context, 'find_vehicle_access')
        if not proposal or proposal['relation'] in {'no_match', 'ambiguous'}:
            return None
    possible = []
    index = proposal.get('reference_index')
    if index is not None and 0 <= index < len(rows):
        row = rows[index]
        if useful(row) and position(row):
            possible.append(anchor_from(query, row, index, 'place', 'visitor_hub'))
    for lookup in proposal.get('queries', [])[:2]:
        found = client.locations(lookup)
        try:
            facility = select_anchor(lookup, found, 'place')
        except ValueError:
            continue
        possible.append(facility)
    seen = {tuple(anchor['coordinate'])}
    remote = []
    for facility in possible:
        coord = tuple(facility['coordinate'])
        if coord in seen:
            continue
        seen.add(coord)
        offset = metres(anchor['coordinate'], facility['coordinate'])
        from .place_resolution import name_key
        relation = next((r for r in relations if name_key(facility['name']) in
                         {name_key(n) for n in r['facility_names']}), None)
        policy = client.config.get('place_resolution', {}).get('remote_facility_policy')
        if offset > client.config['search_radius_m'] and not (relation and policy == 'official_relation_or_confirm'):
            if policy not in {'confirm_official_candidate', 'official_relation_or_confirm'}:
                continue
            remote.append({
                'id': 'place-' + hashlib.sha256((facility['name'] + str(coord)).encode()).hexdigest()[:12],
                'name': facility['name'], 'query': facility['name'],
                'reference_landmark': anchor['name'], 'reference_distance_m': round(offset),
                'source_url': 'https://www.map.gov.hk/gs/api/v1.0.0/locationSearch?' + urlencode({'q': facility['name']}),
                'requires_confirmation': True,
            })
            continue
        facility.update(query=query, kind='place', resolution_method='visitor_hub', representative=True,
                        reference_landmark=anchor['name'], resolution_lookup=facility['name'])
        if relation:
            facility['access_relation'] = dict(source_url=relation['source_url'],
                evidence_summary=relation['evidence_summary'], parent_name=anchor['name'],
                facility_name=facility['name'], reference_distance_m=round(offset))
        nodes, ways = client.geometry(facility['coordinate'])
        result = candidates_for(facility, nodes, ways, stands, client.config)
        if result['candidates']:
            return result
    if remote:
        names = '；'.join(o['name'] for o in remote)
        raise AccessChoiceRequired(
            '已识别“' + anchor['name'] + '”，但原位置附近未找到可用道路接入。官方查得的设施候选有：'
            + names + '。它们超出原位置' + str(client.config['search_radius_m']) + '米范围；请确认要去哪一处，我会沿用起点继续估算。', remote)
    return None


def verified_relations(client, query, anchor_name):
    from .place_resolution import name_key
    relative = client.config.get('place_resolution', {}).get('access_relations_file')
    if not relative:
        return []
    root = Path(client.root).resolve()
    path = (root/relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Access relations path escapes project root')
    data = json.loads(path.read_text(encoding='utf-8'))
    names = {name_key(query), name_key(anchor_name)}
    return [r for r in data['relations'] if r.get('approval_status') == 'verified_official_relation'
            and names & {name_key(n) for n in r['entity_names']}
            and r.get('source_url', '').startswith('https://') and r.get('evidence_summary')]


def append_place_assumptions(lines, state, language):
    for side,zh,en in [('origin','起点','Origin'),('destination','终点','Destination')]:
        anchor = ((state.get(side) or {}).get('anchor') or {})
        relation = anchor.get('access_relation')
        if not relation:
            continue
        if language == 'en':
            lines.append(en + ' assumption: ' + anchor.get('name_en', '') + ' (' + relation['facility_name']
                         + ') represents the visitor arrival area, not the geographic summit or the entire site. '
                         + '[Official location relationship](' + relation['source_url'] + ')')
        else:
            lines.append(zh + '粗估按“' + relation['facility_name'] + '”附近的游客到达区域计算，并非山峰坐标或整个场所；可补充其他入口。'
                         + '[官方地点关联说明](' + relation['source_url'] + ')')
