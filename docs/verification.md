# 驗證

## 相容性

已確認可用車型為台灣 Audi A6 Avant e-tron，涵蓋官方登入、token 更新、車況讀取、請車更新、
單次空調 START／STOP，以及自動跨週期露營接續。
車況欄位的解讀見 [字典](vehicle-fields.md)。

## 離線檢查

完成 [Python 安裝](development.md#python-安裝)並安裝 pytest 後，在專案根目錄執行。
HTTP 測試需要 localhost socket；容器 smoke 使用全新 tmpfs 與模擬車輛，不連線至 Audi。

```sh
PYTHONPATH=src .venv/bin/python -m pytest tests/ -q
PYTHONPATH=src .venv/bin/python -m audi_campermode demo
docker compose config --quiet
docker build -f Containerfile -t audi-campermode:verify .
docker run --rm -i --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --tmpfs /data:rw,uid=10001,gid=10001,mode=0700 \
  --tmpfs /tmp:rw,mode=1777 --entrypoint python \
  audi-campermode:verify - < tests/container-smoke.py
```

測試涵蓋授權輪替、私密保存、Host／Origin／CSRF、MCP 權限與去重、快照還原、
剩餘時間接續、取消、電量保護及有限停止確認。離線測試以模擬車輛驗證服務邏輯，
不代表實車登入或操作結果。部署後可用首頁、`/health` 與 MCP 本機狀態確認服務啟動。
