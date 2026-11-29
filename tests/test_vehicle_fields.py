"""Synthetic semantic-contract tests; never use provider recordings."""
import json
import hashlib
import hmac

import pytest
from audi_campermode.telemetry import SnapshotStore
from audi_campermode.vehicle_fields import explain, ui_fields, FIELDS, SOURCES


def sample():
    def value(**kw):return {'value':{'carCapturedTimestamp':'2026-01-01T00:00:00Z',**kw}}
    return {'data':{'selectivestatus':{
        'access':{'accessStatus':value(doorLockStatus='locked',doors=[{'name':'frontLeft','status':['closed','locked'],'mystery':123}],windows=[{'name':'frontRight','status':['open'],'windowOpen_pct':20}])},
        'charging':{'batteryStatus':value(currentSOC_pct=75,cruisingRangeElectric_km=300,navigationTargetSOC_pct=15),
                    'chargingStatus':value(chargingState='charging',chargePower_kW=0,remainingChargingTimeToComplete_min=50),
                    'chargingSettings':value(targetSOC_pct=80),
                    'chargeMode':{'value':{'preferredChargeMode':'manual'}}},
        'climatisation':{'climatisationStatus':value(climatisationState='off',remainingClimatisationTime_min=-256),
                         'climatisationSettings':value(targetTemperature_C=22,windowHeatingEnabled=False)},
        'measurements':{'odometerStatus':value(odometer=1234)},
        'vehicleHealthInspection':{'maintenanceStatus':value(inspectionDue_days=-3,inspectionDue_km=0)},
        'chargingProfiles':{'chargingProfilesStatus':value(profiles=[{'name':'Home','minSOC_pct':20,'uuid':'uninterpreted-identifier','timers':[{'enabled':False,'singleTimer':{'targetDateTime':'2026-01-02T09:00:00+08:00','mystery':123}}]}])},
        'unreviewed':{'currentSOC_pct':99,'anything':'must-not-escape'},
    },'parkingposition':{'data':{'lat':1.23,'lon':2.34,'carCapturedTimestamp':'2025-12-31T00:00:00Z','privateUnknown':'must-not-escape'}}},
    'complete':False,'missing_jobs':['readiness'],'endpoint_errors':{},'jobs_with_errors':[]}


def test_exact_allowlist_descriptions_provenance_and_scoped_units():
    fields=explain(sample());wire=json.dumps(fields)
    assert 'must-not-escape' not in wire and 'uninterpreted-identifier' not in wire and 'mystery' not in wire
    for f in fields:
        assert f['description'] and f['label'] and all(s in SOURCES for s in f['source_ids'])
        assert f['evidence'] in ('inference','open_source_parser') # no claim of official API field spec
    by_id={f['id']:f for f in fields}
    assert by_id['battery']['value']==75 and by_id['battery']['unit']=='%'
    assert by_id['navigation_soc']['evidence']=='inference'
    assert by_id['doors']['label']=='左前 門蓋狀態' and by_id['doors']['display']=='已關閉、已上鎖'
    assert by_id['position_lat']['captured_at']=='2025-12-31T00:00:00Z'
    assert by_id['preferred_charge_mode']['captured_at'] is None # no borrowed timestamp
    assert by_id['windowHeatingEnabled']['value'] is False
    assert by_id['charge_power']['value']==0
    assert by_id['inspection_days']['value']==-3
    assert by_id['climate_remaining']['value'] is None and by_id['climate_remaining']['quality']=='invalid'
    assert '-256' not in by_id['climate_remaining']['display']


def test_ui_is_important_subset_and_mcp_has_read_only_extras():
    fields=explain(sample());ui=ui_fields(fields)
    assert {e['id'] for e in ui}< {e['id'] for e in fields}
    assert not any(e['group'] in ('position','settings','timers') for e in ui)
    assert {'door_lock','battery','range','charging','climate','mileage'} <= {e['id'] for e in ui}
    assert any(e['group']=='timers' for e in fields)


@pytest.mark.parametrize('raw,quality',[(None,'missing'),(-1,'invalid'),(101,'invalid'),(False,'invalid'),({'raw':'hidden'},'invalid')])
def test_invalid_or_missing_percentage_is_never_normalized_to_zero(raw,quality):
    payload=sample();payload['data']['selectivestatus']['charging']['batteryStatus']['value']['currentSOC_pct']=raw
    field=next(f for f in explain(payload) if f['id']=='battery')
    assert field['value'] is None and field['quality']==quality


def test_unknown_status_and_unreviewed_objects_do_not_escape():
    payload=sample();v=payload['data']['selectivestatus']['access']['accessStatus']['value']
    v['doorLockStatus']='SECRET_UNKNOWN_ENUM';v['doors'][0]['status']=['closed','SECRET_UNKNOWN_ENUM']
    v['windows'].append({'name':['malformed'],'status':['closed']})
    fields=explain(payload)
    assert 'SECRET_UNKNOWN_ENUM' not in json.dumps(fields)
    lock=next(f for f in fields if f['id']=='door_lock');assert lock['quality']=='unrecognized' and lock['value'] is None
    door=next(f for f in fields if f['id']=='doors');assert door['quality']=='unrecognized' and '未能解讀' in door['display']


