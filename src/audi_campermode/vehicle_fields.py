"""Reviewed presentation fields, never inputs to vehicle control.

Exact paths are an allowlist; a known leaf name elsewhere grants no exposure.
Official sources describe concepts, not this API schema. Field evidence is separate.
"""
from dataclasses import dataclass
from datetime import datetime
import math
import json

VERSION = 'curated-v5'
SOURCES = {
    'audi_concepts': {'title': 'Audi 車況與遠端空調資料說明', 'kind': 'official_concept',
        'url': 'https://www.audi.ie/en/myaudi/legal-ag/privacy/',
        'note': '官方確認資料用途與類型，未提供逐欄 API 定義。'},
    'connector': {'title': 'CarConnectivity Audi 解析（保留版本）', 'kind': 'open_source_parser',
        'url': 'https://github.com/acfischer42/CarConnectivity-connector-audi/blob/cb3f53e3289da1d92b247a0d4e2fb996118ce1fb/src/carconnectivity_connectors/audi/connector.py',
        'note': '依開源專案的欄位解析整理；非 Audi 官方規格。'},
    'ha_parser': {'title': 'Audi Connect HA 欄位解析', 'kind': 'open_source_parser',
        'url': 'https://github.com/audiconnect/audi_connect_ha/blob/abc6f2910928703609bd39e1a0a38abc89ccd25d/custom_components/audiconnect/audi_models.py',
        'note': '開源解析依據，欄位是否提供取決於車型與服務。'},
    'inference': {'title': '依欄位名稱與上下文推測', 'kind': 'inference',
        'note': '依欄位名稱與上下文推測，僅供顯示，不用於自動控制或安全判斷。'},
    'trip_verified': {'title': '行駛記憶單位核對', 'kind': 'vehicle_verified',
        'note': '以台灣 A6 Avant e-tron 的車輛回應與 myAudi 顯示交叉核對單位。'},
}
GROUPS = {'access':'門窗與門鎖', 'energy':'充電與續航', 'climate':'空調',
          'maintenance':'里程與保養', 'trip_short':'上一次單次行駛', 'trip_long':'上一次長期行駛',
          'position':'停車位置', 'settings':'車輛設定', 'timers':'車內計時設定'}
LOCATIONS = {'frontLeft':'左前', 'frontRight':'右前', 'rearLeft':'左後', 'rearRight':'右後',
             'bonnet':'引擎蓋', 'trunk':'尾門', 'sunRoof':'天窗', 'roofCover':'天窗遮簾',
             'left':'左側', 'right':'右側', 'front':'前方', 'rear':'後方'}
STATES = {
 'lock': {'locked':'已上鎖','unlocked':'未上鎖'},
 'opening': {'closed':'已關閉','open':'未關閉','locked':'已上鎖','unlocked':'未上鎖'},
 'switch': {'on':'運作中','off':'已關閉','heating':'加熱中','cooling':'冷卻中','ventilation':'通風中'},
 'charging': {'charging':'充電中','notReadyForCharging':'未就緒','readyForCharging':'等待充電',
              'conservation':'維持電量','chargePurposeReachedAndNotConservationCharging':'已達充電目標',
              'chargePurposeReachedAndConservation':'已達目標並維持電量','discharging':'放電中','chargingOff':'未充電','off':'未充電','error':'充電異常'},
 'plug': {'connected':'已連接','disconnected':'未連接'},
 'power': {'ready':'外部電源就緒','available':'有外部電源','unavailable':'無外部電源','active':'外部電源啟用','inactive':'外部電源未啟用'},
 'charge_type': {'ac':'交流 AC','dc':'直流 DC','AC':'交流 AC','DC':'直流 DC'},
 'mode': {'manual':'手動充電','timer':'依車內計時設定','preferredChargingTimes':'偏好充電時段','immediate':'立即充電'},
 'enabled': {'on':'啟用','off':'關閉','enabled':'啟用','disabled':'關閉','activated':'啟用','deactivated':'關閉'},
}

@dataclass(frozen=True)
class Field:
    key: str
    paths: tuple
    label: str
    description: str
    group: str
    kind: str = 'number'
    unit: str | None = None
    evidence: str = 'connector'
    ui: str = 'hidden'
    bounds: tuple = (0, None)
    official_concept: bool = False

FIELDS = []
def add(key, paths, label, description, group, **kwargs):
    FIELDS.append(Field(key, tuple(paths.split('|')), label, description, group, **kwargs))

