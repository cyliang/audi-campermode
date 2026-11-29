# MCP 連線

端點為 `http://localhost:8080/mcp`，使用 Streamable HTTP 與獨立 Bearer token。
首次啟動建立 `status`、`read`、`refresh`、`climate`、`camper` 權限；既有憑證與權限保留。

| 執行方式 | Client token | 服務端設定 |
| --- | --- | --- |
| Python | `.private/mcp/client-token` | `.private/mcp/auth.json` |
| Docker volume 內 | `/data/mcp/client-token` | `/data/mcp/auth.json` |

把 token 放入 client 的秘密儲存，傳送 `Authorization: Bearer <token>`。
Docker 管理員從 volume 私下取用；不要將 token 放進 Git、聊天、命令列參數或日誌。
自訂資料目錄時，以上路徑跟隨 `--data-dir`。

localhost 指 client 所在的主機。跨裝置使用自己的私網 HTTPS 入口，保留 Authorization 並正常驗證 TLS。
服務使用靜態 Bearer 憑證，沒有 OAuth discovery。UI 沒有使用者驗證，MCP token 不保護 UI 路由。

## 工具

| 類別 | 工具 |
| --- | --- |
| 本機狀態 | `audi_get_status`、`audi_get_capabilities`、`audi_get_operation`、`audi_get_login_link` |
| 車況 | `audi_read_vehicle`、`audi_refresh_vehicle`、`audi_get_vehicle_snapshot` |
| 單次空調 | `audi_start_climate`、`audi_stop_climate` |
| 露營 | `audi_start_camper`、`audi_update_camper`、`audi_stop_camper` |

讀取本機狀態與保存快照不查 Audi；`audi_read_vehicle` 向 Audi 讀資料，`audi_refresh_vehicle`
會請車更新。控制工具回傳 operation ID，使用 `audi_get_operation` 追蹤。
`accepted` 是接單，`running` 是執行中，`succeeded`／`failed` 是結果；露營長時間維持 running。

每個新操作使用新的 `request_id`（8–96 個英數字、底線或連字號）。逾時先查原 operation，
重試保留相同工具、參數與 request ID；衝突時不換 ID 繞過。STOP 可取消後續 START，
`no_active_camper` 不代表獨立空調已 OFF。詳細控制行為見 [露營模式](camper-mode.md)。

露營更新帶目前 `session_id`、完整 `total_hours` 與 `min_battery_percent`，保留未要求改動的值。
總時長仍從最初開始計算；門檻 `null` 表示關閉電量保護，0% 表示門檻為零。

## 快照與 Skill

完成車況讀取後，以 `result.snapshot_id` 分頁讀取同一份資料。每欄有獨立的時間與品質狀態；
缺失、未知、推測及 unsupported 分開處理，欄位語意見 [字典](vehicle-fields.md)。
保存最多 16 份、每份 3 MiB，30 分鐘後標為較舊。重啟還原資料，不恢復車輛操作。
舊 cursor 失效時以同一 snapshot ID 從第一頁重讀；`snapshot_expired` 不會自動查車。

露營 Skill 由 `skill://audi-camper/SKILL.md` resource 與 Skills extension 提供。
client 是否自動載入取決於其支援程度，可先驗證工具探索、`audi_get_status` 及 resource 讀取。

## 輪替憑證

停止閒置服務，私下備份並移開 MCP 的 `auth.json` 與 `client-token`，重新啟動產生新憑證，
再更新 client。保留其他 Audi 授權與操作資料。自訂權限可用 `configure-mcp` 建立；既有檔案不覆寫。
