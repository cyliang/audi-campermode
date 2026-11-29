"""User-visible, allowlisted explanations; never echo provider response text."""
MESSAGES = {
    'manual': '使用者已停止露營模式',
    'shutdown': '服務正在關閉，已停止接續',
    'duration': '設定的總時長已到期',
    'vehicle_stopped': '更新後確認輔助空調已關閉，已結束露營模式',
    'battery': '電量已達設定的停止門檻',
    'battery_unknown': '無法取得有效電量，電量保護已停止接續',
    'battery_stale': '電量資料超過 5 分鐘，電量保護已停止接續',
    'confirmation_timeout': '等待車端確認逾時',
    'status_unavailable': '無法讀取車況，已停止接續',
    'command_uncertain': '指令送出結果不明，已停止接續',
    'command_failed': '指令未成功送出，已停止接續',
    'request_rejected': 'Audi 未接受指令',
    'network_error': '連線失敗或逾時',
    'service_unavailable': 'Audi 服務暫時無法回應或限制請求次數',
    'invalid_response': 'Audi 回傳的車況格式無法讀取',
    'response_too_large': 'Audi 回應超過可處理大小',
    'transport_error': '傳輸指令時發生錯誤',
    'authorization_blocked': 'Audi 授權不可用，請至帳號頁重新授權',
    'authentication_failed': '無法取得 Audi 登入憑證',
    'login_required': '尚未登入 Audi，請先連結帳號',
    'invalid_grant': 'Audi 會話已失效，請重新授權',
    'invalid_client': 'Audi 不接受目前的登入設定',
    'unauthorized_client': 'Audi 不允許目前的授權方式',
    'access_denied': 'Audi 拒絕授權',
    'invalid_assertion_headers': 'Audi 拒絕目前的認證資料',
    'refresh_outcome_unknown': '憑證更新結果不明，請重新授權',
    'service_profile_changed': 'Audi 服務設定已變更，請重新授權',
    'atomic_save_failed': '無法安全保存登入憑證',
    'journal_write_failed': '無法安全保存操作紀錄，未繼續送出指令',
    'operation_failed': '處理本機操作狀態時發生錯誤',
    'operation_failed_check_status': '操作未完成，請確認車況後再試',
    'confirm_stop_before_retry': '上次操作結果尚未確認，請先關閉空調並確認後再開始',
    'runtime_already_running': '另一個車輛操作正在執行，無法開始露營模式',
    'vehicle_busy': '目前有車輛操作進行中，請先完成或停止該操作',
    'service_stopping': '服務正在關閉，無法接受新的操作',
    'camper_unavailable': '此服務未開放實車露營模式，或請求包含不支援的設定',
    'live_controls_disabled': '此服務未開放實車控制',
    'session_already_active': '露營模式已在執行或正在關閉',
    'session_not_editable': '這次露營尚未就緒、已結束或正在停止，請重新確認目前狀態',
    'configure_vehicle_first': '尚未設定要操作的車輛',
    'invalid_configured_vehicle': '已保存的車輛設定無效',
    'account_reset': '此操作所屬的車輛帳號已重設',
    'account_reset_incomplete': '帳號重設未完成，請在帳號與授權中再次重設',
    'account_reset_failed': '無法完成帳號重設，請確認資料目錄可寫入後再次重設',
    'account_reset_confirmation_required': '請先確認重設車輛與 Audi 登入',
    'invalid_duration': '總時長必須是 1 至 1440 分鐘',
    'invalid_battery_threshold': '電量門檻必須是 0 至 100%，或關閉電量保護',
    'unsupported_control': '請求包含不支援的設定',
    'control_rejected': '目前狀態不允許這項操作',
    'status_stale_or_unknown': '無法確認輔助空調目前的狀態',
    'climate_timestamp_missing': '空調回報缺少車端時間',
    'climate_timestamp_future': '空調車端時間晚於本機現在時間',
    'climate_timestamp_regressed': '空調車端時間比已讀到的資料更早',
    'climate_data_stale': '空調回報已超過 3 分鐘',
    'climate_not_updated': '尚未收到本次請求之後的空調新回報',
    'climate_state_unknown': '回報中無法辨識空調是否運作',
    'remaining_time_missing': '新的 ON 回報缺少有效剩餘時間',
    'on_not_confirmed': '尚未確認新的 ON 狀態',
    'off_not_confirmed': '尚未確認新的 OFF 狀態',
}
STAGES = {
    'preflight': '開始前檢查', 'wait_initial_refresh': '開始前更新車況',
    'wait_refresh': '剩餘 5 分鐘的車況更新', 'wait_expiry_refresh': '歸零後更新電量與車況',
    'wait_start': '啟動後確認 ON 與剩餘時間', 'wait_final_stop': '最後關閉確認',
    'start': '開啟空調', 'stop': '關閉空調', 'refresh': '更新車況或登入憑證',
    'vehicle_refresh': '更新車況', 'read_state': '讀取車況',
    'local_state': '保存本機狀態', 'runtime': '取得車輛操作權',
    'session': '取得 Audi 會話', 'authentication': '取得 Audi 授權',
    'token_store': '保存登入憑證', 'token_exchange': '交換登入憑證',
    'token_response': '讀取登入憑證', 'market_config': '讀取市場設定',
    'markets': '查詢市場設定', 'vehicle': '讀取指定車輛設定',
}


def describe(code, stage=None, detail=None, threshold=None):
    if not code:
        return ''
    text = MESSAGES.get(code, '操作未完成，請確認車況後再試')
    if code == 'battery' and threshold is not None:
        text += f'（{threshold:g}%）'
    if stage in STAGES:
        text += f'；階段：{STAGES[stage]}'
    if detail in MESSAGES and detail != code:
        text += '；' + MESSAGES[detail]
    return text + '。'