def test_duplicate_summary_uses_own_latest_timestamp_and_electric_engine_only():
    payload=sample();data=payload['data']['selectivestatus']
    data['measurements']['fuelLevelStatus']={'value':{'currentSOC_pct':72,'carCapturedTimestamp':'2026-01-01T01:00:00+00:00'}}
    data['fuelStatus']={'rangeStatus':{'value':{'carCapturedTimestamp':'2026-01-02T00:00:00Z','primaryEngine':{'type':'gasoline','currentSOC_pct':99}}}}
    fields=explain(payload);assert not any('primaryEngine' in f['path'] for f in fields)
    battery=next(f for f in ui_fields(fields) if f['id']=='battery')
    assert battery['value']==72 and battery['captured_at']=='2026-01-01T01:00:00+00:00'


def test_saved_legacy_raw_data_is_filtered_after_restart_and_cursors_bound_to_view(tmp_path):
    s=SnapshotStore(directory=tmp_path);payload=sample()
    payload['data']['selectivestatus']['access']['accessStatus']['value']['doors']=[{'name':'frontLeft','status':['closed']} for _ in range(130)]
    sid=s.put(payload);page=s.get(sid);cursor=page['next_cursor'];assert cursor
    ui=s.get(sid,audience='ui');assert ui['next_cursor'] and ui['total_entries']<page['total_entries']
    with pytest.raises(ValueError,match='invalid_cursor'):s.get(sid,cursor,audience='ui')
    old='1.'+hmac.new(s._key,f'{sid}:1'.encode(),hashlib.sha256).hexdigest()
    with pytest.raises(ValueError,match='invalid_cursor'):s.get(sid,old)
    s.close();s=SnapshotStore(directory=tmp_path)
    page=s.get(sid,cursor);assert page['restored'] and 'sources' not in page
    pages=[]
    while True:
        pages.extend(page['entries'])
        if not page['next_cursor']:break
        page=s.get(sid,page['next_cursor'])
    assert 'must-not-escape' not in json.dumps(pages)
    s.close()


def test_registry_paths_are_explicit_and_unique():
    paths=[p for f in FIELDS for p in f.paths]
    assert len(paths)==len(set(paths))
    assert all(f.evidence in SOURCES and f.description and f.label for f in FIELDS)


def test_equal_timestamp_conflict_is_not_silently_resolved():
    payload=sample()
    payload['data']['selectivestatus']['measurements']['fuelLevelStatus']={'value':{'currentSOC_pct':40,'carCapturedTimestamp':'2026-01-01T00:00:00Z'}}
    fields=explain(payload)
    battery=next(f for f in ui_fields(fields) if f['id']=='battery')
    assert battery['value'] is None and battery['quality']=='conflict'
    assert {f['value'] for f in fields if f['id']=='battery'}=={75,40}


def test_compound_status_cannot_expand_a_page_without_bound():
    payload=sample()
    payload['data']['selectivestatus']['access']['accessStatus']['value']['doors'][0]['status']=['closed']*10000
    fields=explain(payload);door=next(f for f in fields if f['id']=='doors')
    assert door['value'] is None and door['quality']=='invalid'
    assert len(json.dumps(door).encode())<2000


def test_public_pages_remove_explanations_and_keep_uncertainty():
    store=SnapshotStore();sid=store.put(sample())
    for audience in ('ui','mcp'):
        cursor=None;entries=[]
        while True:
            page=store.get(sid,cursor,audience=audience)
            assert 'sources' not in page and 'coverage' not in page
            entries.extend(page['entries']);cursor=page['next_cursor']
            if not cursor:break
        assert all(not ({'description','evidence','source_ids'} & e.keys()) for e in entries)
        assert not any(text in json.dumps(page,ensure_ascii=False) for text in ('開源解析','非 Audi 官方規格','不是電池健康度','github.com'))
        if audience=='mcp':
            assert next(e for e in entries if e['id']=='navigation_soc')['quality']=='inferred'
    assert store.payload(sid)==sample()


def test_unsupported_fields_and_components_absent_across_restart_and_views(tmp_path):
    payload=sample();data=payload['data']['selectivestatus']
    access=data['access']['accessStatus']['value']
    access['windows'] += [{'name':'sunRoof','status':['unsupported'],'windowOpen_pct':0},
                          {'name':'roofCover','status':['closed','unsupported'],'windowOpen_pct':0}]
    access['doors'] += [{'name':'bonnet','status':'unsupported'}]
    data['charging']['chargingStatus']['value']['chargingState']='unsupported'
    data['climatisation']['climatisationStatus']['value']['climatisationState']='unknown'
    data['vehicleLights']={'lightsStatus':{'value':{'lights':[{'name':'left','status':'unsupported'},{'name':'right','status':'off'}]}}}
    store=SnapshotStore(directory=tmp_path);sid=store.put(payload);store.close()
    store=SnapshotStore(directory=tmp_path)
    for audience in ('ui','mcp'):
        entries=[];cursor=None
        while True:
            page=store.get(sid,cursor,audience=audience)
            assert page['restored'];entries.extend(page['entries']);cursor=page['next_cursor']
            if not cursor:break
        assert len(entries)==page['total_entries']
        assert not any('回報不支援' in e['display'] or e['quality']=='unsupported' for e in entries)
        assert not any(e['id']=='charging' or '天窗' in e['label'] or '引擎蓋' in e['label'] for e in entries)
        assert any(e['id']=='windows' and e['value']==['open'] for e in entries)
        assert any(e['id']=='lights' and e['value']=='off' for e in entries)
        assert any(e['id']=='climate' and e['quality']=='unknown' for e in entries)
    # Persisted provider data is untouched, but old-version pagination cannot skip rows.
    assert store.payload(sid)==payload
    old='1.'+hmac.new(store._key,f'curated-v2:mcp:{sid}:1'.encode(),hashlib.sha256).hexdigest()
    with pytest.raises(ValueError,match='invalid_cursor'):store.get(sid,old)
    store.close()