add('battery', 'charging/batteryStatus/value/currentSOC_pct|measurements/fuelLevelStatus/value/currentSOC_pct|fuelStatus/rangeStatus/value/primaryEngine/currentSOC_pct|fuelStatus/rangeStatus/value/secondaryEngine/currentSOC_pct', '電池電量', '高壓電池目前的剩餘電量比例；不是電池健康度。', 'energy', unit='%', bounds=(0,100), ui='primary', official_concept=True)
add('range', 'charging/batteryStatus/value/cruisingRangeElectric_km|measurements/rangeStatus/value/electricRange', '預估電動續航', '車輛估算的剩餘電動行駛距離，會隨駕駛與環境改變。', 'energy', unit='km', ui='primary', evidence='connector', official_concept=True)
add('total_range', 'fuelStatus/rangeStatus/value/totalRange_km|measurements/rangeStatus/value/totalRange_km', '總預估續航', '車輛回報的總剩餘行駛距離；混合動力車可能包含燃油。', 'energy', unit='km', official_concept=True)
add('charging', 'charging/chargingStatus/value/chargingState', '充電狀態', '車輛回報的充電階段；未充電不代表充電線已拔除。', 'energy', kind='charging', ui='primary')
add('charge_power', 'charging/chargingStatus/value/chargePower_kW', '充電功率', '回報當下的充電功率，不是充電樁額定功率。', 'energy', unit='kW', ui='primary')
add('charge_remaining', 'charging/chargingStatus/value/remainingChargingTimeToComplete_min', '距充電完成', '車輛估算距本次充電目標的剩餘分鐘；負值視為無效。', 'energy', unit='分鐘', ui='primary')
add('target_soc', 'charging/chargingSettings/value/targetSOC_pct', '充電目標', '車上設定的目標電量；此介面只能讀取。', 'energy', unit='%', bounds=(0,100), ui='primary')
add('plug', 'charging/plugStatus/value/plugConnectionState', '充電線', '充電插頭是否連接車輛；連接不等於正在充電。', 'energy', kind='plug', ui='primary')
add('plug_lock', 'charging/plugStatus/value/plugLockState', '充電插頭鎖', '充電插頭的鎖定狀態，與車門鎖不同。', 'energy', kind='lock')
add('external_power', 'charging/plugStatus/value/externalPower', '外部電源', '車輛回報的外部供電狀態，不能推論充電功率。', 'energy', kind='power')
add('charge_type', 'charging/chargingStatus/value/chargeType', '充電種類', '本次充電的交流 AC 或直流 DC 種類。', 'energy', kind='charge_type')
add('charge_mode', 'charging/chargingStatus/value/chargeMode', '本次充電模式', '目前充電採用的模式，與偏好模式設定可能不同。', 'settings', kind='mode', evidence='ha_parser')
add('preferred_charge_mode', 'charging/chargeMode/value/preferredChargeMode', '偏好充電模式', '車上設定的偏好模式，並非目前實際充電狀態。', 'settings', kind='mode', evidence='ha_parser')
add('charge_rate', 'charging/chargingStatus/value/chargeRate_kmph', '續航補充速率', '每小時充電估計能增加的續航公里數，並非車速。', 'energy', unit='km/h')
add('navigation_soc', 'charging/batteryStatus/value/navigationTargetSOC_pct', '導航相關目標電量', '推測為導航行程使用的目標電量；不能確認是否為抵達電量或充電目標。', 'settings', unit='%', bounds=(0,100), evidence='inference')
add('battery_care', 'batteryChargingCare/chargingCareSettings/value/batteryCareMode|charging/chargingCareSettings/value/batteryCareMode', '電池保護模式', '推測為車內電池充電保護開關；僅顯示回報的設定，不推論限制或觸發條件。', 'settings', kind='enabled', evidence='inference')
add('unlock_charged', 'charging/chargingSettings/value/autoUnlockPlugWhenCharged|charging/chargingSettings/value/autoUnlockPlugWhenChargedAC', '充電完成自動解鎖插頭', '推測為充電完成後解鎖插頭的設定，不表示現在已解鎖。AC 路徑限交流充電。', 'settings', kind='enabled', evidence='inference')
add('ac_current', 'charging/chargingSettings/value/maxChargeCurrentAC', '交流充電電流限制', '車上設定的交流電流限制等級；maximum／reduced 不換算成安培。', 'settings', kind='current', evidence='inference')
add('door_lock', 'access/accessStatus/value/doorLockStatus', '車門鎖', '車輛回報的整體門鎖狀態；門鎖與門窗是否關閉分開判讀。', 'access', kind='lock', ui='primary', official_concept=True)
add('doors', 'access/accessStatus/value/doors/*/status', '門蓋狀態', '這個門或蓋的開閉與鎖定狀態；只代表已回報的部位。', 'access', kind='opening_list', ui='detail', official_concept=True)
add('windows', 'access/accessStatus/value/windows/*/status', '車窗狀態', '這片車窗的回報狀態；unsupported 不代表已關閉。', 'access', kind='opening_list', ui='detail', official_concept=True)
add('window_open', 'access/accessStatus/value/windows/*/windowOpen_pct', '車窗開啟比例', '推測為該車窗的開啟百分比；不據此推論鎖定或防盜狀態。', 'access', unit='%', bounds=(0,100), evidence='inference')
add('lights', 'vehicleLights/lightsStatus/value/lights/*/status', '停車燈狀態', '回報部位的停車燈狀態，不代表所有車燈或頭燈。', 'access', kind='switch', ui='detail', official_concept=True)
add('climate', 'climatisation/climatisationStatus/value/climatisationState|climatisation/auxiliaryHeatingStatus/value/climatisationState', '遠端空調', '車輛回報的遠端空調狀態，與指令是否被 HTTP 接受不同。', 'climate', kind='switch', ui='primary', official_concept=True)
add('climate_remaining', 'climatisation/climatisationStatus/value/remainingClimatisationTime_min|climatisation/auxiliaryHeatingStatus/value/remainingClimatisationTime_min', '本輪空調剩餘', '原廠本輪空調剩餘分鐘，不是露營會話總剩餘時間；負值視為無效。', 'climate', unit='分鐘', ui='primary', official_concept=True)
add('climate_target', 'climatisation/climatisationSettings/value/targetTemperature_C', '空調設定溫度', '車輛回報的目標溫度，不是車內實測溫度；此介面不修改設定。', 'climate', unit='°C', bounds=(-50,60), ui='primary')
add('climate_target_f', 'climatisation/climatisationSettings/value/targetTemperature_F', '空調設定溫度（華氏）', '車上回報的目標華氏溫度，不是車內實測溫度。', 'climate', unit='°F', bounds=(-58,140))
for key,label in [('windowHeatingEnabled','車窗加熱設定'),('climatizationAtUnlock','解鎖時啟動空調'),('climatisationWithoutExternalPower','允許未接外部電源時使用空調'),('zoneFrontLeftEnabled','左前座空調區域'),('zoneFrontRightEnabled','右前座空調區域'),('zoneRearLeftEnabled','左後座空調區域'),('zoneRearRightEnabled','右後座空調區域')]:
    add(key, 'climatisation/climatisationSettings/value/'+key, label, '車內空調設定的啟用狀態；設定啟用不表示目前正在運作。', 'settings', kind='bool', evidence='ha_parser')
