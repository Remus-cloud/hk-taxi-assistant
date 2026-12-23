"""Generic vehicle-access recovery; fixtures have no real place-name branches."""
from pathlib import Path
from types import SimpleNamespace
import json
import pytest
from hk_taxi.place_resolution import discover_place,position
from hk_taxi.place_access import AccessChoiceRequired,verified_relations,ask_resolver,append_place_assumptions
from hk_taxi.multi_journey import metres

def row(name,x=835831,y=815410):return dict(nameZH=name,nameEN=name,x=x,y=y)

class Client:
    def __init__(self,root,relation=True,far=True):
        self.root=root;self.public_calls=[];self.model_calls=[]
        self.parent=row('測試景區');self.facility=row('正式遊客中心',x=836631 if far else 836181)
        self.config=dict(search_radius_m=400,dedup_distance_m=40,max_candidates=3,max_routes_per_request=3,
            place_resolution=dict(max_semantic_calls_per_endpoint=2,remote_facility_policy='official_relation_or_confirm'))
        if relation:
            path=root/'relations.json';self.config['place_resolution']['access_relations_file']='relations.json'
            path.write_text(json.dumps({'relations':[dict(approval_status='verified_official_relation',
                entity_names=['測試景區'],facility_query='正式遊客中心',facility_names=['正式遊客中心'],
                source_url='https://official.example/visitor-guide',evidence_summary='The official site links the visitor centre to this attraction.')]},ensure_ascii=False),encoding='utf-8')
    def locations(self,q):
        self.public_calls.append(q)
        return [self.facility] if q=='正式遊客中心' else [self.parent]
    def geometry(self,coordinate):
        self.public_calls.append(('geometry',coordinate))
        return {},[]
    def place_resolver(self,q,kind,rows):
        self.model_calls.append(getattr(self,'resolution_purpose',None))
        return dict(relation='visitor_hub',reference_index=0,queries=['正式遊客中心'])


def stands_for(client):
    road=dict(client.facility,x=client.facility['x']+200)
    lon,lat=position(road)
    return [dict(stand_id=1,location_tc='測試遊客中心站',longitude=lon,latitude=lat,status_tc='市區的士站')]


def test_far_facility_with_official_relation_uses_original_400m_search(tmp_path):
    client=Client(tmp_path)
    assert metres(position(client.parent),position(client.facility))>400
    result=discover_place(client,'測試景區','place',stands_for(client))
    assert result['anchor']['name']=='正式遊客中心' and result['anchor']['representative']
    assert result['anchor']['access_relation']['source_url'].startswith('https://official.example/')
    assert len(result['candidates'])==1 and client.config['search_radius_m']==400
    assert client.model_calls==[] # Verified reference data needs no model guess.


def test_far_model_only_facility_requires_confirmation(tmp_path):
    client=Client(tmp_path,relation=False)
    with pytest.raises(AccessChoiceRequired) as caught:
        discover_place(client,'測試景區','place',stands_for(client))
    options=caught.value.place_options
    assert len(options)==1 and options[0]['requires_confirmation']
    assert options[0]['name']=='正式遊客中心' and '请确认' in str(caught.value)
    assert len(client.model_calls)==1


def test_after_user_confirms_facility_its_own_road_search_can_succeed(tmp_path):
    client=Client(tmp_path,relation=False)
    result=discover_place(client,'正式遊客中心','place',stands_for(client))
    assert result['anchor']['name']=='正式遊客中心' and result['candidates']


@pytest.mark.parametrize('kind',['商場','醫院','車站','博物館'])
def test_nearby_access_fallback_generalizes_without_place_dictionary(tmp_path,kind):
    client=Client(tmp_path,relation=False,far=False)
    client.parent=row('測試'+kind)
    result=discover_place(client,'測試'+kind,'place',stands_for(client))
    assert result['anchor']['resolution_method']=='visitor_hub' and result['candidates']
    assert result['anchor'].get('access_relation') is None


def test_semantic_budget_counts_identity_and_access_together(tmp_path):
    client=Client(tmp_path,relation=False);context={}
    ask_resolver(client,'q','place',[],context)
    ask_resolver(client,'q','place',[],context,'find_vehicle_access')
    assert ask_resolver(client,'q','place',[],context) is None
    assert len(client.model_calls)==2 and context['model_calls']==2


def test_unverified_or_unrelated_catalog_record_cannot_bypass_distance(tmp_path):
    client=Client(tmp_path)
    path=tmp_path/'relations.json';data=json.loads(path.read_text())
    data['relations'][0]['approval_status']='unverified'
    path.write_text(json.dumps(data),encoding='utf-8')
    assert verified_relations(client,'測試景區','測試景區')==[]
    with pytest.raises(AccessChoiceRequired):discover_place(client,'測試景區','place',stands_for(client))


def test_valid_entity_link_is_not_an_alias_for_another_specific_place(tmp_path):
    client=Client(tmp_path)
    assert verified_relations(client,'另一个景区','另一个景区')==[]


@pytest.mark.parametrize('language',['zh-Hans','zh-Hant','en'])
def test_representative_estimate_names_facility_and_relationship_source(tmp_path,language):
    client=Client(tmp_path);result=discover_place(client,'測試景區','place',stands_for(client))
    lines=[];append_place_assumptions(lines,dict(destination=result),language)
    assert len(lines)==1 and '正式遊客中心' in lines[0] and 'https://official.example/' in lines[0]


def test_no_model_and_no_link_does_not_invent_a_pickup(tmp_path):
    client=Client(tmp_path,relation=False);client.place_resolver=None
    with pytest.raises(AccessChoiceRequired) as caught:discover_place(client,'測試景區','place',[])
    assert caught.value.place_options==[]


def test_pending_trip_is_visible_and_new_chat_clears_it_without_calls(monkeypatch,tmp_path):
    from test_web_chat import app_with_fake
    app,chat,engine=app_with_fake(monkeypatch,tmp_path)
    chat.state['pending_trip']={'goal':'estimate_fare','origin_query':'测试起点','destination_query':'待确认景区'}
    app.run()
    assert not app.exception and not engine.calls
    assert any('测试起点 → 待确认景区' in c.value for c in app.caption)
    app.button(key='new_chat').click().run()
    assert not chat.state.get('pending_trip') and not engine.calls
