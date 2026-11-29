# 更新與備份

## Docker 更新

面板沒有進行中的操作或露營會話時，執行：

```sh
docker compose pull
docker compose up -d
```

在原安裝目錄執行可沿用同一個 `camper-private` volume。改變目錄名稱或 Compose 專案名稱，
會使用不同的 volume。`docker compose down` 保留資料；`down -v` 刪除資料。

## 資料與回復

Docker 資料在 volume 的 `/data`，Python 預設在 `.private/`；內容包含 VIN、Audi token、
MCP 憑證、操作紀錄及車況快照，可能含位置與行駛資訊。

備份前先確認閒置並正常停止服務，備份完整資料目錄，保留檔案擁有者、0600／0700 權限與
SQLite 一致性。不要只複製個別 token 或正在寫入的資料庫。

回復程式時使用舊映像配合最新私密資料，不還原較舊的 refresh token；同一組資料只由一個
服務使用。輪替結果不明時，透過官方頁面重新登入。程序重啟不恢復露營或待送車輛命令。

## 登出與更換車輛

服務閒置時，展開面板底部「帳號與授權」，按「重設車輛與登入」並確認。
這會清除本服務的 VIN、Audi 授權及保存車況，保留 MCP 連線憑證；之後可設定新的 VIN 並登入。
重設不會操作車輛空調。若要切換 Audi 帳號，可在登入頁使用「登出 Audi 瀏覽器會話」。

## 跨裝置存取

預設 Compose 只綁定 Docker 主機的 `127.0.0.1:8080`。若主機提供 SSH，
可在瀏覽器所在的電腦建立轉送，將 `user@server` 換成主機的帳號與位址：

```sh
ssh -N -L 8080:127.0.0.1:8080 user@server
```

保持 SSH 連線，開啟 `http://localhost:8080/`；Audi 登入回呼也會經由相同轉送返回服務。
本機的 8080 埠須未被其他程式使用，不需改動 Compose 或開放面板埠。

UI 沒有使用者驗證。維持私網／VPN 與代理存取控制，使用 HTTPS 並保留 Host 及
MCP Authorization；服務的 `--https-origin`、`--proxy-peer` 須符合實際 origin 與 TCP 對端。
不要僅依賴可偽造的 forwarded header，也不要將面板埠直接轉送到公網。