add('mileage', 'measurements/odometerStatus/value/odometer|vehicleHealthInspection/maintenanceStatus/value/mileage_km', '累計里程', '車輛回報的總行駛里程，不是本次行程距離。', 'maintenance', unit='km', ui='primary', official_concept=True)
add('inspection_days', 'vehicleHealthInspection/maintenanceStatus/value/inspectionDue_days', '距定期保養', '距車輛建議定期檢查的天數；負數表示已超過該期限。', 'maintenance', unit='天', bounds=(None,None), ui='primary', official_concept=True)
add('inspection_km', 'vehicleHealthInspection/maintenanceStatus/value/inspectionDue_km', '距保養里程', '距定期檢查的剩餘公里；負數表示已超過該里程。', 'maintenance', unit='km', bounds=(None,None), ui='primary', official_concept=True)
for suffix,unit in [('days','天'),('km','km')]:
    add('oil_'+suffix, 'vehicleHealthInspection/maintenanceStatus/value/oilServiceDue_'+suffix, '距換油保養', '車輛回報的換油剩餘期限／里程；負數表示逾期，純電車不應據此推論需要換油。', 'maintenance', unit=unit, bounds=(None,None), official_concept=True)
for axis,label,bound in [('lat','停車位置緯度',90),('lon','停車位置經度',180)]:
    add('position_'+axis, '@parking/data/'+axis+'|@parking/'+axis, label, '最後回報的停車座標，不是即時追蹤位置；沒有回報時間時新舊未知。', 'position', unit='度', bounds=(-bound,bound), evidence='ha_parser')
