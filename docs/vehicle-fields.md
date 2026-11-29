# 車況欄位字典

UI／MCP 共用 `src/audi_campermode/vehicle_fields.py` 的欄位定義，只提供可解讀的資料，
排除車輛回報 unsupported 的欄位與部位。以下列出各欄位的來源、意義與限制。

## 解讀規則

- 官方資料只確認資料類型／用途，並未提供這套 API 的逐欄規格。所有 API 欄位依據另列開源解析或推測，不能標成官方定義。
- 開源依據為 Audi connector 的保留來源版本及 Audi Connect HA 解析；來源連結、版本與授權記錄於 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。
- 路徑採明確白名單；同名欄位出現在別處不會自動曝光。未識別的欄位、巢狀物件、部位名稱與 enum 原值不提供。
- 已知欄位的 null、型別錯誤、超界數值或未知狀態以 `quality` 與中文 display 說明，value 為 null；門窗複合狀態保留可判讀成員並標示不完整。
- 正常電量限 0–100%；分鐘負值無法判讀；保養負天數／公里表示已超過期限。false、0 與空缺不同。
- 各欄使用自身所在區塊／祖先的 carCapturedTimestamp；行駛記憶使用該筆 tripEndTimestamp。沒有時間就是未知。
- UI 重複摘要選較新的來源；同時間有效值衝突時顯示不一致。MCP 保留各個已解讀來源路徑供比對。
- 車內既有計時／設定僅供 MCP 讀取，不新增預約、設定寫入或任何控制能力。
- 私密 SQLite 原始遮蔽快照仍作內部資料來源；公開出口皆先投影，包括重啟載入的舊快照。沒有 raw 查詢選項。

## 來源

- `trip_verified`：以台灣 A6 Avant e-tron 的唯讀回應與 myAudi 畫面交叉核對。`travelTime` 為分鐘，平均電耗原值以總能耗與里程核算為 kWh/100 km。UI 與 MCP 以 100 除以原值換算為 km/kWh，總能耗維持 kWh。

