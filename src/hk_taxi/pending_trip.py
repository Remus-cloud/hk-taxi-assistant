"""An unfinished trip is a draft, separate from the last executable journey."""
from copy import deepcopy
import re
from .multi_journey import norm

ROUTER_HINT = '''
session.pending_trip 是尚未完成的估价草稿，不能把其中未解析地点当成已确认坐标。
紧接地点解析失败后的正式名称、别名或入口补充，应继续草稿的 estimate_fare 任务，journey+update，补充对应端点；用户无需重复“多少钱”。
place_options 是官方查得但关联尚待用户确认的设施名称，用户明确选择后才用该设施名继续。
“某山多高、历史是什么”等独立常识问题不恢复行程；明确新行程或新的完整起终点则按新行程处理。
未指定修改的条件保持null，不从上一条成功但不同的行程复制上车豁免或预约价格。
'''


def _slot_query(state, side):
    endpoint = state.get(side) or {}
    return (endpoint.get('anchor') or {}).get('query')


def remember_failed_trip(state, plan, error):
    """Store raw intent without committing partially resolved endpoint updates."""
    if 'journey' not in plan['tasks']:
        return
    saved = deepcopy(plan)
    if saved['action'] != 'new':
        for side in ['origin', 'destination']:
            if saved.get(side) is None and _slot_query(state, side):
                saved[side] = {'query': _slot_query(state, side), 'kind': 'auto'}
    saved['tasks'] = ['journey']
    saved['rag_query'] = ''
    saved['clarification'] = ''
    state['pending_trip'] = {
        'goal': 'estimate_fare', 'plan': saved,
        'origin_query': (saved.get('origin') or {}).get('query'),
        'destination_query': (saved.get('destination') or {}).get('query'),
        'unresolved_slot': getattr(error, 'failed_side', None),
        'failure_stage': getattr(error, 'failure_stage', 'place_resolution'),
        'place_options': deepcopy(getattr(error, 'place_options', [])),
    }


def repair_pending_trip(question, state, plan):
    draft = state.get('pending_trip')
    if not draft or draft.get('goal') != 'estimate_fare':
        return plan, {'changed': False}
    p = deepcopy(plan)
    unchanged_slots = not any(p.get(k) for k in ['origin','destination','origin_choice','destination_choice','via','access_update','facility_choice'])
    unchanged_conditions = not any(v is not None for v in p.get('conditions', {}).values())
    asks_fare = bool(re.search(r'这程|這程|这趟|這趟|车费|車費|总价|總價|估价|估價|重算|多少钱|多少錢|fare|cost|price', question, re.I))
    if 'rules' in p['tasks'] and 'journey' in p['tasks'] and p['action']=='keep' and unchanged_slots and unchanged_conditions and not asks_fare:
        p['tasks'].remove('journey')
        return p, {'changed':True,'reason':'rule-only follow-up does not execute unfinished trip'}
    explicit_new = bool(re.search(r'新行程|重新开始|重新開始|new\s+trip|start\s+over', question, re.I))
    if explicit_new or p['action'] == 'reverse':
        return p, {'changed': False, 'reason': 'explicit new trip or reverse'}
    choice = None
    # Only an exact short choice of an offered official name is repaired without
    # a model-proposed endpoint. Questions about that place remain independent.
    q = norm(re.sub(r'^(?:就|改成|改为|改為|用|选|選)\s*', '', question))
    q = re.sub(r'(?:吧|就行|please)$', '', q)
    matches = [o for o in draft.get('place_options', [])
               if q in {norm(o.get('name', '')), norm(o.get('query', ''))} and q]
    if len(matches) == 1:
        choice = matches[0]
        side = draft.get('unresolved_slot')
        if side in {'origin', 'destination'}:
            p[side] = {'query': choice['query'], 'kind': 'place'}
            p['tasks'] = ['journey']
            p['action'] = 'update'
            p['rag_query'] = ''
    if 'journey' not in p['tasks'] or p['action'] == 'clarify':
        return p, {'changed': False}
    origin, destination = p.get('origin'), p.get('destination')
    if p['action'] == 'new':
        # A new full pair with a different origin replaces the unfinished trip.
        if not origin or not destination or norm(origin['query']) != norm(draft.get('origin_query') or ''):
            return p, {'changed': False, 'reason': 'different complete trip'}
    elif not any(p.get(k) for k in ['origin', 'destination', 'origin_choice', 'destination_choice', 'access_update', 'via']) and not choice and not any(v is not None for v in p.get('conditions', {}).values()):
        return p, {'changed': False}
    merged = deepcopy(draft['plan'])
    merged['tasks'] = list(dict.fromkeys(['journey'] + p['tasks']))
    merged['rag_query'] = p.get('rag_query', '') if 'rules' in p['tasks'] else ''
    merged['clarification'] = ''
    for key in ['origin', 'destination', 'origin_choice', 'destination_choice', 'via',
                'access_update', 'facility_request', 'facility_choice']:
        if p.get(key) is not None:
            merged[key] = deepcopy(p[key])
    for key, value in p.get('conditions', {}).items():
        if value is not None:
            merged.setdefault('conditions', {})[key] = deepcopy(value)
    if origin and norm(origin['query']) != norm(draft.get('origin_query') or ''):
        if p.get('conditions', {}).get('boarding_type') is None:
            merged.setdefault('conditions', {})['boarding_type'] = 'ordinary'
        if p.get('conditions', {}).get('pickup_facility_kind') is None:
            merged.setdefault('conditions', {})['pickup_facility_kind'] = 'unknown'
        if p.get('origin_choice') is None:
            merged['origin_choice'] = None
    return merged, {'changed': merged != plan, 'resumed_pending_trip': True,
                    'selected_official_option': choice.get('name') if choice else None}


def finish_pending_trip(state, plan, results, failed=False):
    if 'journey' not in plan['tasks']:
        return
    if not failed and any(r.get('estimate') for r in results):
        state.pop('pending_trip', None)