for group in ('trip_short', 'trip_long'):
    for key, leaf, label, unit, kind in (
        ('distance', 'mileage_km', '行車路程', 'km', 'number'),
        ('average_energy', 'averageElectricConsumption', '平均電耗', 'km/kWh', 'energy_efficiency'),
        ('total_energy', 'totalElectricConsumption_kwh', '總能耗', 'kWh', 'energy_total'),
        ('average_speed', 'averageSpeed_kmph', '平均速度', 'km/h', 'number'),
        ('duration', 'travelTime', '行駛時間', '分鐘', 'duration'),
        ('start_odometer', 'startMileage_km', '起始累計里程', 'km', 'number'),
        ('end_odometer', 'overallMileage_km', '結束累計里程', 'km', 'number'),
    ):
        add(f'{group}_{key}', f'@{group}/data/{leaf}', label,
            f'{GROUPS[group]}回報的{label}。', group, unit=unit, kind=kind,
            ui='primary', evidence='trip_verified')

# Existing vehicle settings are read-only; no reservation capability is introduced.
for base in ['chargingProfiles/chargingProfilesStatus/value/profiles/*', 'departureTimers/chargingTimersStatus/value', 'departureTimers/climatisationTimersStatus/value', 'climatisationTimers/climatisationTimersStatus/value']:
    if '/profiles/' in base:
        for key,label,kind,unit in [('name','充電地點名稱','text',None),('minSOC_pct','最低充電目標','number','%'),('options/usePreferredChargingTimes','使用偏好充電時段','bool',None)]:
            add('profile_'+key,base+'/'+key,label,'車內充電地點設定；僅供讀取，不代表目前充電動作。','settings',kind=kind,unit=unit,evidence='inference',bounds=(0,100))
    for key,label,kind in [('enabled','車內計時啟用','bool'),('climatisation','出發前使用空調','bool'),('singleTimer/targetDateTime','車內計時目標時間','text'),('singleTimer/departureDateTime','設定出發時間','text')]:
        add('timer_'+key,base+'/timers/*/'+key,label,'推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。','timers',kind=kind,evidence='inference')

STATES['current'] = {'maximum':'最大','reduced':'降低'}


def _timestamp(value):
    if not isinstance(value,str): return None
    try:
        parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        return value if parsed.tzinfo is not None else None
    except ValueError: return None


def _unsupported(value):
    return value == 'unsupported' or (isinstance(value,list) and 'unsupported' in value)


def _walk(node, parts, path='', stamp=None, location=None, timestamp_key='carCapturedTimestamp'):
    if isinstance(node,dict):
        stamp=_timestamp(node.get(timestamp_key)) or stamp
        if isinstance(node.get('name'),str) and node['name'] in LOCATIONS: location=LOCATIONS[node['name']]
    if not parts:
        yield node,path,stamp,location
    elif parts[0]=='*' and isinstance(node,list):
        for i,item in enumerate(node):
            if isinstance(item,dict) and _unsupported(item.get('status')):
                continue
            yield from _walk(item,parts[1:],path+'/'+str(i),stamp,location,timestamp_key)
    elif isinstance(node,dict) and parts[0] in node:
        yield from _walk(node[parts[0]],parts[1:],path+'/'+parts[0],stamp,location,timestamp_key)


def _format(spec,value):
    if value is None:return None,'未提供','missing'
    if spec.kind in ('number', 'duration', 'energy_total', 'energy_efficiency'):
        lo,hi=spec.bounds
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or (lo is not None and value<lo) or (hi is not None and value>hi):
            return None,'數值無法判讀','invalid'
        if spec.kind == 'duration':
            if value != int(value):
                return None, '數值無法判讀', 'invalid'
            days, remaining = divmod(int(value), 1440)
            hours, minutes = divmod(remaining, 60)
            parts = [f'{amount:,} {unit}' for amount, unit in ((days, '日'), (hours, '小時'), (minutes, '分鐘')) if amount]
            return value, ' '.join(parts) or '0 分鐘', 'ok'
        if spec.kind == 'energy_efficiency':
            if value == 0:
                return None, '無法換算', 'invalid'
            value = 100 / value
            if not math.isfinite(value):
                return None, '無法換算', 'invalid'
        display = f'{value:,.2f}'.rstrip('0').rstrip('.') if spec.kind in ('energy_total', 'energy_efficiency') else f'{value:g}'
        return value, display + (' ' + spec.unit if spec.unit else ''), 'ok'
    if spec.kind=='bool':
        return (value,'已啟用' if value else '未啟用','ok') if isinstance(value,bool) else (None,'狀態無法判讀','invalid')
    if spec.kind=='text':
        return (value,value,'ok') if isinstance(value,str) and len(value)<=160 else (None,'資料無法判讀','invalid')
    if spec.kind=='opening_list':
        if not isinstance(value,list):return None,'狀態無法判讀','invalid'
        if not value:return None,'未提供','missing'
        if len(value)>8:return None,'狀態無法判讀','invalid'
        rendered=[_format(Field('',(),'', '', '',kind='opening'),v) for v in value]
        return [r[0] for r in rendered], '、'.join(r[1] for r in rendered), 'ok' if all(r[2]=='ok' for r in rendered) else 'unrecognized'
    if not isinstance(value,str):return None,'狀態無法判讀','invalid'
    if value in ('unsupported','invalid','unknown'):
        return None,{'unsupported':'車輛回報不支援','invalid':'車輛回報無效','unknown':'車輛回報未知'}[value],value
    mapping=STATES.get(spec.kind,{})
    return (value,mapping[value],'ok') if value in mapping else (None,'未能解讀的狀態','unrecognized')