- `audi_concepts`：[Audi 車況與遠端空調資料說明](https://www.audi.ie/en/myaudi/legal-ag/privacy/)。官方確認資料用途與類型，未提供逐欄 API 定義。
- `connector`：[CarConnectivity Audi 解析（保留版本）](https://github.com/acfischer42/CarConnectivity-connector-audi/blob/cb3f53e3289da1d92b247a0d4e2fb996118ce1fb/src/carconnectivity_connectors/audi/connector.py)。依開源專案的欄位解析整理；非 Audi 官方規格。
- `ha_parser`：[Audi Connect HA 欄位解析](https://github.com/audiconnect/audi_connect_ha/blob/abc6f2910928703609bd39e1a0a38abc89ccd25d/custom_components/audiconnect/audi_models.py)。開源解析依據，欄位是否提供取決於車型與服務。
- `inference`：依欄位名稱與上下文推測，僅供顯示，不用於自動控制或安全判斷。

## 欄位（60 組定義）

「重點」直接顯示在 UI 摘要；「展開」出現在門窗明細；「MCP」透過 MCP 查詢。實際有回傳的項目才提供。

| 名稱 | 介面 | 依據 | 意義／限制 | 明確來源路徑 |
| --- | --- | --- | --- | --- |
| 電池電量 | 重點＋MCP | 開源解析；官方概念佐證 | 高壓電池目前的剩餘電量比例；不是電池健康度。 | `charging/batteryStatus/value/currentSOC_pct`<br>`measurements/fuelLevelStatus/value/currentSOC_pct`<br>`fuelStatus/rangeStatus/value/primaryEngine/currentSOC_pct`<br>`fuelStatus/rangeStatus/value/secondaryEngine/currentSOC_pct` |
| 預估電動續航 | 重點＋MCP | 開源解析；備用路徑推測；官方概念佐證 | 車輛估算的剩餘電動行駛距離。connector 解析明確涵蓋 `measurements/rangeStatus/value/electricRange`；`charging/batteryStatus/value/cruisingRangeElectric_km` 是依欄位名稱保留的備用路徑，未由該來源證實。 | `charging/batteryStatus/value/cruisingRangeElectric_km`<br>`measurements/rangeStatus/value/electricRange` |
| 總預估續航 | MCP | 開源解析；官方概念佐證 | 車輛回報的總剩餘行駛距離；混合動力車可能包含燃油。 | `fuelStatus/rangeStatus/value/totalRange_km`<br>`measurements/rangeStatus/value/totalRange_km` |
| 充電狀態 | 重點＋MCP | 開源解析 | 車輛回報的充電階段；未充電不代表充電線已拔除。 | `charging/chargingStatus/value/chargingState` |
| 充電功率 | 重點＋MCP | 開源解析 | 回報當下的充電功率，不是充電樁額定功率。 | `charging/chargingStatus/value/chargePower_kW` |
| 距充電完成 | 重點＋MCP | 開源解析 | 車輛估算距本次充電目標的剩餘分鐘；負值視為無效。 | `charging/chargingStatus/value/remainingChargingTimeToComplete_min` |
| 充電目標 | 重點＋MCP | 開源解析 | 車上設定的目標電量；此介面只能讀取。 | `charging/chargingSettings/value/targetSOC_pct` |
| 充電線 | 重點＋MCP | 開源解析 | 充電插頭是否連接車輛；連接不等於正在充電。 | `charging/plugStatus/value/plugConnectionState` |
| 充電插頭鎖 | MCP | 開源解析 | 充電插頭的鎖定狀態，與車門鎖不同。 | `charging/plugStatus/value/plugLockState` |
| 外部電源 | MCP | 開源解析 | 車輛回報的外部供電狀態，不能推論充電功率。 | `charging/plugStatus/value/externalPower` |
| 充電種類 | MCP | 開源解析 | 本次充電的交流 AC 或直流 DC 種類。 | `charging/chargingStatus/value/chargeType` |
| 本次充電模式 | MCP | 開源解析 | 目前充電採用的模式，與偏好模式設定可能不同。 | `charging/chargingStatus/value/chargeMode` |
| 偏好充電模式 | MCP | 開源解析 | 車上設定的偏好模式，並非目前實際充電狀態。 | `charging/chargeMode/value/preferredChargeMode` |
| 續航補充速率 | MCP | 開源解析 | 每小時充電估計能增加的續航公里數，並非車速。 | `charging/chargingStatus/value/chargeRate_kmph` |
| 導航相關目標電量 | MCP | 推測 | 推測為導航行程使用的目標電量；不能確認是否為抵達電量或充電目標。 | `charging/batteryStatus/value/navigationTargetSOC_pct` |
| 電池保護模式 | MCP | 推測 | 推測為車內電池充電保護開關；僅顯示回報的設定，不推論限制或觸發條件。 | `batteryChargingCare/chargingCareSettings/value/batteryCareMode`<br>`charging/chargingCareSettings/value/batteryCareMode` |
| 充電完成自動解鎖插頭 | MCP | 推測 | 推測為充電完成後解鎖插頭的設定，不表示現在已解鎖。AC 路徑限交流充電。 | `charging/chargingSettings/value/autoUnlockPlugWhenCharged`<br>`charging/chargingSettings/value/autoUnlockPlugWhenChargedAC` |
| 交流充電電流限制 | MCP | 推測 | 車上設定的交流電流限制等級；maximum／reduced 不換算成安培。 | `charging/chargingSettings/value/maxChargeCurrentAC` |
| 車門鎖 | 重點＋MCP | 開源解析；官方概念佐證 | 車輛回報的整體門鎖狀態；門鎖與門窗是否關閉分開判讀。 | `access/accessStatus/value/doorLockStatus` |
| 門蓋狀態 | 展開＋MCP | 開源解析；官方概念佐證 | 這個門或蓋的開閉與鎖定狀態；只代表已回報的部位。 | `access/accessStatus/value/doors/*/status` |
| 車窗狀態 | 展開＋MCP | 開源解析；官方概念佐證 | 這片車窗的回報狀態；unsupported 不代表已關閉。 | `access/accessStatus/value/windows/*/status` |
| 車窗開啟比例 | MCP | 推測 | 推測為該車窗的開啟百分比；不據此推論鎖定或防盜狀態。 | `access/accessStatus/value/windows/*/windowOpen_pct` |
| 停車燈狀態 | 展開＋MCP | 開源解析；官方概念佐證 | 回報部位的停車燈狀態，不代表所有車燈或頭燈。 | `vehicleLights/lightsStatus/value/lights/*/status` |
| 遠端空調 | 重點＋MCP | 開源解析；官方概念佐證 | 車輛回報的遠端空調狀態，與指令是否被 HTTP 接受不同。 | `climatisation/climatisationStatus/value/climatisationState`<br>`climatisation/auxiliaryHeatingStatus/value/climatisationState` |
| 本輪空調剩餘 | 重點＋MCP | 開源解析；官方概念佐證 | 原廠本輪空調剩餘分鐘，不是露營會話總剩餘時間；負值視為無效。 | `climatisation/climatisationStatus/value/remainingClimatisationTime_min`<br>`climatisation/auxiliaryHeatingStatus/value/remainingClimatisationTime_min` |
| 空調設定溫度 | 重點＋MCP | 開源解析 | 車輛回報的目標溫度，不是車內實測溫度；此介面不修改設定。 | `climatisation/climatisationSettings/value/targetTemperature_C` |
| 空調設定溫度（華氏） | MCP | 開源解析 | 車上回報的目標華氏溫度，不是車內實測溫度。 | `climatisation/climatisationSettings/value/targetTemperature_F` |
| 車窗加熱設定 | MCP | 開源解析 | 車內空調設定的啟用狀態；設定啟用不表示目前正在運作。 | `climatisation/climatisationSettings/value/windowHeatingEnabled` |
| 解鎖時啟動空調 | MCP | 開源解析 | 車內空調設定的啟用狀態；設定啟用不表示目前正在運作。 | `climatisation/climatisationSettings/value/climatizationAtUnlock` |
| 允許未接外部電源時使用空調 | MCP | 開源解析 | 車內空調設定的啟用狀態；設定啟用不表示目前正在運作。 | `climatisation/climatisationSettings/value/climatisationWithoutExternalPower` |
| 左前座空調區域 | MCP | 開源解析 | 車內空調設定的啟用狀態；設定啟用不表示目前正在運作。 | `climatisation/climatisationSettings/value/zoneFrontLeftEnabled` |
| 右前座空調區域 | MCP | 開源解析 | 車內空調設定的啟用狀態；設定啟用不表示目前正在運作。 | `climatisation/climatisationSettings/value/zoneFrontRightEnabled` |
| 左後座空調區域 | MCP | 開源解析 | 車內空調設定的啟用狀態；設定啟用不表示目前正在運作。 | `climatisation/climatisationSettings/value/zoneRearLeftEnabled` |
| 右後座空調區域 | MCP | 開源解析 | 車內空調設定的啟用狀態；設定啟用不表示目前正在運作。 | `climatisation/climatisationSettings/value/zoneRearRightEnabled` |
| 累計里程 | 重點＋MCP | 開源解析；官方概念佐證 | 車輛回報的總行駛里程，不是本次行程距離。 | `measurements/odometerStatus/value/odometer`<br>`vehicleHealthInspection/maintenanceStatus/value/mileage_km` |
| 距定期保養 | 重點＋MCP | 開源解析；官方概念佐證 | 距車輛建議定期檢查的天數；負數表示已超過該期限。 | `vehicleHealthInspection/maintenanceStatus/value/inspectionDue_days` |
| 距保養里程 | 重點＋MCP | 開源解析；官方概念佐證 | 距定期檢查的剩餘公里；負數表示已超過該里程。 | `vehicleHealthInspection/maintenanceStatus/value/inspectionDue_km` |
| 距換油保養 | MCP | 開源解析；官方概念佐證 | 車輛回報的換油剩餘期限／里程；負數表示逾期，純電車不應據此推論需要換油。 | `vehicleHealthInspection/maintenanceStatus/value/oilServiceDue_days` |
| 距換油保養 | MCP | 開源解析；官方概念佐證 | 車輛回報的換油剩餘期限／里程；負數表示逾期，純電車不應據此推論需要換油。 | `vehicleHealthInspection/maintenanceStatus/value/oilServiceDue_km` |
| 停車位置緯度 | MCP | 開源解析 | 最後回報的停車座標，不是即時追蹤位置；沒有回報時間時新舊未知。 | `@parking/data/lat`<br>`@parking/lat` |
| 停車位置經度 | MCP | 開源解析 | 最後回報的停車座標，不是即時追蹤位置；沒有回報時間時新舊未知。 | `@parking/data/lon`<br>`@parking/lon` |
| 充電地點名稱 | MCP | 推測 | 車內充電地點設定；僅供讀取，不代表目前充電動作。 | `chargingProfiles/chargingProfilesStatus/value/profiles/*/name` |
| 最低充電目標 | MCP | 推測 | 車內充電地點設定；僅供讀取，不代表目前充電動作。 | `chargingProfiles/chargingProfilesStatus/value/profiles/*/minSOC_pct` |
| 使用偏好充電時段 | MCP | 推測 | 車內充電地點設定；僅供讀取，不代表目前充電動作。 | `chargingProfiles/chargingProfilesStatus/value/profiles/*/options/usePreferredChargingTimes` |
| 車內計時啟用 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `chargingProfiles/chargingProfilesStatus/value/profiles/*/timers/*/enabled` |
| 出發前使用空調 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `chargingProfiles/chargingProfilesStatus/value/profiles/*/timers/*/climatisation` |
| 車內計時目標時間 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `chargingProfiles/chargingProfilesStatus/value/profiles/*/timers/*/singleTimer/targetDateTime` |
| 設定出發時間 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `chargingProfiles/chargingProfilesStatus/value/profiles/*/timers/*/singleTimer/departureDateTime` |
| 車內計時啟用 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `departureTimers/chargingTimersStatus/value/timers/*/enabled` |
| 出發前使用空調 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `departureTimers/chargingTimersStatus/value/timers/*/climatisation` |
| 車內計時目標時間 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `departureTimers/chargingTimersStatus/value/timers/*/singleTimer/targetDateTime` |
| 設定出發時間 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `departureTimers/chargingTimersStatus/value/timers/*/singleTimer/departureDateTime` |
| 車內計時啟用 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `departureTimers/climatisationTimersStatus/value/timers/*/enabled` |
| 出發前使用空調 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `departureTimers/climatisationTimersStatus/value/timers/*/climatisation` |
| 車內計時目標時間 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `departureTimers/climatisationTimersStatus/value/timers/*/singleTimer/targetDateTime` |
| 設定出發時間 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `departureTimers/climatisationTimersStatus/value/timers/*/singleTimer/departureDateTime` |
| 車內計時啟用 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `climatisationTimers/climatisationTimersStatus/value/timers/*/enabled` |
| 出發前使用空調 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `climatisationTimers/climatisationTimersStatus/value/timers/*/climatisation` |
| 車內計時目標時間 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `climatisationTimers/climatisationTimersStatus/value/timers/*/singleTimer/targetDateTime` |
| 設定出發時間 | MCP | 推測 | 推測為車內原有計時設定；不代表本服務已預約或會執行，時間依原值時區。 | `climatisationTimers/climatisationTimersStatus/value/timers/*/singleTimer/departureDateTime` |
