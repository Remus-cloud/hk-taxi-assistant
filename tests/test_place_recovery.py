"""Alias resolution and unfinished-trip recovery, with explicit offline model plans."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import pytest
from hk_taxi.place_resolution import resolve_anchor
from hk_taxi.pending_trip import remember_failed_trip,repair_pending_trip
from hk_taxi.unified_passenger_v2 import UnifiedAssistant,empty_state

ROOT=Path(__file__).resolve().parents[1]


def row(name,en=''):
    return dict(nameZH=name,nameEN=en,x=835831,y=815410)


@pytest.mark.parametrize('query,name,extra', [('商场简称','正式商場',[]),
    ('海岗城','海港城',['不存在的查询']), ('Museum nickname','正式博物館',['Museum'])])
def test_official_alias_reference_survives_unhelpful_secondary_queries(query,name,extra):
    calls=[]
    def lookup(q):
        calls.append(q)
        return [row(name)]
    client=SimpleNamespace(locations=lookup,config={'search_radius_m':400},
        place_resolver=lambda *a:dict(relation='alias',reference_index=0,queries=extra))
    anchor,_=resolve_anchor(client,query,'place')
    assert anchor['name']==name and anchor['query']==query
    assert anchor['resolution_method']=='semantic_alias' and calls==[query]


def plan(**changes):
    p=dict(tasks=['journey'],action='update',origin=None,destination=None,
        origin_choice=None,destination_choice=None,conditions=dict(luggage=None,taxi_type=None),
        rag_query='',clarification='',via=None,access_update=None)
    p.update(changes)
    return p


def endpoint(name):
    candidate=dict(id=name,name=name,kind='ground_road_reference',coordinate=[114.17,22.30])
    return dict(anchor=dict(query=name,name=name,kind='place'),candidates=[candidate],selected_id=name)


class Backend:
    turn_limit=1
    def __init__(self):self.calls=0
    def same_place(self,q,e):return q==e['anchor']['query']
    def discover(self,q,kind):
        if q=='未解析景区':
            error=ValueError('请确认游客设施：正式游客中心。')
            error.place_options=[dict(name='正式游客中心',query='正式游客中心')]
            raise error
        return endpoint(q)
    def route(self,a,b,via=None):
        self.calls+=1
        return dict(origin_id=a['id'],destination_id=b['id'],origin_name=a['name'],destination_name=b['name'],
            origin_coordinate=a['coordinate'],destination_coordinate=b['coordinate'],distance_m=3000,duration_s=500,
            review_flags=[],source_mode='offline_fixture',requested_at='fixture',status='provisional_distance_estimate')


def assistant(plans):
    a=object.__new__(UnifiedAssistant);a.root=ROOT;a.backend=Backend();a.as_of='2026-10-17';a.place_resolution_audit=[]
    queue=iter(plans);a.route=lambda *args:(next(queue),{'offline_plan':True})
    class Rag:
        def prepare_vectors(self,questions):return {},0
        def retrieve(self,*args):return {'hits':[]},[]
    a.get_rag=lambda:Rag()
    return a


def first_plan():
    return plan(action='new',origin=dict(query='始发站',kind='place'),destination=dict(query='未解析景区',kind='place'))


def failed_state():
    a=assistant([first_plan()])
    state,record=a.handle('始发站到未解析景区多少钱',empty_state(),generate=False)
    assert record['slot_update_failed']
    return state


def test_failed_new_trip_keeps_a_draft_without_overwriting_previous_trip():
    old=empty_state();old.update(origin=endpoint('旧起点'),destination=endpoint('旧终点'))
    a=assistant([first_plan()]);state,record=a.handle('始发站到未解析景区多少钱',old,generate=False)
    assert state['origin']==old['origin'] and state['destination']==old['destination']
    assert state['pending_trip']['origin_query']=='始发站'
    assert state['pending_trip']['unresolved_slot']=='destination'
    assert state['pending_trip']['goal']=='estimate_fare' and a.backend.calls==0


@pytest.mark.parametrize('reply',['正式游客中心','就正式游客中心吧','改成正式游客中心'])
def test_bare_confirmed_facility_resumes_fare_goal_without_price_keywords(reply):
    a=assistant([first_plan(),plan(tasks=['general'],action='keep')])
    s,_=a.handle('始发站到未解析景区多少钱',empty_state(),generate=False)
    n,r=a.handle(reply,s,generate=False)
    assert n['origin']['anchor']['query']=='始发站' and n['destination']['anchor']['query']=='正式游客中心'
    assert '参考车费' in r['answer'] and a.backend.calls==1 and 'pending_trip' not in n


def test_model_endpoint_correction_preserves_draft_origin():
    a=assistant([first_plan(),plan(destination=dict(query='修正后的入口',kind='place'))])
    s,_=a.handle('始发站到未解析景区多少钱',empty_state(),generate=False)
    n,r=a.handle('修正后的入口',s,generate=False)
    assert n['origin']['anchor']['query']=='始发站' and n['destination']['anchor']['query']=='修正后的入口'
    assert r['context_resolution']['resumed_pending_trip']


@pytest.mark.parametrize('question',['未解析景区有多高','正式游客中心的历史是什么','那收据呢'])
def test_independent_question_does_not_consume_or_resume_draft(question):
    s=failed_state();before=deepcopy(s['pending_trip'])
    p=plan(tasks=['rules'],action='keep',rag_query=question)
    a=assistant([p]);n,r=a.handle(question,s,generate=False)
    assert n['pending_trip']==before and a.backend.calls==0 and r['journey_results']==[]


def test_different_full_trip_replaces_draft_and_does_not_reuse_old_conditions():
    s=failed_state();s['conditions']['boarding_type']='cross_harbour_stand'
    p=plan(action='new',origin=dict(query='另一站',kind='place'),destination=dict(query='另一入口',kind='place'))
    a=assistant([p]);n,r=a.handle('另一站到另一入口多少钱',s,generate=False)
    assert n['origin']['anchor']['query']=='另一站' and n['destination']['anchor']['query']=='另一入口'
    assert n['conditions'].get('boarding_type')!='cross_harbour_stand' and 'pending_trip' not in n


def test_explicit_new_trip_with_same_origin_does_not_merge_pending_conditions():
    s=failed_state();s['pending_trip']['plan']['conditions']['luggage']='两件尾箱行李'
    p=plan(action='new',origin=dict(query='始发站',kind='place'),destination=dict(query='另一入口',kind='place'))
    result,audit=repair_pending_trip('新行程：始发站到另一入口',s,p)
    assert result==p and not audit['changed']


def test_two_failures_keep_the_latest_endpoint_and_original_goal():
    s=failed_state();p=plan(destination=dict(query='仍未解析的别称',kind='place'))
    merged,_=repair_pending_trip('仍未解析的别称',s,p)
    error=ValueError('未找到');error.failed_side='destination'
    remember_failed_trip(s,merged,error)
    assert s['pending_trip']['origin_query']=='始发站'
    assert s['pending_trip']['destination_query']=='仍未解析的别称'


def test_luggage_update_while_waiting_for_place_updates_draft_not_old_trip():
    s=failed_state();p=plan(conditions=dict(luggage='两件尾箱行李',taxi_type=None))
    merged,audit=repair_pending_trip('还有两件尾箱行李',s,p)
    assert audit['resumed_pending_trip'] and merged['conditions']['luggage']=='两件尾箱行李'
    assert merged['destination']['query']=='未解析景区'


def test_changing_draft_origin_resets_only_origin_bound_exemption():
    s=failed_state()
    s['pending_trip']['plan']['conditions'].update(boarding_type='cross_harbour_stand',luggage='两件尾箱行李')
    p=plan(origin=dict(query='另一起点',kind='place'))
    merged,audit=repair_pending_trip('改从另一起点上车',s,p)
    assert audit['resumed_pending_trip'] and merged['conditions']['boarding_type']=='ordinary'
    assert merged['conditions']['luggage']=='两件尾箱行李'


def test_real_receipt_followup_plan_cannot_execute_an_unchanged_draft():
    s=failed_state();before=deepcopy(s['pending_trip'])
    p=plan(tasks=['journey','rules'],action='keep',rag_query='的士收据规定',
           conditions=dict(luggage=None,taxi_type=None,boarding_type=None))
    a=assistant([p]);n,r=a.handle('那收据呢',s,generate=False)
    assert r['plan']['tasks']==['rules'] and a.backend.calls==0 and r['journey_results']==[]
    assert n['pending_trip']==before and '请补充' not in r['answer']