def explain(payload):
    """Project recognized fields only. Never pass raw nested objects through."""
    entries=[]
    data=payload.get('data',{})
    if not isinstance(data,dict):return entries
    for spec in FIELDS:
        for pattern in spec.paths:
            source = 'selectivestatus'
            if pattern.startswith('@'):
                marker, pattern = pattern[1:].split('/', 1)
                source = 'parkingposition' if marker == 'parking' else marker
            node = data.get(source, {})
            timestamp_key = 'tripEndTimestamp' if source in ('trip_short', 'trip_long') else 'carCapturedTimestamp'
            for raw,path,stamp,location in _walk(node,pattern.split('/'),f'/data/{source}',timestamp_key=timestamp_key):
                if spec.key in ('doors','windows','window_open','lights') and location is None:continue
                if spec.key=='battery' and '/rangeStatus/' in path:
                    engine=node.get('fuelStatus',{}).get('rangeStatus',{}).get('value',{}).get('primaryEngine' if '/primaryEngine/' in path else 'secondaryEngine',{})
                    if not isinstance(engine,dict) or engine.get('type')!='electric':continue
                if spec.kind != 'text' and _unsupported(raw):continue
                value,display,quality=_format(spec,raw)
                label=spec.label
                if location:label=location+' '+label
                if '/profiles/' in path or '/timers/' in path:
                    parts=path.split('/')
                    context=[]
                    for collection,title in [('profiles','充電地點'),('timers','計時')]:
                        if collection in parts:
                            context.append(title+' '+str(int(parts[parts.index(collection)+1])+1))
                    label=' · '.join(context)+' · '+label
                sources=[spec.evidence]+(['audi_concepts'] if spec.official_concept else [])
                entries.append({'id':spec.key,'path':path,'group':spec.group,'group_label':GROUPS[spec.group],
                    'label':label,'description':spec.description,'value':value,'display':display,'unit':spec.unit,
                    'quality':quality,'captured_at':stamp,'evidence':SOURCES[spec.evidence]['kind'],
                    'source_ids':sources,'ui':spec.ui})
    return entries


def ui_fields(entries):
    """Prefer newest timestamp for duplicated summary measurements, never claim freshness."""
    grouped={}
    for entry in entries:
        if entry['ui']=='hidden':continue
        key=entry['id'] if entry['ui']=='primary' else entry['path']
        grouped.setdefault(key,[]).append(entry)
    selected=[]
    def age(e):
        stamp=_timestamp(e['captured_at'])
        return datetime.fromisoformat(stamp.replace('Z','+00:00')).timestamp() if stamp else float('-inf')
    for candidates in grouped.values():
        best=max(candidates,key=lambda e:(age(e),e['quality']=='ok'))
        peers=[e for e in candidates if age(e)==age(best) and e['quality']=='ok']
        if len({json.dumps(e['value'],sort_keys=True) for e in peers})>1:
            best={**best,'quality':'conflict','value':None,'display':'來源回報不一致',
                  'description':best['description']+' 同時間的不同來源數值不一致，無法確認目前值。'}
        selected.append(best)
    return selected


def public_field(entry):
    """Expose status data only; field explanations and research stay internal."""
    keys=('id','path','group','group_label','label','value','display','unit','quality','captured_at','ui')
    result={key:entry[key] for key in keys}
    if entry['evidence']=='inference' and result['quality']=='ok':
        result['quality']='inferred'
    return result
