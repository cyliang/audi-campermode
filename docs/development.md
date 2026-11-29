# Python 安裝與開發

## Python 安裝

需要 macOS／Linux、Git 與 Python 3.11+：

```sh
git clone https://github.com/cyliang/audi-campermode.git
cd audi-campermode
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip install --no-deps -e .
.venv/bin/python -m audi_campermode serve
```

開啟 <http://localhost:8080/> 設定 VIN 並登入。Ctrl-C 停止服務，資料保存在 `.private/`。
`--data-dir` 可指定其他私密目錄；更換車輛可在面板的「帳號與授權」重設車輛與登入。

## 修改程式

修改控制流程前請閱讀 [露營控制契約](camper-mode.md)。
安裝測試工具後執行 [驗證指令](verification.md)：

```sh
.venv/bin/python -m pip install pytest
```

離線網頁模擬使用獨立目錄與埠：

```sh
.venv/bin/python -m audi_campermode --data-dir .private/simulation serve --simulate --port 8081
```

`demo` 使用模擬時鐘與車輛完成接續。測試使用虛構識別值，不需要 Audi 帳號或車輛。
實車開發使用 `--data-dir .private/development serve`，獨立登入及保存資料；
登入、查詢、更新、空調開關與跨週期測試會存取 Audi 或操作車輛，須取得車主授權。

從 checkout 建置 Docker：

```sh
docker compose -f compose.yml -f compose.build.yml build
docker compose -f compose.yml -f compose.build.yml run --rm --no-deps campermode demo
```

GitHub Actions 通過測試與容器 smoke 後，將 main／tag 發佈至 GHCR，支援 amd64 與 arm64。
main 對應 `latest`，另提供 commit 與版本標籤。首次發佈後，維護者須將 GHCR package 設為 Public。
也可在 Actions 的「Verify and publish container」選擇 main，按「Run workflow」重新驗證並發佈。
